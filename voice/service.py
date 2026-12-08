import asyncio
import contextlib
import logging
import time

from .audio import MicrophoneAudioSource, WavAudioSource
from .backends import load_components
from .contracts import State, VoiceError
from .feedback import FeedbackPlayer
from .gigaedge import GigaEdge
from .router import IntentRouter
from .intent import IntentRecognizer
from .journal import VoiceJournal
from .matter import MatterControl
from .observability import EventBus, Metrics
from .pipeline import VoicePipeline
from .scheduler import RecognitionScheduler


class VoiceService:
    def __init__(self, config, component_loader=load_components):
        self.matter = MatterControl(config.matter) if config.matter.enabled else None
        self.intent_recognizer = self.matter or IntentRecognizer()
        self.config, self.component_loader = config, component_loader
        self.edge = GigaEdge(config.models_dir)
        self.router = IntentRouter(self.intent_recognizer, self.matter, self.edge)
        self.edge_loading = None
        self.journal = VoiceJournal()
        self.feedback = FeedbackPlayer(config.audio.speaker_device)
        self.metrics = Metrics()
        self.events = EventBus(self.metrics)
        self.admission = asyncio.Lock()
        self.models_ready = False
        self.startup_error = None
        self.source_error = None
        self.source = None
        self.scheduler = None
        self.background = None
        self.http_pipeline = None
        self.background_pipeline = None
        self.sampler = None

    async def start(self):
        self.feedback.start()
        self.edge_loading = asyncio.create_task(self.edge.start())
        self.sampler = asyncio.create_task(self._sample())
        try:
            if self.matter:
                await self.matter.start()
            components = await asyncio.to_thread(self.component_loader, self.config)
            self.scheduler = RecognitionScheduler(components.recognizer, self.metrics, self.config.asr.timeout_seconds)
            self.scheduler.start()
            # Two long-lived detector states, one per admitted stream. GigaAM
            # and the immutable Silero ONNX session are shared, never reloaded.
            wake_http = await asyncio.to_thread(components.wake_factory)
            wake_background = await asyncio.to_thread(components.wake_factory)
            executor = self.matter.execute if self.matter else None
            self.http_pipeline = VoicePipeline(self.config, wake_http, components.vad_factory(), self.scheduler,
                                               self.metrics, executor=executor, journal=self.journal, router=self.router,
                                               feedback=self.feedback)
            self.background_pipeline = VoicePipeline(
                self.config, wake_background, components.vad_factory(), self.scheduler, self.metrics,
                source_name="background", emit=self.events.publish, executor=executor, journal=self.journal, router=self.router,
                feedback=self.feedback,
            )
            self.models_ready = True
            if self.config.audio.source != "none":
                self.background = asyncio.create_task(self._background())
            logging.getLogger("voice").info("models_ready")
        except Exception as exc:
            self.startup_error = exc if isinstance(exc, VoiceError) else VoiceError("model_load_failed", "Cannot initialize local models", 503)
            self.metrics.errors.labels("background", self.startup_error.code).inc()
            logging.getLogger("voice").error("startup_error", extra={"fields": {"code": self.startup_error.code, "exception_type": type(exc).__name__}})

    @property
    def ready(self):
        return self.models_ready and self.source_error is None and (
            self.config.audio.source != "microphone" or (self.source is not None and self.source.ready)
        )

    def require_models(self):
        if not self.models_ready:
            raise self.startup_error or VoiceError("models_not_ready", "Models are not ready", 503)

    def status(self):
        return {
            "ready": self.ready, "models_ready": self.models_ready,
            "gigaedge": {"ready": self.edge.ready, "error": self.edge.error},
            "model": self.config.asr.model, "backend": self.config.asr.backend,
            "device": "cpu", "quantization": self.config.asr.quantization,
            "catalog": self.matter.status() if self.matter else {"enabled": False},
            "audio_source": self.config.audio.source,
            "background_finished": self.config.audio.source == "wav" and self.background is not None and self.background.done(),
            "sample_rate": 16000, "channels": 1, "format": "s16le",
            "state": self.background_pipeline.state if self.background_pipeline else State.IDLE,
            "http_state": self.http_pipeline.state if self.http_pipeline else State.IDLE,
            "http_busy": self.admission.locked(),
            "asr_queue": self.scheduler.queue.qsize() if self.scheduler else 0,
            "error": self.startup_error.code if self.startup_error else self.source_error,
        }

    async def transcribe(self, samples, key=None):
        pipe = self.http_pipeline
        pipe.active = True
        started = time.perf_counter()
        try:
            pipe.transition(State.RECOGNIZING)
            result = await self.scheduler.submit(samples)
            result.intent_result = await self.router.parse(result.text, key)
            self.router.remember(key, result.text, result.intent_result)
            result.processing_duration_ms = (time.perf_counter() - started) * 1000
            self.metrics.recognized("http", result)
            pipe.transition(State.COMPLETED)
            if self.config.logging.log_transcriptions:
                logging.getLogger("voice").info("transcription", extra={"fields": {"text": result.text, "source": "http"}})
            return result
        finally:
            pipe.idle()
            pipe.active = False

    async def _background(self):
        delay = 1
        while True:
            try:
                if self.config.audio.source == "microphone":
                    self.source = MicrophoneAudioSource(self.config.audio)
                else:
                    self.source = await asyncio.to_thread(
                        WavAudioSource.from_path, self.config.audio.wav_path, self.config.audio.playback,
                        self.config.api.max_audio_seconds,
                    )
                self.source_error = None
                execute = self.config.audio.source == "microphone" and self.config.wake_word.enabled and self.matter is not None
                await self.background_pipeline.run(self.source, collect_results=False, execute=execute, play_feedback=execute)
                self.events.publish("source_completed", {"source": self.config.audio.source})
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                error = exc if isinstance(exc, VoiceError) else VoiceError("source_failed", "Audio source failed", 503)
                self.source_error = error.code
                self.background_pipeline.error(error)
                self.background_pipeline.idle()
                if self.config.audio.source == "wav":
                    return
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)

    async def _sample(self):
        while True:
            self.edge.check_worker()
            self.metrics.sample_process()
            await asyncio.sleep(1)

    async def close(self):
        if self.background:
            self.background.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.background
        await self.feedback.close()
        if self.scheduler:
            await self.scheduler.close()
        if self.sampler:
            self.sampler.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.sampler
        if self.edge_loading:
            await self.edge_loading
        await self.edge.close()
        if self.matter:
            await self.matter.close()
        self.events.close()
