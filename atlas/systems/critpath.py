"""When will this project be finished? ``critpath`` reads a plan, plays it out
thousands of times, and says how likely each date is and which tasks decide it.

A plan gives one finish date, as if every task took as long as planned. They do
not, and a delay in one place is seldom made up in another. ``critpath`` learns
from finished work how long tasks really take, and plays the plan with that.

It also suggests how to win time back, by changing the order in which a crew
goes through its areas or by bringing a second crew. Each suggestion is played
against the plan as it is, with what happened on earlier projects, and only one
that wins is shown. Nothing changes until a person says yes, and then a new
file is written: the plan itself is never touched.

    critpath sample                         a plan to try it on
    critpath check plan.xml                 what makes a forecast unreliable
    critpath forecast plan.xml --by 2027-03-01 --html report.html
    critpath suggest plan.xml --history old.xml --any-order Electrical
    critpath apply plan.xml proposal.json --out new-plan.xml
    critpath serve plan.xml                 the same for an AI app, over MCP

What it takes for granted, so that it can be disagreed with:

* **How long a task takes** is its planned time multiplied by a ratio. The
  ratios are those of finished tasks of the same trade, from this plan and from
  ``--history``. With only a few, those of every trade, moved towards the
  trade's own; with none, an assumption that is printed as one.
* **Luck is shared.** In each run, three tasks in ten have the same luck, as
  they do on a site. Without that, a forecast is far too sure of itself.
* **Order that is a matter of choice** has to be named with ``--any-order``. No
  file says which links are physical, and concrete does not wait for opinions.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import random
import sys
import textwrap
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .. import yaml
from ..console import GONE, done, reader_left, use_utf8_stdout
from ..errors import AtlasError, Refusal
from ..mcp import McpServer
from . import critpath_files as files
from .critpath_plan import (DAY, Link, Network, Plan, PlanError, Task, Week,
                            as_json, day_of, in_order, moment,
                            working_days)

RUNS = 2000
#: The share of tasks that have the same luck in one run.
TOGETHER = 0.3
#: How many finished tasks a trade needs before its own ratios are used, how
#: many before they count at all, and how many there have to be altogether.
OF_A_TRADE, A_FEW, OF_ALL = 8, 3, 12
#: What is assumed where nothing is known: from a tenth quicker to half as
#: long again, and as planned in the middle of the lower half.
ASSUMED = (0.9, 0.95, 1.0, 1.05, 1.1, 1.2, 1.5)
#: A suggestion has to win this often, and by this many days in the middle.
WINS, SAVES = 0.8, 0.5
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep",
           "Oct", "Nov", "Dec")


def shown(value: float) -> str:
    """A date as people write it, the same in every country."""
    when = moment(value)
    return f"{when.day} {_MONTHS[when.month - 1]} {when.year}"


def odds(share: float) -> str:
    """A chance in whole percents. What did not happen in the runs could."""
    return "under 1%" if share < .01 else "over 99%" if share > .99 else \
        f"{share:.0%}"


def _day(text: str) -> int:
    try:
        return day_of(date.fromisoformat(text)) * DAY
    except ValueError:
        raise PlanError(f"{text!r} is not a date like 2027-03-01") from None


# ---------------------------------------------------------------------------
# How long things really take
# ---------------------------------------------------------------------------

class Habits:
    """How long finished tasks took, as a multiple of what was planned."""

    def __init__(self, plans: Iterable[Plan] = ()):
        self.trades: dict[str, list[float]] = {}
        self.all: list[float] = []
        self.plans: list[dict[str, list[float]]] = []
        for plan in plans:
            own: dict[str, list[float]] = {}
            for task in plan.tasks.values():
                if task.ended is None or task.began is None \
                        or not task.planned or task.planned < 60:
                    continue
                ratio = min(10.0, max(0.1, task.work / task.planned))
                own.setdefault("", []).append(ratio)
                for trade in task.trades:
                    own.setdefault(trade, []).append(ratio)
            if own:
                self.plans.append(own)
            for trade, found in own.items():
                (self.trades.setdefault(trade, []) if trade
                 else self.all).extend(found)
        self.wide = {"": _wider(self.all)}
        for trade, found in self.trades.items():
            if len(found) >= OF_A_TRADE:
                self.wide[trade] = _wider(found)
            elif len(found) >= A_FEW and len(self.all) >= OF_ALL:
                # all that is known, moved towards how this trade does
                own, any_ = (sum(r) / len(r) for r in (found, self.all))
                shift = (own / any_) ** (len(found) / (len(found) + 2))
                self.wide[trade] = [r * shift for r in self.wide[""]]

    def of(self, task: Task) -> Sequence[float]:
        for trade in task.trades:
            if trade in self.wide:
                return self.wide[trade]
        return self.wide[""] if len(self.all) >= OF_ALL else ASSUMED

    def basis(self, plan: Plan) -> str:
        if len(self.all) < OF_ALL:
            return (f"Assumed: tasks take from {ASSUMED[0]:g} to "
                    f"{ASSUMED[-1]:g} times as long as planned. Give finished "
                    f"projects with --history to use what really happened")
        own = {t for task in plan.waiting for t in task.trades
               if len(self.trades.get(t, ())) >= OF_A_TRADE}
        return (f"Learned from {len(self.all)} finished tasks, in "
                f"{len(self.plans)} plan{'s' * (len(self.plans) != 1)}"
                + (f"; {', '.join(sorted(own))} by their own record"
                   if own else ""))


def _wider(found: Sequence[float]) -> list[float]:
    """In order, with one more at each end: the best and the worst that has
    been seen so far are not the best and the worst there is."""
    row = sorted(found)
    if len(row) < 2:
        return row
    return [max(0.1, 2 * row[0] - row[1]), *row, 2 * row[-1] - row[-2]]


def _at(found: Sequence[float], share: float) -> float:
    """The ratio below which that share of the tasks lies."""
    place = share * (len(found) - 1)
    low = int(place)
    if low + 1 >= len(found):
        return found[-1]
    return found[low] + (found[low + 1] - found[low]) * (place - low)


# ---------------------------------------------------------------------------
# Playing the plan
# ---------------------------------------------------------------------------

@dataclass
class Risk:
    """A task that decides the end of some runs."""

    task: Task
    share: float                        # of the runs in which it did
    days: float                         # that it added, on average


@dataclass
class Forecast:
    plan: Plan
    ends: list[float]                   # of each run, in order
    planned: float                      # the end if all goes as planned
    risks: list[Risk]
    basis: str
    middle: dict[str, tuple[float, float]] = field(default_factory=dict)
    late: dict[str, float] = field(default_factory=dict)

    def by(self, share: float) -> float:
        """The date by which that share of the runs had finished."""
        return self.ends[min(len(self.ends) - 1,
                             max(0, -int(-share * len(self.ends) // 1) - 1))]

    def chance(self, when: float) -> float:
        """The confidence index: the share of runs finished by the end of
        that day."""
        limit = (when // DAY + 1) * DAY if when % DAY == 0 else when
        return sum(e <= limit for e in self.ends) / len(self.ends)


def forecast(plan: Plan, habits: Habits, runs: int = RUNS, seed: int = 1,
             ) -> Forecast:
    if not 10 <= runs <= 200_000:
        raise PlanError("the runs have to be from 10 to 200,000")
    net = Network(plan)
    rng = random.Random(seed)
    ratios = [habits.of(t) for t in net.order]
    count = len(net.order)
    ends_of: list[float] = []
    on_path, added = [0] * count, [0.0] * count
    sample: list[tuple[list[float], list[float]]] = []
    for _ in range(runs):
        luck = rng.random()
        work = [round(need * _at(found, luck if rng.random() < TOGETHER
                                 else rng.random())) if need else 0
                for need, found in zip(net.work, ratios)]
        starts, ends, drivers = net.forward(work)
        ends_of.append(max(ends))
        for n in net.path(ends, drivers):
            on_path[n] += 1
            added[n] += work[n] - net.work[n]
        if len(sample) < 500:
            sample.append((starts, ends))
    first, last, _ = net.forward()
    risks = [Risk(t, on_path[n] / runs, working_days(plan, added[n] / runs))
             for n, t in enumerate(net.order) if on_path[n] and net.work[n]]
    risks.sort(key=lambda r: (-r.days, -r.share))
    middle, late = {}, {}
    for n, task in enumerate(net.order):
        begun = sorted(s[0][n] for s in sample)
        over = sorted(s[1][n] for s in sample)
        half = len(sample) // 2
        middle[task.ident] = begun[half], over[half]
        late[task.ident] = over[min(len(over) - 1, len(over) * 8 // 10)]
    return Forecast(plan, sorted(ends_of), max(last), risks,
                    habits.basis(plan), middle, late)


# ---------------------------------------------------------------------------
# What happens on the site
# ---------------------------------------------------------------------------

_SITE = {"date": None, "progress": {"task", "started", "finished", "left"},
         "deliveries": {"task", "arrives", "what"},
         "weather": {"days", "stops"}}


def _named(plan: Plan, name: str) -> Task:
    found = [t for t in plan.tasks.values()
             if name in (t.ident if not t.code else t.code, t.name, t.label)]
    if len(found) != 1:
        raise PlanError(f"{'no task is' if not found else 'several are'} "
                        f"called {name!r}")
    return found[0]


def observed(plan: Plan, site: Mapping[str, Any]) -> tuple[Plan, list[str]]:
    """The plan as the site is today: what has been done, what arrives when,
    and the days on which some trades cannot work. And what that changed."""
    said: list[str] = []
    if not isinstance(site, Mapping):
        raise PlanError("a site report has to have names such as progress")
    for key, value in site.items():
        if key not in _SITE:
            raise PlanError(f"a site report has no {key!r}; it has "
                            f"{', '.join(_SITE)}")
        allowed = _SITE[key]
        for item in value or () if allowed else ():
            extra = set(item) - allowed if isinstance(item, Mapping) else {
                str(item)}
            if extra:
                raise PlanError(f"{key} has {sorted(extra)[0]!r}, and not "
                                f"one of {', '.join(sorted(allowed))}")
    new = copy.copy(plan)
    new.tasks = {i: copy.copy(t) for i, t in plan.tasks.items()}
    if site.get("date"):
        new.as_of = _day(str(site["date"])) + 8 * 60
        if new.as_of < plan.now:
            raise PlanError("the site report is older than the plan")
    for item in site.get("progress") or ():
        task = _named(new, str(item.get("task")))
        if item.get("started"):
            task.began = _day(str(item["started"])) + 8 * 60
        if item.get("finished"):
            task.ended = _day(str(item["finished"])) + 17 * 60
            task.began = task.ended if task.began is None else task.began
            if task.ended < task.began:
                raise PlanError(f"{task.label} finished before it started")
            task.left = 0
            said.append(f"{task.label} is finished")
        elif "left" in item:
            days = item["left"]
            if isinstance(days, bool) or not isinstance(days, (int, float)) \
                    or not 0 <= days < 10_000:
                raise PlanError(f"{task.label}: left is a number of days")
            longest = max((sum(b - a for a, b in d)
                           for d in task.week.days), default=480) or 480
            task.left = round(days * longest)
            task.began = new.now if task.began is None else task.began
            said.append(f"{task.label} has {days:g} days left")
        for when in (task.began, task.ended):
            if when is not None and when // DAY > new.now // DAY:
                raise PlanError(f"{task.label} has a date after the report's")
    for item in site.get("deliveries") or ():
        task = _named(new, str(item.get("task")))
        when = _day(str(item.get("arrives"))) + 8 * 60
        if task.began is None and when > (task.not_before or 0):
            task.not_before = when
            what = item.get("what", "a delivery")
            said.append(f"{task.label} waits for {what} on {shown(when)}")
    halted: dict[tuple[int, tuple[str, ...]], Week] = {}
    stops = [(day_of(date.fromisoformat(str(d))), trade)
             for item in site.get("weather") or ()
             for d in item.get("days") or () for trade in item.get(
                 "stops") or ()]
    for trade in sorted({t for _, t in stops}):
        count = 0
        for task in new.tasks.values():
            if trade in task.trades and task.ended is None:
                key = id(task.week), (trade,)
                if key not in halted:
                    halted[key] = task.week.without(
                        d for d, t in stops if t == trade)
                task.week = halted[key]
                count += 1
        if not count:
            raise PlanError(f"no task that is left is done by {trade!r}")
        lost = sum(t == trade for _, t in stops)
        said.append(f"{trade} cannot work on {lost} "
                    f"day{'s' * (lost != 1)}")
    return new, said


# ---------------------------------------------------------------------------
# What makes a forecast unreliable
# ---------------------------------------------------------------------------

def check(plan: Plan) -> list[str]:
    """What is wrong with a plan, or odd enough to be looked at."""
    net = Network(plan)
    waited = {k.before for t in plan.tasks.values() for k in t.links}
    said = list(plan.notes)

    def tell(found: Sequence[Task], words: str) -> None:
        if found:
            some = ", ".join(t.label for t in found[:3])
            said.append(f"{len(found)} {words}: {some}"
                        + (f" and {len(found) - 3} more"
                           if len(found) > 3 else ""))
    open_ = plan.waiting
    slack = net.slack()
    last = max(net.forward()[1])
    tell([t for t in open_ if t.ident not in waited
          and net.forward()[1][net.at[t.ident]] < last],
         "have nothing after them, so a delay in them is not seen")
    begins = [t for t in plan.tasks.values() if not t.links]
    tell([t for t in begins if t.not_before is None and t.began is None]
         if len(begins) > 1 else [],
         "wait for nothing, which is right only for what can begin now")
    tell([t for t in open_ if t.not_before is not None
          and t.late_start is not None],
         "are pinned to a date, and a delay does not move them in the plan")
    tell([t for t in open_ if slack[t.ident] < 0],
         "cannot meet the date that they are given")
    tell([t for t in open_ if working_days(plan, t.work) > 44],
         "take more than two months, which hides how they are going")
    tell([t for t in open_ if t.links and all(
        plan.tasks[k.before].ended is None and k.kind == "FS"
        for k in t.links) and t.began is not None],
        "have begun before what they wait for was finished")
    tell([t for t in open_ if t.began is None and t.start is not None
          and plan.as_of is not None and (t.finish or 0) < plan.now],
         "should be finished by now and have not begun")
    return said


# ---------------------------------------------------------------------------
# Suggestions
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Move:
    """A change of order: the links that some tasks have from now on."""

    kind: str                           # "swap" or "second crew"
    text: str
    links: tuple[tuple[str, tuple[Link, ...]], ...]


def _with(plan: Plan, links: Mapping[str, Iterable[Link]]) -> Plan:
    new = copy.copy(plan)
    new.tasks = dict(plan.tasks)
    for ident, row in links.items():
        task = copy.copy(plan.tasks[ident])
        task.links = list(row)
        new.tasks[ident] = task
    return new


def _crew_links(plan: Plan, trades: Iterable[str]) -> dict[str, list[str]]:
    """For each task, the one of the same trade in another area that it waits
    for only because the crew is busy there."""
    chosen = set(trades)
    found: dict[str, list[str]] = {}
    for task in plan.tasks.values():
        for link in task.links:
            before = plan.tasks[link.before]
            if link.kind == "FS" and link.lag >= 0 \
                    and len(task.trades) == 1 \
                    and task.trades == before.trades \
                    and task.trades[0] in chosen \
                    and task.group != before.group:
                found.setdefault(task.ident, []).append(before.ident)
    return found


def crews_to_ask_about(plan: Plan) -> list[str]:
    trades = {t for task in plan.waiting for t in task.trades}
    found = _crew_links(plan, trades)
    return sorted({plan.tasks[i].trades[0] for i in found
                   if plan.tasks[i].ended is None})


def _swapped(plan: Plan, trades: Iterable[str], first: str, second: str,
             ) -> dict[str, list[Link]] | None:
    """The links with two tasks of one crew the other way round, if they are
    next to each other in a single file."""
    before = _crew_links(plan, trades)
    after = [i for i, names in before.items() if first in names]
    later = [i for i, names in before.items() if second in names]
    earlier = before.get(first, [])
    if before.get(second) != [first] or after != [second] \
            or len(earlier) > 1 or len(later) > 1 \
            or any(before[i] != [second] for i in later):
        return None
    one, two = plan.tasks[first], plan.tasks[second]
    links = {
        first: [k for k in one.links if k.before not in earlier]
        + [Link(second, k.kind, k.lag, k.elapsed) for k in two.links
           if k.before == first],
        second: [k for k in two.links if k.before != first]
        + [k for k in one.links if k.before in earlier]}
    for ident in later:
        links[ident] = [Link(first, k.kind, k.lag, k.elapsed)
                        if k.before == second else k
                        for k in plan.tasks[ident].links]
    return links


def _alone(plan: Plan, trades: Iterable[str], first: str, second: str,
           ) -> dict[str, list[Link]] | None:
    """The links with a second crew for the later task."""
    return {second: [k for k in plan.tasks[second].links
                     if k.before != first]}


def moves(plan: Plan, trades: Iterable[str]) -> list[Move]:
    """Each way to change the order of two areas, for one crew and for all
    that go from the one to the other, which breaks no other link."""
    trades = list(trades)
    pairs: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for second, names in _crew_links(plan, trades).items():
        for first in names:
            one, two = plan.tasks[first], plan.tasks[second]
            if one.began is None and two.began is None:
                pairs.setdefault((one.group, two.group), []).append(
                    (first, second))
    good = []
    for (one_area, two_area), found in pairs.items():
        together = [found] if len(found) > 1 else []
        for tasks in [*([p] for p in found), *together]:
            crews = ", ".join(sorted({plan.tasks[a].trades[0]
                                      for a, _ in tasks}))
            for kind, change, words in (
                    ("swap", _swapped, f"Do {two_area} before {one_area}: "
                                       f"{crews}"),
                    ("second crew", _alone,
                     f"Bring a second crew for {two_area}, which then need "
                     f"not wait for {one_area}: {crews}")):
                now = plan
                for first, second in tasks:
                    new = change(now, trades, first, second)
                    if new is None:
                        break
                    now = _with(now, new)
                else:
                    try:
                        in_order(now.tasks)
                    except PlanError:
                        continue            # something else needs that order
                    good.append(Move(kind, words, tuple(
                        (i, tuple(t.links)) for i, t in now.tasks.items()
                        if t.links != plan.tasks[i].links)))
    return good


@dataclass
class Trial:
    """How a changed plan did against the plan as it is."""

    runs: int
    projects: int
    saved: float                        # working days, in the middle
    wins: float                         # share of the runs that end earlier
    losses: float

    @property
    def passed(self) -> bool:
        return self.saved >= SAVES and self.wins >= WINS


class Simulator:
    """Plays two plans side by side with what happened on earlier projects.

    Each run takes one of those projects, and gives every task the ratio of
    one of its tasks of the same trade. Both plans get the same, so that what
    is left between them is the change alone.
    """

    def __init__(self, habits: Habits, runs: int = 400, seed: int = 7):
        if len(habits.all) < OF_ALL:
            raise Refusal(
                f"a suggestion is tested against finished work, and there "
                f"are {len(habits.all)} finished tasks with a planned time "
                f"where {OF_ALL} are needed. Give earlier projects with "
                f"--history")
        self.habits, self.runs, self.seed = habits, runs, seed
        self._drawn: dict[int, dict[str, float]] = {}

    def _ratios(self, plan: Plan, run: int) -> dict[str, float]:
        """How long each task takes in that run, the same for every plan with
        the same tasks."""
        known = self._drawn.get(run)
        if known is not None and known.keys() == plan.tasks.keys():
            return known
        rng = random.Random(f"{self.seed}/{run}")
        project = self.habits.plans[run % len(self.habits.plans)]
        found = {}
        for ident in sorted(plan.tasks):
            pool = next((project[t] for t in plan.tasks[ident].trades
                         if t in project), project[""])
            found[ident] = rng.choice(pool)
        self._drawn[run] = found
        return found

    def ends(self, plan: Plan, runs: int) -> list[float]:
        net = Network(plan)
        found = []
        for run in range(runs):
            ratios = self._ratios(plan, run)
            _, ends, _ = net.forward([
                round(w * ratios[t.ident])
                for w, t in zip(net.work, net.order)])
            found.append(max(ends))
        return found

    def trial(self, plan: Plan, changed: Plan) -> Trial:
        one, two = (self.ends(p, self.runs) for p in (plan, changed))
        calendar = Network(plan).lay(plan.week)
        saved = sorted(working_days(plan, calendar.worked(a)
                                    - calendar.worked(b))
                       for a, b in zip(one, two))
        return Trial(self.runs, len(self.habits.plans),
                     saved[len(saved) // 2],
                     sum(d > 0 for d in saved) / len(saved),
                     sum(d < 0 for d in saved) / len(saved))


@dataclass
class Suggestion:
    moves: list[Move]
    plan: Plan
    trial: Trial


def suggest(plan: Plan, habits: Habits, trades: Sequence[str],
            most: int = 3, seed: int = 7, runs: int = 400,
            ) -> list[Suggestion]:
    """Ways to finish earlier that hold against earlier projects: first with
    the crews that there are, and then with more."""
    known = {t for task in plan.waiting for t in task.trades}
    for trade in trades:
        if trade not in known:
            raise PlanError(f"no task that is left is done by {trade!r}. "
                            f"There are: {', '.join(sorted(known))}")
    simulator = Simulator(habits, runs, seed)
    found = []
    for kinds in (("swap",), ("swap", "second crew")):
        now, made = plan, []
        base = simulator.ends(plan, 40)
        while len(made) < most:
            best = None
            for move in moves(now, trades):
                if move.kind not in kinds:
                    continue
                new = _with(now, dict(move.links))
                gain = sum(base) - sum(simulator.ends(new, 40))
                if gain > 0 and (best is None or gain > best[0]):
                    best = gain, move, new
            if best is None or best[0] < SAVES * DAY * 40 / 2:
                break
            made.append(best[1])
            now = best[2]
            base = simulator.ends(now, 40)
        if made and not any(s.moves == made for s in found):
            trial = simulator.trial(plan, now)
            if trial.passed:
                found.append(Suggestion(made, now, trial))
    return found


# ---------------------------------------------------------------------------
# A proposal, and what becomes of it
# ---------------------------------------------------------------------------

def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(
        ",", ":"), ensure_ascii=False).encode()).hexdigest()


def proposal(plan: Plan, suggestion: Suggestion) -> dict[str, Any]:
    """What a person decides on, bound to the plan that it was made for."""
    links: dict[str, tuple[Link, ...]] = {}
    for move in suggestion.moves:
        links.update(move.links)
    before = max(Network(plan).forward()[1])
    after = max(Network(suggestion.plan).forward()[1])
    trial = suggestion.trial
    body = {
        "plan": digest(as_json(plan)), "project": plan.name,
        "moves": [m.text for m in suggestion.moves],
        "links": {i: [[k.before, k.kind, k.lag, k.elapsed] for k in row]
                  for i, row in sorted(links.items())},
        "finish_as_planned": [shown(before), shown(after)],
        "tested": {"runs": trial.runs, "projects": trial.projects,
                   "days_saved": round(trial.saved, 1),
                   "wins": round(trial.wins, 3),
                   "losses": round(trial.losses, 3)}}
    return {**body, "sha256": digest(body)}


def changed(source: files.PlanFile, made: Mapping[str, Any]) -> bytes:
    """The file with an approved proposal in it, or a refusal if either has
    changed since. What is written is read again, and has to give the plan
    that was approved."""
    body = {k: v for k, v in made.items() if k != "sha256"}
    if digest(body) != made.get("sha256"):
        raise Refusal("the proposal is not as it was made")
    plan = source.plan
    if made["plan"] != digest(as_json(plan)):
        raise Refusal("the plan has changed since this was proposed, so it "
                      "has to be worked out again")
    links = {i: [Link(b, k, lag, e) for b, k, lag, e in row]
             for i, row in made["links"].items()}
    new = _with(plan, links)
    old, now = Network(plan), Network(new)
    first, over, _ = old.forward()
    then, done, _ = now.forward()
    dates = {}
    for ident, n in old.at.items():
        task, m = plan.tasks[ident], now.at[ident]
        # only where the file has the dates that are worked out here
        if task.began is None and (task.start, task.finish) == (
                first[n], over[n]) and (then[m], done[m]) != (
                first[n], over[n]):
            dates[ident] = int(then[m]), int(done[m])
    data = source.write(links, dates)
    again = files.loads(data, "what was written",
                        getattr(source, "asked", ""))
    again.plan.as_of = plan.as_of
    kept = {i: sorted(map(repr, t.links)) for i, t in again.plan.tasks.items()}
    if kept != {i: sorted(map(repr, t.links)) for i, t in new.tasks.items()} \
            or max(Network(again.plan).forward()[1]) != max(done):
        raise PlanError("what was written does not give the plan that was "
                        "approved, so nothing was kept")
    return data


# ---------------------------------------------------------------------------
# For an AI app, and for a person at a terminal
# ---------------------------------------------------------------------------

def told(found: Forecast, target: float) -> dict[str, Any]:
    """A forecast in few words, for a program."""
    return {
        "project": found.plan.name, "as_of": shown(found.plan.now),
        "finish_as_planned": shown(found.planned),
        "target": shown(target),
        "chance_to_meet_target": round(found.chance(target), 3),
        "even_odds": shown(found.by(0.5)), "eight_in_ten": shown(found.by(.8)),
        "nine_in_ten": shown(found.by(0.9)), "basis": found.basis,
        "decided_by": [{"task": r.task.label, "trade": r.task.trade,
                        "share_of_runs": round(r.share, 2),
                        "days_added": round(r.days, 1)}
                       for r in found.risks[:8]]}


def server(plan: Plan, habits: Habits, target: float) -> McpServer:
    """Three questions that an app's model can ask. None changes anything."""
    mcp = McpServer("critpath", instructions=(
        f"The schedule of {plan.name}. Give dates as they come, always with "
        f"how likely they are. You cannot change the plan: a person does "
        f"that with 'critpath apply'."))

    @mcp.tool(description="How likely the project is to finish by a date "
                          "such as 2027-03-01, or by the one that was "
                          "promised, and which tasks decide it.")
    def finish_forecast(by: str = "") -> dict[str, Any]:
        return told(forecast(plan, habits), _day(by) if by else target)

    @mcp.tool(description="What makes the forecast unreliable, such as tasks "
                          "with nothing after them.")
    def plan_problems() -> dict[str, Any]:
        return {"problems": check(plan)}

    @mcp.tool(description="Changes of order that would finish the project "
                          "earlier, tested against earlier projects. Name "
                          "only trades of which a person has said that their "
                          "areas can be done in any order.")
    def ways_to_win_time(any_order: list) -> dict[str, Any]:
        return {"trades_with_a_choice": crews_to_ask_about(plan),
                "suggestions": [{
                    "changes": [m.text for m in s.moves],
                    "days_saved": round(s.trial.saved, 1),
                    "earlier_in": round(s.trial.wins, 2)} for s in suggest(
                        plan, habits, [str(t) for t in any_order])]}
    return mcp


def ask_person(question: str) -> str:
    """An answer typed by somebody. A program that runs this gets none."""
    if not sys.stdin.isatty():
        raise Refusal("a person has to approve this, at a terminal")
    return input(question)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="critpath", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    verbs = parser.add_subparsers(dest="verb", required=True)

    def verb(name: str, words: str, plan: bool = True,
             ) -> argparse.ArgumentParser:
        found = verbs.add_parser(name, help=words, description=words)
        if plan:
            found.add_argument("plan", type=Path, help="Microsoft Project's "
                               "XML, or Primavera's XER or XML")
            found.add_argument("--project", default="",
                               help="which project, if the file has several")
        return found

    def more(found: argparse.ArgumentParser) -> None:
        found.add_argument("--history", type=Path, action="append",
                           default=[], metavar="FILE",
                           help="an earlier project that is finished")
        found.add_argument("--site", type=Path, metavar="FILE",
                           help="what the site reports: progress, deliveries "
                                "and days lost to weather")
        found.add_argument("--seed", type=int, default=1,
                           help="the same number gives the same runs")
    new = verb("sample", "Write a made-up plan to try this on.", False)
    new.add_argument("folder", type=Path, nargs="?",
                     default=Path("critpath-sample"))
    verb("check", "Say what makes a forecast of this plan unreliable.")
    one = verb("forecast", "Say how likely each finish date is.")
    more(one)
    one.add_argument("--by", metavar="DATE", help="the date to be met; the "
                     "plan's own finish if not given")
    one.add_argument("--runs", type=int, default=RUNS)
    one.add_argument("--html", type=Path, metavar="FILE",
                     help="write a page with the odds and the plan")
    one.add_argument("--json", action="store_true")
    two = verb("suggest", "Look for ways to win time, and test them.")
    more(two)
    two.add_argument("--any-order", action="append", default=[],
                     metavar="TRADE", help="a trade whose areas can be done "
                     "in any order")
    two.add_argument("--save", type=Path, default=Path("proposal.json"),
                     metavar="FILE", help="where the proposal is written")
    two.add_argument("--take", type=int, default=1, metavar="NUMBER",
                     help="which of those found is written")
    three = verb("apply", "Write a new plan with an approved proposal in it.")
    three.add_argument("proposal", type=Path)
    three.add_argument("--out", type=Path, required=True, metavar="FILE")
    four = verb("serve", "Answer an AI app's questions, over MCP.")
    more(four)
    return parser


def _wrapped(text: str, first: str = "  - ") -> str:
    return textwrap.fill(text, 79, initial_indent=first,
                         subsequent_indent=" " * len(first))


def _show(found: Forecast, target: float) -> None:
    print(f"{found.plan.name}, as of {shown(found.plan.now)}\n")
    print(f"  {odds(found.chance(target))}: the chance to finish by "
          f"{shown(target)}\n")
    for name, when in (("As planned", found.planned),
                       ("Even odds", found.by(.5)),
                       ("8 chances in 10", found.by(.8)),
                       ("9 chances in 10", found.by(.9))):
        print(f"  {name:<17}{shown(when)}")
    print("\nWhat decides it:")
    for risk in found.risks[:5]:
        print(f"  {risk.task.label[:46]:<47}{risk.share:>4.0%} of runs, "
              f"{risk.days:+.1f} days")
    print("\n" + _wrapped(found.basis + ".", ""))


def main(argv: list[str] | None = None,
         ask: Callable[[str], str] = ask_person) -> int:
    args = _parser().parse_args(argv)
    if args.verb != "serve":
        use_utf8_stdout()
    try:
        return done(_VERBS[args.verb](args, ask))
    except (AtlasError, OSError) as exc:
        if reader_left(exc):
            return GONE
        print(textwrap.fill(f"critpath: {exc}", 79, break_long_words=False,
                            break_on_hyphens=False), file=sys.stderr)
        return 1 if isinstance(exc, Refusal) else 2


def _opened(args: argparse.Namespace) -> tuple[Plan, Habits, list[str]]:
    plan = files.load(args.plan, args.project).plan
    habits = Habits([plan, *(files.load(p).plan for p in args.history)])
    said: list[str] = []
    if args.site:
        plan, said = observed(plan, yaml.load(
            args.site.read_text(encoding="utf-8")))
    return plan, habits, said


def _forecast(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    plan, habits, said = _opened(args)
    found = forecast(plan, habits, args.runs, args.seed)
    target = _day(args.by) if args.by else plan.target or found.planned
    if args.json:
        print(json.dumps(told(found, target), indent=2, ensure_ascii=False))
    else:
        for line in said:
            print(f"  site: {line}")
        _show(found, target)
    if args.html:
        from .critpath_show import page
        args.html.write_text(page(found, target, check(plan)), "utf-8")
        if not args.json:
            print(f"\nThe page is {args.html}")
    return 0


def _suggest(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    plan, habits, _ = _opened(args)
    choices = crews_to_ask_about(plan)
    if not args.any_order:
        if not choices:
            print("No crew goes from one area to another in this plan, so "
                  "there is no order to change.")
            return 0
        print(_wrapped(
            "These crews go from area to area. No file says whether that "
            "order is a matter of choice. Name those for which it is, and "
            "leave out any whose next area rests on the last one:", ""))
        for trade in choices:
            print(f"  --any-order \"{trade}\"")
        return 1
    found = suggest(plan, habits, args.any_order, seed=args.seed + 6)
    if not found:
        print("Nothing that was tried wins half a day in 8 of 10 trials.")
        return 0
    for number, one in enumerate(found, 1):
        trial = one.trial
        print(f"{number}. Typically {trial.saved:.1f} days earlier. It was "
              f"earlier in {trial.wins:.0%} of {trial.runs} trials, and "
              f"later in {trial.losses:.0%}")
        for move in one.moves:
            print(_wrapped(move.text))
    if args.site:
        print("\nWithout the site's report nothing can be saved: put it into "
              "the plan first.")
        return 0
    if not 1 <= args.take <= len(found):
        raise PlanError(f"--take has to be from 1 to {len(found)}")
    args.save.write_text(json.dumps(proposal(plan, found[args.take - 1]),
                                    indent=2, ensure_ascii=False), "utf-8")
    print(f"\nNumber {args.take} is in {args.save}. The plan has not been "
          f"changed.\n"
          f"  critpath apply {args.plan} {args.save} --out new-plan"
          f"{args.plan.suffix}")
    return 0


def _apply(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    source = files.load(args.plan, args.project)
    try:
        made = json.loads(args.proposal.read_text(encoding="utf-8"))
        moves_, dates = made["moves"], made["finish_as_planned"]
    except (ValueError, KeyError, TypeError):
        raise PlanError(f"{args.proposal} is not a proposal") from None
    if args.out.exists():
        raise PlanError(f"{args.out} is there already, and is not written "
                        f"over")
    data = changed(source, made)
    print(f"{made['project']}: from {dates[0]} to {dates[1]} as planned")
    for text in moves_:
        print(_wrapped(str(text)))
    if ask("Do you approve this? Type yes: ").strip().lower() != "yes":
        print("Nothing was written.")
        return 1
    with open(args.out, "xb") as handle:
        handle.write(data)
    print(f"Written to {args.out}. {args.plan} is as it was.")
    return 0


def _check(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    source = files.load(args.plan, args.project)
    said = check(source.plan)
    print(f"{source.plan.name}: {source.kind}, {len(source.plan.tasks)} "
          f"tasks, {len(source.plan.waiting)} to go")
    print("\n".join(map(_wrapped, said)) if said else
          "  Nothing stands out.")
    return 0


def _sample(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    from .critpath_show import write_sample
    found = write_sample(args.folder)
    print("\n".join(map(str, found)))
    name = args.folder
    print(f"\nNow try:\n  critpath forecast {name / 'plan.xml'} --history "
          f"{name / 'finished-1.xml'} --history {name / 'finished-2.xml'} "
          f"--html report.html")
    return 0


def _serve(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    plan, habits, _ = _opened(args)
    server(plan, habits, plan.target or max(Network(plan).forward()[1])).run()
    return 0


_VERBS = {"sample": _sample, "check": _check, "forecast": _forecast,
          "suggest": _suggest, "apply": _apply, "serve": _serve}

if __name__ == "__main__":
    raise SystemExit(main())
