"""Tests for the governor, audit sink, memory, and bus."""
import asyncio
import unittest
from pathlib import Path

from atlas.audit import AuditSink
from atlas.bus import EventBus
from atlas.errors import ApprovalRejected, PolicyDenied, UnknownRecipient
from atlas.governor import Governor
from atlas.memory import MemoryStore
from atlas.model import AgentMessage, Decision, Risk
from atlas.policy import Policy
from tests.helpers import temp_workspace


class TestGovernor(unittest.TestCase):
    def setUp(self):
        self._ctx = temp_workspace()
        self.tmpdir = self._ctx.__enter__()
        self.addCleanup(lambda: self._ctx.__exit__(None, None, None))
        self.audit = AuditSink(
            jsonl_path=self.tmpdir / "audit.jsonl",
            sqlite_path=self.tmpdir / "audit.sqlite",
        )
        self.addCleanup(self.audit.close)

    def make(self, policy=None, approver=None):
        return Governor(policy or Policy(), self.audit, approver=approver)

    def test_allows_and_audits(self):
        gov = self.make()
        decision, _ = asyncio.run(gov.review("count", Risk.LOW, {}, "w", "c1"))
        self.assertIs(decision, Decision.ALLOW)
        rows = self.audit.for_correlation("c1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["decision"], "allow")

    def test_deny_is_audited(self):
        gov = self.make(Policy(deny_prefixes=("wipe",)))
        with self.assertRaises(PolicyDenied):
            asyncio.run(gov.guard("wipe", Risk.LOW, {}, "w", "c2"))
        rows = self.audit.for_correlation("c2")
        self.assertTrue(any(r["decision"] == "deny" for r in rows))

    def test_no_approver_fails_closed(self):
        gov = self.make(Policy(approval_at=Risk.LOW))
        decision, reason = asyncio.run(gov.review("pay", Risk.HIGH, {}, "w", "c3"))
        self.assertIs(decision, Decision.DENY)
        self.assertIn("fail closed", reason)

    def test_requires_approval_consults_the_approver(self):
        seen = []
        gov = self.make(Policy(), approver=lambda a, r, g: seen.append((a, r)) or True)
        decision, _ = asyncio.run(
            gov.review("publish", Risk.LOW, {}, "w", "c20", requires_approval=True))
        self.assertIs(decision, Decision.ALLOW)
        self.assertEqual(seen, [("publish", Risk.LOW)],
                         "the approver must see the tool's declared risk")

    def test_requires_approval_fails_closed(self):
        gov = self.make(Policy(), approver=None)
        decision, reason = asyncio.run(
            gov.review("publish", Risk.LOW, {}, "w", "c21", requires_approval=True))
        self.assertIs(decision, Decision.DENY)
        self.assertIn("fail closed", reason)

    def test_requires_approval_audits_the_declared_risk(self):
        gov = self.make(Policy(), approver=lambda *a: True)
        asyncio.run(
            gov.review("publish", Risk.LOW, {}, "w", "c22", requires_approval=True))
        risks = {r["risk"] for r in self.audit.for_correlation("c22")}
        self.assertEqual(risks, {"low"},
                         "approval must not inflate the recorded risk to critical")

    def test_approver_yes_allows(self):
        gov = self.make(Policy(approval_at=Risk.LOW),
                        approver=lambda a, r, args: True)
        decision, _ = asyncio.run(gov.review("pay", Risk.HIGH, {}, "w", "c4"))
        self.assertIs(decision, Decision.ALLOW)
        rows = self.audit.for_correlation("c4")
        self.assertTrue(any(r["decision"] == "require_approval" for r in rows))

    def test_approver_no_raises(self):
        gov = self.make(Policy(approval_at=Risk.LOW),
                        approver=lambda a, r, args: False)
        with self.assertRaises(ApprovalRejected):
            asyncio.run(gov.guard("pay", Risk.HIGH, {}, "w", "c5"))

    def test_async_approver(self):
        async def approve(action, risk, args):
            return True

        gov = self.make(Policy(approval_at=Risk.LOW), approver=approve)
        decision, _ = asyncio.run(gov.review("pay", Risk.HIGH, {}, "w", "c6"))
        self.assertIs(decision, Decision.ALLOW)


class TestAudit(unittest.TestCase):
    def test_persists_and_reads_back(self):
        with temp_workspace() as tmp:
            sink = AuditSink(jsonl_path=tmp / "a.jsonl",
                             sqlite_path=tmp / "a.sqlite")
            from atlas.model import AuditEvent
            for i in range(3):
                sink.record(AuditEvent(actor="w", action=f"a{i}", risk=Risk.LOW,
                                       decision=Decision.ALLOW, reason="ok",
                                       correlation_id=f"c{i}"))
            self.assertEqual(sink.count(), 3)
            self.assertEqual(len(sink.tail(2)), 2)
            self.assertEqual(sink.tail(1)[0]["action"], "a2")
            sink.close()

            reopened = AuditSink(jsonl_path=tmp / "a.jsonl",
                                 sqlite_path=tmp / "a.sqlite")
            self.assertEqual(reopened.count(), 3)
            reopened.close()

    def test_jsonl_only(self):
        with temp_workspace() as tmp:
            sink = AuditSink(jsonl_path=tmp / "b.jsonl")
            from atlas.model import AuditEvent
            sink.record(AuditEvent(actor="w", action="x", risk=Risk.LOW,
                                   decision=Decision.DENY, reason="no",
                                   correlation_id="z"))
            rows = sink.tail(5)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["action"], "x")


class TestMemory(unittest.TestCase):
    def test_tiers(self):
        mem = MemoryStore()
        mem.set_working("run1", "goal", "ship it")
        self.assertEqual(mem.get_working("run1", "goal"), "ship it")
        self.assertEqual(mem.working("run1"), {"goal": "ship it"})

        mem.add_episode("run1", "note", {"a": 1})
        self.assertEqual(len(mem.episodes("run1")), 1)
        self.assertEqual(mem.episodes("run1")[0].content, {"a": 1})

        mem.remember("color", "blue")
        self.assertEqual(mem.recall("color"), "blue")

        v1 = mem.learn("retry", {"max": 2})
        v2 = mem.learn("retry", {"max": 3})
        self.assertEqual((v1, v2), (1, 2))
        self.assertEqual(mem.procedure("retry"), ({"max": 3}, 2))
        mem.close()


class TestBus(unittest.TestCase):
    def test_unicast(self):
        async def scenario():
            bus = EventBus()
            bus.register("a")
            bus.register("b")
            msg = AgentMessage(kind="task", sender="a", recipient="b", payload={})
            await bus.publish(msg)
            got = await bus.receive("b", timeout=1)
            self.assertEqual(got.correlation_id, msg.correlation_id)
            self.assertEqual(bus.inbox_size("a"), 0)

        asyncio.run(scenario())

    def test_unknown_recipient(self):
        async def scenario():
            bus = EventBus()
            bus.register("a")
            msg = AgentMessage(kind="task", sender="a", recipient="ghost")
            with self.assertRaises(UnknownRecipient):
                await bus.publish(msg)

        asyncio.run(scenario())

    def test_broadcast_skips_sender(self):
        async def scenario():
            bus = EventBus()
            for name in ("a", "b", "c"):
                bus.register(name)
            msg = AgentMessage(kind="event", sender="a")
            delivered = await bus.publish(msg)
            self.assertEqual(delivered, 2)
            self.assertEqual(bus.inbox_size("a"), 0)
            self.assertEqual(bus.inbox_size("b"), 1)

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
