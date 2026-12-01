from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Endpoint(BaseModel):
    id: int
    name: str
    kind: Literal["light", "outlet", "switch", "sensor", "other"] = "other"
    on_off: bool = False
    power: bool | None = None


class Device(BaseModel):
    id: str
    name: str
    room: str = "Без комнаты"
    vendor: str = "Matter"
    product: str = "Устройство Matter"
    available: bool = False
    endpoints: list[Endpoint] = Field(default_factory=list)


class DeviceEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=80)
    room: str = Field(default="Без комнаты", min_length=1, max_length=60)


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


class Operation(BaseModel):
    id: str
    state: Literal["pending", "succeeded", "failed", "uncertain"]
    message: str
    device_id: str | None = None
    created_at: str


class AdapterError(Exception):
    def __init__(self, message: str, status: int = 503):
        super().__init__(message)
        self.message = message
        self.status = status
