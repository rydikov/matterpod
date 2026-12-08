"""Strict, local configuration. No model fetching occurs here."""

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

DEFAULT_WAKE_WORD = "Алиса"


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class AudioConfig(Settings):
    source: Literal["none", "wav", "microphone"] = "none"
    sample_rate: Literal[16000] = 16000
    channels: Literal[1] = 1
    format: Literal["s16le"] = "s16le"
    frame_duration_ms: Literal[20] = 20
    microphone_device: str | int | None = None
    speaker_device: str = Field(default="default", min_length=1)
    capture_sample_rate: int = Field(default=48000, ge=8000, le=192000)
    capture_channels: Literal[1, 2] = 1
    wav_path: Path | None = None
    playback: Literal["batch", "realtime"] = "realtime"
    queue_duration_ms: int = Field(default=2000, ge=100, le=10000)


class WakeConfig(Settings):
    enabled: bool = True
    backend: Literal["openwakeword"] = "openwakeword"
    model: str = DEFAULT_WAKE_WORD
    model_path: Path | None = None
    threshold: float = Field(default=0.5, gt=0, le=1)
    cooldown_ms: int = Field(default=1500, ge=0, le=30000)


class VadConfig(Settings):
    backend: Literal["silero"] = "silero"
    threshold: float = Field(default=0.5, gt=0, le=1)
    min_speech_ms: int = Field(default=250, ge=32, le=5000)
    silence_duration_ms: int = Field(default=800, ge=32, le=10000)
    max_speech_ms: int = Field(default=15000, ge=500, le=20000)
    speech_start_timeout_ms: int = Field(default=5000, ge=100, le=30000)
    pre_roll_ms: int = Field(default=500, ge=0, le=2000)

    @model_validator(mode="after")
    def durations(self):
        if self.min_speech_ms >= self.max_speech_ms:
            raise ValueError("min_speech_ms must be less than max_speech_ms")
        return self


class AsrConfig(Settings):
    model: Literal["gigaam-v4-e2e-rnnt"] = "gigaam-v4-e2e-rnnt"
    backend: Literal["onnx"] = "onnx"
    device: Literal["cpu"] = "cpu"
    quantization: Literal["int8_encoder_fp32_decoder"] = "int8_encoder_fp32_decoder"
    threads: int = Field(default=4, ge=1, le=32)
    timeout_seconds: float = Field(default=120, gt=0, le=600)


class ApiConfig(Settings):
    host: str = "0.0.0.0"
    port: int = Field(default=8000, ge=1, le=65535)
    max_upload_bytes: int = Field(default=32 * 1024 * 1024, ge=1024, le=128 * 1024 * 1024)
    max_audio_seconds: int = Field(default=60, ge=1, le=300)
    transcribe_max_seconds: int = Field(default=15, ge=1, le=20)


class LogConfig(Settings):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_transcriptions: bool = False


class MatterConfig(Settings):
    enabled: bool = True
    base_url: str = "http://127.0.0.1:8080"
    refresh_seconds: int = Field(default=30, ge=1, le=3600)
    cache_path: Path = Path("/catalog/devices.json")


class Config(Settings):
    matter: MatterConfig = Field(default_factory=MatterConfig)
    models_dir: Path = Path("models")
    audio: AudioConfig = Field(default_factory=AudioConfig)
    wake_word: WakeConfig = Field(default_factory=WakeConfig)
    vad: VadConfig = Field(default_factory=VadConfig)
    asr: AsrConfig = Field(default_factory=AsrConfig)
    api: ApiConfig = Field(default_factory=ApiConfig)
    logging: LogConfig = Field(default_factory=LogConfig)

    @model_validator(mode="after")
    def sources(self):
        if self.audio.source == "wav" and self.audio.wav_path is None:
            raise ValueError("audio.wav_path is required for source=wav")
        if self.wake_word.model not in {DEFAULT_WAKE_WORD, "hey_jarvis"} and self.wake_word.model_path is None:
            raise ValueError("Custom wake word requires model_path")
        return self


def load_config(path: Path | str | None = None, environ=None) -> Config:
    env = os.environ if environ is None else environ
    path = path or env.get("VOICE_CONFIG")
    data = yaml.safe_load(Path(path).read_text()) if path else {}
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("Configuration must be a YAML mapping")
    for key, value in env.items():
        if not key.startswith("VOICE_") or key in {"VOICE_CONFIG", "VOICE_PORT", "VOICE_BIND_ADDRESS", "VOICE_AUDIO_GID"}:
            continue
        parts = key.removeprefix("VOICE_").lower().split("__")
        cursor = data
        for part in parts[:-1]:
            cursor = cursor.setdefault(part, {})
        cursor[parts[-1]] = yaml.safe_load(value)
    return Config.model_validate(data)
