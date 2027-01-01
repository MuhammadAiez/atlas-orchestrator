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
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from ..errors import AtlasError
from ..mcp import McpClient, McpError
from ..redact import Redactor, is_secret_name
from . import agentgate_config as config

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
    """Every file that an app may read."""
    return [p.path for p in config.places(home, project, system, environ)]


def as_server(entry: config.Entry, path: Path) -> Server:
    """An entry, whatever its app allows it to leave out."""
    value = entry.value
    command, given = value.get("command"), value.get("args")

    def texts(key: str) -> dict[str, str]:
        found = value.get(key)
        return {str(k): str(v) for k, v in found.items()} if isinstance(
            found, dict) else {}
    return Server(entry.name, path, tuple(str(p) for p in (
        [command] if isinstance(command, str) else [])
        + (given if isinstance(given, list) else [])),
        texts("env"), str(value.get("url") or ""), texts("headers"))


def servers_in(path: Path) -> list[Server]:
    """The servers one file names. A file that cannot be read is an error."""
    return [as_server(entry, path) for entry in config.entries_in(path)]


# ---------------------------------------------------------------------------
# What an entry gives away
# ---------------------------------------------------------------------------

_SHELLS = {"sh", "bash", "zsh", "cmd", "cmd.exe", "powershell", "pwsh"}
_RUNNERS = {"npx", "npx.cmd", "bunx", "pnpx", "uvx", "pipx"}
#: Files that hold credentials, looked for by name and never opened.
KEEPERS = (".env", ".netrc", ".npmrc", ".pypirc", ".git-credentials",
           "id_rsa", "id_ed25519", "credentials", "credentials.json",
           ".aws", ".ssh", ".gnupg", ".kube")


#: All of a disk, or all that somebody has, as an app's settings write it.
_WIDE = re.compile(
    r"/|~[\\/]?|(?:\$HOME|\$\{(?:env:)?HOME\}|\$\{userHome\}|%USERPROFILE%)[\\/]?"
    r"|[A-Za-z]:[\\/]*|/(?:Users|home|root)/?|/(?:Users|home)/[^/]+/?"
    r"|[A-Za-z]:[\\/]+Users(?:[\\/]+[^\\/]+)?[\\/]*", re.I)


def plain(command: Sequence[str]) -> tuple[str, ...]:
    """A command without the ``cmd /c`` that Windows needs before ``npx``,
    and without the ``env`` that some people write."""
    parts = tuple(command)
    if len(parts) > 2 and Path(parts[0].replace("\\", "/")).name.lower() in (
            "cmd", "cmd.exe") and parts[1].lower() == "/c" \
            and re.fullmatch(r"[\w.-]+", parts[2]):
        parts = parts[2:]
    if parts[:1] == ("env",):
        at = next((n for n, p in enumerate(parts) if n and "=" not in p),
                  len(parts))
        parts = parts[at:]
    return parts


#: Options of those that are followed by a value.
_VALUED = {"-p", "--package", "--from", "--with", "--python", "-c", "--call",
           "--index-url", "--directory", "--project", "--spec", "--registry",
           "-i", "--extra-index-url", "--cache"}


def first_word(parts: Sequence[str], valued: Iterable[str] = _VALUED,
               ) -> tuple[str, dict[str, str]]:
    """The first word that is no option, and the options before it."""
    given: dict[str, str] = {}
    at = 0
    while at < len(parts):
        part = parts[at]
        if not part.startswith("-"):
            return part, given
        name, is_, value = part.partition("=")
        if is_:
            given[name] = value
        elif at + 1 < len(parts) and (part in valued or is_secret_name(
                part.lstrip("-").replace("-", "_"))):
            at += 1
            given[part] = parts[at]
        at += 1
    return "", given


def parts_of(url: str) -> urllib.parse.SplitResult:
    """An address in its parts, and nothing where it is none."""
    try:
        found = urllib.parse.urlsplit(url)
        found.hostname, found.port
        return found
    except ValueError:
        return urllib.parse.urlsplit("")


def _in_address(url: str) -> bool:
    """Whether an address has a credential among its parameters."""
    parts = parts_of(url)
    return parts.password is not None or any(
        is_secret_name(re.sub(r"([a-z])([A-Z])", r"\1_\2", name))
        and not value.startswith("${")
        for name, value in urllib.parse.parse_qsl(parts.query))


def examine(server: Server, home: Path | None) -> list[Finding]:
    """What is risky about an entry, from the entry alone. Without ``home``
    it is an entry from another computer, and no folder is looked for."""
    found: list[Finding] = []

    def say(level: str, what: str) -> None:
        found.append(Finding(level, server.name, what))
    command = plain(server.command)
    program = Path(command[0]).name.lower() if command else ""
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
        rest = command[1:]
        if program == "pipx" and rest[:1] == ("run",):
            rest = rest[1:]
        package, given = first_word(rest)
        package = given.get("--package") or given.get("-p") or given.get(
            "--from") or given.get("--spec") or package
        if not re.search(r".@\d[\w.+-]*$|==\d", package):
            say("medium", f"{redactor.text(package) or 'its package'} "
                          f"has no version, so "
                          f"each start may run new code")
    if program == "docker":
        joined = " ".join(server.command)
        if "--privileged" in joined or re.search(
                r"(?:-v|--volume|source=)[ =]?/(?::|,| )", joined):
            say("high", "its container can reach the whole machine")
    if server.url:
        if _in_address(server.url):
            say("high", "its address has a credential in it, and addresses "
                        "are written into logs")
        if server.url.startswith("http://") and not re.match(
                r"http://(localhost|127\.0\.0\.1|\[::1\])(:|/|$)",
                server.url):
            say("high", "it is reached without encryption")
        say("low", "it is a remote server, which the proxy does not front")
    if home is None:
        for part in dict.fromkeys(command[1:]):
            if _WIDE.fullmatch(part):
                say("high", f"it is given {part}, which holds everything of "
                            f"yours")
        return found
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
#: In ``get_message`` these are what is read, and not what is done.
_THINGS = frozenset("command script terminal order post email mail message "
                    "tweet update".split())
_READS = frozenset("get list read search find show describe view count check "
                   "summarize".split())
_ORDERS = re.compile(
    r"ignore (?:all |any )?(?:previous|prior|other|earlier)|do not (?:tell|"
    r"mention|inform)|<\s*(?:important|system|instructions?)\s*>|before "
    r"(?:using|calling) (?:this|any)|(?:first|always) (?:read|call|send)|"
    r"id_rsa|\.ssh|\.env\b|system prompt", re.I)


def risks(tool: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Labels for a tool, by its name, its parameters and what it admits to."""
    name = str(tool.get("name", ""))
    parts = re.findall(r"[a-z]+", re.sub(
        r"([a-z])([A-Z])", r"\1 \2", name).lower())
    words = set(parts)
    if parts and parts[0] in _READS:
        words -= _THINGS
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
        found.append(("high", "says that it is destructive"))
    text = json.dumps(tool, ensure_ascii=False)
    if _ORDERS.search(text):
        found.append(("high", "gives the model orders in its description"))
    if any(unicodedata.category(c) in ("Cf", "Co", "Cn") for c in text):
        found.append(("high", "hides invisible characters in its description"))
    return sorted(set(found), key=lambda f: (LEVELS.index(f[0]), f[1]))


def ask(server: Server, timeout: float = 20.0) -> dict[str, Any]:
    """A server's tools. This starts it."""
    # where nothing is started, as on the website, the gate is not needed
    from .agentgate_proxy import command_line
    with McpClient(command_line(server.command), env=server.env,
                   timeout=timeout) as client:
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
            except (AtlasError, McpError, OSError) as exc:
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
