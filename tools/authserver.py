"""A small MCP server with its own sign-in server, for tests and for trying the tool.

    python tools/authserver.py --port 8765 --mode refresh

Modes
  refresh      sign-ins can be renewed; each renewal token works once
  no-refresh   sign-ins end when the access token does (nothing to renew with)
  silent       like no-refresh, but the metadata doesn't say what it supports
  mislabelled  the metadata offers renewal, but no renewal token is handed out
  open         no sign-in needed
  key          a fixed key, and no OAuth metadata

It approves every sign-in by itself, so run it on this computer only.
"""
from __future__ import annotations

import argparse
import json
import secrets
import threading
import time
import urllib.parse as up
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODES = ("refresh", "no-refresh", "silent", "mislabelled", "open", "key")


class State:
    def __init__(self, mode: str, ttl: float):
        self.mode, self.ttl = mode, ttl
        self.lock = threading.Lock()
        self.codes, self.access, self.renew, self.revoked = {}, {}, {}, set()
        self.events = []
        self.requests = []  # (method, path, had_authorization)

    def log(self, what):
        self.events.append(what)

    def issue(self, family):
        access, renew = "at-" + secrets.token_hex(12), "rt-" + secrets.token_hex(12)
        self.access[access] = (family, time.time() + self.ttl)
        out = {"access_token": access, "token_type": "Bearer", "expires_in": int(self.ttl)}
        if self.mode == "refresh":
            self.renew[renew] = [family, False]
            out["refresh_token"] = renew
        return out


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    @property
    def st(self) -> State:
        return self.server.state  # type: ignore[attr-defined]

    @property
    def base(self) -> str:
        return "http://127.0.0.1:%d" % self.server.server_address[1]

    def out(self, code, body=None, headers=None):
        raw = b"" if body is None else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def note(self):
        self.st.requests.append((self.command, self.path.split("?")[0], bool(self.headers.get("Authorization"))))

    def do_GET(self):
        self.note()
        url, st = up.urlparse(self.path), self.st
        query = dict(up.parse_qsl(url.query))
        if st.mode in ("open", "key"):
            return self.out(405 if url.path == "/mcp" else 404)
        if url.path.startswith("/.well-known/oauth-protected-resource"):
            return self.out(200, {"resource": self.base + "/mcp", "authorization_servers": [self.base]})
        if url.path.startswith("/.well-known/"):
            meta = {
                "issuer": self.base,
                "authorization_endpoint": self.base + "/authorize",
                "token_endpoint": self.base + "/token",
                "registration_endpoint": self.base + "/register",
                "response_types_supported": ["code"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none"],
            }
            if st.mode in ("refresh", "mislabelled"):
                meta["grant_types_supported"] = ["authorization_code", "refresh_token"]
            elif st.mode == "no-refresh":
                meta["grant_types_supported"] = ["authorization_code"]
            return self.out(200, meta)
        if url.path == "/authorize":
            code = secrets.token_hex(8)
            st.codes[code] = True
            st.log("authorize")
            to = query["redirect_uri"] + "?" + up.urlencode({"code": code, "state": query.get("state", "")})
            return self.out(302, None, {"Location": to})
        self.out(405 if url.path == "/mcp" else 404)

    def do_DELETE(self):
        self.note()
        self.out(200)

    def do_POST(self):
        self.note()
        st, raw = self.st, self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/register":
            doc = json.loads(raw)
            doc["client_id"] = secrets.token_hex(6)
            st.log("register")
            return self.out(201, doc)
        if self.path == "/token":
            return self.token(dict(up.parse_qsl(raw.decode())))
        if self.path == "/mcp":
            return self.mcp(json.loads(raw))
        self.out(404)

    def token(self, form):
        st = self.st
        if form.get("grant_type") == "authorization_code":
            if not st.codes.pop(form.get("code"), None):
                return self.out(400, {"error": "invalid_grant"})
            st.log("sign-in")
            return self.out(200, st.issue(secrets.token_hex(4)))
        with st.lock:
            entry = st.renew.get(form.get("refresh_token"))
            if entry is None or entry[0] in st.revoked:
                st.log("renewal-refused")
                return self.out(400, {"error": "invalid_grant"})
            if entry[1]:  # used twice: end the whole sign-in, as RFC 9700 allows
                st.revoked.add(entry[0])
                st.log("renewal-reused")
                return self.out(400, {"error": "invalid_grant"})
            entry[1] = True
            fresh = st.issue(entry[0])
            st.log("renewed")
        self.out(200, fresh)

    def mcp(self, msg):
        st, auth = self.st, self.headers.get("Authorization") or ""
        if st.mode == "key":
            if auth != "Bearer fixed-key":
                return self.out(401, {"error": "bad key"})
        elif st.mode != "open":
            known = st.access.get(auth[7:])
            if not known or known[1] < time.time() or known[0] in st.revoked:
                st.log("401")
                link = self.base + "/.well-known/oauth-protected-resource"
                return self.out(401, {"error": "invalid_token"}, {"WWW-Authenticate": f'Bearer resource_metadata="{link}"'})
        if "id" not in msg:
            return self.out(202)
        method = msg.get("method")
        result = {
            "initialize": {
                "protocolVersion": (msg.get("params") or {}).get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "authserver", "version": "1"},
            },
            "tools/list": {"tools": [{"name": "ping", "description": "Answers pong", "inputSchema": {"type": "object"}}]},
            "tools/call": {"content": [{"type": "text", "text": "pong"}]},
            "ping": {},
        }.get(method)
        st.log("call:" + str(method))
        if result is None:
            return self.out(200, {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "unknown method"}})
        self.out(200, {"jsonrpc": "2.0", "id": msg["id"], "result": result})


def make_server(mode="refresh", ttl=3600.0, port=0) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    srv.state = State(mode, ttl)  # type: ignore[attr-defined]
    return srv


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--mode", choices=MODES, default="refresh")
    p.add_argument("--ttl", type=float, default=3600, help="how long a sign-in lasts, in seconds")
    a = p.parse_args()
    srv = make_server(a.mode, a.ttl, a.port)
    base_log = srv.state.log
    srv.state.log = lambda what: (base_log(what), print(what, flush=True))  # type: ignore[method-assign]
    print(f"http://127.0.0.1:{srv.server_address[1]}/mcp  mode={a.mode}  sign-ins last {a.ttl:g}s", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
