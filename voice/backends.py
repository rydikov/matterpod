"""CPU-only adapters for pinned ONNX model contracts; no downloads at runtime."""

import os
import threading
import time
from pathlib import Path

import numpy as np
import onnxruntime as ort
import yaml

ort.disable_telemetry_events()

from .contracts import Components, RecognitionResult, SAMPLE_RATE, VoiceError
from .models import assets_for, verify_models


def session(path: Path, threads=1):
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.add_session_config_entry("session.inter_op.allow_spinning", "0")
    return ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])


class OpenWakeWordDetector:
    frame_samples = 1280

    def __init__(self, directory: Path, custom_path: Path | None = None):
        from openwakeword.model import Model
        root = directory / "openwakeword"
        model_path = custom_path or Path(__file__).with_name("wakewords") / "alisa.onnx"
        if not model_path.is_file() or model_path.suffix.lower() != ".onnx":
            raise VoiceError("wake_model_invalid", "Wake word requires a local .onnx model", 503)
        self.model = Model(
            wakeword_models=[str(model_path)], inference_framework="onnx",
            melspec_model_path=str(root / "melspectrogram.onnx"),
            embedding_model_path=str(root / "embedding_model.onnx"),
            ncpu=1, vad_threshold=0, enable_speex_noise_suppression=False,
        )

    def predict(self, samples):
        return float(max(self.model.predict(samples).values()))

    def reset(self):
        self.model.reset()


class SileroVad:
    frame_samples = 512

    def __init__(self, onnx_session):
        self.session = onnx_session
        self.reset()

    def reset(self):
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.context = np.zeros((1, 64), dtype=np.float32)

    def predict(self, samples):
        audio = samples.astype(np.float32)[None, :] / 32768
        joined = np.concatenate((self.context, audio), axis=1)
        output, self.state = self.session.run(None, {
            "input": joined, "state": self.state, "sr": np.array(SAMPLE_RATE, dtype=np.int64),
        })
        self.context = joined[:, -64:].copy()
        return float(output[0, 0])


class GigaAMFeatures:
    """HTK log-mel contract from GigaEdge asr.oss.1.0.0 config.yaml.

    Formula and window conventions are documented in THIRD_PARTY.md. No
    frame centering, pre-emphasis, gain normalization or mel area normalization.
    """

    def __init__(self):
        self.window = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(320) / 320)).astype(np.float32)
        # The reference filterbank uses float32 evenly spaced HTK mel points.
        max_mel = np.float32(2595 * np.log10(1 + 8000 / 700))
        mel = np.linspace(0, max_mel, 66, dtype=np.float32)
        hz = (700 * (10 ** (mel.astype(np.float64) / 2595) - 1)).astype(np.float32)
        frequencies = np.linspace(0, 8000, 161, dtype=np.float32)[:, None]
        lower = (frequencies - hz[:-2]) / (hz[1:-1] - hz[:-2])
        upper = (hz[2:] - frequencies) / (hz[2:] - hz[1:-1])
        self.filters = np.maximum(0, np.minimum(lower, upper)).astype(np.float32)

    def __call__(self, samples):
        audio = samples.astype(np.float32) / 32768
        if len(audio) < 320:
            audio = np.pad(audio, (0, 320 - len(audio)))
        frames = np.lib.stride_tricks.sliding_window_view(audio, 320)[::160]
        spectrum = np.fft.rfft(frames * self.window, n=320, axis=1)
        power = (spectrum.real ** 2 + spectrum.imag ** 2).astype(np.float32)
        features = np.log(np.maximum(power @ self.filters, 1e-9))
        return np.ascontiguousarray(features.T[None, :, :], dtype=np.float32)


class GigaAMRecognizer:
    def __init__(self, config):
        self.config = config.asr
        root = config.models_dir / "gigaam"
        settings = yaml.safe_load((root / "config.yaml").read_text())
        if settings["version"] != "asr.oss.1.0.0":
            raise VoiceError("model_contract", "Unsupported GigaAM artifact version", 503)
        self.session = session(root / "model.onnx", min(config.asr.threads, os.cpu_count() or 1))
        self.features = GigaAMFeatures()
        self.vocab = (root / "vocab.txt").read_text().splitlines()
        self.inputs = {value.name: value for value in self.session.get_inputs()}
        if set(self.inputs) != {"audio_signal", "length"}:
            raise VoiceError("model_contract", "Unexpected GigaAM ONNX inputs", 503)

    def recognize(self, samples, cancelled=lambda: False):
        started = time.perf_counter()
        if len(samples) == 0:
            raise VoiceError("empty_audio", "No samples to recognize")
        features = self.features(samples)
        length_dtype = np.float32 if self.inputs["length"].type == "tensor(float)" else np.int64
        inputs = {"audio_signal": features, "length": np.array([features.shape[-1]], dtype=length_dtype)}
        options = ort.RunOptions()
        finished = threading.Event()

        def watchdog():
            while not finished.wait(0.02):
                if cancelled():
                    options.terminate = True
                    return

        guard = threading.Thread(target=watchdog, daemon=True)
        guard.start()
        try:
            if cancelled():
                raise VoiceError("recognition_cancelled", "Recognition cancelled", 499)
            outputs = self.session.run(None, inputs, options)
        except Exception:
            if cancelled():
                raise VoiceError("recognition_cancelled", "Recognition cancelled", 499) from None
            raise
        finally:
            finished.set()
            guard.join()
        logits = outputs[0]
        if logits.shape[-1] != len(self.vocab):
            raise VoiceError("model_contract", "Unexpected GigaAM vocabulary dimension", 503)
        # The graph already performs greedy RNN-T decoding. Do not apply CTC
        # repeat collapse: repeated nonblank tokens can be meaningful here.
        ids = np.argmax(logits, axis=-1).reshape(-1)
        text = "".join(self.vocab[int(i)] for i in ids if self.vocab[int(i)] not in {"<blk>", "<s>", "</s>", "<pad>"})
        elapsed = (time.perf_counter() - started) * 1000
        duration = len(samples) * 1000 / SAMPLE_RATE
        return RecognitionResult(
            text=text.replace("▁", " ").strip(), model=self.config.model,
            audio_duration_ms=duration, inference_duration_ms=elapsed, rtf=elapsed / duration,
        )


def load_components(config):
    verify_models(config.models_dir, assets_for(gigaedge=False))
    vad = session(config.models_dir / "silero/silero_vad.onnx")
    recognizer = GigaAMRecognizer(config)
    wake_model_path = config.wake_word.model_path
    if wake_model_path is None and config.wake_word.model == "hey_jarvis":
        wake_model_path = config.models_dir / "openwakeword" / "hey_jarvis_v0.1.onnx"
    return Components(
        wake_factory=lambda: OpenWakeWordDetector(config.models_dir, wake_model_path),
        vad_factory=lambda: SileroVad(vad),
        recognizer=recognizer,
    )
