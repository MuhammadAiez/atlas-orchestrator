"""Would it have earned more than simply holding, and was that luck?

An idea decides at the close of a day, and its order is filled at the close of
the next. All the money goes in or comes out, each time for a fee. Holding buys
on the first day that the idea could have, and pays the same fee.

Then the question that is usually left out. An idea that is in the market for
half of the time will be ahead now and then by chance. So its trades are kept as
they are, as many and as long, and moved to other days: by one day, by two, and
so on through all the years, what falls off the end coming in at the beginning.
None of these knows anything. If many of them do as well, the idea did not show
that it knows more.

Who tries fifty ideas and shows the best has fifty chances of being lucky. For
variants of one rule the best of them is held against the best of the same
variants in each moved year. For ideas tried elsewhere their number is asked.
"""

from __future__ import annotations

import bisect
import itertools
import math
import random
from dataclasses import dataclass, field
from datetime import date
from typing import Iterable, Mapping, Sequence

from ..errors import AtlasError
from .luckcheck_prices import Prices
from .luckcheck_rules import Rule, Truth

#: Less than this is not called luck.
CHANCE = 0.05
#: With fewer trades nothing can be said.
FEWEST = 8
MOST_VARIANTS = 400
#: How many steps of work the moved trades may cost, before some are left out.
WORK = 6_000_000


@dataclass(frozen=True)
class Terms:
    """What the test assumes."""

    money: float = 10_000.0
    fee: float = 0.001
    cash: float = 0.0                       # a year, on money not invested
    tried: int = 1

    def __post_init__(self) -> None:
        if not 0 < self.money < 1e15:
            raise AtlasError("the money has to be more than nothing")
        if not 0 <= self.fee < 0.5:
            raise AtlasError("a fee is a part of the trade from 0 to 0.5: "
                             "0.001 is a tenth of a percent")
        if not -0.2 < self.cash < 1:
            raise AtlasError("the interest is a part of the money: 0.03 is "
                             "three percent a year")
        if not 1 <= self.tried <= 1_000_000:
            raise AtlasError("at least one idea was tried")


@dataclass(frozen=True)
class Trade:
    bought: date
    sold: date
    gain: float                             # after fees
    still_open: bool = False


@dataclass
class Path_:
    """How the money went, from day to day."""

    days: list[date]
    money: list[float]

    @property
    def end(self) -> float:
        return self.money[-1]

    @property
    def yearly(self) -> float:
        years = max(1, (self.days[-1] - self.days[0]).days) / 365.25
        return float((self.end / self.money[0]) ** (1 / years) - 1)

    @property
    def fall(self) -> float:
        """The worst fall from the highest point before it."""
        top, worst = 0.0, 0.0
        for value in self.money:
            top = max(top, value)
            worst = max(worst, 1 - value / top)
        return worst


@dataclass
class Result:
    idea: Path_
    hold: Path_
    trades: list[Trade]
    inside: float                           # part of the time in the market
    chance: float                           # of doing as well by luck
    alone: float                            # the same before counting tries
    tried: int
    band: list[tuple[float, float]]         # where nine of ten moved ones are
    halves: list[tuple[float, float]]       # idea and holding, twice
    notes: list[str] = field(default_factory=list)
    variants: list["Variant"] = field(default_factory=list)
    later: "Later | None" = None
    listed: bool = False                    # trades from a list, and no rule
    doubt: str = ""                         # what else a list deserves

    @property
    def few(self) -> bool:
        return len(self.trades) < FEWEST

    @property
    def ahead(self) -> bool:
        return self.idea.end > self.hold.end

    @property
    def verdict(self) -> str:
        if self.doubt:
            return self.doubt
        if self.few:
            return "too little to say"
        if self.chance >= CHANCE:
            return "maybe luck" if self.ahead else "no"
        return "more than luck" if self.ahead else "good, but holding won"


@dataclass(frozen=True)
class Variant:
    given: Mapping[str, float]
    end: float
    trades: int


@dataclass(frozen=True)
class Later:
    """The variant that was best in the first years, in the years after."""

    given: Mapping[str, float]
    since: date
    before: tuple[float, float]             # idea and holding, up to then
    after: tuple[float, float]
    place: int                              # among the variants, after
    of: int


# ---------------------------------------------------------------------------
# From a rule to days in the market
# ---------------------------------------------------------------------------

def wanted(hold: Truth | None, buy: Truth | None, sell: Truth | None,
           ) -> list[bool | None]:
    """At the close of each day: be in the market, or not? None is that the
    rule has not enough days yet."""
    if hold is not None:
        return list(hold)
    assert buy is not None and sell is not None
    out: list[bool | None] = []
    now = False
    for b, s in zip(buy, sell):
        if b is None or s is None:
            out.append(None if not out or out[-1] is None else now)
            continue
        # "buy" and "sell" on one day: whoever is in goes out
        now = not s if now else b and not s
        out.append(now)
    return out


def _first(want: Sequence[bool | None]) -> int:
    for t, value in enumerate(want):
        if value is not None:
            return t
    raise AtlasError("there are not enough days for this rule")


def _held(want: Sequence[bool | None], start: int, late: int = 1,
          ) -> list[bool]:
    """For each step from one close to the next, from ``start`` on, whether
    the money is in the market. The order is filled ``late`` closes later."""
    return [bool(want[t - late]) if t - late >= 0 else False
            for t in range(start, len(want) - 1)]


def _runs(held: Sequence[bool]) -> list[tuple[int, int]]:
    out, begin = [], -1
    for t, value in enumerate(itertools.chain(held, (False,))):
        if value and begin < 0:
            begin = t
        elif not value and begin >= 0:
            out.append((begin, t))
            begin = -1
    return out


def _walk(prices: Prices, held: Sequence[bool], start: int, terms: Terms,
          ) -> tuple[Path_, list[Trade]]:
    """The money from day to day. What is still held is sold at the end."""
    close, days = prices.close, prices.days
    rest = math.log1p(terms.cash) / prices.per_year
    out, trades = [terms.money], []
    money, inside, begin = terms.money, False, 0
    for n, now in enumerate(held):
        t = start + n
        if now and not inside:
            begin, money = t, money * (1 - terms.fee)
        elif inside and not now:
            money *= 1 - terms.fee
            trades.append(Trade(days[begin], days[t], close[t] / close[begin]
                                * (1 - terms.fee) ** 2 - 1))
        inside = now
        money *= close[t + 1] / close[t] if now else math.exp(rest)
        out.append(money)
    if inside:
        t = start + len(held)
        out[-1] *= 1 - terms.fee
        trades.append(Trade(days[begin], days[t], close[t] / close[begin]
                            * (1 - terms.fee) ** 2 - 1, True))
    return Path_(days[start:start + len(held) + 1], out), trades


# ---------------------------------------------------------------------------
# Luck
# ---------------------------------------------------------------------------

def _shifts(size: int, cost: int) -> list[int]:
    """All the ways to move the trades, or as many as there is time for."""
    most = max(500, WORK // max(1, cost))
    if size - 1 <= most:
        return list(range(1, size))
    return sorted(random.Random(size).sample(range(1, size), most))


def _moved(total: Sequence[float], runs: Sequence[tuple[int, int]],
           shift: int) -> float:
    """What the trades would have brought ``shift`` days later. ``total`` is
    the sum of all steps before each day, over the years twice."""
    return math.fsum(total[b + shift] - total[a + shift] for a, b in runs)


def _twice(steps: Sequence[float]) -> list[float]:
    out = [0.0]
    for step in itertools.chain(steps, steps):
        out.append(out[-1] + step)
    return out


def luck(steps: Sequence[float], sets: Sequence[Sequence[bool]], chosen: int,
         ) -> float:
    """How often trades that know nothing do as well as those chosen, if the
    best of as many variants is taken there as well."""
    total = _twice(steps)
    runs = [_runs(h) for h in sets]
    if not runs[chosen]:
        return 1.0
    shifts = _shifts(len(steps), sum(map(len, runs)))
    best = [-math.inf] * len(shifts)
    mine = 0.0
    for n, row in enumerate(runs):
        if not row:
            continue
        found = [_moved(total, row, s) for s in shifts]
        now = _moved(total, row, 0)
        if len(runs) == 1:
            # moving them back to where they are is one of the ways, too
            return (1 + sum(f >= now - 1e-12 for f in found)) / (
                1 + len(found))
        mean = math.fsum(found) / len(found)
        wide = math.sqrt(math.fsum((f - mean) ** 2 for f in found)
                         / len(found)) or 1e-12
        best = [max(b, (f - mean) / wide) for b, f in zip(best, found)]
        if n == chosen:
            mine = (now - mean) / wide
    return (1 + sum(b >= mine - 1e-9 for b in best)) / (1 + len(best))


def _band(steps: Sequence[float], held: Sequence[bool], terms: Terms,
          rest: float, points: Sequence[int],
          ) -> list[tuple[float, float]]:
    """Between which amounts nine of ten moved ones are, at some days."""
    size = len(steps)
    ways = random.Random(1).sample(range(1, size), min(200, size - 1))
    rows: list[list[float]] = [[] for _ in points]
    for way in ways:
        money, at = math.log(terms.money), 0
        for t in range(size):
            if at < len(points) and points[at] == t:
                rows[at].append(money)
                at += 1
            before = held[(t - 1 - way) % size] if t else False
            now = held[(t - way) % size]
            money += (steps[t] if now else rest) + (
                math.log1p(-terms.fee) if now != before else 0.0)
        while at < len(points):
            rows[at].append(money)
            at += 1
    out = []
    for row in rows:
        row.sort()
        out.append((math.exp(row[len(row) // 20]),
                    math.exp(row[len(row) - 1 - len(row) // 20])))
    return out


def points(size: int, most: int = 120) -> list[int]:
    """Some days of the path, evenly spread, the last one included."""
    count = min(most, size + 1)
    return sorted({round(n * size / (count - 1)) for n in range(count)})


# ---------------------------------------------------------------------------
# The whole test
# ---------------------------------------------------------------------------

def combinations(vary: Mapping[str, Sequence[float]],
                 ) -> list[dict[str, float]]:
    count = math.prod(len(v) for v in vary.values()) if vary else 1
    if count > MOST_VARIANTS:
        raise AtlasError(f"these are {count:,} variants, and at most "
                         f"{MOST_VARIANTS} are tried")
    return [dict(zip(vary, row)) for row in itertools.product(*vary.values())]


def check(prices: Prices, terms: Terms, hold: Rule | None = None,
          buy: Rule | None = None, sell: Rule | None = None,
          vary: Mapping[str, Sequence[float]] | None = None,
          drawn: bool = True) -> Result:
    """Test a rule: hold while it is true, or buy on one and sell on another."""
    if (hold is None) == (buy is None and sell is None) or (
            hold is None and (buy is None or sell is None)):
        raise AtlasError("say either --hold, or both --buy and --sell")
    letters = set().union(*(r.letters() for r in (hold, buy, sell) if r))
    if extra := set(vary or {}) - letters:
        raise AtlasError(f"{', '.join(sorted(extra))} is not in the rule")
    ways = combinations(vary or {})

    def days(rule: Rule | None, given: Mapping[str, float]) -> Truth | None:
        return rule.days(prices, given) if rule else None
    wants = [wanted(days(hold, g), days(buy, g), days(sell, g)) for g in ways]
    # all of them from the day on which the slowest can begin
    start = max(map(_first, wants)) + 1
    return judge(prices, terms, [_held(w, start) for w in wants], start, ways,
                 drawn)


def judge(prices: Prices, terms: Terms, sets: Sequence[Sequence[bool]],
          start: int, ways: Sequence[Mapping[str, float]] = ({},),
          drawn: bool = True) -> Result:
    size = len(prices) - 1 - start
    if size < 30:
        raise AtlasError(f"only {max(0, size)} days are left after the rule "
                         "has the prices that it needs")
    steps = [math.log(b / a) for a, b in zip(prices.close[start:],
                                             prices.close[start + 1:])]
    walks = [_walk(prices, h, start, terms) for h in sets]
    chosen = max(range(len(sets)), key=lambda n: walks[n][0].end)
    idea, trades = walks[chosen]
    hold = _walk(prices, [True] * size, start, terms)[0]
    alone = luck(steps, [sets[chosen]], 0)
    among = alone if len(sets) == 1 else max(alone, luck(steps, sets, chosen))
    chance = 1 - (1 - among) ** terms.tried
    rest = math.log1p(terms.cash) / prices.per_year
    middle = size // 2
    halves = [(idea.money[b] / idea.money[a], hold.money[b] / hold.money[a])
              for a, b in ((0, middle), (middle, size))]
    result = Result(
        idea, hold, trades, sum(sets[chosen]) / size, chance, alone,
        terms.tried * len(sets),
        _band(steps, sets[chosen], terms, rest, points(size))
        if drawn else [], halves,
        list(prices.notes))
    if len(sets) > 1:
        result.variants = sorted(
            (Variant(w, p.end, len(t)) for w, (p, t) in zip(ways, walks)),
            key=lambda v: -v.end)
        result.later = _later(prices, terms, sets, start, ways)
    return result


def _later(prices: Prices, terms: Terms, sets: Sequence[Sequence[bool]],
           start: int, ways: Sequence[Mapping[str, float]]) -> Later:
    """Choose in the first two thirds of the years, and look at the rest."""
    size = len(sets[0])
    cut = size * 2 // 3

    def part(held: Sequence[bool], a: int, b: int) -> float:
        few = Prices(prices.days[:start + b + 1], prices.close[:start + b + 1])
        return _walk(few, held[a:b], start + a, terms)[0].end / terms.money
    first = [part(h, 0, cut) for h in sets]
    after = [part(h, cut, size) for h in sets]
    best = max(range(len(sets)), key=first.__getitem__)
    whole = [True] * size
    return Later(ways[best], prices.days[start + cut],
                 (first[best], part(whole, 0, cut)),
                 (after[best], part(whole, cut, size)),
                 1 + sum(a > after[best] for a in after), len(sets))


# ---------------------------------------------------------------------------
# Trades that another program or person made
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Order:
    day: date
    buy: bool
    price: float | None = None


@dataclass
class Fills:
    """What the prices of the trades say about whoever wrote them."""

    known: int = 0                          # with a price and a day's range
    outside: list[Order] = field(default_factory=list)
    place: float = 0.5                      # 0 is always the best of the day
    within: float = 1.0                     # what the prices added in all
    a_day_later: float = 0.0                # the end, if filled a close later

    @property
    def too_good(self) -> bool:
        """Near the best price of the day, trade after trade."""
        return self.known >= FEWEST and self.place < .15

    def hurried(self, begin: float, end: float) -> bool:
        """Whether most of the gain is gone a day later."""
        return end > begin and self.a_day_later < (begin + end) / 2


def replay(prices: Prices, orders: Iterable[Order], terms: Terms,
           ) -> tuple[Result, Fills]:
    """Test trades from a list instead of a rule."""
    rows = sorted(orders, key=lambda o: o.day)
    at = {d: n for n, d in enumerate(prices.days)}
    row: list[tuple[int, Order]] = []
    for order in rows:
        if order.day not in at:
            # a holiday, or a file with other days: the next one with a price
            n = bisect.bisect_left(prices.days, order.day)
            if n == len(prices.days) or (prices.days[n] - order.day).days > 7:
                raise AtlasError(f"there is no price near {order.day}, when "
                                 "something was traded")
        else:
            n = at[order.day]
        if row and row[-1][1].buy == order.buy:
            raise AtlasError(
                f"on {order.day} it {'buys' if order.buy else 'sells'} twice "
                "in a row. Only all or nothing can be tested here")
        row.append((n, order))
    if not row or not row[0][1].buy:
        raise AtlasError("the first trade has to be a buy: selling what one "
                         "does not have is not tested here")
    start = row[0][0]
    held = [False] * (len(prices) - 1 - start)
    for (a, _), (b, _) in zip(row[::2], [*row[1::2], (len(prices) - 1, rows[
            -1])]):
        held[a - start:b - start] = [True] * (b - a)
    result = judge(prices, terms, [held], start)
    fills = Fills()
    places = []
    for n, order in row:
        if order.price is None:
            continue
        # Bought below the close, or sold above it, is a gain on the day.
        part = prices.close[n] / order.price
        fills.within *= part if order.buy else 1 / part
        if prices.low and prices.high:
            low, high = prices.low[n], prices.high[n]
            fills.known += 1
            if not low * .9999 <= order.price <= high * 1.0001:
                fills.outside.append(order)
            elif high > low:
                spot = (order.price - low) / (high - low)
                places.append(spot if order.buy else 1 - spot)
    if places:
        fills.place = math.fsum(places) / len(places)
    late = [False] + held[:-1]
    fills.a_day_later = _walk(prices, late, start, terms)[0].end
    result.listed = True
    if fills.outside or fills.too_good:
        result.doubt = "not to be believed"
    elif result.verdict == "more than luck" and fills.hurried(
            terms.money, result.idea.end):
        result.doubt = "ask how it knew"
    return result, fills
