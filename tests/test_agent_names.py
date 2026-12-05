"""Agent names on the bus, and the one that was silently taken.

Agents are addressed by name. The runtime's own orchestrator answers to
"orchestrator", and nothing stopped a caller registering a worker under the
same name. The result was not an error:

    [ok ] orchestrator/mediate: None

The step reported success with its output silently dropped, because the
reply went to whichever agent was listening. With more workers registered
it became worse - the run timed out waiting for itself and reported a
failure with no cause a reader could act on.

This was found by adopting the fifth catalogued system. Four of the forty
systems in the catalogue name an agent "Orchestrator", so the scaffold
generator had been handing that name out, and one of the four matched it
exactly.

A run that reports ok and drops a result is the worst failure this library
can have: every other mechanism here is a check whose answer someone
trusts. So the name is refused at registration, where there is still
someone to tell.
"""
from __future__ import annotations

import re
import unittest

from atlas import Atlas, Policy, Risk, Step, catalog
from atlas.runtime import ORCHESTRATOR_NAME
from tests.helpers import temp_workspace


class TestTheReservedName(unittest.TestCase):
    def test_a_worker_cannot_take_the_orchestrator_name(self):
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace, policy=Policy(workspace=workspace))
            try:
                with self.assertRaises(ValueError) as caught:
                    atlas.worker(ORCHESTRATOR_NAME, capability="anything")
                self.assertIn("reserved", str(caught.exception))
            finally:
                atlas.close()

    def test_a_supervisor_cannot_either(self):
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace, policy=Policy(workspace=workspace))
            try:
                atlas.worker("w", capability="c")
                with self.assertRaises(ValueError) as caught:
                    atlas.supervisor(ORCHESTRATOR_NAME, {"c": "w"})
                self.assertIn("reserved", str(caught.exception))
            finally:
                atlas.close()

    def test_the_error_says_what_to_do_instead(self):
        """A refusal that leaves someone stuck is only half a mechanism."""
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace, policy=Policy(workspace=workspace))
            try:
                with self.assertRaises(ValueError) as caught:
                    atlas.worker(ORCHESTRATOR_NAME, capability="orchestrator")
                message = str(caught.exception)
                self.assertIn("_role", message)
                self.assertIn("capability", message)
            finally:
                atlas.close()

    def test_the_capability_is_not_reserved_only_the_name(self):
        """The collision is on the bus address, so scoping is unaffected."""
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace, policy=Policy(workspace=workspace))
            try:
                atlas.tool("t", lambda: {"ok": True},
                           capabilities=ORCHESTRATOR_NAME, risk=Risk.LOW)
                atlas.worker("orchestrator_role", capability=ORCHESTRATOR_NAME)
                atlas.plan([Step(ORCHESTRATOR_NAME, "t", {}, label="one")])
                result = atlas.run("probe")
                self.assertTrue(result.ok)
                self.assertEqual(result.results[0].output, {"ok": True})
            finally:
                atlas.close()


class TestTheRegressionItself(unittest.TestCase):
    """The shape of the original failure, so it cannot come back quietly."""

    def plan_two_steps(self, orchestrator_worker_name: str, workers: int):
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace,
                          policy=Policy(workspace=workspace))
            try:
                atlas.tool("first", lambda x: {"got": x},
                           capabilities="orchestrator", risk=Risk.LOW)
                atlas.tool("second", lambda x: {"got2": x},
                           capabilities="auditor", risk=Risk.LOW)
                atlas.worker(orchestrator_worker_name,
                             capability="orchestrator")
                atlas.worker("auditor", capability="auditor")
                for n in range(workers):
                    atlas.worker(f"filler{n}", capability=f"filler{n}")
                atlas.plan([Step("orchestrator", "first", {"x": 1}, label="a"),
                            Step("auditor", "second", {"x": 2}, label="b")])
                result = atlas.run("probe")
                return [(r.step.action, r.ok, r.output) for r in result.results]
            finally:
                atlas.close()

    def test_a_safe_name_carries_both_outputs(self):
        """What the broken case should have looked like."""
        self.assertEqual(
            self.plan_two_steps("orchestrator_role", workers=10),
            [("first", True, {"got": 1}), ("second", True, {"got2": 2})])

    def test_the_broken_case_is_now_unreachable(self):
        """It raises at registration rather than dropping a result."""
        with self.assertRaises(ValueError):
            self.plan_two_steps(ORCHESTRATOR_NAME, workers=10)


class TestNoDuplicateNamesAtAll(unittest.TestCase):
    """The same silent misroute was reachable three other ways."""

    def test_two_workers_cannot_share_a_name(self):
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace, policy=Policy(workspace=workspace))
            try:
                atlas.worker("w", capability="a")
                with self.assertRaises(ValueError):
                    atlas.worker("w", capability="b")
            finally:
                atlas.close()

    def test_a_worker_cannot_take_a_supervisor_name(self):
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace, policy=Policy(workspace=workspace))
            try:
                atlas.worker("w", capability="a")
                atlas.supervisor("s", {"a": "w"})
                with self.assertRaises(ValueError):
                    atlas.worker("s", capability="b")
            finally:
                atlas.close()

    def test_a_supervisor_cannot_take_a_worker_name(self):
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace, policy=Policy(workspace=workspace))
            try:
                atlas.worker("w", capability="a")
                with self.assertRaises(ValueError):
                    atlas.supervisor("w", {"a": "w"})
            finally:
                atlas.close()


class TestTheScaffoldDoesNotHandOutTheName(unittest.TestCase):
    """Generated code must not offer a name the runtime refuses."""

    def agent_worker_names(self, source: str) -> list[str]:
        return re.findall(r"atlas\.worker\('([^']+)'", source)

    def test_no_scaffold_emits_the_reserved_name(self):
        for system in catalog.systems():
            with self.subTest(system.slug):
                self.assertNotIn(ORCHESTRATOR_NAME,
                                 self.agent_worker_names(system.scaffold()))

    def test_the_systems_that_would_have_are_renamed_and_say_why(self):
        """Four catalogued systems name an agent Orchestrator."""
        affected = [s for s in catalog.systems()
                    if any(a.name.lower() == ORCHESTRATOR_NAME
                           for a in s.agents)]
        self.assertEqual(len(affected), 4)
        exact = [s for s in affected
                 if any(a.name == ORCHESTRATOR_NAME for a in s.agents)]
        self.assertTrue(exact, "expected at least one exact-case collision")
        for system in exact:
            with self.subTest(system.slug):
                source = system.scaffold()
                self.assertIn(f"{ORCHESTRATOR_NAME}_role",
                              self.agent_worker_names(source))
                self.assertIn("Renamed", source)

    def test_the_renamed_worker_keeps_its_capability(self):
        """Renaming the agent must not move it off its capability."""
        system = next(s for s in catalog.systems()
                      if any(a.name == ORCHESTRATOR_NAME for a in s.agents))
        line = next(l for l in system.scaffold().splitlines()
                    if f"'{ORCHESTRATOR_NAME}_role'" in l)
        self.assertIn(f"capability='{ORCHESTRATOR_NAME}'", line)


if __name__ == "__main__":
    unittest.main()


class TestThePublicSignaturesResolve(unittest.TestCase):
    """A public annotation that cannot be resolved is a broken signature.

    ``Approver`` was a type alias with a quoted tail, so the quoted part
    was evaluated in whichever module used it rather than where it was
    written. ``typing.get_type_hints(Atlas.__init__)`` raised NameError
    for ``Awaitable`` - on the constructor, which every caller touches.
    """

    def test_get_type_hints_works_on_the_public_api(self):
        import typing

        from atlas.governor import Governor
        for target in (Atlas.__init__, Atlas.worker, Atlas.supervisor,
                       Atlas.approver.fget, Governor.__init__):
            with self.subTest(getattr(target, "__qualname__", target)):
                typing.get_type_hints(target)

    def test_the_approver_property_reaches_the_governor(self):
        """Setting it on Atlas must change the gate that actually decides."""
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace, policy=Policy(workspace=workspace))
            try:
                self.assertIsNone(atlas.approver)
                gate = lambda action, risk, args: True
                atlas.approver = gate
                self.assertIs(atlas.governor.approver, gate)
                self.assertIs(atlas.approver, gate)
            finally:
                atlas.close()
