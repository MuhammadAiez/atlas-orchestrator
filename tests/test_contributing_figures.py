"""The figures in CONTRIBUTING.md, checked against the ones the code reports.

This file was the stalest prose in the repository, and the worst place for
it to be. It said "Four systems run. Thirty-six do not" nine lines above a
command annotated "the 5 that run", while six ran; it pointed a new
contributor at the AURGUS control plane as the most recent adoption, two
adoptions late; it described a line-count range that the newest system had
already exceeded; and it told them to expect the coverage tripwire at 15%
when the constant had been raised to 20% - and raising it is no longer the
right answer.

Every other place this project writes a figure by hand is now read back:
the README since 0.5.1, ``atlas.systems``' module docstring since 0.6.0,
and the catalogue repository's README in its own verifier. This is the
document that invites other people in, so it gets the same treatment.

Each pattern must match at least once. A regex that silently stops matching
passes without checking anything, which is how the README's stale 19
survived a suite that was otherwise watching it closely.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

from atlas import catalog, systems

DOC = Path(__file__).resolve().parent.parent / "CONTRIBUTING.md"

WORDS = {4: "Four", 5: "Five", 6: "Six", 7: "Seven", 8: "Eight", 9: "Nine",
         10: "Ten", 30: "Thirty", 31: "Thirty-one", 32: "Thirty-two",
         33: "Thirty-three", 34: "Thirty-four", 35: "Thirty-five",
         36: "Thirty-six"}


class TestTheFiguresItQuotes(unittest.TestCase):
    def setUp(self):
        self.text = DOC.read_text(encoding="utf-8")
        # Prose gets rewrapped. A pattern that pins a line break breaks with
        # it and then reports "no sentence matches" about a document that
        # still says the thing, which is a false alarm in a suite whose
        # whole point is that an alarm means something.
        self.flat = re.sub(r"\s+", " ", self.text)
        self.numbers = systems.coverage()

    def claim(self, pattern: str) -> list:
        found = re.findall(pattern, self.flat)
        self.assertTrue(found,
                        f"no sentence in CONTRIBUTING.md matches {pattern!r} "
                        f"any more. If the wording changed, change this test "
                        f"with it - a pattern that matches nothing passes "
                        f"without checking anything.")
        return found

    def test_how_many_systems_run_in_words(self):
        for running, not_running in self.claim(
                r"(\w+) systems run\. (\S+) do not\."):
            self.assertEqual(running, WORDS[self.numbers["systems_runnable"]])
            self.assertEqual(
                not_running,
                WORDS[self.numbers["systems_catalogued"]
                      - self.numbers["systems_runnable"]])

    def test_the_annotated_command_agrees_with_that(self):
        """The two disagreed, nine lines apart, for two adoptions."""
        for running in self.claim(r"atlas systems\s+# the (\d+) that run"):
            self.assertEqual(int(running), self.numbers["systems_runnable"],
                             "the command's annotation and the sentence "
                             "above it disagree, which is how this test "
                             "came to exist")

    def test_the_catalogue_totals(self):
        for catalogued, rules in self.claim(
                r"holds (\d+) agent systems and (\d+) governance rules"):
            self.assertEqual(int(catalogued),
                             self.numbers["systems_catalogued"])
            self.assertEqual(int(rules), self.numbers["rules_catalogued"])

    def test_how_many_pages_name_tools(self):
        with_tools = [s for s in catalog.systems() if s.tools_specified]
        for count in self.claim(r"--with-tools\s+# the (\d+) with named tools"):
            self.assertEqual(int(count), len(with_tools))

    def test_the_implementation_size_range(self):
        import pathlib
        lines = sorted(
            len((pathlib.Path(__file__).resolve().parent.parent / "atlas"
                 / "systems" / f"{s.module.rsplit('.', 1)[1]}.py")
                .read_text(encoding="utf-8").splitlines())
            for s in systems.runnable())
        for low, high in self.claim(
                r"implementations run from ([\d,]+) to ([\d,]+) lines"):
            self.assertEqual(int(low.replace(",", "")), lines[0])
            self.assertEqual(int(high.replace(",", "")), lines[-1])

    def test_the_median_scaffold_size(self):
        import statistics
        median = int(statistics.median(
            len(s.scaffold().splitlines()) for s in catalog.systems()))
        for claimed in self.claim(r"scaffold that is (\d+) lines for the"):
            self.assertEqual(int(claimed), median)

    def test_the_worked_example_describes_a_real_system(self):
        """It pointed at AURGUS for two adoptions after AURGUS stopped being
        the most recent one.

        Which adoption is newest is not a fact the code holds - inferring
        it from file size or mtime would be a proxy dressed as a
        measurement, and this project has no business doing that in its own
        test suite. So the human sentence "the most recent" is left to a
        human, and everything numeric in it is checked: that the system
        named exists, and that its rule count, module size and test size
        are what the paragraph says.
        """
        import pathlib
        root = pathlib.Path(__file__).resolve().parent.parent
        counts = {"twenty": 20, "sixteen": 16, "thirteen": 13,
                  "twelve": 12, "eight": 8, "five": 5, "four": 4}
        # The article moved - "the most recent, the Omni Agent Harness"
        # became "the most recent, AEGIS" - so the pattern takes it or
        # leaves it. Everything else is unchanged, including the counts
        # being spelled out, which is why "no tool stubs" still matches
        # the \w+ the sentence always had there.
        for name, scaffold_lines, rules, lines, test_lines in self.claim(
                r"the most recent, (?:the )?([^,]+), the scaffold was (\d+) "
                r"lines: it placed (\w+) governance rules verbatim, \w+ "
                r"tool stubs and \w+ capability mappings?\. The module came "
                r"to ([\d,]+) lines, with ([\d,]+) more in its tests"):
            slug = next((s.slug for s in systems.runnable()
                         if systems.get(s.slug).catalogued.name == name), None)
            self.assertIsNotNone(
                slug, f"CONTRIBUTING.md works through {name!r}, which is "
                      f"not a system that runs")
            system = systems.get(slug)
            self.assertEqual(len(system.rules), counts[rules])
            # The scaffold's size is a figure the generator can be asked
            # for, so it is asked rather than trusted.
            generated = system.catalogued.scaffold()
            self.assertEqual(len(generated.splitlines()),
                             int(scaffold_lines),
                             "the scaffold size in CONTRIBUTING.md is not "
                             "what the generator emits")
            module = (root / "atlas" / "systems"
                      / f"{system.module.rsplit('.', 1)[1]}.py")
            self.assertEqual(len(module.read_text(encoding="utf-8")
                                 .splitlines()),
                             int(lines.replace(",", "")))
            tests = root / "tests" / f"test_{module.stem}.py"
            self.assertTrue(tests.exists(), f"{tests.name} is gone")
            self.assertEqual(len(tests.read_text(encoding="utf-8")
                                 .splitlines()),
                             int(test_lines.replace(",", "")))

    def test_the_retired_tripwire_is_really_gone(self):
        """The file says there is no constant to raise. There must not be.

        This replaced a test that read ``COVERAGE_TRIPWIRE`` out of
        ``test_systems.py`` and checked the percentage and the headroom in
        the prose against it. The constant was retired when the seventh
        system crossed it, so the prose now makes a different claim - that
        the threshold is gone and the figure-equality tests do its job -
        and this checks that claim instead. A paragraph announcing the
        removal of something still present would be worse than the drift
        it replaced.
        """
        import re as _re
        source = (Path(__file__).resolve().parent
                  / "test_systems.py").read_text(encoding="utf-8")
        self.assertNotIn(
            "COVERAGE_TRIPWIRE", source,
            "CONTRIBUTING.md says the coverage tripwire is gone, and it is "
            "still in test_systems.py")
        self.assertTrue(
            self.claim(r"There used to be a coverage tripwire"),
            "the paragraph explaining the retirement is gone; if the "
            "tripwire came back, say so there and restore the old test")

    def test_the_point_at_which_most_stops_holding_is_right(self):
        """"Most" holds until 133 of 265. That is arithmetic, so check it."""
        catalogued = self.numbers["rules_catalogued"]
        for threshold in self.claim(r"holds until (\d+) of the \d+ rules are"):
            self.assertEqual(int(threshold), catalogued // 2 + 1)
            self.assertGreater(
                (catalogued - int(threshold)) / catalogued, 0.49,
                "past this figure the unenforced share is no longer most")

    def test_the_share_it_quotes_today_is_the_real_one(self):
        for enforced, catalogued in self.claim(
                r"(\d+) of (\d+) are enforced today"):
            self.assertEqual(int(enforced), self.numbers["rules_enforced"])
            self.assertEqual(int(catalogued), self.numbers["rules_catalogued"])

    def test_the_unmet_example_is_still_true(self):
        for enforced, total in self.claim(
                r"reports (\w+) of its (\w+) unmet"):
            system = systems.get("aurgus-control-plane")
            self.assertEqual({"two": 2}[enforced], len(system.unmet))
            self.assertEqual({"twelve": 12}[total], len(system.rules))


class TestTheCommandsItTellsPeopleToRun(unittest.TestCase):
    """A contributor's first act is to paste these. They have to work."""

    def setUp(self):
        self.text = DOC.read_text(encoding="utf-8")

    def test_every_atlas_subcommand_it_names_exists(self):
        import argparse
        import contextlib
        import io
        from atlas import cli
        named = set(re.findall(r"^atlas (\w[\w-]*)", self.text, re.M))
        self.assertTrue(named, "no atlas commands found in the document")
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), \
                contextlib.redirect_stderr(buffer):
            with contextlib.suppress(SystemExit):
                cli.main(["--help"])
        helptext = buffer.getvalue()
        for command in sorted(named):
            with self.subTest(command):
                self.assertIn(command, helptext,
                              f"CONTRIBUTING.md tells people to run "
                              f"'atlas {command}', which the CLI does not "
                              f"offer")

    def test_the_test_command_it_gives_discovers_the_suite(self):
        """`python -m unittest discover -s tests -t .` is the first thing a
        contributor runs. It has to find the tests from the repo root."""
        import unittest as stdlib
        root = Path(__file__).resolve().parent.parent
        self.assertIn("unittest discover -s tests -t .", self.text)
        suite = stdlib.TestLoader().discover(
            start_dir=str(root / "tests"), top_level_dir=str(root))
        self.assertGreater(suite.countTestCases(), 500)


if __name__ == "__main__":
    unittest.main()
