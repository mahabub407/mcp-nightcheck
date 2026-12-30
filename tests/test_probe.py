import http.server
import json
import threading

import pytest

from mcp_nightcheck.probe import may_fetch, metadata_urls, probe


@pytest.mark.parametrize("mode,needs,oauth,renewal", [
    ("refresh", True, True, True),
    ("mislabelled", True, True, True),
    ("no-refresh", True, True, False),
    ("silent", True, True, None),
    ("open", False, False, None),
    ("key", True, False, None),
])
def test_modes(serve, mode, needs, oauth, renewal):
    info = probe(serve(mode).url)
    assert info.reachable
    assert (info.needs_auth, info.oauth, info.renewal) == (needs, oauth, renewal)


def test_it_only_looks(serve):
    srv = serve("refresh")
    probe(srv.url.replace("127.0.0.1", "user:pass@127.0.0.1") + "?api_key=private")
    assert srv.state.requests
    assert not any(had for _, _, had in srv.state.requests)
    assert {(m, p) for m, p, _ in srv.state.requests if m != "GET"} == {("POST", "/mcp")}
    assert set(srv.state.events) == {"401"}  # no registration, no sign-in, no renewal


def test_unreachable():
    info = probe("http://127.0.0.1:9/mcp", 2)
    assert not info.reachable and info.error


@pytest.mark.parametrize("url", ["", "nope", "ftp://a.example", "http://[", "https://${HOST}:x/"])
def test_bad_address(url):
    assert not probe(url, 2).reachable


@pytest.mark.parametrize("url,server,ok", [
    ("https://login.example/x", "https://a.example/mcp", True),
    ("http://login.example/x", "https://a.example/mcp", False),
    ("http://169.254.169.254/latest", "https://a.example/mcp", False),
    ("https://localhost/x", "https://a.example/mcp", False),
    ("https://10.0.0.1/x", "https://a.example/mcp", False),
    ("http://127.0.0.1:1/x", "http://localhost:2/mcp", True),
    ("file:///etc/passwd", "http://localhost:2/mcp", False),
])
def test_a_public_server_cant_point_inside(url, server, ok):
    assert may_fetch(url, server) is ok


def test_metadata_places_for_an_issuer_with_a_path():
    assert metadata_urls("https://l.example/t1/") == [
        "https://l.example/.well-known/oauth-authorization-server/t1",
        "https://l.example/.well-known/openid-configuration/t1",
        "https://l.example/t1/.well-known/openid-configuration"]


def scripted(answers):
    """A server that answers each (method, path) from a table."""
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def go(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n)) if n else {}
            code, head, data = answers.get((self.command, self.path, body.get("method")), (404, {}, {}))
            raw = json.dumps(data).replace("BASE", "http://%s" % self.headers["Host"]).encode()
            self.send_response(code)
            for k, v in head.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        do_GET = do_POST = go
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d/mcp" % srv.server_address[1]


PRM = ("GET", "/.well-known/oauth-protected-resource/mcp", None)
ASM = ("GET", "/.well-known/oauth-authorization-server", None)


def test_hello_is_open_but_tools_need_a_sign_in():
    srv, url = scripted({
        ("POST", "/mcp", "initialize"): (200, {"Mcp-Session-Id": "s"}, {}),
        ("POST", "/mcp", "tools/list"): (401, {}, {}),
        PRM: (200, {}, {"authorization_servers": ["BASE"]}),
        ASM: (200, {}, {"token_endpoint": "x", "scopes_supported": ["offline_access"],
                        "grant_types_supported": ["authorization_code", "client_credentials"]}),
    })
    info = probe(url)
    srv.shutdown()
    assert info.needs_auth and info.renewal and info.offline_access and info.client_credentials


def test_answers_strangers_but_has_a_sign_in():
    srv, url = scripted({
        ("POST", "/mcp", "initialize"): (200, {}, {}), ("POST", "/mcp", "tools/list"): (200, {}, {}),
        PRM: (200, {}, {"authorization_servers": ["BASE"]}), ASM: (200, {}, {"token_endpoint": "x"}),
    })
    info = probe(url)
    srv.shutdown()
    assert info.needs_auth is None and info.oauth


def test_server_error():
    srv, url = scripted({("POST", "/mcp", "initialize"): (503, {}, {})})
    info = probe(url)
    srv.shutdown()
    assert not info.reachable and "503" in info.error
