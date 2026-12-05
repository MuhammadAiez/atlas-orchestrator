"""The generated starting point, which was the least honest code here.

`atlas catalog <slug> --scaffold` is how someone adopts one of the 36 systems
that do not run yet. It shipped an approver wired open:

    approver=lambda action, risk, args: True

So in the file handed to every adopter, a HIGH-risk action marked
needs_approval ran unattended and the run reported success:

    run ok           : True
    outputs          : ['destroyed production']
    actually deleted : ['production']
    a human was asked: False

Deny-by-default is this library's stated principle and the approval gate is
its headline feature. Generated code was the one place neither applied.
"""
from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

from atlas import Risk, Step, catalog
from atlas.blueprint import Blueprint
from atlas.systems import Mechanism, RunnableSystem
from tests.helpers import temp_workspace
from tests.test_catalog import child_env

# A system with agents, so the scaffold has something to wire.
SAMPLE = "hub-of-agents-data-integrity-layer"


def build_from_scaffold(slug: str, workspace: Path):
    """exec a scaffold and return its build() and blueprint()."""
    source = catalog.get(slug).scaffold(workspace=str(workspace))
    namespace: dict = {}
    exec(compile(source, "<scaffold>", "exec"), namespace)
    return namespace


class TestTheGeneratedApproverRefuses(unittest.TestCase):
    """The defect, pinned. This is the test that had to exist."""

    def test_no_scaffold_approves_everything(self):
        for system in catalog.systems():
            with self.subTest(system.slug):
                source = system.scaffold()
                self.assertNotIn("args: True", source)
                self.assertNotIn("risk, args: True", source)
                self.assertIn("refuse_until_you_decide", source)

    def test_a_high_risk_action_is_refused_not_run(self):
        """The original probe, as a test: nothing is destroyed."""
        with temp_workspace() as workspace:
            namespace = build_from_scaffold(SAMPLE, workspace)
            atlas = namespace["build"](workspace=str(workspace))
            try:
                destroyed: list[str] = []

                def wipe(target: str) -> str:
                    destroyed.append(target)
                    return f"destroyed {target}"

                capability = atlas.capability_catalog().popitem()[0]
                atlas.tool("wipe", wipe, risk=Risk.HIGH, needs_approval=True,
                           capabilities=capability)
                atlas.plan([Step(capability, "wipe", {"target": "production"},
                                 label="boom")])
                import io
                from contextlib import redirect_stdout
                with redirect_stdout(io.StringIO()):
                    result = atlas.run("destroy production")

                self.assertFalse(result.ok)
                self.assertEqual(destroyed, [],
                                 "the scaffold ran a HIGH-risk action unasked")
                step = result.results[-1]
                self.assertIn("ApprovalRejected", step.error)
                self.assertIn("not approved", step.error)
                # A refusal is an answer, not a fault: retrying one would
                # ask a human who already said no.
                self.assertEqual(step.attempts, 1)
            finally:
                atlas.close()

    def test_the_refusal_is_announced(self):
        """A silent refusal would be its own kind of dishonesty."""
        with temp_workspace() as workspace:
            namespace = build_from_scaffold(SAMPLE, workspace)
            refuse = namespace["refuse_until_you_decide"]
            import io
            from contextlib import redirect_stdout

            out = io.StringIO()
            with redirect_stdout(out):
                answer = refuse("wipe", Risk.HIGH, {})
            self.assertFalse(answer)
            self.assertIn("approval refused", out.getvalue())
            self.assertIn("wipe", out.getvalue())

    def test_containment_is_on_in_a_scaffold(self):
        """Measured, not assumed - this one was already right."""
        with temp_workspace() as workspace:
            namespace = build_from_scaffold(SAMPLE, workspace)
            atlas = namespace["build"](workspace=str(workspace))
            try:
                self.assertIsNotNone(atlas.policy.workspace)
                self.assertFalse(atlas.policy.allow_outside_workspace)
            finally:
                atlas.close()


class TestTheGeneratedBlueprint(unittest.TestCase):
    def test_every_scaffold_declares_one_outcome_per_rule(self):
        for system in catalog.systems():
            with self.subTest(system.slug):
                source = system.scaffold()
                namespace: dict = {}
                exec(compile(source, "<scaffold>", "exec"), namespace)
                bp = namespace["blueprint"]()
                self.assertIsInstance(bp, Blueprint)
                self.assertEqual(list(bp.declared), list(system.governance))

    def test_the_outcomes_are_the_rules_verbatim(self):
        system = catalog.get(SAMPLE)
        namespace: dict = {}
        exec(compile(system.scaffold(), "<scaffold>", "exec"), namespace)
        for rule in system.governance:
            self.assertIn(rule, namespace["blueprint"]().declared)

    def test_nothing_is_answered_yet(self):
        """A fresh scaffold has demonstrated nothing, and says so."""
        system = catalog.get(SAMPLE)
        namespace: dict = {}
        exec(compile(system.scaffold(), "<scaffold>", "exec"), namespace)
        bp = namespace["blueprint"]()
        self.assertEqual(bp.unreached, bp.declared)
        self.assertFalse(bp.ok)

    def test_a_system_with_no_rules_declares_nothing(self):
        bare = next((s for s in catalog.systems() if not s.governance), None)
        if bare is None:
            self.skipTest("every catalogued system states a governance rule")
        namespace: dict = {}
        exec(compile(bare.scaffold(), "<scaffold>", "exec"), namespace)
        self.assertEqual(namespace["blueprint"]().declared, ())


class TestTheRegistrationBlock(unittest.TestCase):
    """The one step where a rule could be reworded by hand."""

    def exec_registration(self, system) -> RunnableSystem:
        namespace = {"Mechanism": Mechanism, "RunnableSystem": RunnableSystem}
        exec(compile(system.registration(), "<registration>", "exec"),
             namespace)
        return next(v for v in namespace.values()
                    if isinstance(v, RunnableSystem))

    def test_all_forty_execute(self):
        for system in catalog.systems():
            with self.subTest(system.slug):
                self.exec_registration(system)

    def test_the_rules_survive_wrapping_character_for_character(self):
        """Rules are wrapped across lines as adjacent literals."""
        for system in catalog.systems():
            with self.subTest(system.slug):
                built = self.exec_registration(system)
                self.assertEqual([m.rule for m in built.rules],
                                 list(system.governance))

    def test_a_long_rule_really_is_wrapped(self):
        """Otherwise the previous test proves nothing about wrapping."""
        longest = max(catalog.systems(),
                      key=lambda s: max((len(r) for r in s.governance),
                                        default=0))
        self.assertGreater(max(len(r) for r in longest.governance), 90)
        lines = longest.registration().splitlines()
        self.assertTrue(any(len(line) <= 74 for line in lines))
        self.assertTrue(all(len(line) <= 90 for line in lines),
                        "a registration line is too long to read")

    def test_no_mechanism_is_pre_filled(self):
        """Generating a mechanism would be generating a false claim."""
        for system in catalog.systems():
            with self.subTest(system.slug):
                built = self.exec_registration(system)
                self.assertTrue(all(m.mechanism == "" for m in built.rules))
                self.assertEqual(built.enforced, ())

    def test_the_slug_matches_the_catalogue(self):
        for system in catalog.systems():
            with self.subTest(system.slug):
                self.assertEqual(self.exec_registration(system).slug,
                                 system.slug)

    def test_it_says_an_empty_mechanism_is_allowed(self):
        text = catalog.get(SAMPLE).registration()
        self.assertIn("not kept", text)
        self.assertIn("_REGISTRY", text)


class TestTheCommandLine(unittest.TestCase):
    def cli(self, *argv):
        import io
        from contextlib import redirect_stderr, redirect_stdout

        from atlas.cli import main

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = main(list(argv))
            except SystemExit as exit_code:
                code = int(exit_code.code or 0)
        return code, out.getvalue() + err.getvalue()

    def test_registration_prints_and_exits_zero(self):
        code, output = self.cli("catalog", SAMPLE, "--registration")
        self.assertEqual(code, 0)
        self.assertIn("RunnableSystem(", output)
        self.assertIn("Mechanism(", output)

    def test_scaffold_still_works_and_is_not_the_registration(self):
        code, output = self.cli("catalog", SAMPLE, "--scaffold")
        self.assertEqual(code, 0)
        self.assertIn("def build(", output)
        self.assertNotIn("RunnableSystem(", output)


class TestEveryScaffoldStillRuns(unittest.TestCase):
    """All 40 in a subprocess, now printing a blueprint listing too."""

    def test_all_forty_run_and_list_their_outcomes(self):
        import tempfile

        failures = []
        with tempfile.TemporaryDirectory() as tmp:
            for system in catalog.systems():
                workspace = Path(tmp) / system.slug
                path = Path(tmp) / f"{system.slug.replace('-', '_')}.py"
                path.write_text(system.scaffold(workspace=str(workspace)),
                                encoding="utf-8")
                done = subprocess.run([sys.executable, str(path)],
                                      capture_output=True, text=True,
                                      env=child_env())
                if done.returncode != 0:
                    failures.append((system.slug, done.stderr.strip()[-200:]))
                elif system.governance and "declared outcomes" not in done.stdout:
                    failures.append((system.slug, "printed no blueprint"))
        self.assertEqual(failures, [], f"{len(failures)} scaffolds failed")


if __name__ == "__main__":
    unittest.main()
