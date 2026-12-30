import json
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import authserver  # noqa: E402

NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def no_proxy(monkeypatch):
    for k in ("http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(k, raising=False)
        monkeypatch.delenv(k.upper(), raising=False)


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An empty home folder, with none of the variables that move an app's settings."""
    h = tmp_path / "home"
    (h / "work").mkdir(parents=True)
    for k in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "GEMINI_CLI_HOME", "GEMINI_FORCE_ENCRYPTED_FILE_STORAGE",
              "MCP_REMOTE_CONFIG_DIR", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.setenv("APPDATA", str(h / "AppData/Roaming"))
    monkeypatch.chdir(h / "work")
    return h


@pytest.fixture
def serve():
    running = []

    def start(mode="refresh", ttl=3600.0):
        srv = authserver.make_server(mode, ttl)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        running.append(srv)
        srv.url = "http://127.0.0.1:%d/mcp" % srv.server_address[1]
        return srv

    yield start
    for srv in running:
        srv.shutdown()
        srv.server_close()


def write(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def ms(ts):
    return int(ts * 1000)


def in_hours(n):
    return time.time() + n * 3600
