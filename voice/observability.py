import asyncio
import json
import logging
import resource
import sys
import time

import psutil
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

from .contracts import State


class JsonFormatter(logging.Formatter):
    def format(self, record):
        payload = {"timestamp": self.formatTime(record), "level": record.levelname, "event": record.getMessage()}
        payload.update(getattr(record, "fields", {}))
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str):
    logger = logging.getLogger("voice")
    logger.setLevel(level)
    logger.propagate = False
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)


class Metrics:
    def __init__(self):
        self.registry = CollectorRegistry()
        opts = {"registry": self.registry}
        self.wakes = Counter("voice_wake_activations", "Wake word activations", ["source"], **opts)
        self.commands = Counter("voice_recognized_commands", "Successful recognitions", ["source"], **opts)
        self.errors = Counter("voice_errors", "Errors", ["source", "code"], **opts)
        self.audio = Histogram("voice_audio_seconds", "ASR segment duration", buckets=(.25, .5, 1, 2, 5, 10, 15, 20), **opts)
        self.inference = Histogram("voice_inference_seconds", "ASR frontend + inference + decoding", buckets=(.1, .25, .5, 1, 2, 5, 10, 30, 60, 120), **opts)
        self.rtf = Histogram("voice_rtf", "ASR time / audio time", buckets=(.05, .1, .25, .5, 1, 2, 5, 10), **opts)
        self.total = Histogram("voice_processing_seconds", "Command processing time including acquisition and queue", buckets=(1, 2, 5, 10, 20, 40, 80, 160), **opts)
        self.queue = Gauge("voice_asr_queue", "Waiting ASR jobs", **opts)
        self.state = Gauge("voice_state", "One-hot stream state", ["source", "state"], **opts)
        self.rss = Gauge("voice_memory_rss_bytes", "Process resident memory", **opts)
        self.peak = Gauge("voice_memory_peak_bytes", "Process peak resident memory", **opts)
        self.cpu = Gauge("voice_cpu_percent", "Process CPU percent; one busy core = 100", **opts)
        self.dropped = Counter("voice_dropped_events", "Disconnected slow event subscribers", **opts)
        self.process = psutil.Process()
        self.process.cpu_percent()

    def sample_process(self):
        self.rss.set(self.process.memory_info().rss)
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        self.peak.set(peak if sys.platform == "darwin" else peak * 1024)
        self.cpu.set(self.process.cpu_percent())

    def transition(self, source: str, state: State):
        for value in State:
            self.state.labels(source, value).set(value == state)

    def recognized(self, source, result):
        self.commands.labels(source).inc()
        self.audio.observe(result.audio_duration_ms / 1000)
        self.inference.observe(result.inference_duration_ms / 1000)
        self.rtf.observe(result.rtf)
        self.total.observe(result.processing_duration_ms / 1000)


class EventBus:
    """Ephemeral background events. No replay buffer or transcript history."""

    def __init__(self, metrics: Metrics):
        self.listeners: set[asyncio.Queue] = set()
        self.metrics = metrics

    def subscribe(self):
        queue = asyncio.Queue(maxsize=32)
        self.listeners.add(queue)
        return queue

    def publish(self, kind: str, data: dict):
        event = {"event": kind, "timestamp": time.time(), **data}
        for queue in tuple(self.listeners):
            if queue.full():
                self.listeners.discard(queue)
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(None)
                self.metrics.dropped.inc()
            else:
                queue.put_nowait(event)

    def close(self):
        for queue in self.listeners:
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait(None)
        self.listeners.clear()
