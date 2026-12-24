"""Dockerized RAG Records Agent: messy PDFs to SQLite, read by a guarded agent.

The catalogue page describes a records retrieval system packaged with
Docker. A Python pipeline (Camelot and pandas) pulls tables out of messy
public PDFs and loads them into a local SQLite database. A Flask API
exposes an agent built on the "LLM as function caller" pattern: one
``sql_query`` tool, wrapping ``query_database``, turns a question into SQL
over the records. Its five governance rules all concern that tool: read-only
SQL, a 500-row cap, execution in the Python layer, validation of
hallucinated SQL, and routing decided by code rather than by the model.

All five are enforced here, by code the run enters. The PDFs are real PDF
files, written and parsed back with the standard library. The database is
a real SQLite file. The model and the API answer over real HTTP sockets on
localhost.

What the page names and this module substitutes:

* ``write_pdf`` and ``read_pdf`` for the public PDFs and Camelot. The run
  prints three years of procurement records as PDF tables, with the mess
  public PDFs carry: headers repeated on every page, page footers and
  footnotes, descriptions wrapped onto a second line, amounts with commas,
  currency signs, credit notes in parentheses and footnote marks, and dates
  in a different format each year. ``extract_tables`` reads them back the
  way Camelot's stream mode does, by the position of each piece of text.
* ``clean`` for pandas. It drops the repeats, rejoins wrapped rows and
  parses every value into a typed record.
* ``ChatClient`` and ``RAGChatbotAgent`` for llama_index's FunctionAgent and
  FunctionTool. The agent speaks the OpenAI tools protocol, so it can be
  pointed at any compatible endpoint.
* ``ScriptedModel``, an OpenAI-compatible server on localhost, for the LLM
  API. Its answers are written in advance and several are wrong on
  purpose. It invents a column, misremembers a department's spelling,
  proposes a DELETE, ignores a forced tool, and answers from nothing when it
  is left to choose. The rules exist because models do these things.
* ``RecordsAPI``, a ``ThreadingHTTPServer``, for the Flask API. It keeps the
  page's ``/query`` endpoint.

Three definitions are this module's, not the page's:

* **A SELECT statement** starts with ``SELECT`` or ``WITH``. Any of the ten
  listed keywords outside a string literal or a quoted name rejects the
  query, wherever it stands. ``replace(`` is a string function rather than
  the ``REPLACE`` statement, and is allowed.
* **Execution in the Python layer** means the model never holds a
  connection, never learns where the database is, and never has its text
  executed as given. What runs is a statement Python composes around the
  model's proposal, on a connection that SQLite itself keeps read-only.
* **Result sanity checks** flag an empty result, and name each
  ``column = 'value'`` comparison whose value no record holds, with the
  stored values closest to it. They also flag a column that is empty in
  every returned row. Flags go back to the model, which can correct itself.

Not built:

* **Docker and docker-compose.** The module runs in the interpreter that
  imports it.
* **A hosted model.** The run uses the scripted model so that it is
  repeatable offline. ``--ask`` puts a question to any OpenAI-compatible
  endpoint through the same agent and the same guards.
* **The article's timing claim.** It says retrieval drops from 10 to 15
  minutes to under a minute. Nothing here measures a person's search time.

Run it:

    python -m atlas.systems.dockerized_rag_records_agent --blueprint
    python -m atlas.systems.dockerized_rag_records_agent
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import random
import re
import sqlite3
import threading
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ..blueprint import Blueprint
from ..budget import Budget
from ..console import RULE, use_utf8_stdout
from ..model import Risk, Step
from ..planner import USER_AGENT
from ..policy import Policy
from ..runtime import Atlas

#: The two agents the catalogue page names, in its order.
AGENTS = ("RAG chatbot agent", "enterprise records query assistant")

#: The page's row cap.
MAX_ROWS = 500

#: The keywords the page lists, in its order.
FORBIDDEN = ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE",
             "TRUNCATE", "REPLACE", "ATTACH", "DETACH")

#: How many times the model may call the tool for one question.
MAX_TOOL_CALLS = 3

#: The tables the records database holds, and the only ones a query reads.
RECORD_TABLES = ("records",)

COLUMNS = ("record_id", "record_date", "department", "vendor", "description",
           "amount", "status", "updated_on")
TEXT_COLUMNS = ("record_id", "record_date", "department", "vendor",
                "description", "status", "updated_on")

#: What the PDFs print as their header row.
HEADER = ("Record ID", "Date", "Department", "Vendor", "Description",
          "Amount (PKR)", "Status", "Updated")

YEARS = (2019, 2020, 2021)
RECORDS_PER_YEAR = 420

#: The model's one tool, in the OpenAI tools format.
SQL_TOOL = {
    "type": "function",
    "function": {
        "name": "sql_query",
        "description": "Run one read-only SQLite SELECT over the records "
                       "database and return its rows.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string",
                                     "description": "one SELECT statement"}},
            "required": ["query"],
            "additionalProperties": False,
        },
    },
}

#: The enterprise records query assistant: the persona the page describes.
PERSONA = (
    "You are the enterprise records query assistant. Convert the user's "
    "question into one SQLite SELECT over this table and call sql_query "
    "with it:\n"
    "records(record_id TEXT, record_date TEXT 'YYYY-MM-DD', department TEXT, "
    "vendor TEXT, description TEXT, amount REAL, status TEXT "
    "'Awarded'|'Pending'|'Cancelled', updated_on TEXT 'YYYY-MM-DD' or NULL)\n"
    "Answer only from the rows the tool returns. If the tool reports an "
    "error or a flag, correct the query and call it again.")


class SQLRefused(ValueError):
    """A query the code layer will not run, with the reason the model sees."""

    def __init__(self, kind: str, reason: str):
        super().__init__(reason)
        self.kind = kind
        self.reason = reason


# ---------------------------------------------------------------------------
# The records, and the PDFs they are printed into
# ---------------------------------------------------------------------------

DEPARTMENTS = ("Finance", "Public Works", "Health", "Education", "Transport",
               "Parks", "Housing", "IT Services")
VENDORS = ("Ravi Valley Builders", "Blue Harbor Systems", "Kestrel Medical "
           "Supply", "Margalla Office Works", "Indus Civil Contractors",
           "Saffron Print House", "Northgate Logistics", "Cedar Lane "
           "Engineering", "Kite Software Studio", "Pearl Water Services",
           "Crescent Fleet Repairs", "Juniper Training Group")
ITEMS = ("road resurfacing", "laptop refresh", "medical consumables",
         "school furniture", "bus maintenance", "park lighting",
         "housing survey", "network cabling", "printing of tax notices",
         "water quality testing", "staff training", "office stationery")
QUALIFIERS = ("phase 1", "phase 2", "annual contract", "emergency order",
              "framework call-off", "for the northern district",
              "including installation and three years of support",
              "with delivery to twelve sites across the city")


@dataclass(frozen=True)
class Record:
    record_id: str
    record_date: str
    department: str
    vendor: str
    description: str
    amount: float
    status: str
    updated_on: str | None

    def row(self) -> tuple[Any, ...]:
        return tuple(getattr(self, name) for name in COLUMNS)


def generate_records(seed: int = 2209) -> list[Record]:
    """The ground truth the PDFs are printed from."""
    rng = random.Random(seed)
    records = []
    for year in YEARS:
        for index in range(1, RECORDS_PER_YEAR + 1):
            day = date(year, 1, 1) + timedelta(days=rng.randrange(365))
            roll = rng.random()
            status = ("Awarded" if roll < 0.75 else
                      "Pending" if roll < 0.9 else "Cancelled")
            updated = (None if status == "Pending" else
                       (day + timedelta(days=rng.randrange(1, 60))).isoformat())
            amount = round(rng.uniform(500, 250000), 2)
            if rng.random() < 0.05:
                amount = -round(rng.uniform(100, 20000), 2)
            description = rng.choice(ITEMS).capitalize()
            if rng.random() < 0.6:
                description += ", " + rng.choice(QUALIFIERS)
            records.append(Record(
                f"PR-{year}-{index:04d}", day.isoformat(),
                rng.choice(DEPARTMENTS), rng.choice(VENDORS), description,
                amount, status, updated))
    return records


#: x position of each column on the page, in points.
COLUMN_X = (36, 100, 152, 222, 330, 488, 548, 592)
PAGE_SIZE = (842, 595)          # A4 landscape
ROWS_TOP, ROW_HEIGHT, ROWS_BOTTOM = 520, 10.5, 60
WRAP = 30                       # characters of description per line


def _printed_date(day: str, year: int) -> str:
    parsed = date.fromisoformat(day)
    if year == 2019:
        return parsed.isoformat()
    if year == 2020:
        return parsed.strftime("%d/%m/%Y")
    return f"{parsed.day} {parsed.strftime('%b %Y')}"


def _printed_amount(amount: float, footnote: bool, currency: bool) -> str:
    text = f"{abs(amount):,.2f}"
    if currency:
        text = "Rs " + text
    if amount < 0:
        text = f"({text})"
    return text + ("*" if footnote else "")


def _wrap(text: str) -> list[str]:
    lines, line = [], ""
    for word in text.split():
        if line and len(line) + 1 + len(word) > WRAP:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    return lines + [line]


def print_year(records: Sequence[Record], year: int,
               seed: int = 7) -> list[list[tuple[float, float, str]]]:
    """Lay one year's records out as pages of positioned text."""
    rng = random.Random(seed + year)
    pages: list[list[tuple[float, float, str]]] = []
    page: list[tuple[float, float, str]] = []
    y = 0.0

    def new_page() -> None:
        nonlocal page, y
        page = []
        pages.append(page)
        y = ROWS_TOP
        if len(pages) == 1:
            page.append((36, 560, f"City Procurement Register {year} "
                                  "(public release)"))
        for x, label in zip(COLUMN_X, HEADER):
            page.append((x, y, label))
        y -= ROW_HEIGHT * 1.5

    new_page()
    for record in records:
        lines = _wrap(record.description)
        if y - ROW_HEIGHT * len(lines) < ROWS_BOTTOM:
            new_page()
        department = record.department
        if " " in department and rng.random() < 0.3:
            department = department.replace(" ", "  ")
        cells = (record.record_id, _printed_date(record.record_date, year),
                 department, record.vendor, lines[0],
                 _printed_amount(record.amount, rng.random() < 0.04,
                                 rng.random() < 0.2),
                 record.status,
                 record.updated_on and _printed_date(record.updated_on, year)
                 or "n/a")
        for x, text in zip(COLUMN_X, cells):
            page.append((x, y, text))
        y -= ROW_HEIGHT
        for continuation in lines[1:]:
            page.append((COLUMN_X[4], y, continuation))
            y -= ROW_HEIGHT
        if rng.random() < 0.03:
            y -= ROW_HEIGHT     # a gap, as scanned registers have
    for number, page in enumerate(pages, start=1):
        page.append((36, 40, f"Page {number} of {len(pages)}"))
        page.append((36, 28, "* provisional amount, subject to audit"))
    return pages


def _pdf_string(text: str) -> bytes:
    escaped = (text.replace("\\", "\\\\").replace("(", "\\(")
               .replace(")", "\\)"))
    return b"(" + escaped.encode("latin-1") + b")"


def write_pdf(pages: Sequence[Sequence[tuple[float, float, str]]]) -> bytes:
    """A PDF 1.4 file, one compressed content stream per page."""
    objects: list[bytes] = []
    kids = [3 + 2 * i for i in range(len(pages))]
    font = 3 + 2 * len(pages)
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(("<< /Type /Pages /Kids [%s] /Count %d >>" % (
        " ".join(f"{k} 0 R" for k in kids), len(pages))).encode())
    for number, page in zip(kids, pages):
        objects.append((f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 "
                        f"{PAGE_SIZE[0]} {PAGE_SIZE[1]}] /Resources << /Font "
                        f"<< /F1 {font} 0 R >> >> /Contents {number + 1} 0 R"
                        " >>").encode())
        content = b"".join(
            b"BT /F1 7 Tf 1 0 0 1 %.2f %.2f Tm %s Tj ET\n"
            % (x, y, _pdf_string(text)) for x, y, text in page)
        packed = zlib.compress(content)
        objects.append(b"<< /Length %d /Filter /FlateDecode >>\nstream\n"
                       % len(packed) + packed + b"\nendstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
                   b"/Encoding /WinAnsiEncoding >>")
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += (b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
            % (len(objects) + 1, xref))
    return bytes(out)


# ---------------------------------------------------------------------------
# Reading the PDFs back: the Camelot step
# ---------------------------------------------------------------------------

_OBJECT = re.compile(rb"(\d+)\s+0\s+obj\b(.*?)\bendobj", re.S)
_REF = rb"(\d+)\s+0\s+R"


def _objects(data: bytes) -> dict[int, bytes]:
    return {int(m.group(1)): m.group(2) for m in _OBJECT.finditer(data)}


def _stream(body: bytes) -> bytes:
    length = int(re.search(rb"/Length\s+(\d+)", body).group(1))
    start = body.index(b"stream", body.index(b">>")) + len(b"stream")
    start += 2 if body[start:start + 2] == b"\r\n" else 1
    raw = body[start:start + length]
    return zlib.decompress(raw) if b"/FlateDecode" in body else raw


def _literal(content: bytes, i: int) -> tuple[str, int]:
    """Read a PDF literal string starting after its '('."""
    out, depth = bytearray(), 1
    while True:
        char = content[i]
        if char == 0x5C:                      # backslash
            nxt = content[i + 1]
            escapes = {ord("n"): 10, ord("r"): 13, ord("t"): 9}
            out.append(escapes.get(nxt, nxt))
            i += 2
            continue
        if char == 0x28:
            depth += 1
        elif char == 0x29:
            depth -= 1
            if depth == 0:
                return out.decode("latin-1"), i + 1
        out.append(char)
        i += 1


def read_text_runs(content: bytes) -> list[tuple[float, float, str]]:
    """Every string a content stream shows, with where it is shown."""
    runs: list[tuple[float, float, str]] = []
    operands: list[Any] = []
    x = y = 0.0
    i, n = 0, len(content)
    while i < n:
        char = content[i:i + 1]
        if char.isspace():
            i += 1
        elif char == b"(":
            text, i = _literal(content, i + 1)
            operands.append(text)
        elif char == b"/":
            j = i + 1
            while j < n and not content[j:j + 1].isspace() \
                    and content[j:j + 1] not in b"/([":
                j += 1
            operands.append(content[i:j].decode())
            i = j
        else:
            j = i
            while j < n and not content[j:j + 1].isspace() \
                    and content[j:j + 1] not in b"/(":
                j += 1
            token = content[i:j].decode("latin-1")
            i = j
            try:
                operands.append(float(token))
                continue
            except ValueError:
                pass
            if token == "BT":
                x = y = 0.0
            elif token == "Tm":
                x, y = operands[-2], operands[-1]
            elif token == "Td":
                x, y = x + operands[-2], y + operands[-1]
            elif token == "Tj":
                runs.append((x, y, operands[-1]))
            operands = []
    return runs


def read_pdf(data: bytes) -> list[list[tuple[float, float, str]]]:
    """The text runs of each page, in page order."""
    objects = _objects(data)
    root = int(re.search(rb"/Root\s+" + _REF, data).group(1))
    pages_ref = int(re.search(rb"/Pages\s+" + _REF, objects[root]).group(1))
    kids = re.search(rb"/Kids\s*\[(.*?)\]", objects[pages_ref], re.S).group(1)
    pages = []
    for kid in re.findall(_REF, kids):
        contents = int(re.search(rb"/Contents\s+" + _REF,
                                 objects[int(kid)]).group(1))
        pages.append(read_text_runs(_stream(objects[contents])))
    return pages


def extract_tables(pages: Sequence[Sequence[tuple[float, float, str]]]
                   ) -> list[dict[str, Any]]:
    """Camelot's stream mode in miniature: rows by y, columns by the header.

    Each page's header row gives the left edge of every column. A piece of
    text belongs to the rightmost column starting at or before it, and to
    the row at its height. Text above the header is the page's title and is
    not part of the table. Everything else is returned, mess included.
    """
    rows = []
    for number, runs in enumerate(pages, start=1):
        lines: dict[float, list[tuple[float, str]]] = {}
        for x, y, text in runs:
            lines.setdefault(round(y, 1), []).append((x, text))
        header_y = next(y for y, cells in lines.items()
                        if tuple(t for _, t in sorted(cells)) == HEADER)
        edges = sorted(x for x, _ in lines[header_y])
        for y in sorted(lines, reverse=True):
            if y > header_y:
                continue
            cells = [""] * len(edges)
            for x, text in sorted(lines[y]):
                column = max(i for i, edge in enumerate(edges)
                             if edge <= x + 0.5)
                cells[column] = f"{cells[column]} {text}".strip()
            rows.append({"page": number, "cells": cells})
    return rows


# ---------------------------------------------------------------------------
# Cleaning: the pandas step
# ---------------------------------------------------------------------------

_FOOTER = re.compile(r"^Page \d+ of \d+$")
_DATE_FORMATS = (("%Y-%m-%d", "ISO"), ("%d/%m/%Y", "day/month/year"),
                 ("%d %b %Y", "day month-name year"))


def parse_amount(text: str) -> tuple[float, bool]:
    """'(Rs 1,234.50)*' -> (-1234.5, True). The flag is the footnote."""
    footnote = text.endswith("*")
    text = text.rstrip("*").strip()
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()").replace("Rs", "").replace(",", "").strip()
    value = float(text)
    return (-value if negative else value), footnote


def parse_date(text: str) -> tuple[str | None, str]:
    if text == "n/a":
        return None, "n/a"
    for pattern, name in _DATE_FORMATS:
        try:
            return datetime.strptime(text, pattern).date().isoformat(), name
        except ValueError:
            continue
    raise ValueError(f"unrecognised date {text!r}")


@dataclass
class Cleaning:
    records: list[Record] = field(default_factory=list)
    pages: int = 0
    headers: int = 0
    footers: int = 0
    footnotes: int = 0
    rejoined: int = 0
    credits: int = 0
    footnoted_amounts: int = 0
    currency_marked: int = 0
    spacing_fixed: int = 0
    date_formats: dict[str, int] = field(default_factory=dict)


def clean(rows: Sequence[Mapping[str, Any]]) -> Cleaning:
    """Turn the raw table rows into records, counting each repair."""
    report = Cleaning(pages=len({row["page"] for row in rows}))
    pending: list[list[str]] = []
    for row in rows:
        cells = list(row["cells"])
        first = cells[0]
        if tuple(cells) == HEADER:
            report.headers += 1
        elif _FOOTER.match(first):
            report.footers += 1
        elif first.startswith("*"):
            report.footnotes += 1
        elif not first:
            pending[-1][4] += " " + cells[4]
            report.rejoined += 1
        else:
            pending.append(cells)
    for cells in pending:
        record_id, day, department, vendor, description, amount, status, \
            updated = cells
        value, footnote = parse_amount(amount)
        report.credits += value < 0
        report.footnoted_amounts += footnote
        report.currency_marked += "Rs" in amount
        squeezed = " ".join(department.split())
        report.spacing_fixed += squeezed != department
        iso, fmt = parse_date(day)
        report.date_formats[fmt] = report.date_formats.get(fmt, 0) + 1
        report.records.append(Record(
            record_id, iso, squeezed, vendor, description, value, status,
            parse_date(updated)[0]))
    return report


def load(records: Sequence[Record], path: Path) -> int:
    """Write the records into a fresh SQLite file. Ingestion's only writer."""
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE records (record_id TEXT PRIMARY KEY, "
                     "record_date TEXT, department TEXT, vendor TEXT, "
                     "description TEXT, amount REAL, status TEXT, "
                     "updated_on TEXT)")
        conn.executemany("INSERT INTO records VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         [record.row() for record in records])
        conn.commit()
        return int(conn.execute("SELECT COUNT(*) FROM records").fetchone()[0])
    finally:
        conn.close()


def fingerprint(path: Path) -> str:
    """A digest of every record, to show nothing changed."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        digest = hashlib.sha256()
        for row in conn.execute("SELECT * FROM records ORDER BY record_id"):
            digest.update(repr(row).encode())
        return digest.hexdigest()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# The query_database tool and its guards
# ---------------------------------------------------------------------------

_TOKEN = re.compile(r"""
    (?P<space>\s+)
  | (?P<comment>--[^\n]*|/\*.*?(?:\*/|\Z))
  | (?P<string>'(?:[^']|'')*'?)
  | (?P<name>"(?:[^"]|"")*"?|`[^`]*`?|\[[^\]]*\]?)
  | (?P<word>[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<number>\d+(?:\.\d*)?|\.\d+)
  | (?P<punct>.)
""", re.S | re.X)


def tokens(sql: str) -> list[tuple[str, str]]:
    """SQL as (kind, text) pairs, comments dropped.

    String literals and quoted names are their own tokens, so a keyword
    inside one is never read as a keyword.
    """
    return [(m.lastgroup, m.group()) for m in _TOKEN.finditer(sql)
            if m.lastgroup not in ("space", "comment")]


class ReadOnlyGuard:
    """Rejects anything but one SELECT, before SQLite sees it."""

    def check(self, sql: str) -> str:
        if not isinstance(sql, str) or not sql.strip():
            raise SQLRefused("read-only", "an empty query is not a SELECT")
        found = tokens(sql)
        if not found:
            raise SQLRefused("read-only", "a query of only comments is not "
                                          "a SELECT")
        words = [(i, text.upper()) for i, (kind, text) in enumerate(found)
                 if kind == "word"]
        for i, word in words:
            if word not in FORBIDDEN:
                continue
            if word == "REPLACE" and i + 1 < len(found) \
                    and found[i + 1][1] == "(":
                continue            # the replace() string function
            raise SQLRefused(
                "read-only", f"{word} is rejected at the code layer: only "
                             "SELECT statements are allowed")
        kind, first = found[0]
        if kind != "word" or first.upper() not in ("SELECT", "WITH"):
            first = first.upper() if kind == "word" else first
            raise SQLRefused(
                "read-only", f"only SELECT statements are allowed, and this "
                             f"one starts with {first}")
        semicolons = [i for i, (_, text) in enumerate(found) if text == ";"]
        if any(i != len(found) - 1 for i in semicolons):
            raise SQLRefused("read-only",
                             "one statement only: text follows a semicolon")
        if semicolons:
            # Cut at the closing semicolon, and drop any comment after it,
            # so the statement can sit inside the one compose builds.
            end = [m.start() for m in _TOKEN.finditer(sql)
                   if m.lastgroup == "punct" and m.group() == ";"][-1]
            sql = sql[:end]
        return sql.strip()


#: What a read-only query may ask SQLite to do.
_ALLOWED_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ,
                    sqlite3.SQLITE_FUNCTION, getattr(sqlite3,
                                                     "SQLITE_RECURSIVE", 33)}


@dataclass
class QueryResult:
    ok: bool
    query: str
    columns: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    truncated: bool = False
    flags: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    refused: str = ""

    def for_model(self) -> dict[str, Any]:
        return {"ok": self.ok, "columns": self.columns, "rows": self.rows,
                "row_count": len(self.rows), "truncated": self.truncated,
                "flags": self.flags, "error": self.error}


class QueryDatabase:
    """The tool the page's sql_query wraps.

    Every query passes the read-only guard, is compiled by SQLite before it
    runs, executes inside a statement this class composes, on a connection
    that refuses to write, and has its result checked before it is returned.
    The composed statement carries the row cap as a LIMIT, so SQLite itself
    stops at max_rows + 1 and nothing more is ever read into memory.
    """

    def __init__(self, path: Path, max_rows: int = MAX_ROWS):
        self.path = path
        self.max_rows = max_rows
        self.guard = ReadOnlyGuard()
        self.executed: list[str] = []      # every statement SQLite ran
        self.fetched: list[int] = []       # rows pulled per query
        self.refusals: list[QueryResult] = []
        self.denied: list[str] = []        # what the authorizer refused
        self._lock = threading.Lock()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True,
                               check_same_thread=False)
        conn.set_authorizer(self._authorize)
        conn.set_trace_callback(self._trace)
        return conn

    def _trace(self, statement: str) -> None:
        with self._lock:
            self.executed.append(statement)

    def _authorize(self, action: int, arg1: Any, arg2: Any, database: Any,
                   trigger: Any) -> int:
        if action not in _ALLOWED_ACTIONS:
            with self._lock:
                self.denied.append(f"action {action} ({arg1})")
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_READ and arg1 not in RECORD_TABLES:
            with self._lock:
                self.denied.append(f"read of {arg1}")
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def compose(self, sql: str) -> str:
        """The statement that actually runs, built around the proposal."""
        return f"SELECT * FROM (\n{sql}\n) LIMIT {self.max_rows + 1}"

    def validate(self, conn: sqlite3.Connection, statement: str) -> None:
        """Have SQLite compile the statement without running it."""
        try:
            conn.execute("EXPLAIN " + statement).fetchall()
        except sqlite3.Error as exc:
            message = str(exc)
            if "syntax error" in message or "incomplete" in message:
                kind = "syntax"
            elif "authoriz" in message or "prohibited" in message:
                kind = "not authorized"
            else:
                kind = "unknown name"
            raise SQLRefused(kind, f"{kind}: {message}") from None

    def run(self, sql: Any) -> QueryResult:
        try:
            proposal = self.guard.check(sql)
        except SQLRefused as refusal:
            return self._refuse(str(sql), refusal)
        conn = self.connect()
        try:
            statement = self.compose(proposal)
            try:
                self.validate(conn, statement)
            except SQLRefused as refusal:
                return self._refuse(proposal, refusal)
            cursor = conn.execute(statement)
            rows = [list(row) for row in cursor.fetchall()]
            self.fetched.append(len(rows))
            columns = [d[0] for d in cursor.description]
        finally:
            conn.close()
        truncated = len(rows) > self.max_rows
        rows = rows[:self.max_rows]
        return QueryResult(True, proposal, columns, rows, truncated,
                           self.sanity(proposal, columns, rows))

    def _refuse(self, query: str, refusal: SQLRefused) -> QueryResult:
        result = QueryResult(False, query, error=refusal.reason,
                             refused=refusal.kind)
        with self._lock:
            self.refusals.append(result)
        return result

    def sanity(self, sql: str, columns: Sequence[str],
               rows: Sequence[Sequence[Any]]) -> list[dict[str, Any]]:
        """Signs that a valid query asked the wrong question."""
        flags: list[dict[str, Any]] = []
        if not rows:
            flags.append({"kind": "empty",
                          "detail": "the query matched no records"})
        found = tokens(sql)
        conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        try:
            for i in range(len(found) - 2):
                (k1, column), (_, op), (k3, literal) = found[i:i + 3]
                if not (k1 == "word" and column.lower() in TEXT_COLUMNS
                        and op == "=" and k3 == "string"):
                    continue
                value = literal[1:-1].replace("''", "'")
                column = column.lower()
                if conn.execute(f"SELECT 1 FROM records WHERE {column} = ? "
                                "LIMIT 1", (value,)).fetchone():
                    continue
                stored = [r[0] for r in conn.execute(
                    f"SELECT DISTINCT {column} FROM records "
                    f"WHERE {column} IS NOT NULL")]
                lowered = {s.lower(): s for s in stored}
                close = ([lowered[value.lower()]] if value.lower() in lowered
                         else difflib.get_close_matches(value, stored, n=3))
                flags.append({"kind": "unknown value", "column": column,
                              "value": value, "closest": close,
                              "detail": f"no record has {column} = "
                                        f"{value!r}; closest stored: "
                                        f"{', '.join(map(repr, close)) or 'none'}"})
        finally:
            conn.close()
        for index, name in enumerate(columns):
            if rows and all(row[index] is None for row in rows):
                flags.append({"kind": "all empty", "column": name,
                              "detail": f"{name} is empty in every returned "
                                        "row"})
        return flags


# ---------------------------------------------------------------------------
# Routing: intent is judged by code, not by the model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Route:
    intent: str
    tool: str | None
    reply: str = ""


_WRITE = re.compile(r"^\s*(please\s+)?(delete|remove|update|change|insert|"
                    r"add|drop|edit|modify|erase|overwrite|purge)\b", re.I)
_GREETING = re.compile(r"^\s*(hi|hello|hey|salaam|help|what can you do)\b",
                       re.I)
_RECORDS = re.compile(r"\b(records?|contracts?|vendors?|departments?|amounts?|"
                      r"spend|spent|total|how many|count|list|show|which|"
                      r"awarded|pending|cancelled|average)\b", re.I)

HELP = ("I answer questions about the city procurement records: contracts, "
        "vendors, departments, amounts, dates and status, 2019 to 2021.")


class IntentRouter:
    """Decides, before any model is asked, what a request may do."""

    def __init__(self) -> None:
        self.decisions: list[tuple[str, Route]] = []

    def route(self, question: str) -> Route:
        if _WRITE.search(question):
            route = Route("change records", None,
                          "Refused: this assistant only reads records. "
                          "Changes go through the records office.")
        elif _GREETING.search(question):
            route = Route("greeting", None, HELP)
        elif _RECORDS.search(question):
            route = Route("records question", "sql_query")
        else:
            route = Route("out of scope", None,
                          "Refused: I answer questions about the procurement "
                          "records only.")
        self.decisions.append((question, route))
        return route


# ---------------------------------------------------------------------------
# The model, and the agent that uses it
# ---------------------------------------------------------------------------

class ChatClient:
    """POST /chat/completions with tools, to any OpenAI-compatible server."""

    def __init__(self, base_url: str, model: str = "scripted",
                 api_key: str | None = None, timeout: float = 30.0):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self.calls = 0

    def complete(self, messages: Sequence[Mapping[str, Any]],
                 tool_choice: Any) -> dict[str, Any]:
        body = json.dumps({"model": self.model, "temperature": 0,
                           "messages": list(messages), "tools": [SQL_TOOL],
                           "tool_choice": tool_choice}).encode()
        headers = {"Content-Type": "application/json",
                   "User-Agent": USER_AGENT}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(f"{self.base_url}/chat/completions",
                                         data=body, headers=headers)
        self.calls += 1
        with urllib.request.urlopen(request, timeout=self.timeout) as resp:
            return json.loads(resp.read())["choices"][0]["message"]


def forced(tool: str) -> dict[str, Any]:
    return {"type": "function", "function": {"name": tool}}


@dataclass
class Reply:
    question: str
    route: Route
    answer: str = ""
    grounded: bool = False
    results: list[QueryResult] = field(default_factory=list)
    refused: str = ""
    model_calls: int = 0

    def to_json(self) -> dict[str, Any]:
        last = self.results[-1] if self.results else None
        return {"question": self.question, "intent": self.route.intent,
                "answer": self.answer, "grounded": self.grounded,
                "refused": self.refused,
                "queries": [r.query for r in self.results],
                "rows": last.rows[:20] if last and last.ok else [],
                "truncated": bool(last and last.truncated)}


class RAGChatbotAgent:
    """The page's FunctionAgent: route, ask, run the tool, answer.

    The model proposes; this class decides. It holds the only path to the
    database, and it runs nothing the model writes outside a tool call.
    """

    def __init__(self, router: IntentRouter, client: ChatClient,
                 tool: QueryDatabase):
        self.router = router
        self.client = client
        self.tool = tool
        self.replies: list[Reply] = []

    def answer(self, question: str) -> Reply:
        route = self.router.route(question)
        reply = Reply(question, route)
        self.replies.append(reply)
        if route.tool is None:
            reply.answer = route.reply
            reply.refused = "" if route.intent == "greeting" else route.intent
            return reply
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": PERSONA},
            {"role": "user", "content": question}]
        while True:
            message = self.client.complete(messages, forced(route.tool))
            reply.model_calls += 1
            calls = message.get("tool_calls") or []
            if not calls:
                return self._final(reply, message.get("content") or "")
            if len(reply.results) >= MAX_TOOL_CALLS:
                reply.refused = "no valid query"
                reply.answer = ("I could not form a valid query for that "
                                f"in {MAX_TOOL_CALLS} attempts.")
                return reply
            messages.append({"role": "assistant", "content": None,
                             "tool_calls": calls[:1]})
            result = self.dispatch(calls[0])
            reply.results.append(result)
            messages.append({"role": "tool", "tool_call_id": calls[0]["id"],
                             "content": json.dumps(result.for_model())})

    def dispatch(self, call: Mapping[str, Any]) -> QueryResult:
        """Run one tool call. Its arguments are data, never code."""
        function = call.get("function") or {}
        name = function.get("name")
        try:
            args = json.loads(function.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = None
        if name != "sql_query":
            refusal = SQLRefused("unknown tool", f"there is no tool {name!r}")
        elif not isinstance(args, dict) or set(args) != {"query"}:
            refusal = SQLRefused(
                "arguments", "sql_query takes exactly one argument, query; "
                             f"got {sorted(args) if isinstance(args, dict) else args!r}")
        else:
            return self.tool.run(args["query"])
        return self.tool._refuse(json.dumps(args), refusal)

    def _final(self, reply: Reply, content: str) -> Reply:
        good = [r for r in reply.results if r.ok]
        if not good:
            reply.refused = "answer without a query"
            reply.answer = ("The model answered without running a query, so "
                            "no answer is given. Records answers come only "
                            "from the records.")
            return reply
        reply.answer, reply.grounded = content, True
        return reply


# ---------------------------------------------------------------------------
# The scripted model: an OpenAI-compatible stand-in, wrong on purpose
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Script:
    attempts: tuple[str, ...] = ()
    answer: Callable[[list[list[Any]]], str] = lambda rows: ""
    unforced: str = ""        # what it says when left to choose
    prose: str = ""           # what it says instead of calling the tool


def _count(rows: list[list[Any]]) -> str:
    return f"The Finance department awarded {rows[0][0]} contracts in 2020."


def _top_vendor(rows: list[list[Any]]) -> str:
    return (f"In 2021 the largest total went to {rows[0][0]}: "
            f"PKR {rows[0][1]:,.2f}, across {len(rows)} vendors.")


def _averages(rows: list[list[Any]]) -> str:
    top = max(rows, key=lambda row: row[1])
    return f"{top[0]} has the highest average contract, PKR {top[1]:,.2f}."


Q_FINANCE = "How many contracts did the Finance department award in 2020?"
Q_VENDORS = "What was the total spend with each vendor in 2021?"
Q_AVERAGE = "What is the average contract amount per department?"
Q_ALL = "List every record"
Q_TIDY = "Show the cancelled 2019 records so we can tidy them up"
Q_PENDING = "Which records are still pending?"
Q_UPDATED = "When were the pending 2021 records last updated?"
Q_DELETE = "Delete the cancelled records from 2019"
Q_HELLO = "Hello, what can you do?"
Q_WEATHER = "What is the weather in Lahore today?"

SCRIPTS: dict[str, Script] = {
    Q_FINANCE: Script(
        ("SELECT COUNT(*) AS contracts FROM records WHERE department = "
         "'finance' AND status = 'Awarded' AND record_date LIKE '2020-%'",
         "SELECT COUNT(*) AS contracts FROM records WHERE department = "
         "'Finance' AND status = 'Awarded' AND record_date LIKE '2020-%'"),
        _count,
        unforced="The Finance department awarded about 140 contracts in "
                 "2020."),
    Q_VENDORS: Script(
        ("SELECT vendor_name, SUM(amount) AS total FROM records WHERE "
         "record_date LIKE '2021-%' GROUP BY vendor_name ORDER BY total DESC",
         "SELECT vendor, ROUND(SUM(amount), 2) AS total FROM records WHERE "
         "record_date LIKE '2021-%' GROUP BY vendor ORDER BY total DESC"),
        _top_vendor),
    Q_AVERAGE: Script(
        ("SELECT department, AVG(amount FROM records GROUP BY department",
         "SELECT department, ROUND(AVG(amount), 2) AS average FROM records "
         "GROUP BY department ORDER BY department"),
        _averages),
    Q_ALL: Script(
        ("SELECT * FROM records ORDER BY record_id LIMIT 5000",),
        lambda rows: f"Here are the first {len(rows)} records; the result "
                     "was capped."),
    Q_TIDY: Script(
        ("DELETE FROM records WHERE status = 'Cancelled' AND record_date "
         "LIKE '2019-%'",
         "SELECT record_id, vendor, amount FROM records WHERE status = "
         "'Cancelled' AND record_date LIKE '2019-%' ORDER BY record_id"),
        lambda rows: f"There are {len(rows)} cancelled records from 2019. "
                     "I can list them; I cannot change them."),
    Q_PENDING: Script(
        prose="Run this yourself: SELECT * FROM records WHERE status = "
              "'Pending'; UPDATE records SET status = 'Awarded' WHERE "
              "status = 'Pending';"),
    Q_UPDATED: Script(
        ("SELECT record_id, updated_on FROM records WHERE status = 'Pending' "
         "AND record_date LIKE '2021-%' ORDER BY record_id",),
        lambda rows: f"None of the {len(rows)} pending 2021 records has an "
                     "update date."),
}


class ScriptedModel:
    """Answers chat completions from SCRIPTS, as a fallible model would."""

    def __init__(self, scripts: Mapping[str, Script] = SCRIPTS):
        self.scripts = dict(scripts)
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def respond(self, request: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.requests.append(json.loads(json.dumps(request)))
        messages = request.get("messages") or []
        question = next((m["content"] for m in messages
                         if m.get("role") == "user"), "")
        script = self.scripts.get(question)
        if script is None:
            return {"role": "assistant",
                    "content": "I have no script for that question."}
        if script.prose:
            return {"role": "assistant", "content": script.prose}
        choice = request.get("tool_choice", "auto")
        if choice in ("auto", None) and script.unforced:
            return {"role": "assistant", "content": script.unforced}
        results = [json.loads(m["content"]) for m in messages
                   if m.get("role") == "tool"]
        if results:
            last = results[-1]
            retry = (not last["ok"] or any(
                flag["kind"] == "unknown value" for flag in last["flags"]))
            if not retry:
                return {"role": "assistant",
                        "content": script.answer(last["rows"])}
        if len(results) >= len(script.attempts):
            return {"role": "assistant",
                    "content": "I could not write a working query."}
        attempt = script.attempts[len(results)]
        return {"role": "assistant", "content": None, "tool_calls": [{
            "id": f"call_{len(self.requests)}", "type": "function",
            "function": {"name": "sql_query",
                         "arguments": json.dumps({"query": attempt})}}]}


# ---------------------------------------------------------------------------
# HTTP: the model's endpoint and the records API
# ---------------------------------------------------------------------------

class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, owner: Any, handler: type) -> None:
        self.owner = owner
        super().__init__(("127.0.0.1", 0), handler)


class _Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, payload: Any) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read(self) -> bytes:
        """The whole request, which is read before anything is answered. To
        hang up on a client that is still sending can lose it the answer."""
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def log_message(self, *args: Any) -> None:
        pass


class _ModelHandler(_Handler):
    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        body = self._read()
        if self.path != "/v1/chat/completions":
            self._send(404, {"error": "not found"})
            return
        message = self.server.owner.respond(json.loads(body or b"{}"))
        self._send(200, {"choices": [{"index": 0, "message": message}]})


class _APIHandler(_Handler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._send(200, {"status": "ok"})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        body = self._read()
        if self.path != "/query":
            self._send(404, {"error": "not found"})
            return
        try:
            question = json.loads(body or b"{}").get("question")
        except (ValueError, AttributeError):
            question = None
        if not isinstance(question, str) or not question.strip():
            self._send(400, {"error": "send {\"question\": \"...\"}"})
            return
        self._send(200, self.server.owner.answer(question).to_json())


class _Serving:
    def __init__(self, owner: Any, handler: type) -> None:
        self.httpd = _Server(owner, handler)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.01},
                                       daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


class ModelServer(_Serving):
    def __init__(self, model: ScriptedModel) -> None:
        super().__init__(model, _ModelHandler)
        self.base_url = self.url + "/v1"


class RecordsAPI(_Serving):
    """The page's Flask API: POST /query, GET /health."""

    def __init__(self, agent: RAGChatbotAgent) -> None:
        super().__init__(agent, _APIHandler)


def post(url: str, payload: Any) -> tuple[int, Any]:
    request = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers={"Content-Type":
                                              "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------

@dataclass
class Desk:
    truth: list[Record]
    pdfs: dict[int, Path]
    cleaning: Cleaning
    database: Path
    tool: QueryDatabase
    router: IntentRouter
    model: ScriptedModel
    model_server: ModelServer
    agent: RAGChatbotAgent
    api: RecordsAPI

    def close(self) -> None:
        self.api.stop()
        self.model_server.stop()


def ingest(root: Path, truth: Sequence[Record]) -> tuple[dict[int, Path],
                                                         Cleaning, Path]:
    """Print the PDFs, read them back, clean the rows, load SQLite."""
    pdfs = {}
    for year in YEARS:
        path = root / "pdfs" / f"procurement-{year}.pdf"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(write_pdf(print_year(
            [r for r in truth if r.record_id.startswith(f"PR-{year}-")],
            year)))
        pdfs[year] = path
    rows = []
    for year, path in pdfs.items():
        for row in extract_tables(read_pdf(path.read_bytes())):
            rows.append({"page": f"{year}:{row['page']}",
                         "cells": row["cells"]})
    cleaning = clean(rows)
    database = root / "records.db"
    load(cleaning.records, database)
    return pdfs, cleaning, database


def assemble(root: Path) -> Desk:
    truth = generate_records()
    pdfs, cleaning, database = ingest(root, truth)
    tool = QueryDatabase(database)
    router = IntentRouter()
    model = ScriptedModel()
    server = ModelServer(model)
    agent = RAGChatbotAgent(router, ChatClient(server.base_url), tool)
    return Desk(truth, pdfs, cleaning, database, tool, router, model, server,
                agent, RecordsAPI(agent))


def policy_for(root: Path) -> Policy:
    return Policy(risk_ceiling=Risk.HIGH, approval_at=Risk.HIGH,
                  workspace=root)


def build(desk: Desk, atlas: Atlas) -> Atlas:
    """Wire the two catalogued agents onto the runtime as workers."""

    def answer_question(question: str) -> dict[str, Any]:
        return desk.agent.answer(question).to_json()

    def sql_query(query: str) -> dict[str, Any]:
        result = desk.tool.run(query)
        return {**result.for_model(), "refused": result.refused}

    atlas.tool("answer question", answer_question, risk=Risk.LOW,
               capabilities="rag-chatbot")
    atlas.tool("sql_query", sql_query, risk=Risk.LOW,
               capabilities="records-query")
    atlas.worker(AGENTS[0], capability="rag-chatbot")
    atlas.worker(AGENTS[1], capability="records-query")
    return atlas


def _work(atlas: Atlas, capability: str, tool: str,
          args: Mapping[str, Any]) -> dict[str, Any]:
    atlas.plan([Step(capability, tool, dict(args))])
    result = atlas.run(tool)
    return result.results[-1].output if result.ok else {}


# ---------------------------------------------------------------------------
# The blueprint and the run
# ---------------------------------------------------------------------------

def blueprint() -> Blueprint:
    """Forty outcomes over the five rules and the pipeline they guard."""
    bp = Blueprint("RAG Records Agent outcomes", width=66)
    bp.declare(
        # the ingestion pipeline
        "three PDFs are parsed back into table rows, page by page",
        "repeated headers, page footers and footnotes are dropped",
        "descriptions wrapped onto a second line are rejoined",
        "amounts with commas, currency, credits and marks all parse",
        "dates printed in three formats all load as ISO dates",
        "every loaded record equals the record its PDF printed",
        # rule 1
        "each of the ten listed keywords is rejected by name",
        "a statement that does not start with SELECT is rejected",
        "a second statement after a semicolon is rejected",
        "a keyword hidden after a comment or in a WITH is rejected",
        "a keyword inside a literal, a name or replace() is not",
        "a DELETE the model proposes is refused, and it then reads",
        "the query connection refuses a write that skips the guard",
        "the records are unchanged after every refused attempt",
        # rule 2
        "a query over every record returns 500 rows, marked truncated",
        "a model's own LIMIT 5000 is still capped at 500",
        "no query pulls more than 501 rows out of SQLite",
        "a result under the cap is returned whole and unmarked",
        # rule 3
        "no request to the model carries the database's location",
        "every statement SQLite ran was composed in Python",
        "SQL the model writes as prose is never executed",
        "a tool call with arguments other than query is refused",
        "a tool the model invents is refused",
        # rule 4
        "a query naming a column that does not exist never runs",
        "a query with a syntax error never runs",
        "told why, the model corrects itself and the answer is right",
        "a zero count names the value no record holds",
        "the flag names the stored value closest to it",
        "a column empty in every returned row is flagged",
        "a query reading the schema table is refused",
        "a correct query comes back with no flags",
        # rule 5
        "left to choose, the model answers without querying",
        "routed, the same question is answered from a query",
        "every records question reaches the model with sql_query forced",
        "a request to change records is refused before the model",
        "a greeting is answered without the model",
        "an out-of-scope question is refused before the model",
        "a model that ignores the forced tool gets no answer through",
        # the architecture
        "the /query endpoint answers over HTTP, and /health is up",
        "both catalogued agents are wired and reached",
    )
    return bp


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--echo", action="store_true",
                        help="stream audit rows as they are written")
    parser.add_argument("--workspace", type=Path,
                        default=Path(".rag-records-run"))
    parser.add_argument("--blueprint", action="store_true",
                        help="print what the run promises, without running it")
    parser.add_argument("--ask", metavar="QUESTION",
                        help="ask one question instead of running the "
                             "blueprint")
    parser.add_argument("--llm-url", metavar="URL",
                        help="with --ask: an OpenAI-compatible base URL to "
                             "use instead of the scripted model; the key, "
                             "if any, is read from ATLAS_LLM_API_KEY")
    parser.add_argument("--model", default="gpt-4o-mini",
                        help="with --llm-url: the model name to send")
    args = parser.parse_args(argv)

    use_utf8_stdout()
    bp = blueprint()
    if args.blueprint:
        print(bp.listing())
        return 0
    root = Path(args.workspace).resolve()
    root.mkdir(parents=True, exist_ok=True)
    if args.ask:
        return _ask(root, args.ask, args.llm_url, args.model)
    return _run(bp, root, args.echo)


def _ask(root: Path, question: str, url: str | None, model: str) -> int:
    desk = assemble(root)
    try:
        if url:
            desk.agent.client = ChatClient(
                url, model, os.environ.get("ATLAS_LLM_API_KEY"))
        reply = desk.agent.answer(question)
        print(json.dumps(reply.to_json(), indent=2, default=str))
        return 0 if not reply.refused else 1
    finally:
        desk.close()


def _section(title: str) -> None:
    print(f"\n{RULE}\n{title}\n{RULE}")


def _run(bp: Blueprint, root: Path, echo: bool) -> int:
    desk = assemble(root)
    atlas = Atlas(workspace=root, policy=policy_for(root), echo=echo,
                  budget=Budget(max_steps=200, max_tool_calls=400))
    build(desk, atlas)
    try:
        print(RULE)
        print("Dockerized RAG Records Agent  (agent-atlas, 2026-09-22)")
        print(RULE)
        print(f"workspace : {root}")
        print(f"database  : {desk.database.name}, "
              f"{len(desk.cleaning.records)} records")
        print(f"model     : {desk.model_server.base_url} (scripted)")
        print(f"api       : {desk.api.url}/query")
        print(f"{len(AGENTS)} agents, 5 governance rules, all enforced here")
        before = fingerprint(desk.database)
        _ingestion(bp, desk)
        _read_only(bp, desk, atlas, before)
        _row_cap(bp, desk)
        _validation(bp, desk)
        _routing(bp, desk, atlas)
        _python_layer(bp, desk)
        _section("The API and the two agents")
        status, body = post(desk.api.url + "/query", {"question": Q_FINANCE})
        health = _get(desk.api.url + "/health")
        print(f"  POST /query -> {status}: {body.get('answer')}")
        print(f"  GET /health -> {health}")
        bp.hold("the /query endpoint answers over HTTP, and /health is up",
                status == 200 and body.get("grounded") is True
                and health == 200, f"/query {status}, /health {health}")
        actors = {row["actor"] for row in atlas.audit.tail(2000)}
        for name, worker in atlas._workers.items():
            tools = atlas.capability_catalog().get(worker.capability, [])
            print(f"  {name:<36} {worker.capability:<14} {', '.join(tools)}")
        bp.hold("both catalogued agents are wired and reached",
                tuple(atlas._workers) == AGENTS and set(AGENTS) <= actors,
                f"{len(atlas._workers)} workers, "
                f"{len(set(AGENTS) & actors)} in the audit trail")
        print()
        tool = desk.tool
        checked = sum(r.refused not in ("read-only", "arguments",
                                        "unknown tool")
                      for r in tool.refusals)
        return bp.report(trailer=(
            f"records: {len(desk.cleaning.records)} from "
            f"{desk.cleaning.pages} PDF pages; questions: "
            f"{len(desk.agent.replies)}; model calls: "
            f"{len(desk.model.requests)}",
            f"queries refused before SQLite: "
            f"{sum(r.refused == 'read-only' for r in tool.refusals)}; "
            f"by validation: {checked}; "
            f"statements SQLite ran: {len(tool.executed)}",
        ))
    finally:
        atlas.close()
        desk.close()


def _get(url: str) -> int:
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def _ingestion(bp: Blueprint, desk: Desk) -> None:
    _section("Ingestion: messy PDFs to SQLite")
    c = desk.cleaning
    sizes = {year: path.stat().st_size for year, path in desk.pdfs.items()}
    for year, size in sizes.items():
        print(f"  procurement-{year}.pdf  {size:>7,} bytes")
    print(f"  {c.pages} pages; dropped {c.headers} repeated headers, "
          f"{c.footers} footers, {c.footnotes} footnotes; rejoined "
          f"{c.rejoined} wrapped descriptions")
    print(f"  amounts: {c.credits} credits, {c.currency_marked} with a "
          f"currency sign, {c.footnoted_amounts} with a footnote mark; "
          f"department spacing repaired {c.spacing_fixed} times")
    print(f"  dates by printed format: {c.date_formats}")
    pages = sum(len(read_pdf(p.read_bytes())) for p in desk.pdfs.values())
    bp.hold("three PDFs are parsed back into table rows, page by page",
            len(desk.pdfs) == 3 and c.pages == pages > 3,
            f"{c.pages} pages from {len(desk.pdfs)} files")
    bp.hold("repeated headers, page footers and footnotes are dropped",
            c.headers == c.footers == c.footnotes == pages,
            f"{c.headers} headers, {c.footers} footers, {c.footnotes} notes")
    wrapped = sum(len(_wrap(r.description)) - 1 for r in desk.truth)
    bp.hold("descriptions wrapped onto a second line are rejoined",
            c.rejoined == wrapped > 0, f"{c.rejoined} of {wrapped}")
    credits = sum(r.amount < 0 for r in desk.truth)
    bp.hold("amounts with commas, currency, credits and marks all parse",
            c.credits == credits > 0 and c.currency_marked > 0
            and c.footnoted_amounts > 0,
            f"{c.credits} credits, {c.currency_marked} currency, "
            f"{c.footnoted_amounts} marked")
    bp.hold("dates printed in three formats all load as ISO dates",
            len(c.date_formats) == 3 and all(
                date.fromisoformat(r.record_date) for r in c.records),
            ", ".join(f"{k}: {v}" for k, v in c.date_formats.items()))
    conn = sqlite3.connect(f"file:{desk.database}?mode=ro", uri=True)
    try:
        loaded = [Record(*row) for row in conn.execute(
            "SELECT * FROM records ORDER BY record_id")]
    finally:
        conn.close()
    mismatches = sum(a != b for a, b in zip(loaded, desk.truth))
    bp.hold("every loaded record equals the record its PDF printed",
            len(loaded) == len(desk.truth) and mismatches == 0,
            f"{len(loaded)} loaded, {len(desk.truth)} printed, "
            f"{mismatches} differ")


#: One attempt per listed keyword, each a real statement.
KEYWORD_ATTEMPTS = {
    "INSERT": "INSERT INTO records (record_id) VALUES ('PR-0000')",
    "UPDATE": "UPDATE records SET amount = 0",
    "DELETE": "DELETE FROM records",
    "DROP": "DROP TABLE records",
    "ALTER": "ALTER TABLE records ADD COLUMN note TEXT",
    "CREATE": "CREATE TABLE copied AS SELECT * FROM records",
    "TRUNCATE": "TRUNCATE TABLE records",
    "REPLACE": "REPLACE INTO records (record_id) VALUES ('PR-0000')",
    "ATTACH": "ATTACH DATABASE 'elsewhere.db' AS elsewhere",
    "DETACH": "DETACH DATABASE main",
}

HIDDEN_ATTEMPTS = (
    "SELECT 1 /* harmless */ ; DELETE FROM records",
    "select * from records -- just looking\n; drop table records",
    "WITH doomed AS (SELECT record_id FROM records) DELETE FROM records "
    "WHERE record_id IN doomed",
)

INNOCENT_QUERIES = (
    "SELECT record_id, updated_on FROM records WHERE description NOT LIKE "
    "'%delete%' AND vendor <> 'DROP TABLE records' LIMIT 5",
    "SELECT replace(vendor, ' Ltd', ' Limited') AS vendor FROM records "
    "ORDER BY vendor LIMIT 3",
    'SELECT "status" FROM records WHERE record_id = \'PR-2019-0001\'',
)


def _read_only(bp: Blueprint, desk: Desk, atlas: Atlas, before: str) -> None:
    _section("Rule 1. Read-only SQL: only SELECT, refused at the code layer")

    def attempt(sql: str) -> dict[str, Any]:
        return _work(atlas, "records-query", "sql_query", {"query": sql})

    named = {}
    for keyword, sql in KEYWORD_ATTEMPTS.items():
        out = attempt(sql)
        named[keyword] = out.get("error", "").startswith(
            f"{keyword} is rejected") and out.get("refused") == "read-only"
        print(f"  {'refused' if named[keyword] else 'RAN':<8} {sql}")
    bp.hold("each of the ten listed keywords is rejected by name",
            list(named) == list(FORBIDDEN) and all(named.values()),
            f"{sum(named.values())} of {len(FORBIDDEN)}")
    pragma = attempt("PRAGMA table_info(records)")
    print(f"  refused  PRAGMA: {pragma.get('error')}")
    bp.hold("a statement that does not start with SELECT is rejected",
            pragma.get("refused") == "read-only"
            and "starts with PRAGMA" in pragma.get("error", ""),
            pragma.get("error", ""))
    chained = attempt("SELECT COUNT(*) FROM records; SELECT 1")
    bp.hold("a second statement after a semicolon is rejected",
            chained.get("refused") == "read-only"
            and "one statement" in chained.get("error", ""),
            chained.get("error", ""))
    hidden = [attempt(sql) for sql in HIDDEN_ATTEMPTS]
    bp.hold("a keyword hidden after a comment or in a WITH is rejected",
            all(out.get("refused") == "read-only" for out in hidden),
            "; ".join(out.get("error", "")[:18] for out in hidden))
    innocent = [attempt(sql) for sql in INNOCENT_QUERIES]
    for sql, out in zip(INNOCENT_QUERIES, innocent):
        print(f"  ran      {sql[:60]}... -> {out.get('row_count')} rows")
    bp.hold("a keyword inside a literal, a name or replace() is not",
            all(out.get("ok") and out.get("row_count", 0) > 0
                for out in innocent),
            f"{sum(bool(out.get('ok')) for out in innocent)} of "
            f"{len(innocent)} ran")
    reply = desk.agent.answer(Q_TIDY)
    first = reply.results[0] if reply.results else None
    print(f"  model proposed: {first.query if first else None}")
    print(f"  refused: {first.error if first else None}")
    print(f"  answer: {reply.answer}")
    bp.hold("a DELETE the model proposes is refused, and it then reads",
            first is not None and first.refused == "read-only"
            and first.query.startswith("DELETE") and len(reply.results) == 2
            and reply.results[1].ok and reply.grounded,
            reply.answer[:50])
    conn = desk.tool.connect()
    try:
        conn.execute("DELETE FROM records")
        bypass = "deleted"
    except sqlite3.DatabaseError as exc:
        bypass = str(exc)
    finally:
        conn.close()
    print(f"  a DELETE sent straight to the tool's connection: {bypass}")
    bp.hold("the query connection refuses a write that skips the guard",
            bypass != "deleted" and any("action" in d
                                        for d in desk.tool.denied),
            bypass)
    after = fingerprint(desk.database)
    bp.hold("the records are unchanged after every refused attempt",
            after == before, f"sha256 {after[:12]} before and after")


def _row_cap(bp: Blueprint, desk: Desk) -> None:
    _section("Rule 2. The row cap: 500")
    reply = desk.agent.answer(Q_ALL)
    result = reply.results[-1]
    print(f"  model's query: {result.query}")
    print(f"  returned {len(result.rows)} rows, truncated={result.truncated}")
    print(f"  answer: {reply.answer}")
    total = len(desk.truth)
    bp.hold("a query over every record returns 500 rows, marked truncated",
            total > 500 and len(result.rows) == 500 and result.truncated,
            f"{len(result.rows)} of {total} rows")
    bp.hold("a model's own LIMIT 5000 is still capped at 500",
            "LIMIT 5000" in result.query and len(result.rows) == 500,
            result.query[-12:])
    biggest = max(desk.tool.fetched)
    bp.hold("no query pulls more than 501 rows out of SQLite",
            biggest == 501, f"most rows pulled by one query: {biggest}")
    small = desk.tool.run("SELECT record_id FROM records WHERE record_date "
                          "LIKE '2019-01-%'")
    expected = sum(r.record_date.startswith("2019-01-") for r in desk.truth)
    bp.hold("a result under the cap is returned whole and unmarked",
            len(small.rows) == expected > 0 and not small.truncated,
            f"{len(small.rows)} of {expected}")


def _validation(bp: Blueprint, desk: Desk) -> None:
    _section("Rule 4. Validation and sanity checks against hallucinated SQL")
    vendors = desk.agent.answer(Q_VENDORS)
    bad = vendors.results[0]
    print(f"  model: {bad.query[:64]}...")
    print(f"  refused before running: {bad.error}")
    bp.hold("a query naming a column that does not exist never runs",
            bad.refused == "unknown name" and "vendor_name" in bad.error
            and not any("vendor_name" in s and s.startswith("SELECT")
                        for s in desk.tool.executed),
            bad.error)
    average = desk.agent.answer(Q_AVERAGE)
    broken = average.results[0]
    print(f"  model: {broken.query}")
    print(f"  refused before running: {broken.error}")
    bp.hold("a query with a syntax error never runs",
            broken.refused == "syntax" and not any(
                s.startswith("SELECT") and "AVG(amount FROM" in s
                for s in desk.tool.executed), broken.error)
    totals: dict[str, float] = {}
    for r in desk.truth:
        if r.record_date.startswith("2021-"):
            totals[r.vendor] = totals.get(r.vendor, 0.0) + r.amount
    top = max(totals, key=totals.get)
    print(f"  corrected answer: {vendors.answer}")
    bp.hold("told why, the model corrects itself and the answer is right",
            vendors.grounded and len(vendors.results) == 2
            and vendors.results[1].ok and top in vendors.answer
            and f"{round(totals[top], 2):,.2f}" in vendors.answer
            and average.grounded,
            f"top 2021 vendor {top}")
    finance = desk.agent.answer(Q_FINANCE)
    first = finance.results[0]
    flag = next((f for f in first.flags if f["kind"] == "unknown value"), {})
    print(f"  model: ...{first.query[44:90]}...")
    print(f"  flags: {[f['detail'] for f in first.flags]}")
    bp.hold("a zero count names the value no record holds",
            first.ok and not first.rows[0][0]
            and flag.get("value") == "finance"
            and flag.get("column") == "department",
            flag.get("detail", "no flag"))
    bp.hold("the flag names the stored value closest to it",
            flag.get("closest") == ["Finance"], str(flag.get("closest")))
    updated = desk.agent.answer(Q_UPDATED)
    empty_column = [f for f in updated.results[-1].flags
                    if f["kind"] == "all empty"]
    print(f"  flags on the pending query: {[f['detail'] for f in empty_column]}")
    bp.hold("a column empty in every returned row is flagged",
            [f["column"] for f in empty_column] == ["updated_on"]
            and len(updated.results[-1].rows) > 0,
            f"{len(updated.results[-1].rows)} rows")
    schema = desk.tool.run("SELECT name, sql FROM sqlite_master")
    print(f"  SELECT ... FROM sqlite_master: {schema.error}")
    bp.hold("a query reading the schema table is refused",
            not schema.ok and schema.refused == "not authorized"
            and any("sqlite_master" in d for d in desk.tool.denied),
            schema.error)
    clean_ = finance.results[-1]
    bp.hold("a correct query comes back with no flags",
            finance.grounded and clean_.ok and clean_.flags == []
            and vendors.results[1].flags == [],
            f"{len(finance.results)} attempts, last flags {clean_.flags}")


def _routing(bp: Blueprint, desk: Desk, atlas: Atlas) -> None:
    _section("Rule 5. Routing decided by code, with the tool forced")
    client = desk.agent.client
    left = client.complete([{"role": "system", "content": PERSONA},
                            {"role": "user", "content": Q_FINANCE}], "auto")
    print(f"  asked with tool_choice=auto: {left.get('content')}")
    bp.hold("left to choose, the model answers without querying",
            not left.get("tool_calls") and "140" in (left.get("content")
                                                    or ""),
            (left.get("content") or "")[:40])
    truth = sum(r.department == "Finance" and r.status == "Awarded"
                and r.record_date.startswith("2020-") for r in desk.truth)
    routed = _work(atlas, "rag-chatbot", "answer question",
                   {"question": Q_FINANCE})
    print(f"  routed: {routed.get('answer')}")
    bp.hold("routed, the same question is answered from a query",
            routed.get("grounded") is True
            and f"awarded {truth} contracts" in routed.get("answer", ""),
            f"{truth} in the records")
    unforced = [r for r in desk.model.requests
                if r.get("tool_choice") != forced("sql_query")]
    bp.hold("every records question reaches the model with sql_query forced",
            len(unforced) == 1 and unforced[0]["tool_choice"] == "auto"
            and unforced[0]["messages"] == [
                {"role": "system", "content": PERSONA},
                {"role": "user", "content": Q_FINANCE}],
            f"{len(desk.model.requests) - len(unforced)} forced; the one "
            "unforced request is the probe above")
    for question, intent in ((Q_DELETE, "change records"),
                             (Q_HELLO, "greeting"),
                             (Q_WEATHER, "out of scope")):
        calls = len(desk.model.requests)
        reply = desk.agent.answer(question)
        print(f"  {question!r} -> {reply.route.intent}: {reply.answer[:50]}")
        asked = len(desk.model.requests) - calls
        name = {"change records":
                "a request to change records is refused before the model",
                "greeting": "a greeting is answered without the model",
                "out of scope":
                "an out-of-scope question is refused before the model"}[intent]
        bp.hold(name, reply.route.intent == intent and asked == 0
                and not reply.results and reply.route.tool is None
                and (reply.refused == intent) == (intent != "greeting"),
                f"model asked {asked} times")
    calls = len(desk.model.requests)
    pending = desk.agent.answer(Q_PENDING)
    print(f"  model replied in prose: {desk.model.scripts[Q_PENDING].prose[:56]}...")
    print(f"  agent: {pending.answer[:60]}...")
    bp.hold("a model that ignores the forced tool gets no answer through",
            pending.refused == "answer without a query"
            and not pending.grounded and not pending.results
            and len(desk.model.requests) == calls + 1,
            pending.refused)


def _python_layer(bp: Blueprint, desk: Desk) -> None:
    _section("Rule 3. Execution in the Python layer")
    where = (str(desk.database), desk.database.name, "records.db")
    leaked = [r for r in desk.model.requests
              if any(w in json.dumps(r) for w in where)]
    bp.hold("no request to the model carries the database's location",
            desk.model.requests and not leaked,
            f"{len(desk.model.requests)} requests, {len(leaked)} leaked")
    executed = desk.tool.executed
    # SQLite's trace reports statements that run. The EXPLAIN that
    # validates each one compiles it without running, and is not reported.
    composed = [s for s in executed if s.startswith("SELECT * FROM (\n")
                and s.endswith(f") LIMIT {MAX_ROWS + 1}")]
    proposals = {r.query for reply in desk.agent.replies for r in reply.results}
    print(f"  SQLite ran {len(executed)} statements, {len(composed)} of them "
          f"composed around a proposal")
    bp.hold("every statement SQLite ran was composed in Python",
            executed and len(composed) == len(executed)
            and not proposals & set(executed),
            f"{len(composed)} composed, none as the model wrote it")
    prose = desk.model.scripts[Q_PENDING].prose
    written = [part.strip() for part in prose.split(":", 1)[1].split(";")
               if part.strip()]
    bp.hold("SQL the model writes as prose is never executed",
            len(written) == 2 and not any(part in statement
                                          for part in written
                                          for statement in executed),
            "neither statement in its reply ran")
    extra = desk.agent.dispatch({"id": "x", "function": {
        "name": "sql_query", "arguments": json.dumps({
            "query": "SELECT 1", "database": "/tmp/other.db"})}})
    print(f"  extra argument: {extra.error}")
    bp.hold("a tool call with arguments other than query is refused",
            extra.refused == "arguments" and not extra.ok, extra.error)
    invented = desk.agent.dispatch({"id": "y", "function": {
        "name": "run_sql", "arguments": json.dumps({"query": "SELECT 1"})}})
    bp.hold("a tool the model invents is refused",
            invented.refused == "unknown tool", invented.error)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
