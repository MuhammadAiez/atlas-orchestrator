"""What the care companion keeps, for whom, and only as long as it may.

Each thing that is agreed to has a key of its own. What is kept under it is
sealed with that key, so taking the consent back makes it unreadable, in every
copy there may be, by destroying thirty-two bytes.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from ..errors import AtlasError, Refusal
from ..redact import Redactor
from ..seal import Safe, SealBroken
from .agentgate_audit import AuditLog
from .wellcheck_rhythm import DAY, HOUR, Sign
from .wellcheck_watch import Book, as_line, written

#: What can be agreed to, and what it means.
CONSENTS = {
    "watch": "notice when it is quiet for too long, and call the family",
    "radar": "measure how high above the floor somebody is, to see a fall",
    "voice": "listen for a few words after a question",
    "summary": "give one named person three lines a day",
    "clip": "keep one recording that was named",
}
#: How long each kind of record may stay.
KEEP = {"waveform": 72 * HOUR, "feature": 30 * DAY, "clip": 30 * DAY,
        "sign": 120 * DAY}
#: Without word from the consent service, what it said last holds so long.
TRUSTED = 72 * HOUR


class NoCloud(AtlasError):
    """The cloud cannot be reached. The home goes on without it."""


def scope(consent: str) -> str:
    """Refuse what nobody could have agreed to."""
    kind, _, whom = consent.partition(":")
    if kind not in CONSENTS or bool(whom) != (kind in ("summary", "clip")):
        raise Refusal(f"{consent!r} is nothing that can be agreed to")
    return kind


class ConsentService:
    """Who agreed to what. Only the person who lives there can say so."""

    def __init__(self, resident: str, log: Callable[..., Any]):
        self.resident, self._log = resident, log
        self.given: dict[str, float] = {}

    def give(self, who: str, consent: str, now: float) -> None:
        scope(consent)
        if who != self.resident:
            self._log("consent refused", by=who, to=consent)
            raise Refusal(f"{who} cannot agree for {self.resident}")
        self._log("consent given", by=who, to=consent)
        self.given[consent] = now

    def take_back(self, who: str, consent: str) -> None:
        """No reason is asked for."""
        if who != self.resident:
            raise Refusal(f"{who} cannot take back what {self.resident} "
                          f"agreed to")
        self._log("consent taken back", by=who, to=consent)
        self.given.pop(consent, None)


class ConsentCache:
    """What the consent service said last, sealed, for when it is away."""

    def __init__(self, path: Path, safe: Safe):
        self.path, self.safe = path, safe
        self.given: list[str] = []
        self.at = 0.0
        if path.exists():
            try:
                kept = json.loads(safe.open(path.read_bytes(), "consents"))
                self.given, self.at = kept["given"], kept["at"]
            except SealBroken:
                pass            # somebody wrote to it: nothing is agreed to

    def fresh(self, given: Iterable[str], now: float) -> None:
        self.given, self.at = sorted(given), now
        written(self.path, self.safe.seal(json.dumps(
            {"given": self.given, "at": now}).encode(), "consents"))

    def drop(self, consent: str) -> None:
        """Taken back at home: that holds at once, cloud or not."""
        self.fresh((g for g in self.given if g != consent), self.at)

    def need(self, consent: str, now: float) -> None:
        kind = scope(consent)
        if consent not in self.given:
            raise Refusal(f"nobody agreed to {consent}: "
                          f"{CONSENTS[kind]}")
        # a call for help is not stopped by a line that is down
        if kind != "watch" and now - self.at > TRUSTED:
            raise Refusal(f"it is three days since the consent to {consent} "
                          f"could be checked")


class Records:
    """Sealed files, a key for each consent, and an end for each kind."""

    def __init__(self, folder: Path, safe: Safe, cache: ConsentCache):
        self.folder, self.safe, self.cache = folder, safe, cache
        (folder / "keys").mkdir(parents=True, exist_ok=True)

    def _named(self, consent: str) -> str:
        return hashlib.sha256(consent.encode()).hexdigest()[:16]

    def key(self, consent: str) -> Safe:
        path = self.folder / "keys" / self._named(consent)
        if not path.exists():
            written(path, self.safe.seal(Safe.new_key(), f"key/{consent}"))
        return Safe(self.safe.open(path.read_bytes(), f"key/{consent}"))

    def keep(self, consent: str, kind: str, data: bytes, now: float) -> Path:
        self.cache.need(consent, now)
        folder = self.folder / self._named(consent) / kind
        folder.mkdir(parents=True, exist_ok=True)
        name = f"{int(now * 1000):015}"
        written(folder / name, self.key(consent).seal(
            data, f"{consent}/{kind}/{name}"))
        return folder / name

    def read(self, consent: str, kind: str, now: float,
             ) -> list[tuple[float, bytes]]:
        self.cache.need(consent, now)
        folder = self.folder / self._named(consent) / kind
        if not folder.exists():
            return []
        key = self.key(consent)
        return [(int(p.name) / 1000, key.open(
            p.read_bytes(), f"{consent}/{kind}/{p.name}"))
            for p in sorted(folder.iterdir()) if p.name.isdigit()]

    def sweep(self, now: float) -> dict[str, int]:
        """Delete what has been kept for as long as it may be."""
        gone: dict[str, int] = {}
        for path in sorted(self.folder.glob("*/*/*")):
            kind = path.parent.name
            if path.name.isdigit() and now - int(path.name) / 1000 \
                    >= KEEP[kind]:
                path.unlink()
                gone[kind] = gone.get(kind, 0) + 1
        return gone

    def destroy(self, consent: str) -> int:
        """The key first: then no copy of the files is of use to anybody."""
        (self.folder / "keys" / self._named(consent)).unlink(missing_ok=True)
        files = [p for p in (self.folder / self._named(consent)).rglob("*")
                 if p.is_file()]
        for path in files:
            path.unlink()
        return len(files)


class SealedBook(Book):
    """The notes of the watch, sealed: a file for each day."""

    def __init__(self, folder: Path, safe: Callable[[], Safe]):
        super().__init__(folder)
        self._safe = safe
        self.day = -1
        self.today = ""

    def _file(self, day: int) -> Path:
        return self.folder / f"signs-{day}"

    def signs(self) -> list[Sign]:
        found = []
        safe = self._safe()
        for path in sorted(self.folder.glob("signs-*")):
            for line in safe.open(path.read_bytes(),
                                  path.name).decode().splitlines():
                at, place, door = json.loads(line)
                found.append(Sign(at, place, door))
        return sorted(found)

    def add(self, sign: Sign) -> None:
        day = int(sign.at // DAY)
        if day != self.day:
            path = self._file(day)
            self.day, self.today = day, self._safe().open(
                path.read_bytes(), path.name).decode() \
                if path.exists() else ""
        self.today += as_line(sign)
        self._write(day, self.today)

    def _write(self, day: int, text: str) -> None:
        path = self._file(day)
        written(path, self._safe().seal(text.encode(), path.name))

    def replace(self, signs: Iterable[Sign]) -> None:
        self.forget()
        days: dict[int, str] = {}
        for sign in signs:
            day = int(sign.at // DAY)
            days[day] = days.get(day, "") + as_line(sign)
        for day, text in days.items():
            self._write(day, text)

    def forget(self) -> None:
        self.day, self.today = -1, ""
        for path in self.folder.glob("signs-*"):
            path.unlink()

    def state(self) -> dict[str, Any]:
        path = self.folder / "state"
        if not path.exists():
            return {}
        found: dict[str, Any] = json.loads(self._safe().open(
            path.read_bytes(), "state"))
        return found

    def keep(self, state: dict[str, Any]) -> None:
        written(self.folder / "state", self._safe().seal(
            json.dumps(state).encode(), "state"))

    def about(self, more: dict[str, Any]) -> dict[str, Any]:
        return {"about": base64.b64encode(self._safe().seal(
            json.dumps(more).encode(), "note")).decode()} if more else {}


class Medicines:
    """What a pharmacist approved about each medicine, and nothing else."""

    FIELDS = {"dose", "times", "how", "missed", "effects", "not_with"}

    def __init__(self, path: Path, approved: str):
        self.known: dict[str, dict[str, Any]] = json.loads(
            self.as_approved(path, approved))
        for name, facts in self.known.items():
            if set(facts) != self.FIELDS:
                raise AtlasError(f"{name}: a medicine needs "
                                 f"{', '.join(sorted(self.FIELDS))}")

    @staticmethod
    def as_approved(path: Path, approved: str) -> bytes:
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != approved:
            raise Refusal(f"{path.name} is not the list that was approved")
        return data

    @staticmethod
    def approve(path: Path) -> str:
        """What the pharmacist signs for: this file, to the letter."""
        return hashlib.sha256(path.read_bytes()).hexdigest()

    TOPICS = (("missed", r"miss|forgot|forget|late|skip"),
              ("not_with", r"with|together|mix|interact|also take"),
              ("effects", r"side effect|feel|dizzy|sick|rash|cough|tired"),
              ("times", r"when|what time|how often|how many times"),
              ("dose", r"dose|how much|how many"),
              ("how", r"food|eat|water|swallow|how"))

    def look_up(self, question: str) -> tuple[str, str]:
        """The medicine and the approved words that answer, or two times
        nothing."""
        text = question.lower()
        named = [n for n in self.known if n.lower() in text]
        if not named:
            return "", ""
        for topic, words in self.TOPICS:
            if re.search(rf"\b(?:{words})", text):
                found = self.known[named[0]][topic]
                if topic != "not_with":
                    return named[0], found if isinstance(found, str) \
                        else ", ".join(found)
                # only a pair that is in the list is spoken about
                other = next((o for o in found if o.lower() in text), "")
                return named[0], found[other] if other else ""
        return named[0], ""


class Cloud:
    """The part that is not at home. It keeps what the home sends it, which
    it cannot read, and writes down each thing it does before doing it."""

    def __init__(self, folder: Path, resident: str,
                 clock: Callable[[], float]):
        folder.mkdir(parents=True, exist_ok=True)
        self.folder, self.up = folder, True
        self.log = AuditLog(folder / "audit.jsonl", Redactor(), clock)
        self.consent = ConsentService(resident, self._note)
        self.taken: set[str] = set()
        self.orders: list[dict[str, Any]] = []

    def _note(self, action: str, **more: Any) -> None:
        if not self.up:
            raise NoCloud("the cloud cannot be reached")
        self.log.add(action=action, **more)

    def consents(self) -> list[str]:
        self._note("consents read")
        return sorted(self.consent.given)

    def take(self, ident: str, kind: str, sealed: bytes) -> None:
        """An event from the home. The same one twice is kept once."""
        self._note("event taken", id=ident, kind=kind, bytes=len(sealed))
        self.taken.add(ident)

    def put(self, name: str, sealed: bytes) -> None:
        if not sealed.startswith(b"ATLASEAL1"):
            self._note("object refused", name=name)
            raise Refusal("only what is sealed is stored")
        self._note("object stored", name=name, bytes=len(sealed))
        (self.folder / name).write_bytes(sealed)

    def get(self, name: str, who: str) -> bytes:
        self._note("object read", name=name, by=who)
        return (self.folder / name).read_bytes()

    def order(self, medicine: str, boxes: int, approved_by: str) -> None:
        self._note("refill ordered", medicine=medicine, boxes=boxes,
                   approved_by=approved_by)
        self.orders.append({"medicine": medicine, "boxes": boxes,
                            "approved_by": approved_by})


class Outbox:
    """Store and forward: what the cloud could not take waits here, sealed,
    and goes out once, in order."""

    def __init__(self, folder: Path, safe: Safe, cloud: Cloud):
        folder.mkdir(parents=True, exist_ok=True)
        self.folder, self.safe, self.cloud = folder, safe, cloud
        self.count = max((int(p.name) for p in folder.iterdir()
                          if p.name.isdigit()), default=0)

    def send(self, kind: str, event: Mapping[str, Any]) -> None:
        self.count += 1
        ident = f"{self.count:08}"
        written(self.folder / ident, self.safe.seal(json.dumps(
            {"kind": kind, **event}).encode(), f"event/{ident}"))
        self.flush()

    def flush(self) -> int:
        """How many still wait."""
        waiting = sorted(p for p in self.folder.iterdir()
                         if p.name.isdigit())
        for n, path in enumerate(waiting):
            data = path.read_bytes()
            kind = json.loads(self.safe.open(
                data, f"event/{path.name}"))["kind"]
            try:
                self.cloud.take(path.name, kind, data)
            except NoCloud:
                return len(waiting) - n
            path.unlink()
        return 0
