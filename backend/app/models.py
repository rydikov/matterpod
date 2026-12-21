from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

DeviceKind = Literal["light", "outlet", "switch", "sensor", "other"]
PowerKind = Literal["light", "outlet", "switch", "all"]
LightSettingName = Literal["brightness", "color_temperature"]


class LightSetting(BaseModel):
    value: int | None = None
    minimum: int
    maximum: int


class Endpoint(BaseModel):
    id: int
    name: str
    kind: DeviceKind = "other"
    on_off: bool = False
    power: bool | None = None
    brightness: LightSetting | None = None
    color_temperature: LightSetting | None = None


class Device(BaseModel):
    id: str
    name: str
    room: str = "Без комнаты"
    vendor: str = "Matter"
    product: str = "Устройство Matter"
    available: bool = False
    endpoints: list[Endpoint] = Field(default_factory=list)
    bridge_id: str | None = None
    bridge_endpoint_id: int | None = None


class Bridge(BaseModel):
    id: str
    name: str
    available: bool = False


class DeviceEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=80)
    room: str = Field(default="Без комнаты", min_length=1, max_length=60)


class SatelliteEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=80)
    room: str = Field(min_length=1, max_length=60)


class CommissionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, max_length=128, repr=False)

    @field_validator("code")
    @classmethod
    def validate_code(cls, value: str) -> str:
        value = value.strip()
        if value.startswith("MT:"):
            if not 6 <= len(value) <= 128 or any(c not in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ-. $/+%:*" for c in value):
                raise ValueError("Неверный формат Matter QR-кода")
            return value
        value = value.replace("-", "").replace(" ", "")
        if len(value) not in (11, 21) or not value.isascii() or not value.isdigit():
            raise ValueError("Введите 11 или 21 цифру Matter-кода либо строку MT:…")
        return value


class PowerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    on: bool


class LightSettingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    setting: LightSettingName
    value: int = Field(ge=1, le=1_000_000)


class Operation(BaseModel):
    id: str
    state: Literal["pending", "succeeded", "failed", "uncertain"]
    message: str
    device_id: str | None = None
    bridge_id: str | None = None
    created_at: str


class AdapterError(Exception):
    def __init__(self, message: str, status: int = 503, code: str = "adapter_error"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


class ControlErrorInfo(BaseModel):
    code: str
    message: str


class ChannelPowerResult(BaseModel):
    device_id: str
    endpoint_id: int
    success: bool
    confirmed_power: bool | None = None
    error: ControlErrorInfo | None = None
    device_name: str | None = None
    endpoint_name: str | None = None


class RoomPowerResult(BaseModel):
    room: str
    kind: PowerKind
    on: bool
    matched: int
    succeeded: int
    failed: int
    results: list[ChannelPowerResult]
