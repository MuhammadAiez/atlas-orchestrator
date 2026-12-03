"""Unit tests for the policy engine."""
import unittest
from pathlib import Path

from atlas.model import Decision, Risk
from atlas.policy import Policy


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
        policy = Policy()
        decision, _ = policy.evaluate("read", Risk.LOW, {"path": "/etc/passwd"})
        self.assertIs(decision, Decision.ALLOW)


if __name__ == "__main__":
    unittest.main()
