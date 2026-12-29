"""Bids, an auction, and a day's budget that lasts for the day.

What the page's one agent builds. An advertiser says what a click may cost
(CPC), what a sale may cost (CPA), or how much a coin should bring back (ROAS).
Each chance to show an advert is sold in a second-price auction. Without pacing
the budget is gone by noon, because the first hours can spend it. With it, the
spending follows how many people are awake, over all time zones, and a
multiplier on the bid goes up or down every five minutes to stay on that line.

No bid is ever raised above what the advertiser said that it is worth, and no
cap is passed: not of the account, the campaign, an audience or a place.

It imports only the standard library, so that it can run in a confined process.
"""

from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass, field

#: Steps of five minutes in a day.
STEPS = 288
#: Hours from UTC, and how many of the people live there.
ZONES = {"New York": (-5, .45), "London": (0, .3), "Karachi": (5, .25)}
AUDIENCES = ("developers", "students", "managers")
PLACES = ("feed", "search")


@dataclass
class Campaign:
    name: str
    budget: float
    goal: str                       # cpc, cpa or roas
    target: float                   # a price, a price, or a factor
    caps: dict[str, float] = field(default_factory=dict)  # part of the budget
    factor: float = .5              # on the bid, never above 1
    spent: float = 0.0
    clicks: int = 0
    sales: float = 0.0
    value: float = 0.0
    by: dict[str, float] = field(default_factory=dict)
    line: list[float] = field(default_factory=list)     # spent, step by step

    def worth(self, sale: float, worth: float) -> float:
        """What a click is worth to it, if one in ``1 / sale`` buys for
        ``worth``."""
        if self.goal == "cpc":
            return self.target
        if self.goal == "cpa":
            return self.target * sale
        return worth * sale / self.target


def awake(step: int, shift: int) -> float:
    """How many are there at that time of their day, from 0 to 1."""
    hour = (step / 12 + shift) % 24
    return .08 + .92 * max(0.0, math.sin(math.pi * (hour - 6) / 18)) ** 1.3 \
        if hour >= 6 else .08


def traffic() -> list[float]:
    """The part of a day's chances in each step, over all zones."""
    row = [sum(part * awake(s, shift) for shift, part in ZONES.values())
           for s in range(STEPS)]
    total = sum(row)
    return [r / total for r in row]


def a_day(campaigns: list[Campaign], account: float, seed: int,
          paced: bool = True, chances: int = 26_000) -> dict[str, float]:
    """Run the auctions of a day. ``account`` caps all campaigns together."""
    rng = random.Random(seed)
    share = traffic()
    plan = 0.0
    spent = 0.0
    zones = list(ZONES)
    for c in campaigns:
        c.factor = .5 if paced else 1.0
    for step in range(STEPS):
        weights = [ZONES[z][1] * awake(step, ZONES[z][0]) for z in zones]
        for _ in range(round(chances * share[step])):
            where = rng.choices(zones, weights)[0]
            who, place = rng.choice(AUDIENCES), rng.choice(PLACES)
            click = rng.uniform(.01, .05)
            sale = rng.uniform(.02, .12)
            worth = rng.uniform(20, 60)
            others = click * rng.lognormvariate(-.35, .5)
            best, offer, second = None, others, others
            for c in campaigns:
                bid = c.worth(sale, worth) * c.factor
                keys = (who, place, where)
                # a second price is never above the bid, so a cap that has
                # room for the bid cannot be passed
                if c.spent + bid > c.budget or spent + bid > account or any(
                        c.by.get(k, 0.0) + bid > c.caps[k] * c.budget
                        for k in keys if k in c.caps):
                    continue
                if bid * click > offer:
                    best, second, offer = c, offer, bid * click
                elif bid * click > second:
                    second = bid * click
            if best is None or rng.random() >= click:
                continue
            price = second / click
            best.spent += price
            spent += price
            best.clicks += 1
            for k in (who, place, where):
                best.by[k] = best.by.get(k, 0.0) + price
            # what is to be expected: a day has too few sales to count them
            best.sales += sale
            best.value += sale * worth
        plan += share[step]
        for c in campaigns:
            c.line.append(c.spent)
            if paced:
                # as much as it lags behind the line, but gently
                off = plan - c.spent / c.budget
                c.factor = min(1.0, max(.02, c.factor * math.exp(
                    max(-.25, min(.25, 6 * off)))))
    return {"spent": spent}


def off_the_line(c: Campaign) -> float:
    """The furthest that the spending was from the plan, as a part of the
    budget."""
    plan, worst = 0.0, 0.0
    for share, spent in zip(traffic(), c.line):
        plan += share
        worst = max(worst, abs(spent / c.budget - plan))
    return worst


def gone_at(c: Campaign) -> float:
    """The hour at which 97 parts in 100 were spent."""
    return next((n / 12 for n, s in enumerate(c.line)
                 if s >= .97 * c.budget), 24.0)


def campaigns() -> list[Campaign]:
    return [Campaign("clicks", 60, "cpc", 1.4, {"feed": .6}),
            Campaign("sales", 60, "cpa", 24.0, {"students": .4}),
            Campaign("return", 60, "roas", 1.7, {"New York": .7})]


def tried(seed: int = 1) -> dict[str, object]:
    """The same day with pacing and without, as numbers."""
    out: dict[str, object] = {}
    for name, paced in (("paced", True), ("plain", False)):
        row = campaigns()
        a_day(row, 170, seed, paced)
        out[name] = [{
            "name": c.name, "goal": c.goal, "target": c.target,
            "budget": c.budget, "spent": round(c.spent, 4),
            "gone_at": round(gone_at(c), 1), "off": round(off_the_line(c), 3),
            "a_click": round(c.spent / max(1, c.clicks), 3),
            "a_sale": round(c.spent / max(1e-9, c.sales), 2),
            "back": round(c.value / max(1e-9, c.spent), 2),
            "over_cap": any(c.by.get(k, 0) > part * c.budget + 1e-9
                            for k, part in c.caps.items())} for c in row]
        out[f"{name}_total"] = round(sum(c.spent for c in row), 4)
    return out


if __name__ == "__main__":
    print(json.dumps(tried()))
