"""What the published package contains, checked against what we say it does.

Every other figure test in this suite compares the README with the working
tree. That is the right comparison for a claim about the code, and the wrong
one for a claim about ``pip install``, which is the first command the README
gives. The difference went unnoticed through three releases:

  * the planner's ``User-Agent`` said 0.1.0 while the package said 0.2.0;
  * 0.3.0 was written into ``pyproject.toml``, carried through two commits
    and never tagged or published;
  * 0.6.0 was published with six running systems, and then two stages
    merged into ``main`` without a bump, so ``main`` claimed to be 0.6.0
    while running seven.

The first was fixed by putting the version in one leaf module. That fix is
exactly why the other two were invisible: every copy of the string inside
the repository agreed with every other copy, which is the Stage 9 defect one
level up - two constants compared with each other, and nothing comparing
either with the world.

So CHANGELOG.md records what each released version actually contained, and
these tests hold the current tree to it. They are all offline: the one check
that needs PyPI lives in ``scripts/check_published.py``, because a unit test
that fails when a third-party index is slow is a test nobody trusts.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

import atlas
from atlas import systems

ROOT = Path(__file__).resolve().parent.parent
CHANGELOG = ROOT / "CHANGELOG.md"
README = ROOT / "README.md"

# "## 0.6.0 - 2026-12-06", with an em dash as written.
RELEASE = re.compile(r"^## (\d+\.\d+(?:\.\d+)?)\s+[-—]\s+(\d{4}-\d{2}-\d{2})\s*$",
                     re.M)
UNRELEASED = re.compile(r"^## Unreleased\s+[-—]\s+will be (\d+\.\d+(?:\.\d+)?)\s*$",
                        re.M)
SYSTEMS_LINE = re.compile(r"^- systems running: (\d+) of (\d+)\s*$", re.M)
RULES_LINE = re.compile(r"^- governance rules enforced: (\d+) of (\d+)\s*$", re.M)


def sections(text: str) -> list[tuple[str, str]]:
    """Every ``## `` section as (heading, body)."""
    parts = re.split(r"^## ", text, flags=re.M)[1:]
    return [(p.splitlines()[0].strip(), p) for p in parts]


class TestTheChangelogParses(unittest.TestCase):
    """If these fail the rest prove nothing, so they come first."""

    def setUp(self):
        self.text = CHANGELOG.read_text(encoding="utf-8")

    def test_the_changelog_exists_and_is_not_empty(self):
        self.assertGreater(len(self.text), 500)

    def test_it_has_an_unreleased_section_naming_a_version(self):
        found = UNRELEASED.search(self.text)
        self.assertIsNotNone(
            found, "no '## Unreleased - will be X.Y.Z' heading. If the "
                   "wording changed, change this test with it: a pattern "
                   "that matches nothing passes without checking anything.")

    def test_it_records_at_least_the_releases_we_know_of(self):
        versions = [m.group(1) for m in RELEASE.finditer(self.text)]
        for known in ("0.1.0", "0.2.0", "0.4.0", "0.5.0", "0.5.1", "0.6.0"):
            self.assertIn(known, versions)


class TestTheCurrentVersionIsHonest(unittest.TestCase):
    """The rule the whole file exists to impose."""

    def setUp(self):
        self.text = CHANGELOG.read_text(encoding="utf-8")
        self.released = {m.group(1) for m in RELEASE.finditer(self.text)}

    def test_the_current_version_is_not_one_already_released(self):
        """Merging a stage without a bump has to fail here.

        This is the test that would have caught the live defect: ``main``
        carried 0.7.0's content under 0.6.0's number for two stages.
        """
        self.assertNotIn(
            atlas.__version__, self.released,
            f"atlas.__version__ is {atlas.__version__}, which CHANGELOG.md "
            f"records as already released. Either this tree is that release "
            f"unchanged, or the version needs bumping and a new Unreleased "
            f"entry. Two codebases must never share one version string.")

    def test_the_unreleased_heading_names_the_current_version(self):
        named = UNRELEASED.search(self.text).group(1)
        self.assertEqual(named, atlas.__version__)

    def test_there_is_no_0_3_0(self):
        """Instance two, pinned as a fixture.

        0.3.0 reached ``pyproject.toml`` and never reached PyPI. Recording
        it as released here would make this file wrong in the same way the
        version string was.
        """
        self.assertNotIn("0.3.0", self.released)


class TestTheUnreleasedEntryMatchesTheCode(unittest.TestCase):
    """The Unreleased figures describe this tree, so they are checkable."""

    def setUp(self):
        self.text = CHANGELOG.read_text(encoding="utf-8")
        body = dict(sections(self.text))
        self.body = next(v for k, v in body.items() if k.startswith("Unreleased"))
        self.numbers = systems.coverage()

    def test_the_systems_figure_is_what_the_code_reports(self):
        found = SYSTEMS_LINE.search(self.body)
        self.assertIsNotNone(found, "no 'systems running' line under Unreleased")
        self.assertEqual(int(found.group(1)), self.numbers["systems_runnable"])
        self.assertEqual(int(found.group(2)), self.numbers["systems_catalogued"])

    def test_the_rules_figure_is_what_the_code_reports(self):
        found = RULES_LINE.search(self.body)
        self.assertIsNotNone(found, "no 'rules enforced' line under Unreleased")
        self.assertEqual(int(found.group(1)), self.numbers["rules_enforced"])
        self.assertEqual(int(found.group(2)), self.numbers["rules_catalogued"])


class TestTheReleasedEntriesAreWellFormed(unittest.TestCase):
    def setUp(self):
        self.text = CHANGELOG.read_text(encoding="utf-8")
        self.entries = [(k, v) for k, v in sections(self.text)
                        if RELEASE.match(f"## {k}")]

    def test_every_release_carries_both_figures(self):
        for heading, body in self.entries:
            with self.subTest(heading):
                has_systems = ("- systems running:" in body)
                has_rules = ("- governance rules enforced:" in body)
                self.assertTrue(has_systems, f"{heading}: no systems line")
                self.assertTrue(has_rules, f"{heading}: no rules line")

    def test_releases_are_listed_newest_first(self):
        def key(v: str) -> tuple[int, ...]:
            return tuple(int(p) for p in v.split("."))

        versions = [RELEASE.match(f"## {h}").group(1) for h, _ in self.entries]
        self.assertEqual(versions, sorted(versions, key=key, reverse=True))

    def test_coverage_never_goes_backwards_across_releases(self):
        """A release that enforces fewer rules than its predecessor is a
        regression or a typo. Equal is fine - 0.5.1 was a defect release."""
        figures = []
        for heading, body in reversed(self.entries):
            found = RULES_LINE.search(body)
            if found:                      # 0.1.0 predates the measurement
                figures.append((RELEASE.match(f"## {heading}").group(1),
                                int(found.group(1))))
        for (older, a), (newer, b) in zip(figures, figures[1:]):
            with self.subTest(f"{older} -> {newer}"):
                self.assertGreaterEqual(b, a)

    def test_the_newest_release_is_older_than_this_tree(self):
        """Sanity: the latest released figures must not exceed the current
        tree's, or the changelog is describing a future."""
        newest = self.entries[0][1]
        found = RULES_LINE.search(newest)
        self.assertLessEqual(int(found.group(1)),
                             systems.coverage()["rules_enforced"])


class TestTheReadmeSaysWhichVersionIsPublished(unittest.TestCase):
    """``pip install`` is the README's first command. It has to be honest."""

    def setUp(self):
        self.readme = README.read_text(encoding="utf-8")
        self.released = [RELEASE.match(f"## {h}").group(1)
                         for h, _ in sections(CHANGELOG.read_text(encoding="utf-8"))
                         if RELEASE.match(f"## {h}")]

    def test_the_readme_names_the_published_version(self):
        found = re.search(
            r"latest published release is \*\*(\d+\.\d+(?:\.\d+)?)\*\*",
            self.readme)
        self.assertIsNotNone(
            found, "the README no longer names the published version. If the "
                   "wording changed, change this test with it.")
        self.assertEqual(found.group(1), self.released[0])

    def test_the_readme_says_what_that_release_runs(self):
        found = re.search(r"which runs (\d+) of the forty", self.readme)
        self.assertIsNotNone(found, "the README no longer says what the "
                                    "published release runs")
        body = next(v for h, v in sections(CHANGELOG.read_text(encoding="utf-8"))
                    if h.startswith(self.released[0]))
        self.assertEqual(int(found.group(1)),
                         int(SYSTEMS_LINE.search(body).group(1)))

    def test_the_readme_points_at_the_changelog(self):
        self.assertIn("CHANGELOG.md", self.readme)


if __name__ == "__main__":
    unittest.main()
