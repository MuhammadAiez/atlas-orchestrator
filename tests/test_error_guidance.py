"""What an error message says to do next.

Every exception this library raises carries a message. Counted across
``atlas/``, 49 raise sites carry one and 5 said what to do about it. The
other 44 stated the fault and stopped there.

Most of them are right to. ``BudgetExceeded("run exceeded 60s")`` has no
"instead" to offer; neither has a tool that ran and raised, nor a planner
error over a reply a model got wrong. Guidance belongs where the developer
made a mistake while wiring their own system up and could have done
something differently - ten such sites, which is what this file covers.

The claim per case is specific and falsifiable: the message must name the
call to make instead, and that call must exist. Guidance that rots when an
API is renamed is worse than none, so the last test resolves every API name
the messages mention against the real objects.
"""
from __future__ import annotations

import unittest

from atlas import Atlas, Policy, Risk, Step
from atlas.blueprint import Blueprint
from atlas.healing import Checkpoint
from atlas.model import AgentMessage
from atlas.runtime import _init_keywords
from atlas.tools import ToolRegistry
from tests.helpers import temp_workspace


def runtime(workspace):
    atlas = Atlas(workspace=workspace)
    atlas.tool("count_words", lambda text: {"n": len(text.split())})
    atlas.tool("send_email", lambda to: {"sent": to}, risk=Risk.HIGH)
    atlas.worker("analyst", capability="analysis")
    atlas.supervisor("research", {"analysis": "analyst"})
    return atlas


class TestRegistrationCollisions(unittest.TestCase):
    def test_a_taken_worker_name_says_to_rename_and_why(self):
        with temp_workspace() as workspace:
            atlas = runtime(workspace)
            try:
                with self.assertRaises(ValueError) as caught:
                    atlas.worker("analyst", capability="other")
                message = str(caught.exception)
            finally:
                atlas.close()
        self.assertIn("analyst", message)
        self.assertIn("inbox", message, "says what a name is for")
        self.assertIn("capability=", message, "names the knob to use instead")

    def test_a_taken_supervisor_name_says_to_rename(self):
        with temp_workspace() as workspace:
            atlas = runtime(workspace)
            try:
                with self.assertRaises(ValueError) as caught:
                    atlas.supervisor("research", {})
                message = str(caught.exception)
            finally:
                atlas.close()
        self.assertIn("its own name", message)

    def test_a_taken_tool_name_says_why_replacing_is_refused(self):
        with temp_workspace() as workspace:
            atlas = runtime(workspace)
            try:
                with self.assertRaises(ValueError) as caught:
                    atlas.tool("count_words", lambda text: {"n": 0})
                message = str(caught.exception)
            finally:
                atlas.close()
        self.assertIn("already calls", message,
                      "the reason is the plans that exist, not tidiness")
        self.assertIn("own name", message)


class TestRoutingToNobody(unittest.TestCase):
    def test_the_message_names_the_call_and_lists_what_is_registered(self):
        with temp_workspace() as workspace:
            atlas = runtime(workspace)
            try:
                with self.assertRaises(ValueError) as caught:
                    atlas.route("writing", "scribe")
                message = str(caught.exception)
            finally:
                atlas.close()
        self.assertIn("atlas.worker('scribe', capability='writing')", message,
                      "the exact call, with both arguments filled in")
        self.assertIn("analyst", message, "lists what is registered")
        self.assertIn("research", message)

    def test_it_says_so_when_nothing_is_registered_at_all(self):
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace)
            try:
                with self.assertRaises(ValueError) as caught:
                    atlas.route("writing", "scribe")
                message = str(caught.exception)
            finally:
                atlas.close()
        self.assertIn("nothing", message,
                      "an empty list reads as a formatting bug; say it")
        self.assertNotIn("[]", message)


class TestUnknownTool(unittest.TestCase):
    """Three different answers, because three different mistakes."""

    def registry(self):
        registry = ToolRegistry()
        registry.register("count_words", lambda text: None)
        registry.register("send_email", lambda to: None)
        return registry

    def test_a_typo_gets_the_near_match_and_nothing_else(self):
        with self.assertRaises(Exception) as caught:
            self.registry().get("count_word")
        message = str(caught.exception)
        self.assertIn("count_words", message)
        self.assertNotIn("register(", message,
                         "the tool exists; telling them to register it too "
                         "is contradictory advice")

    def test_an_unrecognisable_name_gets_the_list_and_the_call(self):
        with self.assertRaises(Exception) as caught:
            self.registry().get("zzz")
        message = str(caught.exception)
        self.assertIn("count_words", message, "lists what is registered")
        self.assertIn("registry.register('zzz', fn)", message)

    def test_an_empty_registry_says_that_instead_of_listing_nothing(self):
        with self.assertRaises(Exception) as caught:
            ToolRegistry().get("anything")
        message = str(caught.exception)
        self.assertIn("No tools are registered yet", message)

    def test_a_long_registry_is_truncated_with_a_count(self):
        registry = ToolRegistry()
        for index in range(14):
            registry.register(f"tool_{index:02d}", lambda: None)
        with self.assertRaises(Exception) as caught:
            registry.get("zzz")
        message = str(caught.exception)
        self.assertIn("and 4 more", message)
        self.assertNotIn("tool_13", message, "the tail is counted, not listed")


class TestMessagesAndCheckpoints(unittest.TestCase):
    def test_a_missing_sender_says_why_the_bus_needs_one(self):
        with self.assertRaises(ValueError) as caught:
            AgentMessage(kind="task", sender="")
        message = str(caught.exception)
        self.assertIn("sender=", message)
        self.assertIn("its own message", message,
                      "the reason is broadcast delivery, not validation")

    def test_restoring_nothing_names_the_call_that_was_missed(self):
        with self.assertRaises(RuntimeError) as caught:
            Checkpoint().restore()
        message = str(caught.exception)
        self.assertIn("save(state)", message)
        self.assertIn(".exists", message, "names the guard to test instead")


class TestBlueprintMisuse(unittest.TestCase):
    def test_an_unnamed_outcome_says_what_a_name_is_for(self):
        with self.assertRaises(Exception) as caught:
            Blueprint().declare("   ")
        self.assertIn("hold()", str(caught.exception))

    def test_a_twice_declared_outcome_says_how_to_tell_them_apart(self):
        blueprint = Blueprint()
        blueprint.declare("the gate refused it")
        with self.assertRaises(Exception) as caught:
            blueprint.declare("the gate refused it")
        self.assertIn("which of them failed", str(caught.exception))

    def test_a_twice_answered_outcome_offers_both_readings(self):
        blueprint = Blueprint()
        blueprint.declare("the gate refused it")
        blueprint.hold("the gate refused it", True)
        with self.assertRaises(Exception) as caught:
            blueprint.hold("the gate refused it", False)
        message = str(caught.exception)
        self.assertIn("declare it as its own outcome", message)
        self.assertIn("answer it once", message)

    def test_an_undeclared_outcome_already_said_what_to_do(self):
        """This one needed no change. Pinned so it is not lost."""
        with self.assertRaises(Exception) as caught:
            Blueprint().hold("never declared", True)
        self.assertIn("declare it before the run", str(caught.exception))


class TestDeadConfigurationKnobs(unittest.TestCase):
    """``atlas.approver = gate`` bound an attribute nothing read.

    The gate looked replaced and the old one kept deciding. ``approver`` is
    a property now, and ``echo`` was given one too, but the shape belongs to
    every constructor keyword that is not also an attribute - so the shape
    is refused rather than each case of it as it turns up.
    """

    def test_assigning_a_construction_time_keyword_raises(self):
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace)
            try:
                for knob in ("memory_path", "audit_dir", "budget",
                             "workspace"):
                    with self.subTest(knob=knob):
                        with self.assertRaises(AttributeError) as caught:
                            setattr(atlas, knob, "anything")
                        message = str(caught.exception)
                        self.assertIn(f"{knob}=", message,
                                      "names the way that does work")
                        self.assertIn("Atlas(", message)
            finally:
                atlas.close()

    def test_every_constructor_keyword_is_an_attribute_or_refused(self):
        """The property this file exists to hold, for all of them at once.

        Read off the signature, so a keyword added later is covered without
        anyone remembering to extend this test.
        """
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace)
            try:
                for keyword in sorted(_init_keywords()):
                    with self.subTest(keyword=keyword):
                        readable = (keyword in atlas.__dict__
                                    or hasattr(type(atlas), keyword))
                        if readable:
                            continue
                        with self.assertRaises(AttributeError):
                            setattr(atlas, keyword, "anything")
            finally:
                atlas.close()

    def test_a_system_may_still_stash_its_own_collaborators(self):
        """Four catalogued systems do this. The guard must not reach them."""
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace)
            try:
                atlas.hub = object()
                atlas.spool = object()
                atlas.anything_at_all = 1
                self.assertEqual(atlas.anything_at_all, 1)
            finally:
                atlas.close()

    def test_echo_now_reaches_both_places_it_lives(self):
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace, echo=False)
            try:
                self.assertFalse(atlas.echo)
                atlas.echo = True
                self.assertTrue(atlas.audit.echo, "the sink prints")
                self.assertTrue(atlas.governor.echo, "and so does the gate")
                self.assertTrue(atlas.echo, "and reading it back agrees")
            finally:
                atlas.close()

    def test_a_policy_assigned_later_is_the_one_that_decides(self):
        """It was not. An action the new policy denied still ran."""
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace)
            ran = []
            atlas.tool("wipe", lambda: ran.append(1))
            atlas.worker("w", capability="c")
            try:
                atlas.plan([Step("c", "wipe", {})])
                self.assertTrue(atlas.run("before").ok)
                atlas.policy = Policy(deny_prefixes=("wipe",))
                after = atlas.run("after")
                self.assertFalse(after.ok)
                self.assertIn("deny list", str(after.results[-1].error))
                self.assertEqual(ran, [1])
                self.assertEqual(atlas.policy.workspace, atlas.workspace,
                                 "and it is contained as the first one was")
            finally:
                atlas.close()

    def test_approver_still_reaches_the_governor(self):
        """The case that started this. Covered elsewhere; pinned here too."""
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace)
            try:
                def gate(action, risk, args):
                    return False
                atlas.approver = gate
                self.assertIs(atlas.governor.approver, gate)
            finally:
                atlas.close()


class TestTheAdviceStillResolves(unittest.TestCase):
    """Every API name the messages mention must exist.

    Guidance that rots when something is renamed is worse than silence: it
    sends the reader somewhere that is not there. These are the names the
    ten messages above name, resolved against the real objects.
    """

    def test_named_apis_exist(self):
        cases = [
            (Atlas, "worker"),
            (Atlas, "supervisor"),
            (Atlas, "tool"),
            (Atlas, "route"),
            (Atlas, "echo"),
            (Atlas, "approver"),
            (ToolRegistry, "register"),
            (Checkpoint, "save"),
            (Checkpoint, "exists"),
            (Blueprint, "declare"),
            (Blueprint, "hold"),
        ]
        for owner, attribute in cases:
            with self.subTest(name=f"{owner.__name__}.{attribute}"):
                self.assertTrue(hasattr(owner, attribute),
                                f"a message tells the reader to use "
                                f"{owner.__name__}.{attribute}, which is gone")

    def test_capability_is_really_a_worker_keyword(self):
        """The worker message says to pass ``capability=``."""
        import inspect
        self.assertIn("capability",
                      inspect.signature(Atlas.worker).parameters)

    def test_sender_is_really_a_message_field(self):
        import dataclasses
        fields = {f.name for f in dataclasses.fields(AgentMessage)}
        self.assertIn("sender", fields)


if __name__ == "__main__":
    unittest.main()
