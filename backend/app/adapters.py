import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from types import SimpleNamespace
from typing import Any, Protocol

from .models import AdapterError, Device, Endpoint, LightSetting, LightSettingName
from .storage import Storage

ChangeCallback = Callable[[], Awaitable[None]]
logger = logging.getLogger("matterpod.adapter")
LEVEL_CONTROL = 8
COLOR_CONTROL = 0x300
LIGHT_ATTRIBUTES = {LEVEL_CONTROL: (0, 2, 3), COLOR_CONTROL: (7, 8, 16395, 16396, 65532)}


class MatterAdapter(Protocol):
    connected: bool
    async def start(self, changed: ChangeCallback) -> None: ...
    async def stop(self) -> None: ...
    def devices(self) -> list[Device]: ...
    async def commission(self, code: str) -> str: ...
    async def power(self, node_id: str, endpoint: int, on: bool) -> None: ...
    async def set_light_setting(self, node_id: str, endpoint: int, setting: LightSettingName, value: int) -> None: ...
    async def remove(self, node_id: str) -> None: ...


class DemoAdapter:
    connected = False

    def __init__(self, storage: Storage, delay: float = 1.2):
        self.storage = storage
        self.delay = delay
        self.nodes: dict[str, Device] = {}

    async def start(self, changed: ChangeCallback):
        self.changed = changed
        saved = await self.storage.setting("demo_nodes")
        if saved is None:
            seeds = [
                Device(id="101", name="Орбитальный свет", room="Гостиная", vendor="MatterPod", product="Ambient Light", available=True,
                       endpoints=[Endpoint(id=1, name="Основной свет", kind="light", on_off=True, power=True)]),
                Device(id="102", name="Рабочая станция", room="Кабинет", vendor="MatterPod", product="Smart Plug", available=True,
                       endpoints=[Endpoint(id=2, name="Питание", kind="outlet", on_off=True, power=False)]),
                Device(id="103", name="Ночной спутник", room="Спальня", vendor="MatterPod", product="Bedside Light", available=True,
                       endpoints=[Endpoint(id=1, name="Основной свет", kind="light", on_off=True, power=False)]),
                Device(id="104", name="Климатический сенсор", room="Гостиная", vendor="MatterPod", product="Room Sensor", available=False,
                       endpoints=[Endpoint(id=1, name="Сенсор", kind="sensor")]),
            ]
            saved = [d.model_dump() for d in seeds]
        seeded = await self.storage.setting("demo_color_temperature_light_seeded")
        # The product check covers interruption after saving the fixture and before saving the marker.
        if not seeded and saved and not any(d.get("product") == "Color Temperature Light" for d in saved):
            node_id = str(max(109, *(int(d["id"]) for d in saved)) + 1)
            saved.append(Device(
                id=node_id, name="Северное сияние", room="Кухня", vendor="MatterPod",
                product="Color Temperature Light", available=True,
                endpoints=[Endpoint(id=1, name="Основной свет", kind="light", on_off=True, power=False,
                                    brightness=LightSetting(value=65, minimum=1, maximum=100),
                                    color_temperature=LightSetting(value=3000, minimum=2200, maximum=6500))],
            ).model_dump())
        self.nodes = {d["id"]: Device.model_validate(d) for d in saved}
        self.connected = True
        await self._persist()
        if not seeded:
            await self.storage.set_setting("demo_color_temperature_light_seeded", True)

    def devices(self):
        return list(self.nodes.values())

    async def _persist(self):
        await self.storage.set_setting("demo_nodes", [d.model_dump() for d in self.nodes.values()])
        await self.changed()

    async def stop(self):
        self.connected = False

    async def commission(self, code: str):
        await asyncio.sleep(self.delay)
        if code == "00000000000":
            raise AdapterError("Устройство не найдено. Откройте окно сопряжения и попробуйте ещё раз.", 400)
        node_id = str(max([100, *[int(n) for n in self.nodes]]) + 1)
        self.nodes[node_id] = Device(id=node_id, name="Новый свет", available=True, vendor="MatterPod", product="Demo Light",
                                    endpoints=[Endpoint(id=3, name="Основной свет", kind="light", on_off=True, power=False)])
        await self._persist()
        return node_id

    async def power(self, node_id: str, endpoint: int, on: bool):
        await asyncio.sleep(self.delay / 3)
        for ep in self.nodes[node_id].endpoints:
            if ep.id == endpoint:
                ep.power = on
        await self._persist()

    async def set_light_setting(self, node_id: str, endpoint: int, setting: LightSettingName, value: int):
        await asyncio.sleep(self.delay / 3)
        channel = next(ep for ep in self.nodes[node_id].endpoints if ep.id == endpoint)
        getattr(channel, setting).value = value
        await self._persist()

    async def remove(self, node_id: str):
        await asyncio.sleep(self.delay / 3)
        self.nodes.pop(node_id, None)
        await self._persist()


def matter_int(value, minimum, maximum):
    # The SDK also supplies uint and bitmap subclasses of int.
    return int(value) if isinstance(value, int) and not isinstance(value, bool) and minimum <= value <= maximum else None


def normalize_node(data: Any) -> Device:
    """Map raw Matter attributes; do not assume a fixed application endpoint."""
    attrs = data.attributes
    endpoint_ids = sorted({int(path.split("/")[0]) for path in attrs if path.split("/")[0].isdigit()} - {0})
    endpoints = []
    light_types = {0x100, 0x101, 0x10C, 0x10D}
    outlet_types = {0x10A, 0x10B}
    for endpoint in endpoint_ids:
        prefix = f"{endpoint}/"
        types = attrs.get(f"{endpoint}/29/0", [])
        type_ids = {t.get("deviceType", t.get("0")) for t in types if isinstance(t, dict)}
        clusters = attrs.get(f"{endpoint}/29/1", [])
        supported = 6 in clusters or any(path.startswith(f"{prefix}6/") for path in attrs)
        if type_ids & light_types:
            kind = "light"
        elif type_ids & outlet_types:
            kind = "outlet"
        elif supported:
            kind = "switch"
        elif any(c in clusters for c in (1024, 1026, 1029, 1030)):
            kind = "sensor"
        else:
            kind = "other"
        # Don't show structural-only endpoints (aggregators / bridged node roots).
        if not supported and kind == "other" and type_ids and type_ids <= {0xE, 0x13}:
            continue
        power = attrs.get(f"{endpoint}/6/0")
        brightness = color_temperature = None
        if kind == "light" and LEVEL_CONTROL in clusters:
            level = matter_int(attrs.get(f"{prefix}8/0"), 1, 254)
            low = matter_int(attrs.get(f"{prefix}8/2"), 1, 254) or 1
            high = matter_int(attrs.get(f"{prefix}8/3"), low, 254) or 254
            brightness = LightSetting(value=max(1, round(level * 100 / 254)) if level is not None else None,
                                      minimum=max(1, round(low * 100 / 254)), maximum=round(high * 100 / 254) or 1)
        if kind == "light" and COLOR_CONTROL in clusters:
            features = matter_int(attrs.get(f"{prefix}768/65532"), 0, 0xFFFFFFFF)
            color_mode = attrs.get(f"{prefix}768/8")
            warm = matter_int(attrs.get(f"{prefix}768/16396"), 1, 65279)
            cool = matter_int(attrs.get(f"{prefix}768/16395"), 1, 65279)
            supports_temperature = features is None or features & 0x10
            if supports_temperature and warm is not None and cool is not None and cool <= warm:
                mireds = matter_int(attrs.get(f"{prefix}768/7"), cool, warm) if color_mode in (None, 2) else None
                color_temperature = LightSetting(value=round(1_000_000 / mireds) if mireds is not None else None,
                                                 minimum=round(1_000_000 / warm), maximum=round(1_000_000 / cool))
        endpoints.append(Endpoint(id=endpoint, name=attrs.get(f"{endpoint}/57/5") or f"Канал {endpoint}", kind=kind,
                                  on_off=supported, power=power if isinstance(power, bool) else None,
                                  brightness=brightness, color_temperature=color_temperature))
    return Device(id=str(data.node_id), name=attrs.get("0/40/5") or attrs.get("0/40/3") or f"Matter {data.node_id}",
                  vendor=attrs.get("0/40/1") or "Matter", product=attrs.get("0/40/3") or "Устройство Matter",
                  available=data.available, endpoints=endpoints)


class RealMatterAdapter:
    connected = False

    def __init__(self, url: str):
        self.url = url
        self.client = None
        self.runner = None
        self.refresh_task = None
        self.dirty = False

    async def start(self, changed: ChangeCallback):
        self.changed = changed
        self.runner = asyncio.create_task(self._run())

    def devices(self):
        if not self.client:
            return []
        result = []
        for node in self.client.get_nodes():
            # OHF updates typed endpoint clusters on subscription reports, not
            # node_data.attributes. Read the live model to avoid stale switches.
            attrs = {}
            for endpoint_id, endpoint in node.endpoints.items():
                prefix = str(endpoint_id)
                attrs[f"{prefix}/29/1"] = list(endpoint.clusters)
                types = endpoint.get_attribute_value(29, 0) or []
                attrs[f"{prefix}/29/0"] = [{"deviceType": t.deviceType} for t in types]
                if endpoint.has_cluster(6):
                    attrs[f"{prefix}/6/0"] = endpoint.get_attribute_value(6, 0)
                for cluster_id, attributes in LIGHT_ATTRIBUTES.items():
                    if endpoint.has_cluster(cluster_id):
                        for attribute in attributes:
                            if cluster_id == COLOR_CONTROL and attribute in (8, 65532) and not endpoint.has_attribute(cluster_id, attribute):
                                # The SDK supplies zero defaults for both attributes even when absent.
                                continue
                            attrs[f"{prefix}/{cluster_id}/{attribute}"] = endpoint.get_attribute_value(cluster_id, attribute)
                if endpoint.has_cluster(57):
                    attrs[f"{prefix}/57/5"] = endpoint.get_attribute_value(57, 5)
                if endpoint_id == 0:
                    for attribute in (1, 3, 5):
                        attrs[f"0/40/{attribute}"] = endpoint.get_attribute_value(40, attribute)
            result.append(normalize_node(SimpleNamespace(node_id=node.node_id, available=node.available, attributes=attrs)))
        return result

    def _event(self, event, data):
        # Coalesce attribute bursts into one DB update / SSE snapshot.
        self.dirty = True
        if self.refresh_task is None or self.refresh_task.done():
            self.refresh_task = asyncio.create_task(self._refresh())

    async def _refresh(self):
        while self.dirty:
            self.dirty = False
            await asyncio.sleep(0.1)
            await self.changed()

    async def _run(self):
        import aiohttp
        from matter_server.client import MatterClient

        delay = 1
        while True:
            listener = None
            ready_task = None
            try:
                async with aiohttp.ClientSession() as session:
                    self.client = MatterClient(self.url, session)
                    self.client.subscribe_events(self._event)
                    ready = asyncio.Event()
                    listener = asyncio.create_task(self.client.start_listening(ready))
                    ready_task = asyncio.create_task(ready.wait())
                    done, _ = await asyncio.wait([listener, ready_task], timeout=20, return_when=asyncio.FIRST_COMPLETED)
                    if listener in done:
                        await listener
                        raise ConnectionError("Matter disconnected during initialization")
                    if not ready.is_set():
                        raise TimeoutError("Matter initialization timeout")
                    self.connected = True
                    delay = 1
                    await self.changed()
                    logger.info("Matter controller connected; subscriptions ready.")
                    await listener
                    logger.warning("Matter connection closed; retrying in %s s.", delay)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Never log exception payloads: commissioning failures can contain codes.
                logger.warning("Matter connection unavailable (%s); retrying in %s s.", type(exc).__name__, delay)
            finally:
                self.connected = False
                for task in (listener, ready_task):
                    if task:
                        task.cancel()
                        with suppress(asyncio.CancelledError, Exception):
                            await task
                self.client = None
                await self.changed()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)

    async def stop(self):
        if self.runner:
            self.runner.cancel()
            with suppress(asyncio.CancelledError):
                await self.runner
        if self.refresh_task:
            self.refresh_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.refresh_task

    def _client(self):
        if not self.connected or self.client is None:
            raise AdapterError("Нет соединения с Matter-контроллером.", 503, "controller_unavailable")
        return self.client

    async def commission(self, code: str):
        result = await self._client().commission_with_code(code, network_only=True)
        await self.changed()
        return str(result.node_id)

    async def power(self, node_id: str, endpoint: int, on: bool):
        from chip.clusters import Objects as Clusters

        client = self._client()
        command = Clusters.OnOff.Commands.On() if on else Clusters.OnOff.Commands.Off()
        await client.send_device_command(int(node_id), endpoint, command, interaction_timeout_ms=10000)
        path = f"{endpoint}/6/0"
        values = await client.read_attribute(int(node_id), path)
        if values.get(path) is not on:
            raise AdapterError("Устройство не подтвердило новое состояние. Обновите данные.", 504, "command_unconfirmed")
        client.get_node(int(node_id)).update_attribute(path, values[path])
        await self.changed()

    async def set_light_setting(self, node_id: str, endpoint: int, setting: LightSettingName, value: int):
        from chip.clusters import Objects as Clusters

        client = self._client()
        node = client.get_node(int(node_id))
        channel = node.endpoints[endpoint]
        if setting == "brightness":
            low = matter_int(channel.get_attribute_value(LEVEL_CONTROL, 2), 1, 254) or 1
            high = matter_int(channel.get_attribute_value(LEVEL_CONTROL, 3), low, 254) or 254
            level = (value * 254 + 50) // 100
            expected = max(low, min(high, level))
            execute_if_off = Clusters.LevelControl.Bitmaps.OptionsBitmap.kExecuteIfOff
            command = Clusters.LevelControl.Commands.MoveToLevel(
                level=expected, transitionTime=0, optionsMask=execute_if_off, optionsOverride=execute_if_off,
            )
            path = f"{endpoint}/8/0"
        else:
            cool = matter_int(channel.get_attribute_value(COLOR_CONTROL, 16395), 1, 65279)
            warm = matter_int(channel.get_attribute_value(COLOR_CONTROL, 16396), 1, 65279)
            if cool is None or warm is None or cool > warm:
                raise AdapterError("Диапазон цветовой температуры недоступен.", 409, "setting_unavailable")
            expected = max(cool, min(warm, round(1_000_000 / value)))
            execute_if_off = Clusters.ColorControl.Bitmaps.OptionsBitmap.kExecuteIfOff
            command = Clusters.ColorControl.Commands.MoveToColorTemperature(
                colorTemperatureMireds=expected, transitionTime=0, optionsMask=execute_if_off, optionsOverride=execute_if_off,
            )
            path = f"{endpoint}/768/7"
        await client.send_device_command(int(node_id), endpoint, command, interaction_timeout_ms=10000)
        values = await client.read_attribute(int(node_id), path)
        if matter_int(values.get(path), 1, 65279) != expected:
            raise AdapterError("Устройство не подтвердило новое значение.", 504, "command_unconfirmed")
        node.update_attribute(path, values[path])
        await self.changed()

    async def remove(self, node_id: str):
        await self._client().remove_node(int(node_id))
        await self.changed()
