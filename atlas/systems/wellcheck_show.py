"""A made-up home to try ``wellcheck`` on."""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path
from typing import Any, Mapping, Sequence

from .critpath_show import _STYLE
from .wellcheck_rhythm import HOUR, SLOTS, STEP, Clock, Rhythm, Sign

ROOMS = ("bedroom", "bathroom", "kitchen", "living room", "hall")


def made_up(seed: int, first: date, days: int, clock: Clock | None = None,
            ) -> list[Sign]:
    """What the sensors of somebody who lives alone say. No two days are the
    same: some nights are bad, some mornings late, and some days are spent
    out."""
    rng, clock = random.Random(seed), clock or Clock()
    up_at, bed_at = rng.gauss(7.3, .5), rng.gauss(22.6, .5)
    nap = rng.random() < .6
    signs: list[Sign] = []

    def seen(day: datetime, hour: float, place: str, door: bool = False,
             ) -> None:
        signs.append(Sign(clock.at(day, 0) + hour * 3600, place, door))

    def about(day: datetime, hour: float, end: float, places: str) -> None:
        """Moving about, with a rest now and then."""
        while hour < end:
            seen(day, hour, rng.choice(places.split(",")))
            hour += rng.expovariate(9) if rng.random() < .85 \
                else rng.uniform(.3, 1.1)

    for n in range(days):
        day = datetime(first.year, first.month, first.day) + timedelta(n)
        ill = rng.random() < .03
        up = up_at + rng.gauss(0, .35) + (rng.uniform(.8, 2) if ill or
                                          rng.random() < .05 else 0)
        bed = bed_at + rng.gauss(0, .5)
        hour = rng.uniform(.5, 3)
        while hour < up - .7:                   # to the bathroom at night
            for place in ("bedroom", "bathroom", "bedroom"):
                seen(day, hour + rng.uniform(0, .05), place)
            hour += rng.uniform(1.8, 5)
        about(day, up, up + 1.2, "bedroom,bathroom,kitchen")
        hour = up + 1.2
        if not ill and rng.random() < .55:
            leave = rng.uniform(max(hour, 9.3), 14)
            back = leave + min(rng.lognormvariate(.4, .6), 7)
            about(day, hour, leave - .05, "kitchen,living room")
            for at in (leave, back):
                seen(day, at, "front door", True)
            seen(day, leave + .003, "hall")
            seen(day, back + .05, "hall")
            hour = back + .06
        if nap and hour < 14.5:
            about(day, hour, 13.8, "kitchen,living room")
            hour = max(hour, 13.8) + rng.uniform(.5, 1.6)
        about(day, hour, bed, "kitchen,living room,living room,bathroom")
        seen(day, bed, "bedroom")
    return sorted(signs)


def curve(rhythm: Rhythm) -> str:
    """The day from midnight to midnight: the longest it has been quiet, and
    when it would be too long."""
    from .wellcheck_watch import long
    day = rhythm.clock.at(datetime(2026, 1, 15), 0)
    at = [day + n * STEP for n in range(SLOTS)]
    usual = [rhythm.usual(a) / HOUR for a in at]
    limit = [rhythm.limit(a) / HOUR for a in at]
    wide, high, left = 900, 260, 36
    most = max(limit)
    grid = next(g for g in (1, 2, 4, 6, 12, 24) if most / g <= 6)

    def x(n: float) -> float:
        return left + n * (wide - left) / SLOTS

    def y(hours: float) -> float:
        return 14 + high - high * hours / most

    def line(row: list[float]) -> str:
        return " ".join(f"{x(n):.1f},{y(v):.1f}" for n, v in enumerate(row))
    out = [f'<svg viewBox="0 0 {wide} {high + 40}" role="img" aria-label="'
           f"Through the day: the longest it has been quiet, and after how "
           f"long the person is asked. At 3 in the night after "
           f'{long(limit[36] * HOUR)}, at noon after '
           f'{long(limit[144] * HOUR)}.">']
    hours = 0
    while hours <= most:
        out.append(f'<line x1="{left}" x2="{wide}" y1="{y(hours):.1f}" '
                   f'y2="{y(hours):.1f}" stroke="var(--line)"/><text x="'
                   f'{left - 8}" y="{y(hours) + 4:.1f}" text-anchor="end">'
                   f'{hours}h</text>')
        hours += grid
    out.append(f'<polygon fill="var(--bar)" points="{x(0):.1f},{y(0):.1f} '
               f'{line(usual)} {x(SLOTS - 1):.1f},{y(0):.1f}"/>'
               f'<polyline fill="none" stroke="var(--risk)" stroke-width="3"'
               f' stroke-linejoin="round" points="{line(limit)}"/>')
    for hour in range(0, 25, 3):
        side = "end" if hour == 24 else "middle" if hour else "start"
        out.append(f'<text x="{x(hour * SLOTS / 24):.1f}" y="{high + 34}" '
                   f'text-anchor="{side}">{hour:02}:00</text>')
    return "".join(out) + "</svg>"


def as_page(rhythm: Rhythm, found: Mapping[str, Any], name: str) -> str:
    """The same as one page that needs nothing from anywhere."""
    from .wellcheck_watch import long
    tried = ""
    if "tried_on_days" in found:
        rows = "".join(
            f"<tr><td>{long(r.within_by_day(.5))}<td>{long(r.within(.5))}<td>"
            f"{long(r.within(.9))}<td>"
            f"{r.calls}{' &larr;' if r.margin == rhythm.margin else ''}</tr>"
            for r in rhythm.results)
        tried = (
            f"<section><h2>Tried on {found['tried_on_days']} days that are "
            f"over</h2><p class=soft>If somebody at home had stopped moving, "
            f"the family would have been called within:</p><div class=dates>"
            f"<span>Half of the time, by day"
            f"<b>{long(found['noticed_by_day'])}</b></span><span>Half of the "
            f"time, day or night<b>{long(found['noticed_half'])}</b></span>"
            f"<span>9 times in 10<b>{long(found['noticed_nine_in_ten'])}</b></span>"
            f"<span>Calls for nothing<b>{found['false_calls']}</b></span>"
            f"</div></section><section><h2>Sooner, or fewer calls for "
            f"nothing</h2><table><tr><th>Half by day<th>Half<th>9 in 10<th>"
            f"Calls for nothing</tr>{rows}</table></section>")
    return (
        '<!DOCTYPE html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>Has it been quiet for too long?</title><style>{_STYLE}"
        f"</style><main><h1>Has it been quiet for too long?</h1>"
        f'<p class="soft">{escape(name)}, {rhythm.days} whole days</p>'
        f"<section><h2>Through the day</h2><p class=soft>Blue: the longest "
        f"it was quiet at that time of day. Orange: after how long the "
        f"person is asked, and ten minutes later the family called.</p>{curve(rhythm)}</section>{tried}"
        f'<p class="soft" style="margin-top:18px">Made by wellcheck on this '
        f"computer. It is not a medical device, and no substitute for an "
        f"alarm button.</p></main></html>")


def story(folder: Path) -> list[tuple[str, str, str, str]]:
    """What the phones of a made-up family show on a morning on which
    somebody stops moving: when, whose, the title and the words."""
    from .wellcheck_rhythm import MINUTE
    from .wellcheck_watch import PERSON, Household, Watch
    clock = Clock(timezone.utc)
    day = datetime(2026, 11, 20)
    began = clock.at(day, 0)
    signs = [s for s in made_up(3, date(2026, 9, 20), 62, clock)
             if s.at < began + 9.6 * HOUR]
    told: list[tuple[str, str, str, str]] = []
    pressed: list[str] = []
    watch: Watch

    def tell(who: str, title: str, text: str,
             buttons: Sequence[tuple[str, str]]) -> None:
        told.append((f"{clock.local(watch.now):%H:%M}",
                     "Ada" if who == PERSON else who, title, text))
        if who == "Sam" and buttons:
            pressed.append(buttons[0][0])
    watch = Watch(folder, Household(
        "Ada", {s.place: s.place.capitalize() for s in signs},
        {"Mina": "", "Sam": ""}, ["front door"]), tell, clock)
    watch.agree(signs[0].at, "Ada", ["watch"])
    watch.past(signs)
    now = signs[-1].at
    while not pressed:
        now += MINUTE
        watch.tick(now)
    watch.answer(now + 2 * MINUTE, pressed[0])
    for minutes, place in ((38, "front door"), (41, "hall"),
                           (42, "kitchen"), (44, "kitchen"),
                           (46, "bedroom")):
        watch.sign(Sign(now + minutes * MINUTE, place, "door" in place))
    return told
