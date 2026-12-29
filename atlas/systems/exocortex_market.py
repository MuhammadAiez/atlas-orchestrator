"""A made-up property market, what ten feeds say of it, and how likely it is
that a price goes up.

The odds come from many paths that a price could take, made of the changes that
it has shown. Such odds are too sure of themselves: a price that rose for a year
by luck looks as if it always would. ``Calibration`` puts that right with what
came of earlier odds, so that 85% is right 85 times in 100.
"""

from __future__ import annotations

import bisect
import math
import random
import struct
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

AREAS = ("Harbour", "Old Town", "Millbrook", "Northgate", "Riverside",
         "Elm Park", "Station", "Westfield")
#: Weeks that a purchase is meant to be held, and what it has to gain.
AHEAD, GAIN = 13, 0.02
WEEK = 7 * 86400


@dataclass
class Market:
    """Each area has a trend that nobody is told, and luck every week."""

    seed: int
    weeks: int = 30
    trends: dict[str, float] = field(default_factory=dict)
    prices: dict[str, list[float]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        rng = self.rng = random.Random(self.seed)
        for area in AREAS:
            self.trends[area] = rng.gauss(.001, .004)
            self.prices[area] = [rng.uniform(180, 420) * 1000]
        self.go_on(self.weeks - 1)

    def go_on(self, weeks: int) -> None:
        for _ in range(weeks):
            for area, row in self.prices.items():
                row.append(row[-1] * math.exp(
                    self.trends[area] + self.rng.gauss(0, .012)))


def paths(prices: Sequence[float], runs: int, rng: random.Random,
          ahead: int = AHEAD, trend: bool = True) -> list[float]:
    """Where the price could stand after so many weeks, as a share of what it
    is, sorted. Without ``trend`` it is as if the price had only wavered."""
    steps = [math.log(b / a) for a, b in zip(prices, prices[1:])]
    if len(steps) < 8:
        raise ValueError("eight weeks are needed to say where a price goes")
    if not trend:
        mean = sum(steps) / len(steps)
        steps = [s - mean for s in steps]
    # all draws at once, as one number of two bytes each: a million calls to
    # a generator take a slow machine minutes
    many = len(steps)
    drawn = [steps[n * many >> 16] for n in struct.unpack(
        f"<{runs * ahead}H", rng.randbytes(2 * runs * ahead))]
    return sorted(map(math.exp, map(sum, zip(*[iter(drawn)] * ahead))))


def chance(ends: Sequence[float], gain: float = GAIN) -> float:
    """The share of the paths that gain at least that much."""
    return 1 - bisect.bisect_left(ends, 1 + gain) / len(ends)


class Calibration:
    """What odds of a certain size have been worth.

    Earlier odds are put in order and joined into steps that never go down,
    each with the share that came true. The fewer cases a step has, the more
    is taken off for luck: it is worth the lower end of what they leave open
    (Wilson's interval, one deviation wide)."""

    def __init__(self, earlier: Sequence[tuple[float, bool]]):
        self.count = len(earlier)
        steps: list[list[float]] = []       # from, how many, how many true
        before = 0.0
        for odds, came in sorted(earlier):
            # a step begins half way from the case before it
            steps.append([(before + odds) / 2, 1, float(came)])
            before = odds
            while len(steps) > 1 and steps[-2][2] / steps[-2][1] \
                    >= steps[-1][2] / steps[-1][1]:
                last = steps.pop()
                steps[-1][1] += last[1]
                steps[-1][2] += last[2]
        self.steps = [(low, _at_least(true / count, count))
                      for low, count, true in steps]
        # with that, a small step may have come to lie below the one before
        best = 0.0
        for n, (low, share) in enumerate(self.steps):
            best = max(best, share)
            self.steps[n] = (low, best)

    def worth(self, odds: float) -> float:
        if self.count < 30:
            return min(odds, .5)            # too little is known to be sure
        n = bisect.bisect_right([low for low, _ in self.steps], odds)
        return self.steps[max(0, n - 1)][1]


def _at_least(share: float, count: float, width: float = 1.0) -> float:
    z = width ** 2 / count
    return (share + z / 2 - math.sqrt(z * share * (1 - share) + z * z / 4)
            ) / (1 + z)


def earlier_odds(seed: int, markets: int = 60, runs: int = 200,
                 ) -> list[tuple[float, bool]]:
    """What was forecast in other markets, and what came of it."""
    found = []
    for n in range(markets):
        market = Market(seed + n)
        rng = random.Random(f"{seed}/{n}")
        odds = {a: chance(paths(p, runs, rng))
                for a, p in market.prices.items()}
        now = {a: p[-1] for a, p in market.prices.items()}
        market.go_on(AHEAD)
        found += [(odds[a], market.prices[a][-1] >= now[a] * (1 + GAIN))
                  for a in AREAS]
    return found


def feeds(market: Market, now: float, seed: int) -> list[dict[str, Any]]:
    """What arrives on one morning, as it does: twice, late, without a time,
    and now and then wrong."""
    rng = random.Random(f"{seed}/{now}")
    rows: list[dict[str, Any]] = []
    for n, (area, prices) in enumerate(market.prices.items()):
        price = round(prices[-1] * rng.uniform(.94, 1.02), -3)
        listing = {"feed": "listings", "id": f"L{int(now) // 86400}-{n}",
                   "area": area, "at": now - rng.uniform(600, 40_000),
                   "price": price, "text":
                   f"Three rooms in {area}, {price:,.0f}"}
        rows.append(listing)
        if n % 3 == 0:                      # the same flat from another site
            rows.append({**listing, "feed": "county", "id": f"C{n}",
                         "text": f"  three rooms in {area.upper()}, "
                                 f"{price:,.0f} "})
    words = ("New ferry line stops in {0}", "Traffic in {0} up by a third",
             "Neighbours in {0} complain about noise",
             "School in {0} gets a new wing")
    for n, text in enumerate(words):
        rows.append({"feed": ("news", "traffic", "forum", "news")[n],
                     "id": f"N{int(now) // 86400}-{n}",
                     "area": rng.choice(AREAS), "at": now - 3600 * n,
                     "text": text})
        rows[-1]["text"] = text.format(rows[-1]["area"])
    rows += [
        {"feed": "listings", "id": "X1", "area": "Harbour", "at": now,
         "price": 3.0, "text": "Three rooms in Harbour, 3"},
        {"feed": "forum", "id": "X2", "area": "Atlantis", "at": now,
         "text": "Atlantis is the place to be"},
        {"feed": "news", "id": "X3", "area": "Station", "at": None,
         "text": "Station square is to be rebuilt"},
        {"feed": "rates", "id": "X4", "area": "", "at": now - 20 * 86400,
         "value": 3.4, "text": "Rates at 3.4"}]
    rng.shuffle(rows)
    return rows


def usual(market: Mapping[str, Sequence[float]]) -> dict[str, float]:
    """The price that an area has now."""
    return {area: row[-1] for area, row in market.items()}
