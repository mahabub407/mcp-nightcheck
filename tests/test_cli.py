import datetime as dt
import json

import pytest

from conftest import in_hours, ms, write
from mcp_nightcheck.cli import main, until


@pytest.fixture
def setup(home, serve):
    good, short, free = serve("refresh"), serve("no-refresh"), serve("open")
    write(home / ".claude.json", {"mcpServers": {
        "good": {"type": "http", "url": good.url}, "short": {"type": "http", "url": short.url},
        "free": {"type": "http", "url": free.url + "?q=hush-query"}, "disk": {"command": "npx", "args": ["x"]}}})
    write(home / ".claude/.credentials.json", {"mcpOAuth": {
        "1": {"serverName": "good", "serverUrl": good.url, "accessToken": "hush-at", "refreshToken": "hush-rt",
              "expiresAt": ms(in_hours(1))},
        "2": {"serverName": "short", "serverUrl": short.url, "accessToken": "hush-at", "expiresAt": ms(in_hours(8))}}})
    return good, short, free


@pytest.fixture(autouse=True)
def linux(monkeypatch):
    monkeypatch.setattr("mcp_nightcheck.cli.PLATFORM", "linux")


def test_overnight(setup, capsys):
    assert main([]) == 1
    out = capsys.readouterr().out
    assert "[STOPS]  short  (Claude Code)" in out
    assert "1 will stop, 0 to check, 2 ok   (1 local server not checked)" in out
    assert out.index("short") < out.index("good")


def test_short_run_passes(setup, capsys):
    assert main(["--hours", "2"]) == 0


def test_nothing_private_is_printed_or_sent(setup, capsys):
    for args in ([], ["--json"], ["--offline"]):
        main(args)
    got = capsys.readouterr()
    assert "hush" not in got.out + got.err
    for srv in setup:
        assert not any(had for _, _, had in srv.state.requests)


def test_offline_contacts_nobody(setup):
    main(["--offline"])
    assert not any(srv.state.requests for srv in setup)


def test_files_are_left_alone(setup, home, capsys):
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in home.rglob("*") if p.is_file()}
    main([])
    assert before == {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in home.rglob("*") if p.is_file()}


def test_json(setup, capsys):
    assert main(["--json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert {s["name"]: s["result"] for s in doc["servers"]} == {"short": "stops", "good": "ok", "free": "ok"}
    assert doc["local_servers_not_checked"] == 1


def test_quiet(setup, capsys):
    main(["--quiet"])
    assert "good" not in capsys.readouterr().out


def test_app_filter(setup, capsys):
    assert main(["--app", "codex"]) == 0


def test_strict(home, serve):
    f = write(home / ".cursor/mcp.json", {"mcpServers": {"a": {"url": serve("refresh").url}}})
    assert main([str(f)]) == 0
    assert main([str(f), "--strict"]) == 1


def test_control_codes_stay_off_the_screen(home, serve, capsys):
    f = write(home / "x.json", {"mcpServers": {"a\x1b[2J": {"url": serve("open").url}}})
    main([str(f)])
    assert "\x1b" not in capsys.readouterr().out


def test_empty_and_errors(home, capsys):
    assert main([]) == 0
    assert "No remote MCP servers" in capsys.readouterr().out
    assert main(["missing.json"]) == 2
    assert main([str(write(home / "bad.json", "{ nope"))]) == 2


@pytest.mark.parametrize("args", [["--hours", "0"], ["--hours", "x"], ["--until", "25:00"], ["--hours", "1", "--until", "08:00"]])
def test_bad_options(home, args):
    with pytest.raises(SystemExit) as e:
        main(args)
    assert e.value.code == 2


def test_until_is_the_next_one():
    now = dt.datetime.now()
    for minutes in (-5, 5):
        t = until((now + dt.timedelta(minutes=minutes)).strftime("%H:%M")) - now.timestamp()
        assert 0 < t <= 86400
