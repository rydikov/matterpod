import asyncio
import json
import socket
from contextlib import asynccontextmanager

import httpx
import httpx2
import jsonschema
import pytest
import pytest_asyncio
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from backend.app.adapters import DemoAdapter
from backend.app.main import create_app
from backend.app.models import Device, Endpoint


@asynccontextmanager
async def mcp_client(url, mode="auto"):
    async with httpx2.AsyncClient(trust_env=False) as http:
        async with Client(streamable_http_client(url + "/mcp", http_client=http), mode=mode) as client:
            yield client


@pytest_asyncio.fixture
async def running(tmp_path, monkeypatch):
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "matterpod.local:8080")
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<html>MatterPod test UI</html>")
    monkeypatch.setenv("STATIC_DIR", str(static))
    app = create_app(data_dir=tmp_path, mode="demo", adapter_factory=lambda s: DemoAdapter(s, delay=0.01))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{sock.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", timeout_graceful_shutdown=2))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(10):
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("Server stopped before startup")
                await asyncio.sleep(0.01)
        yield url, app.state.service
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)
        sock.close()


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_discovery_schemas_and_existing_routes(running, mode):
    url, _ = running
    async with mcp_client(url, mode) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert set(tools) == {"get_system_status", "list_rooms", "list_devices", "get_device_state", "set_device_power", "set_room_power"}
        assert set(tools["set_room_power"].input_schema["required"]) == {"room", "kind", "on"}
        assert tools["set_device_power"].input_schema["properties"]["device_id"]["type"] == "string"
        assert tools["list_devices"].annotations.read_only_hint is True
        assert tools["set_device_power"].annotations.idempotent_hint is True
        for name, args in [
            ("get_system_status", {}), ("list_rooms", {}), ("list_devices", {}),
            ("get_device_state", {"device_id": "101"}),
            ("set_device_power", {"device_id": "101", "endpoint_id": 1, "on": False}),
            ("set_room_power", {"room": "Гостиная", "kind": "light", "on": True}),
        ]:
            result = await client.call_tool(name, args)
            assert not result.is_error, result
            jsonschema.validate(result.structured_content, tools[name].output_schema)
            assert result.structured_content["mode"] == "demo"
            assert result.structured_content["controller_connected"] is True
            assert json.loads(result.content[0].text) == result.structured_content
    async with httpx.AsyncClient(base_url=url, trust_env=False) as rest:
        assert "MatterPod test UI" in (await rest.get("/")).text
        assert (await rest.get("/api/health")).json()["ok"]
        assert (await rest.get("/api/not-found")).status_code == 404


async def test_search_exact_rooms_large_ids_and_endpoints(running):
    url, svc = running
    large_id = "18446744073709551614"
    svc.adapter.nodes[large_id] = Device(
        id=large_id, name="Двойной СВЕТ", room="Кабинет", available=True,
        endpoints=[Endpoint(id=3, name="Лампа", kind="light", on_off=True, power=False),
                   Endpoint(id=9, name="Розетка", kind="outlet", on_off=True, power=False)],
    )
    await svc.changed()
    async with mcp_client(url) as client:
        result = await client.call_tool("list_devices", {"query": "свет", "room": "Кабинет", "kind": "light"})
        devices = result.structured_content["data"]["devices"]
        assert [d["id"] for d in devices] == [large_id]
        assert [ep["id"] for ep in devices[0]["endpoints"]] == [3, 9]
        result = await client.call_tool("list_devices", {"room": "кабинет"})
        assert result.structured_content["data"]["devices"] == []
        rooms = (await client.call_tool("list_rooms")).structured_content["data"]["rooms"]
        assert {r["name"]: r["device_count"] for r in rooms}["Кабинет"] == 2
        for _ in range(2):
            result = await client.call_tool("set_device_power", {"device_id": large_id, "endpoint_id": 9, "on": True})
            assert not result.is_error
        state = (await client.call_tool("get_device_state", {"device_id": large_id})).structured_content["data"]
        assert [ep["power"] for ep in state["endpoints"]] == [False, True]


async def test_invalid_arguments_do_not_actuate(running, monkeypatch):
    url, svc = running
    calls = []

    async def power(*args):
        calls.append(args)

    monkeypatch.setattr(svc.adapter, "power", power)
    async with mcp_client(url) as client:
        for args in [
            {"device_id": "101", "on": True},
            {"device_id": 101, "endpoint_id": 1, "on": True},
            {"device_id": "101", "endpoint_id": 1, "on": "false"},
            {"device_id": "101", "endpoint_id": True, "on": True},
            {"device_id": "101", "endpoint_id": -1, "on": True},
            {"device_id": "101", "endpoint_id": 65536, "on": True},
        ]:
            assert (await client.call_tool("set_device_power", args)).is_error
        assert (await client.call_tool("set_room_power", {"room": "Гостиная", "on": True})).is_error
        assert not calls


async def test_domain_errors_offline_state_and_timeout(running, monkeypatch):
    url, svc = running
    async with mcp_client(url) as client:
        for name, args, code in [
            ("get_device_state", {"device_id": "999"}, "device_not_found"),
            ("set_device_power", {"device_id": "104", "endpoint_id": 1, "on": True}, "device_unavailable"),
            ("set_device_power", {"device_id": "101", "endpoint_id": 2, "on": True}, "unsupported_endpoint"),
            ("set_room_power", {"room": "гостиная", "kind": "all", "on": False}, "room_not_found"),
            ("set_room_power", {"room": "Гостиная", "kind": "outlet", "on": False}, "no_matching_endpoints"),
        ]:
            result = await client.call_tool(name, args)
            assert result.is_error and result.structured_content["error"]["code"] == code
        svc.adapter.connected = False
        result = await client.call_tool("get_device_state", {"device_id": "101"})
        assert not result.is_error
        assert result.structured_content["controller_connected"] is False
        assert result.structured_content["data"]["stale"] is True
        assert result.structured_content["data"]["state_source"] == "last_reported"
        result = await client.call_tool("set_device_power", {"device_id": "101", "endpoint_id": 1, "on": False})
        assert result.is_error and result.structured_content["error"]["code"] == "controller_unavailable"
        svc.adapter.connected = True
        monkeypatch.setattr("backend.app.service.POWER_TIMEOUT_SECONDS", 0.01)
        calls = []

        async def timeout(*args):
            calls.append(args)
            await asyncio.sleep(1)

        monkeypatch.setattr(svc.adapter, "power", timeout)
        result = await client.call_tool("set_device_power", {"device_id": "101", "endpoint_id": 1, "on": False})
        assert result.is_error and result.structured_content["error"]["code"] == "command_timeout"
        assert len(calls) == 1


async def test_room_partial_failure_preserves_outlets_and_publishes_sse(running):
    url, svc = running
    svc.adapter.nodes["105"] = Device(id="105", name="Блок", room="Гостиная", available=True, endpoints=[
        Endpoint(id=3, name="Свет", kind="light", on_off=True, power=True),
        Endpoint(id=4, name="Розетка", kind="outlet", on_off=True, power=True),
    ])
    svc.adapter.nodes["106"] = Device(id="106", name="Нет связи", room="Гостиная", available=False, endpoints=[
        Endpoint(id=1, name="Свет", kind="light", on_off=True, power=True),
    ])
    await svc.changed()
    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=5) as rest, mcp_client(url) as client:
        async with rest.stream("GET", "/api/events") as events:
            lines = events.aiter_lines()
            async def next_state():
                async for line in lines:
                    if line.startswith("data: "):
                        return json.loads(line[6:])
            assert len((await next_state())["devices"]) == 7
            result = await client.call_tool("set_room_power", {"room": "Гостиная", "kind": "light", "on": False})
            assert result.is_error
            assert result.structured_content["error"]["code"] == "partial_failure"
            data = result.structured_content["data"]
            assert (data["matched"], data["succeeded"], data["failed"]) == (3, 2, 1)
            assert data["results"][-1]["error"]["code"] == "device_unavailable"
            assert [(row["device_id"], row["device_name"], row["endpoint_name"]) for row in data["results"][1:]] == [
                ("105", "Блок", "Свет"), ("106", "Нет связи", "Свет"),
            ]
            async with asyncio.timeout(5):
                while True:
                    snapshot = await next_state()
                    device = next(d for d in snapshot["devices"] if d["id"] == "105")
                    if device["endpoints"][0]["power"] is False:
                        break
            assert device["endpoints"][1]["power"] is True
        devices = (await rest.get("/api/devices")).json()
        assert next(d for d in devices if d["id"] == "105") == device


@pytest.mark.parametrize("offline,timeout,error_code,channel_codes", [
    (True, False, "failed", ["device_unavailable"]),
    (True, True, "command_unconfirmed", ["device_unavailable", "command_timeout"]),
    (False, False, None, [None, None]),
])
async def test_room_status_when_all_channels_fail_or_succeed(running, monkeypatch, offline, timeout,
                                                             error_code, channel_codes):
    url, service = running
    service.adapter.nodes["101"].available = not offline
    if len(channel_codes) == 2:
        service.adapter.nodes["103"].room = "Гостиная"
    await service.changed()
    original = service.adapter.power
    sent = []

    async def power(device_id, endpoint_id, on):
        sent.append((device_id, endpoint_id, on))
        if timeout:
            await asyncio.sleep(1)
        else:
            await original(device_id, endpoint_id, on)

    monkeypatch.setattr(service.adapter, "power", power)
    if timeout:
        monkeypatch.setattr("backend.app.service.POWER_TIMEOUT_SECONDS", 0.02)
    async with mcp_client(url) as client:
        result = await client.call_tool("set_room_power", {"room": "Гостиная", "kind": "light", "on": True})
    body = result.structured_content
    assert result.is_error == bool(error_code)
    assert (body["error"] or {}).get("code") == error_code
    rows = body["data"]["results"]
    assert [(row["error"] or {}).get("code") for row in rows] == channel_codes
    assert sorted(sent) == [(row["device_id"], row["endpoint_id"], True) for row in rows
                            if (row["error"] or {}).get("code") != "device_unavailable"]


async def test_room_target_snapshot_and_concurrency_limit(running, monkeypatch):
    url, svc = running
    for i in range(200, 208):
        svc.adapter.nodes[str(i)] = Device(id=str(i), name=str(i), room="Тест", available=True, endpoints=[
            Endpoint(id=1, name="Свет", kind="light", on_off=True, power=False),
        ])
    await svc.changed()
    original = svc.adapter.power
    active = peak = 0
    calls = []

    async def power(node_id, endpoint, on):
        nonlocal active, peak
        calls.append(node_id)
        active += 1
        peak = max(peak, active)
        try:
            if len(calls) == 1:
                svc.adapter.nodes["999"] = svc.adapter.nodes["200"].model_copy(update={"id": "999"}, deep=True)
                await svc.changed()
            await asyncio.sleep(0.03)
            await original(node_id, endpoint, on)
        finally:
            active -= 1

    monkeypatch.setattr(svc.adapter, "power", power)
    async with mcp_client(url) as client:
        result = await client.call_tool("set_room_power", {"room": "Тест", "kind": "all", "on": True})
        assert not result.is_error
        assert result.structured_content["data"]["matched"] == 8
        assert sorted(calls) == [str(i) for i in range(200, 208)]
        assert 1 < peak <= 4
        assert svc.adapter.nodes["999"].endpoints[0].power is False


async def test_mcp_host_and_origin_protection(running):
    url, _ = running
    message = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"},
    }}
    async with httpx.AsyncClient(base_url=url, trust_env=False, headers={"accept": "application/json, text/event-stream"}) as http:
        response = await http.post("/mcp", json=message, headers={"host": "attacker.invalid"})
        assert response.status_code == 421
        response = await http.post("/mcp", json=message, headers={"origin": "https://attacker.invalid"})
        assert response.status_code == 403
        response = await http.post("/mcp", json=message, headers={"host": "matterpod.local:8080", "origin": "http://matterpod.local:8080"})
        assert response.status_code == 200
        assert "mcp-session-id" not in response.headers
        assert response.headers["content-type"].startswith("application/json")
