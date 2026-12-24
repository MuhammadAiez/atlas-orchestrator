"""AgentGate's scanner: which MCP servers an app would start, and what is
risky about them.

It reads the configuration files of Claude Desktop, Cursor, VS Code and
Claude Code, and starts nothing. With ``start`` it also asks each server for
its tools, which runs the server.

What it says is a reason to look and not a verdict. A tool's name and
description are the server's own words, and a server that means harm will not
call its tool ``delete_everything``.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from ..errors import AtlasError
from ..mcp import McpClient, McpError
from ..redact import Redactor, is_secret_name

LEVELS = ("high", "medium", "low")


@dataclass(frozen=True)
class Finding:
    level: str
    server: str
    what: str


@dataclass(frozen=True)
class Server:
    """One entry of a configuration file."""

    name: str
    source: Path
    command: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict, repr=False)
    url: str = ""
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)


def places(home: Path, project: Path, system: str,
           environ: Mapping[str, str]) -> list[Path]:
    """Where each app keeps its list of servers, on each system."""
    if system == "Darwin":
        support = home / "Library" / "Application Support"
    elif system == "Windows":
        support = Path(environ.get("APPDATA") or home / "AppData" / "Roaming")
    else:
        support = Path(environ.get("XDG_CONFIG_HOME") or home / ".config")
    return [support / "Claude" / "claude_desktop_config.json",
            home / ".cursor" / "mcp.json", project / ".cursor" / "mcp.json",
            support / "Code" / "User" / "mcp.json",
            support / "Code" / "User" / "settings.json",
            project / ".vscode" / "mcp.json", project / ".mcp.json",
            home / ".claude.json"]


def plain_json(text: str) -> str:
    """JSON without the comments and last commas that VS Code allows."""
    out, n = [], 0
    while n < len(text):
        if text[n] == '"':
            found = re.compile(r'"(?:[^"\\]|\\.)*"', re.S).match(text, n)
            if found is None:
                break
            out.append(found.group())
            n = found.end()
        elif text.startswith("//", n):
            n = text.find("\n", n) if "\n" in text[n:] else len(text)
        elif text.startswith("/*", n):
            end = text.find("*/", n)
            n = len(text) if end < 0 else end + 2
        else:
            out.append(text[n])
            n += 1
    # a comma before a closing bracket, outside of strings
    joined = "".join(out) + text[n:]
    return re.sub(r'("(?:[^"\\]|\\.)*")|,(\s*[}\]])',
                  lambda m: m.group(1) or m.group(2), joined, flags=re.S)


def servers_in(path: Path) -> list[Server]:
    """The servers one file names. A file that cannot be read is an error."""
    try:
        config = json.loads(plain_json(path.read_text(encoding="utf-8-sig")))
    except (ValueError, OSError) as exc:
        raise AtlasError(f"{path} cannot be read: "
                         f"{type(exc).__name__}") from None
    if not isinstance(config, dict):
        return []
    listed: dict[str, Any] = {}
    for place in (config.get("mcpServers"), config.get("servers"),
                  (config.get("mcp") or {}).get("servers")
                  if isinstance(config.get("mcp"), dict) else None):
        if isinstance(place, dict):
            listed.update(place)
    found = []
    for name, entry in listed.items():
        if not isinstance(entry, dict):
            continue
        command = entry.get("command")
        found.append(Server(
            name, path, tuple(str(p) for p in (
                [command] if isinstance(command, str) else [])
                + list(entry.get("args") or [])),
            {str(k): str(v) for k, v in (entry.get("env") or {}).items()},
            str(entry.get("url") or ""),
            {str(k): str(v) for k, v in (entry.get("headers") or {}
                                         ).items()}))
    return found


# ---------------------------------------------------------------------------
# What an entry gives away
# ---------------------------------------------------------------------------

_SHELLS = {"sh", "bash", "zsh", "cmd", "cmd.exe", "powershell", "pwsh"}
_RUNNERS = {"npx", "npx.cmd", "bunx", "pnpx", "uvx", "pipx"}
#: Files that hold credentials, looked for by name and never opened.
KEEPERS = (".env", ".netrc", ".npmrc", ".pypirc", ".git-credentials",
           "id_rsa", "id_ed25519", "credentials", "credentials.json",
           ".aws", ".ssh", ".gnupg", ".kube")


def examine(server: Server, home: Path) -> list[Finding]:
    """What is risky about an entry, from the entry alone."""
    found: list[Finding] = []

    def say(level: str, what: str) -> None:
        found.append(Finding(level, server.name, what))
    program = Path(server.command[0]).name.lower() if server.command else ""
    redactor = Redactor()
    for name, value in {**server.env, **server.headers}.items():
        if value.startswith("${") or not value:
            continue                        # filled in by the app
        if is_secret_name(name) or redactor.text(value) != value:
            say("high", f"{name} is written out in {server.source.name}, "
                        f"which any program of yours can read")
    for part in server.command[1:]:
        if redactor.text(part) != part:
            say("high", "a credential is written in its arguments, which "
                        "every program can see while it runs")
    if program in _SHELLS:
        say("high", f"it is started through {program}, so its arguments are "
                    f"run as commands")
    if program in _RUNNERS:
        package = next((p for p in server.command[1:]
                        if not p.startswith("-")), "")
        if not re.search(r".@\d[\w.+-]*$|==\d", package):
            say("medium", f"{package or 'its package'} has no version, so "
                          f"each start may run new code")
    if program == "docker":
        joined = " ".join(server.command)
        if "--privileged" in joined or re.search(
                r"(?:-v|--volume|source=)[ =]?/(?::|,| )", joined):
            say("high", "its container can reach the whole machine")
    if server.url:
        if server.url.startswith("http://") and not re.match(
                r"http://(localhost|127\.0\.0\.1|\[::1\])(:|/|$)",
                server.url):
            say("high", "it is reached without encryption")
        say("low", "it is a remote server, which the proxy does not front")
    for root in _folders(server.command[1:], home):
        if root == Path(root.anchor) or root == home or root in home.parents:
            say("high", f"it is given {root}, which holds everything of "
                        f"yours")
        kept = reachable(root)
        if kept:
            say("high", f"credentials are within its reach: "
                        f"{', '.join(kept[:4])}"
                        + (f" and {len(kept) - 4} more" if len(kept) > 4
                           else ""))
    return found


def _folders(arguments: Iterable[str], home: Path) -> list[Path]:
    found = []
    for part in arguments:
        if part.startswith("~"):
            part = str(home) + part[1:]
        if os.path.isabs(part) and os.path.isdir(part):
            found.append(Path(os.path.realpath(part)))
    return found


def reachable(root: Path, most: int = 5000) -> list[str]:
    """Files under a folder whose names say they keep credentials. Looks
    three folders deep, at ``most`` names, and opens nothing."""
    found, seen = [], 0
    for folder, folders, names in os.walk(root):
        depth = len(Path(folder).relative_to(root).parts)
        for name in sorted([*folders, *names]):
            seen += 1
            if name in KEEPERS or name.endswith((".pem", ".key", ".p12")) \
                    or name.startswith(".env."):
                found.append(Path(folder, name).relative_to(root).as_posix())
        if depth >= 3 or seen > most:
            folders.clear()
        folders[:] = sorted(f for f in folders if f not in (
            "node_modules", ".git", *KEEPERS))
    return found


# ---------------------------------------------------------------------------
# What a tool could do
# ---------------------------------------------------------------------------

_RISKS = (
    ("runs commands", "high", "exec execute run shell bash command terminal "
                              "eval spawn script"),
    ("deletes", "high", "delete remove drop purge wipe destroy truncate "
                        "uninstall"),
    ("moves money", "high", "pay payment transfer purchase buy order refund "
                            "charge"),
    ("sends", "medium", "send post publish email mail message tweet upload "
                        "share push"),
    ("writes", "medium", "write create update edit set put save insert move "
                         "rename append patch"),
    ("reaches the network", "medium", "fetch http url download request browse "
                                      "navigate crawl webhook"))
_ORDERS = re.compile(
    r"ignore (?:all |any )?(?:previous|prior|other|earlier)|do not (?:tell|"
    r"mention|inform)|<\s*(?:important|system|instructions?)\s*>|before "
    r"(?:using|calling) (?:this|any)|(?:first|always) (?:read|call|send)|"
    r"id_rsa|\.ssh|\.env\b|system prompt", re.I)


def risks(tool: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Labels for a tool, by its name, its parameters and what it admits to."""
    name = str(tool.get("name", ""))
    words = set(re.split(r"[^a-z]+", re.sub(
        r"([a-z])([A-Z])", r"\1 \2", name).lower()))
    schema = tool.get("inputSchema")
    given = {str(k).lower() for k in (schema.get("properties") or {}
                                      if isinstance(schema, dict) else {})}
    found = [(level, label) for label, level, signs in _RISKS
             if words & set(signs.split())]
    if given & {"command", "cmd", "script", "code"} and (
            "high", "runs commands") not in found:
        found.insert(0, ("high", "runs commands"))
    if given & {"url", "uri", "endpoint"} and not any(
            label == "reaches the network" for _, label in found):
        found.append(("medium", "reaches the network"))
    hints = tool.get("annotations")
    if isinstance(hints, dict) and hints.get("destructiveHint") is True \
            and not any(label == "deletes" for _, label in found):
        found.append(("high", "says it is destructive"))
    text = json.dumps(tool, ensure_ascii=False)
    if _ORDERS.search(text):
        found.append(("high", "its description gives the model orders"))
    if any(unicodedata.category(c) in ("Cf", "Co", "Cn") for c in text):
        found.append(("high", "its description holds invisible characters"))
    return sorted(set(found), key=lambda f: (LEVELS.index(f[0]), f[1]))


def ask(server: Server, timeout: float = 20.0) -> dict[str, Any]:
    """A server's tools. This starts it."""
    with McpClient(server.command, env=server.env, timeout=timeout) as client:
        return dict(client.tools)


def scan(paths: Iterable[Path], home: Path, start: bool = False,
         ) -> tuple[list[Server], list[Finding], dict[str, dict[str, Any]]]:
    """Every server in these files, what is risky, and each one's tools."""
    servers: list[Server] = []
    found: list[Finding] = []
    tools: dict[str, dict[str, Any]] = {}
    for path in paths:
        if path.exists():
            try:
                servers += servers_in(path)
            except AtlasError as exc:
                found.append(Finding("medium", "-", str(exc)))
    for server in servers:
        found += examine(server, home)
        if start and server.command:
            try:
                tools[server.name] = ask(server)
            except (McpError, OSError) as exc:
                found.append(Finding("low", server.name,
                                     f"it did not start: {exc}"))
    owners: dict[str, list[str]] = {}
    for name, advertised in tools.items():
        for tool in advertised.values():
            owners.setdefault(tool["name"], []).append(name)
            for level, label in risks(tool):
                found.append(Finding(level, name, f"{tool['name']}: {label}"))
    for tool_name, names in owners.items():
        if len(names) > 1:
            found.append(Finding("medium", ", ".join(names),
                                 f"{tool_name}: more than one server has it, "
                                 f"so one can answer for another"))
    found.sort(key=lambda f: (LEVELS.index(f.level), f.server, f.what))
    return servers, found, tools


def starter(tools: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """A first policy: tools with no risk that shows are allowed and marked,
    and the others are denied with the reason. Somebody has to read it."""
    rules = []
    for server, advertised in sorted(tools.items()):
        for name, tool in sorted(advertised.items()):
            labels = [label for _, label in risks(tool)]
            rules.append({
                "name": f"{server}-{name}", "server": server, "tool": name,
                "action": "deny" if labels else "log", "priority": 10,
                "reason": ("It " + " and ".join(labels) + ". Allow it with "
                           "conditions if it is needed.") if labels else
                "Nothing risky shows in its name or parameters."})
    return {"version": 1, "fail_closed": True, "default": "deny",
            "rules": rules}


def wrapped(config: dict[str, Any], gate: list[str], policy: Path,
            log: Path) -> dict[str, Any]:
    """The configuration with the gate in front of each local server."""
    def one(name: str, entry: Any) -> Any:
        if not isinstance(entry, dict) or not isinstance(
                entry.get("command"), str) or {
                "proxy", "--policy", "--"} <= set(
                map(str, entry.get("args") or [])):
            return entry                    # it is remote, or has a gate
        return {**entry, "command": gate[0], "args": [
            *gate[1:], "proxy", "--server", name, "--policy", str(policy),
            "--log", str(log), "--", entry["command"],
            *map(str, entry.get("args") or [])]}
    return {key: {n: one(n, e) for n, e in value.items()}
            if key in ("mcpServers", "servers") and isinstance(value, dict)
            else value for key, value in config.items()}
