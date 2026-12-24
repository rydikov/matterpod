"""Persistent, local SDK worker for proposed tool calls and assistant replies."""
import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from pydantic import JsonValue

from .contracts import VoiceError
from .models import assets_for, verify_models


@dataclass(frozen=True)
class Generation:
    calls: list[JsonValue]
    text: str | None = None


class GigaEdge:
    def __init__(self, models_dir: Path, timeout=30):
        self.models_dir = models_dir
        self.timeout = timeout
        self.process = None
        self.directory = None
        self.error = "gigaedge_loading"
        self.lock = asyncio.Lock()
        self.restart = None

    @property
    def ready(self):
        return self.error is None and self.process is not None and self.process.returncode is None

    def _graph(self):
        verify_models(self.models_dir, assets_for(gigaedge=True))
        source = self.models_dir / "function_calling/model"
        upstream = yaml.safe_load((source / "config.yaml").read_text())
        node = next(n for n in upstream["nodes"] if n["type"] == "llm_generate")
        node["inputs"] = {"assistant_request": "request"}
        node["outputs"] = {"stream_chunk": "chunks"}
        node["params"]["inference_strategy"] = {"type": "sync"}
        # Stop at the model's end-of-turn token, independent of how it tokenizes trailing whitespace.
        node["params"]["llm_interpreter_params"]["stop_sequence"] = "<|message_sep|>"
        graph = {"version": "core", "lib_version": upstream["lib_version"], "num_threads": 0, "nodes": [node]}
        self.directory = TemporaryDirectory(prefix="matterpod-edge-")
        path = Path(self.directory.name)
        # JSON is valid YAML and keeps the exact trailing newlines in the SDK
        # prompt template when passing strings from PyYAML to yaml-cpp.
        (path / "config.yaml").write_text(json.dumps(graph, ensure_ascii=False))
        (path / "function_calling.gguf").symlink_to((source / "function_calling.gguf").resolve())
        return path

    async def start(self):
        try:
            path = await asyncio.to_thread(self._graph)
            self.process = await asyncio.create_subprocess_exec(
                "matterpod-gigaedge", str(path), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
            async with asyncio.timeout(90):
                if json.loads(await self.process.stdout.readline()) != {"ready": True}:
                    raise ValueError("Invalid worker handshake")
            self.error = None
        except (OSError, ValueError, TimeoutError, VoiceError) as exc:
            self.error = exc.code if isinstance(exc, VoiceError) else "gigaedge_load_failed"
            await self._stop_worker()

    async def _recover(self):
        await asyncio.sleep(1)
        await self._stop_worker()
        await self.start()

    def check_worker(self):
        if self.lock.locked():
            return
        if self.error is None and self.process is not None and self.process.returncode is not None:
            self.error = "gigaedge_unavailable"
            self.restart = asyncio.create_task(self._recover())

    async def generate(self, scene, text, history) -> Generation:
        if not self.ready:
            raise VoiceError(self.error or "gigaedge_unavailable", "GigaEdge unavailable")
        if self.lock.locked():
            raise VoiceError("gigaedge_busy", "GigaEdge is processing another command")
        async with self.lock:
            request = json.dumps({"scene": scene, "text": text, "history": history}, ensure_ascii=False)
            try:
                async with asyncio.timeout(self.timeout):
                    self.process.stdin.write(request.encode() + b"\n")
                    await self.process.stdin.drain()
                    reply = json.loads(await self.process.stdout.readline())
            except (asyncio.CancelledError, TimeoutError, OSError, ValueError) as exc:
                # Discard the native run and its pipe before admitting another request.
                self.error = "gigaedge_timeout" if isinstance(exc, TimeoutError) else "gigaedge_unavailable"
                await self._stop_worker()
                self.restart = asyncio.create_task(self._recover())
                if isinstance(exc, asyncio.CancelledError):
                    raise
                raise VoiceError(self.error, "GigaEdge generation interrupted") from exc
            if not isinstance(reply, dict) or not isinstance(reply.get("calls"), list):
                raise VoiceError("gigaedge_incomplete", "Incomplete generation")
            assistant_text = reply.get("text")
            if isinstance(assistant_text, str):
                assistant_text = assistant_text.strip()
            else:
                assistant_text = ""
            return Generation(reply["calls"], assistant_text or None)

    async def close(self):
        if self.restart:
            self.restart.cancel()
            await asyncio.gather(self.restart, return_exceptions=True)
        await self._stop_worker()

    async def _stop_worker(self):
        if self.process:
            if self.process.returncode is None:
                try:
                    self.process.kill()
                except ProcessLookupError:
                    pass
            await self.process.wait()
            self.process = None
        if self.directory:
            self.directory.cleanup()
            self.directory = None
