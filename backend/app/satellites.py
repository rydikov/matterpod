"""Satellite registry and bridge to the private voice service."""

import asyncio
import hashlib
import json
import logging
import re
import secrets
import time
from datetime import datetime, timezone
from uuid import uuid4

import aiohttp
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from .models import SatelliteEdit

HEARTBEAT_INTERVAL = 15
OFFLINE_AFTER = 45
RESULT_TTL = 300
REQUEST_CAPACITY = 512
VOICE_TIMEOUT = 240
REQUEST_ID = re.compile(r"[A-Za-z0-9._:-]{1,64}")
RESULT_STATUSES = {"confirmed", "partial_failure", "unconfirmed", "failed", "skipped"}
logger = logging.getLogger("matterpod.satellites")
router = APIRouter()


def now():
    return time.time()


def bearer(request):
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token if scheme.lower() == "bearer" and token.isascii() and len(token) == 43 else ""


def digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def error(code, status):
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else {}
    if status == 429:
        headers["Retry-After"] = "2"
    return JSONResponse({"code": code}, status_code=status, headers=headers)


def public_satellite(row, rooms, timestamp):
    seen = row["last_seen_at"]
    return {
        "id": row["id"], "name": row["name"], "room": row["room"],
        "room_valid": row["room"] in rooms,
        "status": "pending" if seen is None else "online" if timestamp - seen < OFFLINE_AFTER else "offline",
        "last_seen_at": datetime.fromtimestamp(seen, timezone.utc).isoformat() if seen is not None else None,
    }


class SatelliteCommands:
    def __init__(self, service, http, voice_url):
        self.service, self.http, self.voice_url = service, http, voice_url
        self.storage = service.storage
        self.lock = asyncio.Lock()
        self.task = None
        self.request_key = None
        self.ticket = None
        self.source = None
        self.claimed = False

    async def rooms(self):
        return sorted({d.room for d in await self.storage.devices() if d.room != "Без комнаты"}, key=str.casefold)

    async def submit(self, request, row, request_id):
        satellite_id = row["id"]
        async with self.lock:
            timestamp = now()
            cached = await self.storage.satellite_request(satellite_id, request_id, timestamp)
            if cached is not None:
                if cached["response"] is not None:
                    status, payload = json.loads(cached["response"])
                    return error(payload["code"], status) if status != 200 else JSONResponse(payload)
                if self.request_key == (satellite_id, request_id):
                    return error("request_in_progress", 429)
                # A previous process may have dispatched the command before it stopped.
                return JSONResponse({"request_id": request_id, "status": "unconfirmed", "code": "request_interrupted"})
            if self.task is not None:
                return error("busy", 429)
            if not await self.storage.reserve_satellite_request(
                satellite_id, request_id, timestamp, timestamp + VOICE_TIMEOUT + RESULT_TTL, REQUEST_CAPACITY
            ):
                if await self.storage.satellite(satellite_id) is None:
                    return error("invalid_key", 401)
                return error("busy", 429)
            self.ticket = secrets.token_urlsafe(32)
            self.source = row
            self.claimed = False
            self.request_key = (satellite_id, request_id)
            task = self.task = asyncio.create_task(self.process(request, satellite_id, request_id))
        # Keep processing a complete upload if the ESP32 times out waiting for the result.
        return await asyncio.shield(task)

    async def process(self, request, satellite_id, request_id):
        try:
            status, payload = await self.forward(request, request_id)
            # Admission errors happen before voice processing. The same ID may be retried.
            response = None if status in {429, 503} else (status, payload)
            await self.storage.finish_satellite_request(satellite_id, request_id, response, now() + RESULT_TTL)
            return error(payload["code"], status) if status != 200 else JSONResponse(payload)
        finally:
            self.ticket = self.source = self.task = self.request_key = None

    async def forward(self, request, request_id):
        headers = {
            "Authorization": f"Bearer {self.ticket}",
            "Content-Type": request.headers.get("content-type", ""),
        }
        if "content-length" in request.headers:
            headers["Content-Length"] = request.headers["content-length"]
        try:
            async with self.http.post(
                f"{self.voice_url}/internal/v1/satellite-command",
                headers=headers, data=request.stream(), allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=VOICE_TIMEOUT, sock_connect=3),
            ) as upstream:
                body = await upstream.json()
                if upstream.status in {400, 413, 415, 422, 429} and isinstance(body.get("code"), str):
                    return upstream.status, {"code": body["code"]}
                if upstream.status == 401 and body.get("code") == "invalid_ticket":
                    return 200, {"request_id": request_id, "status": "failed", "code": "voice_rejected"}
                if upstream.status == 200 and body.get("status") in RESULT_STATUSES:
                    status, code = body["status"], body.get("code")
                    if (status == "confirmed" and code is None) or (status != "confirmed" and isinstance(code, str)):
                        return 200, {"request_id": request_id, "status": status, "code": code}
        except aiohttp.ClientConnectorError:
            return 503, {"code": "voice_unavailable"}
        except (aiohttp.ClientError, TimeoutError, ValueError, TypeError, AttributeError) as exc:
            logger.info("Satellite voice response unavailable (%s)", type(exc).__name__)
        return 200, {"request_id": request_id, "status": "unconfirmed", "code": "voice_response_lost"}

    async def context(self, token, *, claim):
        if not token or not self.ticket or not secrets.compare_digest(token, self.ticket):
            return error("invalid_ticket", 401)
        if claim == self.claimed:
            return error("invalid_ticket", 401)
        self.claimed = True
        source = self.source
        current = await self.storage.satellite(source["id"])
        if current is None or current["room_revision"] != source["room_revision"]:
            return error("source_changed", 409)
        return {
            "id": current["id"], "name": current["name"], "room": current["room"],
            "room_revision": current["room_revision"], "room_valid": current["room"] in await self.rooms(),
        }

    async def close(self):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)


def commands(request):
    return request.app.state.satellite_commands


@router.get("/api/satellites")
async def list_satellites(request: Request):
    registry = commands(request)
    rooms = await registry.rooms()
    timestamp = now()
    return {
        "rooms": rooms,
        "satellites": [public_satellite(row, rooms, timestamp) for row in await registry.storage.satellites()],
    }


@router.post("/api/satellites", status_code=201)
async def create_satellite(request: Request, edit: SatelliteEdit):
    registry = commands(request)
    async with registry.service.lock:
        rooms = await registry.rooms()
        if edit.room not in rooms:
            raise HTTPException(422, "Выберите комнату из списка.")
        key = secrets.token_urlsafe(32)
        satellite_id = uuid4().hex
        await registry.storage.create_satellite(satellite_id, edit, digest(key), key)
        row = await registry.storage.satellite(satellite_id)
    return JSONResponse({**public_satellite(row, rooms, now()), "static_key": key},
                        status_code=201, headers={"Cache-Control": "no-store"})


@router.get("/api/satellites/{satellite_id}/key")
async def get_satellite_key(request: Request, satellite_id: str):
    registry = commands(request)
    row = await registry.storage.satellite(satellite_id)
    if row is None:
        raise HTTPException(404, "Сателлит не найден.")
    return JSONResponse({"static_key": row["static_key"]}, headers={"Cache-Control": "no-store"})


@router.patch("/api/satellites/{satellite_id}")
async def edit_satellite(request: Request, satellite_id: str, edit: SatelliteEdit):
    registry = commands(request)
    async with registry.service.lock:
        row = await registry.storage.satellite(satellite_id)
        if row is None:
            raise HTTPException(404, "Сателлит не найден.")
        rooms = await registry.rooms()
        if edit.room not in rooms and edit.room != row["room"]:
            raise HTTPException(422, "Выберите комнату из списка.")
        await registry.storage.edit_satellite(satellite_id, edit)
        row = await registry.storage.satellite(satellite_id)
    return public_satellite(row, rooms, now())


@router.delete("/api/satellites/{satellite_id}")
async def delete_satellite(request: Request, satellite_id: str):
    registry = commands(request)
    async with registry.service.lock:
        if not await registry.storage.delete_satellite(satellite_id):
            raise HTTPException(404, "Сателлит не найден.")
    return {"removed": satellite_id}


@router.post("/api/satellite/v1/heartbeat")
async def heartbeat(request: Request):
    token = bearer(request)
    if not token or not await commands(request).storage.satellite_heartbeat(digest(token), now()):
        return error("invalid_key", 401)
    return {"heartbeat_interval_s": HEARTBEAT_INTERVAL}


@router.post("/api/satellite/v1/commands")
async def satellite_command(request: Request):
    token = bearer(request)
    registry = commands(request)
    row = await registry.storage.satellite_by_key(digest(token)) if token else None
    if row is None:
        return error("invalid_key", 401)
    request_id = request.headers.get("x-request-id", "")
    if not REQUEST_ID.fullmatch(request_id):
        return error("invalid_request_id", 400)
    return await registry.submit(request, row, request_id)


@router.api_route("/api/internal/satellite-context", methods=["POST", "GET"], include_in_schema=False)
async def satellite_context(request: Request):
    return await commands(request).context(bearer(request), claim=request.method == "POST")
