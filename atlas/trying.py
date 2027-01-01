"""``atlas try``: each of the tools at work on made-up data, with one command.

    atlas try              all of them, shortly
    atlas try jobcheck     one of them, and what to type next

It writes the made-up data to a new folder, ``atlas-try``, runs the real commands
there, and shows what they were. Nothing is sent anywhere, and no file outside of
that folder is read or changed.
"""
from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from .errors import AtlasError

SITE = "https://muhammadaiez.github.io/atlas-orchestrator/"
#: So many lines of each are shown if all are.
SHORT = 12


def _shop(folder: Path) -> None:
    """A small database, with two customers and 5,000 orders."""
    path = folder / "shop.db"
    path.unlink(missing_ok=True)
    with contextlib.closing(sqlite3.connect(path)) as line:
        line.executescript(
            "CREATE TABLE customers(id INTEGER PRIMARY KEY, name TEXT, "
            "email TEXT, city TEXT);"
            "CREATE TABLE orders(id INTEGER PRIMARY KEY, customer INTEGER, "
            "total REAL);"
            "INSERT INTO customers VALUES (1, 'Ada Park', "
            "'ada@mail.example', 'Oslo'), (2, 'Bo Lind', 'bo@mail.example', "
            "'Lahore');"
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n "
            "WHERE i < 5000) INSERT INTO orders SELECT i, i % 2 + 1, 10 "
            "FROM n;")


def _apps(folder: Path) -> None:
    """The settings of somebody's AI app, with three helpers in it."""
    path = folder / "home" / ".cursor" / "mcp.json"
    papers = folder / "home" / "Documents"
    for one in (path.parent, papers, folder / "project"):
        one.mkdir(parents=True, exist_ok=True)
    (papers / ".env").write_text("made up\n", encoding="utf-8")
    path.write_text(json.dumps({"mcpServers": {
        "files": {"command": "npx", "args": [
            "-y", "@modelcontextprotocol/server-filesystem",
            str(papers.resolve())]},
        "web": {"command": "uvx", "args": ["mcp-server-fetch"]},
        "weather": {"url": "http://weather.example/mcp"}}}, indent=2),
        encoding="utf-8")


@dataclass(frozen=True)
class Tool:
    """A tool, the question it answers, and how it is shown."""

    name: str
    question: str
    #: The commands to run, after its name. The first of them may write what
    #: the others need.
    runs: tuple[tuple[str, ...], ...]
    then: str                               # what to type with something real
    prepare: Callable[[Path], None] | None = None
    page: str = ""                          # where it runs in a browser
    quiet: int = 0                          # so many first runs are not shown


TOOLS = (
    Tool("jobcheck", "Is this job real?",
         (("sample", "posts"), ("check", "posts/message.txt")),
         "jobcheck check", page="is-this-job-real.html", quiet=1),
    Tool("luckcheck", "Was a trading idea skill, or luck?",
         (("sample", "prices"), ("check", "prices/harbour.csv", "--hold",
                                 "price > average(200)")),
         'luckcheck check YOUR.csv --hold "price > average(200)"',
         page="was-it-luck.html", quiet=1),
    Tool("recollect", "What did I once tell ChatGPT, Claude or DeepSeek?",
         (("sample", "chats"),
          ("--folder", "memory", "import", "--keep",
           "chats/chatgpt-export.zip", "chats/claude-export.zip",
           "chats/deepseek-export.zip"),
          ("--folder", "memory", "find", "red cabin")),
         "recollect import YOUR-EXPORT.zip", quiet=2),
    Tool("wellcheck", "Is somebody who lives alone all right?",
         (("sample", "home"), ("check", "home", "--door", "front_door")),
         "wellcheck setup", quiet=1),
    Tool("critpath", "When will this project really be done?",
         (("sample", "plan"),
          ("forecast", "plan/plan.xml", "--history", "plan/finished-1.xml",
           "--history", "plan/finished-2.xml")),
         "critpath forecast YOUR-PLAN.xml", quiet=1),
    Tool("orchestra", "Can my old phones help my computer?",
         (("sample", "."),
          ("plan", "photos", "make the holiday photos smaller for email"),
          ("plan", "photos", "shrink the garden photos and delete the "
                             "originals")),
         "orchestra shrink YOUR-PHOTOS/", quiet=1),
    Tool("agentgate", "What may my AI apps do?",
         (("scan", "--home", "home", "--project", "project"),),
         "agentgate status", prepare=_apps, page="what-can-my-ai-do.html"),
    Tool("sqlguard", "What may an AI ask my database?",
         (("query", "shop.db", "SELECT name, email, city FROM customers"),
          ("check", "shop.db", "DROP TABLE orders")),
         "sqlguard tables YOUR.db", prepare=_shop))


def welcome(version: str) -> str:
    """What ``atlas`` says if it is asked nothing."""
    wide = max(len(t.name) for t in TOOLS) + 3
    return "\n".join([
        f"Atlas {version}: eight free tools, and the library behind them.", "",
        *(f"  {t.name:<{wide}}{t.question}" for t in TOOLS), "",
        "See one at work, on made-up data:   atlas try jobcheck",
        "See all of them:                    atlas try",
        "With nothing to install, two run in your browser:",
        *(f"  {SITE}{t.page}" for t in TOOLS if t.page), "",
        "For programmers: atlas --help"])


@contextlib.contextmanager
def _inside(folder: Path) -> Iterator[None]:
    """In this folder, and with sqlguard's log there as well."""
    before, log = Path.cwd(), os.environ.get("SQLGUARD_LOG")
    os.chdir(folder)
    os.environ["SQLGUARD_LOG"] = "queries.jsonl"
    try:
        yield
    finally:
        os.chdir(before)
        if log is None:
            del os.environ["SQLGUARD_LOG"]
        else:
            os.environ["SQLGUARD_LOG"] = log


def shown(words: tuple[str, ...]) -> str:
    """A command as one types it, in any terminal."""
    return " ".join(f'"{w}"' if set(w) & set(" <>()") else w for w in words)


def run(tool: Tool, folder: Path) -> list[tuple[str, str]]:
    """Each command, and what it printed."""
    folder.mkdir(parents=True, exist_ok=True)
    main = importlib.import_module(f"atlas.systems.{tool.name}")
    # agentgate's main is a class of its own; its command is ``app``
    start = getattr(main, "app", None) or main.main
    if tool.prepare:
        tool.prepare(folder)
    out = []
    with _inside(folder):
        for words in tool.runs:
            said = io.StringIO()
            with contextlib.redirect_stdout(said), \
                    contextlib.redirect_stderr(said):
                try:
                    start(list(words))
                except SystemExit as exc:   # argparse, or a fault
                    if exc.code not in (0, 1, None):
                        raise AtlasError(f"{tool.name} {shown(words)}: "
                                         f"{said.getvalue()}") from None
            out.append((f"{tool.name} {shown(words)}",
                        said.getvalue().strip("\n")))
    return out[tool.quiet:]


def show(name: str | None, where: Path) -> Iterator[str]:
    """One tool, or all of them, line by line."""
    if name and name not in {t.name for t in TOOLS}:
        raise AtlasError(f"there is no tool called {name}. There are "
                         f"{', '.join(t.name for t in TOOLS)}")
    for tool in TOOLS:
        if name not in (None, tool.name):
            continue
        yield f"{tool.question}\n"
        for command, said in run(tool, where / tool.name):
            lines = said.split("\n")
            rest = len(lines) - SHORT if name is None else 0
            yield f"  $ {command}\n"
            yield from (f"  {row}".rstrip() for row in (
                lines[:SHORT] if rest > 1 else lines))
            if rest > 1:
                yield f"  ... and {rest} more lines: atlas try {tool.name}"
            yield ""
        if name:
            yield f"The made-up files are in {where / tool.name}."
            yield f"Now with something real:  {tool.then}"
            if tool.page:
                yield f"Or in your browser:       {SITE}{tool.page}"
            yield f"The guide:                {SITE}{tool.name}.html"
        else:
            yield "-" * 72
    if not name:
        yield f"All of it is made up, and is in {where}. More about each: {SITE}"
