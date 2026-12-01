import asyncio
import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .adapters import DemoAdapter, MatterAdapter, RealMatterAdapter
from .models import AdapterError, CommissionRequest, DeviceEdit, Operation, PowerRequest
from .storage import Storage


class Service:
    def __init__(self, storage: Storage, adapter: MatterAdapter, mode: str):
        self.storage = storage
        self.adapter = adapter
        self.mode = mode
        self.lock = asyncio.Lock()
        self.listeners: set[asyncio.Queue] = set()
        self.jobs: dict[str, asyncio.Task] = {}

    async def snapshot(self):
        return {
            "status": {"mode": self.mode, "connected": self.adapter.connected, "name": "MatterPod"},
            "devices": [d.model_dump() for d in await self.storage.devices(self.adapter.connected)],
            "operations": [o.model_dump() for o in await self.storage.operations()],
        }

    async def publish(self):
        payload = await self.snapshot()
        for queue in tuple(self.listeners):
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(payload)

    async def changed(self):
        async with self.lock:
            if self.adapter.connected:
                await self.storage.sync(self.adapter.devices())
            await self.publish()

    async def get_device(self, node_id: str):
        for device in await self.storage.devices(self.adapter.connected):
            if device.id == node_id:
                return device
        raise HTTPException(404, "Устройство не найдено.")

    def require_connection(self):
        if not self.adapter.connected:
            raise AdapterError("Нет соединения с Matter-контроллером. Дождитесь восстановления.")

    async def commission(self, operation: Operation, code: str):
        try:
            operation.device_id = await asyncio.wait_for(self.adapter.commission(code), 210)
            operation.state = "succeeded"
            operation.message = "Устройство подключено. Задайте название и комнату."
        except AdapterError as exc:
            operation.state = "failed"
            operation.message = exc.message
        except asyncio.CancelledError:
            operation.state = "uncertain"
            operation.message = "Соединение прервано. После восстановления проверьте список устройств перед повторным добавлением."
        except Exception as exc:
            # Upstream failures can occur after fabric installation. Never auto-retry.
            logging.getLogger("matterpod").warning("Commissioning ended (%s)", type(exc).__name__)
            operation.state = "uncertain"
            operation.message = "Не удалось подтвердить подключение. Проверьте список устройств, код и окно совместного доступа."
        finally:
            code = ""
            await self.storage.save_operation(operation)
            await self.changed()
            self.jobs.pop(operation.id, None)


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
            yield
        finally:
            for task in list(service.jobs.values()):
                task.cancel()
            if service.jobs:
                await asyncio.gather(*list(service.jobs.values()), return_exceptions=True)
            await adapter.stop()
            await storage.close()

    app = FastAPI(title="MatterPod", version="0.1.0", lifespan=lifespan)

    @app.middleware("http")
    async def same_origin(request: Request, call_next):
        # LAN access has no login, but another website must not drive devices via a browser.
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            if origin and urlparse(origin).netloc != request.headers.get("host"):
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
        return JSONResponse({"detail": "Проверьте введённые данные. Matter-код: 11 или 21 цифра либо строка MT:…. Название и комната не должны быть пустыми."}, status_code=422)

    def service() -> Service:
        return app.state.service

    @app.get("/api/health")
    async def health():
        return {"ok": True, "mode": selected_mode, "matter_connected": service().adapter.connected}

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
        svc = service()
        svc.require_connection()
        device = await svc.get_device(node_id)
        if not device.available:
            raise AdapterError("Устройство недоступно. Проверьте питание и подключение к сети.", 409)
        target = next((ep for ep in device.endpoints if ep.id == endpoint), None)
        if target is None or not target.on_off:
            raise AdapterError("Этот канал не поддерживает включение и выключение.", 400)
        try:
            await asyncio.wait_for(svc.adapter.power(node_id, endpoint, command.on), 15)
        except AdapterError:
            raise
        except (Exception, asyncio.CancelledError):
            raise AdapterError("Нет подтверждения команды. Проверьте состояние устройства.", 504) from None
        return await svc.get_device(node_id)

    @app.delete("/api/devices/{node_id}")
    async def remove(node_id: str):
        svc = service()
        svc.require_connection()
        await svc.get_device(node_id)
        try:
            await asyncio.wait_for(svc.adapter.remove(node_id), 30)
        except AdapterError:
            raise
        except (Exception, asyncio.CancelledError):
            raise AdapterError("Не удалось подтвердить удаление. Проверьте соединение и список устройств.", 504) from None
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
            await svc.publish()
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
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="frontend")
    return app


app = create_app()
