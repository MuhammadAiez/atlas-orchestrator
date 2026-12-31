"""How far `luckcheck` can be trusted, on real prices.

    python scripts/measure_luckcheck.py FOLDER

FOLDER has one CSV file of daily prices for each share. The figures in the guide
come from 119 of the 503 files of https://huggingface.co/datasets/guloyy/sp500_csv
(chosen by chance: sorted by name, shuffled by random.Random(38), the first 120,
of which one has too few days). They are companies that are in the S&P 500 today,
so holding any of them did better than holding what somebody would have chosen
twenty years ago.

1. False alarms: the days of each file are shuffled. Then no rule can know
   anything, and what is called more than luck is wrong.
2. What it finds: the same, but on days when a rule is in the market the price
   goes up a little more. So there is something to know.
3. Famous rules on the prices as they were.
"""

from __future__ import annotations

import itertools
import math
import random
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from atlas.errors import AtlasError  # noqa: E402
from atlas.systems.luckcheck_prices import Prices, load  # noqa: E402
from atlas.systems.luckcheck_rules import rule  # noqa: E402
from atlas.systems.luckcheck_test import (CHANCE, FEWEST, Terms,  # noqa: E402
                                          check)

RULES = {
    "above its 200-day average": ("price > average(200)",),
    "golden cross": ("average(50) > average(200)",),
    "MACD": ("ema(12) > ema(26)",),
    "a year's momentum": ("change(252) > 0",),
    "RSI 30 and 70": ("rsi(14) < 30", "rsi(14) > 70"),
    "RSI(2) dips": ("rsi(2) < 10", "price > average(5)"),
    "turtle breakout": ("price > highest(20)", "price < lowest(10)"),
    "buy the dip": ("change(5) < -5%", "change(5) > 0"),
    "sell in May": ("month <= 4 or month >= 11",),
    "only calm days": ("volatility(20) < 1.5%",)}
GRID = {"a": [5, 10, 20, 50], "b": [60, 100, 150, 200]}
#: How much more a day brings when the rule is in the market.
EDGES = (0.0005, 0.001, 0.002)


def tested(prices: Prices, name: str):
    words = [rule(w) for w in RULES[name]]
    return check(prices, Terms(), drawn=False, **(
        {"hold": words[0]} if len(words) == 1
        else {"buy": words[0], "sell": words[1]}))


def shuffled(prices: Prices, luck: random.Random) -> Prices:
    steps = [b / a for a, b in zip(prices.close, prices.close[1:])]
    luck.shuffle(steps)
    return Prices(prices.days, list(itertools.accumulate(
        [prices.close[0], *steps], lambda a, b: a * b)))


def planted(prices: Prices, luck: random.Random, edge: float) -> Prices:
    """Shuffled days on which the 50-day trend does know something."""
    steps = [b / a for a, b in zip(prices.close, prices.close[1:])]
    luck.shuffle(steps)
    close = [prices.close[0]]
    above = [False, False]
    for step in steps:
        close.append(close[-1] * step * (1 + edge if above[-2] else 1))
        above.append(len(close) >= 50 and close[-1] > math.fsum(
            close[-50:]) / 50)
    return Prices(prices.days, close)


def one(path: str) -> Counter[tuple[str, ...]]:
    found: Counter[tuple[str, ...]] = Counter()
    try:
        prices = load(Path(path))
    except AtlasError:
        return Counter({("left out",): 1})
    if len(prices) < 1500:
        return Counter({("left out",): 1})
    found["files",] += 1
    luck = random.Random(path.rpartition("/")[2])
    for name in RULES:
        real = tested(prices, name)
        found["real", name] += 1
        found["real", name, "ahead"] += real.ahead
        found["real", name, real.verdict] += 1
        found["real", name, "calmer"] += real.idea.fall < real.hold.fall
        nothing = tested(shuffled(prices, luck), name)
        if len(nothing.trades) >= FEWEST:
            found["nothing",] += 1
            found["alarm",] += nothing.chance < CHANCE
        found["ahead",] += nothing.ahead
        found["any",] += 1
    grid = check(shuffled(prices, luck), Terms(), rule(
        "average(a) > average(b)"), vary=GRID, drawn=False)
    found["best alone",] += grid.alone < CHANCE
    found["best among",] += grid.chance < CHANCE
    grid = check(prices, Terms(), rule("average(a) > average(b)"), vary=GRID,
                 drawn=False)
    assert grid.later
    found["won before",] += grid.later.before[0] > grid.later.before[1]
    found["won after",] += grid.later.before[0] > grid.later.before[1] \
        and grid.later.after[0] > grid.later.after[1]
    for edge in EDGES:
        made = check(planted(prices, luck, edge), Terms(), rule(
            "price > average(50)"), drawn=False)
        found["planted", str(edge)] += made.chance < CHANCE
    return found


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    paths = sorted(map(str, Path(sys.argv[1]).glob("*.csv")))
    total: Counter[tuple[str, ...]] = Counter()
    with ProcessPoolExecutor() as pool:
        for found in pool.map(one, paths):
            total.update(found)
    files = total["files",]
    print(f"{files} files, {total['left out',]} left out (under 1,500 days)")
    print("\n1. Shuffled days, where no rule can know anything")
    print(f"   called more than luck: {total['alarm',]} of {total['nothing',]} "
          f"= {total['alarm',] / total['nothing',]:.1%}")
    print(f"   ahead of holding all the same: {total['ahead',]} of "
          f"{total['any',]} = {total['ahead',] / total['any',]:.1%}")
    print(f"   the best of 16 variants, if one keeps quiet about the other "
          f"15: {total['best alone',] / files:.1%}")
    print(f"   the best of 16 variants, as luckcheck does it: "
          f"{total['best among',] / files:.1%}")
    print("\n2. Shuffled days with something to know")
    for edge in EDGES:
        print(f"   {edge:.2%} more a day: found in "
              f"{total['planted', str(edge)] / files:.0%}")
    print("\n3. Famous rules on real prices")
    all_ = Counter[str]()
    for name in RULES:
        row = {k: total["real", name, k] for k in (
            "ahead", "calmer", "more than luck", "good, but holding won",
            "maybe luck", "no", "too little to say")}
        all_.update(row)
        print(f"   {name:<26} ahead of holding {row['ahead'] / files:4.0%}, "
              f"smaller worst fall {row['calmer'] / files:4.0%}, more than "
              f"luck {row['more than luck'] / files:4.0%}")
    count = files * len(RULES)
    print("   all together: " + ", ".join(
        f"{k} {v} ({v / count:.1%})" for k, v in all_.items()))
    print(f"   best of 16 averages in the first two thirds: beat holding "
          f"there in {total['won before',]} files, and afterwards in "
          f"{total['won after',]} of those")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
