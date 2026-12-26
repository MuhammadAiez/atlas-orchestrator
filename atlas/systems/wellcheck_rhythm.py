"""How long is it usually quiet in this home at this time of day?

Motion sensors and door contacts say that somebody is about. What matters is
when they stop saying it. An hour of quiet at three in the night is nothing,
and an hour at nine in the morning may be, so the limit has to come from the
home itself: for each time of day, the longest that it had been quiet at that
time on any of the last sixty days, and a little more.

``backtest`` then answers what a family has to know before it relies on this.
It goes through the days that are over, each time knowing only the days
before, and counts how often it would have called for nothing, and how long it
would have taken to notice if the person had stopped moving at any moment.

What it takes for granted:

* **How much more** is chosen by the same trial: the least that would have
  called the family for nothing no more than once a month.
* **One person lives there.** With two, or a large dog, somebody moves while
  another lies on the floor.
* **A door that opens, and next to nothing moving after it,** means that the
  person went out. One sign is not enough to say that they are back, since
  motion sensors see things in empty homes too. Who falls just after coming in
  is taken for somebody who is out, and is missed until they would usually be
  back.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Iterable, NamedTuple, Sequence

from ..errors import AtlasError

MINUTE = 60
HOUR = 3600
DAY = 86400
#: The day is looked at in steps of so many seconds.
STEP = 5 * MINUTE
SLOTS = DAY // STEP
#: Days that are needed before a limit means anything, and days that count.
ENOUGH = 14
REMEMBERED = 60
#: Days that it is tried on, each with those that came before it.
TRIED = 60
#: Times of day that many steps apart are taken together: an hour each way.
NEAR = 12
#: What is added to the longest quiet there was at that time of day.
MARGINS = tuple(n * HOUR for n in (0, .25, .5, .75, 1, 1.5, 2, 3))
#: No quiet shorter than this is worth a call.
LEAST = 2 * HOUR
#: So long the person has to answer before the family is called.
ANSWER = 10 * MINUTE
#: What moves so soon after the door is the person on their way out.
GOING = 2 * MINUTE
#: So long after the door without anything moving, they are taken to be out.
SETTLED = 10 * MINUTE
OUT_AT_LEAST = 12 * HOUR
#: Signs in three minutes of so many seconds mean that somebody is back.
BACK = 30 * MINUTE
#: At home, nothing waits longer than an hour more than the longest quiet of
#: nearly every day, so that one odd day does not blind it for two months.
NEARLY, EVER = 0.95, HOUR


class TooFewDays(AtlasError):
    """Nothing can be said about a home that is not known yet."""


class Sign(NamedTuple):
    """Something that only happens because somebody is there."""

    at: float               # seconds, as time.time() has them
    place: str
    door: bool = False      # a door that leads out


class Quiet(NamedTuple):
    begin: float
    end: float
    out: bool


def moving(signs: Sequence[Sign], many: int) -> bool:
    """Is that somebody, and not a sensor that saw something of its own?
    Motion sensors do so in empty homes, once in some hours."""
    return len({int(s.at // MINUTE) for s in signs}) >= many


def quiets(signs: Iterable[Sign], until: float) -> list[Quiet]:
    """The times between one sign and the next, up to ``until``.

    Once a door has opened, the person is out until there is somebody in the
    home again: several signs, and not one."""
    found: list[Quiet] = []
    begin: float | None = None
    door: float | None = None           # when it opened, until they are back
    seen: list[Sign] = []               # signs since then
    for sign in sorted(signs):
        if sign.at > until:
            break
        if sign.door:
            if begin is not None:
                found.append(_quiet(begin, door, sign.at))
            begin = door = sign.at
            seen = []
        elif door is None:
            if begin is not None:
                found.append(Quiet(begin, sign.at, False))
            begin = sign.at
        elif sign.at - door > GOING:
            seen = [s for s in seen if sign.at - s.at <= BACK] + [sign]
            if moving(seen, 3):
                assert begin is not None
                found.append(_quiet(begin, door, seen[0].at))
                found += [Quiet(a.at, b.at, False)
                          for a, b in zip(seen, seen[1:])]
                begin, door = sign.at, None
    if begin is not None:
        found.append(_quiet(begin, door, until))
    return found


def _quiet(begin: float, door: float | None, end: float) -> Quiet:
    return Quiet(begin, end, door is not None and end - begin > SETTLED)


class Clock:
    """The time of day where the person lives, summer time and all."""

    def __init__(self, zone: tzinfo | None = None):
        self.zone = zone

    def local(self, at: float) -> datetime:
        when = datetime.fromtimestamp(at, timezone.utc)
        return when.astimezone(self.zone)

    def slot(self, at: float) -> int:
        when = self.local(at)
        return (when.hour * 3600 + when.minute * 60 + when.second) // STEP

    def midnight(self, at: float) -> float:
        when = self.local(at)
        return self.at(when, 0)

    def at(self, day: datetime, slot: int) -> float:
        """The moment at which that day's clock shows that time."""
        wanted = datetime(day.year, day.month, day.day) + timedelta(
            seconds=slot * STEP)
        if self.zone is None:
            return wanted.timestamp()
        return wanted.replace(tzinfo=self.zone).timestamp()


@dataclass(frozen=True)
class Result:
    """What would have happened with one margin on days that are over."""

    margin: float           # or, for one limit all day, that limit
    days: int
    asks: int               # times that the person would have been asked
    calls: int              # and still did not move: the family, for nothing
    delays: tuple[float, ...]   # seconds until it was noticed, sorted
    by_day: tuple[float, ...]   # the same for stops from 8 to 20 o'clock

    @property
    def a_month(self) -> float:
        return self.calls * 30 / self.days

    def within(self, share: float) -> float:
        """The time in which that share of all stops was noticed."""
        return self._within(self.delays, share)

    def within_by_day(self, share: float) -> float:
        return self._within(self.by_day or self.delays, share)

    @staticmethod
    def _within(found: Sequence[float], share: float) -> float:
        return found[min(len(found) - 1, int(share * len(found)))]


class _Table:
    """For each day and time of day, how long it had been quiet then."""

    def __init__(self, signs: Sequence[Sign], until: float, clock: Clock,
                 unseen: Sequence[tuple[float, float]] = ()):
        found = quiets(signs, until)
        if not found:
            raise TooFewDays("nothing has moved yet in what was recorded")
        begins = [q.begin for q in found]
        first = clock.local(begins[0])
        self.clock = clock
        self.days: list[list[tuple[float, bool] | None]] = []
        self.dates: list[datetime] = []
        # the first day is never whole
        day = datetime(first.year, first.month, first.day) + timedelta(1)
        while clock.at(day, SLOTS) <= until:
            row: list[tuple[float, bool] | None] = []
            for slot in range(SLOTS):
                at = clock.at(day, slot)
                quiet = found[bisect.bisect_right(begins, at) - 1]
                # what nobody saw is not known to have been quiet
                hidden = any(a < at and b > quiet.begin for a, b in unseen)
                row.append(None if hidden else (
                    at - quiet.begin, quiet.out))
            self.days.append(row)
            self.dates.append(day)
            day += timedelta(1)
        # the longest quiet about that time, for each day
        self.near = [{out: [self._longest(row, slot, out)
                            for slot in range(SLOTS)]
                      for out in (False, True)} for row in self.days]

    @staticmethod
    def _longest(row: Sequence[tuple[float, bool] | None], slot: int,
                 out: bool) -> float | None:
        found = [q[0] for q in row[max(0, slot - NEAR):slot + NEAR + 1]
                 if q is not None and q[1] == out]
        return max(found) if found else None

    def most(self, before: int) -> float:
        """What no limit at home goes beyond on that day."""
        found = sorted(max((v for v in near[False] if v is not None),
                           default=0.0)
                       for near in self.near[max(0, before - REMEMBERED):
                                             before])
        return EVER + _share(found, NEARLY)

    def usual(self, before: int, out: bool) -> list[float]:
        """For each time of day, the longest quiet about then on the days
        before that one."""
        known = self.near[max(0, before - REMEMBERED):before]
        rows = [n[out] for n in known]
        most = max((v for row in rows for v in row if v is not None),
                   default=0.0)
        if out:
            # people come back when they like: the hour says little
            return [max(most, float(OUT_AT_LEAST))] * SLOTS
        found = []
        for slot in range(SLOTS):
            here = [v for row in rows if (v := row[slot]) is not None]
            found.append(max(here) if len(here) >= ENOUGH / 2 else most)
        return found


def _share(found: Sequence[float], share: float) -> float:
    at = share * (len(found) - 1)
    low = int(at)
    high = min(low + 1, len(found) - 1)
    return found[low] + (found[high] - found[low]) * (at - low)


class Rhythm:
    """What is usual in a home, learned from what its sensors said."""

    def __init__(self, signs: Sequence[Sign], until: float,
                 clock: Clock | None = None, margin: float | None = None,
                 a_month: float = 1.0,
                 unseen: Sequence[tuple[float, float]] = ()):
        self.clock = clock or Clock()
        self._table = _Table(signs, until, self.clock, unseen)
        self.days = len(self._table.days)
        if self.days < ENOUGH:
            raise TooFewDays(
                f"{self.days} whole days are known, and {ENOUGH} are needed "
                f"before it can be said what is usual")
        self.results = self._backtest() if self.days >= ENOUGH + 7 else []
        self.margin = self._chosen(a_month) if margin is None else margin
        self._usual = {out: self._table.usual(self.days, out)
                       for out in (False, True)}
        self._most = {False: self._table.most(self.days),
                      True: float("inf")}

    def _chosen(self, a_month: float) -> float:
        """The least that called for nothing no more often than that."""
        for result in self.results:
            if result.a_month <= a_month:
                return result.margin
        return MARGINS[-1] if self.results else MARGINS[4]

    def plain(self, calls: int) -> Result:
        """What one limit for the whole day would have done: the shortest
        that calls for nothing no more often than that."""
        rows = self._table.days[max(ENOUGH, self.days - TRIED):]
        quiet = [(n * DAY + slot * STEP, slot, found[0])
                 for n, row in enumerate(rows)
                 for slot, found in enumerate(row)
                 if found is not None and not found[1]]

        def times(limit: float) -> int:
            begun = {round((at - q) / STEP) for at, _, q in quiet
                     if q >= limit}
            return len([b for b in begun if b - 1 not in begun])
        limit = LEAST
        while times(limit + ANSWER) > calls:
            limit += HOUR // 2
        waits = [(ANSWER + max(0.0, limit - q), slot)
                 for _, slot, q in quiet if slot % 6 == 0]
        return Result(limit, len(rows), times(limit), times(limit + ANSWER),
                      *_sorted(waits))

    def limit(self, at: float, out: bool = False) -> float:
        """How long it may have been quiet at that moment, and no longer."""
        return _limit(self._usual[out][self.clock.slot(at)], self.margin,
                      self._most[out])

    def usual(self, at: float, out: bool = False) -> float:
        """The longest that it was quiet at that time of day."""
        return min(self._usual[out][self.clock.slot(at)], self._most[out])

    def due(self, last: Quiet, now: float) -> bool:
        """Has it been quiet for too long?"""
        return now - last.begin > self.limit(now, last.out)

    def will_call(self, last: Quiet) -> float:
        """When this quiet becomes too long if nothing moves."""
        at = last.begin
        for _ in range(4 * SLOTS):
            if self.due(last, at):
                break
            at += STEP
        return at

    def _backtest(self) -> list[Result]:
        table = self._table
        asks, calls = dict.fromkeys(MARGINS, 0), dict.fromkeys(MARGINS, 0)
        delays: dict[float, list[tuple[float, int]]] = {
            m: [] for m in MARGINS}
        said: dict[tuple[str, float], float] = {}

        def once(what: str, counts: dict[float, int], margin: float,
                 began: float) -> None:
            # once for each quiet, however long it lasts
            if abs(said.get((what, margin), -DAY) - began) > STEP:
                counts[margin] += 1
                said[what, margin] = began
        first = max(ENOUGH, self.days - TRIED)
        for day in range(first, self.days):
            usual = {out: table.usual(day, out) for out in (False, True)}
            most = {False: table.most(day), True: float("inf")}
            for slot, found in enumerate(table.days[day]):
                if found is None:
                    continue
                quiet, out = found
                began = day * DAY + slot * STEP - quiet
                for margin in MARGINS:
                    limit = _limit(usual[out][slot], margin, most[out])
                    if quiet > limit:
                        once("ask", asks, margin, began)
                        if quiet > limit + ANSWER:
                            once("call", calls, margin, began)
                    if slot % 6 == 0 and not out:
                        delays[margin].append((ANSWER + _noticed(
                            usual[False], margin, most[False], slot, quiet),
                            slot))
        return [Result(m, self.days - first, asks[m], calls[m],
                       *_sorted(delays[m])) for m in MARGINS]


def _sorted(waits: Sequence[tuple[float, int]],
            ) -> tuple[tuple[float, ...], tuple[float, ...]]:
    day = range(8 * SLOTS // 24, 20 * SLOTS // 24)
    return (tuple(sorted(w for w, _ in waits)),
            tuple(sorted(w for w, slot in waits if slot in day)))


def _limit(usual: float, margin: float, most: float) -> float:
    return max(float(LEAST), min(usual + margin, most))


def _noticed(usual: Sequence[float], margin: float, most: float, slot: int,
             quiet: float) -> float:
    """If nothing moves from now on, the time until that is noticed."""
    waited = 0
    while quiet + waited <= _limit(
            usual[(slot + waited // STEP) % SLOTS], margin, most) \
            and waited < 3 * DAY:
        waited += STEP
    return float(waited)
