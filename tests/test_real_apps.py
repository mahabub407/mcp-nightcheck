"""Signs the real apps in to tools/authserver.py, then checks what the tool makes of the files they wrote.

    MCP_NIGHTCHECK_REAL=1 python -m pytest tests/test_real_apps.py

Needs Node.js, and downloads the apps with npx. The apps get an empty home
folder, so your own sign-ins stay out of it.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

import pytest

from mcp_nightcheck.cli import main

pytestmark = [
    pytest.mark.skipif(os.environ.get("MCP_NIGHTCHECK_REAL") != "1", reason="set MCP_NIGHTCHECK_REAL=1"),
    pytest.mark.skipif(sys.platform != "linux", reason="other systems keep sign-ins in a keychain"),
]
CLAUDE = ["@anthropic-ai/claude-code", "claude"]
CODEX = ["@openai/codex", "codex"]
BRIDGE = ["mcp-remote", "mcp-remote"]


def npx(package, command, *args):
    local = os.environ.get("MCP_NIGHTCHECK_BIN")  # a node_modules/.bin that already has the apps
    return [os.path.join(local, command), *args] if local else ["npx", "-y", "-p", package, command, *args]


def app_env(home):
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "NODE_EXTRA_CA_CERTS") or k.lower().startswith("npm_")}
    return {**keep, "HOME": str(home), "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}


def run(home, cmd, **kw):
    return subprocess.run(cmd, env=app_env(home), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180, **kw)


def approve(home, cmd, port, done, send=None):
    """Start `cmd` in a terminal, follow the sign-in link that it prints, and wait for `done` in its output."""
    import fcntl
    import pty
    import struct
    import termios
    ours, theirs = pty.openpty()
    fcntl.ioctl(theirs, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 4000, 0, 0))  # wide, so links stay whole
    p = subprocess.Popen(cmd, env={**app_env(home), "TERM": "xterm"}, stdin=theirs, stdout=theirs, stderr=theirs,
                         start_new_session=True)
    os.close(theirs)
    timer = threading.Timer(150, p.kill)
    timer.start()
    if send:
        os.write(ours, (send + "\n").encode())
    text, followed = "", False
    try:
        while True:
            try:
                more = os.read(ours, 65536).decode("utf-8", "replace")
            except OSError:  # the app has closed its side
                more = ""
            if not more:
                break
            text += more
            clean = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[A-Za-z]", " ", text)
            link = re.search(r"http://127\.0\.0\.1:%d/authorize\?\S+(?=\s)" % port, clean)
            if link and not followed:
                followed = True
                threading.Thread(target=lambda: urllib.request.urlopen(link[0], timeout=20).read(), daemon=True).start()
            if done in text:
                time.sleep(1)
                return
        raise AssertionError(text[-1500:])
    finally:
        timer.cancel()
        p.kill()
        p.wait()
        os.close(ours)


def verdicts(capsys, *args):
    capsys.readouterr()
    main(["--json", *args])
    return {s["name"]: s["result"] for s in json.loads(capsys.readouterr().out)["servers"]}


@pytest.fixture
def pair(serve, home):
    if not shutil.which("node"):
        pytest.skip("needs Node.js")
    return {"good": serve("refresh", 3600), "short": serve("no-refresh", 8 * 3600)}


def port(srv):
    return srv.server_address[1]


def test_claude_code(pair, home, capsys):
    for name, srv in pair.items():
        run(home, npx(*CLAUDE, "mcp", "add", "--transport", "http", "--scope", "user", name, srv.url), check=True)
    assert verdicts(capsys) == {"good": "stops", "short": "stops"}  # not signed in yet
    for name, srv in pair.items():
        approve(home, npx(*CLAUDE, "mcp", "login", name, "--no-browser"), port(srv), "Authenticated")
    assert verdicts(capsys) == {"good": "ok", "short": "stops"}
    assert verdicts(capsys, "--hours", "7") == {"good": "ok", "short": "ok"}


@pytest.mark.skipif(sys.version_info < (3, 11), reason="Codex settings are TOML")
def test_codex(pair, home, capsys):
    (home / ".codex").mkdir()
    (home / ".codex/config.toml").write_text('mcp_oauth_credentials_store = "file"\n' + "".join(
        f'[mcp_servers.{n}]\nurl = "{s.url}"\n' for n, s in pair.items()))
    for name, srv in pair.items():
        approve(home, npx(*CODEX, "mcp", "login", name), port(srv), "Successfully logged in")
    assert verdicts(capsys) == {"good": "ok", "short": "stops"}


def test_mcp_remote(pair, home, capsys):
    (home / ".cursor").mkdir()
    (home / ".cursor/mcp.json").write_text(json.dumps({"mcpServers": {
        n: {"command": "npx", "args": ["-y", "mcp-remote", s.url]} for n, s in pair.items()}}))
    hello = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
    for srv in pair.values():
        approve(home, npx(*BRIDGE, srv.url), port(srv), "Proxy established", hello)
    assert verdicts(capsys) == {"good": "ok", "short": "stops"}


def test_claude_code_renews_once_when_six_start_together(serve, home):
    """Not a test of this tool: it keeps the README's claim about Claude Code true."""
    srv = serve("refresh", 5)
    run(home, npx(*CLAUDE, "mcp", "add", "--transport", "http", "--scope", "user", "good", srv.url), check=True)
    approve(home, npx(*CLAUDE, "mcp", "login", "good", "--no-browser"), port(srv), "Authenticated")
    time.sleep(6)
    srv.state.ttl = 3600
    before = srv.state.events.count("renewed")
    six = [threading.Thread(target=run, args=(home, npx(*CLAUDE, "mcp", "list"))) for _ in range(6)]
    [t.start() for t in six]
    [t.join() for t in six]
    assert srv.state.events.count("renewed") - before == 1
    assert "renewal-reused" not in srv.state.events
