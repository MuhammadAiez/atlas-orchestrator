"""The numbers and dates in a text, compared by value.

A model that rewrites or summarizes a text can round a figure, move a date or
invent a multiplier. ``facts`` reads the figures out of a text, in digits, in
words and in several date forms, and ``compare_facts`` says which were lost
and which were added. "$1.25 million" is ``$1,250,000``, and "3 March 2026" is
``2026-03-03``.

    from atlas.facts import compare_facts
    compare_facts("Sales rose 4% to $1,250,000.", "Sales rose 5%.")

What is said *about* a figure is not read: "rose 4%" and "fell 4%" hold the
same one. Nor is a figure that is only hinted at, as in "a quarter of".
"""

from __future__ import annotations

import re
from decimal import Decimal

__all__ = ["compare_facts", "facts", "invented_facts", "number_in_words"]

_MONTHS = {name: n for n, names in enumerate((
    "january jan", "february feb", "march mar", "april apr", "may",
    "june jun", "july jul", "august aug", "september sept sep",
    "october oct", "november nov", "december dec"), 1)
    for name in names.split()}
_MONTH = "(?P<month>" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + ")"
_DAY = r"(?P<day>\d{1,2})(?:st|nd|rd|th)?"
_DATES = [re.compile(p, re.I) for p in (
    r"(?<!\d)(?P<year>\d{4})-(?P<m>\d{2})-(?P<day>\d{2})(?!\d)",
    rf"\b{_DAY}(?: of)? {_MONTH}\.?,? (?P<year>\d{{4}})\b",
    rf"\b{_MONTH}\.? {_DAY},? (?P<year>\d{{4}})\b",
    rf"\b{_MONTH}\.?,? (?P<year>\d{{4}})\b",
    rf"\b{_DAY}(?: of)? {_MONTH}\b",
    rf"\b{_MONTH}\.? {_DAY}\b(?!\s*%)")]
_QUARTER = re.compile(r"\bQ(?P<q>[1-4])(?:\s+(?P<year>\d{4}))?\b")
_CLOCK = re.compile(r"\b(?P<h>\d{1,2})(?::(?P<min>\d{2}))?\s*(?P<half>[ap])"
                    r"\.?m\b\.?|\b(?P<h24>\d{1,2}):(?P<min24>\d{2})\b", re.I)
_SCALE = {"k": 3, "thousand": 3, "m": 6, "mn": 6, "million": 6, "b": 9,
          "bn": 9, "billion": 9, "trillion": 12, "lakh": 5, "crore": 7}
_MONEY = {"$": "USD", "usd": "USD", "dollars": "USD", "dollar": "USD",
          "€": "EUR", "eur": "EUR", "euros": "EUR", "euro": "EUR",
          "£": "GBP", "gbp": "GBP", "pounds": "GBP", "rs": "PKR",
          "pkr": "PKR", "rupees": "PKR"}
_NUMBER = re.compile(
    r"(?P<sign>[$€£]|\b(?:USD|EUR|GBP|PKR|Rs)\b\.?)?\s*"
    r"(?<![\w.])(?P<digits>\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:\s?(?P<scale>thousand|million|billion|trillion|lakh|crore|bn|mn)\b"
    r"|(?P<short>[kmb])\b)?"
    r"(?:\s?(?P<percent>%|percent\b|per cent\b)"
    r"|(?P<times>x\b|\s?times\b|-?fold\b)"
    r"|\s(?P<money>dollars?|euros?|pounds|rupees|USD|EUR|GBP|PKR)\b)?"
    r"(?:st|nd|rd|th)?", re.I)
_SMALL = {word: n for n, word in enumerate((
    "zero one two three four five six seven eight nine ten eleven twelve "
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen").split())}
_TENS = {word: n * 10 for n, word in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_BIG = {"thousand": 3, "million": 6, "billion": 9, "trillion": 12, "lakh": 5,
        "crore": 7}
_VOCABULARY = "|".join([*_SMALL, *_TENS, "hundred", "dozen", *_BIG])
#: A number in words, with whatever unit follows it.
_WORDS = re.compile(
    rf"\b(?P<phrase>(?:{_VOCABULARY})(?:(?:-|\s+|\s+and\s+)"
    rf"(?:{_VOCABULARY}))*)(?:(?P<fold>-?fold\b)|\b"
    r"(?:\s?(?P<percent>%|percent\b|per cent\b)|\s(?P<times>times)\b"
    r"|\s(?P<money>dollars?|euros?|pounds|rupees|USD|EUR|GBP|PKR)\b)?)",
    re.I)
#: Words that state a figure without a number in them.
_FACTORS = {"double": "2", "doubled": "2", "doubles": "2", "twice": "2",
            "triple": "3", "tripled": "3", "triples": "3", "thrice": "3",
            "quadrupled": "4", "half": "0.5", "halved": "0.5"}
_FACTOR = re.compile(rf"\b(?:{'|'.join(_FACTORS)})\b", re.I)


def number_in_words(phrase: str) -> list[int]:
    """The numbers a run of number words says: "one hundred and five" is one
    number, and "nine ten" is two."""
    found = []
    total = part = 0
    started = False
    for word in re.findall(r"[a-z]+", phrase.lower()):
        if word == "and":
            continue
        value = _SMALL.get(word, _TENS.get(word))
        if value is not None:
            if started and part % (100 if value >= 10 else 10):
                found.append(total + part)
                total = part = 0
            part += value
        elif word in ("hundred", "dozen"):
            part = (part or 1) * (100 if word == "hundred" else 12)
        else:
            total += (part or 1) * 10 ** _BIG[word]
            part = 0
        started = True
    return [*found, total + part]


Fact = tuple[str, ...]


def _figure(value: Decimal) -> str:
    return format(value.normalize(), "f")


def facts(text: str) -> dict[Fact, str]:
    """Every number and date in a text, by value, and as it was written.

    ``one`` alone counts only in digits: "one of them" states no number.
    Where a reading is in doubt this finds a fact too many, so that a doubtful
    rewrite is refused and not passed.
    """
    found: dict[Fact, str] = {}

    def take(match: re.Match[str], fact: Fact) -> str:
        found.setdefault(fact, " ".join(match.group().split()))
        return " \0 "

    def date(match: re.Match[str]) -> str:
        parts = match.groupdict()
        month = parts.get("m") or _MONTHS[parts["month"].lower()]
        day, year = parts.get("day"), parts.get("year")
        return take(match, ("date", str(int(year)) if year else "",
                            str(int(month)), str(int(day)) if day else ""))

    def quarter(match: re.Match[str]) -> str:
        return take(match, ("quarter", match["year"] or "", match["q"]))

    def clock(match: re.Match[str]) -> str:
        if match["half"] is None:
            hour, minute = int(match["h24"]), match["min24"]
        else:
            hour = int(match["h"]) % 12 + 12 * (match["half"].lower() == "p")
            minute = match["min"] or "00"
        return take(match, ("time", str(hour), minute))

    def number(match: re.Match[str]) -> str:
        value = Decimal(match["digits"].replace(",", ""))
        scale = match["scale"] or match["short"]
        if scale:
            value = value.scaleb(_SCALE[scale.lower()])
        money = (match["sign"] or match["money"] or "").lower().rstrip(".")
        unit = ("%" if match["percent"] else "x" if match["times"]
                else _MONEY.get(money, ""))
        return take(match, ("number", _figure(value), unit))

    def words(match: re.Match[str]) -> str:
        kind = ("x" if match["fold"] or match["times"]
                else "%" if match["percent"]
                else _MONEY.get((match["money"] or "").lower(), ""))
        if match["phrase"].lower() == "one" and not kind:
            return match.group()
        *others, last = number_in_words(match["phrase"])
        for value in others:
            take(match, ("number", str(value), ""))
        return take(match, ("number", str(last), kind))

    def factor(match: re.Match[str]) -> str:
        value = _FACTORS[match.group().lower()]
        return take(match, ("number", value, "" if value == "0.5" else "x"))

    for pattern in _DATES:
        text = pattern.sub(date, text)
    text = _QUARTER.sub(quarter, text)
    text = _CLOCK.sub(clock, text)
    text = _NUMBER.sub(number, text)
    text = _WORDS.sub(words, text)
    _FACTOR.sub(factor, text)
    return found


def compare_facts(source: str, rewrite: str) -> list[str]:
    """The numbers and dates a rewrite lost, and the ones it added."""
    before, after = facts(source), facts(rewrite)
    return ([f"it lost {before[f]!r}" for f in before if f not in after]
            + [f"it added {after[f]!r}" for f in after if f not in before])


def invented_facts(source: str, summary: str) -> list[str]:
    """The numbers and dates in a summary that its source does not give.

    A summary may leave things out, so nothing is said about what it lost,
    and "13 August" is given by a source that says "13 August 2026".
    """
    given = facts(source)
    return [words for fact, words in facts(summary).items()
            if not any(_gives(known, fact) for known in given)]


def _gives(known: Fact, fact: Fact) -> bool:
    if known == fact:
        return True
    return (known[0] == fact[0] in ("date", "quarter")
            and all(b in ("", a) for a, b in zip(known, fact)))
