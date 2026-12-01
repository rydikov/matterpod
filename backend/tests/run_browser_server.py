"""Disposable demo server for Playwright; never touches the user's data."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import uvicorn
from backend.app.main import create_app

with tempfile.TemporaryDirectory(prefix="matterpod-browser-") as directory:
    uvicorn.run(create_app(data_dir=Path(directory), mode="demo"), host="127.0.0.1", port=8081, access_log=False)
