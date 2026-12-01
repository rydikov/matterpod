"""Structured MCP outputs; existing REST models remain unchanged."""

from typing import Generic, Literal, TypeVar

from pydantic import BaseModel, Field

from .models import ControlErrorInfo, Device

T = TypeVar("T")


class MCPResponse(BaseModel, Generic[T]):
    mode: Literal["real", "demo"]
    controller_connected: bool
    data: T | None = None
    error: ControlErrorInfo | None = None


class SystemStatus(BaseModel):
    name: str = "MatterPod"
    device_count: int


class DeviceState(Device):
    stale: bool = Field(description="True if the controller or device is unavailable; power may be outdated.")
    state_source: Literal["last_reported"] = "last_reported"


class DeviceList(BaseModel):
    devices: list[DeviceState]


class Room(BaseModel):
    name: str
    device_count: int


class RoomList(BaseModel):
    rooms: list[Room]


class DevicePowerResult(BaseModel):
    device_id: str
    endpoint_id: int
    confirmed_power: bool
    device: DeviceState
