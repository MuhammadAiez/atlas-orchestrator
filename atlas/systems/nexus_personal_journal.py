"""The journal and the task table of the Nexus Personal Automation System.

``Journal`` writes every step down in order, each entry sealed by the hash of
the last. A step that changes something is written down *before* it happens,
with the value it replaces, so it can be undone, and a crash part way can be
found and put right. ``Tasks`` keeps each task's state. The rules about both
are triggers in the database, so code that forgets them is refused as well.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Protocol

from ..errors import Refusal
from .nexus_personal_home import NexusError, Refused

LANES = ("dispatch", "prep", "yours", "skip")


class Conflict(Refusal):
    """A step cannot be undone without undoing somebody else's change."""


class Changes(Protocol):
    """A cell that can act: what a thing is, what it should be, and how to
    set it."""

    def look(self, **args: Any) -> Any: ...

    def change(self, **args: Any) -> Any: ...

    def write(self, value: Any, **args: Any) -> None: ...


# ---------------------------------------------------------------------------
# Rule 6: the journal
# ---------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS log(
  seq INTEGER PRIMARY KEY, at TEXT NOT NULL, task INTEGER, kind TEXT NOT NULL,
  detail TEXT NOT NULL, link TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS log_kept BEFORE UPDATE ON log
  BEGIN SELECT RAISE(ABORT, 'the journal is only ever added to'); END;
CREATE TRIGGER IF NOT EXISTS log_whole BEFORE DELETE ON log
  BEGIN SELECT RAISE(ABORT, 'the journal is only ever added to'); END;

CREATE TABLE IF NOT EXISTS moves(old TEXT, new TEXT, PRIMARY KEY(old, new));
INSERT OR IGNORE INTO moves VALUES
  ('new', 'dispatch'), ('new', 'prep'), ('new', 'yours'), ('new', 'skip'),
  ('dispatch', 'needs approval'), ('prep', 'needs approval'),
  ('needs approval', 'approved'), ('needs approval', 'rejected'),
  ('approved', 'executing'), ('approved', 'needs approval'),
  ('executing', 'done'), ('executing', 'needs approval'),
  ('done', 'undone'), ('yours', 'handled');

CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY, user TEXT NOT NULL, source TEXT NOT NULL,
  lane TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'new',
  flow TEXT NOT NULL DEFAULT '', agent TEXT NOT NULL, title TEXT NOT NULL,
  reasons TEXT NOT NULL DEFAULT '[]', digest TEXT NOT NULL DEFAULT '',
  UNIQUE(user, source));
CREATE TABLE IF NOT EXISTS approvals(
  task INTEGER, digest TEXT, person TEXT, PRIMARY KEY(task, digest));
CREATE TRIGGER IF NOT EXISTS task_moves BEFORE UPDATE OF state ON tasks
  WHEN NOT EXISTS(SELECT 1 FROM moves WHERE old = OLD.state
                  AND new = NEW.state)
  BEGIN SELECT RAISE(ABORT, 'a task cannot make that move'); END;
CREATE TRIGGER IF NOT EXISTS task_confirmed BEFORE UPDATE OF state ON tasks
  WHEN NEW.state IN ('approved', 'executing')
       AND NOT EXISTS(SELECT 1 FROM approvals WHERE task = NEW.id
                      AND digest = NEW.digest AND NEW.digest <> '')
  BEGIN SELECT RAISE(ABORT, 'nobody has confirmed this output'); END;
CREATE TRIGGER IF NOT EXISTS task_new BEFORE INSERT ON tasks
  WHEN NEW.state <> 'new'
  BEGIN SELECT RAISE(ABORT, 'a task starts as new'); END;
CREATE TABLE IF NOT EXISTS ran(what TEXT PRIMARY KEY, at TEXT NOT NULL);
"""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _print(value: Any) -> str:
    """A short fingerprint, for what the journal should not hold in full."""
    return hashlib.sha256(_json(value).encode(
        "utf-8", "surrogatepass")).hexdigest()[:16]


class Journal:
    """Every step in order, each entry sealed by the hash of the last.

    A step that changes something is written down before it happens, with the
    value it replaces. So a crash between the two leaves a note of what was
    meant, and ``recover`` can tell from the thing itself whether it happened.
    """

    def __init__(self, path: Path, clock: Callable[[], datetime]):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None,
                                  check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(_SCHEMA)
        self.clock = clock
        self.lock = threading.RLock()

    def add(self, task: int | None, kind: str, **detail: Any) -> int:
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                last = self.db.execute("SELECT seq, link FROM log ORDER BY "
                                       "seq DESC LIMIT 1").fetchone()
                seq = last["seq"] + 1 if last else 1
                row = (seq, self.clock().isoformat(timespec="seconds"), task,
                       kind, _json(detail))
                self.db.execute(
                    "INSERT INTO log VALUES(?, ?, ?, ?, ?, ?)",
                    (*row, self.link(last["link"] if last else "", row)))
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            return seq

    @staticmethod
    def link(before: str, row: tuple[Any, ...]) -> str:
        return hashlib.sha256((before + _json(list(row))).encode(
            "utf-8", "surrogatepass")).hexdigest()

    def check(self) -> int:
        """How many entries there are, if none was altered."""
        link = ""
        count = 0
        for row in self.db.execute("SELECT * FROM log ORDER BY seq"):
            count += 1
            link = self.link(link, tuple(row)[:5])
            if row["seq"] != count or row["link"] != link:
                raise NexusError(f"journal entry {count} was altered")
        return count

    def entries(self, task: int | None = None) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT * FROM log WHERE ? IS NULL OR task = ? ORDER BY seq",
            (task, task))
        return [{**json.loads(r["detail"]), "seq": r["seq"], "at": r["at"],
                 "task": r["task"], "kind": r["kind"]} for r in rows]

    def step(self, task: int, name: str, cell: Changes,
             args: dict[str, Any]) -> None:
        """Do one step, with what undoes it written down first."""
        before = cell.look(**args)
        after = cell.change(**args)
        intent = self.add(task, "intent", cell=name, args=args, before=before,
                          after=after)
        try:
            cell.write(after, **args)
        except Exception as exc:
            if cell.look(**args) == before:
                self.add(task, "void", intent=intent, why=str(exc)[:200])
            raise
        if cell.look(**args) != after:
            raise NexusError(f"{name} did not take effect")
        self.add(task, "done", intent=intent)

    def open_steps(self, task: int, *kinds: str) -> list[dict[str, Any]]:
        """The intents of a task whose last word is one of these kinds."""
        last: dict[int, str] = {}
        intents = {}
        for entry in self.entries(task):
            if entry["kind"] == "intent":
                intents[entry["seq"]] = entry
                last[entry["seq"]] = "intent"
            elif entry["kind"] in ("done", "void", "undone"):
                last[entry["intent"]] = entry["kind"]
        return [intents[seq] for seq, kind in last.items() if kind in kinds]

    def undo(self, task: int, cells: Callable[[str], Changes]) -> int:
        """Put back what a task changed, last step first, or nothing at all.

        Each step is looked at before any is touched. If something else has
        changed one since, the whole undo is refused.
        """
        steps = self.open_steps(task, "done")[::-1]
        waiting = []
        for step in steps:
            now = cells(step["cell"]).look(**step["args"])
            if now not in (step["after"], step["before"]):
                self.add(task, "conflict", intent=step["seq"])
                raise Conflict(
                    f"{step['cell']} has been changed since: it was left at "
                    f"{_short(step['after'])} and is now {_short(now)}. "
                    f"Nothing was undone")
            waiting.append((step, now))
        for step, now in waiting:
            cell = cells(step["cell"])
            if now != step["before"]:
                cell.write(step["before"], **step["args"])
                if cell.look(**step["args"]) != step["before"]:
                    raise NexusError(f"{step['cell']} could not be put back")
            self.add(task, "undone", intent=step["seq"])
        return len(steps)

    def recover(self, task: int, cells: Callable[[str], Changes]) -> None:
        """Close the steps a crash left open, by looking at the things."""
        for step in self.open_steps(task, "intent"):
            now = cells(step["cell"]).look(**step["args"])
            if now == step["after"]:
                self.add(task, "done", intent=step["seq"], found=True)
            elif now == step["before"]:
                self.add(task, "void", intent=step["seq"], found=True)
            else:
                self.add(task, "conflict", intent=step["seq"])
                raise Conflict(f"{step['cell']} was interrupted, and is now "
                               f"{_short(now)}, which is neither what it was "
                               f"nor what was meant")

    def close(self) -> None:
        with self.lock:
            self.db.close()


def _short(value: Any) -> str:
    text = _json(value)
    return text if len(text) < 60 else text[:57] + "..."


# ---------------------------------------------------------------------------
# Rule 4: tasks and their states
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Task:
    id: int
    user: str
    source: str
    lane: str
    state: str
    flow: str
    agent: str
    title: str
    reasons: tuple[str, ...]
    digest: str


class Tasks:
    """The task table. The database itself refuses a move that skips a
    state, and any step towards execution that nobody confirmed."""

    def __init__(self, journal: Journal):
        self.journal = journal
        self.db = journal.db

    def new(self, user: str, source: str, agent: str, title: str) -> Task:
        row = self.db.execute(
            "INSERT INTO tasks(user, source, agent, title) "
            "VALUES(?, ?, ?, ?)", (user, source, agent, title))
        self.journal.add(row.lastrowid, "task", user=user, source=source,
                         agent=agent)
        return self.get(row.lastrowid or 0)

    def get(self, id: int, user: str | None = None) -> Task:
        row = self.db.execute("SELECT * FROM tasks WHERE id = ?",
                              (id,)).fetchone()
        if row is None or user not in (None, row["user"]):
            raise NexusError(f"there is no task {id}")
        return Task(**{**dict(row), "reasons": tuple(json.loads(
            row["reasons"]))})

    def all(self, user: str, *states: str) -> list[Task]:
        rows = self.db.execute("SELECT id, state FROM tasks WHERE user = ? "
                               "ORDER BY id", (user,)).fetchall()
        return [self.get(r["id"]) for r in rows
                if not states or r["state"] in states]

    def known(self, user: str, source: str) -> bool:
        return self.db.execute(
            "SELECT 1 FROM tasks WHERE user = ? AND source = ?",
            (user, source)).fetchone() is not None

    def move(self, id: int, state: str) -> Task:
        old = self.get(id).state
        try:
            self.db.execute("UPDATE tasks SET state = ? WHERE id = ?",
                            (state, id))
        except sqlite3.IntegrityError as exc:
            raise Refused(f"task {id} is {old!r} and cannot become "
                          f"{state!r}: {exc}") from None
        self.journal.add(id, "state", old=old, new=state)
        return self.get(id)

    def classify(self, id: int, lane: str, flow: str = "",
                 reasons: Iterable[str] = ()) -> Task:
        """Give a new task its lane. It can be given only once."""
        if lane not in LANES:
            raise Refused(f"{lane!r} is not one of {', '.join(LANES)}")
        self.move(id, lane)
        self.db.execute("UPDATE tasks SET lane = ?, flow = ?, reasons = ? "
                        "WHERE id = ?", (lane, flow, _json(list(reasons)), id))
        return self.get(id)
