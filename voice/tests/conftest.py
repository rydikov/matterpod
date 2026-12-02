import io

import numpy as np
import pytest
import soundfile as sf

from voice.config import Config
from voice.contracts import Components, RecognitionResult, VoiceError


class Wake:
    frame_samples = 1280
    def reset(self):
        pass
    def predict(self, audio):
        return float(np.max(np.abs(audio.astype(np.int32))) >= 20000)


class Vad:
    frame_samples = 512
    def reset(self):
        pass
    def predict(self, audio):
        return float(np.mean(np.abs(audio.astype(np.int32))) > 1000)


class Recognizer:
    def __init__(self):
        self.calls = []
    def recognize(self, audio, cancelled=lambda: False):
        if cancelled():
            raise VoiceError("recognition_cancelled", "Cancelled", 499)
        self.calls.append(audio.copy())
        duration = len(audio) / 16
        return RecognitionResult(text="включи свет на кухне", model="test-double", audio_duration_ms=duration, inference_duration_ms=10, rtf=10 / duration)


@pytest.fixture
def config():
    return Config.model_validate({
        "wake_word": {"enabled": False},
        "matter": {"enabled": False},
        "vad": {"min_speech_ms": 64, "silence_duration_ms": 96, "pre_roll_ms": 80, "speech_start_timeout_ms": 300},
    })


@pytest.fixture
def components():
    return Components(Wake, Vad, Recognizer())


def wav_bytes(samples, rate=16000, subtype="PCM_16"):
    data = io.BytesIO()
    sf.write(data, samples, rate, format="WAV", subtype=subtype)
    return data.getvalue()


def signal(*parts):
    return np.concatenate([np.full(int(ms * 16), level, dtype="<i2") for ms, level in parts])
