"""How well ``wellcheck`` does in homes that it was not made with, and how
well ``care_voice`` understands voices that it has not heard.

    python scripts/measure_care.py homes FOLDER
    python scripts/measure_care.py voices FOLDER

The first fetches (about 12 GB go by, and 6 GB stay for a while) the records
of thirty homes, whose residents volunteered: Cook, Crandall and Thomas, "Human
Activity Recognition from Continuous Ambient Sensor Data", UCI Machine Learning
Repository, dataset 506, CC BY 4.0. The rule was chosen on the first five. The
others are the ones that count.

The second fetches the small set of Google's Speech Commands, CC BY 4.0: one
second of one word each, by people with their own microphones. A person's words
are learned from two recordings and tried on others of the same person.

Neither runs in the tests, and nothing of either is kept in this repository.
"""

from __future__ import annotations

import argparse
import bisect
import json
import re
import statistics
import struct
import sys
import urllib.request
import zipfile
import zlib
from collections import defaultdict
from datetime import datetime, timezone
from functools import partial
from multiprocessing import Pool
from pathlib import Path
from typing import Any, BinaryIO

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from atlas.errors import AtlasError                             # noqa: E402
from atlas.systems import wellcheck_rhythm as rhythm            # noqa: E402
from atlas.systems.care_voice import Ear, Row, features, sound  # noqa: E402
from atlas.systems.wellcheck_rhythm import (                    # noqa: E402
    ANSWER, DAY, HOUR, REMEMBERED, SLOTS, STEP, TRIED, Clock, Rhythm, Sign)

HOMES = ("https://archive.ics.uci.edu/static/public/506/human+activity+"
         "recognition+from+continuous+ambient+sensor+data.zip")
VOICES = ("https://storage.googleapis.com/download.tensorflow.org/data/"
          "mini_speech_commands.zip")
CHOSEN_ON = {f"csh10{n}" for n in range(1, 6)}
EPOCH = datetime(1970, 1, 1)


def fetch_homes(folder: Path) -> None:
    """Read the archive as it comes, and keep a line for each sign of life."""
    with urllib.request.urlopen(HOMES) as stream:
        while (head := _whole(stream, 30))[:4] == b"PK\3\4":
            packed, = struct.unpack("<I", head[18:22])
            size, more = struct.unpack("<HH", head[26:30])
            name = _whole(stream, size).decode()
            _whole(stream, more)
            found = re.search(r"(csh\d+)\.rawdata\.txt$", name)
            take = Reduced(folder / found[1]) if found else None
            unpack = zlib.decompressobj(-15)
            while packed:
                part = _whole(stream, min(1 << 20, packed))
                packed -= len(part)
                if take:
                    take.add(unpack.decompress(part))
            if take:
                take.close()
                print(name, flush=True)


def _whole(stream: BinaryIO, size: int) -> bytes:
    found = b""
    while len(found) < size:
        part = stream.read(size - len(found))
        if not part:
            return b""
        found += part
    return found


class Reduced:
    """One home: when a sensor changed, and the hours with no record at all."""

    LINE = re.compile(
        rb"(\d{4}-\d\d-\d\d) (\d\d):(\d\d):(\d\d)[^\t]*\t([^\t]*)\t([^\t]*)\t"
        rb"[^\t]*\t(ON|OFF|OPEN|CLOSE)\t[^\t\n]*(Motion|Door)")

    def __init__(self, path: Path):
        self.path, self.rest = path, b""
        self.file = open(path.with_suffix(".new"), "w", encoding="ascii")
        self.last: dict[bytes, bytes] = {}
        self.days: dict[bytes, int] = {}
        self.hours: set[bytes] = set()

    def add(self, data: bytes) -> None:
        text, _, self.rest = (self.rest + data).rpartition(b"\n")
        self.hours.update(re.findall(rb"(?m)^\d{4}-\d\d-\d\d \d\d", text))
        for day, h, m, s, name, room, state, kind in self.LINE.findall(text):
            before = self.last.get(name)
            self.last[name] = state
            if before is None or before == state:
                continue
            if day not in self.days:
                self.days[day] = int((datetime.strptime(
                    day.decode(), "%Y-%m-%d") - EPOCH).total_seconds())
            at = self.days[day] + int(h) * 3600 + int(m) * 60 + int(s)
            out = kind == b"Door" and b"OutsideDoor" in room
            self.file.write(f"{at} {name.decode()} {int(out)}\n")

    def close(self) -> None:
        self.file.close()
        (self.path.with_suffix(".hours")).write_bytes(
            b"\n".join(sorted(self.hours)))
        self.path.with_suffix(".new").replace(self.path.with_suffix(".txt"))


class AsWritten(Clock):
    """The records give the time on the wall, without saying where."""

    def __init__(self) -> None:
        super().__init__(timezone.utc)

    def slot(self, at: float) -> int:
        return int(at % DAY) // STEP

    def at(self, day: datetime, slot: int) -> float:
        return (day - EPOCH).total_seconds() + slot * STEP


def signs_of(path: Path, days: int) -> tuple[list[Sign],
                                             list[tuple[float, float]]]:
    found: dict[tuple[int, bool], Sign] = {}
    first = 0.0
    with open(path, encoding="ascii") as handle:
        for line in handle:
            at, name, door = line.split()
            sign = Sign(float(at), name, door == "1")
            first = first or sign.at
            if sign.at - first > days * DAY:
                break
            # one a minute is enough
            found.setdefault((int(sign.at // 60), sign.door), sign)
    signs = sorted(found.values())
    hours = [(datetime.strptime(text, "%Y-%m-%d %H") - EPOCH).total_seconds()
             for text in path.with_suffix(".hours").read_text().splitlines()]
    return signs, [(a + HOUR, b) for a, b in zip(hours, hours[1:])
                   if b - a > 3 * HOUR and b > signs[0].at
                   and a < signs[-1].at]


def lived(path: Path, days: int) -> dict[str, Any]:
    """Go through a home's days as the program would have. Each month it
    chooses what to add from the four months before, and each day it learns
    from the day before."""
    signs, unseen = signs_of(path, days)
    clock = AsWritten()
    table = rhythm._Table(signs, signs[-1].at, clock, unseen)
    count = len(table.days)
    ats = [s.at for s in signs]
    seen = asks = calls = 0
    asked = called = -1.0
    learned: list[float] = []
    by_day: list[float] = []
    fixed: list[float] = []
    fixed_by_day: list[float] = []
    plain_calls: set[int] = set()
    known = REMEMBERED + TRIED
    for begin in range(74, count, 30):
        now = clock.at(table.dates[begin], 0)
        past = signs[bisect.bisect_left(ats, now - known * DAY):
                     bisect.bisect_left(ats, now)]
        try:
            home = Rhythm(past, now, clock, unseen=unseen)
        except AtlasError:
            continue
        best = [r for r in home.results if r.margin == home.margin]
        # with less than three weeks there is nothing to choose it by
        plain = home.plain(best[0].calls).margin if best else 6 * HOUR
        for day in range(begin, min(count, begin + 30)):
            usual = {out: table.usual(day, out) for out in (False, True)}
            most = {False: table.most(day), True: float("inf")}
            row = table.days[day]
            seen += sum(found is not None for found in row) > SLOTS / 2
            for slot, found in enumerate(row):
                if found is None:
                    continue
                quiet, out = found
                limit = rhythm._limit(usual[out][slot], home.margin,
                                      most[out])
                since = day * DAY + slot * STEP - quiet
                if quiet > limit and abs(asked - since) > STEP:
                    asks, asked = asks + 1, since
                if quiet > limit + ANSWER and abs(called - since) > STEP:
                    calls, called = calls + 1, since
                if out:
                    continue
                if quiet >= plain + ANSWER:
                    plain_calls.add(round(since / 600))
                if slot % 12 == 0:
                    wait = ANSWER + rhythm._noticed(
                        usual[False], home.margin, most[False], slot, quiet)
                    one = ANSWER + max(0.0, plain - quiet)
                    learned.append(wait)
                    fixed.append(one)
                    if SLOTS // 3 <= slot < SLOTS * 5 // 6:
                        by_day.append(wait)
                        fixed_by_day.append(one)
    if not learned:
        return {"home": path.stem, "days": seen}

    def hours(found: list[float], share: float) -> float:
        return round(sorted(found)[int(share * len(found))] / HOUR, 2)
    return {"home": path.stem, "days": seen,
            "asks a month": round(asks * 30 / seen, 2),
            "calls a month": round(calls * 30 / seen, 2),
            "half": hours(learned, .5), "nine in ten": hours(learned, .9),
            "half by day": hours(by_day, .5),
            "fixed: calls a month": round(len(plain_calls) * 30 / seen, 2),
            "fixed: half": hours(fixed, .5),
            "fixed: nine in ten": hours(fixed, .9),
            "fixed: half by day": hours(fixed_by_day, .5)}


def homes(folder: Path, days: int) -> None:
    if not list(folder.glob("csh*.txt")):
        fetch_homes(folder)
    paths, found = sorted(folder.glob("csh*.txt")), []
    with Pool() as pool:
        for one in pool.imap(partial(lived, days=days), paths):
            print(json.dumps(one), flush=True)
            found.append(one)
    if [r["home"] for r in found] != [p.stem for p in paths]:
        raise SystemExit("a home is missing from the result")
    for name, those in (("chosen on", True), ("not seen before", False)):
        rows = [r for r in found if (r["home"] in CHOSEN_ON) == those
                and "half" in r]
        print(f"\n{len(rows)} homes {name}, "
              f"{sum(r['days'] for r in rows):,} days; the middle home:")
        for key in list(rows[0])[2:]:
            print(f"  {key:<24}{statistics.median(r[key] for r in rows):.2f}")


def _row(path: Path) -> Row | None:
    try:
        return features(sound(path.read_bytes()))
    except AtlasError:
        return None


def voices(folder: Path) -> None:
    if not list(folder.glob("*/yes")):
        name = folder / "speech.zip"
        urllib.request.urlretrieve(VOICES, name)
        with zipfile.ZipFile(name) as file:
            file.extractall(folder, [n for n in file.namelist()
                                     if n.endswith(".wav")
                                     and "MACOSX" not in n])
    people: dict[str, dict[str, list[Path]]] = defaultdict(
        lambda: defaultdict(list))
    for path in sorted(folder.glob("*/*/*.wav")):
        people[path.name.split("_")[0]][path.parent.name].append(path)
    words = ("yes", "no", "stop")
    for taught in (1, 2):
        right = wrong = unsure = other = taken = speakers = 0
        for said in people.values():
            if any(len(said[w]) <= taught for w in words):
                continue
            rows = {w: [r for p in said[w][:taught] if (r := _row(p))]
                    for w in words}
            if not all(rows.values()):
                continue
            speakers += 1
            ear = Ear(rows)
            for word, paths in said.items():
                for path in paths[taught:] if word in words else paths:
                    heard = ear.word(path.read_bytes())
                    if word not in words:
                        other += 1
                        taken += heard != ""
                    else:
                        right += heard == word
                        wrong += heard not in ("", word)
                        unsure += heard == ""
        every = right + wrong + unsure
        print(f"{speakers} people, {taught} recording(s) of each word: "
              f"{right / every:.0%} understood, {wrong / every:.0%} taken for "
              f"another, {unsure / every:.0%} not sure, of {every}; of {other} "
              f"other words {taken / other:.0%} were taken for one")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=("homes", "voices"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--days", type=int, default=600,
                        help="how many of each home's days")
    args = parser.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)
    if args.what == "homes":
        homes(args.folder, args.days)
    else:
        voices(args.folder)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
