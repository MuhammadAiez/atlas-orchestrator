"""The harness's own honesty, which was the last thing here taking it on trust.

Every runnable system ends by printing how many of its declared outcomes
held, and that number used to be whatever happened to execute. Silencing one
scene of Urdu Learning - seven outcomes, the whole credential rule - produced:

    all 22 blueprint checks held
    $ echo $?
    0

Twenty-nine became twenty-two, a governance rule went undemonstrated, and the
run called itself green. These tests are about that number meaning something.
"""
from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout

from atlas.blueprint import NOT_REACHED, Blueprint, Outcome
from atlas.errors import BlueprintBroken


def report_of(bp: Blueprint, trailer=()) -> tuple[int, str]:
    out = io.StringIO()
    with redirect_stdout(out):
        code = bp.report(trailer)
    return code, out.getvalue()


class TestAnOutcomeMustBeDeclaredFirst(unittest.TestCase):
    """A check recorded after its result is known is not an expectation."""

    def test_holding_an_undeclared_outcome_raises(self):
        bp = Blueprint()
        bp.declare("a holds")
        with self.assertRaises(BlueprintBroken) as caught:
            bp.hold("something I thought of later", True, "")
        self.assertIn("never declared", str(caught.exception))

    def test_the_error_says_what_to_do_instead(self):
        bp = Blueprint()
        with self.assertRaises(BlueprintBroken) as caught:
            bp.hold("x", True)
        self.assertIn("declare it before the run", str(caught.exception))

    def test_declaring_the_same_outcome_twice_raises(self):
        bp = Blueprint()
        bp.declare("a holds")
        with self.assertRaises(BlueprintBroken):
            bp.declare("a holds")

    def test_an_empty_name_is_refused(self):
        bp = Blueprint()
        for bad in ("", "   ", None, 7):
            with self.subTest(bad), self.assertRaises(BlueprintBroken):
                bp.declare(bad)


class TestAnOutcomeIsAnsweredOnce(unittest.TestCase):
    def test_answering_twice_raises(self):
        """The second would overwrite the first, hiding a failure."""
        bp = Blueprint()
        bp.declare("a holds")
        bp.hold("a holds", False, "it did not")
        with self.assertRaises(BlueprintBroken) as caught:
            bp.hold("a holds", True, "yes it did")
        self.assertIn("already answered", str(caught.exception))
        self.assertIn("failed", str(caught.exception))

    def test_a_loop_that_reuses_a_name_is_caught(self):
        """Three iterations, one name: two verdicts would vanish."""
        bp = Blueprint()
        bp.declare("each record is stored")
        bp.hold("each record is stored", True, "record 1")
        with self.assertRaises(BlueprintBroken):
            bp.hold("each record is stored", True, "record 2")

    def test_hold_returns_the_condition_as_a_bool(self):
        bp = Blueprint()
        bp.declare("a", "b")
        self.assertIs(bp.hold("a", [1], "truthy list"), True)
        self.assertIs(bp.hold("b", "", "empty string"), False)


class TestADeclaredOutcomeThatNeverRanFailsTheRun(unittest.TestCase):
    """The one the old code got wrong, and the reason this type exists."""

    def test_an_unreached_outcome_is_not_a_pass(self):
        bp = Blueprint()
        bp.declare("a holds", "b is never reached")
        bp.hold("a holds", True, "measured")
        code, output = report_of(bp)
        self.assertEqual(code, 1)
        self.assertIn("NEVER REACHED", output)
        self.assertIn("b is never reached", output)

    def test_it_says_why_that_is_not_a_pass(self):
        bp = Blueprint()
        bp.declare("unreached")
        code, output = report_of(bp)
        self.assertEqual(code, 1)
        self.assertIn("A check that did not run is not a check that passed.",
                      output)

    def test_the_headline_count_is_the_declared_count(self):
        """Not the answered count, which is what used to shrink silently."""
        bp = Blueprint()
        bp.declare("a", "b", "c")
        for name in ("a", "b", "c"):
            bp.hold(name, True, "")
        code, output = report_of(bp)
        self.assertEqual(code, 0)
        self.assertIn("all 3 blueprint outcomes held", output)

    def test_silencing_outcomes_cannot_lower_the_headline(self):
        """The regression, in miniature: answer 2 of 3 and it must not pass."""
        bp = Blueprint()
        bp.declare("a", "b", "silenced")
        bp.hold("a", True, "")
        bp.hold("b", True, "")
        code, output = report_of(bp)
        self.assertEqual(code, 1)
        self.assertNotIn("all 2 blueprint outcomes held", output)
        self.assertNotIn("all 3 blueprint outcomes held", output)

    def test_unreached_is_marked_differently_from_failed(self):
        """A system that failed a check and one that skipped it differ."""
        bp = Blueprint()
        bp.declare("failed one", "never ran")
        bp.hold("failed one", False, "measured false")
        _, output = report_of(bp)
        self.assertIn("[FAIL] failed one", output)
        self.assertIn("[GONE] never ran", output)


class TestTheReport(unittest.TestCase):
    def test_a_failure_exits_one_and_names_it(self):
        bp = Blueprint()
        bp.declare("a", "b")
        bp.hold("a", True, "")
        bp.hold("b", False, "measured 3, wanted 4")
        code, output = report_of(bp)
        self.assertEqual(code, 1)
        self.assertIn("1 MISMATCH: b", output)
        self.assertIn("measured 3, wanted 4", output)

    def test_outcomes_print_in_declaration_order(self):
        bp = Blueprint()
        bp.declare("first", "second", "third")
        for name in ("third", "first", "second"):   # answered out of order
            bp.hold(name, True, "")
        _, output = report_of(bp)
        self.assertLess(output.index("first"), output.index("second"))
        self.assertLess(output.index("second"), output.index("third"))

    def test_the_trailer_is_printed(self):
        bp = Blueprint()
        bp.declare("a")
        bp.hold("a", True, "")
        _, output = report_of(bp, ["audit database: /tmp/x"])
        self.assertIn("audit database: /tmp/x", output)

    def test_width_pads_but_does_not_change_the_verdict(self):
        """So a system cannot widen its way out of a failure."""
        for width in (10, 58, 200):
            with self.subTest(width):
                bp = Blueprint(width=width)
                bp.declare("a")
                bp.hold("a", False, "no")
                code, _ = report_of(bp)
                self.assertEqual(code, 1)

    def test_an_empty_blueprint_holds_vacuously_and_says_so(self):
        """Zero outcomes is not a pass worth printing as one, but it is 0."""
        code, output = report_of(Blueprint())
        self.assertEqual(code, 0)
        self.assertIn("all 0 blueprint outcomes held", output)


class TestTheListing(unittest.TestCase):
    """`--blueprint` prints the promise without running anything."""

    def test_it_names_every_declared_outcome(self):
        bp = Blueprint("Charter outcomes")
        bp.declare("a holds", "b holds")
        listing = bp.listing()
        self.assertIn("Charter outcomes: 2 declared outcomes", listing)
        self.assertIn("a holds", listing)
        self.assertIn("b holds", listing)

    def test_it_needs_no_run(self):
        bp = Blueprint()
        bp.declare("a")
        self.assertIn("a", bp.listing())
        self.assertEqual(bp.unreached, ("a",))


class TestTheProperties(unittest.TestCase):
    def test_outcomes_covers_the_unanswered_too(self):
        bp = Blueprint()
        bp.declare("answered", "not answered")
        bp.hold("answered", True, "yes")
        self.assertEqual(
            bp.outcomes,
            (Outcome("answered", True, "yes"),
             Outcome("not answered", False, NOT_REACHED)))

    def test_ok_is_false_while_anything_is_unanswered(self):
        bp = Blueprint()
        bp.declare("a")
        self.assertFalse(bp.ok)
        bp.hold("a", True, "")
        self.assertTrue(bp.ok)

    def test_declare_each_takes_a_generator(self):
        bp = Blueprint()
        bp.declare_each(f"record {n} is stored" for n in range(3))
        self.assertEqual(len(bp.declared), 3)


class TestEveryRunnableSystemDeclaresItsOutcomes(unittest.TestCase):
    """Registered systems must expose a blueprint, so the next one does too."""

    def systems(self):
        from atlas import systems

        return systems.runnable()

    def test_each_has_a_blueprint_with_outcomes(self):
        import importlib

        for system in self.systems():
            with self.subTest(system.slug):
                module = importlib.import_module(system.module)
                self.assertTrue(hasattr(module, "blueprint"),
                                f"{system.slug} declares no blueprint")
                bp = module.blueprint()
                self.assertIsInstance(bp, Blueprint)
                self.assertGreater(len(bp.declared), 0)

    def test_a_fresh_blueprint_has_answered_nothing(self):
        """blueprint() must build state, not carry it between runs."""
        import importlib

        for system in self.systems():
            with self.subTest(system.slug):
                module = importlib.import_module(system.module)
                first, second = module.blueprint(), module.blueprint()
                self.assertEqual(first.unreached, first.declared)
                self.assertIsNot(first, second)
                self.assertEqual(first.declared, second.declared)

    def test_no_two_outcomes_of_one_system_share_a_name(self):
        """declare() enforces it, so this asserts the declarations parse."""
        import importlib

        for system in self.systems():
            with self.subTest(system.slug):
                declared = importlib.import_module(system.module).blueprint().declared
                self.assertEqual(len(declared), len(set(declared)))


class TestTheCliSurface(unittest.TestCase):
    """`atlas systems <slug> --blueprint`: the promise, without the run."""

    def cli(self, *argv):
        from atlas.cli import main

        out = io.StringIO()
        with redirect_stdout(out):
            code = main(list(argv))
        return code, out.getvalue()

    def test_it_lists_the_outcomes_without_running(self):
        from atlas import systems

        slug = "urdu-learning-multi-agent-platform"
        declared = systems.get(slug).blueprint().declared
        code, output = self.cli("systems", slug, "--blueprint")
        self.assertEqual(code, 0)
        self.assertIn(f"{len(declared)} declared outcomes", output)
        for name in declared:
            self.assertIn(name, output)
        # Nothing ran: no verdict markers, no audit path.
        self.assertNotIn("[ok  ]", output)
        self.assertNotIn("audit database", output)

    def test_every_runnable_system_answers_the_flag(self):
        from atlas import systems

        for slug in systems.slugs():
            with self.subTest(slug):
                code, output = self.cli("systems", slug, "--blueprint")
                self.assertEqual(code, 0)
                self.assertIn("declared outcomes", output)

    def test_the_listing_promises_the_non_zero_exit(self):
        code, output = self.cli("systems", "hub-of-agents-data-integrity-layer",
                                "--blueprint")
        self.assertEqual(code, 0)
        self.assertIn("exits non-zero", output)


class TestTheOriginalRegressionOnARealSystem(unittest.TestCase):
    """Not a unit test of the type - the thing that actually went wrong.

    A scene silenced in a real system's run. Before the blueprint this
    printed "all 22 blueprint checks held" and exited 0. Here the system's
    own blueprint is used, with a subset of outcomes answered, which is
    exactly the state a silenced scene leaves behind.
    """

    def test_urdu_learning_cannot_pass_with_a_scene_missing(self):
        from atlas.systems.urdu_learning import blueprint

        bp = blueprint()
        declared = bp.declared
        self.assertEqual(len(declared), 29)

        # The credential rule's outcomes are the last seven - scene 5, the
        # one whose silencing used to go unnoticed.
        for name in declared[:-7]:
            bp.hold(name, True, "answered")

        code, output = report_of(bp)
        self.assertEqual(code, 1, "22 of 29 outcomes must not pass")
        self.assertIn("7 DECLARED BUT NEVER REACHED", output)
        self.assertNotIn("all 22", output)
        # And the rule that went missing is named, not just counted.
        self.assertIn("no credential is embedded anywhere in the shipped "
                      "package", output)

    def test_the_whole_run_answers_all_29(self):
        """The other half: the real run must leave nothing unreached."""
        import asyncio

        from atlas.systems.urdu_learning import blueprint, run
        from tests.helpers import temp_workspace

        bp = blueprint()
        with temp_workspace() as workspace:
            out = io.StringIO()
            with redirect_stdout(out):
                asyncio.run(run(workspace, False, bp))
        self.assertEqual(bp.unreached, (),
                         f"unanswered: {bp.unreached}")
        self.assertTrue(bp.ok, f"failed: {[o.name for o in bp.failed]}")


if __name__ == "__main__":
    unittest.main()
