"""The numbers in the README, checked against the ones the code reports.

The README printed two different coverage figures in one section: the pasted
output of ``atlas systems`` said 29 rules enforced, and the prose two lines
under it said 19. Both had been true. Adopting the fifth system took
enforcement from 19 to 29 and the sentence was not updated with the block
above it.

A project whose whole claim is "rules designed versus rules enforced, so it
cannot drift" cannot carry a stale count of them in its own README. So every
governance figure in the README is read back out and compared with
``systems.coverage()``.

Each pattern must match at least once. A regex that silently stops matching
proves nothing, and a check that cannot fail is worse than no check: that is
how the 19 survived a suite that was otherwise watching this closely.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

from atlas import systems

from .helpers import number_word

README = Path(__file__).resolve().parent.parent / "README.md"


class TestTheHeadlineFigures(unittest.TestCase):
    def setUp(self):
        self.text = README.read_text(encoding="utf-8")
        self.numbers = systems.coverage()

    def claim(self, pattern: str) -> list[tuple[str, ...]]:
        found = re.findall(pattern, self.text)
        self.assertTrue(found,
                        f"no sentence in the README matches {pattern!r} any "
                        f"more. If the wording changed, change this test "
                        f"with it - a pattern that matches nothing passes "
                        f"without checking anything.")
        return found

    def test_how_many_systems_run(self):
        for runnable, catalogued in self.claim(
                r"(\d+) of (\d+) catalogued systems run"):
            self.assertEqual(int(runnable), self.numbers["systems_runnable"])
            self.assertEqual(int(catalogued),
                             self.numbers["systems_catalogued"])

    def test_the_sentences_about_what_is_left(self):
        """Nobody read these back. One still said nine systems ran when
        twelve did, and invited a twelfth when it had been running."""
        running = self.numbers["systems_runnable"]
        left = self.numbers["systems_catalogued"] - running
        for total, count in self.claim(
                r"(\d+) of the 40 catalogued systems run\. (\[SPEC)"):
            self.assertEqual(int(total), running)
            self.assertTrue(count)
        for count in self.claim(r"ranks the (\d+) that do not run"):
            self.assertEqual(int(count), left)
        odd = {"twenty": "twentieth", "one": "first", "two": "second",
               "three": "third", "five": "fifth", "eight": "eighth",
               "nine": "ninth"}
        for word in self.claim(r"want to add the ([\w-]+) system,"):
            tens, dash, last = number_word(running + 1).rpartition("-")
            self.assertEqual(word, tens + dash + odd.get(last, last + "th"))

    def test_how_many_rules_are_enforced(self):
        for enforced, catalogued in self.claim(
                r"(\d+) of (\d+) catalogued governance rules are enforced"):
            self.assertEqual(int(enforced), self.numbers["rules_enforced"])
            self.assertEqual(int(catalogued),
                             self.numbers["rules_catalogued"])

    def test_how_many_rules_are_declared_unmet(self):
        for unmet in self.claim(
                r"\((\d+) stated by a running system's design and declared "
                r"unmet\)"):
            self.assertEqual(int(unmet), self.numbers["rules_declared_unmet"])

    def test_the_prose_agrees_with_the_output_above_it(self):
        """The sentence that was wrong. It is prose, so nothing regenerates
        it; it has to be checked."""
        for enforced in self.claim(r"Right now that is (\d+)"):
            self.assertEqual(int(enforced), self.numbers["rules_enforced"],
                             "the prose and the pasted output disagree, "
                             "which is how this test came to exist")

    def test_every_per_system_figure_is_right(self):
        pairs = self.claim(r"governance: (\d+)/(\d+) rules enforced")
        live = sorted((len(s.enforced), len(s.rules))
                      for s in systems.runnable())
        self.assertEqual(sorted((int(a), int(b)) for a, b in pairs), live,
                         "the per-system lines in the README do not match "
                         "what the registry reports")

    def test_the_claimed_test_count_is_the_real_one(self):
        """The README said 543 while the suite had grown to 588.

        Counted by unittest's own discovery, which is the runner the README
        documents and CI uses - asking pytest in a subprocess would have
        failed on a machine with only the standard library, which is the
        one thing this project promises you need. Discovery imports the
        test modules but runs nothing, so this does not recurse. It does
        count itself, which is why the number is what it is.
        """
        import unittest as stdlib_unittest

        suite = stdlib_unittest.TestLoader().discover(
            start_dir=str(README.parent / "tests"),
            top_level_dir=str(README.parent))
        claimed = self.claim(r"(\d+) tests covering policy ordering")
        self.assertEqual(int(claimed[0]), suite.countTestCases(),
                         "the README's test count and the suite disagree")

    def test_how_many_evidence_citations_the_readme_claims(self):
        """A second copy of a figure is a second place for it to rot.

        SPECIFICATION.md states this count and is checked for it. The
        README's own copy of it needs its own check, which is the whole
        lesson of Stage 12: every copy inside the repository agreed with
        every other copy and nothing was compared to the thing itself.
        """
        live = sum(len(rule.evidence)
                   for system in systems.runnable()
                   for rule in system.rules if rule.implemented)
        for cited in self.claim(r"all (\d+) citations behind it"):
            self.assertEqual(int(cited), live)

    def test_the_catalogue_totals_are_not_hardcoded_elsewhere(self):
        """Any other "N of 265" in the README must agree too."""
        for enforced in re.findall(
                rf"(\d+) of {self.numbers['rules_catalogued']}\b", self.text):
            self.assertEqual(int(enforced), self.numbers["rules_enforced"])


class TestTheListOfFiles(unittest.TestCase):
    """The tree near the end said "the 5 that run" and "543 tests" for twenty
    stages, and left out every module added in them. Nothing read it."""

    def setUp(self):
        self.tree = re.search(r"(?ms)^```\n(atlas/.*?)^```",
                              README.read_text(encoding="utf-8")).group(1)

    def test_it_names_every_module(self):
        root = Path(__file__).resolve().parent.parent / "atlas"
        listed = re.findall(r"(?m)^  (\w+\.py)  ", self.tree.split(
            "examples/")[0])
        real = {p.name for p in root.glob("*.py")} - {
            "__init__.py", "__main__.py", "_version.py"}
        self.assertEqual(set(listed), real)
        self.assertEqual(len(listed), len(set(listed)))

    def test_its_counts_are_current(self):
        [running] = re.findall(r"the (\d+) that run", self.tree)
        self.assertEqual(int(running), systems.coverage()["systems_runnable"])
        [tests] = re.findall(r"# (\d+) tests", self.tree)
        [claimed] = re.findall(r"\*\*(\d+) tests", README.read_text(
            encoding="utf-8"))
        self.assertEqual(tests, claimed)


if __name__ == "__main__":
    unittest.main()
