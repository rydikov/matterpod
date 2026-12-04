"""Pinned model assets. Downloads are an explicit preparation command only."""

import argparse
import hashlib
import json
import os
import tempfile
from pathlib import Path

from .contracts import VoiceError

LOCK_PATH = Path(__file__).with_name("models.lock.json")


def digest(path: Path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def manifest():
    return json.loads(LOCK_PATH.read_text())


def assets_for(*, gigaedge):
    return [asset for asset in manifest()["files"]
            if asset["path"].startswith("function_calling/") == gigaedge]


def verify_models(directory: Path, assets=None):
    for asset in (manifest()["files"] if assets is None else assets):
        path = directory / asset["path"]
        if not path.is_file():
            raise VoiceError("models_missing", f"Missing {asset['path']}; run model preparation", 503)
        if path.stat().st_size != asset["bytes"] or digest(path) != asset["sha256"]:
            raise VoiceError("models_corrupt", f"Checksum mismatch: {asset['path']}; run model preparation", 503)


def prepare_models(directory: Path, assets=None):
    import fcntl
    import requests

    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".prepare.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assets = manifest()["files"] if assets is None else assets
        for asset in assets:
            path = directory / asset["path"]
            if path.is_file() and path.stat().st_size == asset["bytes"] and digest(path) == asset["sha256"]:
                print(f"Verified {asset['path']}", flush=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            name = None
            try:
                with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".download-", delete=False) as temp:
                    name = Path(temp.name)
                    size = 0
                    with requests.get(asset["url"], stream=True, timeout=(15, 60)) as response:
                        response.raise_for_status()
                        for chunk in response.iter_content(1024 * 1024):
                            size += len(chunk)
                            if size > asset["bytes"]:
                                raise RuntimeError("Model download exceeds pinned size")
                            temp.write(chunk)
                    temp.flush()
                    os.fsync(temp.fileno())
                if size != asset["bytes"] or digest(name) != asset["sha256"]:
                    raise RuntimeError(f"Checksum mismatch: {asset['path']}")
                name.chmod(0o644)
                name.replace(path)
                print(f"Prepared {asset['path']}", flush=True)
            finally:
                if name is not None:
                    name.unlink(missing_ok=True)
        verify_models(directory, assets)


def main():
    parser = argparse.ArgumentParser(description="Download/verify the pinned offline voice models")
    parser.add_argument("--directory", type=Path, default=Path(os.getenv("VOICE_MODELS_DIR", "models")))
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    (verify_models if args.verify_only else prepare_models)(args.directory)


if __name__ == "__main__":
    main()
