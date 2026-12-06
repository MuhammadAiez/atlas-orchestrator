"""A blueprint outcome has to read something the run computed.

In Stage 9 the SPIM hub declared "per-agent bounds are 3 retries and 30
seconds" and answered it with::

    bp.hold("per-agent bounds are 3 retries and 30 seconds",
            AGENT_MAX_RETRIES == 3 and AGENT_TIMEOUT_SECONDS == 30.0,
            ...)

Two module constants compared with themselves. It held on every run, and it
would have held just as well with both values passed to nobody - which is
what was happening: the retry bound reached the workers and the timeout
reached nothing at all. The rule it claimed to demonstrate was half unkept,
and the suite was green.

Nothing in `atlas.blueprint` could catch that. `hold` sees a bool; by then
the mistake has already been made. It is visible only in the source, so this
reads the source: every `bp.hold` condition must mention at least one name
that is not a module-level constant - something the run produced.

That is a deliberately weak test. It cannot tell a good measurement from a
lazy one, and a condition reading one live name and three constants passes.
What it rules out is the specific shape that has already cost this project
one false claim: an outcome whose answer is fixed before the program starts.
"""
from __future__ import annotations

import ast
import pathlib
import unittest

SYSTEMS = pathlib.Path(__file__).resolve().parent.parent / "atlas" / "systems"

# The Stage 9 defect, kept verbatim. If the detector below is ever loosened
# into uselessness, this is what notices.
THE_DEFECT_AS_IT_WAS = '''
AGENT_MAX_RETRIES = 3
AGENT_TIMEOUT_SECONDS = 30.0


def main():
    bp.hold("per-agent bounds are 3 retries and 30 seconds",
            AGENT_MAX_RETRIES == 3 and AGENT_TIMEOUT_SECONDS == 30.0,
            f"{AGENT_MAX_RETRIES} retries, {AGENT_TIMEOUT_SECONDS}s")
'''

# The shape that replaced it: the bound is read back off the workers.
THE_FIX = '''
AGENT_MAX_RETRIES = 3


def main():
    bounds = {worker.max_retries for worker in atlas._workers.values()}
    bp.hold("every worker carries the per-agent retry bound of 3",
            bounds == {AGENT_MAX_RETRIES} and len(atlas._workers) == 10,
            f"{len(atlas._workers)} workers")
'''


def module_constants(tree: ast.Module) -> set[str]:
    """Names bound at module level to a literal.

    Only literals. A module-level name bound to a call or a comprehension
    is computed, and a condition that reads it is reading something.
    """
    names: set[str] = set()
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if node.value is None or not isinstance(
                node.value,
                (ast.Constant, ast.Tuple, ast.List, ast.Dict, ast.Set)):
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                names.add(target.id)
    return names


def dead_outcomes(source: str) -> list[tuple[int, str, str]]:
    """Every ``bp.hold`` whose condition is decided before the run starts."""
    tree = ast.parse(source)
    constants = module_constants(tree)
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "hold"
                and len(node.args) >= 2):
            continue
        condition = node.args[1]
        # A bare ``True``/``False`` is not a claim about the run - it is a
        # verdict the surrounding control flow already reached. The else-arm
        # of a refusal that failed to happen is written exactly this way:
        #     except KeyError: bp.hold(name, "register" in str(refused), ...)
        #     else:            bp.hold(name, False, "it was accepted")
        # Four of the fifty call sites in this package are that arm.
        if isinstance(condition, ast.Constant):
            continue
        live = [child.id for child in ast.walk(condition)
                if isinstance(child, ast.Name) and child.id not in constants]
        if not live:
            label = (ast.literal_eval(node.args[0])
                     if isinstance(node.args[0], ast.Constant)
                     else "<computed label>")
            found.append((node.lineno, label, ast.unparse(condition)))
    return found


def system_sources() -> list[pathlib.Path]:
    return sorted(path for path in SYSTEMS.glob("*.py")
                  if path.name != "__init__.py")


class TestTheDetectorWorks(unittest.TestCase):
    """Checked against the real defect before it is pointed at the package.

    A detector that found nothing would pass the suite silently, which is
    the same failure it exists to prevent.
    """

    def test_it_catches_the_defect_that_prompted_it(self):
        found = dead_outcomes(THE_DEFECT_AS_IT_WAS)
        self.assertEqual(len(found), 1, found)
        self.assertIn("per-agent bounds", found[0][1])

    def test_it_passes_the_shape_that_replaced_it(self):
        self.assertEqual(dead_outcomes(THE_FIX), [])

    def test_a_bare_false_is_not_reported(self):
        self.assertEqual(dead_outcomes(
            'def f():\n    bp.hold("x", False, "it was accepted")\n'), [])

    def test_a_module_constant_bound_to_a_call_is_live(self):
        """``WIDTH = len(ROWS)`` is computed, so reading it is reading
        something. Only literal bindings count as constants."""
        self.assertEqual(dead_outcomes(
            'SIZE = len("abc")\n'
            'def f():\n    bp.hold("x", SIZE == 3, "")\n'), [])

    def test_a_literal_only_comparison_is_reported(self):
        found = dead_outcomes(
            'LIMIT = 5\ndef f():\n    bp.hold("x", LIMIT == 5, "")\n')
        self.assertEqual(len(found), 1)


class TestEveryOutcomeReadsTheRun(unittest.TestCase):
    def test_no_system_answers_an_outcome_with_a_constant(self):
        for path in system_sources():
            with self.subTest(path.name):
                found = dead_outcomes(path.read_text(encoding="utf-8"))
                self.assertEqual(
                    found, [],
                    "\n".join(
                        f"{path.name}:{line} answers {label!r} with "
                        f"{condition!r}, which is decided before the run "
                        f"starts. Read the value back off the running "
                        f"system instead."
                        for line, label, condition in found))

    def test_the_scan_covered_every_system(self):
        """A glob that stops matching passes without checking anything."""
        from atlas import systems
        scanned = {path.stem for path in system_sources()}
        registered = {system.module.rsplit(".", 1)[1]
                      for system in systems.runnable()}
        self.assertTrue(registered <= scanned,
                        f"not scanned: {sorted(registered - scanned)}")
        self.assertGreaterEqual(len(scanned), len(registered))

    def test_the_scan_found_outcomes_to_check(self):
        """If ``bp.hold`` is ever renamed this test fails rather than the
        suite quietly checking nothing."""
        total = 0
        for path in system_sources():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            total += sum(
                1 for node in ast.walk(tree)
                if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "hold")
        self.assertGreater(total, 40,
                           "the systems declare far fewer outcomes than "
                           "expected; has hold() been renamed?")


if __name__ == "__main__":
    unittest.main()
