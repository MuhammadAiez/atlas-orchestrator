"""Every document the suite reads must ship in the source distribution.

The last gate before an upload is the unpacked sdist running its own test
suite, in `publish.yml`'s "Confirm the sdist is self-contained" step. That
gate had been failing with 2 failures and 52 errors, and nobody knew,
because it runs only on a release or a manual dispatch and no release has
been cut since `0.6.0`. `MANIFEST.in` shipped `README.md` and none of the
other documents, so every test that reads one by path broke the moment the
artefact was unpacked -- including three modules that predate the stages
that noticed.

That is this project's own recurring shape once more, in its least obvious
form yet. Not a check that cannot fail: a check nobody runs. The suite
checked every figure in these documents and never checked that the
documents were in the package the figures describe.

So the dependency is asserted here, where it runs on every commit, rather
than only in a workflow that fires a few times a year. Building an sdist
takes seconds and needs `build` installed; reading `MANIFEST.in` needs
neither, and the failure it has to catch -- a document the tests read and
the manifest omits -- is visible in the text.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "MANIFEST.in"


def included_files() -> set[str]:
    """The individual files MANIFEST.in names with `include`."""
    found = set()
    for line in MANIFEST.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("#") or not line:
            continue
        if line.startswith("include "):
            found.update(line.split()[1:])
    return found


def documents_the_tests_read() -> set[str]:
    """Root-level documents named as string literals by the test suite.

    A test that reads `ROOT / "CHANGELOG.md"` names the file it depends on
    in its own source, so the dependency can be collected rather than
    maintained by hand -- which is the mistake being fixed.
    """
    wanted = set()
    for module in sorted((ROOT / "tests").glob("test_*.py")):
        for name in re.findall(r'"([A-Za-z0-9_.-]+\.md)"',
                               module.read_text(encoding="utf-8")):
            if (ROOT / name).is_file():
                wanted.add(name)
    return wanted


class TestTheManifestShipsWhatTheTestsRead(unittest.TestCase):
    def test_every_document_the_suite_reads_is_in_the_manifest(self):
        included = included_files()
        missing = sorted(documents_the_tests_read() - included)
        self.assertEqual(
            missing, [],
            f"the test suite reads {missing} and MANIFEST.in does not ship "
            f"them, so the unpacked sdist cannot run its own tests and the "
            f"publish workflow will refuse the upload. Add an `include` "
            f"line for each.")

    def test_the_collection_is_not_empty(self):
        """Otherwise the check above passes by finding nothing to require.

        The set-difference assertion is satisfied by an empty left side, so
        a regex that stops matching would read as a pass. These are the
        documents whose figures the suite checks today.
        """
        wanted = documents_the_tests_read()
        self.assertGreaterEqual(
            len(wanted), 4,
            f"only {sorted(wanted)} collected; the extractor is broken")
        for expected in ("README.md", "CHANGELOG.md", "CONTRIBUTING.md",
                         "SPECIFICATION.md"):
            self.assertIn(expected, wanted,
                          f"{expected} is read by the suite and was not "
                          f"collected")

    def test_the_manifest_still_ships_the_suite_itself(self):
        """The grafts the gate depends on, which a cleanup could drop.

        `tests/__init__.py` and `tests/helpers.py` are why `graft tests` is
        there rather than a glob over `test_*.py`; MANIFEST.in's own
        comment records that discovery failed with "Start directory is not
        importable" before it.
        """
        text = MANIFEST.read_text(encoding="utf-8")
        for graft in ("graft tests", "graft examples", "graft scripts"):
            self.assertIn(graft, text)
        self.assertIn("recursive-include atlas/catalog_data *.json", text)


if __name__ == "__main__":
    unittest.main()
