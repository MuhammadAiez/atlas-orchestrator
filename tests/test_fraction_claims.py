"""Every fraction this project states in words must be true of the figure.

The coverage tripwire that used to live in ``test_systems`` was a fraction
defending a fraction: it failed when enforcement crossed a set share of the
catalogue, and the sentence it protected ("four fifths of the catalogued
governance is unenforced") was itself a figure that expired on every
adoption. The seventh system broke both in one commit.

The digits in the prose have been checked against ``coverage()`` since
Stage 8, because a README that said 29 in one line and 19 two lines below is
how this started. Words were not checked, and words go stale the same way:
"four fifths", "a fifth", "most", "five of the forty". This module checks
them, which is the only guard here that cannot be satisfied by editing a
constant - the prose has to become true instead.

A hedge decides the comparison rather than defeating it. "Just under four
fifths" is an inequality and is checked as one; "about a fifth" is checked
within a tolerance; a bare "four fifths" has to be close.
"""
from __future__ import annotations

import pathlib
import re
import unittest

from atlas import systems

ROOT = pathlib.Path(__file__).resolve().parent.parent

#: Fraction words this project has actually used, and their values.
WORDS = {
    "nine tenths": 0.9,
    "four fifths": 0.8,
    "three quarters": 0.75,
    "two thirds": 2 / 3,
    "three fifths": 0.6,
    "a half": 0.5,
    "two fifths": 0.4,
    "a third": 1 / 3,
    "a quarter": 0.25,
    "a fifth": 0.2,
    "a tenth": 0.1,
}

#: The hedge in front of a fraction, and what it asserts about the share.
#: ``None`` means no hedge: the figure has to be close.
UNDER = ("just under", "under", "nearly", "almost", "fewer than", "less than")
OVER = ("just over", "over", "more than", "past", "beyond", "above")
ABOUT = ("about", "around", "roughly", "approximately", "some")

#: How far a bare or hedged-as-approximate fraction may sit from the truth.
#: A twentieth of the catalogue: close enough that the word is fair, far
#: enough that "a fifth" need not be recalculated at 53 rules exactly.
TOLERANCE = 0.05

SOURCES = {
    "README.md": (ROOT / "README.md").read_text(encoding="utf-8"),
    "CONTRIBUTING.md": (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8"),
    "atlas.systems docstring": systems.__doc__ or "",
}


def shares() -> dict[str, float]:
    numbers = systems.coverage()
    enforced = numbers["rules_enforced"] / numbers["rules_catalogued"]
    return {"enforced": enforced, "unenforced": 1.0 - enforced}


#: Two things that look like a fraction and are not. "Crossed a third
#: time" is an ordinal. A fraction word inside quotation marks is being
#: named rather than claimed - this module's own documentation says that
#: "a fifth" and "four fifths" have to be true, which is a sentence about
#: the words. Both of these were false positives on the prose as written,
#: found the same way the "N of the forty" over-reach was: by running the
#: check against the text it would actually see.
ORDINAL = re.compile(r"^\s+times?\b", re.I)


def claims(text: str):
    """Every fraction word in the text, with its hedge and its sentence."""
    flat = re.sub(r"\s+", " ", text)
    for word, value in WORDS.items():
        for match in re.finditer(
                rf"((?:\w+\s+){{0,3}})\b{re.escape(word)}\b", flat):
            after = flat[match.end():match.end() + 10]
            if ORDINAL.match(after):
                continue
            quoted_before = flat[max(0, match.end() - len(word) - 1)
                                 :match.end() - len(word)]
            if quoted_before == '"' and after.startswith('"'):
                continue
            before = match.group(1).lower()
            hedge = None
            for group, name in ((UNDER, "under"), (OVER, "over"),
                                (ABOUT, "about")):
                if any(before.rstrip().endswith(h) for h in group):
                    hedge = name
                    break
            start = max(0, match.start() - 160)
            yield word, value, hedge, flat[start:match.end() + 160]


class TestEveryFractionClaimIsTrue(unittest.TestCase):
    """What replaced the tripwire. Reads the prose, not a constant."""

    #: A fraction in a sentence about something other than coverage - a
    #: retry budget, a share of the archive - is not this test's business.
    ABOUT_COVERAGE = re.compile(
        r"governance|enforced|unenforced|catalogu|rules|coverage", re.I)

    def test_the_fraction_words_match_the_real_share(self):
        checked = 0
        truth = shares()
        for where, text in SOURCES.items():
            for word, value, hedge, context in claims(text):
                if not self.ABOUT_COVERAGE.search(context):
                    continue
                checked += 1
                # Which share the sentence is about. "unenforced", "not
                # enforced" and "is not" all point at the large number.
                about_unenforced = re.search(
                    r"unenforced|not enforced|is not enforced", context, re.I)
                share = truth["unenforced" if about_unenforced else "enforced"]
                label = "unenforced" if about_unenforced else "enforced"
                with self.subTest(f"{where}: {hedge or ''} {word} ({label})"):
                    if hedge == "under":
                        self.assertLess(
                            share, value,
                            f"{where} says {hedge} {word} of the catalogue is "
                            f"{label}; the real share is {share:.3f}")
                    elif hedge == "over":
                        self.assertGreater(
                            share, value,
                            f"{where} says {hedge} {word} of the catalogue is "
                            f"{label}; the real share is {share:.3f}")
                    else:
                        self.assertAlmostEqual(
                            share, value, delta=TOLERANCE,
                            msg=f"{where} says {word} of the catalogue is "
                                f"{label}; the real share is {share:.3f}. "
                                f"Hedge it ('just under', 'over') or use the "
                                f"right word")
        self.assertGreater(
            checked, 0,
            "no fraction claim was found in any source, so this test proved "
            "nothing. Either the prose stopped using them - delete this - or "
            "the patterns stopped matching, which is the failure this whole "
            "module exists to prevent")

    def test_most_is_only_claimed_while_it_is_true(self):
        """"Most" is the word the project fell back on. It is checkable."""
        truth = shares()
        found = 0
        for where, text in SOURCES.items():
            flat = re.sub(r"\s+", " ", text)
            for match in re.finditer(
                    r"most of (?:the |it )?[^.]{0,80}", flat, re.I):
                context = match.group(0)
                if not self.ABOUT_COVERAGE.search(context):
                    continue
                found += 1
                with self.subTest(f"{where}: {context[:60]}"):
                    about_unenforced = re.search(
                        r"unenforced|not enforced", context, re.I)
                    share = truth[
                        "unenforced" if about_unenforced else "enforced"]
                    self.assertGreater(
                        share, 0.5,
                        f"{where} claims most, at a real share of "
                        f"{share:.3f}")
        self.assertGreater(found, 0, "the 'most' claim is gone from the "
                                     "prose; if that was deliberate, delete "
                                     "this test with it")

    def test_the_word_count_of_running_systems_is_current(self):
        """"Five of the forty" outlived five systems.

        It said five while six ran, two stages after the sixth was
        adopted, because every check on that figure was looking for
        digits. The number of running systems is spelled out in three
        places in the prose and this is the one that reads it back.
        """
        from tests.helpers import number_word
        # Longest first, so "twenty-one" is tried before "twenty".
        names = sorted((number_word(n) for n in range(1, 41)),
                       key=len, reverse=True)
        running = len(systems.runnable())
        expected = number_word(running)
        found = 0
        for where, text in SOURCES.items():
            flat = re.sub(r"\s+", " ", text).lower()
            # Narrow on purpose. "Four of the forty catalogued systems
            # name an agent 'orchestrator'" and "five of the forty
            # catalogued designs state the same rule" are counts of
            # something else entirely, and an earlier version of this
            # pattern failed on both. What is matched is a phrase that can
            # only mean "systems with code behind them".
            for match in re.finditer(
                    rf"\b({'|'.join(names)})\b(?= of the forty have had "
                    rf"that work done| of these run| systems run\b| of the "
                    rf"forty run\b)", flat):
                found += 1
                with self.subTest(f"{where}: {match.group(0)}"):
                    self.assertEqual(
                        match.group(1), expected,
                        f"{where} spells the running-system count as "
                        f"{match.group(1)!r}; {running} run")
        self.assertGreater(
            found, 0,
            "no spelled-out count of running systems was found; the pattern "
            "has stopped matching, which is how 'five of the forty' survived")


if __name__ == "__main__":
    unittest.main()
