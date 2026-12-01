"""Application operations shared by the REST and MCP transports."""

import asyncio
import logging

from .adapters import MatterAdapter
from .models import (
    AdapterError,
    ChannelPowerResult,
    ControlErrorInfo,
    Device,
    Operation,
    PowerKind,
    RoomPowerResult,
)
from .storage import Storage

POWER_TIMEOUT_SECONDS = 15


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

    async def get_device(self, node_id: str) -> Device:
        for device in await self.storage.devices(self.adapter.connected):
            if device.id == node_id:
                return device
        raise AdapterError("Устройство не найдено.", 404, "device_not_found")

    def require_connection(self):
        if not self.adapter.connected:
            raise AdapterError(
                "Нет соединения с Matter-контроллером. Дождитесь восстановления.",
                503, "controller_unavailable",
            )

    async def set_device_power(self, node_id: str, endpoint: int, on: bool) -> Device:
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
            if target is None or not target.on_off:
                raise AdapterError(
                    "Этот канал не поддерживает включение и выключение.",
                    400, "unsupported_endpoint",
                )
            try:
                await asyncio.wait_for(self.adapter.power(node_id, endpoint, on), POWER_TIMEOUT_SECONDS)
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
            return await self.get_device(node_id)

    async def set_room_power(self, room: str, kind: PowerKind, on: bool) -> RoomPowerResult:
        self.require_connection()
        async with self.lock:
            devices = await self.storage.devices(self.adapter.connected)
        members = [device for device in devices if device.room == room]
        if not members:
            raise AdapterError("Комната не найдена. Используйте название из list_rooms.", 404, "room_not_found")
        # Resolve targets once. New arrivals / room edits don't expand this call.
        targets = [
            (device.id, ep.id)
            for device in members for ep in device.endpoints
            if ep.on_off and (kind == "all" or ep.kind == kind)
        ]
        if not targets:
            raise AdapterError("В комнате нет подходящих управляемых каналов.", 400, "no_matching_endpoints")

        async def apply(node_id: str, endpoint: int) -> ChannelPowerResult:
            try:
                await self.set_device_power(node_id, endpoint, on)
                return ChannelPowerResult(
                    device_id=node_id, endpoint_id=endpoint, success=True, confirmed_power=on,
                )
            except AdapterError as exc:
                return ChannelPowerResult(
                    device_id=node_id, endpoint_id=endpoint, success=False,
                    error=ControlErrorInfo(code=exc.code, message=exc.message),
                )
            except Exception:
                logging.getLogger("matterpod").exception("Room power command failed")
                return ChannelPowerResult(
                    device_id=node_id, endpoint_id=endpoint, success=False,
                    error=ControlErrorInfo(code="internal_error", message="Не удалось подтвердить результат команды."),
                )

        results = await asyncio.gather(*(apply(*target) for target in targets))
        succeeded = sum(result.success for result in results)
        return RoomPowerResult(
            room=room, kind=kind, on=on, matched=len(results),
            succeeded=succeeded, failed=len(results) - succeeded, results=results,
        )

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
            logging.getLogger("matterpod").warning("Commissioning ended (%s)", type(exc).__name__)
            operation.state = "uncertain"
            operation.message = "Не удалось подтвердить подключение. Проверьте список устройств, код и окно совместного доступа."
        finally:
            code = ""
            await self.storage.save_operation(operation)
            await self.changed()
            self.jobs.pop(operation.id, None)
