"""Read when each app's saved sign-ins end, and whether they can renew.

Only the end time and "is there a renewal token" leave this module. The tokens
themselves are never returned, printed, copied or sent anywhere.

The file shapes below were taken from files that the real apps wrote: Claude
Code 2.1.358, Codex 0.180.0 and mcp-remote 0.20.0, and from the source of
Gemini CLI 0.74.1.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Mapping, Optional, Tuple

from .configs import ConfigError, _home, read_settings
from .model import Server, SignIn

FOUND, NONE, HIDDEN = "found", "none", "hidden"
Lookup = Tuple[str, Optional[SignIn], str]   # (FOUND/NONE/HIDDEN, sign-in, why hidden)


def _seconds(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return value / 1000 if value > 1e11 else float(value)


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise ConfigError(f"can't read {path}: {type(e).__name__}") from None


def _same(a: Any, b: str) -> bool:
    return isinstance(a, str) and a.rstrip("/") == b.rstrip("/")


def _pick(entries, server: Server, name_key: str, url_key: str) -> Optional[dict]:
    """This server's entry: the same name and the same address."""
    entries = [e for e in entries if isinstance(e, dict)]
    exact = [e for e in entries if e.get(name_key) == server.name and _same(e.get(url_key), server.url)]
    return exact[0] if exact else None


def _claude_code(server: Server, env: Mapping[str, str], platform: str) -> Lookup:
    base = env.get("CLAUDE_CONFIG_DIR")
    data = _load((Path(base) if base else _home(env) / ".claude") / ".credentials.json")
    table = data.get("mcpOAuth") if isinstance(data, dict) else None
    e = _pick(table.values() if isinstance(table, dict) else [], server, "serverName", "serverUrl")
    if e and e.get("accessToken"):
        ends, got = _seconds(e.get("expiresAt")), _seconds(e.get("receivedAt"))
        return FOUND, SignIn(bool(e.get("refreshToken")), ends, ends - got if ends and got else None), ""
    if platform == "darwin":
        return HIDDEN, None, "Claude Code keeps it in the Mac's Keychain"
    return NONE, None, ""


def _codex(server: Server, env: Mapping[str, str], platform: str) -> Lookup:
    base = Path(env.get("CODEX_HOME") or _home(env) / ".codex")
    data = _load(base / ".credentials.json")
    e = _pick(data.values() if isinstance(data, dict) else [], server, "server_name", "server_url")
    if e and e.get("access_token"):
        return FOUND, SignIn(bool(e.get("refresh_token")), _seconds(e.get("expires_at"))), ""
    try:
        store = read_settings(base / "config.toml").get("mcp_oauth_credentials_store")
    except ConfigError:
        store = None
    if store == "file":
        return NONE, None, ""
    return HIDDEN, None, "Codex may keep it in the system keychain"


def _gemini(server: Server, env: Mapping[str, str], platform: str) -> Lookup:
    if env.get("GEMINI_FORCE_ENCRYPTED_FILE_STORAGE") == "true":
        return HIDDEN, None, "Gemini CLI is set to encrypt it"
    data = _load(Path(env.get("GEMINI_CLI_HOME") or _home(env)) / ".gemini/mcp-oauth-tokens.json")
    for e in data if isinstance(data, list) else []:
        if not isinstance(e, dict) or e.get("serverName") != server.name:
            continue
        if e.get("mcpServerUrl") and not _same(e["mcpServerUrl"], server.url):
            continue
        token = e.get("token")
        if isinstance(token, dict) and token.get("accessToken"):
            return FOUND, SignIn(bool(token.get("refreshToken")), _seconds(token.get("expiresAt"))), ""
    return NONE, None, ""


def bridge_hash(url: str, resource: str = "", headers: Optional[Mapping[str, str]] = None) -> str:
    """The name mcp-remote gives a server's files."""
    parts = [url]
    if resource:
        parts.append(resource)
    if headers:
        parts.append(json.dumps(dict(sorted(headers.items())), separators=(",", ":"), ensure_ascii=False))
    return hashlib.md5("|".join(parts).encode("utf-8")).hexdigest()


def _mcp_remote(server: Server, env: Mapping[str, str], platform: str) -> Lookup:
    base = Path(env.get("MCP_REMOTE_CONFIG_DIR") or _home(env) / ".mcp-auth")
    name = bridge_hash(server.url, server.bridge_resource, server.headers) + "_tokens.json"
    files = sorted(base.glob("mcp-remote-*/" + name), key=lambda p: p.stat().st_mtime, reverse=True)
    if files:
        data = _load(files[0])
        if isinstance(data, dict) and data.get("access_token"):
            lifetime, ends = _seconds(data.get("expires_in")), _seconds(data.get("expires_at"))
            if ends is None and lifetime:  # older versions store no end time
                ends = files[0].stat().st_mtime + lifetime
            return FOUND, SignIn(bool(data.get("refresh_token")), ends, lifetime), ""
    if any(base.glob("mcp-remote-*/*_tokens.json")):
        return HIDDEN, None, "none of the sign-ins that mcp-remote saved matches this entry"
    return NONE, None, ""


READERS = {"Claude Code": _claude_code, "Codex": _codex, "Gemini CLI": _gemini}


def look_up(server: Server, env: Mapping[str, str], platform: str = sys.platform) -> Lookup:
    reader = _mcp_remote if server.bridge else READERS.get(server.app)
    if reader is None:
        who = server.app if server.app != "other" else "this app"
        return HIDDEN, None, f"{who} encrypts it or keeps it where other programs can't read it"
    try:
        return reader(server, env, platform)
    except ConfigError as e:
        return HIDDEN, None, str(e)
