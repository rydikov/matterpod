"""One shared ASR instance, with bounded admission and microphone priority."""

import asyncio
import contextlib
import itertools
import threading
import time
from dataclasses import dataclass

from .contracts import VoiceError


@dataclass
class Job:
    samples: object
    result: asyncio.Future
    cancelled: threading.Event
    submitted: float


class RecognitionScheduler:
    def __init__(self, recognizer, metrics, timeout: float, intent_recognizer=None):
        self.intent_recognizer = intent_recognizer
        self.recognizer, self.metrics, self.timeout = recognizer, metrics, timeout
        self.queue = asyncio.PriorityQueue(maxsize=2)
        self.sequence = itertools.count()
        self.task = None

    def start(self):
        self.task = asyncio.create_task(self._worker())

    async def submit(self, samples, source="http"):
        future = asyncio.get_running_loop().create_future()
        job = Job(samples, future, threading.Event(), time.perf_counter())
        try:
            self.queue.put_nowait((0 if source == "background" else 1, next(self.sequence), job))
        except asyncio.QueueFull:
            raise VoiceError("asr_busy", "ASR queue is full", 429) from None
        self.metrics.queue.set(self.queue.qsize())
        try:
            return await asyncio.wait_for(asyncio.shield(future), self.timeout)
        except TimeoutError:
            job.cancelled.set()
            # Do not release a stream's admission slot while a native run is
            # still alive. The ONNX adapter observes cancellation and terminates.
            with contextlib.suppress(Exception):
                await asyncio.shield(future)
            raise VoiceError("recognition_timeout", "ASR exceeded its deadline", 504) from None
        except asyncio.CancelledError:
            job.cancelled.set()
            with contextlib.suppress(Exception):
                await asyncio.shield(future)
            raise

    async def _worker(self):
        while True:
            _, _, job = await self.queue.get()
            self.metrics.queue.set(self.queue.qsize())
            queued_ms = (time.perf_counter() - job.submitted) * 1000
            try:
                if job.cancelled.is_set():
                    raise VoiceError("recognition_cancelled", "Recognition cancelled", 499)
                result = await asyncio.to_thread(self.recognizer.recognize, job.samples, job.cancelled.is_set)
                if self.intent_recognizer is not None:
                    result.intent_result = await asyncio.to_thread(self.intent_recognizer.recognize, result.text)
                result.queue_duration_ms = queued_ms
                job.result.set_result(result)
            except Exception as exc:
                if not isinstance(exc, VoiceError):
                    exc = VoiceError("recognition_failed", "Local speech recognition failed", 503)
                job.result.set_exception(exc)
            finally:
                job.samples = None
                self.queue.task_done()
                # Don't retain the last recording/transcript while idle.
                result = None
                del job

    async def close(self):
        if self.task:
            await self.queue.join()
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
