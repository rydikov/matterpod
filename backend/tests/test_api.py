import asyncio
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from backend.app.adapters import DemoAdapter, normalize_node
from backend.app.main import create_app
from backend.app.models import Operation
from backend.app.storage import Storage


def make_app(path: Path, delay=0.01):
    return create_app(data_dir=path, mode="demo", adapter_factory=lambda s: DemoAdapter(s, delay=delay))


@pytest_asyncio.fixture
async def client(tmp_path):
    app = make_app(tmp_path)
    ready = asyncio.Event()
    stop = asyncio.Event()

    async def serve_lifespan():
        # pytest-asyncio sets up and tears down fixtures in different tasks;
        # the MCP SDK's AnyIO task group must enter/exit in the same task.
        async with app.router.lifespan_context(app):
            ready.set()
            await stop.wait()

    task = asyncio.create_task(serve_lifespan())
    startup = asyncio.create_task(ready.wait())
    try:
        await asyncio.wait([task, startup], return_when=asyncio.FIRST_COMPLETED)
        if task.done():
            await task
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            yield client, app.state.service
    finally:
        startup.cancel()
        stop.set()
        await task


async def wait_operation(client, operation_id):
    for _ in range(100):
        operation = (await client.get(f"/api/operations/{operation_id}")).json()
        if operation["state"] != "pending":
            return operation
        await asyncio.sleep(0.01)
    pytest.fail("Operation did not finish")


async def test_commission_power_edit_and_remove(client):
    client, _ = client
    response = await client.post("/api/commission", json={"code": "3497-011-2332"})
    assert response.status_code == 202
    operation = await wait_operation(client, response.json()["id"])
    assert operation["state"] == "succeeded"
    node = operation["device_id"]
    assert isinstance(node, str)
    edited = await client.patch(f"/api/devices/{node}", json={"name": "Настольная лампа", "room": "Кабинет"})
    assert edited.json()["name"] == "Настольная лампа"
    power = await client.post(f"/api/devices/{node}/endpoints/3/power", json={"on": True})
    assert power.status_code == 200
    assert power.json()["endpoints"][0]["power"] is True
    assert (await client.post(f"/api/devices/{node}/endpoints/1/power", json={"on": True})).status_code == 400
    assert (await client.delete(f"/api/devices/{node}")).status_code == 200
    assert node not in {d["id"] for d in (await client.get("/api/devices")).json()}


async def test_errors_and_secret_redaction(client, caplog):
    client, _ = client
    secret = "secret-invalid-code"
    response = await client.post("/api/commission", json={"code": secret})
    assert response.status_code == 422 and secret not in response.text
    assert (await client.post("/api/devices/104/endpoints/1/power", json={"on": True})).status_code == 409
    assert (await client.post("/api/devices/101/endpoints/1/power", json={"on": "false"})).status_code == 422
    assert (await client.patch("/api/devices/101", json={"name": "  ", "room": ""})).status_code == 422
    response = await client.post("/api/commission", json={"code": "00000000000"})
    operation = await wait_operation(client, response.json()["id"])
    assert operation["state"] == "failed"
    assert "не найдено" in operation["message"]
    assert secret not in caplog.text
    assert "00000000000" not in (await client.get("/api/state")).text


async def test_state_persists_and_does_not_reseed(tmp_path):
    app = make_app(tmp_path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            await client.patch("/api/devices/101", json={"name": "Моя лампа", "room": "Кухня"})
            await client.post("/api/devices/101/endpoints/1/power", json={"on": False})
    app = make_app(tmp_path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            device = (await client.get("/api/devices")).json()[0]
            assert device["name"] == "Моя лампа" and device["room"] == "Кухня"
            assert device["endpoints"][0]["power"] is False
            for d in (await client.get("/api/devices")).json():
                await client.delete(f'/api/devices/{d["id"]}')
    app = make_app(tmp_path)
    async with app.router.lifespan_context(app):
        assert await app.state.service.storage.devices() == []


async def test_offline_keeps_devices_and_refuses_mutations(client):
    client, service = client
    service.adapter.connected = False
    await service.changed()
    snapshot = (await client.get("/api/state")).json()
    assert len(snapshot["devices"]) == 5
    assert all(not d["available"] for d in snapshot["devices"])
    assert not snapshot["status"]["connected"]
    assert (await client.post("/api/commission", json={"code": "34970112332"})).status_code == 503
    assert (await client.delete("/api/devices/101")).status_code == 503
    service.adapter.connected = True
    await service.changed()
    assert (await client.get("/api/state")).json()["devices"][0]["available"]


async def test_only_one_commission_at_a_time(tmp_path):
    app = make_app(tmp_path, delay=0.1)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            first, second = await asyncio.gather(*[client.post("/api/commission", json={"code": "34970112332"}) for _ in range(2)])
            assert sorted([first.status_code, second.status_code]) == [202, 409]


@pytest.mark.parametrize("failure", ["save", "refresh"])
async def test_commission_finalization_failure_releases_slot(client, monkeypatch, caplog, failure):
    http, service = client
    saved = service.storage.save_operation
    changed = service.changed
    commission = service.adapter.commission
    entered, finish = asyncio.Event(), asyncio.Event()
    commissioned = 0
    failures = 0
    code = "34970112332"

    async def track_commission(payload):
        nonlocal commissioned
        commissioned += 1
        entered.set()
        await finish.wait()
        return await commission(payload)

    async def fail_once():
        nonlocal failures
        if not failures:
            failures += 1
            raise OSError(code)

    async def save(operation):
        if operation.state != "pending":
            await fail_once()
        await saved(operation)

    async def refresh():
        await fail_once()
        await changed()

    monkeypatch.setattr(service.adapter, "commission", track_commission)
    if failure == "save":
        monkeypatch.setattr(service.storage, "save_operation", save)
    else:
        monkeypatch.setattr(service, "changed", refresh)

    first = await http.post("/api/commission", json={"code": code})
    assert first.status_code == 202
    await asyncio.wait_for(entered.wait(), 3)
    assert (await http.post("/api/commission", json={"code": code})).status_code == 409
    job, = service.jobs.values()
    finish.set()
    await asyncio.wait_for(job, 3)
    assert failures == commissioned == 1 and not service.jobs
    assert code not in caplog.text
    result = await http.get(f"/api/operations/{first.json()['id']}")
    assert result.json()["state"] == "succeeded"

    second = await http.post("/api/commission", json={"code": code})
    assert second.status_code == 202
    await asyncio.wait_for(service.jobs[second.json()["id"]], 3)
    assert commissioned == 2


async def test_storage_sync_preserves_edits_and_skips_unchanged_rows(client):
    http, service = client
    storage = service.storage
    edited = {"name": "Рабочая лампа", "room": "Кабинет"}
    assert (await http.patch("/api/devices/101", json=edited)).status_code == 200
    initial = storage.db.total_changes
    await service.changed()
    assert storage.db.total_changes == initial

    service.adapter.connected = False
    service.adapter.nodes["101"].endpoints[0].power = False
    await service.changed()
    offline = await service.get_device("101")
    assert (offline.name, offline.room, offline.available, offline.endpoints[0].power) == (
        "Рабочая лампа", "Кабинет", False, True,
    )
    service.adapter.connected = True
    await service.changed()
    assert storage.db.total_changes == initial + 1
    restored = await service.get_device("101")
    assert (restored.name, restored.room, restored.available, restored.endpoints[0].power) == (
        "Рабочая лампа", "Кабинет", True, False,
    )


async def test_interrupted_operation_is_not_replayed(tmp_path):
    storage = Storage(tmp_path / "demo.sqlite3")
    await storage.open()
    await storage.save_operation(Operation(id="interrupted", state="pending", message="Connecting", created_at="2026-12-01T10:00:00Z"))
    await storage.close()
    app = make_app(tmp_path)
    async with app.router.lifespan_context(app):
        svc = app.state.service
        operations = await svc.storage.operations()
        assert operations[0].state == "uncertain"
        assert not svc.jobs
        assert len(await svc.storage.devices()) == 5


async def test_demo_light_added_once_to_existing_state(tmp_path):
    storage = Storage(tmp_path / "demo.sqlite3")
    await storage.open()
    await storage.set_setting("demo_nodes", [{"id": "110", "name": "Моя лампа", "available": True}])
    await storage.close()

    for remove in (False, True):
        app = make_app(tmp_path)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                existing, demo = (await client.get("/api/devices")).json()
                assert existing["name"] == "Моя лампа" and demo["id"] == "111"
                path = "/api/devices/111/endpoints/1/light"
                if remove:
                    assert demo["endpoints"][0]["brightness"]["value"] == 40
                    await client.delete("/api/devices/111")
                else:
                    reply = await client.post(path, json={"setting": "brightness", "value": 40})
                    assert reply.status_code == 200 and reply.json()["endpoints"][0]["brightness"]["value"] == 40
                    assert (await client.post(path, json={"setting": "color_temperature", "value": 9999})).status_code == 422
                    assert (await client.post("/api/devices/110/endpoints/1/light", json={"setting": "brightness", "value": 40})).status_code == 400

    app = make_app(tmp_path)
    async with app.router.lifespan_context(app):
        assert [d.name for d in await app.state.service.storage.devices()] == ["Моя лампа"]


async def test_two_event_subscribers_receive_updates(client):
    client, svc = client
    first, second = asyncio.Queue(maxsize=1), asyncio.Queue(maxsize=1)
    svc.listeners.update({first, second})
    await client.post("/api/devices/102/endpoints/2/power", json={"on": True})
    for queue in (first, second):
        snapshot = queue.get_nowait()
        assert next(d for d in snapshot["devices"] if d["id"] == "102")["endpoints"][0]["power"] is True
    svc.listeners.clear()


async def test_cross_origin_and_unknown_routes(client):
    client, _ = client
    assert (await client.delete("/api/devices/101", headers={"Origin": "https://other.test"})).status_code == 403
    assert (await client.get("/api/not-a-route")).status_code == 404
    assert (await client.get("/api/health")).json()["ok"]


def test_normalize_multi_endpoint_and_large_node_id():
    from types import SimpleNamespace

    data = SimpleNamespace(node_id=9007199254740993, available=True, attributes={
        "0/40/1": "Vendor", "0/40/3": "Bridge", "0/40/5": "My bridge",
        "3/29/0": [{"deviceType": 256}], "3/29/1": [6], "3/6/0": True,
        "7/29/0": [{"deviceType": 266}], "7/29/1": [6], "7/6/0": False,
        "8/29/0": [{"deviceType": 770}], "8/29/1": [1026], "8/1026/0": 2200,
    })
    device = normalize_node(data)
    assert device.id == "9007199254740993"
    assert [(ep.id, ep.kind, ep.on_off, ep.power) for ep in device.endpoints] == [
        (3, "light", True, True), (7, "outlet", True, False), (8, "sensor", False, None)
    ]


@pytest.mark.asyncio
async def test_voice_overview_proxy_recovers(client, monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    panel, _ = client
    available = False
    snapshot = {"status": {"ready": False}, "entries": []}

    async def overview(request):
        if not available:
            raise web.HTTPServiceUnavailable()
        return web.json_response(snapshot)

    voice = web.Application()
    voice.router.add_get("/api/v1/overview", overview)
    async with TestServer(voice) as server:
        monkeypatch.setenv("VOICE_SERVICE_URL", str(server.make_url("/")))
        assert (await panel.get("/api/voice/overview")).status_code == 503
        assert (await panel.get("/api/health")).status_code == 200
        available = True
        reply = await panel.get("/api/voice/overview")
        assert reply.status_code == 200 and reply.json() == snapshot
        assert reply.headers["Cache-Control"] == "no-store"
