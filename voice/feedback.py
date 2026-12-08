"""Play command responses on the local ALSA output."""

import asyncio
import contextlib
import logging
from pathlib import Path

RESPONSES = Path(__file__).resolve().parents[1] / "responses"
logger = logging.getLogger("voice")


class FeedbackPlayer:
    def __init__(self, device: str):
        self.device = device
        self.playing = False
        self._queue: asyncio.Queue[str] = asyncio.Queue(maxsize=8)
        self._capture_complete = asyncio.Event()
        self._capture_complete.set()
        self._task: asyncio.Task | None = None

    def set_capturing(self, capturing: bool):
        if capturing:
            self._capture_complete.clear()
        else:
            self._capture_complete.set()

    def enqueue(self, confirmed: bool):
        filename = "success.wav" if confirmed else "intent_error.wav"
        try:
            self._queue.put_nowait(filename)
        except asyncio.QueueFull:
            logger.warning("feedback_queue_full", extra={"fields": {"file": filename}})

    def start(self):
        self._task = asyncio.create_task(self._run())

    async def close(self):
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self):
        while True:
            filename = await self._queue.get()
            # Let a microphone command finish recording before playing a WAV test's answer.
            while not self._capture_complete.is_set():
                await self._capture_complete.wait()
            self.playing = True
            fields = {"file": filename, "device": self.device}
            try:
                code = await self._play(filename)
                if code:
                    logger.warning("feedback_playback_failed", extra={"fields": {**fields, "returncode": code}})
                else:
                    # Allow the tail from the speaker to clear the microphone.
                    await asyncio.sleep(0.15)
            except (OSError, TimeoutError) as exc:
                logger.warning("feedback_playback_failed", extra={"fields": {**fields, "exception_type": type(exc).__name__}})
            finally:
                self.playing = False

    async def _play(self, filename: str) -> int:
        process = await asyncio.create_subprocess_exec(
            "aplay", "-q", "-D", self.device, str(RESPONSES / filename),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            return await asyncio.wait_for(process.wait(), timeout=8)
        finally:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
