import asyncio

import httpx
from aiohttp import web

from backend.app.adapters import RealMatterAdapter
from backend.app.main import create_app
from backend.app.models import Bridge, Device, DeviceEdit, Endpoint
from backend.app.storage import Storage


async def eventually(predicate, timeout=5):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


async def test_real_python_client_over_websocket(tmp_path, caplog):
    """Exercise the installed OHF client, wire commands, events and reconnection."""
    from matter_server.common.const import SCHEMA_VERSION

    node = {
        "node_id": 9007199254740993,
        "date_commissioned": "2026-12-01T10:00:00+00:00",
        "last_interview": "2026-12-01T10:00:00+00:00", "interview_version": 6,
        "available": True, "is_bridge": False,
        "attributes": {
            "0/29/0": [{"deviceType": 22, "revision": 1}], "0/29/1": [40],
            "0/40/1": "Test vendor", "0/40/3": "Test light",
            "3/29/0": [{"deviceType": 0x10C, "revision": 1}], "3/29/1": [6, 8, 768], "3/6/0": False,
            "3/8/0": 127, "3/8/2": 1, "3/8/3": 254,
            "3/768/7": 250, "3/768/16395": 200, "3/768/16396": 500,
        },
    }
    sockets = []
    commands = []
    nodes = []
    allow_connection = True
    rejected_code = "12345678901"

    async def websocket(request):
        if not allow_connection:
            return web.Response(status=503)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        sockets.append(ws)
        await ws.send_json({"fabric_id": 1, "compressed_fabric_id": 1, "schema_version": SCHEMA_VERSION,
                            "min_supported_schema_version": 1, "sdk_version": "test", "wifi_credentials_set": False,
                            "thread_credentials_set": False, "bluetooth_enabled": False})
        async for msg in ws:
            if msg.type != web.WSMsgType.TEXT:
                continue
            command = msg.json()
            commands.append(command)
            name = command["command"]
            args = command.get("args", {})
            result = None
            if name == "start_listening":
                result = nodes
            elif name == "commission_with_code":
                assert args["network_only"] is True
                if args["code"] == rejected_code:
                    await ws.send_json({
                        "message_id": command["message_id"], "error_code": 1,
                        "details": f"Attestation failed for {rejected_code}", "reason": "attestation-rejected",
                    })
                    continue
                nodes.append(node)
                await ws.send_json({"event": "node_added", "data": node})
                result = node
            elif name == "device_command":
                assert args["endpoint_id"] == 3
                if args["cluster_id"] == 8:
                    path = "3/8/0"
                    assert args["command_name"] == "MoveToLevel"
                    assert args["payload"] == {"level": 191, "transitionTime": 0, "optionsMask": 1, "optionsOverride": 1}
                    value = 191
                elif args["cluster_id"] == 768:
                    path = "3/768/7"
                    assert args["command_name"] == "MoveToColorTemperature"
                    assert args["payload"] == {"colorTemperatureMireds": 400, "transitionTime": 0, "optionsMask": 1, "optionsOverride": 1}
                    value = 400
                else:
                    assert args["cluster_id"] == 6
                    path, value = "3/6/0", args["command_name"].lower() == "on"
                node["attributes"][path] = value
                await ws.send_json({"event": "attribute_updated", "data": [node["node_id"], path, value]})
            elif name == "read_attribute":
                path = args["attribute_path"]
                result = {path: node["attributes"][path]}
            elif name == "remove_node":
                nodes.clear()
                await ws.send_json({"event": "node_removed", "data": node["node_id"]})
            else:
                raise AssertionError(name)
            await ws.send_json({"message_id": command["message_id"], "result": result})
        return ws

    server = web.Application()
    server.router.add_get("/ws", websocket)
    runner = web.AppRunner(server)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    app = create_app(data_dir=tmp_path, mode="real", adapter_factory=lambda _: RealMatterAdapter(f"ws://127.0.0.1:{port}/ws"))
    try:
        async with app.router.lifespan_context(app):
            svc = app.state.service
            await eventually(lambda: svc.adapter.connected)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                assert (await client.get("/api/devices")).json() == []
                rejected = await client.post("/api/commission", json={"code": rejected_code})
                assert rejected.status_code == 202
                await eventually(lambda: not svc.jobs)
                failure = (await client.get(f"/api/operations/{rejected.json()['id']}")).json()
                assert failure["state"] == "uncertain"
                assert "отклонил сертификаты" in failure["message"]
                assert "attestation-rejected" in caplog.text
                assert rejected_code not in caplog.text
                assert rejected_code not in (await client.get("/api/state")).text

                response = await client.post("/api/commission", json={"code": "34970112332"})
                assert response.status_code == 202
                await eventually(lambda: not svc.jobs)
                snapshot = (await client.get("/api/state")).json()
                assert snapshot["operations"][0]["state"] == "succeeded"
                assert snapshot["devices"][0]["id"] == str(node["node_id"])
                path = f'/api/devices/{node["node_id"]}'
                channel = snapshot["devices"][0]["endpoints"][0]
                assert channel["kind"] == "light" and channel["brightness"]["value"] == 50
                assert channel["color_temperature"] == {"value": 4000, "minimum": 2000, "maximum": 5000}
                for setting, value in (("brightness", 75), ("color_temperature", 2500)):
                    changed = await client.post(path + "/endpoints/3/light", json={"setting": setting, "value": value})
                    assert changed.status_code == 200, changed.text
                    channel = changed.json()["endpoints"][0]
                    assert channel[setting]["value"] == value and channel["power"] is False
                response = await client.post(path + "/endpoints/3/power", json={"on": True})
                assert response.status_code == 200, response.text
                assert response.json()["endpoints"][0]["power"] is True
                await client.patch(path, json={"name": "Сохраняемое имя", "room": "Гостиная"})
                # Simulate an external controller changing the state.
                node["attributes"]["3/6/0"] = False
                await sockets[-1].send_json({"event": "attribute_updated", "data": [node["node_id"], "3/6/0", False]})
                await asyncio.sleep(0.2)
                assert (await client.get("/api/devices")).json()[0]["endpoints"][0]["power"] is False
                allow_connection = False
                await sockets[-1].close()
                await eventually(lambda: not svc.adapter.connected)
                snapshot = (await client.get("/api/state")).json()
                assert len(snapshot["devices"]) == 1 and not snapshot["devices"][0]["available"]
                allow_connection = True
                await eventually(lambda: svc.adapter.connected)
                assert (await client.get("/api/devices")).json()[0]["name"] == "Сохраняемое имя"
                assert (await client.delete(path)).status_code == 200
                assert (await client.get("/api/devices")).json() == []
    finally:
        for ws in sockets:
            await ws.close()
        await runner.cleanup()


async def test_bridge_devices_migration_and_control(tmp_path, monkeypatch):
    from matter_server.common.const import SCHEMA_VERSION

    monkeypatch.setattr("backend.app.adapters.CONFIRMATION_POLL_SECONDS", 0.02)
    node = {
        "node_id": 7,
        "date_commissioned": "2026-12-01T10:00:00+00:00",
        "last_interview": "2026-12-01T10:00:00+00:00", "interview_version": 6,
        "available": True, "is_bridge": True,
        "attributes": {
            "0/29/0": [{"deviceType": 22, "revision": 1}], "0/29/1": [29, 40], "0/29/3": [2, 3, 4],
            "0/40/1": "Wiren Board", "0/40/3": "Matter Bridge", "0/40/5": "Wiren Board Matter Bridge",
            "2/29/0": [{"deviceType": 14, "revision": 1}], "2/29/1": [29], "2/29/3": [3, 4],
            "3/29/0": [{"deviceType": 0x10D, "revision": 1}, {"deviceType": 0x13, "revision": 1}],
            "3/29/1": [6, 8, 29, 57, 768], "3/29/3": [],
            "3/57/5": "Основной свет", "3/57/17": True, "3/6/0": False,
            "3/8/0": 127, "3/8/2": 1, "3/8/3": 254,
            "3/768/7": 250, "3/768/16395": 200, "3/768/16396": 500,
            "4/29/0": [{"deviceType": 0x101, "revision": 1}, {"deviceType": 0x13, "revision": 1}],
            "4/29/1": [6, 8, 29, 57], "4/29/3": [],
            "4/57/5": "Подсветка", "4/57/17": True, "4/6/0": False, "4/8/0": 114,
        },
    }
    nodes = [node]
    sockets = []
    commands = []
    pending_confirmation = {}
    confirm_commands = True

    async def websocket(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        sockets.append(ws)
        await ws.send_json({
            "fabric_id": 1, "compressed_fabric_id": 1, "schema_version": SCHEMA_VERSION,
            "min_supported_schema_version": 1, "sdk_version": "test",
            "wifi_credentials_set": False, "thread_credentials_set": False, "bluetooth_enabled": False,
        })
        async for msg in ws:
            command = msg.json()
            commands.append(command)
            name, args = command["command"], command.get("args", {})
            result = None
            if name == "start_listening":
                result = nodes
            elif name == "commission_with_code":
                nodes.append(node)
                await ws.send_json({"event": "node_added", "data": node})
                result = node
            elif name == "device_command":
                assert args["node_id"] == node["node_id"]
                endpoint = args["endpoint_id"]
                if args["cluster_id"] == 6:
                    path, value = f"{endpoint}/6/0", args["command_name"] == "On"
                elif args["cluster_id"] == 8:
                    path, value = f"{endpoint}/8/0", args["payload"]["level"]
                    # DALI reports the closest physical brightness step.
                    value = {152: 151, 251: 247, 102: 80}.get(value, value)
                else:
                    assert args["cluster_id"] == 768
                    path, value = f"{endpoint}/768/7", args["payload"]["colorTemperatureMireds"]
                if confirm_commands:
                    # Simulate a bridge acknowledging the command immediately but
                    # returning the old state until an MQTT report arrives.
                    pending_confirmation[path] = (value, 2)
            elif name == "read_attribute":
                assert args["node_id"] == node["node_id"]
                path = args["attribute_path"]
                if path in pending_confirmation:
                    value, reads_left = pending_confirmation[path]
                    if reads_left == 1:
                        del pending_confirmation[path]
                        node["attributes"][path] = value
                        await ws.send_json({"event": "attribute_updated", "data": [node["node_id"], path, value]})
                    else:
                        pending_confirmation[path] = (value, reads_left - 1)
                result = {path: node["attributes"][path]}
            elif name == "remove_node":
                assert args["node_id"] == node["node_id"]
                nodes.clear()
                await ws.send_json({"event": "node_removed", "data": node["node_id"]})
            else:
                raise AssertionError(name)
            await ws.send_json({"message_id": command["message_id"], "result": result})
        return ws

    storage = Storage(tmp_path / "real.sqlite3")
    await storage.open()
    await storage.sync([Device(id="7", name="Старый мост", endpoints=[
        Endpoint(id=3, name="Основной свет", kind="light"),
        Endpoint(id=4, name="Подсветка", kind="light"),
    ])], [])
    await storage.edit("7", DeviceEdit(name="Мой мост", room="Комната Димы"))
    await storage.close()

    server = web.Application()
    server.router.add_get("/ws", websocket)
    runner = web.AppRunner(server)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    app = create_app(data_dir=tmp_path, mode="real", adapter_factory=lambda _: RealMatterAdapter(f"ws://127.0.0.1:{port}/ws"))

    try:
        async with app.router.lifespan_context(app):
            svc = app.state.service
            await eventually(lambda: svc.adapter.connected)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                state = (await client.get("/api/state")).json()
                assert state["bridges"] == [{"id": "7", "name": "Wiren Board Matter Bridge", "available": True}]
                assert [(d["id"], d["name"], d["room"], [ep["id"] for ep in d["endpoints"]]) for d in state["devices"]] == [
                    ("7:3", "Основной свет", "Комната Димы", [3]),
                    ("7:4", "Подсветка", "Комната Димы", [4]),
                ]
                assert (await client.delete("/api/devices/7:3")).status_code == 409
                assert (await client.post("/api/devices/7:3/endpoints/4/power", json={"on": True})).status_code == 400
                assert not any(c["command"] == "remove_node" for c in commands)
                assert not any(c["command"] == "device_command" for c in commands)

                await client.patch("/api/devices/7:4", json={"name": "Лента", "room": "Кухня"})
                reply = await client.post("/api/devices/7:3/endpoints/3/power", json={"on": True})
                assert reply.status_code == 200 and reply.json()["endpoints"][0]["power"] is True
                assert node["attributes"]["4/6/0"] is False
                for endpoint, setting, value in [
                    (3, "color_temperature", 2500), (4, "brightness", 75),
                ]:
                    reply = await client.post(f"/api/devices/7:{endpoint}/endpoints/{endpoint}/light",
                                              json={"setting": setting, "value": value})
                    assert reply.status_code == 200
                assert node["attributes"]["3/768/7"] == 400 and node["attributes"]["4/8/0"] == 191
                assert sum(c["command"] == "device_command" for c in commands) == 3
                for path in ("3/6/0", "3/768/7", "4/8/0"):
                    assert sum(c["command"] == "read_attribute" and c["args"]["attribute_path"] == path
                               for c in commands) == 2

                for brightness, actual in ((60, 151), (99, 247)):
                    reply = await client.post("/api/devices/7:4/endpoints/4/light",
                                              json={"setting": "brightness", "value": brightness})
                    assert reply.status_code == 200
                    assert reply.json()["endpoints"][0]["brightness"]["value"] == round(actual * 100 / 254)
                    assert node["attributes"]["4/8/0"] == actual
                with monkeypatch.context() as limits:
                    limits.setattr("backend.app.adapters.CONFIRMATION_TIMEOUT_SECONDS", 0.15)
                    reply = await client.post("/api/devices/7:4/endpoints/4/light",
                                              json={"setting": "brightness", "value": 40})
                assert reply.status_code == 504
                assert (await client.get("/api/devices")).json()[1]["endpoints"][0]["brightness"]["value"] == 31

                confirm_commands = False
                with monkeypatch.context() as limits:
                    limits.setattr("backend.app.adapters.CONFIRMATION_TIMEOUT_SECONDS", 0.15)
                    reply = await client.post("/api/devices/7:4/endpoints/4/power", json={"on": True})
                assert reply.status_code == 504
                assert "не подтвердило" in reply.json()["detail"]
                assert node["attributes"]["4/6/0"] is False
                assert sum(c["command"] == "device_command" for c in commands) == 7
                confirm_commands = True

                await sockets[-1].send_json({"event": "attribute_updated", "data": [7, "4/57/17", False]})
                await eventually(lambda: not svc.adapter.devices()[-1].available)
                await asyncio.sleep(.15)
                state = (await client.get("/api/state")).json()
                assert state["devices"][0]["available"] is True and state["devices"][1]["available"] is False
                assert state["devices"][1]["name"] == "Лента" and state["devices"][1]["room"] == "Кухня"
                await sockets[-1].send_json({"event": "attribute_updated", "data": [7, "4/57/17", True]})
                node["attributes"]["4/57/17"] = True

                # Add a composed bridged device: the root is structural and the
                # two application endpoints must remain in one card.
                node["attributes"].update({
                    "0/29/3": [2, 3, 4, 5, 6, 8], "2/29/3": [3, 4, 5, 6, 8],
                    "5/29/0": [{"deviceType": 0x13, "revision": 1}], "5/29/1": [29, 57], "5/29/3": [6, 8],
                    "5/57/5": "Двойная розетка", "5/57/17": True,
                    "6/29/0": [{"deviceType": 0x10A, "revision": 1}], "6/29/1": [6, 29], "6/29/3": [], "6/6/0": False,
                    "8/29/0": [{"deviceType": 0x10A, "revision": 1}], "8/29/1": [6, 29], "8/29/3": [], "8/6/0": False,
                })
                await sockets[-1].send_json({"event": "node_updated", "data": node})
                await eventually(lambda: len(svc.adapter.devices()) == 3)
                await asyncio.sleep(.15)
                state = (await client.get("/api/state")).json()
                assert [(d["id"], [ep["id"] for ep in d["endpoints"]]) for d in state["devices"]] == [
                    ("7:3", [3]), ("7:4", [4]), ("7:5", [6, 8]),
                ]
                assert (await client.post("/api/devices/7:5/endpoints/8/power", json={"on": True})).status_code == 200
                assert node["attributes"]["8/6/0"] is True and node["attributes"]["6/6/0"] is False

                await sockets[-1].close()
                await eventually(lambda: not svc.adapter.connected)
                assert all(not d["available"] for d in (await client.get("/api/devices")).json())
                await eventually(lambda: svc.adapter.connected)
                await asyncio.sleep(.15)
                state = (await client.get("/api/state")).json()
                assert state["devices"][1]["name"] == "Лента" and state["devices"][1]["room"] == "Кухня"

                await sockets[-1].send_json({"event": "endpoint_removed", "data": {"node_id": 7, "endpoint_id": 5}})
                await eventually(lambda: len(svc.adapter.devices()) == 2)
                await asyncio.sleep(.15)
                assert [d["id"] for d in (await client.get("/api/devices")).json()] == ["7:3", "7:4"]
                assert (await client.delete("/api/bridges/7")).status_code == 200
                assert (await client.get("/api/devices")).json() == []
                assert (await client.get("/api/state")).json()["bridges"] == []
                assert [c["args"]["node_id"] for c in commands if c["command"] == "remove_node"] == [7]

                response = await client.post("/api/commission", json={"code": "34970112332"})
                assert response.status_code == 202
                await eventually(lambda: not svc.jobs)
                operation = (await client.get(f"/api/operations/{response.json()['id']}")).json()
                assert operation["state"] == "succeeded" and operation["bridge_id"] == "7"
                assert operation["device_id"] is None
    finally:
        for ws in sockets:
            await ws.close()
        await runner.cleanup()


async def test_bridge_settings_survive_missing_offline_topology(tmp_path):
    storage = Storage(tmp_path / "test.sqlite3")
    await storage.open()
    try:
        await storage.sync([Device(id="7", name="Старый мост", room="Кухня")])
        offline = Bridge(id="7", name="Matter Bridge")
        await storage.sync([], [offline])
        assert await storage.devices() == []
        assert await storage.bridge("7") == offline
        assert await storage.device("7") is None

        online = offline.model_copy(update={"available": True})
        await storage.sync([], [online])
        assert await storage.devices() == []
        child = Device(id="7:3", name="Свет", available=True, bridge_id="7", bridge_endpoint_id=3)
        await storage.sync([child], [online])
        assert (await storage.device("7:3")).room == "Кухня"
        await storage.edit("7:3", DeviceEdit(name="Люстра", room="Спальня"))

        await storage.sync([], [offline])
        saved, = await storage.devices()
        assert (saved.name, saved.room, saved.available) == ("Люстра", "Спальня", False)
        await storage.sync([child], [online])
        saved, = await storage.devices()
        assert (saved.name, saved.room, saved.available) == ("Люстра", "Спальня", True)
        await storage.sync([], [online])
        assert await storage.devices() == []
        assert await storage.bridge("7") == online
    finally:
        await storage.close()
