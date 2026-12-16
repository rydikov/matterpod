import asyncio
import sqlite3
from contextlib import closing

from aiohttp import web
import httpx

from backend.app import satellites
from backend.app.main import create_app

from backend.tests.test_api import client

COMMANDS = "/api/satellite/v1/commands"
HEARTBEAT = "/api/satellite/v1/heartbeat"


def auth(key, request_id="test-command"):
    return {"Authorization": f"Bearer {key}", "X-Request-ID": request_id}


async def register(http, name="Кухонный", room="Кухня"):
    reply = await http.post("/api/satellites", json={"name": name, "room": room})
    assert reply.status_code == 201, reply.text
    assert reply.headers["cache-control"] == "no-store"
    return reply.json()


async def test_registry_heartbeat_edit_and_revoke(client, monkeypatch):
    http, svc = client
    clock = 1_000_000
    monkeypatch.setattr(satellites, "now", lambda: clock)
    kitchen = await register(http)
    bedroom = await register(http, "Спальный", "Спальня")
    assert kitchen["static_key"] != bedroom["static_key"]
    assert len(kitchen["static_key"]) == 43
    row = await svc.storage.satellite(kitchen["id"])
    assert row["key_hash"] == satellites.digest(kitchen["static_key"])
    assert row["static_key"] == kitchen["static_key"]
    for path in (HEARTBEAT, COMMANDS):
        assert (await http.post(path)).json() == {"code": "invalid_key"}

    async def listing():
        payload = (await http.get("/api/satellites")).json()
        assert "Без комнаты" not in payload["rooms"]
        assert not any("static_key" in row or "key_hash" in row for row in payload["satellites"])
        return {row["id"]: row for row in payload["satellites"]}

    assert (await listing())[kitchen["id"]]["status"] == "pending"
    headers = auth(kitchen["static_key"])
    assert (await http.post(HEARTBEAT, headers=headers, json={"last_seen_at": "future"})).json() == {
        "heartbeat_interval_s": 15,
    }
    clock += 44
    entries = await listing()
    assert entries[kitchen["id"]]["status"] == "online"
    assert entries[bedroom["id"]]["status"] == "pending"
    assert entries[kitchen["id"]]["last_seen_at"] == "1970-01-12T13:46:40+00:00"
    clock += 1
    assert (await listing())[kitchen["id"]]["status"] == "offline"
    await http.post(HEARTBEAT, headers=headers)
    assert (await listing())[kitchen["id"]]["status"] == "online"

    path = f"/api/satellites/{kitchen['id']}"
    edit = {"name": "Новый", "room": "Спальня"}
    assert (await http.patch(path, json={**edit, "static_key": "replace"})).status_code == 422
    assert (await http.patch(path, json=edit)).json()["room"] == "Спальня"
    assert (await svc.storage.satellite(kitchen["id"]))["room_revision"] == 1
    assert (await http.patch(path, json={**edit, "room": "Гараж"})).status_code == 422
    await http.patch("/api/devices/103", json={"name": "Лампа", "room": "Гостиная"})
    invalid = (await listing())[kitchen["id"]]
    assert invalid["room"] == "Спальня" and not invalid["room_valid"]
    assert (await http.post(HEARTBEAT, headers=headers)).status_code == 200
    assert (await http.delete(path)).status_code == 200
    assert (await http.get(f"{path}/key")).status_code == 404
    for route in (HEARTBEAT, COMMANDS):
        reply = await http.post(route, headers=headers)
        assert (reply.status_code, reply.json()) == (401, {"code": "invalid_key"})


async def test_satellite_key_is_available_before_heartbeat_and_after_restart(tmp_path):
    old_key = "a" * 43
    old_hash = satellites.digest(old_key)
    with closing(sqlite3.connect(tmp_path / "demo.sqlite3")) as db, db:
        db.execute("""CREATE TABLE satellites (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, room TEXT NOT NULL,
            key_hash TEXT NOT NULL UNIQUE, last_seen_at REAL, room_revision INTEGER NOT NULL DEFAULT 0
        )""")
        db.execute("INSERT INTO satellites(id,name,room,key_hash) VALUES ('old','Кухонный','Кухня',?)",
                   (old_hash,))

    path = "/api/satellites/old/key"
    app = create_app(data_dir=tmp_path, mode="demo")
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test",
    ) as http:
        response = await http.get(path)
        assert (response.status_code, response.json()) == (200, {"static_key": old_hash})
        assert response.headers["cache-control"] == "no-store"
        new = await register(http, "Новый", "Спальня")
        row = await app.state.service.storage.satellite(new["id"])
        assert row["static_key"] == new["static_key"]
        assert not (tmp_path / "demo.satellite-keys").exists()
        assert old_hash not in (await http.get("/api/satellites")).text

    app = create_app(data_dir=tmp_path, mode="demo")
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test",
    ) as http:
        response = await http.get(path)
        assert response.json() == {"static_key": old_hash}
        assert response.headers["cache-control"] == "no-store"
        assert (await http.get(f"/api/satellites/{new['id']}/key")).json() == {"static_key": new["static_key"]}
        assert (await http.post(HEARTBEAT, headers=auth(old_key))).status_code == 200
        assert (await http.get(path)).json() == {"static_key": old_hash}


async def test_command_deduplication_survives_restart(tmp_path, monkeypatch):
    started, resume = asyncio.Event(), asyncio.Event()
    calls = []

    async def run_voice(request):
        calls.append(request.headers["Authorization"])
        assert (await request.read()).endswith(b"--")
        started.set()
        await resume.wait()
        return web.json_response({"status": "confirmed", "code": None})

    voice = web.Application()
    voice.router.add_post("/internal/v1/satellite-command", run_voice)
    runner = web.AppRunner(voice)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    monkeypatch.setenv("VOICE_SERVICE_URL", f"http://127.0.0.1:{runner.addresses[0][1]}")
    app = create_app(data_dir=tmp_path, mode="demo")
    try:
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test",
        ) as http:
            first = await register(http)
            second = await register(http, "Спальный", "Спальня")
            headers = auth(first["static_key"])
            assert (await http.post(COMMANDS, headers=auth(first["static_key"], "invalid id"))).status_code == 400
            command = asyncio.create_task(http.post(COMMANDS, headers=headers, content=b"upload--"))
            try:
                await asyncio.wait_for(started.wait(), 3)
                duplicate = await http.post(COMMANDS, headers=headers)
                assert (duplicate.status_code, duplicate.json()) == (429, {"code": "request_in_progress"})
                busy = await http.post(COMMANDS, headers=auth(second["static_key"]))
                assert (busy.status_code, busy.json()) == (429, {"code": "busy"})
                assert (await http.post(HEARTBEAT, headers=headers)).status_code == 200
                token = {"Authorization": calls[0]}
                context = await http.post("/api/internal/satellite-context", headers=token)
                assert context.json()["room"] == "Кухня"
                assert (await http.post("/api/internal/satellite-context", headers=token)).status_code == 401
                assert (await http.get("/api/internal/satellite-context", headers=token)).status_code == 200
                assert calls[0] != headers["Authorization"]
            finally:
                resume.set()
            response = await command
            expected = {"request_id": "test-command", "status": "confirmed", "code": None}
            assert response.json() == expected
            assert (await http.post(COMMANDS, headers=headers)).json() == expected
            other = await http.post(COMMANDS, headers=auth(second["static_key"]), content=b"upload--")
            assert other.json() == expected
            assert len(calls) == 2
            stamp = satellites.now()
            assert await app.state.service.storage.reserve_satellite_request(
                first["id"], "interrupted", stamp, stamp + satellites.RESULT_TTL, satellites.REQUEST_CAPACITY,
            )

        app = create_app(data_dir=tmp_path, mode="demo")
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test",
        ) as http:
            assert (await http.post(COMMANDS, headers=headers)).json() == expected
            interrupted = await http.post(COMMANDS, headers=auth(first["static_key"], "interrupted"))
            assert interrupted.json() == {"request_id": "interrupted", "status": "unconfirmed", "code": "request_interrupted"}
            assert len(calls) == 2
            clock = satellites.now() + satellites.RESULT_TTL
            monkeypatch.setattr(satellites, "now", lambda: clock)
            assert (await http.post(COMMANDS, headers=headers, content=b"upload--")).json() == expected
            assert len(calls) == 3
    finally:
        await runner.cleanup()
