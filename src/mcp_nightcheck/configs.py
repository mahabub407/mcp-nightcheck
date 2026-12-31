"""Find the remote MCP servers in the settings of the AI apps on this computer.

Read-only. Nothing in here changes a file.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

from .model import Server


class ConfigError(Exception):
    pass


def strip_jsonc(text: str) -> str:
    """Drop // and /* */ comments and trailing commas, leaving strings alone."""
    pattern = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', re.S)
    text = pattern.sub(lambda m: m[0] if m[0][0] == '"' else " ", text)
    commas = re.compile(r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])', re.S)
    return commas.sub(lambda m: m[0] if m[0][0] == '"' else "", text)


def read_settings(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"can't read {path}: {e}") from None
    if path.suffix.lower() == ".toml":
        try:
            import tomllib  # type: ignore[import-not-found]
        except ImportError:
            raise ConfigError(f"reading {path} needs Python 3.11 or newer") from None
        try:
            return tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"{path} is not valid TOML: {e}") from None
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        try:
            data = json.loads(strip_jsonc(text))
        except ValueError as e:
            raise ConfigError(f"{path} is not valid JSON: {e}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path} doesn't hold a JSON object")
    return data


def _home(env: Mapping[str, str]) -> Path:
    return Path(env.get("HOME") or env.get("USERPROFILE") or Path.home())


def known_paths(env: Mapping[str, str], cwd: Path, platform: str = sys.platform) -> List[Tuple[str, Path]]:
    home = _home(env)
    if platform == "darwin":
        support = home / "Library/Application Support"
        claude, code, zed = support / "Claude", support / "Code/User", home / ".config/zed"
    elif platform == "win32":
        appdata = Path(env.get("APPDATA") or home / "AppData/Roaming")
        claude, code, zed = appdata / "Claude", appdata / "Code/User", appdata / "Zed"
    else:
        dot = Path(env.get("XDG_CONFIG_HOME") or home / ".config")
        claude, code, zed = dot / "Claude", dot / "Code/User", dot / "zed"
    claude_dir = env.get("CLAUDE_CONFIG_DIR")
    return [
        ("Claude Code", (Path(claude_dir) if claude_dir else home) / ".claude.json"),
        ("Claude Code", cwd / ".mcp.json"),
        ("Claude Desktop", claude / "claude_desktop_config.json"),
        ("Codex", Path(env.get("CODEX_HOME") or home / ".codex") / "config.toml"),
        ("Codex", cwd / ".codex/config.toml"),
        ("Cursor", home / ".cursor/mcp.json"),
        ("Cursor", cwd / ".cursor/mcp.json"),
        ("VS Code", code / "mcp.json"),
        ("VS Code", cwd / ".vscode/mcp.json"),
        ("Cline", code / "globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json"),
        ("Gemini CLI", home / ".gemini/settings.json"),
        ("Gemini CLI", cwd / ".gemini/settings.json"),
        ("Windsurf", home / ".codeium/windsurf/mcp_config.json"),
        ("Kiro", home / ".kiro/settings/mcp.json"),
        ("Kiro", cwd / ".kiro/settings/mcp.json"),
        ("Zed", zed / "settings.json"),
        ("Zed", cwd / ".zed/settings.json"),
    ]


def guess_app(path: Path) -> str:
    parts = path.as_posix().lower()
    for hint, app in (
        (".claude.json", "Claude Code"), ("claude_desktop_config", "Claude Desktop"), (".codex/", "Codex"),
        (".cursor/", "Cursor"), (".vscode/", "VS Code"),
        ("cline_mcp_settings", "Cline"),  # before VS Code: Cline's file sits in VS Code's folder
        ("code/user/", "VS Code"), (".gemini/", "Gemini CLI"), ("windsurf/", "Windsurf"), (".kiro/", "Kiro"),
        ("/zed/", "Zed"), ("/.zed/", "Zed"), (".mcp.json", "Claude Code"),
    ):
        if hint in parts:
            return app
    return "Codex" if path.suffix.lower() == ".toml" else "other"


def _tables(data: dict) -> Iterable[dict]:
    for key in ("mcpServers", "mcp_servers", "servers", "context_servers"):
        if isinstance(data.get(key), dict):
            yield data[key]
    nested = data.get("mcp")
    if isinstance(nested, dict) and isinstance(nested.get("servers"), dict):
        yield nested["servers"]
    projects = data.get("projects")  # Claude Code keeps per-folder servers here
    if isinstance(projects, dict):
        for project in projects.values():
            if isinstance(project, dict) and isinstance(project.get("mcpServers"), dict):
                yield project["mcpServers"]


_VAR = re.compile(r"\$\{(?:env:)?([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}|\$\{(input:[^}]+)\}")


def fill_in(text: str, env: Mapping[str, str], missing: List[str]) -> str:
    """Fill in ${VAR}, ${env:VAR} and ${VAR:-default}. Unset ones are noted in `missing`."""

    def one(m):
        name = m[1] or m[3]
        if m[1] and env.get(m[1]) is not None:
            return env[m[1]]
        if m[2] is not None:
            return m[2]
        if name not in missing:
            missing.append(name)
        return m[0]

    return _VAR.sub(one, text)


def _bridge(raw: dict) -> Optional[Tuple[str, Dict[str, str], str]]:
    """The address, headers and --resource when the entry starts mcp-remote."""
    command, args = raw.get("command"), raw.get("args") or []
    if isinstance(command, list):
        command, args = (command[0] if command else ""), [*command[1:], *args]
    if not isinstance(command, str) or not isinstance(args, list):
        return None
    words = [command, *[str(a) for a in args]]
    at = next((i for i, w in enumerate(words)
               if re.fullmatch(r"mcp-remote(@[^/\s]+)?", re.split(r"[\\/]", w)[-1])), None)
    if at is None:
        return None
    rest = words[at + 1:]
    url = next((w for w in rest if re.match(r"https?://|\$\{", w)), "")
    headers, resource = {}, ""
    for i, w in enumerate(rest[:-1]):
        if w == "--header" and ":" in rest[i + 1]:
            key, value = rest[i + 1].split(":", 1)
            headers[key.strip()] = value.strip()
        elif w == "--resource":
            resource = rest[i + 1]
    return (url, headers, resource) if url else None


def servers_in(app: str, data: dict, env: Mapping[str, str], source: str = "") -> Tuple[List[Server], int]:
    """The remote servers in one settings file, and how many local ones were left out."""
    found, local = [], 0
    for table in _tables(data):
        for name, raw in table.items():
            if not isinstance(raw, dict) or raw.get("disabled") is True or raw.get("enabled") is False:
                continue
            missing: List[str] = []
            url = next((raw[k] for k in ("url", "httpUrl", "serverUrl") if isinstance(raw.get(k), str)), "")
            headers: Dict[str, str] = {}
            resource, via, values = "", False, env
            if url:
                for key in ("headers", "http_headers"):
                    if isinstance(raw.get(key), dict):
                        headers.update({str(k): str(v) for k, v in raw[key].items()})
                by_env = dict(raw.get("env_http_headers") or {})
                if raw.get("bearer_token_env_var"):
                    by_env["Authorization"] = raw["bearer_token_env_var"]
                for key, var in by_env.items():
                    prefix = "Bearer " if key == "Authorization" and raw.get("bearer_token_env_var") == var else ""
                    headers[str(key)] = f"{prefix}${{{var}}}"
            else:
                bridged = _bridge(raw)
                if bridged is None:
                    local += 1
                    continue
                url, headers, resource = bridged
                via = True
                if isinstance(raw.get("env"), dict):
                    values = {**env, **{str(k): fill_in(str(v), env, []) for k, v in raw["env"].items()}}
            found.append(Server(
                app=app, name=str(name), url=fill_in(url, values, missing),
                headers={k: fill_in(v, values, missing) for k, v in headers.items()},
                bridge=via, bridge_resource=resource, helper=bool(raw.get("headersHelper")),
                missing=missing, source=source,
            ))
    return found, local


def discover(env: Mapping[str, str], cwd: Path, files: Optional[List[Path]] = None,
             platform: str = sys.platform) -> Tuple[List[Server], int, List[str]]:
    """All remote servers, the number of local ones, and any files that couldn't be read."""
    if files:
        paths = [(guess_app(p.resolve()), p) for p in files]
    else:
        paths = [(app, p) for app, p in known_paths(env, cwd, platform) if p.is_file()]
    servers: List[Server] = []
    local, problems, seen_files, seen = 0, [], set(), set()
    for app, path in paths:
        real = path.resolve()
        if real in seen_files:
            continue
        seen_files.add(real)
        try:
            found, skipped = servers_in(app, read_settings(path), env, str(path))
        except ConfigError as e:
            problems.append(str(e))
            continue
        local += skipped
        for s in found:
            key = (s.app, s.name, s.url)
            if key not in seen:
                seen.add(key)
                servers.append(s)
    return servers, local, problems
