import asyncio

import httpx
from aiohttp import web

from backend.app.adapters import RealMatterAdapter
from backend.app.main import create_app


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
