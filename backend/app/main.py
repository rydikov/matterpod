import asyncio
import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import aiohttp

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.routing import Route
from starlette.types import Scope

from .adapters import DemoAdapter, RealMatterAdapter
from .mcp_api import create_mcp_server, transport_security
from .models import AdapterError, CommissionRequest, DeviceEdit, LightSettingRequest, Operation, PowerRequest
from .satellites import SatelliteCommands, router as satellite_router
from .storage import Storage
from .service import Service


class PanelFiles(StaticFiles):
    def get_path(self, scope: Scope) -> str:
        path = super().get_path(scope)
        # Keep serving the panel for old /rooms bookmarks so it can redirect them.
        if path in {"voice", "devices", "rooms", "history", "satellites"}:
            return "index.html"
        return path


def create_app(*, data_dir: Path | None = None, mode: str | None = None, adapter_factory=None):
    selected_mode = mode or os.getenv("MATTER_MODE", "real")
    if selected_mode not in {"real", "demo"}:
        raise ValueError("MATTER_MODE must be real or demo")
    directory = data_dir or Path(os.getenv("DATA_DIR", "data"))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app_logger = logging.getLogger("matterpod")
        app_logger.setLevel(logging.INFO)
        if not app_logger.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
            app_logger.addHandler(handler)
        storage = Storage(directory / f"{selected_mode}.sqlite3")
        await storage.open()
        # Persisted pending operations cannot safely be replayed after process restart.
        for operation in await storage.operations():
            if operation.state == "pending":
                operation.state = "uncertain"
                operation.message = "Приложение перезапущено. Проверьте список устройств перед повторным добавлением."
                await storage.save_operation(operation)
        if adapter_factory:
            adapter = adapter_factory(storage)
        elif selected_mode == "demo":
            adapter = DemoAdapter(storage)
        else:
            adapter = RealMatterAdapter(os.getenv("MATTER_SERVER_URL", "ws://127.0.0.1:5580/ws"))
        service = Service(storage, adapter, selected_mode)
        app.state.service = service
        # Avoid upstream message logging: those messages may contain commissioning codes.
        logging.getLogger("matter_server").setLevel(logging.CRITICAL)
        try:
            await adapter.start(service.changed)
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as http, mcp.session_manager.run():
                app.state.voice_http = http
                app.state.satellite_commands = SatelliteCommands(service, http, voice_url())
                try:
                    yield
                finally:
                    await app.state.satellite_commands.close()
        finally:
            for task in list(service.jobs.values()):
                task.cancel()
            if service.jobs:
                await asyncio.gather(*list(service.jobs.values()), return_exceptions=True)
            await adapter.stop()
            await storage.close()

    app = FastAPI(title="MatterPod", version="0.1.0", lifespan=lifespan)
    mcp = create_mcp_server(lambda: app.state.service)
    mcp_http = mcp.streamable_http_app(
        streamable_http_path="/mcp", stateless_http=True, json_response=True,
        transport_security=transport_security(),
    )
    # An exact ASGI route retains SDK middleware without a mount redirect or
    # consuming REST/static routes. Its session manager shares this app's lifespan.
    app.router.routes.append(Route("/mcp", endpoint=mcp_http, methods=["GET", "POST", "DELETE"]))
    app.include_router(satellite_router)

    @app.middleware("http")
    async def same_origin(request: Request, call_next):
        # LAN access has no login, but another website must not drive devices via a browser.
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            if origin and urlparse(origin).netloc != request.headers.get("host"):
                if request.url.path.startswith("/api/satellite/v1/"):
                    return JSONResponse({"code": "cross_origin"}, status_code=403)
                return JSONResponse({"detail": "Запрос с другого сайта запрещён."}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    @app.exception_handler(AdapterError)
    async def adapter_error(request, exc):
        return JSONResponse({"detail": exc.message}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Do not echo invalid inputs (including pairing codes) into responses or logs.
        route = getattr(request.scope.get("route"), "name", None)
        if route == "set_light_setting":
            return JSONResponse({"detail": "Укажите параметр света и его значение целым числом."}, status_code=422)
        if route in {"create_satellite", "edit_satellite"}:
            return JSONResponse({"detail": "Проверьте имя и комнату сателлита."}, status_code=422)
        return JSONResponse({"detail": "Проверьте введённые данные. Matter-код: 11 или 21 цифра либо строка MT:…. Название и комната не должны быть пустыми."}, status_code=422)

    def service() -> Service:
        return app.state.service

    @app.get("/api/health")
    async def health():
        return {"ok": True, "mode": selected_mode, "matter_connected": service().adapter.connected}

    def voice_url():
        return os.environ.get("VOICE_SERVICE_URL", "http://127.0.0.1:8000").rstrip("/")

    @app.get("/api/voice/overview")
    async def voice_overview():
        base = voice_url()
        headers = {"Cache-Control": "no-store"}
        try:
            async with app.state.voice_http.get(f"{base.rstrip('/')}/api/v1/overview", allow_redirects=False) as response:
                if response.status == 200:
                    return JSONResponse(await response.json(), headers=headers)
        except (aiohttp.ClientError, TimeoutError, ValueError):
            pass
        return JSONResponse({"detail": "Голосовой сервис недоступен."}, status_code=503, headers=headers)

    @app.get("/api/state")
    async def state():
        return await service().snapshot()

    @app.get("/api/devices")
    async def devices():
        return await service().storage.devices(service().adapter.connected)

    @app.patch("/api/devices/{node_id}")
    async def edit_device(node_id: str, edit: DeviceEdit):
        svc = service()
        async with svc.lock:
            await svc.get_device(node_id)
            await svc.storage.edit(node_id, edit)
            await svc.publish()
        return await svc.get_device(node_id)

    @app.post("/api/devices/{node_id}/endpoints/{endpoint}/power")
    async def power(node_id: str, endpoint: int, command: PowerRequest):
        return await service().set_device_power(node_id, endpoint, command.on)

    @app.post("/api/devices/{node_id}/endpoints/{endpoint}/light")
    async def set_light_setting(node_id: str, endpoint: int, command: LightSettingRequest):
        return await service().set_light_setting(node_id, endpoint, command.setting, command.value)

    @app.delete("/api/devices/{node_id}")
    async def remove(node_id: str):
        svc = service()
        svc.require_connection()
        device = await svc.get_device(node_id)
        if device.bridge_id is not None or await svc.storage.bridge(node_id) is not None:
            raise AdapterError("Отключите мост в разделе «Подключения».", 409, "bridge_device")
        try:
            await asyncio.wait_for(svc.adapter.remove(node_id), 30)
        except AdapterError:
            raise
        except (Exception, asyncio.CancelledError):
            raise AdapterError("Не удалось подтвердить удаление. Проверьте соединение и список устройств.", 504) from None
        return {"removed": node_id}

    @app.delete("/api/bridges/{node_id}")
    async def remove_bridge(node_id: str):
        svc = service()
        svc.require_connection()
        if await svc.storage.bridge(node_id) is None:
            raise AdapterError("Мост не найден.", 404, "bridge_not_found")
        try:
            await asyncio.wait_for(svc.adapter.remove(node_id, bridge=True), 30)
        except AdapterError:
            raise
        except (Exception, asyncio.CancelledError):
            raise AdapterError("Не удалось подтвердить отключение моста. Проверьте соединение.", 504) from None
        return {"removed": node_id}

    @app.post("/api/commission", status_code=202)
    async def commission(body: CommissionRequest):
        svc = service()
        svc.require_connection()
        async with svc.lock:
            if svc.jobs:
                raise HTTPException(409, "Дождитесь завершения текущего подключения.")
            operation = Operation(id=uuid.uuid4().hex, state="pending", message="Ищем устройство и устанавливаем защищённое соединение…",
                                  created_at=datetime.now(timezone.utc).isoformat())
            await svc.storage.save_operation(operation)
            svc.jobs[operation.id] = asyncio.create_task(svc.commission(operation, body.code))
            try:
                await svc.publish()
            except Exception as exc:
                logging.getLogger("matterpod").warning("Commissioning state publish failed (%s)", type(exc).__name__)
        return operation

    @app.get("/api/operations/{operation_id}")
    async def get_operation(operation_id: str):
        for operation in await service().storage.operations():
            if operation.id == operation_id:
                return operation
        raise HTTPException(404, "Операция не найдена.")

    @app.get("/api/events")
    async def events(request: Request):
        svc = service()
        queue: asyncio.Queue = asyncio.Queue(maxsize=1)

        async def stream():
            svc.listeners.add(queue)
            try:
                yield f"event: state\ndata: {json.dumps(await svc.snapshot(), ensure_ascii=False)}\n\n"
                while not await request.is_disconnected():
                    try:
                        payload = await asyncio.wait_for(queue.get(), 15)
                        yield f"event: state\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    except TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                svc.listeners.discard(queue)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # Unknown API routes must not fall through to the single-page application.
    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def unknown_api(path: str):
        raise HTTPException(404, "API endpoint not found")

    static_dir = Path(os.getenv("STATIC_DIR", str(Path(__file__).resolve().parents[2] / "frontend" / "dist")))
    if static_dir.is_dir():
        app.mount("/", PanelFiles(directory=static_dir, html=True), name="frontend")
    return app


app = create_app()
