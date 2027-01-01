"""``atlas`` and ``atlas try``: what somebody sees in the first minute."""

from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from atlas import trying
from atlas.cli import main

ROOT = Path(__file__).resolve().parent.parent


def said(*words: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = main(list(words))
    return code, out.getvalue()


class TestTheFirstMinute(unittest.TestCase):
    def test_atlas_alone_is_no_mistake(self):
        code, text = said()
        self.assertEqual(code, 0)
        for tool in trying.TOOLS:
            self.assertIn(tool.question, text)
        self.assertIn("atlas try jobcheck", text)
        self.assertLess(max(map(len, text.splitlines())), 80)

    def test_every_tool_that_is_installed_is_shown(self):
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        scripts = text.partition("[project.scripts]\n")[2].partition("\n\n")[0]
        names = {row.split(" = ")[0] for row in scripts.splitlines()}
        self.assertEqual({t.name for t in trying.TOOLS}, names - {"atlas"})
        for tool in trying.TOOLS:
            self.assertTrue((ROOT / f"docs/{tool.name}.md").is_file())
            if tool.page:
                self.assertTrue((ROOT / "docs" / tool.page).is_file())

    def test_all_of_them_work_and_touch_nothing_else(self):
        with tempfile.TemporaryDirectory() as folder:
            home, where = Path(folder) / "me", Path(folder) / "try"
            home.mkdir()
            before = os.getcwd()
            with mock.patch.dict(os.environ, {
                    "HOME": str(home), "USERPROFILE": str(home)}):
                os.environ.pop("SQLGUARD_LOG", None)
                code, text = said("try", "--to", str(where))
                self.assertNotIn("SQLGUARD_LOG", os.environ)
            self.assertEqual(code, 0, text)
            self.assertEqual(os.getcwd(), before)
            self.assertEqual(list(home.rglob("*")), [])
            self.assertEqual({p.name for p in where.iterdir()},
                             {t.name for t in trying.TOOLS})
            self.assertEqual({p.name for p in Path(folder).iterdir()},
                             {"me", "try"})
        for word in ("STOP.", "NO. It earned less", "Lofoten itinerary",
                     "whole days", "Even odds", "Plan parsing failed",
                     "credentials are within its reach: .env",
                     "One web page could make it give away",
                     "[EMAIL_1]", "DROP is not allowed"):
            self.assertIn(word, text)
        self.assertNotIn("Traceback", text)

    def test_one_of_them_is_shown_whole_with_what_to_type_next(self):
        for tool in trying.TOOLS:
            with tempfile.TemporaryDirectory() as folder:
                code, text = said("try", tool.name, "--to", folder)
            with self.subTest(tool.name):
                self.assertEqual(code, 0)
                self.assertNotIn("more lines", text)
                self.assertIn(f"Now with something real:  {tool.then}", text)
                self.assertIn(f"/{tool.name}.html", text)
                self.assertEqual(text.count(f"  $ {tool.name} "),
                                 len(tool.runs) - tool.quiet)

    def test_what_is_cut_is_said(self):
        for count, cut in ((trying.SHORT, False), (trying.SHORT + 1, False),
                           (trying.SHORT + 2, True)):
            rows = [f"row {n}." for n in range(count)]
            with mock.patch.object(trying, "run", return_value=[
                    ("jobcheck x", "\n".join(rows))]):
                text = "\n".join(trying.show(None, Path("none")))
            with self.subTest(count):
                self.assertEqual("more lines: atlas try jobcheck" in text, cut)
                self.assertEqual(f"row {count - 1}." in text, not cut)

    def test_a_name_that_is_none(self):
        code, text = said("try", "jobchek")
        self.assertEqual(code, 2)
        self.assertIn("There are jobcheck, luckcheck", text)

    def test_a_tool_that_fails_is_not_shown_as_if_it_worked(self):
        bad = trying.Tool("jobcheck", "?", (("no-such-verb",),), "x")
        with tempfile.TemporaryDirectory() as folder, \
                self.assertRaisesRegex(trying.AtlasError, "no-such-verb"):
            trying.run(bad, Path(folder))

    def test_a_command_is_shown_as_it_has_to_be_typed(self):
        self.assertEqual(trying.shown(("check", "a.csv", "--hold",
                                       "price > average(2)")),
                         'check a.csv --hold "price > average(2)"')


if __name__ == "__main__":
    unittest.main()
