"""The things the other modules pass around."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

# Results, worst first.
STOPS = "stops"      # will end, or has ended, before the run does
CHECK = "check"      # can't be told from here; the reason says why
OK = "ok"            # nothing here ends before the run does

ORDER = {STOPS: 0, CHECK: 1, OK: 2}


@dataclass
class Server:
    """One remote server in one app's settings."""

    app: str                      # "Claude Code", "Codex", ...
    name: str
    url: str                      # with placeholders filled in where possible
    headers: Dict[str, str] = field(default_factory=dict)
    bridge: bool = False          # reached through mcp-remote
    bridge_resource: str = ""
    helper: bool = False          # a command supplies fresh headers
    missing: List[str] = field(default_factory=list)  # variables that aren't set
    source: str = ""              # the settings file


@dataclass
class SignIn:
    """What an app has stored for a server. Token values are never kept here."""

    renewable: bool
    expires_at: Optional[float] = None   # seconds since 1970
    lifetime: Optional[float] = None     # how long a fresh one lasts, in seconds


@dataclass
class ServerInfo:
    """What the server says about itself to someone who isn't signed in."""

    reachable: bool = False
    needs_auth: Optional[bool] = None
    oauth: bool = False                  # it published sign-in details
    renewal: Optional[bool] = None       # None: it doesn't say
    offline_access: bool = False
    client_credentials: bool = False
    error: str = ""


@dataclass
class Finding:
    server: Server
    result: str
    reason: str
    todo: List[str] = field(default_factory=list)
    ends_at: Optional[float] = None
