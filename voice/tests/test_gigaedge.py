import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, call as mock_call

import httpx
import pytest

from voice.api import create_app
from voice.contracts import VoiceError
from voice.gigaedge import Generation, GigaEdge
from voice.journal import VoiceJournal
from voice.router import IntentRouter
from .conftest import signal, wav_bytes
from .test_matter import catalog, device, transcript


def call(index, on, category="light"):
    return {"name": "set_device_parameter", "arguments": {
        "device_id": f"{category}_{index}", "parameter_name": "on_off", "value": on}}


@pytest.fixture
async def setup(catalog):
    control, devices = catalog
    devices.append(device("99", "Гостиная", "Торшер"))
    await control.refresh()
    model = SimpleNamespace(ready=True, error=None, generate=AsyncMock(return_value=Generation([call(0, False), call(1, True)])))
    router = IntentRouter(control, control, model)
    async def power(tool, args):
        assert tool == "set_device_power"
        return SimpleNamespace(is_error=False, structured_content={"mode": "demo", "data": {
            "device_id": args["device_id"], "endpoint_id": args["endpoint_id"], "confirmed_power": args["on"]}})
    control.call = AsyncMock(side_effect=power)
    return router, control, devices, model


async def test_hassil_first(setup):
    router, _, _, model = setup
    for phrase, status in [("включи свет на кухне", "matched"), ("включи свет", "ambiguous"),
                           ("выставь яркость на кухне на 50 процентов", "unsupported")]:
        intent = await router.parse(phrase)
        assert intent.handler == "hassil" and intent.status == status
    model.generate.assert_not_awaited()


@pytest.mark.parametrize("phrase,proposals,expected", [
    ("Ночной режим включи.", [call(0, True)], [("7:3", 3, True)]),
    ("Ночной режим, включи.", [call(0, True)], [("7:3", 3, True)]),
    ("Ночной режим выключи", [call(0, False)], [("7:3", 3, False)]),
    ("Ночной режим в гостиной включи", [call(1, True)], [("7:4", 4, True)]),
    ("Ночной режим включи и бра выключи", [call(0, True), call(0, False, "socket")],
     [("7:3", 3, True), ("7:5", 5, False)]),
])
async def test_power_verb_after_named_device_uses_gigaedge(setup, phrase, proposals, expected):
    router, control, devices, model = setup
    devices[:] = [
        device("7:3", "Димы", "Ночной режим", channel=3),
        device("7:4", "Гостиная", "Ночной режим", channel=4),
        device("7:5", "Димы", "Бра", channel=5, kind="outlet"),
    ]
    for item in devices:
        item["endpoints"][0]["name"] = item["name"]
    assert await control.refresh()
    model.generate.return_value = Generation(proposals)
    result = transcript(phrase)
    result.intent_result = await router.parse(phrase, source_room="Димы")
    assert result.intent_result.handler == "gigaedge"
    assert (await control.execute(result, source_room="Димы")).status == "confirmed"
    assert control.call.await_args_list == [
        mock_call("set_device_power", {"device_id": node, "endpoint_id": channel, "on": on})
        for node, channel, on in expected
    ]
    model.generate.assert_awaited_once()


@pytest.mark.parametrize("phrase,proposal,expected", [
    ("Ночную лампу включи.", call(0, True), ("7:3", 3)),
    ("Ночную лампу включи.", call(1, True), None),
    ("Ночную лампу в гостиной включи", call(1, True), ("7:4", 4)),
    ("Ночную лампу в гостиной включи", call(0, True), None),
    ("Ночную лампу включи в гостиной", call(1, True), ("7:4", 4)),
    ("Ночную лампу включи в гостиной", call(0, True), None),
    ("В гостиной включи ночную лампу", call(1, True), ("7:4", 4)),
    ("Ночную включи лампу", call(0, True), ("7:3", 3)),
    ("Ночная лампа включи в комнате Димы", call(0, True), ("7:3", 3)),
])
async def test_model_proposal_respects_satellite_room(setup, phrase, proposal, expected):
    router, control, devices, model = setup
    devices[:] = [
        device("7:3", "Димы", "Ночная лампа", channel=3),
        device("7:4", "Гостиная", "Ночная лампа", channel=4),
    ]
    assert await control.refresh()
    model.generate.return_value = Generation([proposal])
    result = transcript(phrase)
    result.intent_result = await router.parse(phrase, source_room="Димы")
    assert result.intent_result.handler == "gigaedge"
    outcome = await control.execute(result, source_room="Димы")
    if expected:
        node, channel = expected
        assert outcome.status == "confirmed"
        control.call.assert_awaited_once_with("set_device_power", {
            "device_id": node, "endpoint_id": channel, "on": True,
        })
    else:
        assert (outcome.status, outcome.code) == ("skipped", "target_mismatch")
        control.call.assert_not_awaited()


@pytest.mark.parametrize("followup", ["Включи обратно.", "Верни как было."])
async def test_contextual_model_proposal_is_executed(setup, followup):
    router, control, devices, model = setup
    devices[:] = [
        device("7:3", "Димы", "Ночной режим", channel=3),
        device("7:4", "Димы", "Бра", channel=4),
    ]
    assert await control.refresh()
    key = ("satellite", "Димин", 1)
    prior = transcript("Выключи ночной режим.")
    prior.intent_result = await router.parse(prior.text, key, source_room="Димы")
    prior.execution = await control.execute(prior, source_room="Димы")
    assert prior.execution.status == "confirmed"
    router.remember(key, prior.text, prior.intent_result, prior.execution)
    control.call.reset_mock()

    model.generate.return_value = Generation([call(0, True)])
    result = transcript(followup)
    result.intent_result = await router.parse(result.text, key, source_room="Димы")
    assert result.intent_result.handler == "gigaedge"
    assert (await control.execute(result, source_room="Димы")).status == "confirmed"
    assert model.generate.await_args.args[2][0]["text"] == prior.text
    control.call.assert_awaited_once_with("set_device_power", {
        "device_id": "7:3", "endpoint_id": 3, "on": True,
    })


async def test_bridge_devices_have_independent_voice_targets(setup):
    router, control, devices, model = setup
    devices[:] = [
        device("7:3", "Кухня", "Люстра", channel=3),
        device("7:4", "Гостиная", "Торшер", channel=4),
    ]
    assert await control.refresh()
    for phrase, room, handler, expected in [
        ("включи свет", "Кухня", "hassil", ("7:3", 3, True)),
        ("выключи свет в гостиной", "Кухня", "hassil", ("7:4", 4, False)),
        ("пусть станет темно", "Гостиная", "gigaedge", ("7:4", 4, False)),
    ]:
        model.generate.return_value = Generation([call(1, False)])
        result = transcript(phrase)
        result.intent_result = await router.parse(phrase, source_room=room)
        assert result.intent_result.handler == handler
        assert (await control.execute(result, source_room=room)).status == "confirmed"
        node_id, endpoint, on = expected
        control.call.assert_awaited_once_with("set_device_power", {
            "device_id": node_id, "endpoint_id": endpoint, "on": on,
        })
        control.call.reset_mock()


@pytest.mark.parametrize("text", [
    "Если станет темно, включи весь свет",
    "Если станет темно, торшер включи",
    "Пока горит торшер, выключи весь свет",
    "Пока что-то горит, выключи весь свет",
    "Пока что включи торшер, если станет темно",
])
async def test_conditional_command_is_not_executed(setup, text):
    router, control, _, model = setup
    result = transcript(text)
    result.intent_result = await router.parse(result.text)
    outcome = await control.execute(result)
    assert (outcome.status, outcome.code) == ("skipped", "unsupported")
    model.generate.assert_not_awaited()
    control.call.assert_not_awaited()


@pytest.mark.parametrize("restriction", [", не трогай чайник", ", только не розетку", ", но оставь чайник",
                                          ". Не трогай чайник"])
@pytest.mark.parametrize("ready", [True, False])
async def test_group_exclusion_is_local_and_never_touches_the_kettle(setup, restriction, ready):
    router, control, devices, model = setup
    devices.append(device("98", name="Чайник", kind="outlet"))
    assert await control.refresh()
    model.ready = ready
    model.generate.return_value = Generation([call(0, False, "socket")])
    result = transcript(f"Выключи всё{restriction}")
    result.intent_result = await router.parse(result.text)
    assert (await control.execute(result)).status == "confirmed"
    assert control.call.await_args_list == [
        mock_call("set_device_power", {"device_id": node, "endpoint_id": 7, "on": False})
        for node in [devices[0]["id"], "99"]
    ]
    model.generate.assert_not_awaited()


@pytest.mark.parametrize("exclusion", ["обогреватель", "весь свет на кухне"])
async def test_unresolved_group_exclusion_leaves_independent_action(setup, exclusion):
    router, control, _, model = setup
    result = transcript(f"Выключи всё, но оставь {exclusion}, затем включи торшер")
    result.intent_result = await router.parse(result.text)
    assert (await control.execute(result)).status == "partial_failure"
    assert result.intent_result.actions[0].code == "group_restricted"
    control.call.assert_awaited_once_with("set_device_power", {"device_id": "99", "endpoint_id": 7, "on": True})
    model.generate.assert_not_awaited()


@pytest.mark.parametrize("text", [
    "Пока что включи торшер и выключи бра",
    "Включи пока что торшер и пока что выключи бра",
])
async def test_for_now_in_power_chain(setup, text):
    router, control, devices, model = setup
    devices.append(device("98", name="Бра"))
    await control.refresh()
    result = transcript(text)
    result.intent_result = await router.parse(text)
    assert (await control.execute(result)).status == "confirmed"
    assert control.call.await_args_list == [
        mock_call("set_device_power", {"device_id": "99", "endpoint_id": 7, "on": True}),
        mock_call("set_device_power", {"device_id": "98", "endpoint_id": 7, "on": False}),
    ]
    model.generate.assert_not_awaited()


@pytest.mark.parametrize("separator,expected_devices", [
    (" и ", ["95", "98"]),
    (", ", ["96", "97", "98"]),
])
async def test_full_device_name_inside_chain(setup, separator, expected_devices):
    router, control, devices, model = setup
    devices.extend([
        device("95", "Спальня", "Ночник и бра"), device("96", "Спальня", "Ночник"),
        device("97", "Спальня", "Бра"), device("98", "Спальня", "Торшер у стола"),
    ])
    await control.refresh()
    result = transcript(f"Выключи ночник{separator}бра, затем включи торшер у стола")
    result.intent_result = await router.parse(result.text)
    assert (await control.execute(result)).status == "confirmed"
    assert [args.args[1]["device_id"] for args in control.call.await_args_list] == expected_devices
    model.generate.assert_not_awaited()


async def test_compound_actions_and_partial_ambiguity(setup):
    router, control, devices, model = setup
    model.generate.return_value = Generation([call(0, False)])
    result = transcript("Погаси люстру на кухне и включи торшер в гостиной")
    for ambiguous in (False, True):
        if ambiguous:
            devices.append(device("999", "Гостиная", "Торшер"))
            await control.refresh()
        result.intent_result = await router.parse(result.text)
        assert result.intent_result.handler == "gigaedge"
        outcome = await control.execute(result)
        assert control.call.await_count == (1 if ambiguous else 2)
        assert outcome.status == ("partial_failure" if ambiguous else "confirmed")
        if ambiguous:
            assert len(result.intent_result.actions[1].candidates) == 2
            assert result.intent_result.actions[1].outcome == "skipped"
        control.call.reset_mock()


@pytest.mark.parametrize("power", [True, False])
async def test_four_target_group_and_model_action_in_one_chain(setup, power):
    router, control, devices, model = setup
    devices.extend([device("97", room="Спальня"), device("98", room="Кабинет", kind="outlet")])
    await control.refresh()
    model.generate.return_value = Generation([call(0, power)])

    result = transcript("Выключи всё, затем верни люстру на кухне как было")
    result.intent_result = await router.parse(result.text)
    intent = result.intent_result
    assert intent.handler == "gigaedge" and intent.status == "matched" and intent.command is None
    assert (await control.execute(result)).status == "confirmed"
    kitchen = devices[0]["id"]
    assert control.call.await_args_list == [
        mock_call("set_device_power", {"device_id": node, "endpoint_id": 7, "on": on})
        for node, on in [(kitchen, False), ("97", False), ("98", False), ("99", False), (kitchen, power)]
    ]
    model.generate.assert_awaited_once()
    assert model.generate.await_args.args[1] == "верни люстру на кухне как было"
    response, = intent._gigaedge_responses
    assert response.expected_calls == 1
    assert response.calls[0].decision == "accepted"


async def test_two_unknown_parts_share_one_generation_with_a_local_step(setup):
    router, control, devices, model = setup
    devices.append(device("97", room="Спальня", name="Настольная лампа"))
    await control.refresh()
    model.generate.return_value = Generation([call(0, False), call(1, True)])
    result = transcript("Погаси люстру на кухне, затем включи торшер, затем зажги настольную лампу в спальне")
    result.intent_result = await router.parse(result.text)
    assert (await control.execute(result)).status == "confirmed"
    model.generate.assert_awaited_once()
    assert model.generate.await_args.args[1] == "Погаси люстру на кухне; зажги настольную лампу в спальне"
    assert [args.args[1]["device_id"] for args in control.call.await_args_list] == [devices[0]["id"], "99", "97"]


async def test_free_phrase_unknown_endpoint_and_catalog_change(setup):
    router, control, devices, model = setup
    result = transcript("Пусть на кухне станет темно")
    model.generate.return_value = Generation([call(0, False)])
    result.intent_result = await router.parse(result.text)
    assert result.intent_result.command.intent == "light.turn_off"
    devices[0]["name"] = "Другая лампа"
    await control.refresh()
    assert (await control.execute(result)).code == "catalog_changed"
    model.generate.return_value = Generation([call(931, True)])
    result.intent_result = await router.parse(result.text)
    assert (await control.execute(result)).code == "unknown_endpoint"
    control.call.assert_not_awaited()


@pytest.mark.parametrize("phrase", ["Выключи вообще весь свет.", "Выключи весь свет"])
async def test_verified_light_group_needs_no_generation(setup, phrase):
    router, control, devices, model = setup
    devices.extend([device("97", room="Спальня"), device("98", room="Кабинет", kind="outlet")])
    await control.refresh()
    result = transcript(phrase)
    result.intent_result = await router.parse(result.text)
    intent = result.intent_result
    assert intent.handler == "hassil" and intent.status == "matched" and intent.command is None
    assert not intent._gigaedge_responses
    assert (await control.execute(result)).status == "confirmed"
    assert control.call.await_args_list == [
        mock_call("set_device_power", {"device_id": node, "endpoint_id": 7, "on": False})
        for node in [devices[0]["id"], "97", "99"]
    ]
    model.generate.assert_not_awaited()


async def test_verified_light_group_survives_unavailable_model(setup):
    router, control, _, model = setup
    model.ready = False
    model.error = "gigaedge_unavailable"
    result = transcript("Выключи вообще весь свет.")
    result.intent_result = await router.parse(result.text)
    assert result.intent_result.handler == "hassil"
    assert (await control.execute(result)).status == "confirmed"
    assert control.call.await_count == 2
    model.generate.assert_not_awaited()


async def test_verified_light_group_in_one_room(setup):
    router, control, devices, model = setup
    devices.extend([device("97", room="Спальня"), device("98", room="Спальня")])
    await control.refresh()
    result = transcript("Выключи вообще весь свет в спальне")
    result.intent_result = await router.parse(result.text)
    assert (await control.execute(result)).status == "confirmed"
    assert [args.args[1]["device_id"] for args in control.call.await_args_list] == ["97", "98"]
    assert result.intent_result.handler == "hassil"
    model.generate.assert_not_awaited()


async def test_model_validates_each_proposal_format_and_endpoint(setup):
    router, control, devices, model = setup
    model.generate.return_value = Generation([call(0, False), call(1, 1), call(12, False)])
    result = transcript("Выключи люстру на кухне.")
    result.intent_result = await router.parse(result.text)
    assert (await control.execute(result)).status == "partial_failure"
    assert result.intent_result._gigaedge_responses[0].expected_calls == 1
    assert [action.code for action in result.intent_result.actions] == [None, "unsupported", "unknown_endpoint"]
    control.call.assert_awaited_once_with(
        "set_device_power", {"device_id": devices[0]["id"], "endpoint_id": 7, "on": False},
    )


async def test_model_executes_multiple_independently_verified_targets(setup):
    router, control, devices, model = setup
    devices[1] = device("99", room="Гостиная", kind="outlet")
    await control.refresh()
    model.generate.return_value = Generation([call(0, False), call(0, False, "socket")])
    result = transcript("Выключи освещение вместе с розеткой.")
    result.intent_result = await router.parse(result.text)
    assert (await control.execute(result)).status == "confirmed"
    assert control.call.await_args_list == [
        mock_call("set_device_power", {"device_id": node, "endpoint_id": 7, "on": False})
        for node in [devices[0]["id"], "99"]
    ]


async def test_context_window_isolation(setup):
    router, _, _, model = setup
    key = ("http_wav", True, "one")
    for i in range(7):
        intent = await router.parse("включи свет на кухне", key)
        router.remember(key, f"фраза {i}", intent)
    await router.parse("сделай там потемнее", key)
    assert [h["text"] for h in model.generate.await_args.args[2]] == [f"фраза {i}" for i in range(2, 7)]
    for other in (None, ("http_wav", False, "one"), ("http_wav", True, "two"), ("microphone", True, None)):
        await router.parse("сделай там потемнее", other)
        assert not model.generate.await_args.args[2]


@pytest.mark.parametrize("target_text", ["его", "его в гостиной"])
async def test_history_reference_inside_power_chain(setup, target_text):
    router, control, devices, model = setup
    devices.append(device("98", room="Кухня", name="Розетка", kind="outlet"))
    await control.refresh()
    key = ("http_wav", True, "one")
    prior = await router.parse("выключи торшер", key)
    router.remember(key, "выключи торшер", prior)
    model.generate.return_value = Generation([call(1, True)])
    result = transcript(f"Включи {target_text} и выключи розетку на кухне")
    result.intent_result = await router.parse(result.text, key)
    assert (await control.execute(result)).status == "confirmed"
    assert [args.args[1]["device_id"] for args in control.call.await_args_list] == ["99", "98"]


@pytest.mark.parametrize("heater_room,expected_code", [
    ("Гостиная", None),
    ("Кабинет", "target_mismatch"),
])
@pytest.mark.parametrize("chain", [True, False])
async def test_model_can_use_previous_room_of_same_satellite(setup, heater_room, expected_code, chain):
    router, control, devices, model = setup
    devices.append(device("98", "Кухня", "Розетка", kind="outlet"))
    devices.append(device("999", heater_room, "Обогреватель", kind="outlet"))
    await control.refresh()
    key = ("satellite", "Кухонный", 1)
    prior = "выключи торшер в гостиной"
    router.remember(key, prior, await router.parse(prior, key, source_room="Кухня"))
    text = "Включи там обогреватель"
    if chain:
        text += " и выключи розетку на кухне"
    model.generate.return_value = Generation([call(1, True, "socket")])
    result = transcript(text)
    result.intent_result = await router.parse(text, key, source_room="Кухня")
    await control.execute(result, source_room="Кухня")
    assert result.intent_result.actions[0].code == expected_code
    expected = [] if expected_code else ["999"]
    assert [args.args[1]["device_id"] for args in control.call.await_args_list] == expected + (["98"] if chain else [])


async def test_model_can_select_a_target_from_group_history(setup):
    router, control, devices, model = setup
    devices.append(device("98", name="Розетка", kind="outlet"))
    await control.refresh()
    key = ("http_wav", True, "one")
    prior = "выключи всё"
    router.remember(key, prior, await router.parse(prior, key))
    model.generate.return_value = Generation([call(0, True, "socket")])
    result = transcript("Включи его и выключи торшер")
    result.intent_result = await router.parse(result.text, key)
    assert (await control.execute(result)).status == "confirmed"
    assert control.call.await_args_list == [
        mock_call("set_device_power", {"device_id": "98", "endpoint_id": 7, "on": True}),
        mock_call("set_device_power", {"device_id": "99", "endpoint_id": 7, "on": False}),
    ]


async def test_native_timeout_preserves_hassil(tmp_path, monkeypatch, setup):
    worker = tmp_path / "matterpod-gigaedge"
    counter = tmp_path / "starts"
    worker.write_text(f"#!/bin/sh\necho start >> '{counter}'\necho '{{\"ready\":true}}'\nexec sleep 20\n")
    worker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    edge = GigaEdge(tmp_path, timeout=0.05)
    monkeypatch.setattr(edge, "_graph", lambda: tmp_path)
    await edge.start()
    assert edge.ready
    router, control, _, _ = setup
    router.model = edge
    try:
        unknown = asyncio.create_task(router.parse("пусть будет темно"))
        assert (await router.parse("включи свет на кухне")).handler == "hassil"
        assert (await unknown).code == "gigaedge_timeout"
        assert not edge.ready and counter.read_text().splitlines() == ["start"]
        assert (await router.parse("включи свет на кухне")).status == "matched"
        control.call.assert_not_awaited()
    finally:
        await edge.close()


async def test_llm_http_diagnostics_do_not_execute(config, components, setup, monkeypatch):
    router, control, _, model = setup
    model.generate.return_value = Generation([call(0, False)])
    config.matter.enabled = config.wake_word.enabled = True
    phrase = "Погаси люстру на кухне и включи торшер в гостиной"
    components.recognizer.recognize = lambda *_: transcript(phrase)
    monkeypatch.setattr("voice.service.MatterControl", lambda _: control)
    app = create_app(config, component_loader=lambda _: components)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test") as client:
        app.state.service.router.model = model
        wake = wav_bytes(signal((80, 25000), (320, 4000), (200, 0)))
        upload = {"file": ("command.wav", wake)}
        intent = (await client.post("/api/v1/intent", json={"text": phrase})).json()
        assert len(intent["actions"]) == 2
        direct = (await client.post("/api/v1/transcribe", files=upload)).json()
        assert direct["intent_result"]["handler"] == "gigaedge" and direct["execution"] is None
        result = (await client.post("/api/v1/pipeline", files=upload)).json()["results"][0]
        assert result["execution"] is None and len(result["intent_result"]["actions"]) == 2
        assert "gigaedge_diagnostics" not in result["intent_result"]
        overview = (await client.get("/api/v1/overview")).json()
        response, = overview["entries"][-1]["gigaedge_diagnostics"]
        assert response["expected_calls"] == 1
        assert [(proposal["call"], proposal["device_name"], proposal["decision"]) for proposal in response["calls"]] == [
            (call(0, False), "Люстра", "accepted"),
        ]
        assert (await client.post("/api/v1/pipeline?execute=true", files={
            "file": ("no-wake.wav", wav_bytes(signal((320, 4000), (200, 0))))})).json()["results"] == []
        control.call.assert_not_awaited()


async def test_journal_keeps_skipped_calls_and_generation_errors(config, components, setup, monkeypatch):
    _, control, _, model = setup
    config.matter.enabled = config.wake_word.enabled = True
    components.recognizer.recognize = lambda *_: transcript("Пусть в доме станет темно")
    monkeypatch.setattr("voice.service.MatterControl", lambda _: control)
    app = create_app(config, component_loader=lambda _: components)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test") as client:
        app.state.service.router.model = model
        wake = wav_bytes(signal((80, 25000), (320, 4000), (200, 0)))
        upload = {"file": ("command.wav", wake)}
        path = "/api/v1/pipeline?execute=true"
        calls = [call(12, False), call(13, False)]
        model.generate.return_value = Generation(calls)
        result, = (await client.post(path, files=upload)).json()["results"]
        assert result["execution"]["status"] == "skipped"
        model.generate.side_effect = VoiceError("gigaedge_incomplete", "Incomplete generation")
        await client.post(path, files=upload)

        first, second = (await client.get("/api/v1/overview")).json()["entries"]
        first_response, = first["gigaedge_diagnostics"]
        assert first["code"] == "unknown_endpoint" and second["code"] == "gigaedge_incomplete"
        assert first_response["expected_calls"] == 1
        assert [item["call"] for item in first_response["calls"]] == calls
        assert [item["decision"] for item in first_response["calls"]] == ["unknown_endpoint", "unknown_endpoint"]
        assert second["gigaedge_diagnostics"] == [{"clause": None, "expected_calls": 1, "calls": None, "text": None}]
        control.call.assert_not_awaited()


async def test_diagnostics_keeps_separate_responses_for_each_retry(setup):
    router, _, _, model = setup
    model.generate.side_effect = [Generation([call(0, False)]), Generation([call(0, False)]), Generation([call(3, True)])]

    result = await router.parse("Погаси люстру на кухне и зажги напольную лампу в гостиной")

    first, kitchen, living_room = result._gigaedge_responses
    assert first.expected_calls == 2 and first.calls[0].decision is None
    assert kitchen.clause == "Погаси люстру на кухне" and kitchen.calls[0].decision == "accepted"
    assert living_room.clause == "зажги напольную лампу в гостиной" and living_room.calls[0].decision == "unknown_endpoint"


@pytest.mark.parametrize("available", [True, False])
async def test_model_failure_preserves_local_actions(setup, available):
    router, control, devices, model = setup
    model.ready = available
    model.error = "gigaedge_unavailable"
    model.generate.side_effect = VoiceError("gigaedge_incomplete", "Incomplete generation")
    result = transcript("Погаси люстру на кухне и включи торшер в гостиной")
    result.intent_result = await router.parse(result.text)
    assert result.intent_result.command is None
    assert (await control.execute(result)).status == "partial_failure"
    unresolved, local = result.intent_result.actions
    assert unresolved.code == ("gigaedge_incomplete" if available else "gigaedge_unavailable")
    assert local.outcome == "confirmed"
    control.call.assert_awaited_once_with("set_device_power", {"device_id": "99", "endpoint_id": 7, "on": True})


async def test_unsupported_model_action_preserves_local_action(setup):
    router, control, _, model = setup
    model.generate.return_value = Generation([{"name": "set_device_power", "arguments": {"device_id": "light_0", "on": True}}])
    result = transcript("Погаси люстру на кухне и выключи торшер в гостиной")
    result.intent_result = await router.parse(result.text)
    assert (await control.execute(result)).status == "partial_failure"
    assert result.intent_result.actions[0].code == "unsupported"
    control.call.assert_awaited_once_with("set_device_power", {"device_id": "99", "endpoint_id": 7, "on": False})


async def test_model_without_a_proposal_skips_execution(setup):
    router, control, _, model = setup
    reply = "Я могу помочь с управлением устройствами."
    model.generate.return_value = Generation([], reply)
    result = transcript("Какая погода на кухне")
    result.intent_result = await router.parse(result.text)
    result.execution = await control.execute(result)
    assert (result.execution.status, result.execution.code) == ("skipped", "unknown")
    control.call.assert_not_awaited()
    journal = VoiceJournal()
    journal.record("http_wav", result=result)
    assert journal.entries[-1]["gigaedge_diagnostics"] == [
        {"clause": None, "expected_calls": 1, "calls": [], "text": reply},
    ]


@pytest.mark.parametrize("index,endpoint_id", [(0, 7), (1, 8)])
async def test_model_uses_proposed_channel_of_a_multi_channel_device(setup, index, endpoint_id):
    router, control, devices, model = setup
    devices[0]["endpoints"].append(dict(devices[0]["endpoints"][0], id=8, name="Ночная лампа"))
    assert await control.refresh()
    model.generate.return_value = Generation([call(index, False)])
    result = transcript("Отключи выбранный канал")
    result.intent_result = await router.parse(result.text)
    outcome = await control.execute(result)
    assert outcome.status == "confirmed"
    control.call.assert_awaited_once_with("set_device_power", {
        "device_id": devices[0]["id"], "endpoint_id": endpoint_id, "on": False,
    })


async def test_error_loading_weights_keeps_routing(tmp_path, setup):
    router, control, _, _ = setup
    edge = GigaEdge(tmp_path)
    await edge.start()
    try:
        router.model = edge
        assert not edge.ready and edge.error == "models_missing"
        assert (await router.parse("включи свет на кухне")).handler == "hassil"
        result = await router.parse("пусть на кухне будет темно")
        assert (result.status, result.code) == ("unknown", "models_missing")
        control.call.assert_not_awaited()
    finally:
        await edge.close()


async def test_successive_generations_share_worker(tmp_path, monkeypatch):
    worker = tmp_path / "matterpod-gigaedge"
    worker.write_text("""#!/bin/sh
echo '{"ready":true}'
while read -r line; do
    case "$line" in
        *погода*) echo '{"calls":[],"text":" Я управляю устройствами. "}' ;;
        *) echo '{"calls":[]}' ;;
    esac
done
""")
    worker.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    edge = GigaEdge(tmp_path)
    monkeypatch.setattr(edge, "_graph", lambda: tmp_path)
    await edge.start()
    try:
        pid = edge.process.pid
        for text, reply in [("Какая погода?", "Я управляю устройствами."), ("погаси там свет", None)]:
            assert await edge.generate("scene", text, []) == Generation([], reply)
            assert edge.process.pid == pid
    finally:
        await edge.close()


@pytest.mark.parametrize("verb,on", [("включи", True), ("выключи", False)])
async def test_clarification_preserves_direction_and_does_not_repeat_confirmed_action(setup, verb, on):
    router, control, devices, model = setup
    devices.append(device("999", "Гостиная", "Торшер"))
    await control.refresh()
    model.generate.return_value = Generation([call(0, False)])
    key = ("microphone", True, None)
    first = transcript(f"Погаси люстру на кухне и {verb} торшер в гостиной")
    first.intent_result = await router.parse(first.text, key)
    first.execution = await control.execute(first)
    router.remember(key, first.text, first.intent_result, first.execution)
    control.call.reset_mock()
    model.generate.reset_mock(return_value=True)
    model.generate.return_value = Generation([call(2, not on)])
    second = transcript("Второй, пожалуйста")
    second.intent_result = await router.parse(second.text, key)
    assert (await control.execute(second)).status == "confirmed"
    control.call.assert_awaited_once_with("set_device_power", {"device_id": "999", "endpoint_id": 7, "on": on})
    model.generate.assert_not_awaited()
