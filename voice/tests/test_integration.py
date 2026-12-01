"""Real CPU models and public fixtures. These tests never download anything."""

import asyncio
import os
from pathlib import Path

import httpx
import numpy as np
import pytest

from voice.api import create_app
from voice.audio import WavAudioSource, decode_wav
from voice.backends import OpenWakeWordDetector, load_components
from voice.benchmark import score
from voice.config import Config
from voice.fixtures import RUSSIAN_REFERENCE
from voice.observability import Metrics
from voice.pipeline import VoicePipeline
from voice.scheduler import RecognitionScheduler

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def assets():
    models = Path(os.getenv("VOICE_MODELS_DIR", "/models"))
    audio = Path(os.getenv("TEST_AUDIO_DIR", "/audio"))
    if not (models / "gigaam/model.weights").is_file() or not (audio / "russian.wav").is_file():
        pytest.skip("Prepare models and public audio first; see voice/README.md")
    config = Config(models_dir=models)
    return config, audio, load_components(config)


def test_real_gigaam_russian_silence_and_reuse(assets):
    cfg, audio, components = assets
    recognizer = components.recognizer
    identity = id(recognizer.session)
    result = recognizer.recognize(decode_wav(audio / "russian.wav"))
    counts = score(RUSSIAN_REFERENCE, result.text)
    # Tolerate acoustic/model differences; this is not a performance promise.
    assert counts["word_errors"] / counts["reference_words"] < .15
    assert result.model == "gigaam-v4-e2e-rnnt" and result.inference_duration_ms > 0
    assert result.rtf == result.inference_duration_ms / result.audio_duration_ms
    assert recognizer.recognize(np.zeros(16000, dtype=np.int16)).text == ""
    assert id(recognizer.session) == identity


def test_real_silero_speech_silence_noise_and_state_isolation(assets):
    cfg, audio, components = assets
    first, second = components.vad_factory(), components.vad_factory()
    speech = decode_wav(audio / "russian.wav")
    scores = [first.predict(speech[i:i + 512]) for i in range(0, len(speech) - 512, 512)]
    assert max(scores) > .8
    silence = np.zeros(512, dtype=np.int16)
    initial = second.predict(silence)
    first.reset()
    assert first.predict(silence) == initial
    noise = np.random.default_rng(42).integers(-50, 50, (30, 512), dtype=np.int16)
    assert max(first.predict(frame) for frame in noise) < .5


def test_real_openwakeword_custom_model_and_default_negative(assets):
    cfg, audio, components = assets
    path = audio / "hey_mycroft_v0.1.onnx"
    if not path.exists():
        pytest.skip("Run voice.fixtures for the official positive wake-word fixture")
    # Upstream publishes a Mycroft positive WAV. It also verifies custom model
    # selection; default Jarvis is tested against silence and background noise.
    detector = OpenWakeWordDetector(cfg.models_dir, path)
    clip = np.concatenate((np.zeros(16000, dtype=np.int16), decode_wav(audio / "mycroft.wav"), np.zeros(16000, dtype=np.int16)))
    assert max(detector.predict(clip[i:i + 1280]) for i in range(0, len(clip) - 1280, 1280)) > .5
    detector = components.wake_factory()
    noise = np.random.default_rng(21).integers(-50, 50, (50, 1280), dtype=np.int16)
    assert max(detector.predict(frame) for frame in noise) < .5


async def test_real_full_pipeline_with_english_wake_and_russian_speech(assets):
    cfg, audio, components = assets
    cfg = cfg.model_copy(deep=True)
    cfg.wake_word.model = "hey_mycroft"
    cfg.wake_word.model_path = audio / "hey_mycroft_v0.1.onnx"
    if not cfg.wake_word.model_path.exists():
        pytest.skip("Run voice.fixtures")
    metrics = Metrics()
    scheduler = RecognitionScheduler(components.recognizer, metrics, 120)
    scheduler.start()
    events = []
    pipe = VoicePipeline(cfg, OpenWakeWordDetector(cfg.models_dir, cfg.wake_word.model_path), components.vad_factory(), scheduler, metrics,
                         emit=lambda kind, data: events.append((kind, data)))
    clip = np.concatenate((np.zeros(16000, dtype=np.int16), decode_wav(audio / "mycroft.wav"),
                           np.zeros(12800, dtype=np.int16), decode_wav(audio / "russian.wav"), np.zeros(16000, dtype=np.int16)))
    try:
        results = await pipe.run(WavAudioSource(clip))
        assert results and any(kind == "wake_word" for kind, _ in events)
        text = " ".join(result.text for result in results).casefold()
        assert "лукоморья" in text and "похвал" in text
        assert pipe.state == "IDLE"
    finally:
        await scheduler.close()


async def test_real_api_transcribe_and_offline_readiness(assets):
    cfg, audio, components = assets
    app = create_app(cfg, component_loader=lambda _: components)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as http:
        assert (await http.get("/health")).status_code == 200
        response = await http.post("/api/v1/transcribe", files={"file": ("example.wav", (audio / "russian.wav").read_bytes())})
        assert response.status_code == 200, response.text
        assert "лукоморья" in response.json()["text"].casefold()
