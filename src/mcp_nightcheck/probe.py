"""Ask a server, without signing in, whether it needs a sign-in and can renew one.

What gets sent: an MCP `initialize` and `tools/list` with no credentials, and
GET requests for the public sign-in details. Keys from your settings are never
sent, and neither is the part of the address after "?".
"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import urllib.error
import urllib.parse as up
import urllib.request
from typing import List, Optional, Tuple

from . import __version__
from .model import ServerInfo

LIMIT = 1_000_000  # bytes read from any one answer


def _private(host: str) -> bool:
    host = (host or "").strip("[]").lower()
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return True
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return False


def may_fetch(url: str, server_url: str) -> bool:
    """A public server can't point this computer at its own private network."""
    try:
        to, home = up.urlsplit(url), up.urlsplit(server_url)
    except ValueError:
        return False
    if to.scheme not in ("http", "https") or not to.hostname:
        return False
    if _private(to.hostname):
        return _private(home.hostname or "")
    return to.scheme == "https"


class _Redirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, server_url: str):
        self.server_url = server_url

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not may_fetch(newurl, self.server_url):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _Client:
    def __init__(self, server_url: str, timeout: float):
        self.server_url, self.timeout = server_url, timeout
        self.opener = urllib.request.build_opener(_Redirects(server_url))

    def send(self, url: str, body: Optional[dict] = None, headers: Optional[dict] = None) -> Tuple[int, dict, bytes]:
        head = {"User-Agent": f"mcp-nightcheck/{__version__}", "Accept": "application/json, text/event-stream"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            head["Content-Type"] = "application/json"
        head.update(headers or {})
        req = urllib.request.Request(url, data=data, headers=head)
        try:
            with self.opener.open(req, timeout=self.timeout) as r:
                # An event stream can stay open for ever, and its content isn't needed.
                stream = "event-stream" in (r.headers.get("Content-Type") or "")
                return r.status, dict(r.headers.items()), b"" if stream else r.read(LIMIT)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, dict(e.headers.items()), b""

    def get_json(self, url: str) -> Optional[dict]:
        if not may_fetch(url, self.server_url):
            return None
        try:
            status, _, raw = self.send(url, headers={"Accept": "application/json"})
            data = json.loads(raw) if status == 200 else None
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None


def _header(headers: dict, name: str) -> str:
    return next((v for k, v in headers.items() if k.lower() == name.lower()), "")


def metadata_urls(issuer: str) -> List[str]:
    """Where RFC 8414 and OpenID Connect put a sign-in server's details."""
    p = up.urlsplit(issuer)
    root, path = f"{p.scheme}://{p.netloc}", p.path.rstrip("/")
    urls = [f"{root}/.well-known/oauth-authorization-server{path}", f"{root}/.well-known/openid-configuration{path}"]
    if path:
        urls.append(f"{root}{path}/.well-known/openid-configuration")
    return urls


def probe(url: str, timeout: float = 10.0) -> ServerInfo:
    info = ServerInfo()
    try:
        p = up.urlsplit(url)
        host, port = p.hostname, p.port
    except ValueError:
        host = None
    if not host or p.scheme not in ("http", "https"):
        info.error = "the address isn't a web address"
        return info
    netloc = (f"[{host}]" if ":" in host else host) + (f":{port}" if port else "")
    root = f"{p.scheme}://{netloc}"
    clean = root + p.path  # no user name, password, or query
    client = _Client(clean, timeout)

    hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "mcp-nightcheck", "version": __version__}}}
    try:
        status, headers, _ = client.send(clean, hello)
        if status == 200:
            session = _header(headers, "Mcp-Session-Id")
            more = {"MCP-Protocol-Version": "2025-06-18", **({"Mcp-Session-Id": session} if session else {})}
            again, headers2, _ = client.send(clean, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, more)
            if again in (401, 403):
                status, headers = again, headers2
    except (urllib.error.URLError, socket.timeout, OSError, ValueError) as e:
        reason = getattr(e, "reason", e)
        info.error = "no answer in time" if isinstance(reason, (socket.timeout, TimeoutError)) else str(reason)[:120]
        return info
    except Exception as e:  # http.client's own errors, such as a garbled answer
        info.error = type(e).__name__
        return info
    if status >= 500:
        info.error = f"it answered with error {status}"
        return info
    info.reachable = True
    info.needs_auth = True if status in (401, 403) else False if status == 200 else None

    link = re.search(r'resource_metadata\s*=\s*"?([^",\s]+)', _header(headers, "WWW-Authenticate"))
    places = ([link[1]] if link else []) + [f"{root}/.well-known/oauth-protected-resource{p.path.rstrip('/')}",
                                            f"{root}/.well-known/oauth-protected-resource"]
    resource = next((d for d in map(client.get_json, dict.fromkeys(places)) if d), None)
    issuers = (resource or {}).get("authorization_servers")
    issuer = issuers[0] if isinstance(issuers, list) and issuers and isinstance(issuers[0], str) else None
    if issuer is None and not info.needs_auth:
        return info
    details = next((d for d in map(client.get_json, metadata_urls(issuer or root)) if d and d.get("token_endpoint")), None)
    info.oauth = bool(issuer or details)
    if info.oauth and info.needs_auth is False:
        info.needs_auth = None  # it answers strangers, yet it has a sign-in: some tools may want it
    if details:
        grants, scopes = details.get("grant_types_supported"), details.get("scopes_supported")
        info.offline_access = isinstance(scopes, list) and "offline_access" in scopes
        if isinstance(grants, list):
            info.renewal = "refresh_token" in grants
            info.client_credentials = "client_credentials" in grants
        if info.offline_access:
            info.renewal = True
    return info
