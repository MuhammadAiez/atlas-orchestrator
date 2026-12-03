"""Tiered memory: working, episodic, semantic, procedural.

The tiers exist because they decay at different rates. Working memory is one
run. Episodic memory is what happened. Semantic memory is what is true.
Procedural memory is how to do the job, and is the only tier worth versioning.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS working (
    run_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY (run_id, key));
CREATE TABLE IF NOT EXISTS episodic (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
    ts REAL NOT NULL, kind TEXT NOT NULL, content TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_ep_run ON episodic(run_id);
CREATE TABLE IF NOT EXISTS semantic (
    key TEXT PRIMARY KEY, value TEXT NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS procedural (
    key TEXT PRIMARY KEY, value TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
    updated REAL NOT NULL);
"""


@dataclass
class Episode:
    run_id: str
    kind: str
    content: Any
    ts: float


class MemoryStore:
    """SQLite-backed memory. One store per runtime, shared by every agent."""

    def __init__(self, path: Path | str = ":memory:") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    # -- working -------------------------------------------------------
    def set_working(self, run_id: str, key: str, value: Any) -> None:
        self._write(
            "INSERT INTO working (run_id, key, value) VALUES (?,?,?) "
            "ON CONFLICT(run_id, key) DO UPDATE SET value=excluded.value",
            (run_id, key, _dumps(value)),
        )

    def get_working(self, run_id: str, key: str, default: Any = None) -> Any:
        row = self._query_one(
            "SELECT value FROM working WHERE run_id=? AND key=?", (run_id, key))
        return _loads(row[0]) if row else default

    def working(self, run_id: str) -> dict[str, Any]:
        rows = self._query_all(
            "SELECT key, value FROM working WHERE run_id=?", (run_id,))
        return {k: _loads(v) for k, v in rows}

    # -- episodic ------------------------------------------------------
    def add_episode(self, run_id: str, kind: str, content: Any) -> None:
        self._write(
            "INSERT INTO episodic (run_id, ts, kind, content) VALUES (?,?,?,?)",
            (run_id, time.time(), kind, _dumps(content)),
        )

    def episodes(self, run_id: str | None = None, limit: int = 100) -> list[Episode]:
        if run_id:
            rows = self._query_all(
                "SELECT run_id, ts, kind, content FROM episodic WHERE run_id=?"
                " ORDER BY id DESC LIMIT ?", (run_id, limit))
        else:
            rows = self._query_all(
                "SELECT run_id, ts, kind, content FROM episodic ORDER BY id DESC"
                " LIMIT ?", (limit,))
        return [Episode(r[0], r[2], _loads(r[3]), r[1]) for r in rows]

    # -- semantic ------------------------------------------------------
    def remember(self, key: str, value: Any) -> None:
        self._write(
            "INSERT INTO semantic (key, value, updated) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated=excluded.updated",
            (key, _dumps(value), time.time()),
        )

    def recall(self, key: str, default: Any = None) -> Any:
        row = self._query_one("SELECT value FROM semantic WHERE key=?", (key,))
        return _loads(row[0]) if row else default

    # -- procedural ----------------------------------------------------
    def learn(self, key: str, value: Any) -> int:
        """Store a lesson or procedure, bumping its version each time."""
        with self._lock:
            row = self._conn.execute(
                "SELECT version FROM procedural WHERE key=?", (key,)).fetchone()
            version = (row[0] + 1) if row else 1
            self._conn.execute(
                "INSERT INTO procedural (key, value, version, updated) VALUES (?,?,?,?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
                " version=excluded.version, updated=excluded.updated",
                (key, _dumps(value), version, time.time()))
            self._conn.commit()
        return version

    def procedure(self, key: str) -> tuple[Any, int] | None:
        row = self._query_one(
            "SELECT value, version FROM procedural WHERE key=?", (key,))
        return (_loads(row[0]), int(row[1])) if row else None

    def procedures(self) -> dict[str, Any]:
        rows = self._query_all("SELECT key, value FROM procedural ORDER BY key", ())
        return {k: _loads(v) for k, v in rows}

    # -- plumbing ------------------------------------------------------
    def _write(self, sql: str, params: tuple[Any, ...]) -> None:
        with self._lock:
            self._conn.execute(sql, params)
            self._conn.commit()

    def _query_one(self, sql: str, params: tuple[Any, ...]):
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def _query_all(self, sql: str, params: tuple[Any, ...]) -> list[tuple]:
        with self._lock:
            return list(self._conn.execute(sql, params).fetchall())

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _dumps(value: Any) -> str:
    return json.dumps(value, default=str)


def _loads(text: str) -> Any:
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return text
