"""Test helpers.

Temp directories live inside the repo rather than the system temp folder: the
sandbox used to develop this permits writes under the workspace and denies
deletes elsewhere, which would show up as teardown errors unrelated to the code.
"""
from __future__ import annotations

import shutil
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

BASE = Path(__file__).resolve().parent.parent / ".testtmp"

_ONES = ("zero one two three four five six seven eight nine ten eleven "
         "twelve thirteen fourteen fifteen sixteen seventeen eighteen "
         "nineteen").split()
_TENS = {2: "twenty", 3: "thirty", 4: "forty", 5: "fifty", 6: "sixty",
         7: "seventy", 8: "eighty", 9: "ninety"}


def number_word(n: int, capital: bool = False) -> str:
    """21 -> "twenty-one", or "Twenty-one" with ``capital``.

    Six tests here, and the catalogue's verifier, each kept their own table
    of number words, and each table stopped at the largest count seen so
    far. So every adoption that grew a count failed somewhere for want of a
    word rather than for a wrong figure, and Stage 21 patched one table by
    hand with "Twenty-one". This covers every count the project can reach.
    """
    if not 0 <= n < 100:
        raise ValueError(f"{n} is outside 0-99")
    word = (_ONES[n] if n < 20 else
            _TENS[n // 10] + ("" if n % 10 == 0 else "-" + _ONES[n % 10]))
    return word.capitalize() if capital else word


#: Every number word from "zero" to "ninety-nine", lower case.
NUMBER_WORDS = {number_word(n): n for n in range(100)}


def word_number(text: str) -> int:
    """"Twenty-one" -> 21, in any case, and "109" is itself. A KeyError names
    a non-number."""
    if text.isdigit():
        return int(text)
    return NUMBER_WORDS[text.lower()]


@contextmanager
def temp_workspace() -> Iterator[Path]:
    BASE.mkdir(parents=True, exist_ok=True)
    path = BASE / uuid.uuid4().hex[:10]
    path.mkdir(parents=True, exist_ok=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)
