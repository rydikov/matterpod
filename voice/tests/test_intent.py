import shutil
from pathlib import Path

import httpx
import pytest
import yaml

from voice.api import create_app
from voice.audio import WavAudioSource
from voice.contracts import VoiceError
from voice.intent import IntentRecognizer
from .conftest import signal, wav_bytes


@pytest.fixture(scope="module")
def recognizer():
    return IntentRecognizer()


@pytest.mark.parametrize("text,name,device,parameters", [
    ("Пожалуйста, включи свет на кухне!", "light.turn_on", "kitchen_light", {}),
    ("Включи свет в гостинной", "light.turn_on", "living_room_light", {}),
    ("включи свет в гостиной", "light.turn_on", "living_room_light", {}),
    ("выключи свет в зале", "light.turn_off", "living_room_light", {}),
    ("погаси ночник", "light.turn_off", "bedroom_light", {}),
    ("поставь яркость на кухне на пятьдесят процентов", "light.set_brightness", "kitchen_light", {"brightness_pct": 50}),
    ("сделай свет на кухне на 0%", "light.set_brightness", "kitchen_light", {"brightness_pct": 0}),
    ("установи яркость лампы в спальне на 80 процентов", "light.set_brightness", "bedroom_light", {"brightness_pct": 80}),
    ("выставь цветовую температуру на кухне на четыре тысячи кельвинов", "light.set_color_temperature", "kitchen_light", {"color_temperature_k": 4000}),
    ("поставь цветовую температуру на кухне на 4000 кельвинов", "light.set_color_temperature", "kitchen_light", {"color_temperature_k": 4000}),
    ("установи тёплый свет в спальне", "light.set_color_temperature", "bedroom_light", {"color_temperature_k": 2700}),
    ("раздвинь занавески в зале", "cover.open", "living_curtains", {}),
    ("закрой жалюзи в спальне", "cover.close", "bedroom_curtains", {}),
    ("открой шторы в спальне на 100 процентов", "cover.set_position", "bedroom_curtains", {"position_pct": 100}),
    ("включи кондиционер", "climate.turn_on", "bedroom_climate", {}),
    ("выключи термостат", "climate.turn_off", "bedroom_climate", {}),
    ("установи температуру в спальне на двадцать два градуса", "climate.set_temperature", "bedroom_climate", {"temperature_c": 22}),
    ("переключи кондиционер на охлаждение", "climate.set_mode", "bedroom_climate", {"mode": "cool"}),
])
def test_recognized(recognizer, text, name, device, parameters):
    result = recognizer.recognize(text)
    assert result.status == "matched" and not result.candidates
    assert result.command.intent == name
    assert result.command.device == device
    assert result.command.parameters == parameters


@pytest.mark.parametrize("text", [
    "", "что на улице", "не включай свет на кухне", "включи чайник", "включи свет в гараже",
    "открой шторы на кухне", "выставь яркость на кухне на 101 процент",
    "установи температуру в спальне на -20 градусов", "поставь температуру в спальне на 22,5 градуса",
    "выключи ночник на кухне",
])
def test_unknown(recognizer, text):
    result = recognizer.recognize(text)
    assert result.status == "unknown" and result.command is None and not result.candidates


def test_ambiguous(recognizer):
    result = recognizer.recognize("погаси лампу")
    assert result.status == "ambiguous" and result.command is None
    assert sorted(candidate.device for candidate in result.candidates) == ["bedroom_light", "kitchen_light", "living_room_light"]


@pytest.mark.parametrize("phrase,on", [
    ("Выключи свет везде", False),
    ("Выключи весь свет в доме", False),
    ("Погаси весь свет", False),
    ("Включи освещение во всех комнатах", True),
])
def test_whole_home_light_group(recognizer, phrase, on):
    result = recognizer.recognize(phrase)
    assert result.status == "matched" and result.command is None and not result.candidates
    assert [action.command.device for action in result.actions] == ["kitchen_light", "bedroom_light", "living_room_light"]
    assert all(action.command.intent == ("light.turn_on" if on else "light.turn_off") for action in result.actions)


@pytest.mark.parametrize("phrase,targets", [
    ("Выключи свет на кухне и в спальне", [("light.turn_off", "kitchen_light"), ("light.turn_off", "bedroom_light")]),
    ("Выключи свет в спальне и гостиной", [("light.turn_off", "bedroom_light"), ("light.turn_off", "living_room_light")]),
    ("Выключи свет на кухне, в спальне и в гостиной", [
        ("light.turn_off", "kitchen_light"), ("light.turn_off", "bedroom_light"), ("light.turn_off", "living_room_light"),
    ]),
    ("Выключи кухонный свет и ночник", [("light.turn_off", "kitchen_light"), ("light.turn_off", "bedroom_light")]),
    ("Выключи ночник и ночника, затем включи ночник", [("light.turn_off", "bedroom_light"), ("light.turn_on", "bedroom_light")]),
    ("Выключи ночник, а потом включи ночник", [("light.turn_off", "bedroom_light"), ("light.turn_on", "bedroom_light")]),
])
def test_lists_and_chains(recognizer, phrase, targets):
    result = recognizer.recognize(phrase)
    assert result.status == "matched" and result.command is None
    assert [(part.command.intent, part.command.device) for part in result.actions] == targets


@pytest.mark.parametrize("phrase", [
    "Не включай свет на кухне", "Не выключай свет на кухне и в спальне",
    "Выключи свет везде, кроме кухни", "Выключи свет везде кроме кухни",
])
def test_restricted_scope_does_not_expand_into_power_actions(recognizer, phrase):
    result = recognizer.recognize(phrase)
    assert result.status in {"unsupported", "unknown"} and not result.command and all(not a.command for a in result.actions)


def test_custom_catalog_with_one_domain(tmp_path):
    shutil.copy(Path(__file__).parents[1] / "intents" / "ru.yaml", tmp_path)
    catalog = {
        "rooms": {"office": ["в кабинете"]},
        "devices": {"desk": {"domain": "light", "room": "office", "aliases": ["бра"]}},
    }
    (tmp_path / "catalog.yaml").write_text(yaml.safe_dump(catalog, allow_unicode=True), encoding="utf-8")
    custom = IntentRecognizer(tmp_path)
    assert custom.recognize("включи бра в кабинете").command.device == "desk"
    assert custom.recognize("закрой шторы в кабинете").status == "unknown"


async def test_text_endpoint_without_models(config):
    def unavailable(_):
        raise VoiceError("models_missing", "Prepare audio models", 503)
    app = create_app(config, component_loader=unavailable)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 503
        for text, expected in [("выключи свет", "ambiguous"), ("привет", "unknown"), ("выключи ночник", "matched")]:
            response = await client.post("/api/v1/intent", json={"text": text})
            assert response.status_code == 200 and response.json()["status"] == expected
        for text in ["  ", "а" * 513, 10]:
            assert (await client.post("/api/v1/intent", json={"text": text})).status_code == 422


async def test_audio_endpoints_emit_same_intent(config, components):
    app = create_app(config, component_loader=lambda _: components)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        expected = (await client.post("/api/v1/intent", json={"text": "включи свет на кухне"})).json()
        assert expected["command"]["room"] == "kitchen"
        upload = {"file": ("command.wav", wav_bytes(signal((120, 0), (400, 4000), (300, 0))))}
        direct = (await client.post("/api/v1/transcribe", files=upload)).json()
        segmented = (await client.post("/api/v1/pipeline", files=upload)).json()["results"][0]
        def semantic(result):
            duration = result.pop("parse_duration_ms")
            assert duration >= 0
            return result
        assert semantic(direct["intent_result"]) == semantic(segmented["intent_result"]) == semantic(expected)
        service = app.state.service
        queue = service.events.subscribe()
        await service.background_pipeline.run(WavAudioSource(signal((120, 0), (400, 4000), (300, 0))), collect_results=False)
        events = [queue.get_nowait() for _ in range(queue.qsize())]
        assert [semantic(e["intent_result"]) for e in events if e["event"] == "recognition"] == [expected]
