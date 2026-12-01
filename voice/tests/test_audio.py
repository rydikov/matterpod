import asyncio
import io
import time

import numpy as np
import pytest
import soundfile as sf
from pydantic import ValidationError

from voice.audio import FrameBuffer, HttpAudioSource, WavAudioSource, decode_wav
from voice.config import load_config
from voice.contracts import VoiceError
from voice.benchmark import normalize, score, summarize
from .conftest import wav_bytes


@pytest.mark.parametrize("rate", [8000, 16000, 44100, 48000])
@pytest.mark.parametrize("subtype", ["PCM_U8", "PCM_16", "PCM_24", "PCM_32", "FLOAT", "DOUBLE"])
def test_stereo_resampling_and_conversion(rate, subtype):
    tone = np.sin(2 * np.pi * 440 * np.arange(rate) / rate).astype(np.float32) * 0.3
    stereo = np.column_stack((tone, tone * 0.5))
    result = decode_wav(wav_bytes(stereo, rate, subtype))
    assert result.dtype == np.dtype("<i2") and result.shape == (16000,)
    expected = np.sin(2 * np.pi * 440 * np.arange(16000) / 16000) * .225
    assert np.sqrt(np.mean((result[100:-100] / 32768 - expected[100:-100]) ** 2)) < .01


def test_wav_limits_invalid_files_and_nonfinite():
    for data, code in [(b"bad", "invalid_audio"), (wav_bytes(np.empty(0)), "empty_audio"),
                       (wav_bytes(np.array([np.nan]), subtype="FLOAT"), "invalid_audio")]:
        with pytest.raises(VoiceError) as error:
            decode_wav(data)
        assert error.value.code == code
    with pytest.raises(VoiceError, match="exceeds"):
        decode_wav(wav_bytes(np.zeros(32000)), max_seconds=1)
    flac = io.BytesIO()
    sf.write(flac, np.zeros(1600), 16000, format="FLAC")
    with pytest.raises(VoiceError) as error:
        decode_wav(flac.getvalue())
    assert error.value.status == 415


def test_float_clipping_and_frame_boundaries():
    assert decode_wav(wav_bytes(np.array([-2, -1, 0, 1, 2], dtype=np.float32), subtype="FLOAT")).tolist() == [-32768, -32768, 0, 32767, 32767]
    audio = np.arange(10003, dtype=np.int16)
    for size in (512, 1280):
        buffer = FrameBuffer(size)
        frames = [frame for chunk in np.array_split(audio, 31) for frame in buffer.push(chunk)]
        np.testing.assert_array_equal(np.concatenate([*frames, buffer.data]), audio)
        assert all(len(f) == size for f in frames)


async def test_source_parity_and_realtime_pacing(tmp_path):
    data = wav_bytes(np.zeros(1600, dtype=np.float32))
    path = tmp_path / "test.wav"
    path.write_bytes(data)
    file = WavAudioSource.from_path(path)
    http = HttpAudioSource.from_upload(data)
    file_frames = [p async for p in file]
    http_frames = [p async for p in http]
    assert [p.offset for p in file_frames] == [p.offset for p in http_frames]
    np.testing.assert_array_equal(np.concatenate([p.samples for p in file_frames]), np.concatenate([p.samples for p in http_frames]))
    realtime = HttpAudioSource.from_upload(data, "realtime")
    start = time.monotonic()
    assert len([p async for p in realtime]) == 5
    assert time.monotonic() - start >= .09


def test_config_precedence_and_rejected_placeholders(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("asr:\n  threads: 2\n")
    cfg = load_config(path, {"VOICE_ASR__THREADS": "3", "VOICE_WAKE_WORD__ENABLED": "false"})
    assert cfg.asr.threads == 3 and not cfg.wake_word.enabled
    for env in ({"VOICE_ASR__BACKEND": "rknn"}, {"VOICE_ASR__QUANTIZATION": "fp16"}, {"VOICE_AUDIO__SOURCE": "wav"}):
        with pytest.raises(ValidationError):
            load_config(environ=env)


def test_corpus_metrics_use_pooled_counts():
    assert normalize(" ЁЖ,  ВКЛЮЧИ! ") == "еж включи"
    rows = [{**score("один два три", "один два"), "inference_duration_ms": 100, "audio_duration_ms": 1000},
            {**score("четыре", "пять"), "inference_duration_ms": 300, "audio_duration_ms": 1000}]
    result = summarize(rows)
    assert result["wer"] == .5 and result["rtf"] == .2
    assert result["mean_inference_ms"] == 200 and result["p95_inference_ms"] == 290


@pytest.mark.parametrize("overflow", [False, True])
async def test_microphone_resampling_and_overflow_cleanup(config, monkeypatch, overflow):
    from types import SimpleNamespace
    from voice.audio import MicrophoneAudioSource
    streams = []
    class RawInputStream:
        def __init__(self, **kwargs):
            self.kwargs, self.active, self.closed = kwargs, False, False
            streams.append(self)
        def start(self):
            self.active = True
            rate = self.kwargs["samplerate"]
            frame_size = self.kwargs["blocksize"]
            for i in range(40):
                tone = (np.sin(2 * np.pi * 440 * (np.arange(frame_size) + i * frame_size) / rate) * 12000).astype("<i2")
                self.kwargs["callback"](tone.tobytes(), frame_size, None, SimpleNamespace(input_overflow=False))
        def close(self):
            self.active, self.closed = False, True
    monkeypatch.setattr("sounddevice.RawInputStream", RawInputStream)
    config.audio.queue_duration_ms = 100 if overflow else 2000
    source = MicrophoneAudioSource(config.audio)
    iterator = source.__aiter__()
    try:
        if overflow:
            with pytest.raises(VoiceError) as error:
                await anext(iterator)
            assert error.value.code == "audio_overflow"
        else:
            packets = [await anext(iterator) for _ in range(10)]
            assert [p.offset for p in packets] == list(range(0, 3200, 320))
            pcm = np.concatenate([p.samples for p in packets])
            assert pcm.dtype == np.dtype("<i2")
            frequency = np.argmax(np.abs(np.fft.rfft(pcm))) * 16000 / len(pcm)
            assert frequency == 440
    finally:
        await iterator.aclose()
        await source.close()
    assert streams[0].closed and not source.ready
