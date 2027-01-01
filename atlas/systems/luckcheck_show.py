"""What luckcheck found, in words and as a picture, and made-up prices."""

from __future__ import annotations

import html
import math
import random
import textwrap
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping

from .luckcheck_prices import Prices
from .luckcheck_test import FEWEST, Fills, Result, Terms, points

VERDICTS = {
    "no": "NO. It earned less than simply holding, and its timing was no "
          "better than chance.",
    "maybe luck": "MAYBE LUCK. It earned more than holding, but timings that "
                  "know nothing do as well too often.",
    "good, but holding won": "NOT WORTH IT. Its timing was better than chance, "
                             "and simply holding still earned more.",
    "more than luck": "MORE THAN LUCK would explain, in these years. That is "
                      "no promise for the next ones.",
    "not to be believed": "NOT TO BE BELIEVED. Nobody could have traded like "
                          "this at the time. Why is said below.",
    "ask how it knew": "ASK HOW IT KNEW. It is more than luck, and most of it "
                       "is gone if each order is filled one day later.",
    "too little to say": "TOO LITTLE TO SAY. With fewer than "
                         f"{FEWEST} trades nobody can tell skill from luck."}


def fill(text: str, first: str = "", then: str | None = None) -> str:
    return textwrap.fill(text, 79, initial_indent=first, subsequent_indent=
                         first if then is None else then,
                         break_long_words=False, break_on_hyphens=False)


def _of(chance: float) -> str:
    """A chance as people say it."""
    if chance >= .995:
        return "practically all"
    if chance >= .01:
        return f"{chance * 100:.0f} in 100"
    return f"{max(1, round(chance * 1000))} in 1,000" if chance >= .001 \
        else "fewer than 1 in 1,000"


def named(given: Mapping[str, float]) -> str:
    return ", ".join(f"{k}={v:g}" for k, v in given.items())


def words(result: Result, terms: Terms) -> str:
    """The verdict first, and then what it stands on."""
    idea, hold = result.idea, result.hold
    out = [fill(VERDICTS[result.verdict]), ""]

    def row(name: str, a: str, b: str) -> str:
        return f"  {name:<24}{a:>14}{b:>14}"
    out += [row("", "the idea", "holding"),
            row(f"{terms.money:,.0f} became", f"{idea.end:,.0f}",
                f"{hold.end:,.0f}"),
            row("a year", f"{idea.yearly:+.1%}", f"{hold.yearly:+.1%}"),
            row("worst fall", f"{-idea.fall:.0%}", f"{-hold.fall:.0%}"),
            row("time in the market", f"{result.inside:.0%}", "100%"), ""]
    count = len(result.trades)
    out.append(fill(
        f"{count:,} trade{'' if count == 1 else 's'} from {idea.days[0]} to "
        f"{idea.days[-1]}. Each buying and each selling cost "
        f"{terms.fee:.2%}, and " + (
            "counts at the close of its day." if result.listed else
            "was filled at the close of the day after.")))
    if count:
        text = (f"Luck: the same trades on other days, which know nothing, did "
                f"as well in {_of(result.alone)} cases.")
        if result.tried > 1:
            text += (f" {result.tried:,} ideas were tried. The best of as many "
                     f"that know nothing does as well in "
                     f"{_of(result.chance)}.")
        out.append(fill(text))
    one, two = result.halves
    out.append(fill(
        f"First half of the time: times {one[0]:.2f}, holding {one[1]:.2f}. "
        f"Second half: times {two[0]:.2f}, holding {two[1]:.2f}."))
    if result.variants:
        out += ["", "  the variants              became    trades"]
        out += [f"  {named(v.given):<22}{v.end:>10,.0f}{v.trades:>10,}"
                for v in result.variants[:5]]
        if len(result.variants) > 5:
            out.append(f"  and {len(result.variants) - 5} more, down to "
                       f"{result.variants[-1].end:,.0f}")
    if late := result.later:
        won = late.after[0] > late.after[1]
        out += ["", fill(
            f"Whoever had chosen the best one on {late.since} would have taken "
            f"{named(late.given)}. Until then it made times "
            f"{late.before[0]:.2f}, holding {late.before[1]:.2f}. After that "
            f"times {late.after[0]:.2f}, holding {late.after[1]:.2f}"
            + (", so it stayed ahead." if won else ".")
            + f" It was number {late.place} of {late.of} by then.")]
    for note in result.notes:
        out += ["", fill(f"Look at the prices: {note}.")]
    return "\n".join(out)


def about_fills(result: Result, fills: Fills, terms: Terms) -> str:
    """What the prices of somebody's trades say."""
    out = []
    if fills.outside:
        first = fills.outside[0]
        count = len(fills.outside)
        out.append(fill(
            f"IMPOSSIBLE PRICES. {count} trade"
            f"{' was' if count == 1 else 's were'} at a price that there was "
            f"not on that day, first on {first.day} at {first.price:,.2f}. "
            "Whoever wrote this list did not trade it, or the prices are of "
            "something else."))
    if fills.too_good:
        out.append(fill(
            f"TOO GOOD. On average it bought near the lowest and sold near the "
            f"highest price of the day: at {fills.place:.0%} of the way from "
            "the best price to the worst. Nobody knows these before the day "
            "is over."))
    if abs(fills.within - 1) > .02:
        out.append(fill(
            f"The prices within the day changed the result by times "
            f"{fills.within:.2f}. In the table, each trade counts at the close "
            "of its day."))
    if fills.hurried(terms.money, result.idea.end):
        out.append(fill(
            f"HURRY, OR A VIEW OF THE FUTURE. If each order is filled one day "
            f"later, {result.idea.end:,.0f} becomes {fills.a_day_later:,.0f}. "
            "A list that lives from the very day is often one that was made "
            "knowing how that day ends."))
    return "\n\n".join(out)


def as_data(result: Result, terms: Terms) -> dict[str, Any]:
    """For a program."""
    def path(one: Any) -> dict[str, float]:
        return {"became": round(one.end, 2), "a_year": round(one.yearly, 4),
                "worst_fall": round(one.fall, 4)}
    data: dict[str, Any] = {
        "verdict": result.verdict, "meaning": VERDICTS[result.verdict],
        "from": str(result.idea.days[0]), "to": str(result.idea.days[-1]),
        "began_with": terms.money, "fee": terms.fee,
        "idea": path(result.idea), "holding": path(result.hold),
        "trades": len(result.trades),
        "time_in_market": round(result.inside, 4),
        "chance_of_luck": round(result.chance, 4),
        "ideas_tried": result.tried, "about_the_prices": result.notes}
    if result.later:
        late = result.later
        data["variants"] = [
            {**v.given, "became": round(v.end, 2)} for v in result.variants]
        data["chosen_in_the_first_two_thirds"] = {
            **late.given, "since": str(late.since),
            "afterwards": round(late.after[0], 3),
            "holding_afterwards": round(late.after[1], 3)}
    return data


# ---------------------------------------------------------------------------
# The picture
# ---------------------------------------------------------------------------

INK, IDEA, CLOUD = "#141a3c", "#c0142c", "#c9cfe2"


def drawing(result: Result, title: str = "", wide: int = 640,
            high: int = 360) -> str:
    """How the money went, with a cloud in which nine of ten timings are that
    know nothing. The scale is one of ratios: twice as much is as high
    everywhere."""
    left, top, right, foot = 58, 18, 12, 30
    at = points(len(result.idea.money) - 1)
    lines = [[one.money[t] for t in at] for one in (result.idea, result.hold)]
    every = [v for row in [*lines, *result.band] for v in row]
    low, most = math.log(min(every)), math.log(max(every))
    span = max(most - low, .1)
    low, span = low - span * .04, span * 1.08

    def x(n: int) -> float:
        return left + (wide - left - right) * at[n] / at[-1]

    def y(value: float) -> float:
        return top + (high - top - foot) * (1 - (math.log(value) - low) / span)

    def line(row: list[float]) -> str:
        return " ".join(f"{x(n):.1f},{y(v):.1f}" for n, v in enumerate(row))
    parts = []
    for value in _steps(math.exp(low), math.exp(low + span)):
        parts.append(
            f'<path d="M{left} {y(value):.1f}H{wide - right}" stroke="{INK}" '
            f'stroke-opacity=".13"/><text x="{left - 7}" y="{y(value) + 4:.1f}"'
            f' text-anchor="end">{_short(value)}</text>')
    if result.band:
        above = line([b for _, b in result.band])
        below = " ".join(reversed(line([a for a, _ in result.band]).split()))
        parts.append(f'<polygon points="{above} {below}" fill="{CLOUD}" '
                     'fill-opacity=".75"/>')
    days = result.idea.days
    years = range(days[0].year + 1, days[-1].year + 1)
    every_ = max(1, math.ceil(len(years) / (wide // 90)))
    for year in years:
        if (year - years[0]) % every_ == 0:
            t = next(n for n, d in enumerate(days) if d.year >= year)
            spot = left + (wide - left - right) * t / (len(days) - 1)
            parts.append(f'<text x="{spot:.1f}" y="{high - 9}" '
                         f'text-anchor="middle">{year}</text>')
    parts.append(f'<polyline points="{line(lines[1])}" fill="none" '
                 f'stroke="{INK}" stroke-width="1.8"/>')
    parts.append(f'<polyline points="{line(lines[0])}" fill="none" '
                 f'stroke="{IDEA}" stroke-width="2.6"/>')
    said = title or f"The idea: {result.verdict}"
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {wide} {high}" '
        f'role="img" aria-label="{html.escape(said)}. The idea ends at '
        f'{result.idea.end:,.0f}, holding at {result.hold.end:,.0f}">\n'
        + "\n".join(parts) + "\n</svg>")


def page(result: Result) -> str:
    """The drawing as a file of its own."""
    head, _, rest = drawing(result).partition(">")
    head = head.replace('viewBox="0 0 640 360"',
                        'viewBox="0 0 640 392" width="640" height="392"')
    return (
        f"{head}>\n"
        "<style>text{font:12px system-ui,-apple-system,'Segoe UI',sans-serif;"
        f"fill:{INK}}}</style>\n"
        '<rect width="640" height="392" fill="#fbfbf7"/>'
        + rest.replace("</svg>", (
            f'<path d="M58 376h22" stroke="{IDEA}" stroke-width="2.6"/>'
            '<text x="86" y="380">the idea</text>'
            f'<path d="M158 376h22" stroke="{INK}" stroke-width="1.8"/>'
            '<text x="186" y="380">holding</text>'
            f'<rect x="254" y="370" width="22" height="12" fill="{CLOUD}"/>'
            '<text x="282" y="380">nine of ten timings that know nothing'
            "</text></svg>\n")))


def _steps(low: float, high: float) -> list[float]:
    """Round amounts for the lines, about four of them."""
    found = [m * 10 ** e for e in range(-3, 16) for m in (1, 2, 5)
             if low <= m * 10 ** e <= high]
    if len(found) < 2:
        step = 10 ** math.floor(math.log10(high - low))
        found = [step * n for n in range(math.ceil(low / step),
                                         int(high / step) + 1)]
    while len(found) > 6:
        found = found[::2]
    return found


def _short(value: float) -> str:
    for size, letter in ((1e9, "bn"), (1e6, "m"), (1e3, "k")):
        if value >= size:
            return f"{value / size:g}{letter}"
    return f"{value:g}"


# ---------------------------------------------------------------------------
# Something to try it on
# ---------------------------------------------------------------------------

def made_up(seed: int, years: int = 12, rise: float = .07, wild: float = .012,
            knows: float = 0.0) -> Prices:
    """Prices that nobody ever paid, with calm and stormy times. ``knows`` is
    how much more a day brings while the price is above its 50-day mean."""
    luck = random.Random(seed)
    day, days, close = date(2014, 1, 2), [], []
    price, storm = 100.0, 1.0
    row: list[float] = []
    above = [False, False]
    while day < date(2014 + years, 1, 1):
        if day.weekday() < 5:
            days.append(day)
            close.append(round(price, 2))
            row.append(price)
            above.append(len(row) >= 50 and price > sum(row[-50:]) / 50)
            storm = max(.5, min(3.0, storm * math.exp(luck.gauss(0, .06))
                                * (.99 if storm > 1 else 1.01)))
            price *= math.exp(rise / 252 + luck.gauss(0, wild * storm)
                              + (knows if above[-2] else 0))
        day += timedelta(days=1)
    return Prices(days, close)


#: The made-up files, by name: the seed, and what the trend knows there.
SAMPLES = {"harbour.csv": (8, 0.0), "tides.csv": (23, .0016)}


def sample_prices(name: str) -> Prices:
    seed, knows = SAMPLES[name]
    return made_up(seed, rise=-.2 if knows else .07, knows=knows)


def write_sample(to: Path) -> None:
    """Two files of made-up prices, and a list of trades that is too good."""
    to.mkdir(parents=True, exist_ok=True)
    for name, (seed, _) in SAMPLES.items():
        prices = sample_prices(name)
        luck = random.Random(seed)
        lines = ["Date,Low,High,Close"]
        orders = ["Date,Side,Price"]
        inside = False
        for n, (day, close) in enumerate(zip(prices.days, prices.close)):
            low = close * (1 - abs(luck.gauss(0, .009)))
            high = close * (1 + abs(luck.gauss(0, .009)))
            lines.append(f"{day},{low:.2f},{high:.2f},{close:.2f}")
            # The guru buys at the low of a day that ends well.
            if n and n + 1 < len(prices):
                next_ = prices.close[n + 1] / close
                if not inside and next_ > 1.012:
                    orders.append(f"{day},buy,{low + (high - low) * .1:.2f}")
                    inside = True
                elif inside and next_ < .99:
                    orders.append(f"{day},sell,{high - (high - low) * .1:.2f}")
                    inside = False
        (to / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
        if name == "harbour.csv":
            (to / "guru.csv").write_text("\n".join(orders) + "\n",
                                         encoding="utf-8")
