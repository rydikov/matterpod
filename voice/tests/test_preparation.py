import hashlib

import pytest

from voice.contracts import VoiceError
from voice.models import prepare_models, verify_models


def test_atomic_download_checksum_and_cache(tmp_path, monkeypatch):
    content = b"verified asset"
    asset = {"path": "test/model.onnx", "bytes": len(content), "sha256": hashlib.sha256(content).hexdigest(), "url": "https://example.invalid/model"}
    calls = []
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def raise_for_status(self): pass
        def iter_content(self, size): yield content
    def get(*args, **kwargs):
        calls.append(args)
        return Response()
    monkeypatch.setattr("requests.get", get)
    with pytest.raises(VoiceError) as error:
        verify_models(tmp_path, [asset])
    assert error.value.code == "models_missing"
    prepare_models(tmp_path, [asset])
    prepare_models(tmp_path, [asset])
    assert len(calls) == 1
    assert (tmp_path / asset["path"]).read_bytes() == content
    (tmp_path / asset["path"]).write_bytes(b"corrupt")
    with pytest.raises(VoiceError) as error:
        verify_models(tmp_path, [asset])
    assert error.value.code == "models_corrupt"
    wrong = {**asset, "sha256": "0" * 64}
    with pytest.raises(RuntimeError, match="Checksum"):
        prepare_models(tmp_path, [wrong])
    assert not list(tmp_path.rglob(".download-*"))
    assert (tmp_path / asset["path"]).read_bytes() == b"corrupt"
