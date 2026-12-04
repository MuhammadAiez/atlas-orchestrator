"""Unit tests for the policy engine."""
import os
import unittest
from pathlib import Path

from atlas.model import Decision, Risk
from atlas.policy import Policy
from tests.helpers import temp_workspace


class TestPolicy(unittest.TestCase):
    def setUp(self):
        self.ws = Path(__file__).resolve().parent
        self.policy = Policy(
            risk_ceiling=Risk.HIGH,
            approval_at=Risk.HIGH,
            deny_prefixes=("delete_records",),
            deny_patterns=(r"rm\s+-rf",),
            workspace=self.ws,
        )

    def test_allows_low_risk(self):
        decision, _ = self.policy.evaluate("count_words", Risk.LOW, {"text": "hi"})
        self.assertIs(decision, Decision.ALLOW)

    def test_deny_prefix(self):
        decision, reason = self.policy.evaluate("delete_records", Risk.LOW, {})
        self.assertIs(decision, Decision.DENY)
        self.assertIn("deny list", reason)

    def test_deny_prefix_matches_namespace(self):
        decision, _ = self.policy.evaluate("delete_records.all", Risk.LOW, {})
        self.assertIs(decision, Decision.DENY)

    def test_risk_ceiling_blocks_critical(self):
        decision, reason = self.policy.evaluate("wipe", Risk.CRITICAL, {})
        self.assertIs(decision, Decision.DENY)
        self.assertIn("ceiling", reason)

    def test_deny_pattern_on_arguments(self):
        decision, reason = self.policy.evaluate(
            "shell", Risk.LOW, {"cmd": "rm -rf /"})
        self.assertIs(decision, Decision.DENY)
        self.assertIn("pattern", reason)

    def test_path_containment(self):
        outside = str(Path.home() / "elsewhere.txt")
        decision, reason = self.policy.evaluate("read", Risk.LOW, {"path": outside})
        self.assertIs(decision, Decision.DENY)
        self.assertIn("outside workspace", reason)

    def test_path_inside_workspace_allowed(self):
        decision, _ = self.policy.evaluate(
            "read", Risk.LOW, {"path": str(self.ws / "notes.txt")})
        self.assertIs(decision, Decision.ALLOW)

    def test_relative_path_resolves_inside(self):
        decision, _ = self.policy.evaluate("read", Risk.LOW, {"path": "notes.txt"})
        self.assertIs(decision, Decision.ALLOW)

    def test_approval_threshold(self):
        decision, reason = self.policy.evaluate("send_email", Risk.HIGH, {})
        self.assertIs(decision, Decision.REQUIRE_APPROVAL)
        self.assertIn("approval", reason)

    def test_allow_list_is_enforced(self):
        policy = Policy(allow_prefixes=("count",))
        allowed, _ = policy.evaluate("count_words", Risk.LOW, {})
        denied, reason = policy.evaluate("send_email", Risk.LOW, {})
        self.assertIs(allowed, Decision.ALLOW)
        self.assertIs(denied, Decision.DENY)
        self.assertIn("allow list", reason)

    def test_without_workspace_no_containment(self):
        """A policy with no root has nothing to contain against.

        This is only safe because ``Atlas`` binds its own workspace into any
        policy that lacks one - see ``test_runtime.TestContainmentWiring``.
        """
        policy = Policy()
        decision, _ = policy.evaluate("read", Risk.LOW, {"path": "/etc/passwd"})
        self.assertIs(decision, Decision.ALLOW)


class TestRequiresApproval(unittest.TestCase):
    """``needs_approval`` must ask a human, not refuse outright.

    Regression: the flag was implemented by coercing the tool's risk to
    ``critical``, which collided with ``risk_ceiling`` - evaluated earlier. So
    under every default and near-default policy a tool marked
    ``needs_approval=True`` was DENIED and the approver was never called. The
    only configuration where it worked was ``risk_ceiling=CRITICAL``, i.e.
    ``Policy.permissive()``, documented as local experiments only.

    Risk and approval are separate axes now, and approval still comes last, so
    the flag cannot be used to get past anything.
    """

    def setUp(self):
        self._ctx = temp_workspace()
        self.root = self._ctx.__enter__().resolve()
        self.addCleanup(lambda: self._ctx.__exit__(None, None, None))

    def test_flagged_low_risk_action_asks_for_approval(self):
        policy = Policy(workspace=self.root)
        decision, reason = policy.evaluate(
            "publish", Risk.LOW, {}, requires_approval=True)
        self.assertIs(decision, Decision.REQUIRE_APPROVAL)
        self.assertIn("always requires approval", reason)

    def test_default_ceiling_no_longer_refuses_it(self):
        """The exact case that was broken: defaults, low-risk tool, flagged."""
        policy = Policy(workspace=self.root)
        self.assertIs(policy.risk_ceiling, Risk.HIGH)
        decision, _ = policy.evaluate(
            "publish", Risk.LOW, {}, requires_approval=True)
        self.assertIsNot(decision, Decision.DENY)

    def test_unflagged_action_below_the_threshold_is_untouched(self):
        policy = Policy(workspace=self.root)
        decision, _ = policy.evaluate("publish", Risk.LOW, {})
        self.assertIs(decision, Decision.ALLOW)

    def test_cannot_approve_past_a_protection(self):
        """Approval is a question; the earlier rules are refusals."""
        protections = {
            "denylist": (
                Policy(workspace=self.root, deny_prefixes=("publish",)),
                "publish", Risk.LOW, {}),
            "deny pattern": (
                Policy(workspace=self.root, deny_patterns=(r"rm\s+-rf",)),
                "shell", Risk.LOW, {"cmd": "rm -rf /"}),
            "risk ceiling": (
                Policy(workspace=self.root), "publish", Risk.CRITICAL, {}),
            "containment": (
                Policy(workspace=self.root), "publish", Risk.LOW,
                {"path": "a/../../../etc/passwd"}),
            "allow list": (
                Policy(workspace=self.root, allow_prefixes=("count",)),
                "publish", Risk.LOW, {}),
        }
        for label, (policy, action, risk, args) in protections.items():
            with self.subTest(protection=label):
                decision, _ = policy.evaluate(
                    action, risk, args, requires_approval=True)
                self.assertIs(decision, Decision.DENY)

    def test_risk_and_approval_are_independent(self):
        policy = Policy(workspace=self.root)
        # High risk already needs approval by threshold, flag or not.
        self.assertIs(
            policy.evaluate("email", Risk.HIGH, {})[0],
            Decision.REQUIRE_APPROVAL)
        # Critical is refused by the ceiling, flag or not.
        for flag in (False, True):
            with self.subTest(requires_approval=flag):
                self.assertIs(
                    policy.evaluate("wipe", Risk.CRITICAL, {},
                                    requires_approval=flag)[0],
                    Decision.DENY)


class TestPathContainment(unittest.TestCase):
    """Traversal must be collapsed, not prefix-matched.

    Regression: ``_looks_like_path`` once tested only the first characters of a
    string, so any relative path carrying ``..`` in the middle
    (``notes/../../../etc/passwd``) was never examined and policy returned
    ALLOW for a write outside the workspace.
    """

    def setUp(self):
        self._ctx = temp_workspace()
        self.root = self._ctx.__enter__().resolve()
        self.policy = Policy(workspace=self.root)

    def tearDown(self):
        self._ctx.__exit__(None, None, None)

    def _decide(self, value):
        return self.policy.evaluate("write_note", Risk.LOW, {"path": value})[0]

    def test_embedded_traversal_is_denied(self):
        for value in (
            "notes/../../../../etc/passwd",
            "a/b/../../../../../../etc/passwd",
            "sub/../../outside.txt",
            "./sub/../../outside.txt",
            "deep/nested/dir/../../../../escape",
        ):
            with self.subTest(value=value):
                self.assertIs(self._decide(value), Decision.DENY)

    def test_leading_traversal_still_denied(self):
        for value in ("../../etc/passwd", "/etc/passwd", ".."):
            with self.subTest(value=value):
                self.assertIs(self._decide(value), Decision.DENY)

    def test_traversal_that_stays_inside_is_allowed(self):
        for value in ("sub/../notes.md", "./notes.md", "a/b/../c.txt", "notes.md"):
            with self.subTest(value=value):
                self.assertIs(self._decide(value), Decision.ALLOW)

    def test_nul_byte_is_denied(self):
        self.assertIs(self._decide("notes\x00.md"), Decision.DENY)

    def test_prose_is_not_mistaken_for_a_path(self):
        """Containment must not deny ordinary arguments."""
        for value in (
            "the meeting ran long",
            "hello there",
            "wait... what",
            "user@example.com",
            "and/or",
            "x" * 5000,
        ):
            with self.subTest(value=value):
                decision, reason = self.policy.evaluate(
                    "note", Risk.LOW, {"text": value})
                self.assertIs(decision, Decision.ALLOW, reason)

    def test_nested_arguments_are_walked(self):
        decision, _ = self.policy.evaluate(
            "write", Risk.LOW,
            {"files": [{"path": "ok.md"}, {"path": "a/../../../escape"}]})
        self.assertIs(decision, Decision.DENY)

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks unavailable")
    def test_symlink_out_of_the_workspace_is_denied(self):
        with temp_workspace() as outside:
            link = self.root / "link"
            try:
                os.symlink(outside.resolve(), link)
            except (OSError, NotImplementedError):
                self.skipTest("cannot create symlinks here")
            self.assertIs(self._decide("link/secret.txt"), Decision.DENY)

    def test_workspace_accepts_a_string(self):
        """``Policy(workspace=".")`` is what the README shows; it must work."""
        policy = Policy(workspace=str(self.root))
        self.assertEqual(policy.workspace, self.root)
        decision, _ = policy.evaluate("read", Risk.LOW, {"path": "/etc/passwd"})
        self.assertIs(decision, Decision.DENY)


if __name__ == "__main__":
    unittest.main()
