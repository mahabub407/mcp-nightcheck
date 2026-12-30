"""Decide, for one server, whether its sign-in outlasts the run."""

from __future__ import annotations

import base64
import json
import re
import time
import urllib.parse as up
from typing import Callable, List, Mapping, Optional

from .model import CHECK, OK, STOPS, Finding, Server, ServerInfo, SignIn
from .signins import FOUND, HIDDEN, look_up

# Open reports about renewing in apps whose saved sign-ins can't be read.
# Checked on Dec 30, 2026, on the newest copy of each page that could be read.
KNOWN = {
    "VS Code": "VS Code has open reports of sign-ins that stop renewing: github.com/microsoft/vscode/issues/346292 "
               "and github.com/microsoft/vscode/issues/345774.",
    "Cursor": "Cursor users reported tool calls that keep an old sign-in after a renewal: "
              "forum.cursor.com/t/160637 (May 2026). Switching the server off and on clears it.",
}
KEY_HEADER = re.compile(r"auth|token|key|secret|cookie", re.I)
KEY_PARAM = re.compile(r"token|key|secret|auth|sig", re.I)


def jwt_end(value: str) -> Optional[float]:
    """The end time inside a JWT, if the value is one. The signature isn't checked."""
    m = re.search(r"\b[A-Za-z0-9_-]+\.([A-Za-z0-9_-]+)\.[A-Za-z0-9_-]*", value)
    if not m:
        return None
    try:
        claims = json.loads(base64.urlsafe_b64decode(m[1] + "=" * (-len(m[1]) % 4)))
    except ValueError:
        return None
    exp = claims.get("exp") if isinstance(claims, dict) else None
    return float(exp) if isinstance(exp, (int, float)) and not isinstance(exp, bool) else None


def clock(ts: float, now: float) -> str:
    t = time.localtime(ts)
    if abs(ts - now) > 6 * 86400:
        return time.strftime("%Y-%m-%d", t)
    return time.strftime("%H:%M" if t[:3] == time.localtime(now)[:3] else "%a %H:%M", t)


def span(seconds: float) -> str:
    minutes = max(0, int(round(seconds / 60)))
    if minutes >= 2880:
        return f"{minutes // 1440} days"
    return f"{minutes // 60}h {minutes % 60:02d}m" if minutes >= 60 else f"{minutes} min"


def sign_in_step(s: Server) -> str:
    if s.bridge:
        return "Sign in again: delete this server's saved mcp-remote sign-in, then open the app that starts it."
    safe = re.fullmatch(r"[A-Za-z0-9_.@-]+", s.name) and not s.name.startswith("-")
    if s.app == "Claude Code" and safe:
        return f"Sign in again shortly before the run: claude mcp login {s.name}"
    if s.app == "Codex" and safe:
        return f"Sign in again shortly before the run: codex mcp login {s.name}"
    if s.app == "Gemini CLI" and safe:
        return f"Sign in again shortly before the run: /mcp auth {s.name} inside Gemini CLI"
    return f"Sign in again in {s.app} shortly before the run."


def judge(s: Server, now: float, end: float, env: Mapping[str, str], platform: str,
          ask: Optional[Callable[[str], ServerInfo]]) -> Finding:
    """`ask` fetches what the server says about itself. None means stay offline."""

    def result(kind: str, reason: str, *todo: str, ends: Optional[float] = None) -> Finding:
        return Finding(s, kind, reason, [t for t in todo if t], ends)

    if s.missing:
        names = ", ".join(s.missing)
        return result(CHECK, f"Its settings use {names}, which isn't set here.",
                      "Make sure that the run gets it, or run this check the same way as the job.")
    if s.helper:
        return result(OK, "A command supplies fresh credentials.")

    keys = {k: v for k, v in s.headers.items() if KEY_HEADER.search(k) and v}
    if keys:
        ends = [t for t in map(jwt_end, keys.values()) if t]
        if not ends:
            return result(OK, "It uses a fixed key, which shows no end date.")
        first = min(ends)
        if first < end:
            verb = "ended" if first <= now else "ends"
            return result(STOPS, f"The token in its settings {verb} at {clock(first, now)}, and nothing renews it.",
                          "Put a newer or longer-lasting token in the settings before the run.", ends=first)
        return result(OK, f"The token in its settings lasts until {clock(first, now)}.", ends=first)

    state, saved, why = look_up(s, env, platform)
    if state == FOUND and saved:
        return _saved(s, saved, now, end, ask, result)

    query = [k for k, _ in up.parse_qsl(up.urlsplit(s.url).query)] if "?" in s.url else []
    if any(KEY_PARAM.search(k) for k in query):
        return result(OK, "The key is in its address and shows no end date.")
    if ask is None:
        return result(CHECK, f"Can't see its sign-in: {why}." if state == HIDDEN else "No saved sign-in was found for it.",
                      "Run this again without --offline to ask the server.")

    info = ask(s.url)
    if info.needs_auth is False:
        return result(OK, "It needs no sign-in.")
    if not info.reachable:
        return result(CHECK, f"Couldn't reach it: {info.error}.")
    if state != HIDDEN:
        if info.needs_auth is None:
            return result(CHECK, "It has no saved sign-in here, and it's unclear whether it needs one.")
        if not info.oauth:
            return result(STOPS, "It refuses requests without a key, and none is set.", "Add its key to the settings.")
        return result(STOPS, "It needs a sign-in, and none is saved.", sign_in_step(s).replace(" again", ""))
    if info.needs_auth and not info.oauth:
        return result(CHECK, "It refuses requests without a key, and none is in the settings.")
    known = KNOWN.get(s.app, "") if not s.bridge else ""
    if info.renewal:
        return result(CHECK, f"The server offers renewal, but the sign-in can't be seen: {why}.", known)
    says = "says that it doesn't renew sign-ins" if info.renewal is False else "doesn't say that it renews sign-ins"
    return result(CHECK, f"The server {says}, and the end time can't be seen: {why}.",
                  sign_in_step(s), known)


def _saved(s: Server, saved: SignIn, now: float, end: float, ask, result) -> Finding:
    ends = saved.expires_at
    if ends is None:
        if saved.renewable:
            return result(OK, "Its sign-in can renew.")
        return result(CHECK, "Its sign-in can't renew and shows no end time.")
    if ends >= end:
        return result(OK, f"Its sign-in lasts until {clock(ends, now)}.", ends=ends)
    if saved.renewable:
        if now - ends > 7 * 86400:
            return result(CHECK, f"Its sign-in ended on {clock(ends, now)}. It can renew, but hasn't for "
                          f"{span(now - ends)}, and servers drop old ones.",
                          f"Open {s.app} and use this server once before the run.", ends=ends)
        verb = "ended" if ends <= now else "ends"
        return result(OK, f"Its sign-in {verb} at {clock(ends, now)} and can renew.", ends=ends)

    todo: List[str] = []
    need = end - now
    if saved.lifetime and saved.lifetime < need:
        todo.append(f"A fresh sign-in lasts {span(saved.lifetime)}, which is shorter than the run. "
                    "Use a key if the server offers one, or split the run.")
    else:
        todo.append(sign_in_step(s))
        todo.append(f"A fresh sign-in lasts {span(saved.lifetime)}, which covers the run." if saved.lifetime else
                    "Then run this check again. If it still says this, sign-ins there are shorter than the run.")
    info = ask(s.url) if ask else ServerInfo()
    if info.renewal:
        extra = " It asks apps to request the offline_access scope for that." if info.offline_access else ""
        todo.append("The server offers renewal, yet this sign-in came without it. "
                    "Sign in again, and if that changes nothing, report it to the server's maker." + extra)
    if info.client_credentials:
        todo.append("The server also lists client credentials, a sign-in made for unattended jobs.")
    verb = "ended" if ends <= now else "ends"
    return result(STOPS, f"Its sign-in {verb} at {clock(ends, now)}, and it can't renew.", *todo, ends=ends)
