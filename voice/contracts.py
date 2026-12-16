from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol

import numpy as np
from pydantic import BaseModel, PrivateAttr

from .intent import IntentResult

SAMPLE_RATE = 16000
FRAME_SAMPLES = 320


class State(StrEnum):
    IDLE = "IDLE"
    WAKE_WORD_DETECTED = "WAKE_WORD_DETECTED"
    WAITING_FOR_SPEECH = "WAITING_FOR_SPEECH"
    RECORDING = "RECORDING"
    RECOGNIZING = "RECOGNIZING"
    COMPLETED = "COMPLETED"


@dataclass(frozen=True)
class AudioFrame:
    samples: np.ndarray  # mono little-endian int16, unpadded valid samples
    offset: int


class ExecutionResult(BaseModel):
    _message: str | None = PrivateAttr(default=None)
    status: Literal["confirmed", "partial_failure", "failed", "unconfirmed", "skipped"]
    mode: Literal["demo", "real"] | None = None
    code: str | None = None
    # Structured result of the controller's power tool (including each room channel).
    data: dict | None = None


class SatelliteContext(BaseModel):
    id: str
    name: str
    room: str
    room_revision: int
    room_valid: bool


class RecognitionResult(BaseModel):
    success: bool = True
    text: str
    model: str
    backend: str = "onnx"
    device: str = "cpu"
    quantization: str = "int8_encoder_fp32_decoder"
    audio_duration_ms: float
    inference_duration_ms: float
    rtf: float
    queue_duration_ms: float = 0
    processing_duration_ms: float = 0
    intent_result: IntentResult | None = None
    execution: ExecutionResult | None = None
    end_reason: str = "direct"


class VoiceError(Exception):
    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


class AudioSource(Protocol):
    realtime: bool
    def __aiter__(self) -> AsyncIterator[AudioFrame]: ...
    async def close(self) -> None: ...


class WakeWordDetector(Protocol):
    frame_samples: int
    def predict(self, samples: np.ndarray) -> float: ...
    def reset(self) -> None: ...


class VoiceActivityDetector(Protocol):
    frame_samples: int
    def predict(self, samples: np.ndarray) -> float: ...
    def reset(self) -> None: ...


class SpeechRecognizer(Protocol):
    def recognize(self, samples: np.ndarray, cancelled: Callable[[], bool]) -> RecognitionResult: ...


class AudioPipeline(Protocol):
    state: State
    async def run(self, source: AudioSource) -> list[RecognitionResult]: ...


@dataclass
class Components:
    wake_factory: Callable[[], WakeWordDetector]
    vad_factory: Callable[[], VoiceActivityDetector]
    recognizer: SpeechRecognizer
