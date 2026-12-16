"""Local MatterPod catalog and wake-gated MCP dispatch."""

import asyncio
import json
import logging
import os
import time
from contextlib import suppress
from datetime import datetime, timezone
from itertools import groupby
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx2
import yaml
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, ConfigDict, TypeAdapter

from .contracts import ExecutionResult
from .intent import INTENTS_DIR, IntentRecognizer, Target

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


def confirmed(args, data):
    return (isinstance(data, dict) and data.get("device_id") == args["device_id"]
            and data.get("endpoint_id") == args["endpoint_id"] and data.get("confirmed_power") is args["on"])


def plan_signature(intent):
    return [(action.command, tuple(action.candidates), action.code, action._room_targets) for action in intent.actions]


def summarize(outcomes, data, *, detailed_code=False):
    statuses = {outcome.status for outcome in outcomes}
    if len(statuses) == 1:
        status = outcomes[0].status
    elif statuses & {"confirmed", "partial_failure"}:
        status = "partial_failure"
    elif "unconfirmed" in statuses:
        status = "unconfirmed"
    else:
        status = "failed"
    codes = {outcome.code for outcome in outcomes if outcome.code}
    if status == "confirmed":
        code = None
    elif status == "skipped" and "catalog_changed" in codes:
        code = "catalog_changed"
    elif len(codes) == 1 and (statuses == {status} or detailed_code):
        code = codes.pop()
    else:
        code = status
    return ExecutionResult(status=status, code=code, data=data,
                           mode=next((o.mode for o in outcomes if o.mode), None))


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

    async def execute(self, result, *, source_room=None, validate_source=None):
        if not await self.refresh(if_stale=True):
            return ExecutionResult(status="skipped", code="catalog_unavailable")
        intent = result.intent_result or await asyncio.to_thread(self.recognize, result.text)
        result.intent_result = intent
        if not intent.actions:
            return ExecutionResult(status="skipped", code=intent.code or intent.status)

        # Capture the original plan before action codes are replaced by execution results.
        plan = plan_signature(intent)
        snapshot = intent._snapshot
        outcomes = []
        catalog_changed = False
        source_error = None
        for _, grouped in groupby(intent.actions, key=lambda action: action._group or id(action)):
            actions = list(grouped)
            first = actions[0]
            if first.command is None:
                step = [ExecutionResult(status="skipped", code=first.code)]
            elif source_error:
                step = [ExecutionResult(status="skipped", code=source_error) for _ in actions]
            elif catalog_changed:
                step = [ExecutionResult(status="skipped", code="catalog_changed") for _ in actions]
            elif not await self.refresh(if_stale=first._group is None and source_room is None):
                step = [ExecutionResult(status="skipped", code="catalog_unavailable") for _ in actions]
            else:
                current = self.recognizer
                while not catalog_changed and current is not snapshot:
                    if intent.handler == "gigaedge":
                        catalog_changed = True
                        break
                    checked = await asyncio.to_thread(current.recognize, result.text, source_room)
                    catalog_changed = plan != plan_signature(checked)
                    snapshot, current = current, self.recognizer
                if catalog_changed:
                    step = [ExecutionResult(status="skipped", code="catalog_changed") for _ in actions]
                elif validate_source and (source_error := await validate_source()):
                    step = [ExecutionResult(status="skipped", code=source_error) for _ in actions]
                elif first._group is not None:
                    step = await self.send_group(actions, snapshot, detailed_code=source_room is not None)
                    catalog_changed = self.recognizer is not snapshot
                else:
                    step = [await self.send_command(first.command)]
            for action, outcome in zip(actions, step, strict=True):
                action.outcome = outcome.status
                action.code = outcome.code
            outcomes.extend(step)

        if len(outcomes) == 1:
            return outcomes[0]
        return summarize(outcomes, {"actions": [o.model_dump() for o in outcomes]},
                         detailed_code=source_room is not None)

    async def send_group(self, actions, snapshot, *, detailed_code=False):
        slots = asyncio.Semaphore(4)

        async def send(cmd):
            async with slots:
                if self.recognizer is not snapshot:
                    return ExecutionResult(status="skipped", code="catalog_changed")
                return await self.send_command(cmd)

        first = actions[0]
        room = first._room_targets
        commands = room or [action.command for action in actions]
        outcomes = await asyncio.gather(*(send(cmd) for cmd in commands))
        if not room:
            return outcomes

        rows = []
        on = first.command.intent.endswith("_on")
        for cmd, outcome in zip(commands, outcomes, strict=True):
            success = outcome.status == "confirmed"
            rows.append({
                "device_id": cmd.device, "endpoint_id": cmd.endpoint_id,
                "device_name": cmd.device_name, "endpoint_name": cmd.endpoint_name,
                "success": success, "confirmed_power": on if success else None,
                "error": None if success else {"code": outcome.code, "message": outcome._message or outcome.code},
            })
        succeeded = sum(row["success"] for row in rows)
        return [summarize(outcomes, {"room": first.command.room, "kind": "light", "on": on, "matched": len(rows),
                                    "succeeded": succeeded, "failed": len(rows) - succeeded, "results": rows},
                          detailed_code=detailed_code)]

    async def send_command(self, cmd):
        if cmd.device is None or cmd.endpoint_id is None:
            return ExecutionResult(status="skipped", code="no_matching_endpoints")
        args = {"device_id": cmd.device, "endpoint_id": cmd.endpoint_id, "on": cmd.intent.endswith("_on")}
        try:
            async with asyncio.timeout(125):
                reply = await self.call("set_device_power", args)
            body = reply.structured_content or {}
            mode, data, error = body.get("mode"), body.get("data"), body.get("error") or {}
            code = error.get("code")
            if code in {"command_timeout", "command_unconfirmed", "internal_error"}:
                status = "unconfirmed"
            elif code:
                status = "failed"
            elif not reply.is_error and not error and mode in {"real", "demo"} and confirmed(args, data):
                status = "confirmed"
            else:
                status, code = "unconfirmed", "invalid_confirmation"
            outcome = ExecutionResult(status=status, mode=mode, data=data, code=code)
            outcome._message = error.get("message")
            return outcome
        except Exception as exc:
            logger.warning("mcp_unconfirmed", extra={"fields": {"exception_type": type(exc).__name__}})
            return ExecutionResult(status="unconfirmed", code="mcp_unconfirmed")
