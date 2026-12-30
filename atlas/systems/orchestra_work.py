"""What the phones can do: make photos smaller, and run a function of yours.

A photo goes out as it is and comes back smaller, as the phone's browser draws
it. The originals are only read. What a camera wrote into them, such as the
place where a photo was taken, does not come back. Each photo is held against
its original before it is kept: that it is one at all, its form, and its size.

A list of lines goes out in portions, as large as a phone does in about a
second. The first portion of each phone, and some others, are given to a second
one. If they do not agree, a third decides, and the one that was wrong gets no
more of that work.
"""

from __future__ import annotations

import json
import os
import struct
import threading
from pathlib import Path
from typing import Any, Sequence

from ..errors import AtlasError, Refusal
from .orchestra_hall import LARGEST, Hall, Job
from .orchestra_share import Piece, Player

PHOTOS = {".jpg", ".jpeg", ".png", ".webp"}
TYPES = {"jpeg": "image/jpeg", "webp": "image/webp"}


def measure(data: bytes) -> tuple[str, int, int]:
    """What kind of picture it is, how wide and how high."""
    if data[:3] == b"\xff\xd8\xff":
        at = 2
        while at + 9 < len(data):
            if data[at] != 0xFF:
                break
            mark = data[at + 1]
            if mark == 0xFF:
                at += 1
                continue
            if mark in (0x01, *range(0xD0, 0xD9)):
                at += 2
                continue
            if 0xC0 <= mark <= 0xCF and mark not in (0xC4, 0xC8, 0xCC):
                high, wide = struct.unpack(">HH", data[at + 5:at + 9])
                return "jpeg", wide, high
            at += 2 + struct.unpack(">H", data[at + 2:at + 4])[0]
    elif data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR" \
            and len(data) >= 24:
        return "png", *struct.unpack(">II", data[16:24])
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
        if data[12:16] == b"VP8X":
            return "webp", 1 + int.from_bytes(data[24:27], "little"), \
                1 + int.from_bytes(data[27:30], "little")
        if data[12:16] == b"VP8L":
            bits = int.from_bytes(data[21:25], "little")
            return "webp", (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1
        if data[12:16] == b"VP8 ":
            wide, high = struct.unpack("<HH", data[26:30])
            return "webp", wide & 0x3FFF, high & 0x3FFF
    raise AtlasError("this is no picture that is known here")


def pictures(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*") if p.is_file()
                  and p.suffix.lower() in PHOTOS
                  and not any(part.startswith(".") for part in
                              p.relative_to(folder).parts))


def photos(folder: Path, out: Path, longest: int = 1600,
           kind: str = "jpeg", quality: float = .8) -> Job:
    """A job that makes every photo of a folder at most ``longest`` pixels on
    its longer side, and puts it into another folder under its name."""
    if kind not in TYPES:
        raise AtlasError(f"{kind} is not jpeg or webp")
    if not 16 <= longest <= 20_000:
        raise AtlasError("a photo is between 16 and 20,000 pixels long")
    folder, out = folder.resolve(), out.resolve()
    if out == folder or out in folder.parents or folder in out.parents:
        raise AtlasError("the small photos need a folder of their own, not "
                         "in that of the originals")
    pieces, names, skipped = [], set(), []
    for n, path in enumerate(pictures(folder)):
        with open(path, "rb") as handle:
            head = handle.read(1 << 18)
        try:
            _, wide, high = measure(head)
        except (AtlasError, struct.error):
            wide = high = 1000              # a phone may know it all the same
        name = path.relative_to(folder).with_suffix(f".{_end(kind)}")
        if name.as_posix().lower() in names:        # a.jpg and a.png
            name = name.with_name(f"{path.stem} ({path.suffix[1:].lower()})"
                                  f".{_end(kind)}")
        names.add(name.as_posix().lower())
        if (out / name).exists() or path.stat().st_size > LARGEST:
            skipped.append(path.name)
            continue
        pieces.append(Piece(f"p{n}", "photos", max(.05, wide * high / 1e6),
                            (path, out / name)))

    def check(piece: Piece, data: bytes, about: dict[str, Any]) -> str:
        try:
            got, wide, high = measure(data)
        except (AtlasError, struct.error):
            return "what came back is no picture"
        if got != kind:
            return f"it is a {got} and not a {kind}"
        if max(wide, high) > longest or len(data) < 40:
            return "it has another size than was asked for"
        was = about.get("wide"), about.get("high")
        if not all(isinstance(v, int) and v > 0 for v in was):
            return "it does not say how large the original was"
        with open(piece.item[0], "rb") as handle:
            try:
                _, *true = measure(handle.read(1 << 18))
            except (AtlasError, struct.error):
                true = list(was)
        # a camera held upright writes a wide photo and "turn it"
        if sorted(was) != sorted(true):
            return "the phone saw another photo"
        part = min(1.0, longest / max(was))
        if abs(wide - was[0] * part) > 1.5 or abs(high - was[1] * part) > 1.5:
            return "its sides are not those of the original"
        return ""

    def keep(piece: Piece, data: bytes, by: str) -> None:
        source, target = piece.item
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(f".{target.name}.part")
        part.write_bytes(data)
        was = source.stat()
        os.utime(part, (was.st_atime, was.st_mtime))
        os.replace(part, target)

    return Job("photos", pieces, lambda p: p.item[0].read_bytes(), check,
               keep, {"longest": longest, "type": TYPES[kind],
                      "quality": quality, "skipped": skipped},
               need=f"photos/{kind}")


def _end(kind: str) -> str:
    return "jpg" if kind == "jpeg" else kind


class Lines:
    """The answers of a function of yours for each line of a list."""

    #: One portion in so many is done twice.
    TWICE = 12

    def __init__(self, program: str, lines: Sequence[str], size: int = 0,
                 seconds: float = 60.0):
        if "work" not in program:
            raise AtlasError("the program needs a function work(line)")
        self.lines = list(lines)
        #: A first guess. A portion is at most a twentieth of the whole.
        size = size or max(1, min(200, len(self.lines) // 40))
        self.size = size
        #: For each portion, by its first line, what each phone said.
        self.said: dict[int, dict[str, list[str]]] = {}
        self.wrong: set[str] = set()
        self.unlike: list[int] = []         # on which no two phones agree
        self.lock = threading.Lock()
        self.more = 0
        self.met: set[str] = set()
        self.asked: set[int] = set()        # where a second one was asked
        pieces = []
        for n, start in enumerate(range(0, len(self.lines), size)):
            row = self.lines[start:start + size]
            pieces.append(Piece(f"l{n}", "run", len(row), (start, row)))
        self.job = Job("run", pieces, self._fetch, self._check, self._keep,
                       {"seconds": seconds}, program, "run")

    def _fetch(self, piece: Piece) -> bytes:
        return json.dumps(piece.item[1]).encode()

    def _check(self, piece: Piece, data: bytes, about: dict[str, Any]) -> str:
        try:
            found = json.loads(data)
        except (ValueError, RecursionError):
            return "the answer is not JSON"
        if not isinstance(found, list) or len(found) != len(piece.item[1]) \
                or not all(isinstance(v, str) for v in found):
            return "there is not one answer for each line"
        return ""

    def _again(self, start: int, *but: str, extra: bool = False) -> Piece:
        self.more += 1
        row = self.lines[start:start + self.size]
        return Piece(f"m{self.more}", "run", len(row), (start, row),
                     refused=set(but), extra=extra)

    def _keep(self, piece: Piece, data: bytes, by: str) -> list[Piece]:
        start = piece.item[0]
        with self.lock:
            said = self.said.setdefault(start, {})
            if by in self.wrong:
                return [self._again(start, by)]
            said[by] = json.loads(data)
            views = list(said.values())
            new = by not in self.met        # nobody knows yet how good it is
            self.met.add(by)
            if len(views) == 1 and start not in self.asked and (
                    new or start // self.size % self.TWICE == 0):
                self.asked.add(start)
                return [self._again(start, by, extra=True)]
            if all(v == views[0] for v in views) or start in self.unlike:
                return []
            for view in views:
                others = [p for p, v in said.items() if v != view]
                if len(views) - len(others) > len(others):
                    return self._out(others)
            if len(views) > 2:              # it says something else each time
                self.unlike.append(start)
                return []
            return [self._again(start, *said, extra=True)]

    def _out(self, phones: list[str]) -> list[Piece]:
        """These were wrong once, so nothing that only they said is believed.
        They get no more of it."""
        self.wrong.update(phones)
        self.job.banned.update(phones)
        more = []
        for start, said in self.said.items():
            for phone in phones:
                said.pop(phone, None)
            if not said:
                more.append(self._again(start, *phones))
        return more

    def answers(self) -> list[str | None]:
        """One for each line, and None where there is none, or where phones
        differ and none was there to decide."""
        found: list[str | None] = [None] * len(self.lines)
        for start, said in self.said.items():
            views = list(said.values())
            if views and all(v == views[0] for v in views):
                row = views[0]
                found[start:start + len(row)] = row
        return found


def progress(hall: Hall, job: Job) -> str:
    with hall.lock:
        players = sorted(hall.players.values(), key=lambda p: -p.done)
        rest = [p.name for p in players if p.rests()]
        return (f"{job.done} of {len(job.pieces)}"
                + (f", {len(job.lost)} lost" if job.lost else "")
                + (f"; {', '.join(rest)} rests for its battery" if rest
                   else ""))


def pace_of(player: Player, kind: str) -> str:
    seconds = player.pace.get(kind)
    return "new" if seconds is None else f"{seconds:.2f} s"


__all__ = ["Lines", "PHOTOS", "Refusal", "measure", "pace_of", "photos",
           "pictures", "progress"]
