"""The SPIM Agent Hub, from agent-atlas, executing under test.

The sixth catalogued system to run, and the one that states the most
governance: twenty rules against AURGUS's twelve. Four conversations on one
day described it, and the catalogue preserved every naming they used, so the
page names 23 agents for what are ten roles. The first thing worth pinning
is that the collapse is the catalogue's own - checked against the real
agent names, in both directions, so a renamed agent cannot slip through a
mapping that still counts to 23.

The second is the shape of the two rules this does not keep. One of them was
found here rather than in the run: the blueprint asserted that two constants
held the design's values, which is two numbers compared with themselves, and
it passed while nothing read either of them.
"""
from __future__ import annotations

import contextlib
import importlib.resources
import importlib.util
import io
import logging
import tempfile
import threading
import time
import unittest
from pathlib import Path

from atlas import catalog, systems

SLUG = "spim-agent-hub"


def load():
    """A fresh copy of the module, so a test may patch it without leaking."""
    source = importlib.resources.files("atlas.systems").joinpath(
        "spim_agent_hub.py")
    spec = importlib.util.spec_from_file_location(
        "atlas.systems._spim_under_test", str(source))
    module = importlib.util.module_from_spec(spec)
    module.__package__ = "atlas.systems"
    spec.loader.exec_module(module)
    return module


@contextlib.contextmanager
def run_example(*extra: str):
    module = load()
    buffer = io.StringIO()
    with tempfile.TemporaryDirectory() as workspace:
        with contextlib.redirect_stdout(buffer), \
                contextlib.redirect_stderr(buffer):
            code = module.main(["--workspace", workspace, *extra])
        yield code, Path(workspace), buffer.getvalue()


class TestTheHubRuns(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with run_example() as (code, workspace, output):
            cls.code, cls.output = code, output
            cls.written = sorted(
                str(path.relative_to(workspace))
                for path in workspace.rglob("*") if path.is_file())

    def test_it_exits_zero(self):
        self.assertEqual(self.code, 0, self.output[-3000:])

    def test_every_declared_outcome_held(self):
        self.assertIn("blueprint outcomes held", self.output)
        self.assertNotIn("NOTE", self.output)

    def test_it_answers_more_outcomes_than_the_design_has_rules(self):
        import re
        held = re.search(r"all (\d+) blueprint outcomes held", self.output)
        self.assertIsNotNone(held, self.output[-2000:])
        self.assertGreater(int(held.group(1)),
                           len(systems.get(SLUG).rules))

    def test_everything_written_stayed_in_the_workspace(self):
        self.assertTrue(self.written)
        for name in self.written:
            self.assertTrue(name.startswith(".atlas"), name)

    def test_the_blueprint_flag_runs_nothing(self):
        with run_example("--blueprint") as (code, workspace, output):
            self.assertEqual(code, 0)
            self.assertIn("outcomes", output)
            self.assertNotIn("blueprint outcomes held", output)
            self.assertEqual(list(workspace.rglob("*")), [])

    def test_the_echo_flag_streams_the_audit(self):
        with run_example("--echo") as (code, _workspace, echoed):
            self.assertEqual(code, 0)
            self.assertGreater(len(echoed), len(self.output))


class TestTheRosterIsTheCataloguesOwn(unittest.TestCase):
    """The claim that 23 names are ten roles, checked against the 23 names.

    The run asserts that the names it accounts for come to 23, which is a
    count and not an identity: renaming a catalogued agent would leave the
    count right and the mapping wrong. These compare the sets.
    """

    def setUp(self):
        self.module = load()
        self.catalogued = {agent.name for agent in catalog.get(SLUG).agents}
        self.mapped = {name
                       for _r, _c, _w, names in self.module.AGENT_ROLES
                       for name in names}

    def test_every_catalogued_agent_is_mapped_or_named_as_omitted(self):
        accounted = self.mapped | set(self.module.FLAT_POOL_OMITS)
        self.assertEqual(
            self.catalogued - accounted, set(),
            "the catalogue names an agent this implementation neither "
            "collapses into a role nor records as omitted")

    def test_no_role_claims_a_name_the_catalogue_does_not_have(self):
        self.assertEqual(
            self.mapped - self.catalogued, set(),
            "a role claims to collapse a name that is not on the page")

    def test_the_omitted_one_is_omitted_for_the_designs_own_reason(self):
        """Not because it was inconvenient: the page says so itself."""
        for name in self.module.FLAT_POOL_OMITS:
            agent = next(a for a in catalog.get(SLUG).agents
                         if a.name == name)
            self.assertIn("not implemented", agent.role.lower(),
                          f"{name} is dropped without the page saying it "
                          f"was never in the base")

    def test_no_name_is_claimed_by_two_roles(self):
        seen: list[str] = []
        for _r, _c, _w, names in self.module.AGENT_ROLES:
            seen.extend(names)
        self.assertEqual(len(seen), len(set(seen)))

    def test_ten_roles_with_ten_distinct_capabilities(self):
        roles = [role for role, _c, _w, _n in self.module.AGENT_ROLES]
        caps = [cap for _r, cap, _w, _n in self.module.AGENT_ROLES]
        self.assertEqual(len(roles), 10)
        self.assertEqual(len(set(roles)), 10)
        self.assertEqual(len(set(caps)), 10)

    def test_the_orchestrator_role_does_not_take_the_runtimes_name(self):
        from atlas.runtime import ORCHESTRATOR_NAME
        roles = {role for role, _c, _w, _n in self.module.AGENT_ROLES}
        self.assertNotIn(ORCHESTRATOR_NAME, roles)
        self.assertIn("Orchestrator", self.mapped)


class TestTheBoundedStore(unittest.TestCase):
    """Rule 19: a fixed bound, oldest-first eviction, a reentrant lock."""

    def setUp(self):
        self.module = load()

    def test_it_never_exceeds_its_capacity(self):
        store = self.module.KnowledgeStore(capacity=10)
        for index in range(100):
            store.remember(f"k{index}", index)
        self.assertEqual(len(store), 10)
        self.assertEqual(store.evicted, 90)

    def test_the_oldest_entry_is_the_one_that_goes(self):
        store = self.module.KnowledgeStore(capacity=3)
        for key in ("a", "b", "c", "d"):
            store.remember(key, key)
        self.assertEqual(store.keys(), ["b", "c", "d"])
        self.assertEqual(store.oldest(), "b")

    def test_held_plus_evicted_is_everything_written(self):
        """A lost update under concurrency would break this equality."""
        store = self.module.KnowledgeStore(capacity=50)
        errors: list[BaseException] = []

        def writer(tag: str) -> None:
            try:
                for index in range(200):
                    store.remember(f"{tag}-{index}", index)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(f"t{n}",))
                   for n in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(store) + store.evicted, 800)
        self.assertEqual(len(store), 50)

    def test_the_lock_is_reentrant_because_eviction_retakes_it(self):
        """The design names RLock. A plain Lock would deadlock on write.

        Not a style point: ``remember`` holds the lock and calls
        ``_evict_locked``, which takes it again. Swapping in a
        non-reentrant lock hangs the first write, so this asserts the
        reentrancy directly rather than risking a test that never returns.
        """
        store = self.module.KnowledgeStore(capacity=2)
        self.assertTrue(store._lock.acquire(blocking=False))
        try:
            self.assertTrue(
                store._lock.acquire(blocking=False),
                "the store's lock is not reentrant, so eviction will "
                "deadlock the writer that triggered it")
            store._lock.release()
        finally:
            store._lock.release()

    def test_the_capacity_default_is_the_designs_number(self):
        self.assertEqual(self.module.KNOWLEDGE_CAPACITY, 10_000)
        self.assertEqual(self.module.KnowledgeStore().capacity, 10_000)


class TestRegistrationIsNotLiveness(unittest.TestCase):
    """Rule 5: register on startup *and* keep beating."""

    def setUp(self):
        self.module = load()
        self.registry = self.module.AgentRegistry(ttl=2.0)

    def test_a_registered_agent_that_went_quiet_is_not_live(self):
        now = time.time()
        self.registry.register("dreamer", "ideation", now=now - 10)
        self.assertIn("dreamer", self.registry.registered())
        self.assertNotIn("dreamer", self.registry.live(now=now))

    def test_a_beat_brings_it_back(self):
        now = time.time()
        self.registry.register("dreamer", "ideation", now=now - 10)
        self.registry.heartbeat("dreamer", now=now)
        self.assertIn("dreamer", self.registry.live(now=now))

    def test_a_heartbeat_from_an_unregistered_agent_is_refused(self):
        with self.assertRaises(KeyError) as caught:
            self.registry.heartbeat("ghost")
        self.assertIn("register", str(caught.exception),
                      "the refusal should say what to do instead")

    def test_deregistering_removes_it_from_both(self):
        self.registry.register("worker", "execution")
        self.registry.deregister("worker")
        self.assertNotIn("worker", self.registry.registered())
        self.assertNotIn("worker", self.registry.live())

    def test_an_explicit_stop_clears_the_flag_and_deregisters(self):
        registry = self.module.AgentRegistry()
        agent = self.module.SpimAgent(
            "worker", "execution", registry, logging.getLogger("Agent.test"))
        agent.start()
        self.assertTrue(agent.running)
        agent.stop()
        self.assertFalse(agent.running)
        self.assertNotIn("worker", registry.registered())


class TestTheErrorThresholdIsInclusive(unittest.TestCase):
    """Rule 12: 0.05 is the threshold. Both sides of it are checked."""

    def setUp(self):
        self.module = load()

    def test_exactly_at_the_threshold_the_hub_still_accepts(self):
        monitor = self.module.ErrorRateMonitor()
        for index in range(20):
            monitor.record(index != 0)
        self.assertEqual(monitor.rate, 0.05)
        self.assertTrue(monitor.within_threshold)

    def test_one_failure_past_it_and_the_hub_stops(self):
        monitor = self.module.ErrorRateMonitor()
        for index in range(20):
            monitor.record(index > 1)
        self.assertGreater(monitor.rate, 0.05)
        self.assertFalse(monitor.within_threshold)

    def test_an_empty_monitor_is_not_in_breach(self):
        self.assertEqual(self.module.ErrorRateMonitor().rate, 0.0)

    def test_the_threshold_is_the_designs_number(self):
        self.assertEqual(self.module.ERROR_THRESHOLD, 0.05)
        self.assertEqual(self.module.ErrorRateMonitor().threshold, 0.05)


class TestTheEnvironmentIsSelectedNotDefaulted(unittest.TestCase):
    """Rule 8: a hub that believes it is in staging is the failure."""

    def setUp(self):
        self.module = load()

    def test_all_four_are_selectable(self):
        for name in self.module.ENVIRONMENTS:
            self.assertEqual(self.module.select_environment(name), name)

    def test_the_four_are_the_ones_the_design_names(self):
        self.assertEqual(
            self.module.ENVIRONMENTS,
            ("development", "staging", "production", "palantir"))

    def test_an_unknown_value_is_refused_and_the_message_lists_the_four(self):
        with self.assertRaises(ValueError) as caught:
            self.module.select_environment("prod")
        message = str(caught.exception)
        for name in self.module.ENVIRONMENTS:
            self.assertIn(name, message)

    def test_an_unset_variable_is_refused_rather_than_defaulted(self):
        with self.assertRaises(ValueError) as caught:
            self.module.select_environment(None)
        self.assertIn(self.module.ENV_VAR, str(caught.exception))


class TestTheGovernessRefusesAnUngovernedOutput(unittest.TestCase):
    """Rule 1, and the proof that the postcondition is load-bearing."""

    def setUp(self):
        self.module = load()
        self.governess = self.module.Governess(
            "high", logging.getLogger("Agent.test"))

    def test_an_output_without_the_governed_marker_is_refused(self):
        ok, why = self.governess.validate("step", {"status": "COMPLETED"})
        self.assertFalse(ok)
        self.assertIn("governed", why)

    def test_a_low_confidence_output_is_refused(self):
        ok, why = self.governess.validate(
            "step", {"governed": True, "confidence": 0.2})
        self.assertFalse(ok)
        self.assertIn("0.2", why)

    def test_something_that_is_not_a_mapping_is_refused(self):
        ok, why = self.governess.validate("step", "COMPLETED")
        self.assertFalse(ok)
        self.assertIn("not a mapping", why)

    def test_a_governed_output_passes(self):
        ok, _why = self.governess.validate("step", {"governed": True})
        self.assertTrue(ok)

    def test_the_refusals_are_counted_against_the_run(self):
        self.governess.validate("a", {"governed": True})
        self.governess.validate("b", {})
        self.assertEqual(self.governess.validated, 2)
        self.assertEqual(self.governess.rejected, ["b"])

    def test_the_ungoverned_tool_would_be_accepted_without_her(self):
        """The gate is what refuses it, not the tool's own good manners.

        Rule 1 would be unfalsifiable if every tool returned the marker,
        so the run carries one that does not. This shows the marker is the
        only thing between that tool's output and acceptance.
        """
        tools = self.module.make_tools(
            self.module.KnowledgeStore(),
            self.module.Debugger(logging.getLogger("Agent.test")),
            {})
        fn, _capability, _risk = tools["ungoverned_report"]
        output = fn(task="anything")
        self.assertNotIn("governed", output)
        ok, _why = self.governess.validate("ungoverned", output)
        self.assertFalse(ok)


class TestTheRetryBoundIsRetriesNotAttempts(unittest.TestCase):
    """Rule 4 says three *retries*, so a dead task is called four times."""

    def setUp(self):
        self.module = load()

    def test_every_worker_is_registered_with_the_retry_bound(self):
        with tempfile.TemporaryDirectory() as workspace:
            atlas = self.module.build(
                Path(workspace), self.module.KnowledgeStore(),
                self.module.Debugger(logging.getLogger("Agent.test")),
                self.module.Governess("high",
                                      logging.getLogger("Agent.test")),
                {}, False)
            try:
                bounds = {worker.max_retries
                          for worker in atlas._workers.values()}
                self.assertEqual(len(atlas._workers), 10)
                self.assertEqual(bounds, {self.module.AGENT_MAX_RETRIES})
            finally:
                atlas.close()

    def test_three_retries_means_four_calls(self):
        """The tempting fix for an off-by-one here is max_retries=2, which
        makes an assertion pass and the rule false."""
        from atlas.agents import Worker
        import inspect
        source = inspect.getsource(Worker.handle)
        self.assertIn("while attempts <= self.max_retries", source,
                      "the runtime's retry loop changed shape; the "
                      "arithmetic below is no longer the right one")
        self.assertEqual(self.module.AGENT_MAX_RETRIES + 1, 4)


class TestItDoesNotOverclaim(unittest.TestCase):
    def test_two_of_the_twenty_rules_are_reported_unmet(self):
        system = systems.get(SLUG)
        self.assertEqual(len(system.rules), 20)
        self.assertEqual(len(system.enforced), 18)
        self.assertEqual(len(system.unmet), 2)

    def test_the_unmet_rules_are_the_dashboard_and_the_agent_timeout(self):
        unmet = " ".join(rule.rule for rule in systems.get(SLUG).unmet)
        self.assertIn("WebSocket dashboard", unmet)
        self.assertIn("timeout = 30 seconds", unmet)

    def test_the_run_names_both_of_them(self):
        with run_example() as (_code, _workspace, output):
            self.assertIn("Two of the twenty catalogued rules", output)
            self.assertIn("WebSocket dashboard", output)
            self.assertIn("applied to nothing", output)

    def test_nothing_applies_the_per_agent_timeout(self):
        """The half-rule, asserted as an absence rather than apologised for.

        Every worker holds the runtime's one budget object, so there is no
        per-agent wallclock bound anywhere. If a later change gives workers
        their own budgets this fails, which is the right time to look at
        rule 7 again.
        """
        module = load()
        with tempfile.TemporaryDirectory() as workspace:
            atlas = module.build(
                Path(workspace), module.KnowledgeStore(),
                module.Debugger(logging.getLogger("Agent.test")),
                module.Governess("high", logging.getLogger("Agent.test")),
                {}, False)
            try:
                budgets = {id(worker.budget)
                           for worker in atlas._workers.values()}
                self.assertEqual(budgets, {id(atlas.budget)})
                self.assertNotEqual(atlas.budget.max_seconds,
                                    module.AGENT_TIMEOUT_SECONDS)
            finally:
                atlas.close()

    def test_the_substitutions_are_named_in_the_docstring(self):
        module = load()
        doc = (module.__doc__ or "").lower()
        for word in ("redis", "pydantic", "docker-compose",
                     "agent_profiles.yaml", "heartbeat"):
            self.assertIn(word, doc)

    def test_no_credential_literal_is_committed_in_the_module(self):
        """The run builds its fixture key at runtime. This is the check
        that no later edit pastes one in."""
        from atlas import secrets
        source = importlib.resources.files("atlas.systems").joinpath(
            "spim_agent_hub.py").read_text(encoding="utf-8")
        self.assertEqual(secrets.scan_text(source), [])


class TestTheRunIsDeterministic(unittest.TestCase):
    def test_two_runs_report_the_same_compliance(self):
        import re
        seen = []
        for _ in range(2):
            with run_example() as (code, _workspace, output):
                self.assertEqual(code, 0)
                seen.append(re.findall(r"'(?:status|error_rate|"
                                       r"outputs_validated|outputs_rejected)':"
                                       r" [^,}]+", output))
        self.assertEqual(seen[0], seen[1])
        self.assertTrue(seen[0], "the compliance status is no longer "
                                 "printed in a form this can read")


if __name__ == "__main__":
    unittest.main()
