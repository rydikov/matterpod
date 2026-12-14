"""MCP tools for the local voice assistant, backed by the shared application service."""

import logging
import os
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Annotated

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, Field, StrictBool

from .mcp_models import (
    DeviceList, DevicePowerResult, DeviceState, MCPResponse, Room, RoomList, SystemStatus,
)
from .models import AdapterError, ControlErrorInfo, Device, DeviceKind, PowerKind, RoomPowerResult
from .service import Service

DeviceId = Annotated[str, Field(strict=True, min_length=1, max_length=32, description="Exact string ID from list_devices; never convert to a number.")]
EndpointId = Annotated[int, Field(strict=True, ge=0, le=65535, description="Endpoint ID from the device's endpoints list.")]
RoomName = Annotated[str, Field(strict=True, min_length=1, max_length=60, description="Exact room name from list_rooms, including case.")]


def transport_security() -> TransportSecuritySettings:
    hosts = ["localhost", "localhost:*", "127.0.0.1", "127.0.0.1:*", "[::1]", "[::1]:*"]
    hosts.extend(item.strip() for item in os.getenv("MCP_ALLOWED_HOSTS", "").split(",") if item.strip())
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=[f"{scheme}://{host}" for host in hosts for scheme in ("http", "https")],
    )


def device_state(device: Device, connected: bool) -> DeviceState:
    return DeviceState(**device.model_dump(), stale=not connected or not device.available)


def create_mcp_server(get_service: Callable[[], Service]) -> MCPServer:
    server = MCPServer(
        "MatterPod", version="0.1.0",
        instructions=(
            "Control local Matter devices. Discover rooms and devices before acting; use exact string device IDs "
            "and endpoint IDs. If a name is ambiguous, ask the user. Room names match exactly. "
            "For lights use kind=light; kind=all also affects outlets. State is last reported, not a fresh read; "
            "stale=true means it cannot be trusted as current. Commands set an explicit boolean, never toggle. "
            "Inspect isError, error and every room result; do not report partial failure as success or retry "
            "unconfirmed commands automatically. mode=demo means no physical devices are controlled."
        ),
    )
    read = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
    write = ToolAnnotations(read_only_hint=False, idempotent_hint=True, open_world_hint=False)

    async def respond(operation: Callable[[Service], Awaitable[BaseModel]]) -> CallToolResult:
        svc = get_service()
        data = None
        error = None
        try:
            data = await operation(svc)
            if isinstance(data, RoomPowerResult) and data.failed:
                if data.succeeded:
                    code = "partial_failure"
                elif any(row.error and row.error.code in {"command_timeout", "command_unconfirmed"}
                         for row in data.results):
                    code = "command_unconfirmed"
                else:
                    code = "failed"
                error = ControlErrorInfo(code=code, message="Проверьте результаты отдельных каналов в results.")
        except AdapterError as exc:
            error = ControlErrorInfo(code=exc.code, message=exc.message)
        except Exception:
            logging.getLogger("matterpod.mcp").exception("MCP operation failed")
            error = ControlErrorInfo(code="internal_error", message="Не удалось выполнить запрос. Проверьте состояние перед повтором.")
        response = MCPResponse[BaseModel](
            mode=svc.mode, controller_connected=svc.adapter.connected, data=data, error=error,
        )
        # Serialize the concrete model, retaining fields of all typed result variants.
        payload = response.model_dump(mode="json", serialize_as_any=True)
        return CallToolResult(
            is_error=error is not None, structured_content=payload,
            content=[TextContent(type="text", text=response.model_dump_json(serialize_as_any=True))],
        )

    @server.tool(annotations=read)
    async def get_system_status() -> Annotated[CallToolResult, MCPResponse[SystemStatus]]:
        """Get real/demo mode, controller connectivity and device count."""
        async def run(svc):
            return SystemStatus(device_count=len(await svc.storage.devices(svc.adapter.connected)))
        return await respond(run)

    @server.tool(annotations=read)
    async def list_rooms() -> Annotated[CallToolResult, MCPResponse[RoomList]]:
        """List exact room names and their device counts, including offline devices."""
        async def run(svc):
            counts = Counter(d.room for d in await svc.storage.devices(svc.adapter.connected))
            return RoomList(rooms=[Room(name=name, device_count=counts[name]) for name in sorted(counts)])
        return await respond(run)

    @server.tool(annotations=read)
    async def list_devices(
        query: Annotated[str, Field(max_length=80, description="Case-insensitive substring of the device name.")] | None = None,
        room: RoomName | None = None,
        kind: DeviceKind | None = None,
    ) -> Annotated[CallToolResult, MCPResponse[DeviceList]]:
        """Find devices with all endpoints and on_off capabilities. kind matches any endpoint; room matches exactly."""
        async def run(svc):
            connected = svc.adapter.connected
            devices = await svc.storage.devices(connected)
            return DeviceList(devices=[
                device_state(d, connected) for d in devices
                if (query is None or query.casefold() in d.name.casefold())
                and (room is None or room == d.room)
                and (kind is None or any(ep.kind == kind for ep in d.endpoints))
            ])
        return await respond(run)

    @server.tool(annotations=read)
    async def get_device_state(device_id: DeviceId) -> Annotated[CallToolResult, MCPResponse[DeviceState]]:
        """Get last reported device state. stale=true indicates unavailable device/controller; this is not a live read."""
        async def run(svc):
            return device_state(await svc.get_device(device_id), svc.adapter.connected)
        return await respond(run)

    @server.tool(annotations=write)
    async def set_device_power(
        device_id: DeviceId, endpoint_id: EndpointId, on: StrictBool,
    ) -> Annotated[CallToolResult, MCPResponse[DevicePowerResult]]:
        """Set one on_off-capable channel to explicit on=true/off=false. Never retry unconfirmed commands automatically."""
        async def run(svc):
            device = await svc.set_device_power(device_id, endpoint_id, on)
            return DevicePowerResult(
                device_id=device_id, endpoint_id=endpoint_id, confirmed_power=on,
                device=device_state(device, svc.adapter.connected),
            )
        return await respond(run)

    @server.tool(annotations=write)
    async def set_room_power(
        room: RoomName, kind: PowerKind, on: StrictBool,
    ) -> Annotated[CallToolResult, MCPResponse[RoomPowerResult]]:
        """Set matching room channels. kind is required: light/outlet/switch/all. all includes outlets. Returns each channel's result; no rollback."""
        return await respond(lambda svc: svc.set_room_power(room, kind, on))

    return server
