import base64
import json

import pytest

from conftest import NOW, ms, write
from mcp_nightcheck.judge import judge, jwt_end, span
from mcp_nightcheck.model import CHECK, OK, STOPS, Server, ServerInfo

URL = "https://a.example/mcp"
H = 3600


def jwt(exp):
    part = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{part({'alg': 'none'})}.{part({'exp': exp})}.c2ln"


def run(home, app="Claude Code", hours=10, info=None, name="a", url=URL, platform="linux", offline=False, **more):
    ask = None if offline else (lambda u: info or ServerInfo())
    return judge(Server(app, name, url, **more), NOW, NOW + hours * H, {"HOME": str(home)}, platform, ask)


def saved(home, ends, **more):
    write(home / ".claude/.credentials.json", {"mcpOAuth": {"a": {
        "serverName": "a", "serverUrl": URL, "accessToken": "at", "expiresAt": ms(ends) if ends else None, **more}}})


def test_ends_during_the_run_and_cant_renew(home):
    saved(home, NOW + 8 * H)
    f = run(home)
    assert f.result == STOPS and "can't renew" in f.reason and f.ends_at == NOW + 8 * H
    assert "claude mcp login a" in f.todo[0]


def test_same_sign_in_covers_a_shorter_run(home):
    saved(home, NOW + 8 * H)
    assert run(home, hours=7).result == OK


def test_ends_exactly_with_the_run(home):
    saved(home, NOW + 8 * H)
    assert run(home, hours=8).result == OK


def test_renewable(home):
    saved(home, NOW + H, refreshToken="rt")
    assert run(home).result == OK
    saved(home, NOW - H, refreshToken="rt")
    assert run(home).result == OK


def test_renewable_but_long_unused(home):
    saved(home, NOW - 30 * 24 * H, refreshToken="rt")
    assert run(home).result == CHECK


def test_fresh_one_too_short(home):
    saved(home, NOW + H, receivedAt=ms(NOW - 7 * H))
    assert "8h 00m, which is shorter" in run(home).todo[0]


def test_server_offers_renewal_but_the_sign_in_has_none(home):
    saved(home, NOW + H)
    todo = " ".join(run(home, info=ServerInfo(True, True, True, True, offline_access=True)).todo)
    assert "came without it" in todo and "offline_access" in todo


def test_no_end_time(home):
    saved(home, None)
    assert run(home).result == CHECK
    saved(home, None, refreshToken="rt")
    assert run(home).result == OK


def test_not_signed_in(home):
    assert run(home, info=ServerInfo(True, True, True)).result == STOPS
    assert run(home, info=ServerInfo(True, True, False)).result == STOPS
    assert run(home, info=ServerInfo(True, False)).result == OK
    assert run(home, info=ServerInfo(True, None, True)).result == CHECK
    assert run(home, info=ServerInfo(error="no answer in time")).result == CHECK
    assert run(home, offline=True).result == CHECK


@pytest.mark.parametrize("renewal,words", [(True, "offers renewal"), (False, "doesn't renew"), (None, "doesn't say")])
def test_hidden(home, renewal, words):
    f = run(home, app="Cursor", info=ServerInfo(True, True, True, renewal))
    assert f.result == CHECK and words in f.reason and "Cursor" in f.reason
    assert any("forum.cursor.com" in t for t in f.todo)


def test_tokens_in_settings(home):
    assert run(home, headers={"Authorization": "Bearer " + jwt(NOW + H)}).result == STOPS
    assert run(home, headers={"Authorization": "Bearer " + jwt(NOW - H)}).result == STOPS
    assert run(home, headers={"Authorization": "Bearer " + jwt(NOW + 11 * H)}).result == OK
    assert run(home, headers={"X-Api-Key": "sk-123"}).result == OK


def test_a_plain_header_is_not_a_key(home):
    assert run(home, headers={"X-Region": "eu"}, info=ServerInfo(True, True, True)).result == STOPS


def test_other_ways_in(home):
    assert run(home, helper=True).result == OK
    assert run(home, missing=["TOKEN"]).result == CHECK
    assert "address" in run(home, url=URL + "?api_key=x").reason


@pytest.mark.parametrize("junk", ["a.b.c", "Bearer x", "1.2.3", "a..b", "Bearer " + jwt("soon"), "é.é.é"])
def test_not_a_jwt(junk):
    assert jwt_end(junk) is None


@pytest.mark.parametrize("name", ["-rf", "a; rm -rf ~", "a b", "$(x)"])
def test_odd_names_never_reach_a_command(home, name):
    f = run(home, name=name, info=ServerInfo(True, True, True))
    assert name not in " ".join(f.todo)


def test_span():
    assert [span(s) for s in (60, 5400, 36000, 3 * 86400)] == ["1 min", "1h 30m", "10h 00m", "3 days"]
