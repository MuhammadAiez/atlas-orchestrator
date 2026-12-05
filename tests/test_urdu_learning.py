"""The earlier Urdu platform: eleven named agents, and what it refuses to add.

The interesting assertions here are about absence. The design states 47-52
agents and names eleven; this implementation runs eleven. A test that only
checked "the platform starts" would pass equally well against thirty-six
invented agent names, so these tests check that the gap is declared and that
its consequences are visible.
"""
from __future__ import annotations

import asyncio
import unittest

from atlas import catalog, secrets, systems
from atlas.bus import EventBus
from atlas.healing import GeneralIntelligenceMind
from atlas.model import AgentMessage
from atlas.systems import urdu_learning as ul
from atlas.tools import ToolRegistry
from tests.helpers import temp_workspace


class RestoresTheMindVerdict(unittest.TestCase):
    """MindHandler.verdict is a class attribute shared by every test here.

    Restoring it in setUp/tearDown rather than in each test's finally: the
    hand-written resets had already drifted from the original wording, so a
    test that asserted the value was unchanged was really asserting that no
    earlier test had run.
    """

    def setUp(self):
        self._verdict = dict(ul.MindHandler.verdict)

    def tearDown(self):
        ul.MindHandler.verdict = dict(self._verdict)

    def say(self, action, reason):
        ul.MindHandler.verdict = {"action": action, "reason": reason}


def worker(bus, mind=None, **kwargs):
    return ul.LearningWorker(
        "w", bus, ToolRegistry(),
        mind or GeneralIntelligenceMind(base_url="http://127.0.0.1:1/v1",
                                        timeout=0.2),
        **kwargs)


class TestItRunsTheAgentsTheSourceNames(unittest.TestCase):
    def test_eleven_named_agents(self):
        named = (ul.L0,) + ul.L1 + (ul.MONITOR,) + ul.L2
        self.assertEqual(len(named), 11)
        self.assertEqual(len(set(named)), 11, "a name is repeated")

    def test_the_count_matches_the_catalogue_page(self):
        page = catalog.get("urdu-learning-multi-agent-platform")
        self.assertEqual(len(page.agents), 11)

    def test_every_named_agent_in_the_page_is_implemented(self):
        page = catalog.get("urdu-learning-multi-agent-platform")
        implemented = {ul.L0, ul.MONITOR, *ul.L1, *ul.L2}
        for agent in page.agents:
            with self.subTest(agent.name):
                # worker_01 - worker_40 style ranges do not appear on this page.
                self.assertIn(agent.name, implemented)

    def test_the_unnamed_workers_are_declared_not_invented(self):
        entry = systems.get("urdu-learning-multi-agent-platform")
        self.assertIn("the 40-45 unnamed L2 workers", entry.not_implemented)

    def test_four_supervisors_have_no_named_worker(self):
        """The honest consequence of an incomplete design."""
        self.assertEqual(len(ul.SUPERVISORS_WITHOUT_A_NAMED_WORKER), 4)
        for name in ul.SUPERVISORS_WITHOUT_A_NAMED_WORKER:
            self.assertIn(name, ul.L1)

    def test_only_the_resource_supervisor_routes(self):
        routed = set(ul.L1) - set(ul.SUPERVISORS_WITHOUT_A_NAMED_WORKER)
        self.assertEqual(routed, {"ResourceSupervisor"})


class TestASupervisorWithNoWorkerRefuses(unittest.TestCase):
    def test_it_returns_an_error_rather_than_guessing(self):
        from atlas.agents import Supervisor

        async def scenario():
            bus = EventBus()
            bus.register("asker")
            supervisor = Supervisor("SearchSupervisor", bus, routes={})
            await supervisor.start()
            try:
                await bus.publish(AgentMessage(
                    kind="task", sender="asker", recipient="SearchSupervisor",
                    payload={"capability": "search", "action": "x",
                             "reply_to": "asker"}))
                return await bus.receive("asker", timeout=5)
            finally:
                await supervisor.stop()

        reply = asyncio.run(scenario())
        self.assertEqual(reply.kind, "error")
        self.assertIn("no worker for capability", reply.payload["error"])


class TestTheSelfErrorRectificationLoop(RestoresTheMindVerdict):
    def test_a_task_that_works_marks_the_agent_healthy(self):
        async def scenario():
            bus = EventBus()
            bus.register("asker")
            agent = worker(bus)
            await agent.start()
            try:
                await bus.publish(AgentMessage(
                    kind="task", sender="asker", recipient="w",
                    payload={"action": "parse", "args": {}, "reply_to": "asker"}))
                reply = await bus.receive("asker", timeout=5)
                return reply, agent
            finally:
                await agent.stop()

        reply, agent = asyncio.run(scenario())
        self.assertEqual(reply.kind, "result")
        self.assertEqual(agent.completed, 1)
        self.assertTrue(agent.checkpoint.exists)

    def test_an_unknown_action_is_a_failure_not_a_crash(self):
        async def scenario():
            bus = EventBus()
            bus.register("asker")
            agent = worker(bus)
            await agent.start()
            try:
                await bus.publish(AgentMessage(
                    kind="task", sender="asker", recipient="w",
                    payload={"action": "nope", "args": {}, "reply_to": "asker"}))
                return await bus.receive("asker", timeout=5), agent
            finally:
                await agent.stop()

        reply, agent = asyncio.run(scenario())
        self.assertEqual(reply.kind, "error")
        self.assertIn("cannot perform", reply.payload["error"])

    def test_the_failure_count_is_logged_even_when_a_heal_resets_it(self):
        """The live counter is reset by a successful heal; the log is not."""
        server = ul.MindServer()
        self.say("retry", "transient")
        try:
            mind = GeneralIntelligenceMind(base_url=server.base_url, timeout=5.0)
            agent = worker(EventBus(), mind)
            asyncio.run(agent.record_failure("RuntimeError: boom"))
        finally:
            server.stop()
        logged = [e for e in agent.events if e["event"] == "failure"]
        self.assertEqual(logged[0]["count"], 1)
        self.assertEqual(agent.failure_count, 0)
        self.assertFalse(agent.critical)

    def test_the_heal_consults_the_mind_rather_than_deciding_locally(self):
        server = ul.MindServer()
        self.say("retry", "transient")
        try:
            mind = GeneralIntelligenceMind(base_url=server.base_url, timeout=5.0)
            agent = worker(EventBus(), mind)
            asyncio.run(agent.record_failure("RuntimeError: boom"))
        finally:
            server.stop()
        self.assertEqual(mind.calls, 1)
        self.assertTrue(agent.heal_plans[-1].from_model)
        self.assertIn("consulted_the_mind", [e["event"] for e in agent.events])

    def test_a_reset_plan_restores_the_checkpoint(self):
        server = ul.MindServer()
        self.say("reset", "bad state")
        try:
            mind = GeneralIntelligenceMind(base_url=server.base_url, timeout=5.0)
            agent = worker(EventBus(), mind)
            agent.state = {"tasks_done": 7}
            agent.mark_healthy()
            agent.state["tasks_done"] = 999
            asyncio.run(agent.record_failure("RuntimeError: boom"))
        finally:
            server.stop()
        self.assertEqual(agent.state, {"tasks_done": 7})
        self.assertFalse(agent.critical)


class TestAFailedHealStopsTheAgent(RestoresTheMindVerdict):
    def test_a_quarantine_plan_takes_the_agent_out_of_service(self):
        server = ul.MindServer()
        self.say("quarantine", "no trust")
        try:
            mind = GeneralIntelligenceMind(base_url=server.base_url, timeout=5.0)
            agent = worker(EventBus(), mind)
            in_service = asyncio.run(agent.record_failure("RuntimeError: boom"))
        finally:
            server.stop()
        self.assertFalse(in_service)
        self.assertTrue(agent.critical)
        self.assertFalse(agent._running)
        self.assertIn("critical", [e["event"] for e in agent.events])

    def test_an_unreachable_mind_also_stops_it_conservatively(self):
        """No model answered, so the default is to stop, not to carry on."""
        agent = worker(EventBus())          # points at a closed port
        in_service = asyncio.run(agent.record_failure("RuntimeError: boom"))
        self.assertFalse(in_service)
        self.assertTrue(agent.critical)
        self.assertFalse(agent.heal_plans[-1].from_model)


class TestTheOrchestrator(unittest.TestCase):
    def _orchestrator(self, count=3):
        bus = EventBus()
        orchestrator = ul.SystemOrchestrator(ul.L0, bus)
        workers = []
        for index in range(count):
            agent = ul.LearningWorker(
                f"w{index}", bus, ToolRegistry(),
                GeneralIntelligenceMind(base_url="http://127.0.0.1:1/v1",
                                        timeout=0.2))
            agent._running = True
            orchestrator.enrol(agent, "resource")
            workers.append(agent)
        return orchestrator, workers

    def test_it_balances_by_inbox_depth(self):
        async def scenario():
            orchestrator, workers = self._orchestrator()
            for agent in workers:
                orchestrator.bus.register(agent.name)
            for _ in range(4):
                await orchestrator.bus.publish(AgentMessage(
                    kind="task", sender=ul.L0, recipient="w0", payload={}))
            return orchestrator, workers

        orchestrator, workers = asyncio.run(scenario())
        # Both calls are made from sync code, which the bus now permits for
        # read-only accessors.
        self.assertEqual(orchestrator.first_fit("resource"), "w0")
        self.assertNotEqual(orchestrator.least_loaded("resource"), "w0")

    def test_first_fit_and_least_loaded_agree_when_nothing_is_queued(self):
        async def scenario():
            orchestrator, workers = self._orchestrator()
            for agent in workers:
                orchestrator.bus.register(agent.name)
            return orchestrator

        orchestrator = asyncio.run(scenario())
        self.assertEqual(orchestrator.first_fit("resource"),
                         orchestrator.least_loaded("resource"))

    def test_a_critical_agent_leaves_the_candidate_pool(self):
        orchestrator, workers = self._orchestrator()
        self.assertEqual(len(orchestrator.candidates("resource")), 3)
        workers[0].critical = True
        pool = [agent.name for agent in orchestrator.candidates("resource")]
        self.assertNotIn("w0", pool)
        self.assertEqual(len(pool), 2)

    def test_a_stopped_agent_leaves_the_candidate_pool(self):
        orchestrator, workers = self._orchestrator()
        workers[1]._running = False
        pool = [agent.name for agent in orchestrator.candidates("resource")]
        self.assertNotIn("w1", pool)

    def test_an_unknown_capability_has_no_candidates(self):
        orchestrator, _ = self._orchestrator()
        self.assertEqual(orchestrator.candidates("nope"), [])
        self.assertIsNone(orchestrator.least_loaded("nope"))

    def test_dispatch_returns_none_when_nothing_can_serve(self):
        async def scenario():
            orchestrator, _ = self._orchestrator()
            return await orchestrator.dispatch("nope", "parse")

        self.assertIsNone(asyncio.run(scenario()))

    def test_retire_stops_the_agent_and_records_it(self):
        async def scenario():
            orchestrator, workers = self._orchestrator()
            retired = await orchestrator.retire("w0")
            return retired, orchestrator, workers[0]

        retired, orchestrator, agent = asyncio.run(scenario())
        self.assertTrue(retired)
        self.assertIn("w0", orchestrator.retired)
        self.assertFalse(agent._running)

    def test_retiring_an_unknown_agent_is_false_not_an_error(self):
        async def scenario():
            orchestrator, _ = self._orchestrator()
            return await orchestrator.retire("nobody")

        self.assertFalse(asyncio.run(scenario()))

    def test_health_reports_the_hierarchy(self):
        orchestrator, workers = self._orchestrator()
        workers[0].critical = True
        health = orchestrator.health()
        self.assertEqual(health["workers"], 3)
        self.assertEqual(health["in_service"], 2)
        self.assertEqual(health["critical"], ["w0"])


class TestTheErrorMonitor(unittest.TestCase):
    def test_it_records_errors_and_ignores_results(self):
        monitor = ul.ErrorMonitor(ul.MONITOR, EventBus())
        asyncio.run(monitor.handle(AgentMessage(
            kind="error", sender="w", payload={"error": "boom", "critical": True})))
        asyncio.run(monitor.handle(AgentMessage(
            kind="result", sender="w", payload={"output": 1})))
        self.assertEqual(len(monitor.seen), 1)
        self.assertTrue(monitor.seen[0]["critical"])


class TestTheCredentialRule(unittest.TestCase):
    def test_the_mind_names_the_variable_and_holds_no_key(self):
        with temp_workspace() as workspace:
            institute = ul.Institute(workspace)
            try:
                self.assertEqual(institute.mind.api_key_env, "OPENAI_API_KEY")
            finally:
                institute.mind_server.stop()
                institute.audit.close()

    def test_the_shipped_package_carries_no_credential(self):
        self.assertEqual(secrets.scan_package(), [])

    def test_the_rule_is_declared_enforced(self):
        entry = systems.get("urdu-learning-multi-agent-platform")
        credential_rules = [m for m in entry.rules
                            if "credentials" in m.rule.lower()]
        self.assertEqual(len(credential_rules), 1)
        self.assertTrue(credential_rules[0].implemented)


class TestTheWholeSystemRuns(RestoresTheMindVerdict):
    def test_it_exits_zero_with_every_check_held(self):
        with temp_workspace() as workspace:
            code = ul.main(["--workspace", str(workspace)])
        self.assertEqual(code, 0)

    def test_the_registry_can_run_it(self):
        with temp_workspace() as workspace:
            code = systems.get("urdu-learning-multi-agent-platform").run(
                ["--workspace", str(workspace)])
        self.assertEqual(code, 0)

    def test_all_four_of_its_rules_are_enforced(self):
        entry = systems.get("urdu-learning-multi-agent-platform")
        self.assertEqual(len(entry.rules), 4)
        self.assertEqual(len(entry.enforced), 4)
        self.assertEqual(entry.unmet, ())

    def test_the_run_leaves_the_mind_verdict_as_it_found_it(self):
        """The scenes mutate a class attribute; a leak would poison the suite."""
        before = dict(ul.MindHandler.verdict)
        with temp_workspace() as workspace:
            ul.main(["--workspace", str(workspace)])
        self.assertEqual(ul.MindHandler.verdict, before)


if __name__ == "__main__":
    unittest.main()
