"""Ten phones under one boss, on work that is really done."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from atlas.errors import Refusal
from atlas.systems import phone_orchestra_under_laptop_command as po
from atlas.systems.orchestra_plan import FAILED, Known, Local
from atlas.systems.orchestra_share import Learned, Turns, train_on_log

RUN = {"do": "run", "program": "primes.js", "list": "numbers.txt"}


class TestTheRun(unittest.TestCase):
    def test_every_outcome_holds(self):
        with tempfile.TemporaryDirectory() as folder:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = po.main(["--workspace", folder])
            self.assertEqual(code, 0, out.getvalue()[-3000:])
            self.assertIn("all 17 blueprint outcomes held", out.getvalue())


class TestUnderTheGate(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.rows = po._house(root / "programs", 30)
        self.out = root / "programs/primes-numbers.out"
        (root / "atlas").mkdir()
        self.orchestra = po.Orchestra(root / "programs", root / "atlas")
        self.addCleanup(self.orchestra.close)

    def test_atlas_lets_nothing_grave_through_without_a_yes(self):
        for step in (RUN, {"do": "undo"}):
            with self.subTest(step["do"]), self.assertRaisesRegex(
                    Refusal, "not approved"):
                self.orchestra.through_the_gate(step)
        self.orchestra.boss.yes.append({"do": "undo"})
        with self.assertRaisesRegex(Refusal, "not approved"):
            # a yes for another thing
            self.orchestra.through_the_gate(RUN)
        self.assertIsNone(self.orchestra.hall.job)

    def test_the_right_answers_come_from_one_phone_or_from_many(self):
        self.orchestra.seat(po.Phone(self.orchestra.hall, "A", .001))
        self.orchestra.boss.hear("run primes on numbers")
        self.orchestra.boss.hear("yes")
        self.assertTrue(self.orchestra.rest())
        self.assertEqual(self.out.read_text(encoding="utf-8").splitlines(),
                         [po.prime(r) for r in self.rows])

    def test_a_model_without_its_grammar_starts_nothing(self):
        babbler = po.Babbler(self.orchestra.boss.known())
        self.addCleanup(babbler.close)
        self.orchestra.boss.model = po.Unheld(babbler.url)
        for text in ("dance", "fly", "sing"):
            self.assertEqual(self.orchestra.boss.hear(text), FAILED)
        self.assertEqual((babbler.asked, babbler.held), (3, 0))


class TestTheParts(unittest.TestCase):
    def test_primes(self):
        self.assertEqual([po.prime(n) for n in ("2", "9", "97", "91")],
                         ["2 is prime", "9 = 3 x 3", "97 is prime",
                          "91 = 7 x 13"])

    def test_the_stand_in_keeps_only_to_the_right_grammar(self):
        babbler = po.Babbler(Known(("Garden",)))
        self.addCleanup(babbler.close)
        for asked, held in (({"grammar": babbler.form.gbnf()}, 1),
                            ({"grammar": "root ::= [a-z]"}, 1), ({}, 1)):
            json.loads(babbler.answer(asked))
            self.assertEqual(babbler.held, held)
        Local(babbler.url).plan("dance", Known(("Garden",)))
        self.assertEqual(babbler.held, 2)

    def test_the_counted_clock(self):
        # one phone: no choice, so both ways take the same time
        sizes = [1.0, 2.0, 3.0]
        for way in (Turns(), Learned()):
            took, log = po.played(way, (2.0,), sizes, 1)
            self.assertTrue(12 * .9 < took < 12 * 1.1 + 1)
            self.assertEqual(sum(row[2] for row in log), 6.0)
        self.assertAlmostEqual(train_on_log(log)["p0"]["x"], 2.0, delta=.2)


if __name__ == "__main__":
    unittest.main()
