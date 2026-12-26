"""What ``critpath`` shows: a page with the odds and the plan, and a made-up
project to try it on."""

from __future__ import annotations

import random
from datetime import date
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Sequence
from xml.sax.saxutils import escape as xml

from .critpath_plan import (ALWAYS, DAY, STANDARD, Link, Network, Plan, Task,
                            Week, day_of, minutes, moment)

if TYPE_CHECKING:
    from .critpath import Forecast, Suggestion

# ---------------------------------------------------------------------------
# A plan as Microsoft Project's XML
# ---------------------------------------------------------------------------

_KINDS = {"FF": 0, "FS": 1, "SF": 2, "SS": 3}


def as_xml(plan: Plan) -> bytes:
    """The plan in a file that Microsoft Project opens. Only what is in the
    plan is written, with an outline of one level for its groups."""
    net = Network(plan)
    starts, ends, _ = net.forward()
    weeks: dict[int, tuple[int, Week]] = {}
    for week in [plan.week, *(t.week for t in plan.tasks.values())]:
        if week is not ALWAYS:
            weeks.setdefault(id(week), (len(weeks) + 1, week))
    crews: dict[str, int] = {}
    for task in plan.tasks.values():
        for trade in task.trades:
            crews.setdefault(trade, len(crews) + 1)
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<Project xmlns="http://schemas.microsoft.com/project">']

    def put(name: str, value: object) -> None:
        out.append(f"<{name}>{xml(str(value))}</{name}>")

    def time(name: str, value: float | None) -> None:
        if value is not None:
            put(name, moment(value).isoformat())

    def work(name: str, value: float) -> None:
        put(name, f"PT{int(value) // 60}H{int(value) % 60}M0S")

    put("Name", plan.name)
    put("Title", plan.name)
    time("StartDate", plan.start)
    time("FinishDate", max(ends))
    put("CalendarUID", 1)
    put("MinutesPerDay", 480)
    put("MinutesPerWeek", 2400)
    time("StatusDate", plan.as_of)
    out.append("<Calendars>")
    for number, week in weeks.values():
        out.append("<Calendar>")
        put("UID", number)
        put("Name", week.name)
        put("IsBaseCalendar", 1)
        put("BaseCalendarUID", -1)
        out.append("<WeekDays>")

        def times(spans: Sequence[tuple[int, int]]) -> None:
            put("DayWorking", int(bool(spans)))
            if spans:
                out.append("<WorkingTimes>")
                for a, b in spans:
                    out.append(
                        f"<WorkingTime><FromTime>{a // 60:02}:{a % 60:02}:00"
                        f"</FromTime><ToTime>{b // 60 % 24:02}:{b % 60:02}:00"
                        f"</ToTime></WorkingTime>")
                out.append("</WorkingTimes>")
        for day in range(7):
            out.append("<WeekDay>")
            put("DayType", (day + 1) % 7 + 1)
            times(week.days[day])
            out.append("</WeekDay>")
        out.append("</WeekDays><Exceptions>")
        for day, spans in sorted(week.exceptions.items()):
            out.append("<Exception><EnteredByOccurrences>0"
                       "</EnteredByOccurrences><TimePeriod>")
            time("FromDate", day * DAY)
            time("ToDate", day * DAY + DAY - 1)
            out.append("</TimePeriod>")
            put("Occurrences", 1)
            put("Name", moment(day * DAY).date())
            put("Type", 1)
            times(spans)
            out.append("</Exception>")
        out.append("</Exceptions></Calendar>")
    out.append("</Calendars><Tasks>")
    numbers = {i: n for n, i in enumerate(plan.tasks, 1000)}
    row, group = 0, ""
    for task in plan.tasks.values():
        if task.group and task.group != group:
            row += 1
            out.append("<Task>")
            for name, value in (("UID", row), ("ID", row),
                                ("Name", task.group), ("OutlineLevel", 1),
                                ("Summary", 1)):
                put(name, value)
            out.append("</Task>")
        group = task.group
        row += 1
        n = net.at[task.ident]
        out.append("<Task>")
        put("UID", numbers[task.ident])
        put("ID", row)
        put("Name", task.name)
        put("OutlineLevel", 2 if group else 1)
        time("Start", starts[n])
        time("Finish", ends[n])
        work("Duration", task.work)
        put("DurationFormat", 8 if task.week is ALWAYS else 7)
        put("Milestone", int(not task.work))
        put("Summary", 0)
        done = task.ended is not None
        left = task.to_do
        put("PercentComplete", 100 if done else round(
            100 * (1 - left / task.work)) if task.work and task.left
            is not None else 0)
        if task.began is not None:
            time("ActualStart", task.began)
            time("ActualFinish", task.ended)
            work("ActualDuration", max(0, task.work - left))
        work("RemainingDuration", left)
        put("ConstraintType", 4 if task.not_before is not None else 0)
        put("CalendarUID", -1 if task.week in (plan.week, ALWAYS)
            else weeks[id(task.week)][0])
        time("ConstraintDate", task.not_before)
        for link in task.links:
            out.append("<PredecessorLink>")
            put("PredecessorUID", numbers[link.before])
            put("Type", _KINDS[link.kind])
            put("LinkLag", link.lag * 10)
            put("LagFormat", 8 if link.elapsed else 7)
            out.append("</PredecessorLink>")
        if task.planned is not None:
            out.append("<Baseline>")
            put("Number", 0)
            time("Finish", task.promised)
            work("Duration", task.planned)
            out.append("</Baseline>")
        out.append("</Task>")
    out.append("</Tasks><Resources>")
    for trade, number in crews.items():
        out.append("<Resource>")
        put("UID", number)
        put("ID", number)
        put("Name", trade)
        put("Type", 1)
        out.append("</Resource>")
    out.append("</Resources><Assignments>")
    number = 0
    for task in plan.tasks.values():
        for trade in task.trades:
            number += 1
            out.append("<Assignment>")
            put("UID", number)
            put("TaskUID", numbers[task.ident])
            put("ResourceUID", crews[trade])
            put("Units", 1)
            work("Work", task.work)
            work("ActualWork", task.work - task.to_do
                 if task.began is not None else 0)
            work("RemainingWork", task.to_do)
            out.append("</Assignment>")
    out.append("</Assignments></Project>")
    return "\n".join(out).encode()


# ---------------------------------------------------------------------------
# A project that never was
# ---------------------------------------------------------------------------

#: How each trade really does: the middle of its ratios, and how far they go.
TRUTH = {"Concrete": (1.0, 0.10), "Steel": (1.05, 0.12),
         "Electrical": (1.30, 0.25), "Plumbing": (1.10, 0.20),
         "Drywall": (1.0, 0.10), "Painting": (0.95, 0.10)}
_AREAS = ("North wing", "East wing", "South wing", "West wing", "Tower",
          "Annex")
_WORK = (("Electrical", "E", "Pull cables", 6),
         ("Plumbing", "P", "Lay pipes", 5),
         ("Drywall", "W", "Close walls", 5), ("Painting", "F", "Paint", 4))


def made_up(seed: int, name: str, start: date, areas: int = 4,
            late: int = 0) -> Plan:
    """A building of several wings. Each crew goes from wing to wing, and in
    each wing the trades follow one another. ``late`` is the wing whose steel
    comes late."""
    rng = random.Random(f"critpath/{seed}")
    begin = minutes(moment(day_of(start) * DAY)) + 8 * 60
    tasks: dict[str, Task] = {}

    def add(code: str, what: str, days: float, group: str, trade: str,
            *after: str) -> str:
        tasks[code] = Task(code, what, round(days * 480), STANDARD, code,
                           [Link(a) for a in after if a], (trade,) if trade
                           else (), group, planned=round(days * 480))
        return code
    ground = add("G1", "Dig and pour the foundation", 10 + rng.randrange(4),
                 "Ground", "Concrete")
    last: dict[str, str] = {}
    ends = []
    for n in range(areas):
        area = _AREAS[n]
        frame = add(f"S{n + 1}", f"Raise the frame, {area}",
                    4 + rng.randrange(3), area, "Steel", ground,
                    last.get("Steel", ""))
        last["Steel"] = frame
        if n + 1 == late:
            tasks[frame].not_before = begin + 45 * DAY
            last["Steel"] = tasks[frame].links[-1].before
        before = frame
        for trade, code, what, days in _WORK:
            before = add(f"{code}{n + 1}", f"{what}, {area}",
                         days + rng.randrange(3), area, trade, before,
                         last.get(trade, ""))
            last[trade] = before
        ends.append(before)
    add("H1", "Hand over", 0, "Close", "", *ends)
    plan = Plan(name, begin, tasks)
    net = Network(plan)
    starts, over, _ = net.forward()
    for task in tasks.values():
        n = net.at[task.ident]
        task.start, task.finish = int(starts[n]), int(over[n])
        task.promised = task.finish
    plan.target = int(max(over))
    return plan


def played(plan: Plan, seed: int, until: int | None = None) -> Plan:
    """The plan after some of it has happened, as :data:`TRUTH` has it: all of
    it, or what had been done by a day. A task has the same luck in whatever
    order the tasks are done."""
    net = Network(plan)
    work = []
    for task in net.order:
        middle, wide = TRUTH.get(task.trade, (1.0, 0.0))
        # a long tail to the late side, as on every site
        luck = random.Random(f"critpath/{seed}/{task.ident}").random()
        ratio = middle * (1 + wide * (luck ** 2 * 2.5 - 0.5))
        work.append(round(task.to_do * ratio / 30) * 30)
    starts, ends, _ = net.forward(work)
    for n, task in enumerate(net.order):
        if task.ended is not None \
                or until is not None and starts[n] >= until:
            continue
        done = task.work - task.to_do
        if task.began is None:
            task.began = int(net.calendars[n].opens(starts[n])
                             if work[n] else starts[n])
        if until is None or ends[n] <= until:
            task.ended = int(ends[n])
            task.work, task.left = done + work[n], 0
        else:
            calendar = net.calendars[n]
            left = calendar.worked(ends[n]) - calendar.worked(until)
            # nobody on the site knows yet that it will take longer
            task.left = round(min(left / (work[n] / task.to_do),
                                  task.to_do) / 30) * 30
    plan.as_of = until if until is not None else int(max(ends))
    return plan


SITE = """\
# What the site reports today. Dates are in quotation marks.
date: "{date}"
progress:
  - {{task: "Raise the frame, North wing", left: 1.5}}
deliveries:
  - {{task: "Raise the frame, East wing", arrives: "{steel}",
     what: the steel}}
weather:
  - {{days: ["{rain}"], stops: [Steel]}}
"""


def write_sample(folder: Path) -> list[Path]:
    """A plan under way, two finished projects, and a report from the site."""
    folder.mkdir(parents=True, exist_ok=True)
    start = date(2026, 9, 7)
    plan = played(made_up(1, "Riverside School", start, late=2), 1,
                  day_of(date(2026, 10, 1)) * DAY + 8 * 60)
    found = [(folder / "plan.xml", as_xml(plan))]
    for n, (name, begun) in enumerate((
            ("Harbour Clinic", date(2024, 3, 4)),
            ("Mill Lane Library", date(2025, 2, 3))), 1):
        found.append((folder / f"finished-{n}.xml", as_xml(played(
            made_up(20 + n, name, begun, 6), 20 + n))))
    found.append((folder / "site.yaml", SITE.format(
        date="2026-10-02", steel="2026-10-30", rain="2026-10-05").encode()))
    for path, data in found:
        path.write_bytes(data)
    return [p for p, _ in found]


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------

_STYLE = """
:root{--ink:#1c2430;--soft:#5d6878;--line:#d9dee6;--card:#fff;--back:#f4f6f9;
--bar:#9db7d5;--now:#275da8;--risk:#c8552b;--good:#2d7d5a}
@media(prefers-color-scheme:dark){:root{--ink:#e8ecf2;--soft:#9aa6b8;
--line:#333c4a;--card:#1c232d;--back:#12171e;--bar:#3f5a7a;--now:#7fb0ee;
--risk:#ec8a62;--good:#6cc39b}}
*{box-sizing:border-box}body{margin:0;background:var(--back);color:var(--ink);
font:16px/1.5 system-ui,-apple-system,'Segoe UI',sans-serif}
main{max-width:980px;margin:0 auto;padding:32px 20px 60px}
h1{font-size:28px;margin:0 0 4px}h2{font-size:19px;margin:0 0 12px}
p{margin:0 0 12px}.soft{color:var(--soft)}
section{background:var(--card);border:1px solid var(--line);
border-radius:12px;padding:22px;margin-top:18px;overflow-x:auto}
.big{font-size:52px;font-weight:700;line-height:1.1}
.dates{display:flex;flex-wrap:wrap;gap:14px 40px}.dates b{display:block;
font-size:20px}svg{display:block;max-width:100%;height:auto}
svg text{fill:var(--soft);font:12px system-ui,sans-serif}
table{border-collapse:collapse;width:100%}td,th{text-align:left;
padding:7px 12px 7px 0;border-bottom:1px solid var(--line)}
th{color:var(--soft);font-weight:500}td.n{white-space:nowrap}
"""


def _curve(found: "Forecast", target: float) -> str:
    from .critpath import shown
    first = min(found.ends[0], target) // DAY
    last = max(found.ends[-1], target) // DAY + 1
    step = max(1, round((last - first) / 40))
    bins = [0] * (int((last - first) // step) + 1)
    for end in found.ends:
        bins[int((end // DAY - first) // step)] += 1
    wide, high, top = 900, 200, max(bins)
    each = wide / len(bins)
    at = lambda when: max(0.0, min(float(wide), (  # noqa: E731
        when / DAY - first) / step * each))
    out = [f'<svg viewBox="0 0 {wide} {high + 44}" role="img" aria-label="How '
           f'often each finish date came up in {len(found.ends)} runs">']
    for n, count in enumerate(bins):
        tall = high * count / top
        early = (first + n * step) * DAY <= target
        out.append(f'<rect x="{n * each:.1f}" y="{high - tall + 20:.1f}" '
                   f'width="{max(1, each - 2):.1f}" height="{tall:.1f}" '
                   f'fill="var(--{"good" if early else "bar"})"/>')
    marks = [(target, "promised", "risk"), (found.by(.5), "even odds", "now"),
             (found.by(.8), "8 in 10", "now")]
    for level, (when, name, colour) in enumerate(marks):
        x = at(when)
        side = "end" if x > wide * .8 else "start"
        out.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="14" y2="{high + 20}" '
                   f'stroke="var(--{colour})" stroke-width="2"/>'
                   f'<text x="{x + (-6 if side == "end" else 6):.1f}" '
                   f'y="{14 + 15 * level}" text-anchor="{side}">{name}</text>')
    for share, side in ((0.0, "start"), (0.5, "middle"), (1.0, "end")):
        day = (first + share * (last - first)) * DAY
        out.append(f'<text x="{share * wide:.0f}" y="{high + 38}" '
                   f'text-anchor="{side}">{shown(day)}</text>')
    return "".join(out) + "</svg>"


def _bars(found: "Forecast", most: int = 60) -> str:
    """The plan as bars: as planned, and where it is likely to end."""
    from .critpath import shown
    plan = found.plan
    net = Network(plan)
    starts, ends, _ = net.forward()
    risky = {r.task.ident for r in found.risks if r.share >= .3}
    rows = sorted(plan.waiting, key=lambda t: starts[net.at[t.ident]])[:most]
    first = min(starts[net.at[t.ident]] for t in rows)
    last = max(found.late[t.ident] for t in rows)
    wide, left, tall = 900, 290, 24
    scale = (wide - left) / max(1, last - first)
    x = lambda when: left + (when - first) * scale  # noqa: E731
    out = [f'<svg viewBox="0 0 {wide} {tall * len(rows) + 30}" role="img" '
           f'aria-label="Each task as planned and as it is likely to go">']
    for n, task in enumerate(rows):
        i, y = net.at[task.ident], n * tall
        label = task.label if len(task.label) < 42 else task.label[:40] + "…"
        colour = "risk" if task.ident in risky else "now"
        begun, over = found.middle[task.ident]
        out.append(
            f'<text x="0" y="{y + 16}" style="fill:var(--ink)">'
            f'{escape(label)}</text>'
            f'<rect x="{x(starts[i]):.1f}" y="{y + 5}" rx="2" height="5" '
            f'width="{max(2, (ends[i] - starts[i]) * scale):.1f}" '
            f'fill="var(--bar)"/>'
            f'<rect x="{x(begun):.1f}" y="{y + 11}" rx="2" height="8" '
            f'width="{max(2, (over - begun) * scale):.1f}" '
            f'fill="var(--{colour})"/>'
            f'<line x1="{x(over):.1f}" x2="{x(found.late[task.ident]):.1f}" '
            f'y1="{y + 15}" y2="{y + 15}" stroke="var(--{colour})"/>')
    foot = tall * len(rows) + 20
    out.append(f'<text x="{left}" y="{foot}">{shown(first)}</text><text x="'
               f'{wide}" y="{foot}" text-anchor="end">{shown(last)}</text>')
    return "".join(out) + "</svg>"


def page(found: "Forecast", target: float, notes: Sequence[str] = (),
         ideas: Sequence["Suggestion"] = ()) -> str:
    """The forecast as one page that needs nothing from anywhere."""
    from .critpath import odds, shown
    plan, chance = found.plan, found.chance(target)
    rows = "".join(
        f"<tr><td>{escape(r.task.label)}<td>{escape(r.task.trade)}"
        f"<td class=n>{round(r.share * 100)}%<td class=n>{r.days:+.1f}</tr>"
        for r in found.risks[:8])
    tips = "".join(
        "<li>" + "; ".join(escape(m.text) for m in s.moves)
        + f". Typically <b>{s.trial.saved:.1f} days</b> earlier, and earlier "
          f"in {round(s.trial.wins * 100)}% of {s.trial.runs} trials."
        for s in ideas)
    said = "".join(f"<li>{escape(n)}" for n in notes)
    return (
        '<!DOCTYPE html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{escape(plan.name)}: when will it be finished?</title>"
        f"<style>{_STYLE}</style><main><h1>{escape(plan.name)}</h1>"
        f'<p class="soft">As of {shown(plan.now)}, {len(plan.waiting)} of '
        f'{len(plan.tasks)} tasks to go</p><section>'
        f'<div class="big">{odds(chance)}</div><p>is the chance to '
        f'finish by <b>{shown(target)}</b>.</p><div class="dates">'
        f'<span>As planned<b>{shown(found.planned)}</b></span>'
        f'<span>Even odds<b>{shown(found.by(.5))}</b></span>'
        f'<span>8 chances in 10<b>{shown(found.by(.8))}</b></span></div>'
        f'</section><section><h2>How often each date came up</h2>'
        f'{_curve(found, target)}</section><section><h2>What decides it</h2>'
        f'<table><tr><th>Task<th>Trade<th>Decides the end in<th>Days it adds'
        f'</tr>{rows}</table></section>'
        + (f'<section><h2>What could win time</h2><ul>{tips}</ul></section>'
           if tips else "")
        + f'<section><h2>The tasks to come</h2><p class="soft">Thin: as '
          f'planned. Thick: as is likely, with a line to where 8 in 10 runs '
          f'had finished it. Orange: it often decides the end.</p>'
          f'{_bars(found)}</section>'
        + (f'<section><h2>Look at these in the plan</h2><ul>{said}</ul>'
           f'</section>' if said else "")
        + f'<p class="soft" style="margin-top:18px">{escape(found.basis)}. '
          f'{len(found.ends):,} runs. Made by critpath on this computer.</p>'
          f"</main></html>")
