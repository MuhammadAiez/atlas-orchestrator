"""Where the chats and notes are kept: one SQLite file, for its owner alone.

Three things it does before anything can be found:

* **Credentials are taken out.** People paste keys into chats. What looks like
  one is replaced by a mark before it is written, and which chat it stood in is
  said, so that the key can be changed.
* **Text ends.** It is deleted 90 days after it came in, unless its owner
  marked it ``#permanent``. What is left is the title, the dates, and for each
  week the words that it was mostly about.
* **Deleted means deleted.** SQLite leaves what was deleted in its file until
  something else needs the room. Here it is overwritten, in the index as well.

A search is by words, ranked by BM25, over what was said and then over the
chats in which it was said. It knows word forms in English, and no synonyms:
who asks for "car" does not find "vehicle".
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import sqlite3
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, NamedTuple, Sequence

from ..errors import AtlasError, Refusal
from ..redact import MARK as TAKEN
from ..redact import Redactor
from .recollect_files import Chat, Turn, first_words

DAY = 86400
WEEK = 7 * DAY
#: Text without #permanent ends after so long.
KEPT = 90 * DAY
#: Of each week, so many words stay.
WORDS_A_WEEK = 60
MARK = re.compile(r"(?<!\w)#(permanent|private)\b", re.I)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    id INTEGER PRIMARY KEY, source TEXT NOT NULL, ident TEXT NOT NULL,
    title TEXT NOT NULL, began REAL NOT NULL, ended REAL NOT NULL,
    added REAL NOT NULL, keep INTEGER NOT NULL, private INTEGER NOT NULL,
    untitled INTEGER NOT NULL, gone INTEGER NOT NULL DEFAULT 0,
    flags TEXT NOT NULL,
    confidence REAL NOT NULL, digest TEXT NOT NULL, UNIQUE (source, ident));
CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY, chat INTEGER NOT NULL, n INTEGER NOT NULL,
    me INTEGER NOT NULL, at REAL NOT NULL, text TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS turns_of ON turns (chat, n);
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5 (
    text, tokenize = 'porter unicode61 remove_diacritics 2');
CREATE VIRTUAL TABLE IF NOT EXISTS titles USING fts5 (
    text, tokenize = 'porter unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS slices (
    week INTEGER NOT NULL, word TEXT NOT NULL, count INTEGER NOT NULL,
    PRIMARY KEY (week, word));
CREATE TABLE IF NOT EXISTS suggestions (
    id INTEGER PRIMARY KEY, text TEXT NOT NULL, by TEXT NOT NULL,
    at REAL NOT NULL);
"""

#: Words that say nothing about what somebody is looking for.
COMMON = frozenset("""a about after all also am an and any are as at be been
before but by can could did do does doing for from had has have having he her
here hers him his how i if in into is it its just like me mine more most my no
not of on one or our out over she so some such than that the their them then
there these they this those through to too up us very was we were what when
where which while who whom why will with would you your yours get got make made
let s t ll ve re d m redacted permanent private""".split())
#: Writing without spaces between words is cut into pairs of signs.
_DENSE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af"
                    r"\u0e00-\u0e7f]+")


class Found(NamedTuple):
    """One chat that fits, and the turns in it that fit best."""

    chat: int
    source: str
    title: str
    began: float
    score: float
    turns: list[tuple[int, bool, float, str]]   # number, by me, when, text


def as_words(text: str) -> str:
    """The text as the index is to see it."""
    return _DENSE.sub(lambda m: " " + " ".join(
        m[0][n:n + 2] for n in range(max(1, len(m[0]) - 1))) + " ", text)


def words_of(text: str) -> list[str]:
    return [w for w in re.findall(r"\w+", as_words(text).lower())
            if w not in COMMON and (len(w) > 1 or w.isdigit())]


def query_of(text: str) -> str:
    """A search as SQLite wants it: any of the words, and all that stands in
    quotation marks together."""
    phrases = re.findall(r'"([^"]+)"', text)
    loose = words_of(re.sub(r'"[^"]*"', " ", text))
    if not loose and not phrases:           # nothing but common words
        loose = re.findall(r"\w+", as_words(text).lower())
    quoted = [" ".join(re.findall(r"\w+", as_words(p))) for p in phrases]
    if parts := [f'"{p}"' for p in dict.fromkeys(quoted) if p]:
        return " AND ".join(parts)
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(loose))


class Store:
    def __init__(self, path: Path, clock: Any = time.time):
        self.path, self.clock = path, clock
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not path.exists():
            # for its owner alone from the first byte on
            os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
        elif os.name == "posix" and path.stat().st_mode & 0o077:
            raise AtlasError(f"others can read {path}: chmod 600 it")
        self.redactor = Redactor()
        self.db = sqlite3.connect(path, timeout=20, isolation_level=None,
                                  check_same_thread=False)
        try:
            self.db.execute("PRAGMA secure_delete = ON")
            # or a copy of it would go through the folder for such files
            self.db.execute("PRAGMA temp_store = MEMORY")
            self.db.executescript(_SCHEMA)
        except sqlite3.DatabaseError as error:
            self.db.close()
            raise AtlasError(f"{path} is not a memory of recollect's: "
                             f"{error}") from None

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def _all_or_nothing(self) -> Iterator[None]:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    # -- what comes in ----------------------------------------------------

    def add(self, chat: Chat, keep: bool = False, private: bool = False,
            ) -> tuple[str, int]:
        """``new``, ``changed`` or ``known``, and how many credentials were
        taken out of it."""
        now = self.clock()
        turns, taken = [], 0
        for turn in chat.turns:
            clean = self.redactor.text(turn.text)
            taken += clean.count(TAKEN) - turn.text.count(TAKEN)
            turns.append(turn._replace(text=clean))
        title = self.redactor.text(chat.title) if not chat.untitled else \
            first_words(MARK.sub("", next((t.text for t in turns if t.me),
                                          turns[0].text)))
        marks = {m.lower() for t in turns if t.me
                 for m in MARK.findall(t.text)}
        keep, private = keep or "permanent" in marks, \
            private or "private" in marks
        digest = hashlib.sha256(json.dumps(
            [title, turns]).encode()).hexdigest()
        began = min((t.at for t in turns if t.at), default=now)
        ended = max((t.at for t in turns if t.at), default=now)
        with self._all_or_nothing():
            row = self.db.execute(
                "SELECT id, digest, keep, private FROM chats WHERE source = ?"
                " AND ident = ?", (chat.source, chat.ident)).fetchone()
            if row and row[1] == digest:
                if keep > row[2] or private > row[3]:
                    self.db.execute(
                        "UPDATE chats SET keep = max(keep, ?), private = "
                        "max(private, ?) WHERE id = ?",
                        (keep, private, row[0]))
                return "known", 0
            if row:
                self._erase(row[0])
                keep, private = keep or bool(row[2]), private or bool(row[3])
                self.db.execute("DELETE FROM chats WHERE id = ?", (row[0],))
            ident = self.db.execute(
                "INSERT INTO chats (source, ident, title, began, ended, "
                "added, keep, private, untitled, flags, confidence, digest) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (chat.source, chat.ident, title, began, ended, now, keep,
                 private, chat.untitled, json.dumps(chat.flags),
                 chat.confidence,
                 digest)).lastrowid
            self.db.execute("INSERT INTO titles (rowid, text) VALUES (?, ?)",
                            (ident, as_words(title)))
            for n, turn in enumerate(turns, 1):
                at = self.db.execute(
                    "INSERT INTO turns (chat, n, me, at, text) VALUES "
                    "(?, ?, ?, ?, ?)", (ident, n, turn.me, turn.at or began,
                                        turn.text)).lastrowid
                self.db.execute("INSERT INTO words (rowid, text) VALUES "
                                "(?, ?)", (at, as_words(turn.text)))
        return ("changed" if row else "new"), taken

    def note(self, text: str, keep: bool = False, private: bool = False,
             ) -> int:
        """Something that its owner wrote down here."""
        now = self.clock()
        if not text.strip():
            raise Refusal("there is nothing in that")
        self.add(Chat("note", secrets.token_hex(8), "", [Turn(
            True, text.strip(), now)], untitled=True), keep, private)
        return int(self.db.execute("SELECT max(id) FROM chats").fetchone()[0])

    # -- what ends --------------------------------------------------------

    def _erase(self, chat: int) -> None:
        self.db.execute("DELETE FROM words WHERE rowid IN (SELECT id FROM "
                        "turns WHERE chat = ?)", (chat,))
        self.db.execute("DELETE FROM turns WHERE chat = ?", (chat,))
        self.db.execute("DELETE FROM titles WHERE rowid = ?", (chat,))

    def _wipe(self) -> None:
        """Take what was deleted out of the index and of the file."""
        for table in ("words", "titles"):
            self.db.execute(f"INSERT INTO {table} ({table}) VALUES "
                            f"('optimize')")
        self.db.execute("VACUUM")

    def sweep(self) -> int:
        """End the text that has been here for 90 days. The words that each
        week was mostly about are counted first, and stay."""
        old = [r[0] for r in self.db.execute(
            "SELECT id FROM chats WHERE keep = 0 AND gone = 0 AND added <= ?",
            (self.clock() - KEPT,))]
        if not old:
            return 0
        with self._all_or_nothing():
            for chat in old:
                private, untitled, title, source, began = self.db.execute(
                    "SELECT private, untitled, title, source, began FROM "
                    "chats WHERE id = ?", (chat,)).fetchone()
                if not private:
                    self._slice(chat)
                self._erase(chat)
                if untitled:            # its title is the text itself
                    day = time.strftime("%d %B %Y", time.gmtime(began))
                    title = f"{source}, {day}"
                self.db.execute("INSERT INTO titles (rowid, text) VALUES "
                                "(?, ?)", (chat, as_words(title)))
                self.db.execute("UPDATE chats SET gone = 1, title = ? WHERE "
                                "id = ?", (title, chat))
            for (week,) in self.db.execute("SELECT DISTINCT week FROM slices"
                                           ).fetchall():
                self.db.execute(
                    "DELETE FROM slices WHERE week = ? AND word NOT IN "
                    "(SELECT word FROM slices WHERE week = ? ORDER BY count "
                    "DESC, word LIMIT ?)", (week, week, WORDS_A_WEEK))
        self._wipe()
        return len(old)

    def _slice(self, chat: int) -> None:
        weeks: dict[int, Counter[str]] = {}
        for at, text in self.db.execute(
                "SELECT at, text FROM turns WHERE chat = ? AND me = 1",
                (chat,)):
            weeks.setdefault(int(at // WEEK), Counter()).update(
                w for w in words_of(text) if not w.isdigit())
        for week, counts in weeks.items():
            for word, count in counts.items():
                self.db.execute(
                    "INSERT INTO slices VALUES (?, ?, ?) ON CONFLICT "
                    "(week, word) DO UPDATE SET count = count + excluded.count",
                    (week, word, count))

    def forget(self, chats: Iterable[int]) -> int:
        """Delete these altogether, with their titles."""
        chats = list(chats)
        with self._all_or_nothing():
            for chat in chats:
                self._erase(chat)
                self.db.execute("DELETE FROM chats WHERE id = ?", (chat,))
        self._wipe()
        return len(chats)

    def mark(self, chat: int, keep: bool | None = None,
             private: bool | None = None) -> None:
        for name, value in (("keep", keep), ("private", private)):
            if value is not None and not self.db.execute(
                    f"UPDATE chats SET {name} = ? WHERE id = ?",
                    (value, chat)).rowcount:
                raise Refusal(f"there is no {chat} here")

    # -- what is found ----------------------------------------------------

    def find(self, text: str, limit: int = 8, since: float = 0.0,
             until: float = math.inf, source: str = "", mine: bool = False,
             open_only: bool = False) -> list[Found]:
        """The chats that fit best. ``open_only`` leaves out what is private,
        which is how it is asked for an app."""
        query = query_of(text)
        if not query:
            return []
        where = ("c.ended >= ? AND c.began <= ? AND (? = '' OR c.source = ?)"
                 " AND (? = 0 OR c.private = 0)")
        about = (since, min(until, 1e12), source, source, open_only)
        rows = self.db.execute(
            f"SELECT t.chat, t.n, t.me, t.at, t.text, bm25(words) FROM words "
            f"JOIN turns t ON t.id = words.rowid JOIN chats c ON c.id = "
            f"t.chat WHERE words MATCH ? AND {where} AND (? = 0 OR t.me = 1) "
            f"AND t.at BETWEEN ? AND ? ORDER BY bm25(words) LIMIT 600",
            (query, *about, mine, since, min(until, 1e12))).fetchall()
        best: dict[int, list[Any]] = {}
        for chat, n, me, at, said, rank in rows:
            best.setdefault(chat, []).append((-rank, n, bool(me), at, said))
        # a title is the AI's words, mostly
        titled = {} if mine else dict(self.db.execute(
            f"SELECT c.id, -bm25(titles) FROM titles JOIN chats c ON c.id = "
            f"titles.rowid WHERE titles MATCH ? AND {where} ORDER BY "
            f"bm25(titles) LIMIT 100", (query, *about)).fetchall())
        scores = {chat: self._score([r[0] for r in best.get(chat, ())],
                                    titled.get(chat, 0.0))
                  for chat in {*best, *titled}}
        found = []
        for chat in sorted(scores, key=lambda c: (-scores[c], c))[:limit]:
            source_, title, began = self.db.execute(
                "SELECT source, title, began FROM chats WHERE id = ?",
                (chat,)).fetchone()
            found.append(Found(chat, source_, title, began,
                               round(scores[chat], 3), [
                                   r[1:] for r in best.get(chat, ())[:3]]))
        return found

    @staticmethod
    def _score(turns: Sequence[float], title: float) -> float:
        """The best turn counts, the others a little, and so the title."""
        return (turns[0] if turns else 0.0) + .2 * sum(turns[1:4]) \
            + .3 * title

    def chat(self, chat: int, open_only: bool = False) -> dict[str, Any]:
        row = self.db.execute(
            "SELECT id, source, title, began, added, keep, private, gone, "
            "flags, confidence FROM chats WHERE id = ?", (chat,)).fetchone()
        if row is None or open_only and row[6]:
            raise Refusal(f"there is no {chat} here")
        names = ("id", "source", "title", "began", "added", "keep", "private",
                 "gone", "flags", "confidence")
        found = dict(zip(names, row))
        found["flags"] = json.loads(found["flags"])
        found["turns"] = [Turn(bool(me), text, at) for me, text, at in
                          self.db.execute(
                              "SELECT me, text, at FROM turns WHERE chat = ? "
                              "ORDER BY n", (chat,))]
        return found

    def counts(self) -> dict[str, int]:
        one = self.db.execute(
            "SELECT count(*), coalesce(sum(keep), 0), coalesce(sum(private), "
            "0), coalesce(sum(gone), 0) FROM chats").fetchone()
        ending = self.db.execute(
            "SELECT count(*) FROM chats WHERE keep = 0 AND gone = 0 AND "
            "added <= ?", (self.clock() - KEPT + 7 * DAY,)).fetchone()[0]
        return {**dict(zip(("chats", "permanent", "private", "ended"), one)),
                "turns": self.db.execute("SELECT count(*) FROM turns"
                                         ).fetchone()[0],
                "end_within_a_week": ending}

    def ending(self, days: float = 7) -> list[tuple[int, str, float]]:
        """What will end soon, unless it is marked."""
        return self.db.execute(
            "SELECT id, title, added + ? FROM chats WHERE keep = 0 AND gone "
            "= 0 AND added <= ? ORDER BY added",
            (KEPT, self.clock() - KEPT + days * DAY)).fetchall()

    def weeks(self) -> Mapping[int, Counter[str]]:
        """The words of each week, from what is still here and from what is
        not."""
        found: dict[int, Counter[str]] = {}
        for week, word, count in self.db.execute("SELECT * FROM slices"):
            found.setdefault(week, Counter())[word] += count
        for at, text in self.db.execute(
                "SELECT t.at, t.text FROM turns t JOIN chats c ON c.id = "
                "t.chat WHERE t.me = 1 AND c.private = 0"):
            found.setdefault(int(at // WEEK), Counter()).update(
                w for w in words_of(text) if not w.isdigit())
        return found

    # -- what an app would like to have kept ------------------------------

    def suggest(self, text: str, by: str) -> int:
        """Nothing that an app says is kept before its owner has seen it."""
        clean = self.redactor.text(MARK.sub("", text)).strip()
        if not clean or len(clean) > 2000:
            raise Refusal("a suggestion has between 1 and 2000 characters")
        if self.db.execute("SELECT count(*) FROM suggestions").fetchone()[0] \
                >= 200:
            raise Refusal("200 suggestions wait already: recollect review")
        return int(self.db.execute(
            "INSERT INTO suggestions (text, by, at) VALUES (?, ?, ?)",
            (clean, by[:80], self.clock())).lastrowid or 0)

    def suggestions(self) -> list[tuple[int, str, str, float]]:
        return self.db.execute("SELECT id, text, by, at FROM suggestions "
                               "ORDER BY id").fetchall()

    def answer(self, ident: int, keep: bool) -> None:
        """What its owner said to a suggestion."""
        row = self.db.execute("SELECT text, by FROM suggestions WHERE id = ?",
                              (ident,)).fetchone()
        if row is None:
            raise Refusal(f"there is no suggestion {ident}")
        if keep:
            self.note(row[0], keep=True)
        self.db.execute("DELETE FROM suggestions WHERE id = ?", (ident,))
