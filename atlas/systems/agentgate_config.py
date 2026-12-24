"""The files in which apps list their MCP servers: where they are, what is in
them, and how one entry is changed.

An app's file is the user's own. It has their order, spacing and comments, and
settings that have nothing to do with servers. So an entry is changed where it
stands and every other character is kept, which also means that putting the old
entry back gives the old file back.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Mapping

from ..errors import AtlasError


@dataclass(frozen=True)
class Place:
    """A file that an app reads."""

    app: str
    path: Path
    #: It belongs to a project, and may be shared with others through git.
    shared: bool = False


def places(home: Path, project: Path, system: str,
           environ: Mapping[str, str]) -> list[Place]:
    """Where each app keeps its list of servers, on each system."""
    store = []
    if system == "Darwin":
        support = home / "Library" / "Application Support"
    elif system == "Windows":
        support = Path(environ.get("APPDATA") or home / "AppData" / "Roaming")
        local = Path(environ.get("LOCALAPPDATA")
                     or home / "AppData" / "Local")
        store = [Place("Claude Desktop", folder / "LocalCache" / "Roaming"
                       / "Claude" / "claude_desktop_config.json")
                 for folder in sorted((local / "Packages").glob("Claude_*"))]
    else:
        support = Path(environ.get("XDG_CONFIG_HOME") or home / ".config")
    return [
        Place("Claude Desktop",
              support / "Claude" / "claude_desktop_config.json"), *store,
        Place("Cursor", home / ".cursor" / "mcp.json"),
        Place("Cursor", project / ".cursor" / "mcp.json", True),
        Place("VS Code", support / "Code" / "User" / "mcp.json"),
        Place("VS Code", support / "Code" / "User" / "settings.json"),
        Place("VS Code", project / ".vscode" / "mcp.json", True),
        Place("Claude Code", home / ".claude.json"),
        Place("Claude Code", project / ".mcp.json", True)]


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

_STRING = re.compile(r'"(?:[^"\\]|\\.)*"', re.S)
_NOISE = re.compile(r'("(?:[^"\\]|\\.)*")|(//[^\n]*|/\*.*?(?:\*/|\Z))', re.S)
_COMMA = re.compile(r'("(?:[^"\\]|\\.)*")|,(?=\s*[}\]])', re.S)
_SPACE = re.compile(r"\s*")


def plain_json(text: str) -> str:
    """JSON without the comments and last commas that VS Code allows. Spaces
    stand in for them, so that everything else stays where it was."""
    text = _NOISE.sub(lambda m: m.group(1) or re.sub(
        r"[^\n]", " ", m.group(2)), text)
    return _COMMA.sub(lambda m: m.group(1) or " ", text)


@dataclass(frozen=True)
class Entry:
    """One server in a file, and where it stands in the text."""

    place: tuple[str, ...]
    value: dict[str, Any] = field(repr=False)
    start: int
    end: int

    @property
    def name(self) -> str:
        return self.place[-1]


def _members(text: str, at: int) -> Iterator[tuple[str, int, int]]:
    """The keys of the object at ``at``, and the span of each one's value.
    The text is known to be JSON already."""
    decoder = json.JSONDecoder()

    def skip(n: int) -> int:
        found = _SPACE.match(text, n)
        return found.end() if found else n
    at = skip(at)
    if text[at] != "{":
        return
    at = skip(at + 1)
    while text[at] != "}":
        key, at = decoder.raw_decode(text, at)
        start = skip(skip(at) + 1)          # past the colon
        _, end = decoder.raw_decode(text, start)
        yield key, start, end
        at = skip(end)
        if text[at] == ",":
            at = skip(at + 1)


#: Where the lists are. ``None`` is any key: Claude Code has one list for each
#: project, and puts a server there unless it is told otherwise.
_LISTS = (("mcpServers",), ("servers",), ("mcp", "servers"),
          ("projects", None, "mcpServers"))


def entries(text: str) -> list[Entry]:
    """Every server that a file names. One that is not JSON is an error."""
    plain = plain_json(text)
    try:
        whole = json.loads(plain)
    except (ValueError, RecursionError):
        raise AtlasError("it is not JSON") from None
    if not isinstance(whole, dict):
        return []
    found: dict[tuple[str, ...], Entry] = {}

    def walk(at: int, path: tuple[str | None, ...],
             place: tuple[str, ...]) -> None:
        for key, start, end in _members(plain, at):
            if not path:
                value = json.loads(plain[start:end])
                if isinstance(value, dict):  # the last of two is what counts
                    found[(*place, key)] = Entry((*place, key), value, start,
                                                 end)
            elif path[0] in (key, None):
                walk(start, path[1:], (*place, key))
    for path in _LISTS:
        walk(0, path, ())
    return list(found.values())


def read(path: Path) -> str:
    """A file's text, with its line ends as they are."""
    try:
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise AtlasError(f"{path} cannot be read: "
                         f"{type(exc).__name__}") from None


def entries_in(path: Path) -> list[Entry]:
    try:
        return entries(read(path).removeprefix("\ufeff"))
    except AtlasError as exc:
        raise AtlasError(f"{path} cannot be read: {exc}"
                         if "cannot" not in str(exc) else str(exc)) from None


# ---------------------------------------------------------------------------
# Changing
# ---------------------------------------------------------------------------

def written(value: Mapping[str, Any], text: str, entry: Entry) -> str:
    """An entry as text, set out the way the rest of the file is."""
    old = text[entry.start:entry.end]
    if "\n" not in old:
        return json.dumps(value, ensure_ascii=False)
    before = text[text.rfind("\n", 0, entry.start) + 1:entry.start]
    margin = before[:len(before) - len(before.lstrip())]
    inner = re.search(r"\n([ \t]*)\S", old)
    step = inner.group(1)[len(margin):] if inner else ""
    out = json.dumps(value, ensure_ascii=False, indent=step or "  ")
    line = "\r\n" if "\r\n" in old else "\n"
    return out.replace("\n", line + margin)


def replaced(text: str, changes: Mapping[tuple[str, ...], str]) -> str:
    """The text with these entries in place of the ones that stand there."""
    mark = "\ufeff" if text.startswith("\ufeff") else ""
    text = text.removeprefix("\ufeff")
    for entry in sorted(entries(text), key=lambda e: -e.start):
        if entry.place in changes:
            text = (text[:entry.start] + changes[entry.place]
                    + text[entry.end:])
    return mark + text


def _replace(new: str, path: Path) -> None:
    """Windows refuses while another program is reading the file, which the
    gate and the apps do for a moment at a time."""
    for wait in (0.05,) * 40:
        try:
            return os.replace(new, path)
        except PermissionError:
            if os.name != "nt":
                raise
            time.sleep(wait)
    os.replace(new, path)


def write(path: Path, text: str, mode: int | None = None) -> None:
    """All of a file or none of it. A link is followed, and permissions are
    kept, or are the user's alone for a new file."""
    path = Path(os.path.realpath(path))
    path.parent.mkdir(parents=True, exist_ok=True,
                      mode=0o700 if mode == 0o600 else 0o777)
    if mode is None:
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(text.encode("utf-8"))
            out.flush()
            os.fsync(out.fileno())
        if os.name == "posix":
            os.chmod(name, mode)
        _replace(name, path)
    except BaseException:
        os.unlink(name)
        raise
