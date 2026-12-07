import asyncio
import tempfile
import threading
import time

import httpx
import numpy as np
import pytest

from voice.api import create_app
from voice.audio import WavAudioSource
from voice.contracts import VoiceError, State
from .conftest import signal, wav_bytes


async def test_api_metadata_pipeline_and_single_model_load(config, components):
    calls = []
    def loader(cfg):
        calls.append(cfg)
        return components
    app = create_app(config, component_loader=loader)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as http:
        assert (await http.get("/health")).status_code == 200
        assert (await http.get("/status")).json()["state"] == "IDLE"
        audio = wav_bytes(signal((120, 0), (400, 4000), (300, 0)))
        for _ in range(2):
            response = await http.post("/api/v1/transcribe", files={"file": ("command.wav", audio)})
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["success"] and result["text"] == "включи свет на кухне"
            assert result["audio_duration_ms"] == 820
            assert result["rtf"] == result["inference_duration_ms"] / 820
        response = await http.post("/api/v1/pipeline", files={"file": ("command.wav", audio)})
        assert response.status_code == 200, response.text
        assert len(response.json()["results"]) == 1
        assert len(calls) == 1
        status = (await http.get("/status")).json()
        assert not status["http_busy"] and status["http_state"] == "IDLE"
        assert "text" not in status
        metrics = (await http.get("/metrics")).text
        assert 'voice_recognized_commands_total{source="http"} 3.0' in metrics
        assert "command.wav" not in metrics and "включи" not in metrics
        assert "/api/v1/events" in (await http.get("/openapi.json")).json()["paths"]


async def test_upload_validation_and_no_disk_spooling(config, components, monkeypatch):
    app = create_app(config, component_loader=lambda cfg: components)
    def forbid_disk(*args, **kwargs):
        raise AssertionError("Recording was written to disk")
    monkeypatch.setattr(tempfile.SpooledTemporaryFile, "rollover", forbid_disk)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as http:
        # Exceeds Starlette's usual 1 MiB spool threshold.
        audio = wav_bytes(np.zeros((48000 * 7, 2), dtype=np.float32), rate=48000)
        response = await http.post("/api/v1/transcribe", files={"file": ("big.wav", audio)})
        assert response.status_code == 200, response.text
        for body, code in [(b"not wav", "invalid_audio"), (wav_bytes(np.empty(0)), "empty_audio")]:
            response = await http.post("/api/v1/transcribe", files={"file": ("test.wav", body)})
            assert response.status_code == 422 and response.json()["error"]["code"] == code
        assert (await http.post("/api/v1/transcribe", content=b"hello")).status_code == 415
        assert (await http.post("/api/v1/transcribe", files={"other": ("x", audio)})).status_code == 400
        assert (await http.post("/api/v1/pipeline?mode=invalid", files={"file": ("x", audio)})).status_code == 422
        assert (await http.post("/api/v1/transcribe", files={"file": ("x", audio)}, headers={"origin": "https://other.invalid"})).status_code == 403
        config.api.max_upload_bytes = 1024
        assert (await http.post("/api/v1/transcribe", files={"file": ("x", audio)})).status_code == 413


async def test_http_admission_does_not_reset_background(config, components):
    original = components.recognizer.recognize
    entered = threading.Event()
    release = threading.Event()
    def slow(audio, cancelled):
        entered.set()
        while not release.wait(.01):
            if cancelled():
                raise VoiceError("recognition_cancelled", "Cancelled")
        return original(audio, cancelled)
    components.recognizer.recognize = slow
    app = create_app(config, component_loader=lambda cfg: components)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as http:
        svc = app.state.service
        background = asyncio.create_task(svc.background_pipeline.run(WavAudioSource(signal((500, 0)), "realtime"), collect_results=False))
        try:
            async with asyncio.timeout(2):
                while svc.background_pipeline.state == State.IDLE:
                    await asyncio.sleep(.005)
            task = asyncio.create_task(http.post("/api/v1/transcribe", files={"file": ("x.wav", wav_bytes(signal((500, 4000))))}))
            async with asyncio.timeout(5):
                while not entered.is_set():
                    await asyncio.sleep(.01)
            assert (await http.get("/health")).status_code == 200
            response = await http.post("/api/v1/wake-word", files={"file": ("x", b"bad")})
            assert response.status_code == 429
            assert svc.background_pipeline.state == State.WAITING_FOR_SPEECH
        finally:
            release.set()
            await task
            await background


async def test_missing_models_diagnostic_no_download(config):
    def unavailable(cfg):
        raise VoiceError("models_missing", "Prepare models", 503)
    app = create_app(config, component_loader=unavailable)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as http:
        health = await http.get("/health")
        assert health.status_code == 503 and health.json()["error"] == "models_missing"
        assert (await http.post("/api/v1/transcribe", files={"file": ("x", b"bad")})).status_code == 503
        assert (await http.get("/status")).json()["state"] == "IDLE"


async def test_overview_journals_attempts_once_and_excludes_direct_tests(config, components):
    config.wake_word.enabled = True
    app = create_app(config, component_loader=lambda _: components)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as http:
        async def upload(endpoint, *parts):
            return await http.post("/api/v1/" + endpoint, files={"file": ("cmd.wav", wav_bytes(signal(*parts)))})

        await http.post("/api/v1/intent", json={"text": "включи свет"})
        await upload("transcribe", (400, 4000))
        await upload("wake-word", (80, 25000))
        assert (await http.get("/api/v1/overview")).json()["entries"] == []
        await upload("pipeline", (400, 4000), (200, 0))
        await upload("pipeline", (80, 25000), (500, 0))
        await upload("pipeline", (80, 25000), (400, 4000), (200, 0))
        response = await http.get("/api/v1/overview")
        assert response.headers["cache-control"] == "no-store"
        overview = response.json()
        assert overview["wake_word"] == {"enabled": True, "model": "Алиса"}
        assert overview["last_activation"]["source"] == "http_wav"
        rows = overview["entries"]
        assert [r["code"] for r in rows] == ["wake_not_detected", "speech_start_timeout", None]
        assert rows[2]["outcome"] == "diagnostic" and rows[2]["text"] == "включи свет на кухне"
        assert len({r["id"] for r in rows}) == 3
        assert [r["at"] for r in rows] == sorted(r["at"] for r in rows)
        assert (await http.get("/api/v1/overview")).json()["entries"] == rows


def test_journal_retains_latest_hundred():
    from voice.journal import VoiceJournal
    journal = VoiceJournal()
    for i in range(105):
        journal.record("http_wav", code=str(i))
    assert [r["code"] for r in journal.entries] == [str(i) for i in range(5, 105)]
    assert not VoiceJournal().entries


def test_journal_keeps_partial_group_channel_results():
    from voice.contracts import ExecutionResult, RecognitionResult
    from voice.journal import VoiceJournal
    result = RecognitionResult(text="погаси весь свет в гостиной", model="test",
                               audio_duration_ms=1000, inference_duration_ms=10, rtf=.01)
    result.execution = ExecutionResult(status="partial_failure", mode="demo", code="partial_failure", data={
        "results": [{"device_id": "101", "endpoint_id": 3, "success": True,
                     "device_name": "Орбитальный свет", "endpoint_name": "Основной свет"},
                    {"device_id": "102", "endpoint_id": 4, "success": False, "error": {"code": "device_unavailable"}}]})
    journal = VoiceJournal()
    journal.record("microphone", result=result)
    row = journal.entries[0]
    assert row["outcome"] == "partial_failure" and row["mode"] == "demo"
    assert row["channels"] == [{"device": "101", "endpoint_id": 3, "success": True, "code": None,
                                "device_name": "Орбитальный свет", "endpoint_name": "Основной свет"},
                               {"device": "102", "endpoint_id": 4, "success": False, "code": "device_unavailable"}]
