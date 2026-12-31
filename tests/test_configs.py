import sys
from pathlib import Path

import pytest

from conftest import write
from mcp_nightcheck.configs import ConfigError, discover, guess_app, read_settings, servers_in, strip_jsonc


def one(app, data, env=None):
    found, _ = servers_in(app, data, env or {})
    assert len(found) == 1
    return found[0]


def test_comments_go_and_strings_stay():
    import json
    text = '{ // note\n "a": "http://x//y", /* b */ "c": "1,}", "d": [1, 2,], }'
    assert json.loads(strip_jsonc(text)) == {"a": "http://x//y", "c": "1,}", "d": [1, 2]}


@pytest.mark.parametrize("key", ["url", "httpUrl", "serverUrl"])
def test_address_keys(key):
    assert one("x", {"mcpServers": {"a": {key: "https://a.example/mcp"}}}).url == "https://a.example/mcp"


def test_vs_code_shapes():
    s = {"a": {"type": "http", "url": "https://a.example"}}
    assert one("VS Code", {"servers": s}).name == "a"
    assert one("VS Code", {"mcp": {"servers": s}}).name == "a"


def test_claude_code_folder_servers():
    data = {"mcpServers": {}, "projects": {"/x": {"mcpServers": {"p": {"type": "http", "url": "https://p.example"}}}}}
    assert one("Claude Code", data).name == "p"


def test_local_and_switched_off_servers_are_left_out():
    found, local = servers_in("x", {"mcpServers": {
        "l": {"command": "npx", "args": ["-y", "some-server"]},
        "off": {"url": "https://a.example", "disabled": True},
        "off2": {"url": "https://a.example", "enabled": False}}}, {})
    assert (found, local) == ([], 1)


def test_variables():
    env = {"HOST": "a.example"}
    s = one("x", {"mcpServers": {"a": {"url": "https://${HOST}/${PATH_:-mcp}",
                                       "headers": {"Authorization": "Bearer ${env:TOKEN}"}}}}, env)
    assert s.url == "https://a.example/mcp"
    assert s.missing == ["TOKEN"]


def test_vs_code_inputs_count_as_missing():
    s = one("VS Code", {"servers": {"a": {"url": "https://a.example", "headers": {"X-Key": "${input:key}"}}}})
    assert s.missing == ["input:key"]


@pytest.mark.parametrize("command,args", [
    ("npx", ["-y", "mcp-remote@0.20.0", "https://a.example/mcp", "--header", "X-Key: k", "--resource", "r"]),
    ("npx", ["mcp-remote", "https://a.example/mcp", "--resource", "r", "--header", "X-Key:k"]),
    (["npx", "mcp-remote", "https://a.example/mcp", "--header", "X-Key: k", "--resource", "r"], []),
    ("/usr/local/bin/mcp-remote", ["https://a.example/mcp", "--header", "X-Key: k", "--resource", "r"]),
])
def test_mcp_remote_entries(command, args):
    s = one("Claude Desktop", {"mcpServers": {"a": {"command": command, "args": args}}})
    assert (s.bridge, s.url, s.headers, s.bridge_resource) == (True, "https://a.example/mcp", {"X-Key": "k"}, "r")


def test_mcp_remote_env_stays_with_its_own_server():
    data = {"mcpServers": {
        "a": {"command": "npx", "args": ["mcp-remote", "https://a.example", "--header", "X-Key: ${K}"], "env": {"K": "v"}},
        "b": {"url": "https://b.example", "headers": {"X-Key": "${K}"}}}}
    a, b = servers_in("x", data, {})[0]
    assert a.headers == {"X-Key": "v"} and not a.missing
    assert b.missing == ["K"]


@pytest.mark.skipif(sys.version_info < (3, 11), reason="TOML needs Python 3.11")
def test_codex_toml(tmp_path):
    p = write(tmp_path / ".codex/config.toml",
              '[mcp_servers.a]\nurl = "https://a.example"\nbearer_token_env_var = "T"\n'
              '[mcp_servers.b]\nurl = "https://b.example"\n[mcp_servers.b.env_http_headers]\nX-Key = "K"\n')
    a, b = servers_in("Codex", read_settings(p), {"T": "t", "K": "k"})[0]
    assert a.headers == {"Authorization": "Bearer t"}
    assert b.headers == {"X-Key": "k"}


@pytest.mark.skipif(sys.version_info >= (3, 11), reason="only older Pythons lack TOML")
def test_codex_toml_on_old_python(tmp_path):
    with pytest.raises(ConfigError, match="3.11"):
        read_settings(write(tmp_path / "config.toml", ""))


def test_broken_file_is_named_and_the_rest_still_read(home):
    write(home / ".claude.json", {"mcpServers": {"a": {"url": "https://a.example"}}})
    write(home / ".cursor/mcp.json", "{ nope")
    servers, _, problems = discover({"HOME": str(home)}, home / "work")
    assert [s.name for s in servers] == ["a"]
    assert len(problems) == 1 and "mcp.json" in problems[0]


def test_same_server_in_two_folders_shows_once(home):
    s = {"mcpServers": {"a": {"url": "https://a.example"}}}
    write(home / ".claude.json", {"projects": {"/x": s, "/y": s}})
    assert len(discover({"HOME": str(home)}, home / "work")[0]) == 1


@pytest.mark.parametrize("platform,where", [
    ("darwin", "Library/Application Support/Claude/claude_desktop_config.json"),
    ("win32", "AppData/Roaming/Claude/claude_desktop_config.json"),
    ("linux", ".config/Claude/claude_desktop_config.json")])
def test_claude_desktop_paths(home, platform, where):
    write(home / where, {"mcpServers": {"a": {"command": "npx", "args": ["mcp-remote", "https://a.example"]}}})
    servers, _, _ = discover({"HOME": str(home)}, home / "work", platform=platform)
    assert [s.app for s in servers] == ["Claude Desktop"]


def test_guess_app(tmp_path):
    assert guess_app(tmp_path / ".cursor/mcp.json") == "Cursor"
    assert guess_app(tmp_path / ".mcp.json") == "Claude Code"
    assert guess_app(tmp_path / ".kiro/settings/mcp.json") == "Kiro"
    assert guess_app(tmp_path / ".zed/settings.json") == "Zed"
    assert guess_app(tmp_path / "cline_mcp_settings.json") == "Cline"
    assert guess_app(tmp_path / "x.json") == "other"


@pytest.mark.parametrize("path,app", [
    ("/home/me/.config/Code/User/globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json", "Cline"),
    ("/home/me/.config/Code/User/mcp.json", "VS Code"),
    ("/home/me/.config/zed/settings.json", "Zed"),
    ("C:/Users/me/AppData/Roaming/Zed/settings.json", "Zed"),
    ("/home/me/organized/.mcp.json", "Claude Code"),
    ("/home/me/authorized/settings.json", "other"),
])
def test_guess_app_from_the_whole_path(path, app):
    assert guess_app(Path(path)) == app


@pytest.mark.parametrize("platform,where", [
    ("darwin", ".config/zed/settings.json"),
    ("win32", "AppData/Roaming/Zed/settings.json"),
    ("linux", ".config/zed/settings.json"),
])
def test_zed_context_servers(home, platform, where):
    write(home / where, {"context_servers": {"z": {"url": "https://z.example/mcp"}}})
    servers, _, _ = discover({"HOME": str(home)}, home / "work", platform=platform)
    assert [(s.app, s.name) for s in servers] == [("Zed", "z")]


@pytest.mark.parametrize("platform,where", [
    ("darwin", "Library/Application Support/Code/User/globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json"),
    ("win32", "AppData/Roaming/Code/User/globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json"),
    ("linux", ".config/Code/User/globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json"),
])
def test_cline_paths(home, platform, where):
    write(home / where, {"mcpServers": {"c": {"url": "https://c.example/mcp"}}})
    servers, _, _ = discover({"HOME": str(home)}, home / "work", platform=platform)
    assert [(s.app, s.name) for s in servers] == [("Cline", "c")]


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
def test_kiro_paths(home, platform):
    write(home / ".kiro/settings/mcp.json", {"mcpServers": {"k": {"url": "https://k.example/mcp"}}})
    servers, _, _ = discover({"HOME": str(home)}, home / "work", platform=platform)
    assert [(s.app, s.name) for s in servers] == [("Kiro", "k")]
