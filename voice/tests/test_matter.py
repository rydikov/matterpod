import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import httpx
import httpx2
import pytest

from voice.api import create_app
from voice.audio import WavAudioSource
from voice.config import MatterConfig
from voice.contracts import AudioFrame, ExecutionResult, RecognitionResult, VoiceError
from voice.journal import VoiceJournal
from voice.matter import MatterControl
from voice.router import IntentRouter
from .conftest import signal, wav_bytes


def device(node="9007199254740993", room="Кухня", name="Люстра", channel=7, kind="light"):
    return {"id": node, "room": room, "name": name, "available": True, "endpoints": [
        {"id": channel, "name": "Канал один", "on_off": True, "kind": kind, "power": False}
    ]}


def transcript(text):
    return RecognitionResult(text=text, model="test", audio_duration_ms=1000, inference_duration_ms=10, rtf=.01)


@pytest.fixture
async def catalog(tmp_path):
    control = MatterControl(MatterConfig(cache_path=tmp_path / "devices.json"))
    devices = [device()]
    get = AsyncMock(side_effect=lambda *_args, **_kw: httpx2.Response(
        200, json=devices, request=httpx2.Request("GET", "http://local/api/devices")))
    control.http.get = get
    assert await control.refresh()
    try:
        yield control, devices
    finally:
        await control.close()


async def test_catalog_updates_and_restart(catalog):
    control, devices = catalog
    first = control.recognizer
    assert control.status()["rooms"] == ["Кухня"]
    devices[0]["endpoints"][0]["power"] = True
    devices[0]["available"] = False
    assert await control.refresh()
    assert control.recognizer is first
    assert control.recognize("включи свет на кухне").command.endpoint_id == 7
    devices[0].update(room="Гостиная", name="Фонарь")
    assert await control.refresh()
    assert control.recognize("включи люстра").status == "unknown"
    assert control.recognize("включи свет на кухне").status == "unknown"
    assert control.recognize("включи фонарь в гостинной").command.room == "Гостиная"
    restored = MatterControl(control.config)
    try:
        restored.restore()
        assert restored.status()["devices"] == 1 and not restored.status()["fresh"]
        assert restored.status()["rooms"] == ["Гостиная"]
        restored.http.get = AsyncMock(side_effect=httpx2.ConnectError("unavailable"))
        restored.call = AsyncMock()
        assert restored.recognize("включи фонарь").status == "matched"
        assert (await restored.execute(transcript("включи фонарь"))).code == "catalog_unavailable"
        restored.call.assert_not_awaited()
    finally:
        await restored.close()
    devices.extend([device("2", room="Кабинет"), device("3", room="Гостиная")])
    assert await control.refresh()
    assert control.status()["rooms"] == ["Гостиная", "Кабинет"]
    devices.clear()
    assert await control.refresh()
    assert control.status()["rooms"] == []
    assert control.status()["devices"] == 0 and control.recognize("включи фонарь").status == "unknown"


async def test_room_channel_resolution_and_errors(catalog):
    control, devices = catalog
    devices.append(device("5", name="Люстра", channel=8))
    devices[-1]["available"] = False
    devices[0]["endpoints"].append(dict(devices[0]["endpoints"][0], id=9, name="Канал два"))
    devices.append(device("6", name="(бра|торшер)", kind="outlet", channel=2))
    devices.append(device("8", name="Кнопка", kind="switch", channel=3))
    assert await control.refresh()
    control.call = AsyncMock()
    for phrase, code in [("включи свет на кухне", "ambiguous"), ("включи люстра", "ambiguous"),
                         ("включи торшер", "unknown"), ("выставь яркость на кухне на 50 процентов", "unsupported"),
                         ("закрой шторы на кухне", "unsupported"), ("включи кондиционер", "unsupported")]:
        assert (await control.execute(transcript(phrase))).code == code
    control.call.assert_not_awaited()
    assert len(control.recognize("включи люстра").candidates) == 3
    for phrase, node, endpoint in [("включи канал два", devices[0]["id"], 9),
                                  ("включи розетку", "6", 2), ("включи выключатель", "8", 3)]:
        control.call.return_value = SimpleNamespace(is_error=False, structured_content={
            "mode": "demo", "data": {"device_id": node, "endpoint_id": endpoint, "confirmed_power": True}})
        assert (await control.execute(transcript(phrase))).status == "confirmed"
        control.call.assert_awaited_with("set_device_power", {"device_id": node, "endpoint_id": endpoint, "on": True})
    control.call.return_value = SimpleNamespace(is_error=True, structured_content={
        "mode": "real", "error": {"code": "device_unavailable"}})
    assert (await control.execute(transcript("включи канал два"))).status == "failed"
    control.call.reset_mock()
    control.call.side_effect = TimeoutError()
    assert (await control.execute(transcript("включи канал два"))).status == "unconfirmed"
    control.call.assert_awaited_once()
    control.last_sync -= 61
    control.http.get.side_effect = httpx2.ConnectError("offline")
    assert (await control.execute(transcript("включи канал два"))).code == "catalog_unavailable"
    control.call.assert_awaited_once()


@pytest.mark.parametrize("codes,status", [
    (["device_unavailable"], "failed"),
    (["device_unavailable", "command_timeout"], "unconfirmed"),
    ([None, "device_unavailable"], "partial_failure"),
    ([None, None], "confirmed"),
    (["invalid_confirmation", "invalid_confirmation"], "unconfirmed"),
])
async def test_room_status_and_journal_preserve_each_channel(catalog, codes, status):
    control, devices = catalog
    if len(codes) == 2:
        devices.append(device("99", name="Бра", channel=8))
    assert await control.refresh()
    expected = list(zip([(devices[0]["id"], 7), ("99", 8)], codes))
    by_target = dict(expected)

    async def power(tool, args):
        assert tool == "set_device_power" and args["on"] is False
        code = by_target[(args["device_id"], args["endpoint_id"])]
        if code and code != "invalid_confirmation":
            return SimpleNamespace(is_error=True, structured_content={"mode": "demo", "error": {"code": code}})
        return SimpleNamespace(is_error=False, structured_content={"mode": "demo", "data": {
            "device_id": args["device_id"], "endpoint_id": args["endpoint_id"],
            "confirmed_power": code == "invalid_confirmation",
        }})

    control.call = AsyncMock(side_effect=power)
    result = transcript("Выключи весь свет на кухне")
    result.execution = await control.execute(result)
    assert result.intent_result.command.intent == "light.room_off"
    assert result.execution.status == status
    assert control.call.await_args_list == [
        call("set_device_power", {"device_id": node, "endpoint_id": endpoint, "on": False})
        for (node, endpoint), _ in expected
    ]
    journal = VoiceJournal()
    journal.record("microphone", result=result)
    entry, = journal.entries
    assert entry["outcome"] == status
    assert [((row["device"], row["endpoint_id"]), row["code"]) for row in entry["channels"]] == expected


@pytest.mark.parametrize("mutate", ["add", "remove", "move"])
async def test_single_room_skips_if_members_change_before_send(catalog, mutate):
    control, devices = catalog
    result = transcript("Выключи весь свет на кухне")
    result.intent_result = control.recognize(result.text)
    if mutate == "add":
        devices.append(device("99", name="Бра"))
    elif mutate == "remove":
        devices.clear()
    else:
        devices[0]["room"] = "Спальня"
    control.call = AsyncMock()
    outcome = await control.execute(result)
    assert (outcome.status, outcome.code) == ("skipped", "catalog_changed")
    control.call.assert_not_awaited()


async def test_room_transfer_cannot_add_a_target_during_dispatch(catalog):
    control, devices = catalog
    devices.append(device("99", room="Спальня", name="Бра"))
    assert await control.refresh()
    result = transcript("Выключи весь свет на кухне")
    result.intent_result = control.recognize(result.text)

    async def power(tool, args):
        # The bridge reports another kitchen light after the final catalog read.
        devices[-1]["room"] = "Кухня"
        return SimpleNamespace(is_error=False, structured_content={"mode": "demo", "data": {
            "device_id": args["device_id"], "endpoint_id": args["endpoint_id"], "confirmed_power": False,
        }})

    control.call = AsyncMock(side_effect=power)
    assert (await control.execute(result)).status == "confirmed"
    control.call.assert_awaited_once_with(
        "set_device_power", {"device_id": devices[0]["id"], "endpoint_id": 7, "on": False},
    )


@pytest.mark.parametrize("changed", [True, False])
async def test_group_bounds_parallel_calls_and_preserves_the_next_step(catalog, changed):
    control, devices = catalog
    devices.extend(device(str(20 + i), name=f"Бра {i}") for i in range(4))
    assert await control.refresh()
    result = transcript("Выключи всё, затем включи люстра")
    result.intent_result = control.recognize(result.text)
    four_started, release = asyncio.Event(), asyncio.Event()
    sent = []
    running = 0

    async def power(tool, args):
        nonlocal running
        assert tool == "set_device_power"
        if args["on"]:
            assert running == 0 and len(sent) == 5
        sent.append((args["device_id"], args["on"]))
        running += 1
        if running == 4:
            four_started.set()
        await release.wait()
        running -= 1
        return SimpleNamespace(is_error=False, structured_content={"mode": "demo", "data": {
            "device_id": args["device_id"], "endpoint_id": args["endpoint_id"], "confirmed_power": args["on"],
        }})

    control.call = AsyncMock(side_effect=power)
    execution = asyncio.create_task(control.execute(result))
    try:
        await asyncio.wait_for(four_started.wait(), 3)
        assert len(sent) == 4
        if changed:
            devices.append(device("25", name="Новое бра"))
            assert await control.refresh()
    finally:
        release.set()
        outcome = await asyncio.wait_for(execution, 3)
    original = [(str(node), False) for node in range(20, 24)]
    if changed:
        assert outcome.status == "partial_failure" and sent == original
        assert [action.code for action in result.intent_result.actions[-2:]] == ["catalog_changed"] * 2
    else:
        assert outcome.status == "confirmed"
        assert sent == original + [(devices[0]["id"], False), (devices[0]["id"], True)]


async def test_audio_execution_requires_own_wake(config, components, catalog, monkeypatch):
    control, devices = catalog
    config.wake_word.enabled = True
    config.matter.enabled = True
    monkeypatch.setattr("voice.service.MatterControl", lambda _: control)
    control.call = AsyncMock(return_value=SimpleNamespace(is_error=False, structured_content={
        "mode": "demo", "data": {"device_id": devices[0]["id"], "endpoint_id": 7, "confirmed_power": True}}))
    app = create_app(config, component_loader=lambda _: components)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test") as client:
        async def upload(path, *parts):
            return await client.post("/api/v1/" + path, files={"file": ("command.wav", wav_bytes(signal(*parts)))})
        wake, speech, pause = (80, 25000), (320, 4000), (200, 0)
        path = "pipeline?execute=true"
        assert (await client.post("/api/v1/intent", json={"text": "включи свет на кухне"})).json()["status"] == "matched"
        await upload("transcribe", speech)
        await upload("pipeline", wake, speech, pause)
        await upload("wake-word", wake)
        await upload(path, speech, (240, 0), wake, (500, 0))
        await upload(path, wake, (640, 0), speech, pause)
        service = app.state.service
        await service.background_pipeline.run(WavAudioSource(signal(wake, (80, 0))))
        await upload(path, speech, pause)
        control.call.assert_not_awaited()
        results = (await upload(path, wake, speech, pause, speech, pause)).json()["results"]
        assert len(results) == 1 and results[0]["execution"]["status"] == "confirmed"
        assert max(components.recognizer.calls[-1]) < 20000
        control.call.assert_awaited_once()
        devices.append(device("2"))
        assert await control.refresh()
        results = (await upload(path, wake, speech, pause, speech, pause)).json()["results"]
        assert len(results) == 1 and results[0]["execution"]["code"] == "ambiguous"
        control.call.assert_awaited_once()
        config.wake_word.enabled = False
        response = await upload(path, wake, speech, pause)
        assert response.status_code == 409 and response.json()["error"]["code"] == "wake_word_required"
        control.call.assert_awaited_once()


async def test_room_list_selects_all_lights_and_rechecks_the_whole_plan(catalog):
    control, devices = catalog
    devices[0]["endpoints"].append(dict(devices[0]["endpoints"][0], id=9, name="Канал два"))
    devices.extend([
        device("2", room="Спальня"), device("3", room="Гостиная"),
        device("4", kind="outlet"),
    ])
    await control.refresh()
    router = IntentRouter(control, control, SimpleNamespace(ready=False, error="gigaedge_unavailable"))
    result = transcript("Выключи свет на кухне, в спальне и в кухне")
    result.intent_result = await router.parse(result.text)
    node = devices[0]["id"]
    assert [(a.command.device, a.command.endpoint_id) for a in result.intent_result.actions] == [
        (node, 7), (node, 9), ("2", 7),
    ]
    control.call = AsyncMock()
    devices.append(device("5", room="Спальня"))
    await control.refresh()

    outcome = await control.execute(result)
    assert outcome.status == "skipped" and outcome.code == "catalog_changed"
    assert all(a.code == "catalog_changed" for a in result.intent_result.actions)
    control.call.assert_not_awaited()


async def test_empty_light_group_is_resolved_without_guessing(catalog):
    control, devices = catalog
    devices[0]["endpoints"][0]["on_off"] = False
    devices.extend([device("2", kind="outlet"), device("3", kind="switch")])
    await control.refresh()
    model = SimpleNamespace(ready=True, generate=AsyncMock())
    control.call = AsyncMock()
    router = IntentRouter(control, control, model)
    result = transcript("Выключи свет везде")
    result.intent_result = await router.parse(result.text)
    assert (await control.execute(result)).code == "no_matching_endpoints"
    model.generate.assert_not_awaited()
    control.call.assert_not_awaited()


@pytest.mark.parametrize("phrase,extra_targets", [
    ("Выключи свет везде", []),
    ("Выключи всё.", [("3", 7), ("4", 7)]),
])
async def test_whole_home_actions_in_diagnostics_execution_and_journal(
        config, components, catalog, monkeypatch, phrase, extra_targets):
    control, devices = catalog
    first = devices[0]["id"]
    devices[0]["endpoints"].append(dict(devices[0]["endpoints"][0], id=9, name="Канал два"))
    devices.extend([
        device("2", room="Спальня"), device("3", kind="outlet"), device("4", kind="switch"),
        device("5", kind="sensor"),
    ])
    devices[1]["endpoints"].append(dict(devices[1]["endpoints"][0], id=9, on_off=False))
    config.wake_word.enabled = config.matter.enabled = True
    components.recognizer.recognize = lambda *_: transcript(phrase)
    monkeypatch.setattr("voice.service.MatterControl", lambda _: control)

    async def power(tool, args):
        if (args["device_id"], args["endpoint_id"]) == (first, 7):
            return SimpleNamespace(is_error=True, structured_content={
                "mode": "demo", "error": {"code": "device_unavailable"},
            })
        return SimpleNamespace(is_error=False, structured_content={"mode": "demo", "data": {
            "device_id": args["device_id"], "endpoint_id": args["endpoint_id"], "confirmed_power": args["on"],
        }})

    control.call = AsyncMock(side_effect=power)
    app = create_app(config, component_loader=lambda _: components)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test") as client:
        intent = (await client.post("/api/v1/intent", json={"text": phrase})).json()
        assert intent["handler"] == "hassil" and intent["command"] is None and intent["status"] == "matched"
        targets = [("2", 7), *extra_targets, (first, 7), (first, 9)]
        assert [(a["command"]["device"], a["command"]["endpoint_id"]) for a in intent["actions"]] == targets
        wake, speech, pause = (80, 25000), (320, 4000), (200, 0)
        upload = {"file": ("command.wav", wav_bytes(signal(wake, speech, pause)))}
        diagnostic, = (await client.post("/api/v1/pipeline", files=upload)).json()["results"]
        assert diagnostic["execution"] is None and diagnostic["intent_result"]["actions"] == intent["actions"]
        no_wake = {"file": ("no-wake.wav", wav_bytes(signal(speech, pause)))}
        assert (await client.post("/api/v1/pipeline?execute=true", files=no_wake)).json()["results"] == []
        control.call.assert_not_awaited()

        result, = (await client.post("/api/v1/pipeline?execute=true", files=upload)).json()["results"]
        assert control.call.await_args_list == [
            call("set_device_power", {"device_id": node, "endpoint_id": endpoint, "on": False})
            for node, endpoint in targets
        ]
        execution = result["execution"]
        assert execution["status"] == "partial_failure"
        statuses = ["confirmed"] * (1 + len(extra_targets)) + ["failed", "confirmed"]
        assert [o["status"] for o in execution["data"]["actions"]] == statuses
        row = (await client.get("/api/v1/overview")).json()["entries"][-1]
        assert [a["outcome"] for a in row["intent"]["actions"]] == statuses


async def test_microphone_wake_is_not_shared_with_http(config, components, catalog, monkeypatch):
    control, devices = catalog
    wake_sent, resume = asyncio.Event(), asyncio.Event()
    playback_started, playback_finished = asyncio.Event(), asyncio.Event()
    samples = signal((80, 25000), (320, 4000), (200, 0))

    class TestMicrophone(WavAudioSource):
        ready = True

        def __init__(self, _):
            super().__init__(samples)

        async def __aiter__(self):
            async for packet in super().__aiter__():
                if packet.offset == 1280:
                    wake_sent.set()
                    await resume.wait()
                yield packet
            # A wake-like signal reaches the microphone while the speaker is playing.
            await playback_started.wait()
            async for packet in WavAudioSource(samples):
                yield AudioFrame(packet.samples, len(samples) + packet.offset)
            playback_finished.set()

    config.audio.source = "microphone"
    config.matter.enabled = config.wake_word.enabled = True
    config.wake_word.cooldown_ms = 0
    monkeypatch.setattr("voice.service.MicrophoneAudioSource", TestMicrophone)
    monkeypatch.setattr("voice.service.MatterControl", lambda _: control)
    played = asyncio.Queue()

    async def play(_, filename):
        played.put_nowait(filename)
        playback_started.set()
        await playback_finished.wait()
        return 0

    monkeypatch.setattr("voice.feedback.FeedbackPlayer._play", play)
    control.call = AsyncMock(return_value=SimpleNamespace(is_error=False, structured_content={
        "mode": "demo", "data": {"device_id": devices[0]["id"], "endpoint_id": 7, "confirmed_power": True}}))
    app = create_app(config, component_loader=lambda _: components)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test") as client:
        await asyncio.wait_for(wake_sent.wait(), 5)
        svc = app.state.service
        events = svc.events.subscribe()
        response = await client.post("/api/v1/pipeline?execute=true", files={
            "file": ("no-wake.wav", wav_bytes(signal((320, 4000), (200, 0))))})
        assert response.json()["results"] == []
        control.call.assert_not_awaited()
        resume.set()
        await asyncio.wait_for(svc.background, 5)
        control.call.assert_awaited_once()
        assert await asyncio.wait_for(played.get(), 5) == "success.wav"
        executions = [e for e in (events.get_nowait() for _ in range(events.qsize())) if e["event"] == "execution"]
        assert len(executions) == 1 and executions[0]["status"] == "confirmed"
        overview = (await client.get("/api/v1/overview")).json()
        rows = overview["entries"]
        assert [(r["source"], r["outcome"]) for r in rows] == [("http_wav", "skipped"), ("microphone", "confirmed")]
        assert rows[1]["mode"] == "demo" and rows[1]["intent"]["command"]["device"] == devices[0]["id"]
        assert rows[0]["id"] != rows[1]["id"]


async def test_wav_feedback_is_opt_in_and_independent_of_api_result(config, components, catalog, monkeypatch):
    control, _ = catalog
    config.wake_word.enabled = config.matter.enabled = True
    control.execute = AsyncMock(return_value=ExecutionResult(status="confirmed", mode="demo"))
    monkeypatch.setattr("voice.service.MatterControl", lambda _: control)
    played = asyncio.Queue()

    async def unavailable(_, filename):
        played.put_nowait(filename)
        raise FileNotFoundError("aplay")

    monkeypatch.setattr("voice.feedback.FeedbackPlayer._play", unavailable)
    app = create_app(config, component_loader=lambda _: components)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test") as client:
        wake, speech, pause = (80, 25000), (320, 4000), (200, 0)

        async def upload(query, *parts):
            return await client.post("/api/v1/pipeline?" + query, files={"file": ("command.wav", wav_bytes(signal(*parts)))})

        response = await upload("execute=true", wake, speech, pause)
        assert response.json()["results"][0]["execution"]["status"] == "confirmed"
        response = await upload("play_feedback=true", wake, speech, pause)
        assert response.json()["results"][0]["execution"] is None
        query = "execute=true&play_feedback=true"
        assert (await upload(query, speech, pause)).json()["results"] == []
        assert played.empty()

        for status in ("confirmed", "partial_failure", "failed", "unconfirmed", "skipped"):
            execution = ExecutionResult(status=status, mode="demo", code=None if status == "confirmed" else "test_error")
            control.execute.return_value = execution
            response = await upload(query, wake, speech, pause)
            assert response.status_code == 200
            assert response.json()["results"][0]["execution"] == execution.model_dump()
            expected = "success.wav" if status == "confirmed" else "intent_error.wav"
            assert await asyncio.wait_for(played.get(), 5) == expected

        for silence in ((80, 0), (500, 0)):
            assert (await upload(query, wake, silence)).json()["results"] == []
            assert await asyncio.wait_for(played.get(), 5) == "intent_error.wav"

        def fail_recognition(*_):
            raise VoiceError("recognition_failed", "Cannot recognize audio", 503)

        components.recognizer.recognize = fail_recognition
        response = await upload(query, wake, speech, pause)
        assert response.status_code == 503 and response.json()["error"]["code"] == "recognition_failed"
        assert await asyncio.wait_for(played.get(), 5) == "intent_error.wav"
        assert (await client.get("/health")).status_code == 200
        assert played.empty()
