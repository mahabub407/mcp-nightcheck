"""The mcp-nightcheck command."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import textwrap
import time
import urllib.parse as up
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List, Optional

from . import __version__
from .configs import discover
from .judge import clock, judge, span
from .model import CHECK, OK, ORDER, STOPS, Finding
from .probe import probe

PLATFORM = sys.platform
LABEL = {STOPS: "STOPS", CHECK: "check", OK: "ok"}


def plain(text: str) -> str:
    """Names come from files that others may have written: keep control codes off the screen."""
    return re.sub(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "?", text)


def bare_url(url: str) -> str:
    """The address without a user name, a password or anything after "?"."""
    try:
        p = up.urlsplit(url)
        return f"{p.scheme}://{p.netloc.rpartition('@')[2]}{p.path}"
    except ValueError:
        return "(not a web address)"


def hours(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = 0
    if not 0 < value <= 24 * 366:
        raise argparse.ArgumentTypeError("give a number of hours above 0, such as 10")
    return value


def until(text: str) -> float:
    """A clock time such as 08:00, today or tomorrow, whichever is next."""
    try:
        t = dt.datetime.strptime(text, "%H:%M")
    except ValueError:
        raise argparse.ArgumentTypeError("give a 24-hour time, such as 08:00") from None
    now = dt.datetime.now()
    end = now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
    return (end if end > now else end + dt.timedelta(days=1)).timestamp()


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="mcp-nightcheck",
        description="Before you leave an AI agent running, see which of its MCP sign-ins will end too soon.",
        epilog="Exit code: 0 nothing will stop, 1 something will, 2 the check couldn't run.")
    p.add_argument("files", nargs="*", type=Path, help="settings files to read (default: the known ones for each app)")
    when = p.add_mutually_exclusive_group()
    when.add_argument("--hours", type=hours, default=None, metavar="N", help="how long the run lasts (default: 10)")
    when.add_argument("--until", type=until, metavar="HH:MM", help="when the run ends, in 24-hour time")
    p.add_argument("--app", action="append", metavar="NAME", help='only this app, such as "Claude Code" (repeatable)')
    p.add_argument("--offline", action="store_true", help="don't contact any server")
    p.add_argument("--strict", action="store_true", help='exit with 1 for a "check" result too')
    p.add_argument("--quiet", action="store_true", help="hide the servers that are ok")
    p.add_argument("--json", action="store_true", help="print the results as JSON")
    p.add_argument("--timeout", type=float, default=10.0, metavar="S", help="seconds to wait for a server (default: 10)")
    p.add_argument("--version", action="version", version=f"mcp-nightcheck {__version__}")
    return p


def show(findings: List[Finding], local: int, now: float, end: float, quiet: bool) -> str:
    out = [f"mcp-nightcheck  from now until {clock(end, now)} ({span(end - now)})", ""]
    for f in findings:
        if quiet and f.result == OK:
            continue
        out.append(f"  {'[' + LABEL[f.result] + ']':<8} {plain(f.server.name)}  ({plain(f.server.app)})")
        out += textwrap.wrap(plain(f.reason), 74, initial_indent=" " * 11, subsequent_indent=" " * 11,
                             break_long_words=False, break_on_hyphens=False)
        for step in f.todo:
            out += textwrap.wrap(plain(step), 74, initial_indent=" " * 11 + "> ", subsequent_indent=" " * 13,
                                 break_long_words=False, break_on_hyphens=False)
    if out[-1]:
        out.append("")
    count = {k: sum(f.result == k for f in findings) for k in ORDER}
    out.append(f"{count[STOPS]} will stop, {count[CHECK]} to check, {count[OK]} ok"
               + (f"   ({local} local server{'s' if local != 1 else ''} not checked)" if local else ""))
    return "\n".join(out)


def as_json(findings: List[Finding], local: int, now: float, end: float, problems: List[str]) -> str:
    def iso(ts: Optional[float]) -> Optional[str]:
        return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat(timespec="seconds") if ts else None

    return json.dumps({
        "from": iso(now), "until": iso(end), "local_servers_not_checked": local, "unreadable_files": problems,
        "servers": [{
            "name": f.server.name, "app": f.server.app, "url": bare_url(f.server.url), "settings": f.server.source,
            "result": f.result, "reason": f.reason, "todo": f.todo, "ends_at": iso(f.ends_at),
        } for f in findings],
    }, indent=2, ensure_ascii=False)


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles may not be UTF-8
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = parser().parse_args(argv)
    now = time.time()
    end = args.until or now + (args.hours or 10) * 3600
    for f in args.files:
        if not f.is_file():
            print(f"mcp-nightcheck: no such file: {f}", file=sys.stderr)
            return 2
    env = dict(os.environ)
    servers, local, problems = discover(env, Path.cwd(), args.files or None)
    if args.app:
        wanted = {a.lower() for a in args.app}
        servers = [s for s in servers if s.app.lower() in wanted]
    for text in problems:
        print(f"mcp-nightcheck: {plain(text)}", file=sys.stderr)
    if problems and not servers:
        return 2

    seen = {}

    def ask(url: str):
        if url not in seen:
            seen[url] = probe(url, args.timeout)
        return seen[url]

    with ThreadPoolExecutor(8) as pool:
        findings = list(pool.map(
            lambda s: judge(s, now, end, env, PLATFORM, None if args.offline else ask), servers))
    findings.sort(key=lambda f: ORDER[f.result])

    if args.json:
        print(as_json(findings, local, now, end, problems))
    elif not servers:
        print("No remote MCP servers found"
              + (f" ({local} local ones need no sign-in check)." if local else ". Pass a settings file to check it."))
    else:
        print(show(findings, local, now, end, args.quiet))
    results = {f.result for f in findings}
    if problems:
        return 1 if STOPS in results else 2
    return 1 if STOPS in results or (args.strict and CHECK in results) else 0
