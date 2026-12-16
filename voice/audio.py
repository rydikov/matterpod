"""Audio I/O. Uploaded recordings are decoded in memory, never persisted."""

import asyncio
import io
import math
import time
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

from .config import AudioConfig
from .contracts import AudioFrame, FRAME_SAMPLES, SAMPLE_RATE, VoiceError


def to_pcm(samples: np.ndarray) -> np.ndarray:
    if not np.isfinite(samples).all():
        raise VoiceError("invalid_audio", "Audio contains NaN or infinite samples")
    return np.rint(np.clip(samples, -1, 32767 / 32768) * 32768).astype("<i2")


def decode_wav(data: bytes | Path, max_seconds: float = 60, *, satellite=False) -> np.ndarray:
    try:
        with sf.SoundFile(io.BytesIO(data) if isinstance(data, bytes) else data) as wav:
            if satellite and (wav.format != "WAV" or wav.subtype != "PCM_16" or
                              wav.channels != 1 or wav.samplerate != SAMPLE_RATE):
                raise VoiceError("unsupported_audio", "Use WAV PCM 16-bit mono at 16 kHz", 415)
            if wav.format not in {"WAV", "WAVEX", "RF64"}:
                raise VoiceError("unsupported_audio", "Only WAV input is supported", 415)
            if wav.subtype not in {"PCM_U8", "PCM_16", "PCM_24", "PCM_32", "FLOAT", "DOUBLE"}:
                raise VoiceError("unsupported_audio", "Use PCM or floating-point WAV", 415)
            if wav.channels not in (1, 2) or not 8000 <= wav.samplerate <= 192000:
                raise VoiceError("unsupported_audio", "Use mono/stereo WAV at 8–192 kHz", 415)
            if wav.frames == 0:
                raise VoiceError("empty_audio", "WAV contains no audio")
            if wav.frames / wav.samplerate > max_seconds:
                raise VoiceError("audio_too_long", f"Audio exceeds {max_seconds:g} seconds", 413)
            rate = wav.samplerate
            samples = wav.read(dtype="float32", always_2d=True).mean(axis=1)
        if rate != SAMPLE_RATE:
            factor = math.gcd(rate, SAMPLE_RATE)
            samples = resample_poly(samples, SAMPLE_RATE // factor, rate // factor)
        return to_pcm(samples)
    except VoiceError:
        raise
    except (RuntimeError, ValueError, OSError):
        raise VoiceError("invalid_audio", "Cannot decode WAV") from None


class WavAudioSource:
    def __init__(self, samples: np.ndarray, mode: str = "batch"):
        self.samples = samples
        self.realtime = mode == "realtime"
        self.closed = False

    @classmethod
    def from_path(cls, path: Path, mode="batch", max_seconds=60):
        return cls(decode_wav(path, max_seconds), mode)

    async def __aiter__(self):
        start = time.monotonic()
        for offset in range(0, len(self.samples), FRAME_SAMPLES):
            if self.closed:
                break
            frame = self.samples[offset:offset + FRAME_SAMPLES]
            if self.realtime:
                await asyncio.sleep(max(0, start + (offset + len(frame)) / SAMPLE_RATE - time.monotonic()))
            else:
                await asyncio.sleep(0)
            yield AudioFrame(frame, offset)

    async def close(self):
        self.closed = True
        self.samples = np.empty(0, dtype="<i2")


class HttpAudioSource(WavAudioSource):
    """Uses the same normalized PCM and pacing as the file source."""

    @classmethod
    def from_upload(cls, content: bytes, mode="batch", max_seconds=60, *, satellite=False):
        return cls(decode_wav(content, max_seconds, satellite=satellite), mode)


class MicrophoneAudioSource:
    realtime = True

    def __init__(self, config: AudioConfig):
        self.config = config
        self.closed = False
        self.stream = None
        self.ready = False

    async def __aiter__(self):
        import sounddevice as sd
        import soxr

        cfg = self.config
        # Callback writes directly to a bounded thread-safe queue: call_soon
        # per frame would leave an unbounded backlog of callbacks in the loop.
        import queue
        import threading
        queue_size = max(1, cfg.queue_duration_ms // 20)
        packets = queue.Queue(maxsize=queue_size)
        overflow = threading.Event()

        def receive(data, frames, timing, status):
            if status.input_overflow:
                overflow.set()
            try:
                packets.put_nowait(bytes(data))
            except queue.Full:
                overflow.set()

        converter = soxr.ResampleStream(cfg.capture_sample_rate, SAMPLE_RATE, 1, dtype="float32")
        pending = np.empty(0, dtype="<i2")
        offset = 0
        try:
            self.stream = sd.RawInputStream(
                samplerate=cfg.capture_sample_rate, channels=cfg.capture_channels,
                blocksize=cfg.capture_sample_rate // 50, dtype="int16",
                device=cfg.microphone_device, callback=receive,
            )
            await asyncio.to_thread(self.stream.start)
            self.ready = True
            while not self.closed:
                if overflow.is_set():
                    raise VoiceError("audio_overflow", "Microphone audio queue overflowed; restarting stream", 503)
                try:
                    data = packets.get_nowait()
                except queue.Empty:
                    if not self.stream.active:
                        raise VoiceError("microphone_disconnected", "Microphone stopped", 503)
                    await asyncio.sleep(0.005)
                    continue
                pcm = np.frombuffer(data, dtype="<i2").reshape(-1, cfg.capture_channels)
                mono = pcm.astype(np.float32).mean(axis=1) / 32768
                normalized = converter.resample_chunk(mono) if cfg.capture_sample_rate != SAMPLE_RATE else mono
                pending = np.concatenate((pending, to_pcm(normalized)))
                while len(pending) >= FRAME_SAMPLES:
                    frame, pending = pending[:FRAME_SAMPLES], pending[FRAME_SAMPLES:]
                    yield AudioFrame(frame, offset)
                    offset += FRAME_SAMPLES
        except VoiceError:
            raise
        except Exception:
            raise VoiceError("microphone_unavailable", "Cannot capture audio; check ALSA device and audio group", 503) from None
        finally:
            self.ready = False
            await self.close()

    async def close(self):
        self.closed = True
        if self.stream is not None:
            stream, self.stream = self.stream, None
            await asyncio.to_thread(stream.close)


class FrameBuffer:
    """Reframe without dropping or duplicating samples; EOF padding is explicit."""

    def __init__(self, size: int):
        self.size = size
        self.data = np.empty(0, dtype="<i2")

    def push(self, samples: np.ndarray):
        self.data = np.concatenate((self.data, samples))
        while len(self.data) >= self.size:
            frame, self.data = self.data[:self.size], self.data[self.size:]
            yield frame

    def reset(self):
        self.data = np.empty(0, dtype="<i2")
