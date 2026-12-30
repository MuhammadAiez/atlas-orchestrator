"""sqlguard: read-only questions to a SQLite or PostgreSQL database, for an AI.

    sqlguard tables shop.db                   # what there is
    sqlguard check shop.db "SELECT ..."       # would this run, and if not why
    sqlguard query shop.db "SELECT ..."       # run it
    sqlguard setup shop.db                    # how to add it to an AI app
    sqlguard serve shop.db                    # what the app starts

A PostgreSQL database is an address, ``postgres://reader@db.example/shop``,
with its password in ``PGPASSWORD``, or ``env:NAME`` for a whole address that
stands in an environment variable.

A query has to pass four things before its first row is read:

1. **Its words.** One statement, which begins with SELECT, WITH or VALUES and
   holds no command that changes something. ``sqlguard_check`` reads them.
2. **What it calls.** PostgreSQL is asked about each function, and one that it
   does not promise to be without effect is refused.
3. **Its size.** The database plans the query, and one of whose steps would
   go through more than 100,000 rows is refused, with what would help.
4. **The database itself.** SQLite opens the file for reading and asks about
   every table; PostgreSQL runs it in a transaction that can only read.

Then it may take 15 seconds, over at most three tries, and gives back 200
rows. An answer is kept for 300 seconds. E-mail addresses, telephone numbers,
names and the like are replaced by marks such as ``[EMAIL_1]``, which can be
used in the next query. Every query is written to a log with its hash and its
shape, and without the values in it.

What it does not do: it cannot tell a sensible question from a foolish one,
and a table that nobody hid can be read. The best protection of a PostgreSQL
database is still a user that has been granted no more than it should read.
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import hashlib
import json
import os
import re
import shlex
import socket
import sqlite3
import sys
import textwrap
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Protocol, Sequence

from ..console import GONE, done, reader_left, use_utf8_stdout
from ..errors import AtlasError
from ..mcp import McpServer
from ..pii import Personal, column_kind
from ..redact import Redactor
from . import sqlguard_postgres as postgres
from .agentgate_audit import AuditLog
from .sqlguard_check import (POSTGRES, SQLITE, Checked, QueryRefused,
                             checked, read)

ROWS, LIMIT, SECONDS, TRIES, TTL = 200, 100_000, 15.0, 3, 300.0
#: The most text of one value, and of one answer, that a model is given.
CELL, ANSWER = 2_000, 60_000
MODULE = "atlas.systems.sqlguard"
NEVER = ("It only reads. Never send INSERT, UPDATE, DELETE, DROP, ALTER or "
         "any other statement that changes data or tables: they are forbidden "
         "and refused.")


class Passing(AtlasError):
    """A fault after which the same query may well work."""


@dataclass
class Answer:
    columns: list[str]
    rows: list[list[Any]]
    more: bool = False
    #: The kind of personal data in each column, or nothing.
    kinds: list[str] = field(default_factory=list)
    estimate: int = 0
    tables: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Plan:
    """What the database expects: the rows that its largest step goes
    through, and the table in it."""

    rows: int
    table: str
    tables: tuple[str, ...]
    #: For each column of the result, whether it is worked out from a column
    #: that holds personal data, where the database says so.
    worked_out: tuple[bool, ...] = ()


class Database(Protocol):
    dialect: str
    label: str

    def schema(self) -> dict[str, list[tuple[str, str]]]: ...

    def indexes(self, table: str) -> list[str]: ...

    def plan(self, query: Checked, seconds: float) -> Plan: ...

    def run(self, query: Checked, plan: Plan, most: int, seconds: float,
            ) -> Answer: ...

    def close(self) -> None: ...


def _hidden(table: str) -> QueryRefused:
    return QueryRefused("hidden", f"the table {table} may not be read")


# ---------------------------------------------------------------------------
# SQLite
# ---------------------------------------------------------------------------

_READING = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ,
            getattr(sqlite3, "SQLITE_FUNCTION", 31),
            getattr(sqlite3, "SQLITE_RECURSIVE", 33)}
#: Functions of SQLite's own that reach a file or run code, where a build has
#: them.
_REACHING = {"load_extension", "readfile", "writefile", "edit", "lsdir",
             "fts3_tokenizer", "zipfile"}
_STEP = re.compile(r"(SCAN|SEARCH)(?: TABLE)? (\S+)(?: AS (\S+))?(.*)")


class SQLite:
    """A SQLite file, opened so that it cannot be written."""

    dialect = SQLITE

    def __init__(self, path: Path, hide: Sequence[str] = ()):
        self.path = Path(path).resolve()
        if not self.path.is_file():
            raise AtlasError(f"there is no file {path}")
        self.label = f"sqlite:{self.path}"
        self.hide = {t.lower() for t in hide}
        try:
            known = {t.lower() for t in self.schema(True)}
        except sqlite3.Error as exc:
            raise AtlasError(f"{path} cannot be read as a SQLite database: "
                             f"{exc}") from None
        for table in self.hide - known:
            raise AtlasError(f"there is no table {table!r} to hide")

    def _open(self) -> sqlite3.Connection:
        line = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True,
                               timeout=0.5, isolation_level=None,
                               check_same_thread=False)
        line.execute("PRAGMA query_only = on")
        return line

    def schema(self, every: bool = False) -> dict[str, list[tuple[str, str]]]:
        with contextlib.closing(self._open()) as line:
            names = [n for n, in line.execute(
                "SELECT name FROM sqlite_master WHERE type IN "
                "('table', 'view') AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' "
                "ORDER BY name")]
            return {n: [(c[1], c[2]) for c in line.execute(
                f"PRAGMA table_info({_quoted(n)})")] for n in names
                if every or n.lower() not in self.hide}

    def indexes(self, table: str) -> list[str]:
        with contextlib.closing(self._open()) as line:
            found = [c[1] for c in line.execute(
                f"PRAGMA table_info({_quoted(table)})") if c[5] == 1]
            for index in line.execute(
                    f"PRAGMA index_list({_quoted(table)})").fetchall():
                first = line.execute(f"PRAGMA index_info("
                                     f"{_quoted(index[1])})").fetchone()
                if first and first[2]:
                    found.append(first[2])
            return list(dict.fromkeys(found))

    @contextlib.contextmanager
    def _reading(self, seconds: float) -> Iterator[tuple[
            sqlite3.Connection, set[tuple[str, str]]]]:
        """A connection that asks about all that a query touches, and stops
        when the time is over. Its errors are said in plain words."""
        line, touched = self._open(), set()
        why: list[QueryRefused] = []
        end = time.monotonic() + seconds

        def ask(action: int, one: Any, two: Any, *_: Any) -> int:
            if action == sqlite3.SQLITE_READ:
                table = str(one).lower()
                if table in self.hide:
                    why.append(_hidden(str(one)))
                elif table.startswith(("sqlite_", "pragma_")) \
                        or table == "dbstat":
                    why.append(QueryRefused(
                        "hidden", f"{one} is SQLite's own. The tables are "
                                  f"listed by the tool for that"))
                else:
                    if one:
                        touched.add((str(one), str(two)))
                    return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY
            if action not in _READING or str(two).lower() in _REACHING:
                why.append(QueryRefused("not allowed", "the query does more "
                                                       "than read"))
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        line.set_authorizer(ask)
        line.set_progress_handler(lambda: time.monotonic() > end, 10_000)
        try:
            yield line, touched
        except sqlite3.Error as exc:
            text = str(exc)
            if why:
                raise why[0] from None
            if "interrupted" in text:
                raise QueryRefused("too slow", f"it was still running after "
                                               f"{seconds:g} s") from None
            if "locked" in text or "busy" in text:
                raise Passing("another program is writing to the "
                              "database") from None
            raise QueryRefused("mistaken", f"SQLite says: {text}") from None
        finally:
            line.close()

    def _sizes(self, tables: Sequence[str], most: int) -> dict[str, int]:
        """How many rows each table has, counted no further than ``most``."""
        with contextlib.closing(self._open()) as line:
            return {t.lower(): line.execute(
                f"SELECT count(*) FROM (SELECT 1 FROM {_quoted(t)} LIMIT ?)",
                (most,)).fetchone()[0] for t in tables}

    def plan(self, query: Checked, seconds: float) -> Plan:
        with self._reading(seconds) as (line, touched):
            steps = line.execute(
                f"EXPLAIN QUERY PLAN {query.sql}").fetchall()
        tables = sorted({t for t, _ in touched})
        real = {t.lower() for t in self.schema(True)}
        sizes = self._sizes([t for t in tables if t.lower() in real],
                            10 * LIMIT)
        for alias, names in query.aliases(tables).items():
            sizes.setdefault(alias, max(sizes.get(n.lower(), 1)
                                        for n in names))
        rows, table = _steps([(s[0], s[1], s[3]) for s in steps], sizes)
        if len(steps) == 1:
            rows = min(rows, query.first_rows or (
                1 if query.edge in self.indexes(tables[0] if tables else "")
                else rows))
        names = query.aliases(tables).get(table.lower(), {
            t for t in tables if t.lower() == table.lower()})
        return Plan(rows, min(names, default=""), tuple(tables))

    def run(self, query: Checked, plan: Plan, most: int, seconds: float,
            ) -> Answer:
        with self._reading(seconds) as (line, touched):
            line.text_factory = lambda raw: raw.decode("utf-8", "replace")
            cursor = line.execute(query.sql)
            rows = [list(r) for r in cursor.fetchmany(most + 1)]
            columns = [d[0] for d in cursor.description or ()]
        # SQLite does not say where a result's column was read from. So where
        # personal columns were read and none of them is in the result under
        # its own name, any text may be one of them.
        kinds = {c.lower(): column_kind(c, t) for t, c in sorted(touched)
                 if column_kind(c, t)}
        plain = {c.lower() for _, c in touched} - set(kinds)
        named = [kinds.get(c.lower()) or column_kind(c) for c in columns]
        if set(kinds) - {c.lower() for c in columns}:
            named = [kind or ("" if c.lower() in plain else "TEXT")
                     for kind, c in zip(named, columns)]
        return Answer(columns, rows[:most], len(rows) > most, named,
                      tables=sorted({t for t, _ in touched}))

    def close(self) -> None:
        pass                                # each query has its connection


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _steps(steps: Sequence[tuple[int, int, str]], sizes: Mapping[str, int],
           ) -> tuple[int, str]:
    """The largest number of rows that a step of SQLite's plan goes through.

    The steps under one parent are loops, each inside the one before. SQLite
    does not estimate rows here, so a table that is scanned counts whole, an
    index counts as ten rows, and a key as one.
    """
    below: dict[int, list[tuple[int, str]]] = collections.defaultdict(list)
    for ident, parent, text in steps:
        below[parent].append((ident, text))
    largest = max(sizes.values(), default=1)
    best = (0, "")

    def walk(parent: int, loops: int) -> int:
        nonlocal best
        inside = loops
        for ident, text in below[parent]:
            found = _STEP.match(text)
            if found:
                verb, name, other, rest = found.groups()
                # an alias may stand here, and then it could be any of them
                size = sizes.get(name.lower(), sizes.get(
                    (other or "").lower(), largest))
                if "AUTOMATIC" in rest:
                    best = max(best, (size, name))
                # without an index named, a SEARCH for the largest value goes
                # through everything
                if verb == "SEARCH" and "USING" in rest:
                    size = 1 if "PRIMARY KEY (rowid=?)" in rest else min(
                        size, 10)
                inside *= max(1, size)
                best = max(best, (inside, name))
                walk(ident, inside)
            elif "CORRELATED" in text:
                walk(ident, inside)
            else:
                walk(ident, loops)
        return inside
    walk(0, 1)
    return best


# ---------------------------------------------------------------------------
# PostgreSQL
# ---------------------------------------------------------------------------

#: PostgreSQL calls these volatile because each call differs, and not because
#: they change something.
_HARMLESS = {"random", "clock_timestamp", "timeofday", "gen_random_uuid",
             "statement_timestamp", "setseed", "random_normal"}
#: And these are promised to be harmless, and run or read what they are told.
_LEADING = re.compile(r"^(?:query|table|schema|database|cursor)_to_xml"
                      r"|^pg_(?:read|ls|stat_file|logdir|file)|^lo_|^dblink"
                      r"|^current_setting$|^pg_show_")
_STREAMS = {"Seq Scan", "Index Scan", "Index Only Scan", "Nested Loop",
            "Append", "Subquery Scan", "Result", "Gather", "Hash Join",
            "Merge Join", "Tid Scan", "Function Scan", "Limit",
            "ProjectSet", "CTE Scan", "Values Scan", "Merge Append",
            "Gather Merge", "Incremental Sort", "Unique", "LockRows",
            "Sample Scan", "WindowAgg"}


class Postgres:
    """A PostgreSQL database, by its address."""

    dialect = POSTGRES

    def __init__(self, where: postgres.Address, hide: Sequence[str] = (),
                 seconds: float = SECONDS):
        self.where, self.label = where, where.label
        self.hide = {t.lower() for t in hide}
        self.seconds = seconds
        self._line: postgres.Connection | None = None
        self._names: dict[tuple[int, int], tuple[str, str]] = {}
        self._said: dict[str, str] = {}
        self._columns: dict[str, list[str]] = {}
        for table in self.hide - {t.lower() for t in self.schema(True)}:
            self.close()
            raise AtlasError(f"there is no table {table!r} to hide")

    @contextlib.contextmanager
    def _reading(self, seconds: float) -> Iterator[postgres.Connection]:
        """A transaction that can only read, which is always given up."""
        started = time.monotonic()
        try:
            if self._line is not None and self._line.broken:
                self.close()
            if self._line is None:
                self._line = postgres.Connection(self.where, seconds)
            line = self._line
            left = max(0.05, seconds - (time.monotonic() - started))
            line.line.settimeout(left + 1)
            line.timeout = left + 1
            line.run("BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ "
                     "READ ONLY")
            try:
                line.run(f"SET LOCAL statement_timeout = {int(left * 1000)}")
                yield line
            finally:
                if not line.broken:
                    line.run("ROLLBACK")
        except postgres.PostgresError as exc:
            if exc.code == "57014":
                raise QueryRefused("too slow", f"it was still running after "
                                               f"{seconds:g} s") from None
            if exc.passing:
                self.close()
                raise Passing(str(exc)) from None
            if exc.code.startswith(("28", "3D")):
                raise AtlasError(str(exc)) from None
            # An error about a value quotes it, and it may be somebody's name.
            text = re.sub(r'"[^"]*"', '"..."', str(exc)) if \
                exc.code.startswith("22") else str(exc)
            raise QueryRefused("mistaken", f"PostgreSQL says: "
                                           f"{text}") from None

    def schema(self, every: bool = False) -> dict[str, list[tuple[str, str]]]:
        found: dict[str, list[tuple[str, str]]] = {}
        with self._reading(self.seconds) as line:
            for table, column, kind in line.run(
                    "SELECT CASE WHEN pg_table_is_visible(c.oid) THEN "
                    "c.relname ELSE n.nspname || '.' || c.relname END, "
                    "a.attname, format_type(a.atttypid, a.atttypmod) "
                    "FROM pg_class c JOIN pg_namespace n "
                    "ON n.oid = c.relnamespace JOIN pg_attribute a "
                    "ON a.attrelid = c.oid WHERE c.relkind IN "
                    "('r','p','v','m','f') AND a.attnum > 0 AND NOT "
                    "a.attisdropped AND n.nspname NOT LIKE 'pg\\_%' AND "
                    "n.nspname <> 'information_schema' AND "
                    "has_table_privilege(c.oid, 'SELECT') "
                    "ORDER BY 1, a.attnum").rows:
                if every or table.lower() not in self.hide:
                    found.setdefault(table, []).append((column, kind))
        return found

    def indexes(self, table: str) -> list[str]:
        with self._reading(self.seconds) as line:
            return [name for name, in line.run(
                "SELECT DISTINCT a.attname FROM pg_index i JOIN pg_attribute "
                "a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0] "
                "WHERE i.indrelid = to_regclass($1) ORDER BY 1",
                [table]).rows]

    def _functions(self, line: postgres.Connection, query: Checked) -> None:
        """Refuse a function that may have an effect, or that somebody wrote
        for this database: what such a one reads, no plan shows."""
        for _, name in query.calls:
            if name not in self._said:
                self._said[name] = "" if name in _HARMLESS else str((line.run(
                    "SELECT CASE WHEN p.provolatile = 'v' THEN 'the database "
                    "does not promise that it changes nothing' ELSE 'it is "
                    "not one of PostgreSQL''s own' END FROM pg_proc p "
                    "WHERE p.proname = $1 AND (p.provolatile = 'v' OR "
                    "p.pronamespace <> 'pg_catalog'::regnamespace AND NOT "
                    "EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid "
                    "AND d.classid = 'pg_proc'::regclass AND d.deptype = "
                    "'e')) LIMIT 1", [name]).rows or [[""]])[0][0])
            why = self._said[name] or (
                "it can read what no plan shows" if _LEADING.search(name)
                else "")
            if why:
                raise QueryRefused("function", f"the function {name} is not "
                                               f"allowed: {why}")

    def plan(self, query: Checked, seconds: float) -> Plan:
        with self._reading(seconds) as line:
            self._functions(line, query)
            found = line.run("EXPLAIN (FORMAT JSON, VERBOSE) " + query.sql)
        top = json.loads(found.rows[0][0])[0]["Plan"]
        tables = set()
        for node in _nodes(top):
            name, schema = node.get("Relation Name"), node.get("Schema", "")
            if name and schema.startswith("pg_") or schema == \
                    "information_schema":
                raise QueryRefused("hidden", f"{name or 'that'} is "
                                             f"PostgreSQL's own. The tables "
                                             f"are listed by the tool for "
                                             f"that")
            if name:
                if {name.lower(), f"{schema}.{name}".lower()} & self.hide:
                    raise _hidden(name)
                tables.add(name)
        rows, table = _largest(top)
        if any(t not in self._columns for t in tables):
            for name, columns in self.schema(True).items():
                self._columns.setdefault(name.rpartition(".")[2], []).extend(
                    column for column, _ in columns)
        columns = {t: self._columns.get(t, []) for t in tables}
        return Plan(rows, table, tuple(sorted(tables)), tuple(
            _personal(text, columns) for text in top.get("Output", ())))

    def run(self, query: Checked, plan: Plan, most: int, seconds: float,
            ) -> Answer:
        with self._reading(seconds) as line:
            found = line.run(query.sql, most=most + 1)
            unknown = {(c.table, c.number) for c in found.columns
                       if c.table and (c.table, c.number) not in self._names}
            for table, number in sorted(unknown):
                rows = line.run(
                    "SELECT c.relname, a.attname FROM pg_class c JOIN "
                    "pg_attribute a ON a.attrelid = c.oid WHERE c.oid = "
                    "$1::oid AND a.attnum = $2::int2", [table, number]).rows
                self._names[table, number] = tuple(rows[0]) if rows else (
                    "", "")
        kinds = []
        for n, column in enumerate(found.columns):
            table, name = self._names.get((column.table, column.number),
                                          ("", ""))
            kinds.append(column_kind(name, table) or (
                "TEXT" if not column.table and (
                    n >= len(plan.worked_out) or plan.worked_out[n]) else
                column_kind(column.name, table)))
        return Answer([c.name for c in found.columns], found.rows[:most],
                      len(found.rows) > most, kinds)

    def close(self) -> None:
        if self._line is not None:
            self._line.close()
            self._line = None


def _personal(text: str, columns: Mapping[str, Sequence[str]]) -> bool:
    """Whether an expression in PostgreSQL's plan is about a column that
    holds personal data, or about one that cannot be told."""
    try:
        words = [t for t in read(text, POSTGRES) if t.kind != "space"]
    except QueryRefused:
        return True
    known = {c for names in columns.values() for c in names}
    personal = {c for table, names in columns.items() for c in names
                if column_kind(c, table)}
    for n, word in enumerate(words):
        if word.text == "*" and n and words[n - 1].text == ".":
            return True                     # a whole row
        if word.kind in ("word", "quoted") and (
                word.name in personal or n and words[n - 1].text == "."
                and word.name not in known):
            return True
    return False


def _nodes(node: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    yield node
    for below in node.get("Plans", ()):
        yield from _nodes(below)


def _largest(top: Mapping[str, Any]) -> tuple[int, str]:
    """The most rows that a step of PostgreSQL's plan is expected to go
    through: its estimate, for each time that the step is taken, and over all
    the workers. Under a LIMIT, a step that hands on its rows one by one ends
    early and is counted so."""
    best = (0, "")

    def walk(node: Mapping[str, Any], loops: float, part: float) -> None:
        nonlocal best
        kind, rows = node["Node Type"], max(1, node.get("Plan Rows", 1))
        seen = rows * loops * part
        name = next((str(n["Relation Name"]) for n in _nodes(node)
                     if n.get("Relation Name")), "")
        best = max(best, (int(seen + 0.5), name))
        if kind == "Limit":
            inner = max(1, node["Plans"][0].get("Plan Rows", 1))
            part = min(part, 1.0) * min(1.0, rows / inner)
        elif kind not in _STREAMS:
            part = 1.0                      # it reads everything first
        if kind in ("Gather", "Gather Merge"):
            workers = node.get("Workers Planned", 0)
            loops *= workers + max(0.0, 1 - 0.3 * workers)
        for n, below in enumerate(node.get("Plans", ())):
            how = below.get("Parent Relationship")
            if how == "InitPlan":
                walk(below, 1, 1.0)
            elif how == "SubPlan":
                walk(below, loops * rows * part, 1.0)
            elif kind == "Nested Loop" and how == "Inner":
                outer = max(1, node["Plans"][n - 1].get("Plan Rows", 1))
                walk(below, loops * outer * part, 1.0)
            else:
                walk(below, loops, 1.0 if how == "Inner" else part)
    walk(top, 1, 1.0)
    return best


# ---------------------------------------------------------------------------
# Where answers are kept
# ---------------------------------------------------------------------------

class MemoryCache:
    """Answers, in this process, each for its time."""

    def __init__(self, ttl: float = TTL, most: int = 256,
                 clock: Callable[[], float] = time.time):
        self.ttl, self.most, self.clock = ttl, most, clock
        self._kept: collections.OrderedDict[str, tuple[float, str]] = \
            collections.OrderedDict()

    def get(self, key: str) -> str | None:
        when, value = self._kept.get(key, (0.0, ""))
        if not value or self.clock() - when >= self.ttl:
            self._kept.pop(key, None)
            return None
        return value

    def put(self, key: str, value: str) -> None:
        self._kept[key] = self.clock(), value
        self._kept.move_to_end(key)
        while len(self._kept) > self.most:
            self._kept.popitem(last=False)


class RedisCache:
    """Answers in Redis, which forgets each after its time. If Redis is away
    the query is asked again, and nothing else changes."""

    def __init__(self, url: str, ttl: float = TTL, timeout: float = 1.0):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "redis" or not parts.hostname:
            raise AtlasError("a Redis address looks like "
                             "redis://127.0.0.1:6379/0")
        self.address = parts.hostname, parts.port or 6379
        self.hello = [["AUTH", *([urllib.parse.unquote(parts.username)]
                                 if parts.username else []),
                       urllib.parse.unquote(parts.password)]] \
            if parts.password else []
        if parts.path.strip("/"):
            self.hello.append(["SELECT", parts.path.strip("/")])
        self.ttl, self.timeout = ttl, timeout

    def ask(self, *command: str) -> bytes | None:
        with socket.create_connection(self.address, self.timeout) as line:
            for words in [*self.hello, list(command)]:
                line.sendall(b"*%d\r\n" % len(words) + b"".join(
                    b"$%d\r\n%s\r\n" % (len(w.encode()), w.encode())
                    for w in words))
            with line.makefile("rb") as lines:
                reply: bytes | None = None
                for _ in range(len(self.hello) + 1):
                    first = lines.readline()
                    if first[:1] == b"-" or not first.endswith(b"\r\n"):
                        raise OSError("Redis refused")
                    size = int(first[1:]) if first[:1] == b"$" else -1
                    reply = lines.read(size + 2)[:-2] if size >= 0 else None
                return reply

    def get(self, key: str) -> str | None:
        with contextlib.suppress(OSError, ValueError):
            found = self.ask("GET", key)
            return found.decode() if found is not None else None
        return None

    def put(self, key: str, value: str) -> None:
        with contextlib.suppress(OSError, ValueError):
            self.ask("SET", key, value, "PX", str(int(self.ttl * 1000)))


# ---------------------------------------------------------------------------
# The guard
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Backoff:
    """How often a query is tried, and how long is waited in between."""

    tries: int = TRIES
    first: float = 0.1
    factor: float = 3.0

    def waits(self) -> list[float]:
        return [self.first * self.factor ** n for n in range(self.tries - 1)]


class Guard:
    """A database, and all that a query to it has to pass."""

    def __init__(self, database: Database, *, limit: int = LIMIT,
                 rows: int = ROWS, seconds: float = SECONDS,
                 backoff: Backoff = Backoff(), cache: Any = None,
                 log: AuditLog | None = None,
                 people: Personal | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        if not 1 <= backoff.tries <= TRIES:
            raise AtlasError(f"a query is tried between 1 and {TRIES} times")
        self.database, self.limit, self.rows = database, limit, rows
        self.seconds, self.backoff, self.sleep = seconds, backoff, sleep
        self.cache = MemoryCache() if cache is None else cache
        self.log, self.people = log, people
        self.lock = threading.Lock()        # one query at a time

    # -- before -------------------------------------------------------------

    def check(self, sql: str, seconds: float | None = None,
              ) -> tuple[Checked, Plan]:
        """The hook that runs before a query. What will run and what the
        database expects of it, or ``QueryRefused``."""
        query = checked(sql, self.database.dialect,
                        self.people.original if self.people else
                        lambda mark: None)
        plan = self._tried(lambda left: self.database.plan(query, left),
                           seconds)
        if plan.rows > self.limit:
            raise self._too_large(plan)
        return query, plan

    def _too_large(self, plan: Plan) -> QueryRefused:
        text = (f"it would go through about {plan.rows:,} rows"
                + (f" of {plan.table}" if plan.table else "")
                + f", and the limit is {self.limit:,}. ")
        keys: list[str] = []
        if plan.table in plan.tables:
            with contextlib.suppress(AtlasError):
                keys = self.database.indexes(plan.table)
        text += (f"Narrow it with WHERE on {' or '.join(keys[:4])}, which "
                 f"the table is indexed by" if keys else
                 "Narrow it with WHERE")
        return QueryRefused("too large", text + ", or ask for less with "
                                                "LIMIT")

    def _tried(self, do: Callable[[float], Any],
               seconds: float | None = None) -> Any:
        """Do it, and again after a passing fault: at most three times, with
        a longer wait before each, and all of it within the time. With one
        try a passing fault is the caller's to try again."""
        seconds = seconds or self.seconds
        end = time.monotonic() + seconds
        waits = self.backoff.waits()
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise QueryRefused("too slow", f"there was no answer in "
                                               f"{seconds:g} s")
            try:
                return do(left)
            except Passing as exc:
                if self.backoff.tries == 1:
                    raise
                if not waits or time.monotonic() + waits[0] >= end:
                    raise QueryRefused(
                        "away", f"the database did not answer, and it was "
                                f"asked {self.backoff.tries - len(waits)} "
                                f"times: {exc}") from None
                self.sleep(waits.pop(0))

    # -- and after ----------------------------------------------------------

    def ask(self, sql: str, seconds: float | None = None) -> dict[str, Any]:
        """A query's answer, ready for a model."""
        started = time.monotonic()
        with self.lock:
            try:
                query, plan = self.check(sql, seconds)
            except QueryRefused as exc:
                self._write("refused", sql, started, kind=exc.kind,
                            reason=exc.reason)
                raise
            key = "sqlguard:" + hashlib.sha256("\0".join((
                self.database.label, str(self.rows), query.sql,
            )).encode()).hexdigest()
            kept = self.cache.get(key)
            if kept is not None:
                found = json.loads(kept)
                answer = Answer(**found["answer"])
                age = max(0, int(time.time() - found["at"]))
            else:
                try:
                    answer = self._tried(lambda left: self.database.run(
                        query, plan, self.rows, left), seconds)
                except QueryRefused as exc:
                    self._write("refused", sql, started, kind=exc.kind,
                                reason=exc.reason)
                    raise
                answer.rows = [[_plain(v) for v in row]
                               for row in answer.rows]
                age = None
                self.cache.put(key, json.dumps({
                    "at": time.time(), "answer": answer.__dict__}))
            self._write("ran" if age is None else "kept", query, started,
                        rows=len(answer.rows), estimate=plan.rows,
                        tables=list(plan.tables))
            return self._told(answer, age)

    def _told(self, answer: Answer, age: int | None) -> dict[str, Any]:
        """The answer with personal data as marks, and no longer than a model
        should be given."""
        columns, rows, size = answer.columns, [], 0
        cut = answer.more
        for row in answer.rows:
            row = [self._shown(v, kind) for v, kind in zip(
                row, answer.kinds or [""] * len(row))]
            size += len(json.dumps(row))
            if size > ANSWER and rows:
                cut = True
                break
            rows.append(row)
        told: dict[str, Any] = {"columns": columns, "rows": rows}
        if cut:
            told["note"] = (f"these are the first {len(rows)} rows, and there "
                            f"are more")
        if age is not None:
            told["age_seconds"] = age
        return told

    def _shown(self, value: Any, kind: str) -> Any:
        if self.people is not None and value not in (None, ""):
            if kind and kind != "TEXT":
                value = self.people.mark(kind, str(value))
            elif isinstance(value, str):
                value = self.people.mark("TEXT", value) if kind else \
                    self.people.mask(value)
        if isinstance(value, str) and len(value) > CELL:
            value = value[:CELL] + f"... ({len(value):,} characters)"
        return value

    def _write(self, event: str, query: Checked | str, started: float,
               **more: Any) -> None:
        """One line of the log: a hash, and the query without its values."""
        if self.log is None:
            return
        if isinstance(query, str):
            text = hashlib.sha256(query.encode("utf-8", "replace"))
            what = {"sha256": text.hexdigest()}
        else:
            what = {"sha256": query.hash, "shape": query.shape}
        self.log.add(event=event, database=self.database.label, **what,
                     milliseconds=int((time.monotonic() - started) * 1000),
                     **more)

    def tables(self) -> dict[str, list[str]]:
        return {table: [f"{name} {kind}".strip() for name, kind in columns]
                for table, columns in self._tried(
                    lambda left: self.database.schema()).items()}


def _plain(value: Any) -> Any:
    """A value that JSON can hold."""
    if isinstance(value, bytes):
        return f"({len(value):,} bytes)"
    if isinstance(value, float) and (value != value or value in (
            float("inf"), float("-inf"))):
        return str(value)
    if isinstance(value, int) and abs(value) > 2 ** 53 - 1:
        return str(value)
    return value


# ---------------------------------------------------------------------------
# For an app, and for a person
# ---------------------------------------------------------------------------

def server(guard: Guard) -> McpServer:
    """The two tools that an app's model is given."""
    kind = "PostgreSQL" if guard.database.dialect == POSTGRES else "SQLite"
    mcp = McpServer("sqlguard", instructions=(
        f"Questions to a {kind} database. {NEVER} Look at list_tables first. "
        f"A mark such as [EMAIL_1] stands for a person's data that you are "
        f"not shown. Use it in a query as '[EMAIL_1]', and in your answer as "
        f"it is."))

    @mcp.tool(description=f"The tables of the database, with their columns. "
                          f"{NEVER}")
    def list_tables() -> dict[str, Any]:
        return {"tables": guard.tables()}

    @mcp.tool(description=(
        f"The answer to one SELECT in {kind}'s SQL. {NEVER} It gives at most "
        f"{guard.rows} rows, so count, sum and group in the query. A query "
        f"that would go through over {guard.limit:,} rows is refused: narrow "
        f"it with WHERE on an indexed column, or use LIMIT."))
    def query(sql: str) -> dict[str, Any]:
        return guard.ask(sql)
    return mcp


def opened(name: str, environ: Mapping[str, str], hide: Sequence[str] = (),
           seconds: float = SECONDS) -> Database:
    """The database of a file, an address, or a variable that holds one."""
    if name.startswith("env:"):
        given = environ.get(name[4:])
        if not given:
            raise AtlasError(f"there is no environment variable {name[4:]}")
        name = given
    elif re.match(r"postgres(?:ql)?://[^/@]*:[^/@]+@", name):
        raise AtlasError(
            "a password in a command can be seen by every program. Leave it "
            "out of the address and put it in PGPASSWORD, or the address in "
            "a variable and say env:NAME")
    if name.startswith(("postgres://", "postgresql://")):
        return Postgres(postgres.address(name, environ), hide, seconds)
    if "://" in name:
        raise AtlasError("only SQLite files and postgres:// addresses are "
                         "known here")
    return SQLite(Path(name).expanduser(), hide)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sqlguard", description="Read-only questions to a database, for "
        "an AI app or for you. Nothing here can change it.",
        epilog="DATABASE is a SQLite file, postgres://USER@HOST/NAME with the "
               "password in PGPASSWORD, or env:NAME for an address in a "
               "variable.")
    verbs = parser.add_subparsers(dest="verb", required=True)

    def verb(name: str, words: str) -> argparse.ArgumentParser:
        one = verbs.add_parser(name, help=words, description=words)
        one.add_argument("database", metavar="DATABASE")
        one.add_argument("--hide", action="append", default=[],
                         metavar="TABLE", help="a table nobody may read")
        one.add_argument("--limit", type=int, default=LIMIT, metavar="ROWS",
                         help="the most that a step may go through "
                              "(%(default)s)")
        one.add_argument("--rows", type=int, default=ROWS,
                         help="the most that are given back (%(default)s)")
        one.add_argument("--seconds", type=float, default=SECONDS)
        one.add_argument("--show-personal-data", action="store_true",
                         help="do not replace names, addresses and the like "
                              "by marks")
        one.add_argument("--redis", metavar="URL",
                         help="keep answers there, and not in this process")
        one.add_argument("--log", type=Path, help="where every query is "
                                                  "written down")
        return one
    verb("tables", "the tables, with their columns")
    one = verb("check", "whether a query would run, and if not why")
    one.add_argument("sql")
    one = verb("query", "run a query")
    one.add_argument("sql")
    verb("serve", "answer an AI app, on standard input and output")
    one = verb("setup", "how to add the database to an AI app")
    one.add_argument("--name", default="database")
    return parser


def made(args: argparse.Namespace, environ: Mapping[str, str]) -> Guard:
    for name in ("limit", "rows", "seconds"):
        if getattr(args, name) <= 0:
            raise AtlasError(f"--{name} should be above 0")
    log = args.log or Path(environ.get("SQLGUARD_LOG") or
                           Path.home() / ".sqlguard" / "log.jsonl")
    return Guard(
        opened(args.database, environ, args.hide, args.seconds),
        limit=args.limit, rows=args.rows, seconds=args.seconds,
        cache=RedisCache(args.redis) if args.redis else None,
        log=AuditLog(log, Redactor()),
        people=None if args.show_personal_data else Personal())


def setup(args: argparse.Namespace, program: Sequence[str]) -> str:
    """How an app is told about it. It names no password."""
    words = [*program, "serve", args.database]
    if "://" not in args.database and not args.database.startswith("env:"):
        words[-1] = str(Path(args.database).expanduser().resolve())
    for table in args.hide:
        words += ["--hide", table]
    for name, usual in (("limit", LIMIT), ("rows", ROWS),
                        ("seconds", SECONDS)):
        if getattr(args, name) != usual:
            words += [f"--{name}", f"{getattr(args, name):g}"]
    if args.show_personal_data:
        words.append("--show-personal-data")
    entry = {"mcpServers": {args.name: {"command": words[0],
                                        "args": words[1:]}}}
    secret = ("" if "://" not in args.database else
              "\nThe app has to have PGPASSWORD in its environment. It can go "
              "under \"env\" in\nthe entry, where other programs of yours can "
              "read it.\n")
    add = shlex.join(["claude", "mcp", "add", args.name, "--", *words])
    return (f"For Claude Code:\n\n  {add}\n\n"
            f"For Claude Desktop or Cursor, in the file of their servers:\n\n"
            f"{json.dumps(entry, indent=2)}\n{secret}\n"
            f"Then put AgentGate in front of it: agentgate on\n")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.verb == "setup":
            from .agentgate_setup import launcher
            use_utf8_stdout()
            opened(args.database, os.environ, args.hide).close()
            print(setup(args, launcher("sqlguard", MODULE)), end="")
            return done(0)
        guard = made(args, os.environ)
        if args.verb == "serve":
            server(guard).run()
            return 0
        use_utf8_stdout()
        if args.verb == "tables":
            for table, columns in guard.tables().items():
                print(f"{table}\n  " + "\n  ".join(columns))
        elif args.verb == "check":
            query, plan = guard.check(args.sql)
            print(f"It would run, and go through about {plan.rows:,} rows.\n"
                  f"  sha256 {query.hash}")
        else:
            told = guard.ask(args.sql)
            print("\t".join(told["columns"]))
            for row in told["rows"]:
                print("\t".join("" if v is None else str(v) for v in row))
            if "note" in told:
                print(f"({told['note']})")
        return done(0)
    except QueryRefused as exc:
        print(textwrap.fill(f"Refused, {exc.kind}: {exc.reason}", 79),
              file=sys.stderr)
        return 1
    except (AtlasError, OSError) as exc:
        if reader_left(exc):
            return GONE
        print(f"sqlguard: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
