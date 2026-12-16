import asyncio
import contextlib
import json
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from urllib.parse import urlparse

import httpx2
from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, ConfigDict, Field
from python_multipart.exceptions import MultipartParseError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from .audio import HttpAudioSource
from .backends import load_components
from .config import Config, load_config
from .contracts import SatelliteContext, VoiceError
from .intent import IntentResult
from .observability import configure_logging
from .service import VoiceService

UPLOAD_SCHEMA = {"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
    "type": "object", "required": ["file"], "properties": {"file": {"type": "string", "format": "binary"}},
}}}}}


async def read_upload(request: Request, limit: int) -> bytes:
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        raise VoiceError("invalid_upload", "Send multipart/form-data with field file", 415)
    try:
        if int(request.headers.get("content-length", "0")) > limit + 65536:
            raise VoiceError("upload_too_large", "Upload exceeds configured limit", 413)
    except ValueError:
        raise VoiceError("invalid_upload", "Invalid Content-Length", 400) from None

    async def bounded_stream():
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > limit + 65536:
                raise VoiceError("upload_too_large", "Upload exceeds configured limit", 413)
            yield chunk

    class MemoryParser(MultiPartParser):
        # Never spill an uploaded recording onto disk, including local runs.
        spool_max_size = limit + 65537

    parser = MemoryParser(request.headers, bounded_stream(), max_files=1, max_fields=0)
    form = None
    try:
        form = await parser.parse()
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise VoiceError("invalid_upload", "Exactly one file field is required", 400)
        if upload.size is not None and upload.size > limit:
            raise VoiceError("upload_too_large", "Upload exceeds configured limit", 413)
        return await upload.read()
    except (MultiPartException, MultipartParseError):
        raise VoiceError("invalid_upload", "Invalid multipart upload", 400) from None
    finally:
        if form is not None:
            await form.close()
        else:
            # Starlette closes these for MultiPartException, but a transport
            # limit/cancellation may interrupt the parser with another error.
            for file in parser._files_to_close_on_error:
                file.close()


async def until_disconnect(request, operation):
    task = asyncio.create_task(operation)
    try:
        while True:
            done, _ = await asyncio.wait([task], timeout=0.1)
            if done:
                return await task
            if await request.is_disconnected():
                raise VoiceError("client_disconnected", "Client disconnected", 499)
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


SessionId = Annotated[str | None, Query(min_length=1, max_length=64)]


class IntentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=512)
    session_id: str | None = Field(default=None, min_length=1, max_length=64)


def create_app(config: Config | None = None, *, component_loader=load_components):
    cfg = config or load_config()

    @asynccontextmanager
    async def lifespan(app):
        configure_logging(cfg.logging.level)
        service = VoiceService(cfg, component_loader)
        app.state.service = service
        try:
            await service.start()
            yield
        finally:
            await service.close()

    app = FastAPI(title="MatterPod Voice", version="0.1.0", lifespan=lifespan)

    @app.middleware("http")
    async def same_origin(request, call_next):
        origin = request.headers.get("origin")
        if origin and urlparse(origin).netloc != request.headers.get("host"):
            return JSONResponse({"success": False, "error": {"code": "cross_origin", "message": "Cross-origin access is disabled"}}, status_code=403)
        return await call_next(request)

    @app.exception_handler(VoiceError)
    async def voice_error(request, exc):
        app.state.service.metrics.errors.labels("http", exc.code).inc()
        return JSONResponse({"success": False, "error": {"code": exc.code, "message": exc.message}}, status_code=exc.status)

    @app.get("/health")
    async def health():
        svc = app.state.service
        return JSONResponse({"ok": svc.ready, "models_ready": svc.models_ready, "error": svc.status()["error"]}, status_code=200 if svc.ready else 503)

    @app.post("/api/v1/intent", response_model=IntentResult)
    async def intent(body: IntentRequest):
        router = app.state.service.router
        key = ("http_wav", False, body.session_id) if body.session_id else None
        result = await router.parse(body.text, key)
        router.remember(key, body.text, result)
        return result

    @app.get("/status")
    async def status():
        return app.state.service.status()

    @app.get("/api/v1/overview")
    async def overview():
        svc = app.state.service
        return JSONResponse({
            "status": svc.status(),
            "wake_word": {"enabled": cfg.wake_word.enabled, "model": cfg.wake_word.model},
            "last_activation": svc.journal.last_activation, "entries": list(svc.journal.entries),
        }, headers={"Cache-Control": "no-store"})

    @app.get("/metrics")
    async def metrics():
        return Response(generate_latest(app.state.service.metrics.registry), headers={"Content-Type": CONTENT_TYPE_LATEST})

    async def process(request, kind, mode, execute=False, session_id=None, *, play_feedback=False):
        svc = app.state.service
        if execute and not cfg.wake_word.enabled:
            raise VoiceError("wake_word_required", "Execution requires wake word detection", 409)
        svc.require_models()
        if svc.admission.locked():
            raise VoiceError("test_busy", "Another HTTP audio test is running", 429)
        async with svc.admission:
            content = await read_upload(request, cfg.api.max_upload_bytes)
            max_seconds = cfg.api.transcribe_max_seconds if kind == "transcribe" else cfg.api.max_audio_seconds
            source = await asyncio.to_thread(HttpAudioSource.from_upload, content, mode, max_seconds)
            del content
            try:
                if kind == "transcribe":
                    return await until_disconnect(request, svc.transcribe(source.samples, ("http_wav", False, session_id) if session_id else None))
                result = await until_disconnect(request, svc.http_pipeline.run(
                    source, wake_only=kind == "wake-word", execute=execute, session_id=session_id, play_feedback=play_feedback,
                ))
                key = "activations" if kind == "wake-word" else "results"
                return {"success": True, key: result}
            finally:
                await source.close()

    @app.post("/api/v1/transcribe", openapi_extra=UPLOAD_SCHEMA)
    async def transcribe(request: Request, session_id: SessionId = None):
        return await process(request, "transcribe", "batch", session_id=session_id)

    @app.post("/api/v1/wake-word", openapi_extra=UPLOAD_SCHEMA)
    async def wake_word(request: Request, mode: Literal["batch", "realtime"] = "batch"):
        return await process(request, "wake-word", mode)

    @app.post("/api/v1/pipeline", openapi_extra=UPLOAD_SCHEMA)
    async def pipeline(request: Request, mode: Literal["batch", "realtime"] = "batch", execute: bool = False,
                       session_id: SessionId = None, play_feedback: bool = False):
        try:
            return await process(request, "pipeline", mode, execute, session_id, play_feedback=play_feedback)
        except VoiceError as exc:
            app.state.service.journal.record("http_wav", code=exc.code, outcome="failed")
            raise

    @app.post("/internal/v1/satellite-command", include_in_schema=False)
    async def satellite_command(request: Request):
        svc = app.state.service
        auth = request.headers.get("authorization", "")
        if not auth.startswith("Bearer ") or len(auth) != 50 or not svc.matter:
            return JSONResponse({"code": "invalid_ticket"}, status_code=401)

        async def context(method):
            return await svc.matter.http.request(
                method, f"{svc.matter.url}/api/internal/satellite-context",
                headers={"Authorization": auth}, timeout=3,
            )

        def result(status, code):
            return {"status": status, "code": code}

        try:
            reply = await context("POST")
            if reply.status_code == 409:
                return result("skipped", "source_changed")
            if reply.status_code != 200:
                return JSONResponse({"code": "invalid_ticket"}, status_code=401)
            satellite = SatelliteContext.model_validate_json(reply.content)
        except (httpx2.HTTPError, ValueError):
            return result("failed", "source_unavailable")

        async def validate_source():
            try:
                reply = await context("GET")
                if reply.status_code in {401, 409}:
                    return "source_changed"
                reply.raise_for_status()
                current = SatelliteContext.model_validate_json(reply.content)
                return None if current.room_valid else "room_not_found"
            except (httpx2.HTTPError, ValueError):
                return "source_unavailable"

        if svc.admission.locked():
            return JSONResponse({"code": "busy"}, status_code=429)
        try:
            async with svc.admission:
                content = await read_upload(request, cfg.api.max_upload_bytes)
                source = await asyncio.to_thread(HttpAudioSource.from_upload, content, "batch",
                                                 cfg.api.max_audio_seconds, satellite=True)
                del content
                try:
                    if not cfg.wake_word.enabled:
                        raise VoiceError("wake_word_required", "Execution requires wake word detection")
                    svc.require_models()
                    results = await until_disconnect(request, svc.http_pipeline.run(
                        source, execute=True, satellite=satellite, validate_source=validate_source,
                    ))
                finally:
                    await source.close()
                execution = results[0].execution if results else None
                if execution is None:
                    raise VoiceError("empty_result", "Voice pipeline returned no result")
                return result(execution.status, execution.code or (None if execution.status == "confirmed" else execution.status))
        except VoiceError as exc:
            if exc.code in {"invalid_upload", "upload_too_large", "unsupported_audio", "invalid_audio",
                            "empty_audio", "audio_too_long"}:
                return JSONResponse({"code": exc.code}, status_code=exc.status)
            if exc.code == "asr_busy":
                return JSONResponse({"code": "busy"}, status_code=429)
            outcome = "skipped" if exc.code in {"wake_not_detected", "no_speech", "speech_start_timeout"} else "failed"
            svc.journal.record("satellite", code=exc.code, outcome=outcome, satellite=satellite)
            return result(outcome, exc.code)

    @app.get("/api/v1/events")
    async def events(request: Request):
        bus = app.state.service.events

        async def stream():
            queue = bus.subscribe()
            try:
                yield "event: status\ndata: " + json.dumps(app.state.service.status()) + "\n\n"
                while not await request.is_disconnected():
                    try:
                        event = await asyncio.wait_for(queue.get(), 15)
                    except TimeoutError:
                        yield ": heartbeat\n\n"
                        continue
                    if event is None:
                        break
                    yield f"event: {event['event']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
            finally:
                bus.listeners.discard(queue)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    return app
