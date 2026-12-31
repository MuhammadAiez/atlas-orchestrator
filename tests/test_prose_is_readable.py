"""The documents a newcomer reads have to be readable, not only true.

Every other check over this project's prose asks whether it is *correct*:
the figures match the code, the fraction words match the real share, the
error messages name APIs that exist. None of them asks whether anybody
could read it. So the README grew a single sentence of 694 words, and the
stage process fed it - each stage appended its own clause, separated by a
comma, because that is where the previous stage's clause was. Fifty-seven
commas and no full stop.

It stated 58 true things. That is the point: the project's honesty
machinery was working perfectly on that paragraph and the paragraph was
still the worst thing here, because a reader meets it and leaves. Truth
nobody reads is not a product.

The bound is measured rather than chosen. Across this repository's README
and CONTRIBUTING and the catalogue's two documents there were 366 prose
sentences; exactly one ran past 80 words, and the longest anybody wrote
deliberately was 74. So 80 sits above every real sentence in the project
and catches only the outlier - and when it does catch one, the fix is to
break it up, never to raise the bound.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: Above the longest sentence anybody wrote on purpose (74 words), below
#: the one that prompted this module (694). Raising it is not the remedy.
LONGEST_SENTENCE = 80

#: Verbatim from the README's 694-word sentence, as it stood before it was
#: broken up. A length check that is only ever run against prose it passes
#: proves nothing, so the thing it exists to catch is kept here.
THE_WALL = (
    "901 tests covering policy ordering, the approval gate, risk and "
    "approval as separate axes, fail-closed behaviour, path containment "
    "and traversal, audit persistence, run-trail retrieval, memory tiers, "
    "bus routing, retries and the refusal to retry what cannot succeed, "
    "bounded exponential backoff, fallbacks and the refusal to let one "
    "paper over a refusal, circuit breaking, budgets, scoped "
    "verification, capability scoping, self-healing with deep-copied "
    "checkpoints, the credential scanner on both halves of its job, the "
    "LLM planner over a real HTTP endpoint (including a replay of a "
    "recorded live reply), tool introspection, declared argument and "
    "return types, all"
)

DOCUMENTS = ("CHANGELOG.md", "CONTRIBUTING.md", "README.md",
             "RELEASING.md", "SPECIFICATION.md", "docs/agentgate.md",
             "docs/critpath.md", "docs/sqlguard.md",
             "docs/wellcheck.md", "docs/recollect.md",
             "docs/jobcheck.md", "docs/orchestra.md", "docs/luckcheck.md")


def _strip_code(markdown: str) -> str:
    """The document without its fenced code blocks."""
    return re.sub(r"```.*?```", "", markdown, flags=re.S)


def sentences(markdown: str) -> list[str]:
    """The prose sentences of a markdown document.

    Fenced code, tables, headings, list items and badge lines are not
    prose and are left out; a code sample is not improved by being short.
    """
    without_code = _strip_code(markdown)
    found = []
    for paragraph in without_code.split("\n\n"):
        one_line = " ".join(paragraph.split())
        if not one_line or one_line.startswith(
                ("#", "|", "[!", "-", "*", ">", "1.")):
            continue
        found.extend(part for part in
                     re.split(r"(?<=[.!?])\s+(?=[A-Z`\"'(])", one_line)
                     if part.strip())
    return found


def too_long(markdown: str) -> list[tuple[int, str]]:
    return [(len(s.split()), s) for s in sentences(markdown)
            if len(s.split()) > LONGEST_SENTENCE]


class TestTheProseCanBeRead(unittest.TestCase):
    def test_no_sentence_runs_past_the_bound(self):
        for name in DOCUMENTS:
            text = (ROOT / name).read_text(encoding="utf-8")
            for words, sentence in too_long(text):
                with self.subTest(name, words=words):
                    self.fail(
                        f"{name} has a {words}-word sentence, over the "
                        f"{LONGEST_SENTENCE}-word bound. Break it up; do "
                        f"not raise the bound.\n  {sentence[:300]}")

    def test_the_extractor_actually_finds_the_prose(self):
        """Otherwise the check above passes by finding nothing.

        If the fenced-code strip or the sentence split breaks, every
        document reads as having no prose and the bound holds vacuously.

        The floors are measured, and they are deliberately loose, because a
        document's ratio of prose to headings and bullets varies a long way:
        the sentences found hold 66% of the README's prose words, 83% of
        CHANGELOG's and 32% of SPECIFICATION's, which is mostly labelled
        bullets. A floor tight enough to pin one of them fails another for
        the wrong reason. Each of these is a floor a broken extractor
        cannot clear, not a description of a healthy one.
        """
        longest_anywhere = 0
        for name in DOCUMENTS:
            with self.subTest(name):
                text = (ROOT / name).read_text(encoding="utf-8")
                found = sentences(text)
                self.assertGreater(len(found), 10,
                                   f"only {len(found)} sentences found in "
                                   f"{name}; the extractor is broken")
                prose = len(_strip_code(text).split())
                in_sentences = sum(len(s.split()) for s in found)
                self.assertGreater(
                    in_sentences, 0.25 * prose,
                    f"the sentences found in {name} hold "
                    f"{in_sentences} of its {prose} prose words, so the "
                    f"split is dropping most of the document")
                longest_anywhere = max(longest_anywhere,
                                       max(len(s.split()) for s in found))
        self.assertGreater(longest_anywhere, 60,
                           "no long sentence was found in any document, so "
                           "the split is probably cutting mid-sentence")


class TestTheRuleCoversEveryDocument(unittest.TestCase):
    """A bound that applies to a list someone has to remember to extend.

    Stage 15 of this project was spent on the same shape of defect: a
    definition three surfaces taught and only one was held to. A readability
    rule covering two of five documents is that defect waiting to happen, so
    the list is checked against the directory rather than maintained by
    hand.
    """

    def test_every_markdown_file_at_the_root_is_bounded(self):
        present = sorted(
            path.relative_to(ROOT).as_posix() for folder in (ROOT, ROOT / "docs")
            for path in folder.glob("*.md"))
        self.assertEqual(sorted(DOCUMENTS), present,
                         "a markdown document at the repository root is not "
                         "in DOCUMENTS, so nothing bounds its sentences. "
                         "Add it, and if it cannot meet the bound say so "
                         "here rather than leaving it out silently.")


class TestNothingWouldHavePassedThis(unittest.TestCase):
    """The bound, run against the sentence it was written for."""

    def test_the_wall_fails_the_bound(self):
        words = len(THE_WALL.split())
        self.assertGreater(words, LONGEST_SENTENCE)
        flagged = too_long(f"Some lead-in paragraph.\n\n{THE_WALL}")
        self.assertEqual(len(flagged), 1, flagged)
        self.assertEqual(flagged[0][0], words)

    def test_the_wall_is_the_real_text(self):
        """It is an excerpt of the README's own sentence, not a stand-in.

        Kept verbatim: it opens with the phrase the figures test reads and
        ends mid-clause, which is what 95 words of a 694-word sentence
        looks like.
        """
        self.assertTrue(THE_WALL.startswith("901 tests covering policy "
                                            "ordering, the approval gate"))
        self.assertTrue(THE_WALL.endswith("all"))
        self.assertEqual(THE_WALL.count("."), 0, "it had no full stop")
        self.assertGreater(THE_WALL.count(","), 20)

    def test_a_long_code_block_is_not_flagged(self):
        """Prose only - the bound is about reading, not about line count."""
        document = ("A short lead.\n\n```python\n"
                    + "x = " + " + ".join(["1"] * 200) + "\n```\n")
        self.assertEqual(too_long(document), [])

    def test_the_bound_is_not_so_loose_it_permits_the_wall_doubled(self):
        """A guard on the constant itself, if someone is tempted."""
        self.assertLess(LONGEST_SENTENCE, 95)
