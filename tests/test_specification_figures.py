"""The figures in SPECIFICATION.md, checked against the ones the code reports.

SPECIFICATION.md states what this project is worth and what finished means.
It is the one document in the repository whose whole subject is the gap
between what is claimed and what is built, which makes an unchecked figure
in it the most expensive kind. Its own condition C5 says no claim about the
project goes unchecked, "including the figures in this file", so this is the
file that makes that sentence true rather than aspirational.

The patterns are deliberately the exact sentences, not loose number-hunting.
A roadmap drifts by staying plausible: 8 of 40 reads fine at 9 of 40, and
"two conditions have a measurable gap" reads fine when there are three. Both
are caught here.

Every pattern must match at least once. The project has already shipped one
regex that silently stopped matching, so a pattern that finds nothing is a
failure and not a pass.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

from atlas import catalog, systems

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "SPECIFICATION.md"


def release_runs_what_the_tree_runs(release_systems: int, release_rules: int,
                                    live: dict) -> bool:
    """C3's comparison, kept pure so it can be tested on its own.

    Every C3 check routes through this. If it were broken to say "holds"
    unconditionally, the status check would pass on a release that runs
    less than the repository, so it is held to fixtures below.
    """
    return (release_systems == live["systems_runnable"]
            and release_rules == live["rules_enforced"])


class SpecificationCase(unittest.TestCase):
    def setUp(self):
        self.text = SPEC.read_text(encoding="utf-8")
        self.numbers = systems.coverage()
        self.totals = catalog.totals()

    def claim(self, pattern: str) -> list:
        found = re.findall(pattern, self.text)
        self.assertTrue(found,
                        f"no sentence in SPECIFICATION.md matches "
                        f"{pattern!r} any more. If the wording changed, "
                        f"change this test with it - a pattern that matches "
                        f"nothing passes without checking anything.")
        return found


class TestTheVerdictsFigures(SpecificationCase):
    def test_what_the_catalogue_holds(self):
        for agents, syst, rules in self.claim(
                r"(\d+) named agents across (\d+) agent systems and\s+"
                r"(\d+) governance rules"):
            self.assertEqual(int(agents), self.totals["agents"])
            self.assertEqual(int(syst), self.totals["systems"])
            self.assertEqual(int(rules), self.totals["governance_rules"])

    def test_what_runs_and_what_is_enforced(self):
        for run, syst, enf, rules in self.claim(
                r"runs (\d+) of those (\d+) systems and enforces\s+"
                r"(\d+) of the (\d+) rules"):
            self.assertEqual(int(run), self.numbers["systems_runnable"])
            self.assertEqual(int(syst), self.numbers["systems_catalogued"])
            self.assertEqual(int(enf), self.numbers["rules_enforced"])
            self.assertEqual(int(rules), self.numbers["rules_catalogued"])

    def test_how_many_evidence_citations_there_are(self):
        """The figure the enforcement standard rests on."""
        live = sum(len(rule.evidence)
                   for system in systems.runnable()
                   for rule in system.rules if rule.implemented)
        for cited in self.claim(r"There are (\d+) such citations"):
            self.assertEqual(int(cited), live)

    def test_the_unflattering_figures(self):
        catalogued = self.numbers["systems_catalogued"]
        runnable = self.numbers["systems_runnable"]
        for short, total in self.claim(
                r"(\d+) of the (\d+)\s+catalogued systems do not run"):
            self.assertEqual(int(total), catalogued)
            self.assertEqual(int(short), catalogued - runnable)

        unenforced = (self.numbers["rules_catalogued"]
                      - self.numbers["rules_enforced"]
                      - self.numbers["rules_declared_unmet"])
        for short, total in self.claim(
                r"(\d+) of the (\d+) rules are not enforced"):
            self.assertEqual(int(total), self.numbers["rules_catalogued"])
            self.assertEqual(int(short), unenforced)

    def test_the_claimed_test_count_is_the_real_one(self):
        """Counted by unittest's own discovery, as the README's count is.

        Discovery imports the test modules and runs nothing, so this does
        not recurse. It counts itself, which is why the number is what it
        is.
        """
        import unittest as stdlib_unittest

        suite = stdlib_unittest.TestLoader().discover(
            start_dir=str(ROOT / "tests"), top_level_dir=str(ROOT))
        for claimed in self.claim(r"(\d+) tests on the orchestrator"):
            self.assertEqual(int(claimed), suite.countTestCases(),
                             "the specification's test count and the suite "
                             "disagree")

    def test_the_stage_count_matches_the_changelog(self):
        """"Sixteen development stages" is a claim about the changelog."""
        words = {"Fourteen": 14, "Fifteen": 15, "Sixteen": 16,
                 "Seventeen": 17, "Eighteen": 18, "Nineteen": 19,
                 "Twenty": 20, "Twenty-one": 21}
        # A hyphen, not anything wider: "Twenty-one" is one number word,
        # and \w+ alone read it as "one".
        claimed = self.claim(r"(\w+(?:-\w+)?) development\s+stages")[0]
        self.assertIn(claimed, words,
                      f"{claimed!r} is not a number word this test knows; "
                      f"add it rather than loosening the pattern")
        entries = re.findall(r"^## ", (ROOT / "CHANGELOG.md").read_text(
            encoding="utf-8"), flags=re.M)
        self.assertGreaterEqual(
            words[claimed], len(entries),
            "the specification claims fewer stages than the changelog "
            "records entries")


class TestTheFiveConditions(SpecificationCase):
    def test_c1_states_what_runs(self):
        for run, total in self.claim(r"\*Now: (\d+) of (\d+)\.\*"):
            self.assertEqual(int(run), self.numbers["systems_runnable"])
            self.assertEqual(int(total), self.numbers["systems_catalogued"])

    def test_c2_adjudication_adds_up(self):
        for done, total, enf, unmet in self.claim(
                r"(\d+) of (\d+) adjudicated, being\s+"
                r"(\d+) enforced and (\d+) declared unmet"):
            self.assertEqual(int(enf), self.numbers["rules_enforced"])
            self.assertEqual(int(unmet), self.numbers["rules_declared_unmet"])
            self.assertEqual(int(total), self.numbers["rules_catalogued"])
            self.assertEqual(int(done), int(enf) + int(unmet),
                             "the adjudicated total is not its own parts")

    def newest_release(self) -> tuple[str, int, int]:
        """The newest release CHANGELOG.md records, with its figures.

        ``scripts/check_published.py --install`` holds these figures to
        what the published artefact itself reports, which is the comparison
        no offline test can make. These tests hold the specification to the
        changelog, which closes the chain.
        """
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        released = re.findall(
            r"^## (\d+\.\d+\.\d+) — \d{4}-\d{2}-\d{2}\s*\n+"
            r"- systems running: (\d+) of \d+\s*\n"
            r"- governance rules enforced: (\d+) of \d+",
            changelog, flags=re.M)
        self.assertTrue(released, "no release entry found in CHANGELOG.md")
        version, syst, rules = released[0]
        return version, int(syst), int(rules)

    def c3_holds(self) -> bool:
        """C3 as defined: the newest release runs what the repository runs.

        Not "the version numbers match". The release rule in
        tests/test_release_claims.py forbids that: once a version is
        published the tree must move one ahead of it. The first wording of
        C3 asked for equal versions and so could never have held, which
        nothing noticed until a release was actually cut.
        """
        _, syst, rules = self.newest_release()
        return release_runs_what_the_tree_runs(syst, rules, self.numbers)

    def test_c3_names_this_trees_version(self):
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        version = re.search(r'version\s*=\s*"([^"]+)"', text).group(1)
        for claimed in self.claim(r"as the repository at (\d+\.\d+\.\d+)"):
            self.assertEqual(claimed, version)

    def test_c3_names_the_newest_release_the_changelog_records(self):
        newest, syst, rules = self.newest_release()
        for version, claimed_s, claimed_r in self.claim(
                r"newest published version is (\d+\.\d+\.\d+),\s+"
                r"which runs (\d+) systems\s+and\s+enforces (\d+) rules"):
            self.assertEqual(version, newest)
            self.assertEqual(int(claimed_s), syst)
            self.assertEqual(int(claimed_r), rules)

    def test_c3s_status_agrees_with_the_comparison(self):
        """The status line is a verdict, so it is checked as one.

        Adopting a ninth system makes the live figures run ahead of the
        newest release. From that commit until a release ships, C3 does
        not hold, and a status line still reading "holds" would be the
        kind of sentence that reads fine while being wrong.
        """
        status = self.claim(
            r"\*\*C3 [^*]+\*\*[^*]*?\*Now:\s+(\w+)")[0].lower()
        if self.c3_holds():
            self.assertEqual(status, "holds",
                             "the newest release runs what the repository "
                             "runs, and the specification does not say C3 "
                             "holds")
        else:
            self.assertNotEqual(status, "holds",
                                "the repository runs more than the newest "
                                "release, so C3 does not hold until a "
                                "release ships it")

    def test_the_count_of_conditions_with_a_gap(self):
        """Prose that reads fine while being wrong.

        C1 and C2 are computed from the registry and C3 from the newest
        release against the live figures. C4 and C5 are invariants this
        suite enforces elsewhere: C4 by tests/test_candidates.py, C5 by
        every figure test, this module included. When a condition opens or
        closes, this sentence is what goes stale first.
        """
        words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                 "no": 0}
        gap, hold = (w.lower() for w in self.claim(
            r"(\w+) conditions? (?:has|have) a measurable gap, and (\w+) "
            r"hold")[0])
        self.assertIn(gap, words)
        self.assertIn(hold, words)
        holds = {"C1": (self.numbers["systems_runnable"]
                        == self.numbers["systems_catalogued"]),
                 "C2": (self.numbers["rules_enforced"]
                        + self.numbers["rules_declared_unmet"]
                        == self.numbers["rules_catalogued"]),
                 "C3": self.c3_holds()}
        self.assertEqual(words[gap], sum(1 for ok in holds.values() if not ok),
                         "the sentence counts a different number of open "
                         "conditions than the code reports")
        self.assertEqual(words[gap] + words[hold], 5,
                         "the conditions do not add up to five")


class TestWhatRemains(SpecificationCase):
    def setUp(self):
        super().setUp()
        self.candidates = catalog.candidates()

    def test_the_remaining_count_and_their_rules(self):
        for count, rules in self.claim(r"\*\*(\d+) systems, (\d+) rules\.\*\*"):
            self.assertEqual(int(count), len(self.candidates))
            self.assertEqual(int(rules),
                             sum(c.rules for c in self.candidates))

    def test_the_systems_that_state_no_rules_are_named(self):
        ruleless = sorted(c.slug for c in self.candidates if not c.rules)
        words = {"Two": 2, "Three": 3, "Four": 4, "Five": 5, "Six": 6}
        claimed = self.claim(
            r"(\w+) of the \d+ state no governance rules at all:")[0]
        self.assertIn(claimed, words)
        self.assertEqual(words[claimed], len(ruleless))
        for slug in ruleless:
            self.assertIn(f"`{slug}`", self.text,
                          f"{slug} states no governance rules and the "
                          f"specification does not name it")

    def test_the_toolless_remainder(self):
        bearing = [c for c in self.candidates if c.rules]
        toolless = [c for c in bearing if not c.tools_named]
        for carry, count, rules in self.claim(
                r"Of the (\d+) that do carry rules, (\d+) name no tools, "
                r"covering (\d+) rules"):
            self.assertEqual(int(carry), len(bearing))
            self.assertEqual(int(count), len(toolless))
            self.assertEqual(int(rules), sum(c.rules for c in toolless))

    def test_the_first_pick_is_the_one_the_metric_names(self):
        first = self.candidates[0]
        for slug, rules in self.claim(
                r"first pick is `([a-z0-9-]+)`,\s*\n?carrying (\d+) rules"):
            self.assertEqual(slug, first.slug,
                             "the specification names a different first "
                             "pick than atlas catalog --next prints")
            self.assertEqual(int(rules), first.rules)

    def test_the_extrapolation_is_arithmetic_not_decoration(self):
        """Each rate re-derived, and the projection re-divided.

        An earlier version of this projection was stated as "~60 total, so
        ~60 more", which is the same number read two ways. The arithmetic
        is checked here so the next such slip fails.
        """
        got, over, per = self.claim(
            r"(\d+) systems arrived over (\d+) adoption stages, which is "
            r"([\d.]+) systems")[0]
        self.assertEqual(int(got), self.numbers["systems_runnable"])
        self.assertAlmostEqual(float(per), int(got) / int(over), places=2)

        adoptions, stages, rate = self.claim(
            r"Those (\d+) adoptions fell within (\d+) stages, which is "
            r"([\d.]+)\s*\n?adoptions per stage")[0]
        self.assertEqual(int(adoptions), int(over))
        self.assertAlmostEqual(float(rate), int(adoptions) / int(stages),
                               places=2)

        remaining, more, total = self.claim(
            r"the remaining (\d+) systems need about\s*\n?(\d+) more "
            r"adoption stages, and therefore about (\d+) more stages")[0]
        self.assertEqual(int(remaining), len(self.candidates))
        self.assertEqual(int(more),
                         round(int(remaining) / float(per)),
                         "the adoption-stage projection is not the "
                         "division it claims to be")
        self.assertEqual(int(total), round(int(more) / float(rate)),
                         "the total-stage projection is not the division "
                         "it claims to be")


class TestNothingHereHoldsVacuously(SpecificationCase):
    def test_a_release_behind_the_tree_does_not_satisfy_c3(self):
        """The case C3's status check exists for, held as fixtures.

        One system fewer, or one rule fewer, is a release that does not
        run what the repository runs. If the comparison ever stops telling
        those apart, a stale "holds" would pass the status check.
        """
        live = {"systems_runnable": 9, "rules_enforced": 80}
        self.assertTrue(release_runs_what_the_tree_runs(9, 80, live))
        self.assertFalse(release_runs_what_the_tree_runs(8, 80, live),
                         "a release running one system fewer was taken "
                         "as running what the repository runs")
        self.assertFalse(release_runs_what_the_tree_runs(9, 71, live),
                         "a release enforcing fewer rules was taken as "
                         "enforcing what the repository enforces")

    def test_claim_fails_on_a_pattern_that_matches_nothing(self):
        """The load-bearing assertion of this whole module.

        Every check here reads "if the sentence is there, it is right", and
        all of them route through claim(). If claim() ever stops asserting,
        the module passes without reading the document at all, and no other
        test here would notice. So it is tested directly.
        """
        with self.assertRaises(AssertionError):
            self.claim(r"a sentence that is certainly not in this document")

    def test_the_document_is_not_empty_of_figures(self):
        """A floor, so deleting the prose cannot pass this module.

        Every check above is "if the sentence is there, it is right".
        Together they would all pass on an empty file, which is the shape
        of hole this project has shipped before.
        """
        self.assertGreater(len(re.findall(r"\d", self.text)), 100,
                           "SPECIFICATION.md has lost its figures")
        for heading in ("## 1. The verdict", "## 2. The goal",
                        "## 3. What remains", "## 4. Staging"):
            self.assertIn(heading, self.text)
        for condition in ("**C1 ", "**C2 ", "**C3 ", "**C4 ", "**C5 "):
            self.assertIn(condition, self.text,
                          f"{condition.strip('* ')} is gone from the "
                          f"specification")


if __name__ == "__main__":
    unittest.main()
