"""Bounded recovery, and the one thing it must never do.

Automatic recovery is dangerous in exactly one way: it can turn a refusal
into a value. A policy denial that comes back as a fallback is worse than a
crash, because the caller is told it succeeded. Most of this file is about
that boundary.
"""
from __future__ import annotations

import asyncio
import os
import unittest

from atlas.agents import Worker
from atlas.audit import AuditSink
from atlas.budget import Budget, CircuitBreaker
from atlas.bus import EventBus
from atlas.errors import (ApprovalRejected, InvalidArguments, PolicyDenied,
                          Refusal, ToolFailed)
from atlas.governor import Governor
from atlas.healing import (Checkpoint, GeneralIntelligenceMind, RecoveryPlan,
                           SelfHealingAgent)
from atlas.model import AgentMessage, Risk
from atlas.policy import Policy
from atlas.tools import ToolRegistry
from tests.helpers import temp_workspace


SINKS: list = []


def build(workspace, **worker_kwargs):
    bus, tools = EventBus(), ToolRegistry()
    calls: list[str] = []

    def flaky():
        calls.append("flaky")
        raise RuntimeError("transient upstream failure")

    def forbidden():
        calls.append("forbidden")
        return "this must never be reached"

    tools.register("flaky", flaky, capabilities="c", description="always fails")
    tools.register("forbidden", forbidden, capabilities="c", description="denied")
    sink = AuditSink(sqlite_path=workspace / "audit.sqlite")
    SINKS.append(sink)
    governor = Governor(policy=worker_kwargs.pop("policy", None) or Policy(),
                        audit=sink)
    worker = Worker("w", bus, tools, governor, Budget(), capability="c",
                    **worker_kwargs)
    return bus, worker, calls, governor


async def ask(bus, worker, action):
    # Inside the coroutine: a queue registered outside the running loop would
    # be bound to a loop that never runs.
    bus.register("caller")
    await worker.start()
    try:
        await bus.publish(AgentMessage(
            kind="task", sender="caller", recipient="w",
            payload={"action": action, "args": {}, "reply_to": "caller"}))
        return await bus.receive("caller", timeout=10)
    finally:
        await worker.stop()


class TestTheBackoffIsExponential(unittest.TestCase):
    def test_the_sequence_doubles(self):
        with temp_workspace() as workspace:
            _, worker, _, _ = build(workspace, max_retries=3, retry_delay=1.0,
                                    retry_backoff=2.0)
            self.assertEqual([worker.delay_before(n) for n in range(1, 5)],
                             [0.0, 1.0, 2.0, 4.0])

    def test_the_first_attempt_is_never_delayed(self):
        with temp_workspace() as workspace:
            _, worker, _, _ = build(workspace, retry_delay=5.0, retry_backoff=2.0)
            self.assertEqual(worker.delay_before(1), 0.0)

    def test_a_backoff_of_one_is_the_old_constant_behaviour(self):
        """The default must not silently retime every existing caller."""
        with temp_workspace() as workspace:
            _, worker, _, _ = build(workspace, max_retries=3, retry_delay=0.5)
            self.assertEqual(worker.retry_backoff, 1.0)
            self.assertEqual([worker.delay_before(n) for n in range(2, 5)],
                             [0.5, 0.5, 0.5])

    def test_the_cap_is_honoured(self):
        with temp_workspace() as workspace:
            _, worker, _, _ = build(workspace, max_retries=5, retry_delay=1.0,
                                    retry_backoff=3.0, retry_max_delay=4.0)
            self.assertEqual([worker.delay_before(n) for n in range(2, 6)],
                             [1.0, 3.0, 4.0, 4.0])

    def test_a_backoff_below_one_cannot_shrink_the_delay(self):
        with temp_workspace() as workspace:
            _, worker, _, _ = build(workspace, retry_delay=1.0, retry_backoff=0.1)
            self.assertEqual(worker.retry_backoff, 1.0)

    def test_the_delays_are_actually_slept(self):
        slept: list[float] = []
        real = asyncio.sleep

        async def spy(seconds, *args, **kwargs):
            slept.append(round(seconds, 4))
            return await real(0)

        with temp_workspace() as workspace:
            bus, worker, calls, _ = build(workspace, max_retries=3,
                                          retry_delay=0.25, retry_backoff=2.0)
            asyncio.sleep = spy
            try:
                asyncio.run(ask(bus, worker, "flaky"))
            finally:
                asyncio.sleep = real
        self.assertEqual(slept, [0.25, 0.5, 1.0])
        self.assertEqual(len(calls), 4)


class TestTheRetryCapHolds(unittest.TestCase):
    def test_three_retries_is_four_attempts(self):
        with temp_workspace() as workspace:
            bus, worker, calls, _ = build(workspace, max_retries=3)
            reply = asyncio.run(ask(bus, worker, "flaky"))
        self.assertEqual(len(calls), 4)
        self.assertEqual(reply.payload["attempts"], 4)

    def test_no_retries_is_one_attempt(self):
        with temp_workspace() as workspace:
            bus, worker, calls, _ = build(workspace, max_retries=0)
            asyncio.run(ask(bus, worker, "flaky"))
        self.assertEqual(len(calls), 1)


class TestTheFallback(unittest.TestCase):
    def test_it_runs_once_the_retries_are_spent(self):
        with temp_workspace() as workspace:
            bus, worker, calls, _ = build(
                workspace, max_retries=2,
                fallback=lambda action, args, error: {"from": "cache"})
            reply = asyncio.run(ask(bus, worker, "flaky"))
        self.assertEqual(len(calls), 3)
        self.assertEqual(reply.kind, "result")
        self.assertEqual(reply.payload["output"], {"from": "cache"})

    def test_it_is_marked_so_it_cannot_pass_for_a_result(self):
        with temp_workspace() as workspace:
            bus, worker, _, _ = build(
                workspace, max_retries=0,
                fallback=lambda action, args, error: "stand-in")
            reply = asyncio.run(ask(bus, worker, "flaky"))
        self.assertIs(reply.payload["fallback"], True)
        self.assertIn("transient upstream failure", reply.payload["fallback_after"])

    def test_it_receives_the_action_and_the_error(self):
        seen: list[tuple] = []
        with temp_workspace() as workspace:
            bus, worker, _, _ = build(
                workspace, max_retries=0,
                fallback=lambda action, args, error: seen.append((action, error)))
            asyncio.run(ask(bus, worker, "flaky"))
        self.assertEqual(seen[0][0], "flaky")
        self.assertIn("transient", seen[0][1])

    def test_a_raising_fallback_is_still_a_failure(self):
        def broken(action, args, error):
            raise ValueError("the fallback is broken too")

        with temp_workspace() as workspace:
            bus, worker, _, _ = build(workspace, max_retries=0, fallback=broken)
            reply = asyncio.run(ask(bus, worker, "flaky"))
        self.assertEqual(reply.kind, "error")
        self.assertIn("ValueError", reply.payload["fallback_error"])

    def test_no_fallback_means_the_error_propagates(self):
        with temp_workspace() as workspace:
            bus, worker, _, _ = build(workspace, max_retries=0)
            reply = asyncio.run(ask(bus, worker, "flaky"))
        self.assertEqual(reply.kind, "error")
        self.assertNotIn("fallback", reply.payload)


class TestAFallbackCanNeverCoverARefusal(unittest.TestCase):
    """The hole this mechanism could have opened, and does not.

    A denial that came back as a fallback value would tell the caller it
    succeeded. Worker returns deterministic refusals before the retry loop
    reaches its fallback, so the branch is unreachable from a denial - and
    these tests fail if that ordering is ever changed.
    """

    def _denied(self, workspace, **kwargs):
        bus, worker, calls, _ = build(
            workspace, policy=Policy(deny_prefixes=("forbidden",)), **kwargs)
        return bus, worker, calls

    def test_a_denied_action_returns_the_refusal_not_the_fallback(self):
        with temp_workspace() as workspace:
            bus, worker, calls = self._denied(
                workspace, max_retries=3,
                fallback=lambda action, args, error: {"from": "cache"})
            reply = asyncio.run(ask(bus, worker, "forbidden"))
        self.assertEqual(reply.kind, "error")
        self.assertIn("PolicyDenied", reply.payload["error"])
        self.assertNotIn("fallback", reply.payload)

    def test_the_denied_tool_never_executed(self):
        with temp_workspace() as workspace:
            bus, worker, calls = self._denied(
                workspace, max_retries=3,
                fallback=lambda action, args, error: {"from": "cache"})
            asyncio.run(ask(bus, worker, "forbidden"))
        self.assertEqual(calls, [], "the denied tool ran")

    def test_a_denial_is_not_retried(self):
        with temp_workspace() as workspace:
            bus, worker, _ = self._denied(
                workspace, max_retries=3,
                fallback=lambda action, args, error: "x")
            reply = asyncio.run(ask(bus, worker, "forbidden"))
        self.assertEqual(reply.payload["attempts"], 1)

    def test_the_fallback_counter_stays_at_zero(self):
        with temp_workspace() as workspace:
            bus, worker, _ = self._denied(
                workspace, max_retries=3,
                fallback=lambda action, args, error: "x")
            asyncio.run(ask(bus, worker, "forbidden"))
            self.assertEqual(worker.fallbacks_used, 0)

    def test_bad_arguments_are_not_covered_either(self):
        """The call was never made; making it again fails identically."""
        with temp_workspace() as workspace:
            bus, worker, _, _ = build(
                workspace, max_retries=3,
                fallback=lambda action, args, error: "x")

            async def scenario():
                bus.register("caller")
                await worker.start()
                try:
                    await bus.publish(AgentMessage(
                        kind="task", sender="caller", recipient="w",
                        payload={"action": "flaky", "args": {"nope": 1},
                                 "reply_to": "caller"}))
                    return await bus.receive("caller", timeout=10)
                finally:
                    await worker.stop()

            reply = asyncio.run(scenario())
        self.assertEqual(reply.kind, "error")
        self.assertNotIn("fallback", reply.payload)


class OverTheLimit(Refusal):
    """What an adopter would write: a refusal in the tool's own terms."""


class TestAToolsOwnRefusal(unittest.TestCase):
    """A tool that decides something may say no, and no is not a fault.

    Wrapped as ``ToolFailed`` it was retried like a timeout, and the second
    attempt found what the first had consumed. The caller saw a ``KeyError``.
    """

    def deciding(self, error, **kwargs):
        """The reply, and what a tool that uses up its input was left with."""
        with temp_workspace() as workspace:
            bus, worker, calls, governor = build(workspace, **kwargs)
            pending = {"q": 9000}

            def gate():
                calls.append("gate")
                pending.pop("q")
                raise error
            worker.tools.register("gate", gate, capabilities="c")
            reply = asyncio.run(ask(bus, worker, "gate"))
            rows = governor.audit.tail(10)
        return reply, calls, worker, governor, rows

    def test_it_is_attempted_once_and_reported_under_its_own_name(self):
        reply, calls, *_ = self.deciding(OverTheLimit("9000 is over 5000"),
                                         max_retries=3)
        self.assertEqual(calls, ["gate"])
        self.assertEqual(reply.kind, "error")
        self.assertEqual(reply.payload, {
            "error": "OverTheLimit: 9000 is over 5000", "attempts": 1,
            "refused": True})

    def test_it_never_reaches_a_fallback(self):
        asked = []
        reply, _, worker, *_ = self.deciding(
            OverTheLimit("no"), max_retries=3,
            fallback=lambda action, args, error: asked.append(error))
        self.assertEqual((reply.kind, asked, worker.fallbacks_used),
                         ("error", [], 0))

    def test_any_other_exception_is_still_a_fault(self):
        reply, calls, *_ = self.deciding(ValueError("no"), max_retries=1)
        self.assertEqual(calls, ["gate", "gate"])
        self.assertEqual(reply.payload["error"],
                         "ToolFailed: gate failed: 'q'")
        self.assertNotIn("refused", reply.payload)

    def test_the_audit_says_refused_and_not_error(self):
        for error, outcome in ((OverTheLimit("no"), "refused"),
                               (ValueError("no"), "error")):
            with self.subTest(outcome):
                *_, rows = self.deciding(error, max_retries=0)
                [row] = [r for r in rows if r["outcome"] in ("refused",
                                                             "error")]
                self.assertEqual(row["outcome"], outcome)
                self.assertIn(f"{type(error).__name__}: no", row["detail"])

    def test_it_counts_against_the_worker_as_a_denial_does(self):
        _, _, worker, *_ = self.deciding(OverTheLimit("no"), max_retries=3)
        self.assertEqual(worker.breaker.failures, 1)

    def test_the_governors_refusals_are_the_same_kind(self):
        for kind in (PolicyDenied, ApprovalRejected, InvalidArguments):
            self.assertTrue(issubclass(kind, Refusal), kind)
        self.assertFalse(issubclass(ToolFailed, Refusal))
        with temp_workspace() as workspace:
            bus, worker, *_ = build(
                workspace, policy=Policy(deny_prefixes=("forbidden",)))
            reply = asyncio.run(ask(bus, worker, "forbidden"))
        self.assertIs(reply.payload["refused"], True)


class TestTheCheckpoint(unittest.TestCase):
    def test_it_refuses_to_restore_what_was_never_saved(self):
        with self.assertRaises(RuntimeError):
            Checkpoint().restore()

    def test_it_round_trips(self):
        checkpoint = Checkpoint()
        checkpoint.save({"a": 1})
        self.assertEqual(checkpoint.restore(), {"a": 1})

    def test_a_later_mutation_cannot_reach_back_into_it(self):
        """A shallow copy would make the restore a silent no-op."""
        state = {"nested": {"value": 1}, "list": [1]}
        checkpoint = Checkpoint()
        checkpoint.save(state)
        state["nested"]["value"] = 99
        state["list"].append(2)
        restored = checkpoint.restore()
        self.assertEqual(restored, {"nested": {"value": 1}, "list": [1]})

    def test_the_restored_copy_is_also_independent(self):
        checkpoint = Checkpoint()
        checkpoint.save({"nested": {"value": 1}})
        first = checkpoint.restore()
        first["nested"]["value"] = 99
        self.assertEqual(checkpoint.restore(), {"nested": {"value": 1}})

    def test_it_counts(self):
        checkpoint = Checkpoint()
        self.assertFalse(checkpoint.exists)
        checkpoint.save({})
        checkpoint.save({})
        checkpoint.restore()
        self.assertTrue(checkpoint.exists)
        self.assertEqual((checkpoint.saves, checkpoint.restores), (2, 1))


class _Agent(SelfHealingAgent):
    """A self-healing agent whose heal outcome the test chooses."""

    def __init__(self, bus, heal: bool, **kwargs):
        super().__init__("a", bus, **kwargs)
        self.heal = heal
        self.heals = 0

    async def _self_heal(self, error: str) -> bool:
        self.heals += 1
        if self.heal == "raise":
            raise RuntimeError("the heal itself failed")
        return bool(self.heal)

    async def handle(self, message):
        return None


class TestSelfHealing(unittest.TestCase):
    def test_a_failure_is_counted_and_logged(self):
        agent = _Agent(EventBus(), heal=True)
        asyncio.run(agent.record_failure("boom"))
        logged = [e for e in agent.events if e["event"] == "failure"]
        self.assertEqual(len(logged), 1)
        self.assertEqual(logged[0]["count"], 1)

    def test_a_successful_heal_clears_the_count_and_keeps_serving(self):
        agent = _Agent(EventBus(), heal=True)
        in_service = asyncio.run(agent.record_failure("boom"))
        self.assertTrue(in_service)
        self.assertEqual(agent.failure_count, 0)
        self.assertFalse(agent.critical)
        self.assertIn("healed", [e["event"] for e in agent.events])

    def test_a_failed_heal_goes_critical_and_stops_the_agent(self):
        agent = _Agent(EventBus(), heal=False)
        in_service = asyncio.run(agent.record_failure("boom"))
        self.assertFalse(in_service)
        self.assertTrue(agent.critical)
        self.assertFalse(agent._running)
        self.assertIn("critical", [e["event"] for e in agent.events])

    def test_a_raising_heal_counts_as_a_failed_heal(self):
        agent = _Agent(EventBus(), heal="raise")
        asyncio.run(agent.record_failure("boom"))
        self.assertTrue(agent.critical)
        self.assertIn("heal_raised", [e["event"] for e in agent.events])

    def test_heal_after_defers_the_first_heal(self):
        agent = _Agent(EventBus(), heal=True, heal_after=3)
        for _ in range(2):
            asyncio.run(agent.record_failure("boom"))
        self.assertEqual(agent.heals, 0)
        asyncio.run(agent.record_failure("boom"))
        self.assertEqual(agent.heals, 1)

    def test_critical_after_tolerates_earlier_failed_heals(self):
        agent = _Agent(EventBus(), heal=False, critical_after=2)
        self.assertTrue(asyncio.run(agent.record_failure("one")))
        self.assertFalse(agent.critical)
        self.assertFalse(asyncio.run(agent.record_failure("two")))
        self.assertTrue(agent.critical)

    def test_recover_state_restores_the_last_healthy_state(self):
        agent = _Agent(EventBus(), heal=True)
        agent.state = {"done": [1, 2]}
        agent.mark_healthy()
        agent.state["done"].append(3)
        self.assertTrue(agent.recover_state())
        self.assertEqual(agent.state, {"done": [1, 2]})

    def test_recover_state_refuses_without_a_checkpoint(self):
        agent = _Agent(EventBus(), heal=True)
        self.assertFalse(agent.recover_state())
        self.assertIn("recover_failed", [e["event"] for e in agent.events])

    def test_the_default_heal_is_a_state_restore(self):
        class Plain(SelfHealingAgent):
            async def handle(self, message):
                return None

        agent = Plain("p", EventBus())
        agent.state = {"v": 1}
        agent.mark_healthy()
        agent.state["v"] = 2
        self.assertTrue(asyncio.run(agent.record_failure("boom")))
        self.assertEqual(agent.state, {"v": 1})


class TestTheRecoveryPlan(unittest.TestCase):
    def test_an_unknown_action_is_refused(self):
        with self.assertRaises(ValueError):
            RecoveryPlan(action="ignore_the_policy", reason="x", source="mind")

    def test_from_model_distinguishes_the_two_sources(self):
        self.assertTrue(RecoveryPlan("retry", "r", "mind").from_model)
        self.assertFalse(RecoveryPlan("retry", "r", "default").from_model)

    def test_there_is_no_action_meaning_try_the_denied_call_again(self):
        from atlas.healing import RECOVERY_ACTIONS
        self.assertEqual(set(RECOVERY_ACTIONS),
                         {"retry", "fallback", "reset", "quarantine"})


class TestTheMind(unittest.TestCase):
    def test_an_unreachable_endpoint_yields_a_default_not_a_model_answer(self):
        mind = GeneralIntelligenceMind(base_url="http://127.0.0.1:1/v1",
                                       timeout=0.5)
        plan = mind.analyze_error("w", "connection reset")
        self.assertEqual(plan.source, "default")
        self.assertFalse(plan.from_model)
        self.assertIn("did not answer", plan.reason)
        self.assertEqual(mind.failures, 1)

    def test_the_default_is_conservative(self):
        mind = GeneralIntelligenceMind(base_url="http://127.0.0.1:1/v1",
                                       timeout=0.5)
        self.assertEqual(mind.analyze_error("w", "x").action, "quarantine")

    def test_the_default_action_must_be_a_known_action(self):
        with self.assertRaises(ValueError):
            GeneralIntelligenceMind(default_action="carry_on")

    def test_the_key_is_read_from_the_environment_at_call_time(self):
        mind = GeneralIntelligenceMind(api_key_env="ATLAS_TEST_KEY_XYZ")
        self.assertIsNone(mind.api_key)
        os.environ["ATLAS_TEST_KEY_XYZ"] = "set-later"
        try:
            self.assertEqual(mind.api_key, "set-later")
        finally:
            del os.environ["ATLAS_TEST_KEY_XYZ"]
        self.assertIsNone(mind.api_key)

    def test_an_empty_variable_reads_as_absent(self):
        os.environ["ATLAS_TEST_KEY_XYZ"] = ""
        try:
            mind = GeneralIntelligenceMind(api_key_env="ATLAS_TEST_KEY_XYZ")
            self.assertIsNone(mind.api_key)
        finally:
            del os.environ["ATLAS_TEST_KEY_XYZ"]


class TestTheDeliberateQuarantine(unittest.TestCase):
    def test_trip_opens_the_circuit_without_counting_fake_failures(self):
        breaker = CircuitBreaker(threshold=3, cooldown=60.0)
        breaker.trip()
        self.assertTrue(breaker.is_open())
        self.assertEqual(breaker.failures, 3,
                         "the reported count should be the threshold, "
                         "not an invented tally")

    def test_trip_is_idempotent(self):
        breaker = CircuitBreaker(threshold=3, cooldown=60.0)
        breaker.trip()
        opened = breaker.opened_at
        breaker.trip()
        self.assertEqual(breaker.opened_at, opened)

    def test_a_tripped_breaker_refuses_work(self):
        from atlas.errors import CircuitOpen
        breaker = CircuitBreaker(threshold=2, cooldown=60.0)
        breaker.trip()
        with self.assertRaises(CircuitOpen):
            breaker.guard("w")


class TestThePublicApiReachesAllOfIt(unittest.TestCase):
    """A mechanism only reachable by hand-building a Worker is not a feature.

    Worker grew retry_backoff, retry_max_delay and fallback for the Urdu
    systems, which construct their workers directly. Atlas.worker() is how
    everyone else builds one, and it forwarded none of them until this test
    existed.
    """

    def test_atlas_worker_forwards_every_retry_parameter(self):
        from atlas import Atlas

        marker = object()
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace)
            breaker = CircuitBreaker(threshold=7)
            worker = atlas.worker(
                "fetcher", capability="io", max_retries=4, retry_delay=0.1,
                retry_backoff=2.0, retry_max_delay=0.3,
                fallback=lambda action, args, error: marker,
                breaker=breaker)

            self.assertEqual(worker.max_retries, 4)
            self.assertEqual(worker.retry_backoff, 2.0)
            self.assertEqual(worker.retry_max_delay, 0.3)
            self.assertIs(worker.breaker, breaker)
            self.assertIs(worker.fallback("a", {}, "err"), marker)
            # 0.1, 0.2, then the cap - not 0.4.
            self.assertEqual([worker.delay_before(n) for n in (2, 3, 4, 5)],
                             [0.1, 0.2, 0.3, 0.3])
            atlas.close()

    def test_the_defaults_are_the_old_behaviour(self):
        """Adding backoff must not change the timing of existing callers."""
        from atlas import Atlas

        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace)
            worker = atlas.worker("plain", capability="io", retry_delay=0.25)
            self.assertEqual(worker.retry_backoff, 1.0)
            self.assertIsNone(worker.retry_max_delay)
            self.assertIsNone(worker.fallback)
            self.assertEqual([worker.delay_before(n) for n in (2, 3, 4)],
                             [0.25, 0.25, 0.25])
            atlas.close()


if __name__ == "__main__":
    unittest.main()


def tearDownModule():
    """Close the sqlite handles the helper opened, so -W error stays quiet."""
    for sink in SINKS:
        sink.close()
    SINKS.clear()
