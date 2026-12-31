"""Prices from the file that somebody has.

Brokers, exchanges and websites each write their own: commas or semicolons,
points or commas in the numbers, the day or the month first, the newest day on
top, seconds since 1970, "null" on a holiday. What is read is one closing price
a day in the right order. What was odd about the file is said, since a fault in
the prices looks like a wonderful idea later.
"""

from __future__ import annotations

import csv
import io
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Sequence

from ..errors import AtlasError

LARGEST = 50 << 20
#: A change of a day beyond this is looked at.
JUMP = 0.45
_DATE = ("date", "datetime", "time", "timestamp", "day", "open time", "unix",
         "snapped at", "datum")
_CLOSE = ("adj close", "adjusted close", "adj. close", "adj_close",
          "adjclose", "close", "close/last", "closing price", "last",
          "price", "schluss", "schlusskurs")
_LOW, _HIGH = ("low", "tief"), ("high", "hoch")


@dataclass
class Prices:
    """One price a day, the oldest first."""

    days: list[date]
    close: list[float]
    low: list[float] | None = None
    high: list[float] | None = None
    notes: list[str] = field(default_factory=list)
    column: str = "close"

    def __len__(self) -> int:
        return len(self.days)

    @property
    def years(self) -> float:
        return max(1, (self.days[-1] - self.days[0]).days) / 365.25

    @property
    def per_year(self) -> float:
        """How many prices a year has: about 252 for shares, 365 for coins."""
        return (len(self) - 1) / self.years


def number(text: str, comma: bool = False) -> float:
    """A price as people write it. ``comma`` is that 1,5 is one and a half."""
    text = re.sub(r"[^\d,.\-+eE]", "", text)
    if "," in text and "." in text:
        comma = text.rindex(",") > text.rindex(".")
    if comma:
        text = text.replace(".", "").replace(",", ".")
    else:
        text = text.replace(",", "")
    try:
        value = float(text)
    except ValueError:
        return math.nan
    return value if math.isfinite(value) else math.nan


def _when(first: str) -> str | None:
    if re.match(r"\d{4}-\d{1,2}-\d{1,2}", first):
        return "iso"
    if re.fullmatch(r"(19|20)\d{6}", first):
        return "solid"
    if re.fullmatch(r"\d{10}(\.\d+)?|\d{13}|\d{16}", first):
        return "seconds"
    if re.match(r"\d{4}[/.]\d{1,2}[/.]\d{1,2}", first):
        return "year"
    if re.match(r"\d{1,2}[/.\-]\d{1,2}[/.\-]\d{4}", first):
        return "parts"
    if re.match(r"[A-Za-z]{3,9}\.? \d{1,2},? \d{4}|\d{1,2}[ -][A-Za-z]{3,9}"
                r"[ -]\d{4}", first):
        return "words"
    return None


def _day(text: str, form: str, day_first: bool) -> date | None:
    try:
        if form == "iso":
            y, m, d = re.findall(r"\d+", text)[:3]
            return date(int(y), int(m), int(d))
        if form == "solid":
            return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        if form == "seconds":
            seconds = float(text)
            while seconds > 1e11:           # milliseconds, microseconds
                seconds /= 1000
            return (datetime(1970, 1, 1, tzinfo=timezone.utc)
                    + timedelta(seconds=seconds)).date()
        if form == "year":
            y, m, d = re.findall(r"\d+", text)[:3]
            return date(int(y), int(m), int(d))
        if form == "parts":
            a, b, y = map(int, re.findall(r"\d+", text)[:3])
            return date(y, b, a) if day_first else date(y, a, b)
        found = re.search(r"[A-Za-z]{3}", text)
        month = "janfebmaraprmayjunjulaugsepoctnovdec".find(
            found[0].lower()) if found else -1
        d, y = re.findall(r"\d+", text)[:2]
        return date(int(y), month // 3 + 1, int(d)) \
            if month >= 0 and month % 3 == 0 else None
    except (ValueError, OverflowError, IndexError):
        return None


def _day_first(texts: Sequence[str]) -> bool:
    """Whether 03/04/2024 is in April. The file knows, if it is long enough."""
    pairs = [tuple(map(int, re.findall(r"\d+", t)[:3])) for t in texts]
    if any(p[0] > 12 for p in pairs):
        return True
    if any(p[1] > 12 for p in pairs):
        return False

    def ordered(key: Callable[[tuple[int, ...]], tuple[int, ...]]) -> bool:
        row = [key(p) for p in pairs]
        return row in (sorted(row), sorted(row, reverse=True))
    first = ordered(lambda p: (p[2], p[1], p[0]))
    second = ordered(lambda p: (p[2], p[0], p[1]))
    if first == second:
        raise AtlasError("it is not clear whether the day or the month comes "
                         "first in this file. Say --day-first or "
                         "--month-first")
    return first


def _named(head: Sequence[str], names: Sequence[str]) -> int | None:
    plain = [re.sub(r"\s+", " ", h.strip().strip('"\ufeff').lower())
             for h in head]
    for name in names:
        if name in plain:
            return plain.index(name)
    return None


def table(text: str) -> tuple[list[str], list[list[str]], str]:
    """The heading, the rows and what stands between the cells."""
    text = text.lstrip("\ufeff")
    lines = [line for line in text.splitlines() if line.strip()]
    # some files begin with a link or a title
    while len(lines) > 1 and not any(re.search(rf"\b{re.escape(n)}\b",
                                               lines[0].lower())
                                     for n in _DATE):
        lines.pop(0)
    if len(lines) < 2:
        raise AtlasError("no column of dates was found. The first line has to "
                         "name the columns, such as Date and Close")
    between = max(";\t,|", key=lines[0].count)
    rows = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=between))
    return rows[0], rows[1:], between


def of_text(text: str, day_first: bool | None = None, column: str = "",
            ) -> Prices:
    try:
        head, rows, between = table(text)
    except csv.Error as error:
        raise AtlasError(f"this is not a table: {error}") from None
    when = _named(head, _DATE)
    what = _named(head, [column.lower()] if column else _CLOSE)
    if when is None or what is None:
        raise AtlasError(
            f"no column {column or 'with a closing price'} was found among "
            f"{', '.join(h.strip() for h in head[:12])}. --column names it")
    low, high = _named(head, _LOW), _named(head, _HIGH)
    if re.match(r"adj", head[what].strip().lower()):
        low = high = None                   # these are not adjusted
    rows = [r for r in rows if len(r) > max(when, what)]
    form = next((f for r in rows[:20] if (f := _when(r[when].strip()))), None)
    if form is None:
        raise AtlasError(f"the dates in {head[when].strip()} are in a form "
                         "that is not known here")
    if form == "parts" and day_first is None:
        day_first = _day_first([r[when] for r in rows
                                if _when(r[when].strip()) == "parts"])
    comma = between == ";" and not any("." in r[what] and "," not in r[what]
                                       for r in rows)
    found: dict[date, tuple[float, float, float]] = {}
    bad = twice = 0
    for row in rows:
        day = _day(row[when].strip(), form, bool(day_first))
        value = number(row[what], comma)
        if day is None or not value > 0:
            bad += 1
            continue
        twice += day in found

        def side(at: int | None) -> float:
            return number(row[at], comma) if at is not None \
                and at < len(row) else math.nan
        found[day] = value, side(low), side(high)
    days = sorted(found)
    if len(days) < 30:
        raise AtlasError(f"only {len(days)} days with a price were found. "
                         "That is too little to judge anything")
    lows, highs = ([found[d][n] for d in days] for n in (1, 2))
    whole = all(0 < a <= b for a, b in zip(lows, highs))
    prices = Prices(days, [found[d][0] for d in days],
                    lows if whole else None, highs if whole else None,
                    column=head[what].strip())
    _odd(prices, bad, twice, bool(re.match(r"adj", prices.column.lower())))
    return prices


def _odd(prices: Prices, bad: int, twice: int, adjusted: bool) -> None:
    """Write down what is odd about the prices."""
    notes = prices.notes
    if bad:
        notes.append(f"{bad} rows without a date or a price were left out")
    if twice:
        notes.append(f"{twice} rows had a day that was there before. The last "
                     "one counts, so prices within a day are not seen")
    jumps = [(d, b / a) for d, a, b in zip(prices.days[1:], prices.close,
                                           prices.close[1:])
             if not 1 - JUMP < b / a < 1 / (1 - JUMP)]
    splits = [d for d, r in jumps if any(
        abs(r * n - 1) < .06 or abs(r / n - 1) < .06
        for n in (2, 3, 4, 5, 7, 10, 15, 20, 25, 30, 50))]
    if splits and not adjusted:
        notes.append(f"the price jumps on {splits[0]} as it does when shares "
                     "are split. If they were, take a file with adjusted "
                     "prices, or the result is wrong")
    elif jumps:
        notes.append(f"the price changes by more than {JUMP:.0%} in a day, "
                     f"first on {jumps[0][0]}. Is that right?")
    gap = max((b - a).days for a, b in zip(prices.days, prices.days[1:]))
    if gap > 14:
        notes.append(f"once there is no price for {gap} days")
    if prices.per_year < 100:
        notes.append(f"there are only {prices.per_year:.0f} prices a year. A "
                     "\"day\" here is the time from one to the next")


def load(path: Path, day_first: bool | None = None, column: str = "",
         ) -> Prices:
    if path.stat().st_size > LARGEST:
        raise AtlasError(f"{path} is larger than {LARGEST >> 20} MB")
    data = path.read_bytes()
    if data[:2] in (b"PK", b"\xd0\xcf"):
        raise AtlasError(f"{path} is an Excel file. Save it as CSV first")
    for code in ("utf-8-sig", "utf-16" if data[:2] in (
            b"\xff\xfe", b"\xfe\xff") else "cp1252"):
        try:
            return of_text(data.decode(code), day_first, column)
        except UnicodeDecodeError:
            continue
    raise AtlasError(f"{path} is no text")
