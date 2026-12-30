"""The file shapes are what the real apps wrote when signed in to tools/authserver.py."""
import os

import pytest

from conftest import NOW, ms, write
from mcp_nightcheck.model import Server
from mcp_nightcheck.signins import FOUND, HIDDEN, NONE, bridge_hash, look_up

URL = "https://a.example/mcp"


def claude(home, **more):
    write(home / ".claude/.credentials.json", {"claudeAiOauth": {"accessToken": "private"}, "mcpOAuth": {
        "a|5ca32a1b0afaf8a2": {"serverName": "a", "serverUrl": URL, "accessToken": "at", "clientId": "c",
                               "expiresAt": ms(NOW + 3600), **more}}})


def find(home, app, platform="linux", name="a", url=URL, env=None, **more):
    return look_up(Server(app, name, url, **more), {"HOME": str(home), **(env or {})}, platform)


def test_claude_code_renewable(home):
    claude(home, refreshToken="rt", receivedAt=ms(NOW))
    state, s, _ = find(home, "Claude Code")
    assert (state, s.renewable, s.expires_at, s.lifetime) == (FOUND, True, NOW + 3600, 3600)


def test_claude_code_not_renewable(home):
    claude(home)
    assert find(home, "Claude Code")[1].renewable is False


def test_claude_code_other_server_same_name(home):
    claude(home)
    assert find(home, "Claude Code", url="https://b.example/mcp")[0] == NONE


def test_claude_code_on_a_mac_is_hidden_unless_the_file_has_it(home):
    assert find(home, "Claude Code", "darwin")[0] == HIDDEN
    claude(home)
    assert find(home, "Claude Code", "darwin")[0] == FOUND


def test_claude_config_dir(home, tmp_path):
    claude(tmp_path / "x")
    assert find(home, "Claude Code", env={"CLAUDE_CONFIG_DIR": str(tmp_path / "x/.claude")})[0] == FOUND


def test_codex(home):
    write(home / ".codex/.credentials.json", {"a|x": {
        "server_name": "a", "server_url": URL, "client_id": "c", "access_token": "at",
        "expires_at": ms(NOW), "refresh_token": None, "scopes": []}})
    state, s, _ = find(home, "Codex")
    assert (state, s.renewable, s.expires_at) == (FOUND, False, NOW)
    assert find(home, "Codex", name="b")[0] == HIDDEN


def test_gemini(home):
    write(home / ".gemini/mcp-oauth-tokens.json", [{"serverName": "a", "mcpServerUrl": URL, "token": {
        "accessToken": "at", "refreshToken": "rt", "expiresAt": ms(NOW)}}])
    state, s, _ = find(home, "Gemini CLI")
    assert (state, s.renewable, s.expires_at) == (FOUND, True, NOW)
    assert find(home, "Gemini CLI", name="b")[0] == NONE
    assert find(home, "Gemini CLI", env={"GEMINI_FORCE_ENCRYPTED_FILE_STORAGE": "true"})[0] == HIDDEN


def test_mcp_remote_hash_matches_a_file_it_wrote():
    # mcp-remote 0.20.0 used this name for this address.
    assert bridge_hash("http://127.0.0.1:8811/mcp") == "5ee5aaaf17fc350ef803244a47782a85"


def test_mcp_remote(home):
    folder = home / ".mcp-auth/mcp-remote-v1"
    assert find(home, "Claude Desktop", bridge=True)[0] == NONE
    write(folder / f"{bridge_hash(URL)}_tokens.json",
          {"access_token": "at", "expires_in": 3600, "expires_at": ms(NOW)})
    state, s, _ = find(home, "Claude Desktop", bridge=True)
    assert (state, s.renewable, s.expires_at, s.lifetime) == (FOUND, False, NOW, 3600)
    assert find(home, "Claude Desktop", bridge=True, url="https://b.example")[0] == HIDDEN


def test_mcp_remote_without_an_end_time_uses_the_file_time(home):
    p = write(home / f".mcp-auth/mcp-remote-0.1.37/{bridge_hash(URL)}_tokens.json",
              {"access_token": "at", "refresh_token": "rt", "expires_in": 60})
    os.utime(p, (NOW, NOW))
    assert find(home, "Cursor", bridge=True)[1].expires_at == NOW + 60


@pytest.mark.parametrize("app", ["Cursor", "VS Code", "Windsurf", "other"])
def test_apps_that_hide_it(home, app):
    assert find(home, app)[0] == HIDDEN


@pytest.mark.parametrize("junk", ["", "nope", "[]", "null", '{"mcpOAuth": 3}', '{"mcpOAuth": {"a": 1}}'])
def test_junk_never_crashes(home, junk):
    for p in (".claude/.credentials.json", ".codex/.credentials.json", ".gemini/mcp-oauth-tokens.json"):
        write(home / p, junk)
    for app in ("Claude Code", "Codex", "Gemini CLI"):
        assert find(home, app)[0] in (NONE, HIDDEN)
