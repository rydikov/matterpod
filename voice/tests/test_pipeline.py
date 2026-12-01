import asyncio
import contextlib
import threading
import time

import numpy as np
import pytest

from voice.audio import WavAudioSource
from voice.contracts import State, VoiceError
from voice.observability import EventBus, Metrics
from voice.pipeline import VoicePipeline
from voice.scheduler import RecognitionScheduler
from .conftest import Recognizer, Wake, Vad, signal


@contextlib.asynccontextmanager
async def running(config, components):
    metrics = Metrics()
    scheduler = RecognitionScheduler(components.recognizer, metrics, config.asr.timeout_seconds)
    scheduler.start()
    events = []
    pipe = VoicePipeline(config, components.wake_factory(), components.vad_factory(), scheduler, metrics,
                         emit=lambda kind, data: events.append((kind, data)))
    try:
        yield pipe, events
    finally:
        await scheduler.close()


async def test_speech_end_state_machine_preroll_and_reuse(config, components):
    async with running(config, components) as (pipe, events):
        audio = signal((60, 0), (500, 4000), (180, 0))
        results = await pipe.run(WavAudioSource(audio))
        assert len(results) == 1 and results[0].end_reason == "silence"
        assert pipe.state == State.IDLE and not pipe.active
        states = [data["state"] for kind, data in events if kind == "state"]
        assert states[:4] == ["WAITING_FOR_SPEECH", "RECORDING", "RECOGNIZING", "COMPLETED"]
        recorded = components.recognizer.calls[0]
        assert np.count_nonzero(recorded) == 500 * 16
        assert recorded[0] == 0 and recorded[-1] == 0
        assert results[0].audio_duration_ms <= len(audio) / 16
        assert await pipe.run(WavAudioSource(signal((150, 0)))) == []
        assert len(components.recognizer.calls) == 1


async def test_wake_word_and_cooldown(config, components):
    config.wake_word.enabled = True
    async with running(config, components) as (pipe, events):
        audio = signal((200, 0), (80, 25000), (500, 4000), (200, 0))
        results = await pipe.run(WavAudioSource(audio))
        assert len(results) == 1
        assert any(kind == "wake_word" for kind, data in events)
        assert any(data.get("state") == "WAKE_WORD_DETECTED" for kind, data in events)
        activations = await pipe.run(WavAudioSource(signal((1600, 25000))), wake_only=True)
        assert len(activations) == 1


async def test_silence_noise_short_speech_and_timeout(config, components):
    async with running(config, components) as (pipe, events):
        noise = np.random.default_rng(4).integers(-100, 100, 16000, dtype=np.int16)
        assert await pipe.run(WavAudioSource(noise)) == []
        assert any(data.get("code") == "speech_start_timeout" for kind, data in events)
        assert await pipe.run(WavAudioSource(signal((32, 4000), (500, 0)))) == []
        assert not components.recognizer.calls


async def test_maximum_and_eof_unpadded(config, components):
    config.vad.max_speech_ms = 500
    async with running(config, components) as (pipe, events):
        results = await pipe.run(WavAudioSource(signal((700, 4000))))
        assert results[0].end_reason == "max_duration"
        assert results[0].audio_duration_ms == 500
        results = await pipe.run(WavAudioSource(np.full(2011, 4000, dtype=np.int16)))
        assert results[0].end_reason == "end_of_stream"
        assert results[0].audio_duration_ms == 2011 / 16


async def test_one_command_per_stream_and_real_time_drain(config, components):
    started = threading.Event()
    original = components.recognizer.recognize
    def slow(audio, cancelled):
        started.set()
        time.sleep(.4)
        return original(audio, cancelled)
    components.recognizer.recognize = slow
    async with running(config, components) as (pipe, events):
        # The second short utterance arrives while recognition is busy.
        audio = signal((120, 4000), (120, 0), (100, 4000), (300, 0))
        task = asyncio.create_task(pipe.run(WavAudioSource(audio, "realtime")))
        await asyncio.sleep(.05)
        with pytest.raises(VoiceError) as error:
            await pipe.run(WavAudioSource(audio))
        assert error.value.code == "stream_busy"
        results = await task
        assert len(results) == 1 and pipe.state == State.IDLE


async def test_asr_timeout_releases_only_after_worker_stops(config, components):
    stopped = threading.Event()
    def blocked(audio, cancelled):
        while not cancelled():
            time.sleep(.005)
        stopped.set()
        raise VoiceError("recognition_cancelled", "Cancelled")
    components.recognizer.recognize = blocked
    config.asr.timeout_seconds = .04
    async with running(config, components) as (pipe, events):
        with pytest.raises(VoiceError) as error:
            await pipe.run(WavAudioSource(signal((100, 4000), (150, 0))))
        assert error.value.code == "recognition_timeout"
        assert stopped.is_set() and pipe.state == State.IDLE and not pipe.active


def test_slow_sse_subscriber_is_disconnected_without_history():
    metrics = Metrics()
    bus = EventBus(metrics)
    slow = bus.subscribe()
    for i in range(40):
        bus.publish("state", {"state": "IDLE"})
    assert slow not in bus.listeners and slow.get_nowait() is None
    assert bus.subscribe().empty()


async def test_shared_asr_serializes_and_prioritizes_background(components):
    first_started = threading.Event()
    release = threading.Event()
    order = []
    active = peak = 0
    original = components.recognizer.recognize
    def recognize(audio, cancelled):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        order.append(int(audio[0]))
        try:
            if len(order) == 1:
                first_started.set()
                release.wait(3)
            return original(audio, cancelled)
        finally:
            active -= 1
    components.recognizer.recognize = recognize
    scheduler = RecognitionScheduler(components.recognizer, Metrics(), 5)
    scheduler.start()
    tasks = []
    try:
        tasks.append(asyncio.create_task(scheduler.submit(np.ones(500, dtype=np.int16))))
        async with asyncio.timeout(3):
            while not first_started.is_set(): await asyncio.sleep(.005)
        tasks.append(asyncio.create_task(scheduler.submit(np.full(500, 2, dtype=np.int16))))
        tasks.append(asyncio.create_task(scheduler.submit(np.full(500, 3, dtype=np.int16), "background")))
        async with asyncio.timeout(3):
            while scheduler.queue.qsize() < 2: await asyncio.sleep(.005)
        release.set()
        await asyncio.gather(*tasks)
        assert order == [1, 3, 2] and peak == 1
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await scheduler.close()
