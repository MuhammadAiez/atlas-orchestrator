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

import ast
import dataclasses
import subprocess
import sys
import unittest
from pathlib import Path

from atlas import Risk, Step, catalog
from atlas import systems as systems_module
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


class TestTheGeneratorTeachesWhatEnforcedMeans(unittest.TestCase):
    """The generator is held to the definition of enforced, field by field.

    Stage 14 changed ``Mechanism.implemented`` from ``bool(self.mechanism)``
    to ``bool(self.mechanism and self.evidence)`` and left this generator
    emitting only the mechanism slot. A contributor who followed it exactly,
    filling in the one slot it offered, produced rules that silently
    reported unmet - the documented path to adopting a system could no
    longer reach "enforced" at all.

    Nothing above caught it. Those tests check the generated entry's shape:
    that it executes, that rules survive wrapping character for character,
    that no mechanism is pre-filled. None of them asks whether *following*
    it can succeed. That is the same defect as the approver wired open in
    this module's own docstring: the code handed to adopters is the one
    place the library's rules were not applied to themselves.

    So these do not hard-code ``evidence``. They read which fields
    ``implemented`` consults and require the generator to teach each one,
    so a requirement added to that property later fails this suite until
    onboarding mentions it.
    """

    #: A value truthy enough to satisfy ``implemented``, by field type.
    #: A field of some new type raises rather than passing quietly.
    #:
    #: Keyed by the annotation's outermost type, matched exactly. Matching
    #: a substring instead let ``"str"`` hit ``tuple[str, ...]``, so
    #: deleting the tuple filler handed ``evidence`` a string, which is
    #: truthy, and the mutant that removed it survived.
    FILLERS = {
        "str": "the policy gate refuses it before the tool body runs",
        "tuple": ("Policy.evaluate",),
    }

    def fields_implemented_reads(self) -> set[str]:
        """The ``self.X`` reads inside ``Mechanism.implemented``."""
        tree = ast.parse(Path(systems_module.__file__).read_text(
            encoding="utf-8"))
        owner = next(node for node in ast.walk(tree)
                     if isinstance(node, ast.ClassDef)
                     and node.name == "Mechanism")
        prop = next(node for node in owner.body
                    if isinstance(node, ast.FunctionDef)
                    and node.name == "implemented")
        return {node.attr for node in ast.walk(prop)
                if isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "self"}

    def filler_for(self, name: str) -> object:
        field = next(f for f in dataclasses.fields(Mechanism)
                     if f.name == name)
        outermost = str(field.type).split("[")[0].strip()
        if outermost in self.FILLERS:
            return self.FILLERS[outermost]
        raise AssertionError(
            f"Mechanism.implemented now reads {name!r}, whose type "
            f"{field.type!r} this test has no filler for. Add one, and "
            f"check that the registration generator teaches the field.")

    def test_the_fields_are_discoverable_and_real(self):
        """If this breaks, the tests below are measuring nothing."""
        fields = self.fields_implemented_reads()
        self.assertTrue(fields, "found no self.X reads in implemented")
        known = {f.name for f in dataclasses.fields(Mechanism)}
        self.assertTrue(fields <= known, f"{fields - known} are not fields")

    def test_each_field_is_separately_required(self):
        """Every field ``implemented`` reads has to carry its own weight.

        Otherwise the generator could teach a field that makes no
        difference, and the test below would pass on a coincidence.
        """
        fields = self.fields_implemented_reads()
        filled = {name: self.filler_for(name) for name in fields}
        self.assertTrue(Mechanism("A rule.", **filled).implemented)
        for name in fields:
            with self.subTest(name):
                less = dict(filled)
                less[name] = type(filled[name])()      # "" or ()
                self.assertFalse(
                    Mechanism("A rule.", **less).implemented,
                    f"{name} is read by implemented but leaving it empty "
                    f"still reports the rule as enforced")

    def test_the_generated_entry_documents_every_field_it_needs(self):
        """The author is told about each one, in prose rather than syntax.

        This read the whole generated text at first, which made it almost
        unfailable: the emitted ``evidence=()`` slot contains the word
        "evidence", so the assertion held however wrong the explanation
        was. A mutation that gutted the explanatory comment survived.

        Only the comment lines are searched now, so a generator that adds
        a slot and explains nothing fails. What this cannot check is
        whether the explanation is *correct* - that rests on the behaviour
        test below, which fills the slots in and requires the result to
        reach enforced.
        """
        text = catalog.get(SAMPLE).registration()
        comments = "\n".join(line for line in text.splitlines()
                             if line.lstrip().startswith("#"))
        self.assertTrue(comments.strip(), "the generator explains nothing")
        for name in self.fields_implemented_reads():
            with self.subTest(name):
                self.assertIn(
                    name, comments,
                    f"a rule is not enforced without {name!r}, and the "
                    f"comments the generator prints never explain it")

    def test_filling_in_the_generated_slots_reaches_enforced(self):
        """The whole point: following the generator can succeed.

        Both slots are replaced by the exact text the generator emits, so
        if either slot is reworded without this test being revisited, the
        substitution stops matching and the assertions below fail rather
        than passing on unmodified text.
        """
        system = catalog.get(SAMPLE)
        text = system.registration()
        filled, swaps = text, 0
        for slot, value in (
                ('"",         # <- the mechanism that keeps it',
                 '"the policy gate refuses it before the tool body runs",'),
                ("evidence=()),  # <- the callables it rests on",
                 'evidence=("Policy.evaluate",)),')):
            self.assertIn(slot, text, "the generator's slot text moved")
            swaps += filled.count(slot)
            filled = filled.replace(slot, value)
        self.assertEqual(swaps, 2 * len(system.governance))

        namespace = {"Mechanism": Mechanism, "RunnableSystem": RunnableSystem}
        exec(compile(filled, "<filled>", "exec"), namespace)
        built = next(v for v in namespace.values()
                     if isinstance(v, RunnableSystem))
        self.assertEqual(len(built.enforced), len(built.rules))
        self.assertEqual(built.unmet, ())

    def test_neither_slot_is_pre_filled(self):
        """Generated evidence would be a false claim the suite then checks.

        A generated mechanism is a false claim on the page; generated
        evidence is worse, because tests/test_mechanisms_run.py would take
        it to a real run and report the author's rule as enforced on the
        strength of a name the generator chose.
        """
        for system in catalog.systems():
            with self.subTest(system.slug):
                namespace = {"Mechanism": Mechanism,
                             "RunnableSystem": RunnableSystem}
                exec(compile(system.registration(), "<registration>", "exec"),
                     namespace)
                built = next(v for v in namespace.values()
                             if isinstance(v, RunnableSystem))
                for rule in built.rules:
                    self.assertEqual(rule.mechanism, "")
                    self.assertEqual(rule.evidence, ())
                self.assertEqual(built.enforced, ())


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
