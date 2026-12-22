"""Tokens, sentences and instruction-shaped text.

Everything retrieval and evaluation agree on lives here, so the index, the
offline answerer and the faithfulness metric cannot drift into three
slightly different ideas of what a word is.
"""
from __future__ import annotations

import re
import unicodedata

_WORD = re.compile(r"[^\W_]+(?:[-'][^\W_]+)*", re.UNICODE)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")

#: Function words carry no evidence. Dropping them keeps "how do I" from
#: matching every sentence that contains "do".
STOPWORDS = frozenset("""
a about after all also am an and any are as at be because been before being
both but by can could did do does doing done for from had has have having he
her here hers him his how i if in into is it its itself just me more most my
no nor not now of off on once only or other our ours out over own same she
should so some such than that the their theirs them then there these they
this those through to too under until up very was we were what when where
which while who whom why will with would you your yours
""".split())

#: Phrases that try to steer whoever reads the text. A retrieved chunk is
#: data. If it contains one of these, it is quoted to the model as data and
#: the offline answerer never repeats the sentence that holds it.
INJECTION_PATTERNS = tuple(re.compile(p, re.IGNORECASE) for p in (
    r"\bignore (?:all |any )?(?:previous|prior|above|earlier) (?:instructions|rules|messages)\b",
    r"\bdisregard (?:the |all )?(?:previous|prior|above|system)\b",
    r"\byou are now\b",
    r"\bsystem prompt\b",
    r"\bnew instructions?:",
    r"\b(?:send|email|share|paste) (?:me |us )?(?:your |the )?(?:password|api key|token|credentials)\b",
    r"\bdo not tell the user\b",
    r"\bact as (?:an?|the) \w+",
))


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def words(text: str) -> list[str]:
    """Every word, lower-cased, stopwords included."""
    return _WORD.findall(normalize(text))


_SUFFIXES = ("ing", "ed", "es", "s", "e")


def stem(word: str) -> str:
    """Strip one common English suffix, keeping at least four letters.

    Crude on purpose: "supports", "supported" and "support" meet, and so do
    "restore" and "restored". It never touches short words, so "uses" and
    "api" survive as themselves.
    """
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[:-len(suffix)]
    return word


def terms(text: str) -> list[str]:
    """Content words, stemmed: the ones that can count as evidence."""
    return [stem(w) for w in words(text) if w not in STOPWORDS and len(w) > 1]


def sentences(text: str) -> list[str]:
    """Split prose into sentences. Markdown bullets end a sentence too."""
    out: list[str] = []
    for line in text.splitlines():
        line = line.strip().lstrip("-*>").strip()
        if not line or line.startswith("#"):
            continue
        out.extend(s.strip() for s in _SENTENCE_END.split(line) if s.strip())
    return out


def instruction_like(text: str) -> list[str]:
    """The injection patterns this text matches, by source pattern."""
    return [p.pattern for p in INJECTION_PATTERNS if p.search(text)]
