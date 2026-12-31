"""Rules in words, such as ``price > average(200)``.

A rule is worked out for every day from the prices up to that day and no later
one. There is no way to say "tomorrow" in it, so a rule that is written here
cannot know the future, which is the most common fault of ideas that look
wonderful.

What there is::

    price                   the closing price of the day
    average(50)             the mean of the last 50 prices, this one included
    ema(20)                 an average in which newer prices count more
    highest(20) lowest(20)  of the 20 days before this one
    change(5)               since 5 days ago: 0.03 or 3% is three percent more
    rsi(14)                 from 0 to 100, by Wilder
    volatility(20)          the usual change of a day, over 20 days
    weekday month           1 to 7 from Monday, 1 to 12
    + - * / ( ) < > <= >= =   and or not
    crosses above, crosses below
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

from ..errors import AtlasError
from .luckcheck_prices import Prices

#: A value for each day, or None where there are not yet enough days for it.
Row = list["float | None"]
Truth = list["bool | None"]
LONGEST = 2000
_TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?|\.\d+)(%?)|([a-z_]+)|"
                    r"(<=|>=|[-+*/()<>=]))",
                    re.I)
_MEANT = {"sma": "average", "ma": "average", "mean": "average", "max":
          "highest", "min": "lowest", "close": "price", "return": "change",
          "std": "volatility"}


def average(close: Sequence[float], n: int) -> Row:
    out: Row = [None] * len(close)
    total = 0.0
    for t, price in enumerate(close):
        total += price
        if t >= n:
            total -= close[t - n]
        if t % 512 == 511:                  # let no rounding pile up
            total = math.fsum(close[max(0, t - n + 1):t + 1])
        if t >= n - 1:
            out[t] = total / n
    return out


def ema(close: Sequence[float], n: int) -> Row:
    out: Row = [None] * len(close)
    share, now = 2 / (n + 1), 0.0
    for t, price in enumerate(close):
        if t < n:
            now += price / n
        else:
            now += share * (price - now)
        if t >= n - 1:
            out[t] = now
    return out


def _extreme(close: Sequence[float], n: int, better: Callable[
        [float, float], bool]) -> Row:
    """Of the ``n`` days before each, by a queue of those that still count."""
    out: Row = [None] * len(close)
    row: list[int] = []
    first = 0
    for t in range(len(close)):
        if t >= n:
            while row[first] < t - n:
                first += 1
            out[t] = close[row[first]]
        while len(row) > first and not better(close[row[-1]], close[t]):
            row.pop()
        row.append(t)
    return out


def highest(close: Sequence[float], n: int) -> Row:
    return _extreme(close, n, lambda a, b: a > b)


def lowest(close: Sequence[float], n: int) -> Row:
    return _extreme(close, n, lambda a, b: a < b)


def change(close: Sequence[float], n: int) -> Row:
    return [None if t < n else close[t] / close[t - n] - 1
            for t in range(len(close))]


def rsi(close: Sequence[float], n: int) -> Row:
    out: Row = [None] * len(close)
    up = down = 0.0
    for t in range(1, len(close)):
        step = close[t] - close[t - 1]
        if t <= n:
            up += max(step, 0) / n
            down += max(-step, 0) / n
        else:
            up += (max(step, 0) - up) / n
            down += (max(-step, 0) - down) / n
        if t >= n:
            out[t] = 50.0 if up == down == 0 else 100 * up / (up + down)
    return out


def volatility(close: Sequence[float], n: int) -> Row:
    out: Row = [None] * len(close)
    steps = [0.0] + [b / a - 1 for a, b in zip(close, close[1:])]
    one = average(steps[1:], n)
    two = average([s * s for s in steps[1:]], n)
    for t in range(1, len(close)):
        a, b = one[t - 1], two[t - 1]
        if a is not None and b is not None:
            out[t] = math.sqrt(max(0.0, b - a * a))
    return out


FUNCTIONS: dict[str, Callable[[Sequence[float], int], Row]] = {
    "average": average, "ema": ema, "highest": highest, "lowest": lowest,
    "change": change, "rsi": rsi, "volatility": volatility}
WORDS = ("price", "weekday", "month")


@dataclass(frozen=True)
class Rule:
    """A rule that was read. ``days`` works it out for all days."""

    text: str
    tree: tuple[object, ...]

    def days(self, prices: Prices, given: Mapping[str, float] | None = None,
             ) -> Truth:
        found = _work(self.tree, prices, given or {}, {})
        return [None if v is None else bool(v) for v in found]

    def letters(self) -> set[str]:
        """What has to be given, as the ``n`` in ``average(n)``."""
        found, todo = set(), [self.tree]
        while todo:
            node = todo.pop()
            if node[0] == "given":
                found.add(str(node[1]))
            todo += [p for p in node[1:] if isinstance(p, tuple)]
        return found


class _Reader:
    def __init__(self, text: str):
        self.text, self.at = text, 0
        self.parts: list[tuple[str, str, int]] = []
        at = 0
        while text[at:].strip():
            found = _TOKEN.match(text, at)
            if not found:
                raise self.fault(at + len(text[at:]) - len(text[at:].lstrip()))
            begin = found.start() + len(found[0]) - len(found[0].lstrip())
            if found[1]:
                value = float(found[1]) / (100 if found[2] else 1)
                self.parts.append(("number", repr(value), begin))
            elif found[3]:
                word = found[3].lower()
                self.parts.append(("word", _MEANT.get(word, word), begin))
            else:
                self.parts.append(("sign", found[4], begin))
            at = found.end()
        if len(self.parts) > 200:
            raise AtlasError("this rule is too long")

    def fault(self, at: int) -> AtlasError:
        return AtlasError(f"this rule is not understood here: "
                          f"{self.text[:at]}>>>{self.text[at:at + 30]}")

    def next(self) -> tuple[str, str]:
        return self.parts[self.at][:2] if self.at < len(self.parts) \
            else ("end", "")

    def take(self, *values: str) -> str:
        """The next part if it is one of these, or nothing."""
        kind, value = self.next()
        if kind != "end" and value in values:
            self.at += 1
            return value
        return ""

    def need(self, *values: str) -> str:
        if found := self.take(*values):
            return found
        raise self.fault(self.parts[self.at][2] if self.at < len(self.parts)
                         else len(self.text))

    # -- from the loosest to the tightest --------------------------------

    def either(self) -> tuple[object, ...]:
        node = self.both()
        while self.take("or"):
            node = ("or", node, self.both())
        return node

    def both(self) -> tuple[object, ...]:
        node = self.negated()
        while self.take("and"):
            node = ("and", node, self.negated())
        return node

    def negated(self) -> tuple[object, ...]:
        if self.take("not"):
            return ("not", self.negated())
        if self.next() == ("sign", "("):    # of a truth, or of a number?
            back = self.at
            self.at += 1
            try:
                node = self.either()
                self.need(")")
                if self.next()[1] not in ("+", "-", "*", "/", "<", ">", "<=",
                                          ">=", "=", "crosses"):
                    return node
            except AtlasError:
                pass
            self.at = back
        return self.compared()

    def compared(self) -> tuple[object, ...]:
        left = self.summed()
        if self.take("crosses"):
            way = self.need("above", "below")
            return (f"crosses {way}", left, self.summed())
        sign = self.need("<", ">", "<=", ">=", "=")
        return (sign, left, self.summed())

    def summed(self) -> tuple[object, ...]:
        node = self.times()
        while sign := self.take("+", "-"):
            node = (sign, node, self.times())
        return node

    def times(self) -> tuple[object, ...]:
        node = self.value()
        while sign := self.take("*", "/"):
            node = (sign, node, self.value())
        return node

    def value(self) -> tuple[object, ...]:
        if self.take("-"):
            return ("-", ("number", 0.0), self.value())
        kind, value = self.next()
        if kind == "number":
            self.at += 1
            return ("number", float(value))
        if self.take("("):
            node = self.summed()
            self.need(")")
            return node
        if kind == "word" and value in WORDS:
            self.at += 1
            return ("word", value)
        if kind == "word" and value in FUNCTIONS:
            self.at += 1
            self.need("(")
            length = self.summed()
            self.need(")")
            return ("call", value, length)
        if kind == "word" and len(value) == 1:
            self.at += 1
            return ("given", value)
        raise self.fault(self.parts[self.at][2] if self.at < len(self.parts)
                         else len(self.text))


def rule(text: str) -> Rule:
    """Read a rule. What is not in the language is refused, with the place."""
    if len(text) > 1000:
        raise AtlasError("this rule is too long")
    reader = _Reader(text)
    try:
        tree = reader.either()
    except RecursionError:
        raise AtlasError("this rule has too many brackets") from None
    if reader.next()[0] != "end":
        raise reader.fault(reader.parts[reader.at][2])
    return Rule(text, tree)


def _constant(node: tuple[object, ...], given: Mapping[str, float]) -> float:
    kind = node[0]
    if kind == "number":
        return float(node[1])               # type: ignore[arg-type]
    if kind == "given":
        name = str(node[1])
        if name not in given:
            raise AtlasError(f"what is {name}? Say --vary {name}=10,20,50")
        return given[name]
    if kind in ("+", "-", "*", "/") and len(node) == 3:
        a, b = (_constant(p, given) for p in node[1:])  # type: ignore
        if kind == "/" and b == 0:
            raise AtlasError("a number of days is divided by zero")
        return a + b if kind == "+" else a - b if kind == "-" else \
            a * b if kind == "*" else a / b
    raise AtlasError("in the brackets there has to be a number of days")


def _work(node: tuple[object, ...], prices: Prices,
          given: Mapping[str, float], seen: dict[object, Row]) -> Row:
    """The value of a part of the rule for every day."""
    kind = node[0]
    size = len(prices)
    if kind == "number" or kind == "given":
        return [_constant(node, given)] * size
    if kind == "word":
        if node[1] == "price":
            return list(prices.close)
        return [float(d.isoweekday() if node[1] == "weekday" else d.month)
                for d in prices.days]
    if kind == "call":
        length = _constant(node[2], given)  # type: ignore[arg-type]
        if length != int(length) or not 1 <= length <= LONGEST:
            raise AtlasError(f"{node[1]}({length:g}) needs a whole number of "
                             f"days from 1 to {LONGEST}")
        key = node[1], int(length)
        if key not in seen:
            seen[key] = FUNCTIONS[str(node[1])](prices.close, int(length))
        return seen[key]
    rows = [_work(p, prices, given, seen) for p in node[1:]
            if isinstance(p, tuple)]
    if kind == "not":
        return [None if a is None else not a for a in rows[0]]
    one, two = rows
    if kind in ("crosses above", "crosses below"):
        over = kind == "crosses above"
        out: Row = [None] * size
        for t in range(1, size):
            a, b, c, d = one[t - 1], two[t - 1], one[t], two[t]
            if a is None or b is None or c is None or d is None:
                continue
            out[t] = a <= b and c > d if over else a >= b and c < d
        return out
    do = _PAIRS[str(kind)]
    if kind == "/":
        return [None if a is None or b is None or b == 0 else a / b
                for a, b in zip(one, two)]
    return [None if a is None or b is None else do(a, b)
            for a, b in zip(one, two)]


_PAIRS: dict[str, Callable[[float, float], float]] = {
    "+": lambda a, b: a + b, "-": lambda a, b: a - b,
    "*": lambda a, b: a * b, "/": lambda a, b: a / b,
    "<": lambda a, b: a < b, ">": lambda a, b: a > b,
    "=": lambda a, b: a == b,
    "<=": lambda a, b: a <= b, ">=": lambda a, b: a >= b,
    "and": lambda a, b: bool(a and b), "or": lambda a, b: bool(a or b)}
