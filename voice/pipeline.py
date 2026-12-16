"""Sample-clock state machine, shared by files, HTTP and microphone streams."""

import asyncio
import contextlib
import logging
import time

import numpy as np

from .audio import FrameBuffer
from .contracts import ExecutionResult, SAMPLE_RATE, State, VoiceError
from .intent import IntentResult


class VoicePipeline:
    def __init__(self, config, wake, vad, scheduler, metrics, *, source_name="http", emit=None,
                 executor=None, journal=None, router=None, feedback=None):
        self.config, self.wake, self.vad = config, wake, vad
        self.scheduler, self.metrics = scheduler, metrics
        self.journal = journal
        self.journal_source = "http_wav" if source_name == "http" else config.audio.source
        self.router = router
        self.executor = executor
        self.feedback = feedback
        self.microphone_feedback = feedback if self.journal_source == "microphone" else None
        self.source_name = source_name
        self.emit = emit or (lambda kind, data: None)
        self.state = State.IDLE
        self.active = False
        self._reset_buffers()
        self.metrics.transition(source_name, State.IDLE)

    def _reset_buffers(self):
        self.activated = False
        self.wake_frames = FrameBuffer(self.wake.frame_samples)
        self.vad_frames = FrameBuffer(self.vad.frame_samples)
        self.pre_roll = np.empty(0, dtype="<i2")
        self.recording = []
        self.recorded = self.speech_run = self.silence = 0
        self.wait_started = 0
        self.cooldown_until = 0
        self.wake_armed = True
        self.command_started = None
        self.wake.reset()
        self.vad.reset()

    def transition(self, state):
        self.state = state
        if self.microphone_feedback:
            self.microphone_feedback.set_capturing(state in {State.WAKE_WORD_DETECTED, State.WAITING_FOR_SPEECH, State.RECORDING})
        self.metrics.transition(self.source_name, state)
        self.emit("state", {"state": state.value})
        logging.getLogger("voice").info("state", extra={"fields": {"source": self.source_name, "state": state.value}})

    def error(self, exc):
        self.metrics.errors.labels(self.source_name, exc.code).inc()
        self.emit("error", {"code": exc.code, "message": exc.message})
        logging.getLogger("voice").warning("pipeline_error", extra={"fields": {"source": self.source_name, "code": exc.code}})

    def idle(self):
        self.activated = False
        self.recording = []
        self.recorded = self.speech_run = self.silence = 0
        self.pre_roll = np.empty(0, dtype="<i2")
        self.wake_frames.reset()
        self.vad_frames.reset()
        self.wake.reset()
        self.vad.reset()
        self.transition(State.IDLE)

    def wait_for_speech(self, offset):
        self.wait_started = offset
        self.command_started = time.perf_counter()
        self.vad.reset()
        self.vad_frames.reset()
        self.transition(State.WAITING_FOR_SPEECH)

    async def recognize(self, reason, execute, key=None, satellite=None, validate_source=None):
        may_execute = execute and self.activated
        self.activated = False
        audio = np.concatenate(self.recording)
        self.recording = []
        limit = self.config.vad.max_speech_ms * SAMPLE_RATE // 1000
        audio = audio[:limit]
        self.transition(State.RECOGNIZING)
        result = await self.scheduler.submit(audio, self.source_name)
        if satellite and not satellite.room_valid:
            result.intent_result = IntentResult(status="unknown", code="room_not_found")
        elif satellite and (not result.success or not result.text.strip()):
            result.intent_result = IntentResult(status="unknown", code="empty_transcript")
        elif self.router:
            result.intent_result = await self.router.parse(result.text, key, satellite.room if satellite else None)
        result.end_reason = reason
        result.processing_duration_ms = (time.perf_counter() - self.command_started) * 1000
        self.metrics.recognized(self.source_name, result)
        if may_execute:
            if reason == "max_duration":
                result.execution = ExecutionResult(status="skipped", code="max_duration")
            elif satellite:
                result.execution = await self.executor(result, source_room=satellite.room, validate_source=validate_source)
            else:
                result.execution = await self.executor(result)
        if self.router:
            self.router.remember(key, result.text, result.intent_result, result.execution)
        self.transition(State.COMPLETED)
        if self.journal:
            self.journal.record(self.journal_source, result=result, satellite=satellite)
        self.emit("recognition", result.model_dump())
        if result.execution is not None:
            self.emit("execution", {"intent_result": result.intent_result.model_dump(), **result.execution.model_dump()})
        fields = {"source": self.source_name, "inference_duration_ms": result.inference_duration_ms, "rtf": result.rtf}
        if self.config.logging.log_transcriptions:
            fields["text"] = result.text
        logging.getLogger("voice").info("recognition", extra={"fields": fields})
        return result

    async def _vad_frame(self, frame, offset, valid=None, *, feedback=None, satellite=None):
        cfg = self.config.vad
        count = len(frame) if valid is None else valid
        samples = frame[:count]
        score = await asyncio.to_thread(self.vad.predict, frame)
        speech = score >= cfg.threshold
        if self.state == State.WAITING_FOR_SPEECH:
            # Keep the candidate speech plus pre-roll until min_speech passes.
            capacity = (cfg.pre_roll_ms + cfg.min_speech_ms + 32) * SAMPLE_RATE // 1000
            self.pre_roll = np.concatenate((self.pre_roll, samples))[-capacity:]
            self.speech_run = self.speech_run + count if speech else 0
            if self.speech_run * 1000 >= cfg.min_speech_ms * SAMPLE_RATE:
                keep = self.speech_run + cfg.pre_roll_ms * SAMPLE_RATE // 1000
                initial = self.pre_roll[-keep:].copy()
                self.recording = [initial]
                self.recorded = len(initial)
                self.silence = 0
                self.transition(State.RECORDING)
            elif (offset + count - self.wait_started) * 1000 >= cfg.speech_start_timeout_ms * SAMPLE_RATE:
                if self.activated:
                    if self.journal and not satellite:
                        self.journal.record(self.journal_source, code="speech_start_timeout")
                    if feedback:
                        feedback.enqueue(confirmed=False)
                self.error(VoiceError("speech_start_timeout", "No speech after activation"))
                self.idle()
        elif self.state == State.RECORDING:
            self.recording.append(samples.copy())
            self.recorded += count
            self.silence = 0 if speech else self.silence + count
            if self.recorded * 1000 >= cfg.max_speech_ms * SAMPLE_RATE:
                return "max_duration"
            if self.silence * 1000 >= cfg.silence_duration_ms * SAMPLE_RATE:
                return "silence"
        return None

    async def run(self, source, *, collect_results=True, wake_only=False, execute=False, session_id=None,
                  play_feedback=False, satellite=None, validate_source=None):
        if execute and (not self.config.wake_word.enabled or wake_only):
            raise VoiceError("wake_word_required", "Execution requires wake word detection", 409)
        if execute and self.executor is None:
            raise VoiceError("matter_disabled", "Matter control is disabled", 409)
        if self.active:
            raise VoiceError("stream_busy", "This stream is already processing audio", 409)
        key = None
        if satellite:
            key = ("satellite", satellite.id, satellite.room_revision)
            for previous in list(self.router.sessions):
                if previous[:2] == key[:2] and previous != key:
                    del self.router.sessions[previous]
        elif self.source_name == "background" or session_id:
            key = (self.journal_source, bool(execute), session_id)
        self.active = True
        self._reset_buffers()
        results, activations = [], []
        recognition = None
        last_end = 0
        had_wake = False
        feedback = self.feedback if execute and play_feedback and not satellite else None
        microphone = self.microphone_feedback
        muted = False

        async def finish():
            nonlocal recognition
            try:
                result = await recognition
                if collect_results:
                    results.append(result)
                if feedback and result.execution is not None:
                    feedback.enqueue(confirmed=result.execution.status == "confirmed")
            except VoiceError as exc:
                self.error(exc)
                if feedback:
                    feedback.enqueue(confirmed=False)
                if self.source_name == "http":
                    raise
                if self.journal:
                    self.journal.record(self.journal_source, code=exc.code, outcome="failed")
            finally:
                recognition = None
                self.idle()

        try:
            async for packet in source:
                last_end = packet.offset + len(packet.samples)
                if recognition is not None:
                    if not source.realtime or recognition.done():
                        await finish()
                    else:
                        # Continue draining the real-time source while ASR runs.
                        continue
                if microphone and microphone.playing:
                    if not muted:
                        self.wake_frames.reset()
                        self.wake.reset()
                    muted = True
                    continue
                muted = False
                if self.state == State.IDLE:
                    if not self.config.wake_word.enabled and not wake_only:
                        self.wait_for_speech(packet.offset)
                    else:
                        for frame in self.wake_frames.push(packet.samples):
                            score = await asyncio.to_thread(self.wake.predict, frame)
                            if microphone and microphone.playing:
                                break
                            if score < self.config.wake_word.threshold:
                                self.wake_armed = True
                            if self.wake_armed and score >= self.config.wake_word.threshold and packet.offset >= self.cooldown_until:
                                self.wake_armed = False
                                self.cooldown_until = last_end + self.config.wake_word.cooldown_ms * SAMPLE_RATE // 1000
                                event = {"model": self.config.wake_word.model, "confidence": score, "audio_position_ms": last_end * 1000 / SAMPLE_RATE}
                                self.metrics.wakes.labels(self.source_name).inc()
                                had_wake = True
                                if self.journal:
                                    self.journal.wake(self.journal_source, satellite=satellite)
                                self.emit("wake_word", event)
                                logging.getLogger("voice").info("wake_word", extra={"fields": {"source": self.source_name, **event}})
                                if wake_only:
                                    activations.append(event)
                                else:
                                    self.activated = True
                                    self.transition(State.WAKE_WORD_DETECTED)
                                    self.wait_for_speech(last_end)
                                break
                        # Start VAD and its pre-roll on the next packet, after activation.
                        continue
                if self.state in {State.WAITING_FOR_SPEECH, State.RECORDING}:
                    for frame in self.vad_frames.push(packet.samples):
                        reason = await self._vad_frame(frame, last_end - len(self.vad_frames.data) - len(frame),
                                                       feedback=feedback, satellite=satellite)
                        if reason:
                            recognition = asyncio.create_task(self.recognize(reason, execute, key, satellite, validate_source))
                            # Start the task before the source supplies another frame.
                            await asyncio.sleep(0)
                            if not source.realtime:
                                await finish()
                            break
                    if satellite and self.state == State.IDLE:
                        break
            if recognition is not None:
                await finish()
            elif not wake_only:
                tail = self.vad_frames.data.copy()
                if len(tail) and self.state in {State.WAITING_FOR_SPEECH, State.RECORDING}:
                    reason = await self._vad_frame(np.pad(tail, (0, self.vad.frame_samples - len(tail))),
                                                   last_end - len(tail), len(tail), feedback=feedback, satellite=satellite)
                else:
                    reason = None
                if self.state == State.RECORDING:
                    recognition = asyncio.create_task(self.recognize(reason or "end_of_stream", execute, key,
                                                                     satellite, validate_source))
                    await finish()
            if satellite and not results:
                code = ("wake_not_detected" if not had_wake else "no_speech" if self.activated else "speech_start_timeout")
                raise VoiceError(code, "No command after wake word")
            if self.activated and self.state == State.WAITING_FOR_SPEECH:
                if self.journal:
                    self.journal.record(self.journal_source, code="no_speech")
                if feedback:
                    feedback.enqueue(confirmed=False)
            elif self.journal and not wake_only and self.source_name == "http" and not results and not had_wake:
                code = "wake_not_detected" if self.config.wake_word.enabled else "no_speech"
                self.journal.record(self.journal_source, code=code)
            return activations if wake_only else results
        except VoiceError as exc:
            if self.state != State.IDLE:
                if self.journal and self.source_name == "background" and (self.activated or self.recorded):
                    self.journal.record(self.journal_source, code=exc.code, outcome="failed")
                self.error(exc)
            raise
        finally:
            if recognition is not None:
                recognition.cancel()
                with contextlib.suppress(asyncio.CancelledError, VoiceError):
                    await recognition
            try:
                await source.close()
            finally:
                self.idle()
                self.active = False
