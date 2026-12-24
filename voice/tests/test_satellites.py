import asyncio
import socket
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
import uvicorn

from voice.api import create_app
from voice.gigaedge import Generation
from .conftest import signal, wav_bytes
from .test_gigaedge import call, setup
from .test_matter import catalog


@pytest.mark.parametrize(("phrase", "room", "index", "expected"), [
    ("пусть станет темно", "Кухня", 0, "matched"),
    ("пусть станет темно", "Кухня", 1, "target_mismatch"),
    ("пусть в гостиной станет темно", "Кухня", 1, "matched"),
    ("пусть в гостиной станет темно", "Кухня", 0, "target_mismatch"),
    ("пусть в гараже станет темно", "Кухня", 0, "room_not_found"),
    ("люстру в гараже выключи", "Кухня", 0, "room_not_found"),
    ("выключи всё", "Кухня", 0, "clarification_required"),
])
async def test_satellite_scope_validates_model_proposals(setup, phrase, room, index, expected):
    router, _, _, model = setup
    model.generate.return_value = Generation([call(index, False)])
    result = await router.parse(phrase, source_room=room)
    assert (result.code or result.status) == expected
    if expected in {"room_not_found", "clarification_required"}:
        model.generate.assert_not_awaited()
    else:
        scene = model.generate.await_args.args[0]
        assert "Кухня" in scene and "Гостиная" in scene


def bind():
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    return listener


def url(listener):
    return f"http://127.0.0.1:{listener.getsockname()[1]}"


@asynccontextmanager
async def serve(app, listener):
    server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    task = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        async with asyncio.timeout(10):
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("Test server stopped before startup")
                await asyncio.sleep(0.01)
        yield
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)


@pytest.fixture
async def demo(tmp_path, monkeypatch, config, components):
    pytest.importorskip("aiosqlite", reason="End-to-end demo requires backend dependencies")
    pytest.importorskip("aiohttp", reason="End-to-end demo requires backend dependencies")
    from backend.app.adapters import DemoAdapter
    from backend.app.main import create_app as create_panel

    with bind() as panel_socket, bind() as voice_socket:
        monkeypatch.setenv("VOICE_SERVICE_URL", url(voice_socket))
        config.matter.enabled = config.wake_word.enabled = True
        config.matter.base_url = url(panel_socket)
        config.matter.cache_path = tmp_path / "catalog.json"
        config.api.max_upload_bytes = 180_000
        config.api.max_audio_seconds = 3
        panel = create_panel(data_dir=tmp_path, mode="demo", adapter_factory=lambda s: DemoAdapter(s, delay=0))
        voice = create_app(config, component_loader=lambda _: components)
        async with serve(panel, panel_socket), serve(voice, voice_socket), httpx.AsyncClient(
            base_url=url(panel_socket), trust_env=False,
        ) as http:
            for node in ("101", "102", "104"):
                assert (await http.delete(f"/api/devices/{node}")).is_success
            svc = voice.state.service
            speaker = Mock()
            svc.http_pipeline.feedback = speaker
            yield SimpleNamespace(http=http, adapter=panel.state.service.adapter, voice=svc, speaker=speaker,
                                  recognizer=components.recognizer, voice_url=url(voice_socket))
            speaker.enqueue.assert_not_called()
            assert not list(tmp_path.rglob("*.wav"))


async def register(demo, name, room):
    response = await demo.http.post("/api/satellites", json={"name": name, "room": room})
    assert response.status_code == 201, response.text
    return response.json()


def headers(satellite, request_id):
    return {"Authorization": f"Bearer {satellite['static_key']}", "X-Request-ID": request_id}


async def send(demo, satellite, request_id, text, audio=None):
    previous = type(demo.recognizer).recognize

    def recognize(samples, cancelled):
        result = previous(demo.recognizer, samples, cancelled)
        result.text = text
        return result

    demo.recognizer.recognize = recognize
    if audio is None:
        audio = wav_bytes(signal((80, 28000), (160, 4000), (160, 0)))
    reply = await demo.http.post("/api/satellite/v1/commands", headers=headers(satellite, request_id),
                                 files={"file": ("command.wav", audio, "audio/wav")})
    assert reply.status_code == 200, reply.text
    assert set(reply.json()) == {"request_id", "status", "code"}
    assert reply.json()["request_id"] == request_id
    return reply.json()


def power(demo):
    return tuple(demo.adapter.nodes[node].endpoints[0].power for node in ("110", "103"))


async def set_lights(demo, kitchen, bedroom):
    for node, on in (("110", kitchen), ("103", bedroom)):
        assert (await demo.http.post(f"/api/devices/{node}/endpoints/1/power", json={"on": on})).is_success


@pytest.mark.parametrize(("phrase", "status", "code", "expected"), [
    ("выключи свет", "confirmed", None, (False, True)),
    ("выключи свет в спальне", "confirmed", None, (True, False)),
    ("выключи свет и выключи свет в спальне", "confirmed", None, (False, False)),
    ("выключи свет в спальне и в гараже", "partial_failure", "room_not_found", (True, False)),
    ("выключи свет, а потом выключи свет в гараже", "partial_failure", "room_not_found", (False, True)),
    ("выключи свет в гараже", "skipped", "room_not_found", (True, True)),
    ("выключи весь свет", "confirmed", None, (False, True)),
    ("выключи свет везде", "confirmed", None, (False, False)),
    ("выключи всё", "skipped", "clarification_required", (True, True)),
    ("", "skipped", "empty_transcript", (True, True)),
])
async def test_demo_resolves_each_action(demo, phrase, status, code, expected):
    satellite = await register(demo, "Кухонный", "Кухня")
    await set_lights(demo, True, True)
    result = await send(demo, satellite, "action", phrase)
    assert (result["status"], result["code"], power(demo)) == (status, code, expected)
    entry, = (await demo.http.get("/api/voice/overview")).json()["entries"]
    assert (entry["source"], entry["source_name"], entry["source_room"], entry["outcome"]) == (
        "satellite", "Кухонный", "Кухня", status,
    )
    for action in entry["intent"]["actions"] if entry["intent"] else []:
        cmd = action["command"]
        if cmd is not None:
            assert cmd["room"] in {"Кухня", "Спальня"}


async def test_demo_wake_gate_and_only_first_activation(demo):
    satellite = await register(demo, "Кухонный", "Кухня")
    await set_lights(demo, True, True)
    no_wake = wav_bytes(signal((240, 4000), (200, 0)))
    result = await send(demo, satellite, "without-wake", "выключи свет", no_wake)
    assert (result["status"], result["code"], power(demo)) == ("skipped", "wake_not_detected", (True, True))
    assert not demo.recognizer.calls
    two_wakes = wav_bytes(signal((80, 28000), (160, 4000), (1800, 0), (80, 28000), (160, 4000), (160, 0)))
    result = await send(demo, satellite, "two-wakes", "выключи свет", two_wakes)
    assert result["status"] == "confirmed" and len(demo.recognizer.calls) == 1
    assert power(demo) == (False, True)
    await set_lights(demo, True, True)
    two_wakes = wav_bytes(signal((80, 28000), (600, 0), (80, 28000), (160, 4000), (160, 0)))
    result = await send(demo, satellite, "first-without-command", "выключи свет", two_wakes)
    assert (result["status"], result["code"], power(demo)) == ("skipped", "speech_start_timeout", (True, True))
    assert len(demo.recognizer.calls) == 1


async def test_demo_partial_result_accounts_for_each_object(demo):
    satellite = await register(demo, "Кухонный", "Кухня")
    await set_lights(demo, True, True)
    demo.voice.router.model = SimpleNamespace(ready=True, error=None, generate=AsyncMock(return_value=Generation([])))
    result = await send(demo, satellite, "incomplete-list", "выключи свет вместе с чем-нибудь ещё")
    assert (result["status"], result["code"], power(demo)) == ("partial_failure", "unknown", (False, True))


async def test_demo_request_errors_and_disabled_wake(demo):
    satellite = await register(demo, "Кухонный", "Кухня")
    route = "/api/satellite/v1/commands"
    cases = [
        ("wrong_field", {"audio": ("command.wav", b"anything")}, 400, "invalid_upload"),
        ("oversized", {"file": ("command.wav", bytes(180_001))}, 413, "upload_too_large"),
        ("long_audio", {"file": ("command.wav", wav_bytes(signal((3200, 0))))}, 413, "audio_too_long"),
        ("wrong_rate", {"file": ("command.wav", wav_bytes(signal((400, 0)), rate=8000))}, 415, "unsupported_audio"),
    ]
    for request_id, files, status, code in cases:
        reply = await demo.http.post(route, headers=headers(satellite, request_id), files=files)
        assert (reply.status_code, reply.json()) == (status, {"code": code})
    reply = await demo.http.post(route, headers=headers(satellite, "json"), json={"file": None})
    assert (reply.status_code, reply.json()) == (415, {"code": "invalid_upload"})
    assert (await demo.http.post("/api/v1/pipeline?execute=true")).status_code == 404
    async with httpx.AsyncClient(base_url=demo.voice_url, trust_env=False) as voice:
        reply = await voice.post("/internal/v1/satellite-command", headers=headers(satellite, "forged"))
        assert reply.status_code == 401
    demo.voice.config.wake_word.enabled = False
    result = await send(demo, satellite, "wake-disabled", "выключи свет")
    assert (result["status"], result["code"]) == ("failed", "wake_word_required")
    assert not demo.recognizer.calls


async def test_demo_matter_failure_and_missing_confirmation(demo, monkeypatch):
    from backend.app.models import AdapterError

    satellite = await register(demo, "Кухонный", "Кухня")
    await set_lights(demo, True, True)
    previous = demo.adapter.power

    async def power_with_fault(node_id, endpoint, on):
        if node_id == "103":
            raise AdapterError("Нет подтверждения", 504, "command_unconfirmed")
        await previous(node_id, endpoint, on)

    monkeypatch.setattr(demo.adapter, "power", power_with_fault)
    result = await send(demo, satellite, "mixed-result", "выключи свет везде")
    assert (result["status"], result["code"], power(demo)) == ("partial_failure", "command_unconfirmed", (False, True))
    result = await send(demo, satellite, "unconfirmed", "выключи свет в спальне")
    assert (result["status"], result["code"]) == ("unconfirmed", "command_unconfirmed")

    async def fail(node_id, endpoint, on):
        raise AdapterError("Устройство недоступно", 409, "device_unavailable")

    monkeypatch.setattr(demo.adapter, "power", fail)
    result = await send(demo, satellite, "failed", "выключи свет в спальне")
    assert (result["status"], result["code"]) == ("failed", "device_unavailable")


async def test_demo_room_change_and_history_isolation(demo):
    kitchen = await register(demo, "Кухонный", "Кухня")
    bedroom = await register(demo, "Спальный", "Спальня")
    await set_lights(demo, True, True)
    model = SimpleNamespace(
        ready=True,
        error=None,
        generate=AsyncMock(side_effect=lambda _scene, _text, history: Generation([call(1, True)] if history else [])),
    )
    demo.voice.router.model = model
    assert (await send(demo, kitchen, "same-id", "выключи свет"))["status"] == "confirmed"
    assert power(demo) == (False, True)
    assert (await send(demo, bedroom, "same-id", "включи обратно"))["code"] == "unknown"
    assert model.generate.await_args.args[2] == []
    assert power(demo) == (False, True)
    assert (await send(demo, kitchen, "follow-up", "включи обратно"))["status"] == "confirmed"
    assert power(demo) == (True, True)
    path = f"/api/satellites/{kitchen['id']}"
    for room in ("Спальня", "Кухня"):
        assert (await demo.http.patch(path, json={"name": "Новый", "room": room})).is_success
    assert (await send(demo, kitchen, "after-room-revision", "включи обратно"))["code"] == "unknown"
    assert model.generate.await_args.args[2] == []
    await demo.http.patch(path, json={"name": "Новый", "room": "Спальня"})
    assert (await send(demo, kitchen, "new-room", "выключи свет"))["status"] == "confirmed"
    assert power(demo) == (True, False)
    await demo.http.patch("/api/devices/103", json={"name": "Лампа", "room": "Гостиная"})
    assert (await send(demo, kitchen, "invalid-room", "выключи свет везде"))["code"] == "room_not_found"
    assert power(demo) == (True, False)
    assert (await demo.http.delete(path)).is_success
    reply = await demo.http.post("/api/satellite/v1/commands", headers=headers(kitchen, "new-room"))
    assert (reply.status_code, reply.json()) == (401, {"code": "invalid_key"})
