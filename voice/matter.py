"""Local MatterPod catalog and wake-gated MCP dispatch."""

import asyncio
import json
import logging
import os
import time
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx2
import yaml
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, ConfigDict, TypeAdapter

from .contracts import ExecutionResult
from .intent import INTENTS_DIR, ROOM_INTENTS, IntentRecognizer, ProposedAction, Target

logger = logging.getLogger("voice.matter")


class Endpoint(BaseModel):
    model_config = ConfigDict(strict=True)
    id: int
    name: str
    kind: str
    on_off: bool


class Device(BaseModel):
    model_config = ConfigDict(strict=True)
    id: str
    name: str
    room: str
    endpoints: list[Endpoint]


devices_schema = TypeAdapter(list[Device])


def build_recognizer(devices, vocabulary):
    rooms, targets = {}, []
    for device in devices:
        room = device.room.casefold()
        rooms[device.room] = {room, f"в комнате {room}", *vocabulary["rooms"].get(room, [])}
        for ep in device.endpoints:
            aliases = {device.name.casefold(), ep.name.casefold(),
                       f"{device.name} {ep.name}".casefold(), *vocabulary["domains"].get(ep.kind, [])}
            targets.append(Target(device.id, ep.kind, device.room, tuple(aliases), ep.id,
                                  device.name, ep.name, ep.on_off))
    return IntentRecognizer(targets=targets, rooms=rooms, vocabulary=vocabulary["domains"])


def write_snapshot(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        try:
            json.dump(payload, tmp, ensure_ascii=False)
            tmp.flush()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def confirmed(tool, args, data):
    if not isinstance(data, dict):
        return False
    if tool == "set_device_power":
        return (data.get("device_id") == args["device_id"]
                and data.get("endpoint_id") == args["endpoint_id"]
                and data.get("confirmed_power") is args["on"])
    rows = data.get("results") or []
    return (bool(rows) and data.get("matched") == data.get("succeeded") == len(rows)
            and data.get("failed") == 0 and data.get("kind") == args["kind"]
            and data.get("room") == args["room"] and data.get("on") is args["on"]
            and all(row.get("success") is True and row.get("confirmed_power") is args["on"] for row in rows))


class MatterControl:
    def __init__(self, config):
        self.config = config
        self.url = config.base_url.rstrip("/")
        self.http = httpx2.AsyncClient(trust_env=False, timeout=120)
        self.vocabulary = yaml.safe_load((INTENTS_DIR / "vocabulary.yaml").read_text(encoding="utf-8"))
        self.recognizer = build_recognizer([], self.vocabulary)
        self.devices = None
        self.last_sync = None
        self.synced_at = None
        self.last_error = None
        self.cache_dirty = False
        self.lock = asyncio.Lock()
        self.task = None

    def recognize(self, text):
        return self.recognizer.recognize(text)

    def fresh(self):
        return self.last_sync is not None and time.monotonic() - self.last_sync <= 60

    def status(self):
        devices = self.devices or []
        return {"fresh": self.fresh(), "last_success": self.synced_at, "error": self.last_error,
                "devices": len(devices), "rooms": sorted({device.room for device in devices}, key=str.casefold)}

    def restore(self):
        try:
            cache = json.loads(self.config.cache_path.read_text(encoding="utf-8"))
            if cache["base_url"] == self.url:
                devices = devices_schema.validate_python(cache["devices"])
                self.recognizer = build_recognizer(devices, self.vocabulary)
                self.devices = devices
                self.synced_at = cache["updated_at"]
        except FileNotFoundError:
            pass
        except (OSError, KeyError, ValueError, TypeError):
            self.last_error = "invalid_cache"

    async def refresh(self, *, if_stale=False):
        async with self.lock:
            if if_stale and self.fresh():
                return True
            try:
                response = await self.http.get(f"{self.url}/api/devices", timeout=5)
                response.raise_for_status()
                devices = devices_schema.validate_json(response.content)
                devices.sort(key=lambda d: d.id)
                for device in devices:
                    device.endpoints.sort(key=lambda ep: ep.id)
                now = datetime.now(timezone.utc).isoformat()
                if self.devices != devices:
                    recognizer = await asyncio.to_thread(build_recognizer, devices, self.vocabulary)
                    self.devices, self.recognizer = devices, recognizer
                    self.cache_dirty = True
                self.last_error = None
                if self.cache_dirty:
                    payload = {"base_url": self.url, "updated_at": now,
                               "devices": [d.model_dump() for d in devices]}
                    try:
                        await asyncio.to_thread(write_snapshot, self.config.cache_path, payload)
                        self.cache_dirty = False
                    except OSError:
                        self.last_error = "cache_write_failed"
                self.last_sync, self.synced_at = time.monotonic(), now
                return True
            except (httpx2.HTTPError, ValueError) as exc:
                self.last_error = type(exc).__name__
                return False

    async def start(self):
        await asyncio.to_thread(self.restore)
        await self.refresh()
        self.task = asyncio.create_task(self.poll())

    async def poll(self):
        while True:
            await asyncio.sleep(self.config.refresh_seconds)
            await self.refresh()

    async def close(self):
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        await self.http.aclose()

    async def call(self, tool, arguments):
        transport = streamable_http_client(f"{self.url}/mcp", http_client=self.http)
        async with Client(transport, read_timeout_seconds=120) as client:
            # A physical command gets a single tool request, including when the
            # peer unexpectedly asks for another round of input.
            return await client.session.call_tool(tool, arguments)

    async def execute(self, result):
        if not await self.refresh(if_stale=True):
            return ExecutionResult(status="skipped", code="catalog_unavailable")
        prior = result.intent_result
        if prior and prior.handler == "gigaedge":
            outcomes = []
            for action in prior.actions:
                if action.command is None:
                    outcome = ExecutionResult(status="skipped", code=action.code)
                elif not await self.refresh(if_stale=True):
                    outcome = ExecutionResult(status="skipped", code="catalog_unavailable")
                elif self.recognizer is not prior._snapshot:
                    outcome = ExecutionResult(status="skipped", code="catalog_changed")
                else:
                    outcome = await self.send_command(action.command)
                action.outcome = outcome.status
                action.code = outcome.code
                outcomes.append(outcome)
            if not outcomes:
                return ExecutionResult(status="skipped", code=prior.code or prior.status)
            if len(outcomes) == 1:
                return outcomes[0]
            statuses = {entry.status for entry in outcomes}
            if len(statuses) == 1:
                status = outcomes[0].status
            elif statuses & {"confirmed", "partial_failure"}:
                status = "partial_failure"
            elif "unconfirmed" in statuses:
                status = "unconfirmed"
            else:
                status = "failed"
            return ExecutionResult(status=status, mode=next((o.mode for o in outcomes if o.mode), None),
                                   code=None if status == "confirmed" else status,
                                   data={"actions": [o.model_dump() for o in outcomes]})
        if prior and prior.status != "matched":
            return ExecutionResult(status="skipped", code=prior.status)
        # Recheck Hassil on the latest snapshot without silently changing its target.
        intent = await asyncio.to_thread(self.recognize, result.text)
        if prior and intent.command != prior.command and intent.status == "matched":
            return ExecutionResult(status="skipped", code="catalog_changed")
        if prior:
            intent.parse_duration_ms = prior.parse_duration_ms
        result.intent_result = intent
        if intent.status != "matched":
            return ExecutionResult(status="skipped", code=intent.status)
        outcome = await self.send_command(intent.command)
        intent.actions = [ProposedAction(command=intent.command, outcome=outcome.status, code=outcome.code)]
        return outcome

    async def send_command(self, cmd):
        on = cmd.intent.endswith("_on")
        if cmd.intent in ROOM_INTENTS:
            tool, args = "set_room_power", {"kind": "light", "room": cmd.room, "on": on}
        else:
            tool, args = "set_device_power", {"device_id": cmd.device, "endpoint_id": cmd.endpoint_id, "on": on}
        try:
            async with asyncio.timeout(125):
                reply = await self.call(tool, args)
            body = reply.structured_content or {}
            mode, data, error = body.get("mode"), body.get("data"), body.get("error") or {}
            code = error.get("code")
            if code == "partial_failure":
                status = "partial_failure"
            elif code in {"command_timeout", "command_unconfirmed"}:
                status = "unconfirmed"
            elif reply.is_error or error:
                status = "failed"
            elif mode in {"real", "demo"} and confirmed(tool, args, data):
                status = "confirmed"
            else:
                status, code = "unconfirmed", "invalid_confirmation"
            return ExecutionResult(status=status, mode=mode, data=data, code=code)
        except Exception as exc:
            logger.warning("mcp_unconfirmed", extra={"fields": {"exception_type": type(exc).__name__}})
            return ExecutionResult(status="unconfirmed", code="mcp_unconfirmed")
