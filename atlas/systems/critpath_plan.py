"""A project's plan: working time, links between tasks, and the critical path.

Times are whole minutes since the start of 2000, and a duration is a number of
working minutes. A :class:`Calendar` turns one into the other: eight hours of
work begun on a Friday afternoon end on Monday.
"""

from __future__ import annotations

import bisect
import copy
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Mapping, Sequence

from ..errors import AtlasError

EPOCH = datetime(2000, 1, 1)
DAY = 24 * 60
CENTURY = 36_525
#: How one task can depend on another: Finish-to-Start and so on.
KINDS = ("FS", "SS", "FF", "SF")

Spans = Sequence[tuple[int, int]]


class PlanError(AtlasError):
    """A plan that cannot be read or worked out, and why."""


def minutes(moment: datetime) -> int:
    return int((moment - EPOCH).total_seconds() // 60)


def moment(value: float) -> datetime:
    return EPOCH + timedelta(minutes=round(value))


def day_of(day: date) -> int:
    return (day - EPOCH.date()).days


@dataclass(eq=False)
class Week:
    """When work is done: a list of spans, in minutes from midnight, for each
    day from Monday to Sunday, and the days that differ."""

    name: str
    days: list[Spans]
    exceptions: dict[int, Spans] = field(default_factory=dict)
    #: Other weeks that hold for a time: first day, last day, seven days.
    weeks: list[tuple[int, int, list[Spans]]] = field(default_factory=list)
    _laid: dict[tuple[int, int], "Calendar"] = field(
        default_factory=dict, repr=False)

    def __deepcopy__(self, memo: Any) -> "Week":
        return self                         # no plan changes one that it has

    def lay(self, first: int, last: int) -> "Calendar":
        """This week over those days, which is worked out once: the same plan
        is played with many changes."""
        if (first, last) not in self._laid:
            while len(self._laid) > 3:
                del self._laid[next(iter(self._laid))]
            self._laid[first, last] = Calendar(self, first, last)
        return self._laid[first, last]

    def without(self, days: Iterable[int]) -> "Week":
        """The same week, but for some days on which nobody works."""
        new = copy.copy(self)
        new.exceptions = {**self.exceptions, **{d: [] for d in days}}
        new._laid = {}
        return new

    def on(self, day: int) -> Spans:
        if day in self.exceptions:
            return self.exceptions[day]
        weekday = (day + EPOCH.weekday()) % 7
        for first, last, days in self.weeks:
            if first <= day <= last:
                return days[weekday]
        return self.days[weekday]

    def both(self, other: "Week") -> "Week":
        """The time at which both work, as for a crew on a task that has a
        calendar of its own."""
        return _Both(f"{self.name} and {other.name}", self, other)


class _Both(Week):
    def __init__(self, name: str, one: Week, two: Week):
        super().__init__(name, [])
        self.one, self.two = one, two

    def on(self, day: int) -> Spans:
        if day in self.exceptions:
            return self.exceptions[day]
        return [(max(a, c), min(b, d)) for a, b in self.one.on(day)
                for c, d in self.two.on(day) if max(a, c) < min(b, d)]


STANDARD = Week("Standard", [[(480, 720), (780, 1020)]] * 5 + [[], []])
ALWAYS = Week("24 hours", [[(0, DAY)]] * 7)


class Calendar:
    """A week laid out over the days that a plan can touch."""

    def __init__(self, week: Week, first: int, last: int):
        self.name = week.name
        self.starts: list[int] = []
        self.ends: list[int] = []
        #: The working minutes before each span, and by the end of it.
        self.before: list[int] = []
        self.after: list[int] = []
        total = 0
        for day in range(first, last + 1):
            for begin, end in sorted(week.on(day)):
                begin, end = begin + day * DAY, end + day * DAY
                if self.ends and begin < self.ends[-1]:
                    raise PlanError(f"calendar {week.name!r} has working "
                                    f"times that overlap on "
                                    f"{moment(begin).date()}")
                if begin >= end:
                    continue
                if self.ends and begin == self.ends[-1]:
                    self.ends[-1] = end     # past midnight
                    total += end - begin
                    self.after[-1] = total
                    continue
                self.starts.append(begin)
                self.ends.append(end)
                self.before.append(total)
                total += end - begin
                self.after.append(total)
        if not self.starts:
            raise PlanError(f"calendar {week.name!r} has no working time")
        self.total = total

    def worked(self, when: float) -> float:
        """The working minutes until then."""
        n = bisect.bisect_right(self.starts, when) - 1
        if n < 0:
            return 0
        return self.before[n] + min(when, self.ends[n]) - self.starts[n]

    def opens(self, when: float) -> float:
        """The first moment from then on at which work can begin."""
        n = bisect.bisect_right(self.ends, when)
        if n == len(self.ends):
            raise PlanError(self._beyond())
        return max(when, self.starts[n])

    def closes(self, when: float) -> float:
        """The last moment up to then at which work can end."""
        n = bisect.bisect_left(self.starts, when) - 1
        return self.starts[0] if n < 0 else min(when, self.ends[n])

    def add(self, when: float, work: float) -> float:
        """The end of so much work begun then; less than none goes back."""
        if work == 0:
            return when
        if work < 0:
            return self.take(when, -work)
        goal = self.worked(when) + work
        n = bisect.bisect_left(self.after, goal)
        if n == len(self.after):
            raise PlanError(self._beyond())
        return self.starts[n] + goal - self.before[n]

    def take(self, when: float, work: float) -> float:
        """The latest moment to begin so much work that ends then."""
        if work == 0:
            return when
        goal = self.worked(when) - work
        n = bisect.bisect_right(self.before, goal) - 1
        if n < 0:
            raise PlanError(f"calendar {self.name!r}: the plan goes back "
                            f"before {moment(self.starts[0]).date()}")
        return self.starts[n] + goal - self.before[n]

    def _beyond(self) -> str:
        return (f"the plan goes on past {moment(self.ends[-1]).date()} in "
                f"calendar {self.name!r}")


@dataclass(frozen=True)
class Link:
    """``before`` has to start or finish first. ``lag`` is in working minutes
    of the calendar named, or in plain minutes."""

    before: str
    kind: str = "FS"
    lag: int = 0
    elapsed: bool = False


@dataclass(eq=False)
class Task:
    ident: str
    name: str
    work: int                           # planned, in working minutes
    week: Week = STANDARD
    code: str = ""                      # what people call it
    links: list[Link] = field(default_factory=list)
    trades: tuple[str, ...] = ()
    group: str = ""
    not_before: int | None = None       # its start
    done_not_before: int | None = None  # its finish
    late_start: int | None = None       # what a constraint allows
    late_finish: int | None = None
    began: int | None = None
    ended: int | None = None
    left: int | None = None             # working minutes still to do
    planned: int | None = None          # the baseline's
    promised: int | None = None         # the baseline's finish
    #: What the file says, for comparison.
    start: int | None = None
    finish: int | None = None

    @property
    def label(self) -> str:
        return f"{self.code} {self.name}".strip()

    @property
    def trade(self) -> str:
        return " + ".join(self.trades)

    @property
    def to_do(self) -> int:
        if self.ended is not None:
            return 0
        return self.work if self.left is None else self.left


@dataclass(eq=False)
class Plan:
    name: str
    start: int
    tasks: dict[str, Task]
    as_of: int | None = None            # nothing still to do is before this
    lag_by: str = "after"               # whose calendar a lag is counted in
    week: Week = STANDARD
    target: int | None = None           # the finish that was promised
    notes: list[str] = field(default_factory=list)

    @property
    def now(self) -> int:
        return self.start if self.as_of is None else self.as_of

    @property
    def waiting(self) -> list[Task]:
        return [t for t in self.tasks.values() if t.ended is None]


class Network:
    """The tasks in an order in which each comes after what it waits for,
    with their calendars laid out."""

    def __init__(self, plan: Plan):
        self.plan = plan
        self.order = in_order(plan.tasks)
        self.at = {t.ident: n for n, t in enumerate(self.order)}
        # room for a plan that takes three times as long, and two years
        work = sum(t.work for t in self.order)
        span = 730 + min(3 * work // 480 * 2 + 30, 36_500)
        seen = [plan.start, plan.now] + [
            m for t in self.order for m in (
                t.not_before, t.done_not_before, t.began, t.ended,
                t.late_start, t.late_finish) if m is not None]
        if max(seen) - min(seen) > CENTURY * DAY:
            raise PlanError(f"the plan has dates from {moment(min(seen)).year}"
                            f" to {moment(max(seen)).year}, which cannot be "
                            f"right")
        # in whole years, so that plans that differ little share calendars
        self.first = (min(seen) // DAY - 730) // 365 * 365
        self.last = -(-(max(seen) // DAY + span) // 365) * 365
        self.calendars = [self.lay(t.week) for t in self.order]
        self.links: list[list[tuple[int, str, int, Calendar]]] = []
        for n, task in enumerate(self.order):
            row = []
            for link in task.links:
                before = self.at[link.before]
                calendar = self.lay(ALWAYS) if link.elapsed else \
                    self.calendars[before if plan.lag_by == "before" else n] \
                    if plan.lag_by != "project" else self.lay(plan.week)
                row.append((before, link.kind, link.lag, calendar))
            self.links.append(row)
        self.work = [t.to_do for t in self.order]

    def lay(self, week: Week) -> Calendar:
        return week.lay(self.first, self.last)

    def forward(self, work: Sequence[float] | None = None,
                ) -> tuple[list[float], list[float], list[int]]:
        """When each task starts and finishes at the earliest, and which one
        it waited for: -1 where that was no task."""
        work = self.work if work is None else work
        starts: list[float] = []
        ends: list[float] = []
        drivers: list[int] = []
        now, base = self.plan.now, self.plan.start
        for n, task in enumerate(self.order):
            if task.ended is not None:
                began = task.ended if task.began is None else task.began
                starts.append(began)
                ends.append(task.ended)
                drivers.append(self._last_before(n, ends))
                continue
            calendar, need = self.calendars[n], work[n]
            start: float = now if self.plan.as_of is not None else base
            driver = -1
            if task.not_before is not None and task.not_before > start:
                start = task.not_before
            if task.done_not_before is not None:
                start = max(start, calendar.take(
                    task.done_not_before, need))
            for before, kind, lag, by in self.links[n]:
                when = ends[before] if kind[0] == "F" else starts[before]
                if lag:
                    when = by.add(when, lag)
                if kind[1] == "F":
                    when = calendar.take(when, need)
                if when > start:
                    start, driver = when, before
            end = start
            if need > 0:
                # opens and add in one, as this is nearly all of the work
                at = bisect.bisect_right(calendar.ends, start)
                if at == len(calendar.ends):
                    raise PlanError(calendar._beyond())
                opened = calendar.starts[at]
                if opened > start:
                    start = opened
                goal = calendar.before[at] + start - opened + need
                if goal > calendar.after[at]:
                    at = bisect.bisect_left(calendar.after, goal, at)
                    if at == len(calendar.after):
                        raise PlanError(calendar._beyond())
                end = calendar.starts[at] + goal - calendar.before[at]
            starts.append(start if task.began is None else task.began)
            ends.append(end)
            drivers.append(driver)
        return starts, ends, drivers

    def _last_before(self, n: int, ends: Sequence[float]) -> int:
        """For a finished task, the one before it that finished last."""
        found = [b for b, kind, _, _ in self.links[n] if kind == "FS"]
        return max(found, key=lambda b: ends[b], default=-1)

    def backward(self, end: float, work: Sequence[float] | None = None,
                 ) -> tuple[list[float], list[float]]:
        """When each may start and finish at the latest for that end."""
        work = self.work if work is None else work
        count = len(self.order)
        late_ends = [end] * count
        late_starts = [end] * count
        after: list[list[tuple[int, str, int, Calendar]]] = [
            [] for _ in range(count)]
        for n, row in enumerate(self.links):
            for before, kind, lag, by in row:
                after[before].append((n, kind, lag, by))
        for n in range(count - 1, -1, -1):
            task, calendar, need = self.order[n], self.calendars[n], work[n]
            finish = end
            if task.late_finish is not None:
                finish = min(finish, task.late_finish)
            if task.late_start is not None:
                finish = min(finish, calendar.add(task.late_start, need))
            for later, kind, lag, by in after[n]:
                when = late_starts[later] if kind[1] == "S" else \
                    late_ends[later]
                if lag:
                    when = by.add(when, -lag)
                if kind[0] == "S":
                    when = calendar.add(calendar.opens(when), need)
                finish = min(finish, when)
            if need:
                finish = calendar.closes(finish)
            late_ends[n] = finish
            late_starts[n] = calendar.take(finish, need)
        return late_starts, late_ends

    def slack(self) -> dict[str, float]:
        """The working minutes that each open task can slip before the end
        of the project does."""
        starts, ends, _ = self.forward()
        late_starts, late_ends = self.backward(max(ends, default=0))
        found = {}
        for n, task in enumerate(self.order):
            if task.ended is None:
                by = self.calendars[n]
                found[task.ident] = min(
                    by.worked(late_ends[n]) - by.worked(ends[n]),
                    by.worked(late_starts[n]) - by.worked(
                        by.opens(starts[n]) if self.work[n] else starts[n])
                    if task.began is None else 10 ** 9)
        return found

    def path(self, ends: Sequence[float], drivers: Sequence[int]) -> list[int]:
        """The chain of tasks that led to the end, last first."""
        n = max(range(len(ends)), key=lambda i: (ends[i], i))
        found = []
        while n >= 0:
            found.append(n)
            n = drivers[n]
        return found


def in_order(tasks: Mapping[str, Task]) -> list[Task]:
    """Each task after those it waits for, or an error that names a circle."""
    waits = {i: {link.before for link in t.links} for i, t in tasks.items()}
    for ident, before in waits.items():
        for missing in before - tasks.keys():
            raise PlanError(f"{tasks[ident].label!r} waits for {missing!r}, "
                            f"which is not in the plan")
    after: dict[str, list[str]] = {i: [] for i in tasks}
    for ident in tasks:
        for name in waits[ident]:
            after[name].append(ident)
    count = {i: len(b) for i, b in waits.items()}
    ready = [i for i in tasks if not count[i]]
    out = []
    for ident in ready:                     # it grows while it is read
        out.append(tasks[ident])
        for later in after[ident]:
            count[later] -= 1
            if not count[later]:
                ready.append(later)
    if len(out) < len(tasks):
        left = {i for i in tasks if count[i]}
        walk, seen = next(iter(sorted(left))), []
        while walk not in seen:
            seen.append(walk)
            walk = next(b for b in sorted(waits[walk]) if b in left)
        circle = seen[seen.index(walk):]
        raise PlanError("these tasks wait for each other in a circle: "
                        + " < ".join(tasks[i].label for i in circle[:8]))
    return out


def working_days(plan: Plan, work: float) -> float:
    """So many minutes of work, in days of the plan's own calendar."""
    longest = max((sum(b - a for a, b in d) for d in plan.week.days),
                  default=0)
    return work / (longest or 480)


def as_json(plan: Plan) -> dict[str, Any]:
    """What matters of a plan, for a digest: change any of it, and this
    changes."""
    return {"name": plan.name, "start": plan.start, "as_of": plan.as_of,
            "tasks": [[t.ident, t.name, t.work, t.to_do, t.began, t.ended,
                       t.not_before, t.done_not_before, list(t.trades),
                       t.week.name, sorted([k.before, k.kind, k.lag,
                                            k.elapsed] for k in t.links)]
                      for t in plan.tasks.values()]}


def spans(times: Iterable[tuple[int, int]]) -> Spans:
    """Working times in order, with an end at midnight as the day's end."""
    return sorted((a, b or DAY) for a, b in times)
