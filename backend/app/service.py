"""Application operations shared by the REST and MCP transports."""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from .adapters import MatterAdapter
from .models import (
    AdapterError,
    ChannelPowerResult,
    ControlErrorInfo,
    Device,
    Endpoint,
    LightSettingName,
    Operation,
    PowerKind,
    RoomPowerResult,
)
from .storage import Storage

POWER_TIMEOUT_SECONDS = 15
logger = logging.getLogger("matterpod")

COMMISSION_FAILURE_MESSAGES = {
    "not-discovered": "Matter-сервер не обнаружил устройство. Проверьте сеть и откройте окно совместного доступа.",
    "passcode-mismatch": "Устройство отклонило код подключения. Получите новый код и попробуйте ещё раз.",
    "invalid-payload": "Matter-сервер не смог прочитать код подключения. Проверьте код.",
    "attestation-rejected": "Matter-сервер отклонил сертификаты устройства. Проверьте журнал Matter-сервера.",
    "timeout": "Время подключения истекло. Проверьте список устройств и доступность устройства в сети.",
    "other": "Не удалось подтвердить подключение. Проверьте список устройств и журнал Matter-сервера.",
}


class Service:
    def __init__(self, storage: Storage, adapter: MatterAdapter, mode: str):
        self.storage = storage
        self.adapter = adapter
        self.mode = mode
        self.lock = asyncio.Lock()
        self.listeners: set[asyncio.Queue] = set()
        self.jobs: dict[str, asyncio.Task] = {}
        self._power_slots = asyncio.Semaphore(4)
        self._power_locks: dict[tuple[str, int], asyncio.Lock] = {}

    async def snapshot(self):
        devices, bridges = await self.storage.catalog(self.adapter.connected)
        return {
            "status": {"mode": self.mode, "connected": self.adapter.connected, "name": "MatterPod"},
            "devices": [d.model_dump() for d in devices],
            "bridges": [bridge.model_dump() for bridge in bridges],
            "operations": [o.model_dump() for o in await self.storage.operations()],
        }

    async def publish(self):
        if not self.listeners:
            return
        payload = await self.snapshot()
        for queue in tuple(self.listeners):
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(payload)

    async def changed(self):
        async with self.lock:
            if self.adapter.connected:
                await self.storage.sync(self.adapter.devices(), self.adapter.bridges())
            await self.publish()

    async def get_device(self, node_id: str) -> Device:
        device = await self.storage.device(node_id, self.adapter.connected)
        if device is not None:
            return device
        raise AdapterError("Устройство не найдено.", 404, "device_not_found")

    def require_connection(self):
        if not self.adapter.connected:
            raise AdapterError(
                "Нет соединения с Matter-контроллером. Дождитесь восстановления.",
                503, "controller_unavailable",
            )

    async def set_device_power(self, node_id: str, endpoint: int, on: bool) -> Device:
        async def apply(target: Endpoint | None):
            if target is None or not target.on_off:
                raise AdapterError("Этот канал не поддерживает включение и выключение.", 400, "unsupported_endpoint")
            await self.adapter.power(node_id, endpoint, on)

        return await self._control_channel(node_id, endpoint, apply)

    async def set_light_setting(self, node_id: str, endpoint: int, setting: LightSettingName, value: int) -> Device:
        async def apply(target: Endpoint | None):
            supported = getattr(target, setting) if target is not None else None
            if supported is None:
                raise AdapterError("Этот канал не поддерживает такую регулировку света.", 400, "unsupported_endpoint")
            if not supported.minimum <= value <= supported.maximum:
                raise AdapterError(f"Укажите значение от {supported.minimum} до {supported.maximum}.", 422, "setting_out_of_range")
            await self.adapter.set_light_setting(node_id, endpoint, setting, value)

        return await self._control_channel(node_id, endpoint, apply)

    async def _control_channel(self, node_id: str, endpoint: int, apply: Callable[[Endpoint | None], Awaitable[None]]) -> Device:
        self.require_connection()
        # Serialize commands for one channel, including commands from the web UI.
        channel_lock = self._power_locks.setdefault((node_id, endpoint), asyncio.Lock())
        async with channel_lock, self._power_slots:
            self.require_connection()
            device = await self.get_device(node_id)
            if not device.available:
                raise AdapterError(
                    "Устройство недоступно. Проверьте питание и подключение к сети.",
                    409, "device_unavailable",
                )
            target = next((ep for ep in device.endpoints if ep.id == endpoint), None)
            try:
                await asyncio.wait_for(apply(target), POWER_TIMEOUT_SECONDS)
            except AdapterError:
                raise
            except TimeoutError:
                raise AdapterError(
                    "Нет подтверждения команды. Проверьте состояние устройства.",
                    504, "command_timeout",
                ) from None
            except asyncio.CancelledError:
                # OHF cancels pending futures on disconnect. Preserve actual task
                # cancellation (client cancellation / server shutdown), however.
                if asyncio.current_task().cancelling():
                    raise
                raise AdapterError(
                    "Соединение прервано до подтверждения команды.",
                    504, "command_unconfirmed",
                ) from None
            except Exception:
                raise AdapterError(
                    "Нет подтверждения команды. Проверьте состояние устройства.",
                    504, "command_unconfirmed",
                ) from None
            # Both adapters publish confirmed changes via changed().
            try:
                return await self.get_device(node_id)
            except Exception:
                raise AdapterError(
                    "Нет подтверждения команды. Проверьте состояние устройства.",
                    504, "command_unconfirmed",
                ) from None

    async def set_room_power(self, room: str, kind: PowerKind, on: bool) -> RoomPowerResult:
        self.require_connection()
        async with self.lock:
            devices = await self.storage.devices(self.adapter.connected)
        members = [device for device in devices if device.room == room]
        if not members:
            raise AdapterError("Комната не найдена. Используйте название из list_rooms.", 404, "room_not_found")
        # Resolve targets once. New arrivals / room edits don't expand this call.
        targets = [
            (device, ep)
            for device in members for ep in device.endpoints
            if ep.on_off and (kind == "all" or ep.kind == kind)
        ]
        if not targets:
            raise AdapterError("В комнате нет подходящих управляемых каналов.", 400, "no_matching_endpoints")

        async def apply(device: Device, endpoint: Endpoint) -> ChannelPowerResult:
            error = None
            try:
                await self.set_device_power(device.id, endpoint.id, on)
            except AdapterError as exc:
                error = ControlErrorInfo(code=exc.code, message=exc.message)
            except Exception:
                logger.exception("Room power command failed")
                error = ControlErrorInfo(
                    code="command_unconfirmed", message="Не удалось подтвердить результат команды.",
                )
            return ChannelPowerResult(
                device_id=device.id, endpoint_id=endpoint.id,
                device_name=device.name, endpoint_name=endpoint.name,
                success=error is None, confirmed_power=on if error is None else None, error=error,
            )

        results = await asyncio.gather(*(apply(*target) for target in targets))
        succeeded = sum(result.success for result in results)
        return RoomPowerResult(
            room=room, kind=kind, on=on, matched=len(results),
            succeeded=succeeded, failed=len(results) - succeeded, results=results,
        )

    async def commission(self, operation: Operation, code: str):
        try:
            node = await asyncio.wait_for(self.adapter.commission(code), 210)
            operation.state = "succeeded"
            if node.is_bridge:
                operation.bridge_id = node.node_id
                operation.message = "Мост подключён. Задайте названия и комнаты устройств в разделе «Устройства»."
            else:
                operation.device_id = node.node_id
                operation.message = "Устройство подключено. Задайте название и комнату."
        except AdapterError as exc:
            operation.state = "failed"
            operation.message = exc.message
        except asyncio.CancelledError:
            operation.state = "uncertain"
            operation.message = "Соединение прервано. После восстановления проверьте список устройств перед повторным добавлением."
        except Exception as exc:
            reason = getattr(exc, "reason", None)
            message = COMMISSION_FAILURE_MESSAGES.get(reason) if isinstance(reason, str) else None
            if message is not None:
                logger.warning("Commissioning ended (%s, %s)", type(exc).__name__, reason)
            else:
                logger.warning("Commissioning ended (%s)", type(exc).__name__)
            operation.state = "uncertain"
            operation.message = message or "Не удалось подтвердить подключение. Проверьте список устройств, код и окно совместного доступа."
        finally:
            code = ""
            try:
                try:
                    await self.storage.save_operation(operation)
                except Exception as exc:
                    logger.warning("Commissioning result save failed (%s)", type(exc).__name__)
                    await self.storage.save_operation(operation)
            except Exception as exc:
                logger.warning("Commissioning result recovery failed (%s)", type(exc).__name__)
            finally:
                try:
                    await self.changed()
                except Exception as exc:
                    logger.warning("Commissioning state refresh failed (%s)", type(exc).__name__)
                finally:
                    self.jobs.pop(operation.id, None)
