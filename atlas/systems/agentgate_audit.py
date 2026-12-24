"""AgentGate's audit log, its check, and the report made from it.

The log is one JSON object to a line. Each holds the hash of the one before
it, and its own over everything else in it, so a line that is changed, moved or
taken out breaks the chain at that place. ``verify`` says where.

A chain cannot show that lines were cut off its *end*, or that somebody who
can write the file wrote all of it again. ``verify`` gives the hash of the last
line, the head. Kept anywhere else, it settles both: given back to ``verify``,
it has to be in the file.

Every entry goes through a ``Redactor`` before it is written, the whole of it:
not only arguments, but tool names, ids and error texts, all of which the
other side chooses.
"""

from __future__ import annotations

import contextlib
import hashlib
import html
import json
import os
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

from ..errors import AtlasError
from ..redact import Redactor

GENESIS = "0" * 64
#: The most of one entry that is kept. What is longer is cut, and says so.
LONGEST = 16_384


class AuditBroken(AtlasError):
    """The log is not what was written to it."""

    def __init__(self, line: int, reason: str):
        self.line, self.reason = line, reason
        super().__init__(f"line {line}: {reason}")


def _seal(entry: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(
        {k: v for k, v in entry.items() if k != "hash"}, sort_keys=True,
        separators=(",", ":")).encode("ascii")).hexdigest()


@contextlib.contextmanager
def _locked(path: Path, seconds: float = 10.0) -> Iterator[None]:
    """Held by one process at a time, and let go of by a crash."""
    with open(path, "a+b") as handle:
        end = time.monotonic() + seconds
        while True:
            try:
                _lock(handle.fileno())
                break
            except OSError:
                if time.monotonic() > end:
                    raise AtlasError(f"{path.name} is held by another "
                                     f"process") from None
                time.sleep(0.01)
        try:
            yield
        finally:
            _unlock(handle.fileno())


if os.name == "nt":                         # pragma: no cover
    import msvcrt

    def _lock(handle: int) -> None:
        os.lseek(handle, 0, os.SEEK_SET)
        msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)

    def _unlock(handle: int) -> None:
        os.lseek(handle, 0, os.SEEK_SET)
        msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(handle: int) -> None:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(handle: int) -> None:
        fcntl.flock(handle, fcntl.LOCK_UN)


class AuditLog:
    """Appends sealed, redacted entries. Several gates may share a file."""

    def __init__(self, path: Path, redactor: Redactor,
                 clock: Callable[[], float] = time.time):
        self.path, self.redactor, self.clock = path, redactor, clock
        path.parent.mkdir(parents=True, exist_ok=True)
        self.guard = path.with_name(path.name + ".lock")
        self.lock = threading.Lock()
        self.head, self.seq, self.size = GENESIS, 0, 0
        with self.lock, _locked(self.guard):
            self._catch_up()                # refuses to go on from a broken one

    def _catch_up(self) -> None:
        """Take in what another gate has written since."""
        size = self.path.stat().st_size if self.path.exists() else 0
        if size == self.size:
            return
        if size < self.size:
            raise AuditBroken(self.seq, "the log is shorter than it was")
        with open(self.path, "rb") as handle:
            handle.seek(self.size)
            for entry in _entries(handle.read(), self.seq, self.head):
                self.seq, self.head = entry["seq"], entry["hash"]
        self.size = size

    def add(self, **fields: Any) -> dict[str, Any]:
        """Write one entry down, on the disk, before returning."""
        with self.lock, _locked(self.guard):
            self._catch_up()
            when = datetime.fromtimestamp(self.clock(), timezone.utc)
            entry = {"seq": self.seq + 1,
                     "at": when.isoformat(timespec="milliseconds"),
                     **_short(self.redactor.value(fields)),
                     "prev_hash": self.head}
            entry["hash"] = _seal(entry)
            line = json.dumps(entry, separators=(",", ":")).encode("ascii")
            new = not self.path.exists()
            handle = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND
                             | getattr(os, "O_BINARY", 0), 0o600)
            try:
                os.write(handle, line + b"\n")
                os.fsync(handle)
            finally:
                os.close(handle)
            if new and os.name == "posix":
                folder = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(folder)
                finally:
                    os.close(folder)
            self.seq, self.head = entry["seq"], entry["hash"]
            self.size += len(line) + 1
            return entry


def _short(fields: dict[str, Any]) -> dict[str, Any]:
    """Fields that fit in an entry. They are redacted before they are cut,
    or a credential could be cut into something unlike one."""
    return {key: value if len(text := json.dumps(value)) <= LONGEST else
            {"cut": text[:LONGEST // 8], "characters": len(text)}
            for key, value in fields.items()}


def _entries(data: bytes, seq: int, head: str) -> Iterator[dict[str, Any]]:
    """The entries in a stretch of log, each checked against the last."""
    lines = data.split(b"\n")
    if lines.pop():
        raise AuditBroken(seq + len(lines) + 1, "it is not finished")
    for line in lines:
        seq += 1
        try:
            entry = json.loads(line)
            sealed = _seal(entry)
        except (ValueError, AttributeError):
            raise AuditBroken(seq, "it is not an entry") from None
        if entry.get("prev_hash") != head:
            raise AuditBroken(seq, "it does not follow the line before it")
        if entry.get("seq") != seq:
            raise AuditBroken(seq, "its number is wrong")
        if entry.get("hash") != sealed:
            raise AuditBroken(seq, "it was changed after it was written")
        head = sealed
        yield entry


def read(path: Path, head: str | None = None) -> list[dict[str, Any]]:
    """Every entry, if the chain holds and the known head is in it."""
    try:
        found = list(_entries(path.read_bytes(), 0, GENESIS))
    except FileNotFoundError:
        raise AtlasError(f"there is no log at {path}") from None
    if head is not None and head not in {e["hash"] for e in found}:
        raise AuditBroken(len(found), f"the head {head[:12]} is not in the "
                                      f"log: lines were cut off or written "
                                      f"again")
    return found


# ---------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------

_STYLE = """
:root{color-scheme:light dark;--ink:#1d2430;--soft:#5b6675;--line:#d9dee5;
--page:#f7f8fa;--card:#fff;--deny:#b3261e;--redact:#8a5a00;--log:#275da8;
--allow:#1f6f43}
@media(prefers-color-scheme:dark){:root{--ink:#e7ebf0;--soft:#9aa6b5;
--line:#323a45;--page:#14181d;--card:#1b2027;--deny:#ff8a80;--redact:#f0b957;
--log:#8ab6f5;--allow:#7fd1a0}}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);
font:15px/1.5 system-ui,sans-serif}
main{max-width:1080px;margin:0 auto;padding:32px 20px}
h1{font-size:24px;margin:0 0 4px}h2{font-size:17px;margin:32px 0 10px}
p{margin:0 0 12px;color:var(--soft)}
.sums{display:flex;flex-wrap:wrap;gap:12px;margin:20px 0}
.sum{background:var(--card);border:1px solid var(--line);border-radius:8px;
padding:12px 18px;min-width:110px}
.sum b{display:block;font-size:26px;line-height:1.2;
font-variant-numeric:tabular-nums}
.wide{overflow-x:auto;background:var(--card);border:1px solid var(--line);
border-radius:8px}
table{border-collapse:collapse;width:100%}
th,td{text-align:left;padding:8px 12px;border-bottom:1px solid var(--line);
vertical-align:top}
tr:last-child td{border-bottom:0}
th{font-size:13px;color:var(--soft);font-weight:600}
code{font:13px/1.45 ui-monospace,monospace;overflow-wrap:anywhere}
.deny{color:var(--deny)}.redact{color:var(--redact)}.log{color:var(--log)}
.time{white-space:nowrap}.allow{color:var(--allow)}td.allow,td.deny,td.redact,td.log{font-weight:600}
"""


def report(entries: list[dict[str, Any]], title: str = "AgentGate") -> str:
    """One page with no script and nothing to fetch. Everything on it that
    came from a server or a client is escaped."""
    def cell(value: Any, kind: str = "") -> str:
        text = value if isinstance(value, str) else json.dumps(value)
        mark = f' class="{kind}"' if kind in ("allow", "deny", "redact",
                                              "log") else ""
        return f"<td{mark}>{html.escape(text)}</td>"

    def time_of(entry: Mapping[str, Any]) -> str:
        text = str(entry.get("at", ""))[:19].replace("T", " ")
        return f'<td class="time">{html.escape(text)}</td>'

    def code(value: Any) -> str:
        text = "" if value in (None, {}) else json.dumps(
            value, ensure_ascii=False)
        return f"<td><code>{html.escape(text[:2000])}</code></td>"
    calls = [e for e in entries if e.get("event") == "call"]
    actions = Counter(e.get("action") for e in calls)
    events = [e for e in entries if e.get("event") not in ("call", "start",
                                                           "stop")]
    head = entries[-1]["hash"] if entries else GENESIS
    sums = "".join(
        f'<div class="sum"><b class="{name}">{actions.get(name, 0)}</b>'
        f"{word}</div>" for name, word in (
            ("allow", "allowed"), ("log", "allowed, marked"),
            ("redact", "redacted"), ("deny", "denied")))
    rows = "".join(
        f"<tr>{cell(e['seq'])}{time_of(e)}{cell(e.get('server', ''))}"
        f"{cell(e.get('name', ''))}{cell(e.get('action', ''), str(e.get('action')))}"
        f"{cell(e.get('rule', ''))}{cell(e.get('reason', ''))}"
        f"{code(e.get('arguments'))}</tr>" for e in calls)
    others = "".join(
        f"<tr>{cell(e['seq'])}{time_of(e)}{cell(e.get('server', ''))}"
        f"{cell(e.get('event', ''))}{cell(e.get('reason', ''))}</tr>"
        for e in events)
    policy = ("default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
              "form-action 'none'")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{policy}">
<title>{html.escape(title)}</title><style>{_STYLE}</style></head><body><main>
<h1>{html.escape(title)}</h1>
<p>{len(entries)} log entries, whose chain holds. Head:
<code>{html.escape(head)}</code></p>
<div class="sums">{sums}</div>
<h2>Calls</h2>
<div class="wide"><table><thead><tr><th>#</th><th>Time (UTC)</th><th>Server</th>
<th>Name</th><th>Action</th><th>Rule</th><th>Reason</th><th>Arguments</th>
</tr></thead><tbody>{rows or '<tr><td colspan="8">None.</td></tr>'}</tbody>
</table></div>
<h2>Refused messages and other events</h2>
<div class="wide"><table><thead><tr><th>#</th><th>Time (UTC)</th><th>Server</th>
<th>Event</th><th>Reason</th></tr></thead>
<tbody>{others or '<tr><td colspan="5">None.</td></tr>'}</tbody></table></div>
</main></body></html>
"""
