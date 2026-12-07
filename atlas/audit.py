"""Audit sink: append-only JSONL plus an indexed SQLite mirror.

Two sinks on purpose. JSONL is the durable, greppable record that survives a
crash mid-run; SQLite is the one you query. If a run cannot be reconstructed
afterwards, it was not governed.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

from .model import AuditEvent

_SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    risk TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason TEXT NOT NULL,
    outcome TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    correlation_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit(ts);
CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit(actor);
CREATE INDEX IF NOT EXISTS idx_audit_corr ON audit(correlation_id);
"""


class AuditSink:
    """Records every decision. Never raises into the caller's path."""

    def __init__(self, jsonl_path: Path | str | None = None,
                 sqlite_path: Path | str | None = None,
                 echo: bool = False) -> None:
        self.jsonl_path = Path(jsonl_path) if jsonl_path else None
        self.sqlite_path = Path(sqlite_path) if sqlite_path else None
        self.echo = echo
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None

        if self.jsonl_path:
            self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        if self.sqlite_path:
            self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(self.sqlite_path), check_same_thread=False)
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    def record(self, event: AuditEvent) -> None:
        row = event.to_dict()
        with self._lock:
            if self.jsonl_path:
                try:
                    with self.jsonl_path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                except OSError:
                    pass
            if self._conn is not None:
                try:
                    self._conn.execute(
                        "INSERT INTO audit (ts, actor, action, risk, decision, reason,"
                        " outcome, detail, correlation_id)"
                        " VALUES (?,?,?,?,?,?,?,?,?)",
                        (row["ts"], row["actor"], row["action"], row["risk"],
                         row["decision"], row["reason"], row["outcome"],
                         row["detail"], row["correlation_id"]),
                    )
                    self._conn.commit()
                except sqlite3.Error:
                    pass
        if self.echo:
            print(f"[audit] {row['actor']:<12} {row['decision']:<16} "
                  f"{row['action']:<28} {row['reason']}")

    def tail(self, n: int = 20) -> list[dict[str, Any]]:
        if self._conn is None:
            return self._read_jsonl(n)
        cur = self._conn.execute(
            "SELECT ts, actor, action, risk, decision, reason, outcome, detail,"
            " correlation_id FROM audit ORDER BY id DESC LIMIT ?", (n,))
        rows = [
            {"ts": r[0], "actor": r[1], "action": r[2], "risk": r[3],
             "decision": r[4], "reason": r[5], "outcome": r[6], "detail": r[7],
             "correlation_id": r[8]}
            for r in cur.fetchall()
        ]
        return list(reversed(rows))

    def _read_jsonl(self, n: int) -> list[dict[str, Any]]:
        if not self.jsonl_path or not self.jsonl_path.exists():
            return []
        lines = self.jsonl_path.read_text(encoding="utf-8").splitlines()[-n:]
        out = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out

    def count(self, decision: str | None = None) -> int:
        if self._conn is None:
            return len(self._read_jsonl(10_000))
        if decision:
            cur = self._conn.execute(
                "SELECT COUNT(*) FROM audit WHERE decision = ?", (decision,))
        else:
            cur = self._conn.execute("SELECT COUNT(*) FROM audit")
        return int(cur.fetchone()[0])

    def for_correlation(self, correlation_id: str) -> list[dict[str, Any]]:
        if self._conn is None:
            return [r for r in self._read_jsonl(10_000)
                    if r.get("correlation_id") == correlation_id]
        # ``correlation_id`` is selected even though the caller passed it in:
        # the JSONL branch above returns it, and so does ``for_run``, so
        # leaving it out here made one method hand back two different shapes
        # depending on whether SQLite happened to be configured. ``Atlas``
        # always configures it, so the key was always the missing one in
        # practice and code written against either other path broke on it.
        cur = self._conn.execute(
            "SELECT ts, actor, action, risk, decision, reason, outcome, detail,"
            " correlation_id FROM audit WHERE correlation_id = ? ORDER BY id",
            (correlation_id,))
        keys = ("ts", "actor", "action", "risk", "decision", "reason",
                "outcome", "detail", "correlation_id")
        return [dict(zip(keys, row)) for row in cur.fetchall()]

    def for_run(self, run_id: str) -> list[dict[str, Any]]:
        """Every row of one run: its own rows and all of its steps'.

        Step rows are filed under ``<run_id>.<index>`` (see
        :func:`atlas.model.step_id`), and run-level rows - a planning
        refusal, say - under the run id itself. This returns both, which is
        what a caller holding a :class:`RunResult` actually wants.
        """
        if self._conn is None:
            return [r for r in self._read_jsonl(10_000)
                    if _in_run(str(r.get("correlation_id", "")), run_id)]
        cur = self._conn.execute(
            "SELECT ts, actor, action, risk, decision, reason, outcome, detail,"
            " correlation_id FROM audit"
            " WHERE correlation_id = ? OR correlation_id LIKE ? ORDER BY id",
            (run_id, f"{run_id}.%"))
        keys = ("ts", "actor", "action", "risk", "decision", "reason",
                "outcome", "detail", "correlation_id")
        return [dict(zip(keys, row)) for row in cur.fetchall()]

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __enter__(self) -> "AuditSink":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()


def count_decisions(events: Iterable[AuditEvent]) -> dict[str, int]:
    out: dict[str, int] = {}
    for e in events:
        out[e.decision.value] = out.get(e.decision.value, 0) + 1
    return out


def _in_run(correlation_id: str, run_id: str) -> bool:
    return correlation_id == run_id or correlation_id.startswith(f"{run_id}.")
