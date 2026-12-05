"""The FDE Reflex Arc example, executing under test.

The blueprint's central claim is falsifiable and therefore worth testing
directly: *"Spokes must not depend on the Hub for runtime operation ... so
sites degrade gracefully instead of failing if it goes dark."*

So these tests stop the Hub's socket and assert that the Spoke still samples,
still evaluates invariants, still autofixes, and parks the undeliverable event
rather than raising. A Spoke that raised would take the site down with the Hub,
which is exactly what the blueprint forbids - and it is the easy mistake,
because raising is what `urlopen` does by default.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.resources
import importlib.util
import io
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

def load():
    """A fresh copy of the module, so a test may patch it without leaking.

    It lives in the package now (atlas/systems/fde_reflex_arc.py) rather than in
    examples/, which is what lets `atlas systems run` reach it from an
    ordinary pip install.
    """
    source = importlib.resources.files("atlas.systems").joinpath("fde_reflex_arc.py")
    spec = importlib.util.spec_from_file_location(
        "atlas.systems._fde_reflex_arc_under_test", str(source))
    module = importlib.util.module_from_spec(spec)
    # Loading by path drops the package context, and the module uses relative
    # imports; naming its package restores them.
    module.__package__ = "atlas.systems"
    spec.loader.exec_module(module)
    return module


@contextlib.contextmanager
def run_example(*extra: str):
    module = load()
    buffer = io.StringIO()
    with tempfile.TemporaryDirectory() as workspace:
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
            code = module.main(["--workspace", workspace, *extra])
        yield code, Path(workspace), buffer.getvalue()


@contextlib.contextmanager
def wired():
    """A built Atlas with the Hub running, torn down cleanly."""
    module = load()
    approvals: list = []
    decisions = {"approve": True}
    with tempfile.TemporaryDirectory() as workspace:
        atlas = module.build(Path(workspace), approvals, decisions=decisions)
        atlas.hub.start()
        try:
            yield module, atlas, approvals, decisions
        finally:
            with contextlib.suppress(Exception):
                atlas.hub.stop()
            atlas.store.close()
            atlas.close()


class TestTheBlueprintHolds(unittest.TestCase):
    def test_it_exits_zero(self):
        with run_example() as (code, _, output):
            self.assertEqual(code, 0, output[-4000:])

    def test_all_the_declared_outcomes_held(self):
        with run_example() as (_, _, output):
            self.assertIn("blueprint outcomes held", output)
            self.assertNotIn("MISMATCH", output)
            self.assertNotIn("NEVER REACHED", output)

    def test_the_run_answers_every_outcome_its_blueprint_declares(self):
        """The count in the headline is the declared count, not the run's.

        Before the blueprint existed this was unenforceable: the number
        printed was however many checks happened to execute, so silencing a
        scene lowered it and still read as a pass.
        """
        from atlas.systems.fde_reflex_arc import blueprint

        declared = blueprint().declared
        with run_example() as (_, _, output):
            self.assertIn(f"all {len(declared)} blueprint outcomes held",
                          output)
            for name in declared:
                self.assertIn(name, output, f"{name!r} is not in the report")

    def test_the_echo_flag_works(self):
        with run_example("--echo") as (code, _, _):
            self.assertEqual(code, 0)

    def test_it_says_what_it_does_not_implement(self):
        """Rego, NATS and signing are absent; the run must admit it."""
        with run_example() as (_, _, output):
            for absent in ("Rego", "NATS", "signing"):
                self.assertIn(absent, output)


class TestTheSpokeSurvivesTheHub(unittest.TestCase):
    """The load-bearing rule, measured with the socket closed."""

    def test_the_cycle_completes_with_the_hub_stopped(self):
        with wired() as (module, atlas, _, _):
            hub_url = atlas.hub.url
            atlas.hub.stop()
            atlas.plan(module.spoke_cycle("site-dark", "cpu", hub_url,
                                          "drop_caches"))
            result = atlas.run("hub is dark")

            self.assertTrue(result.ok, result.halted_reason)
            applied = [r.output for r in result.results
                       if r.ok and isinstance(r.output, dict)
                       and r.output.get("fixed")]
            self.assertTrue(applied, "no local autofix was applied")
            escalation = result.results[-1].output
            self.assertFalse(escalation["escalated"])
            self.assertTrue(escalation["spooled"])

    def test_the_event_is_on_disk_not_discarded(self):
        """Spooling that dropped the event would also 'not raise'."""
        with wired() as (module, atlas, _, _):
            hub_url = atlas.hub.url
            atlas.hub.stop()
            atlas.plan(module.spoke_cycle("site-dark", "disk", hub_url,
                                          "prune_images"))
            atlas.run("hub is dark")
            self.assertTrue(atlas.spool.exists())
            lines = [l for l in atlas.spool.read_text().splitlines() if l]
            self.assertEqual(len(lines), 1)
            self.assertIn("site-dark", lines[0])

    def test_the_spool_drains_when_the_hub_returns(self):
        with wired() as (module, atlas, _, _):
            hub_url = atlas.hub.url
            atlas.hub.stop()
            atlas.plan(module.spoke_cycle("site-dark", "cpu", hub_url,
                                          "drop_caches"))
            atlas.run("hub is dark")

            atlas.hub = module.HubController(atlas.store)
            atlas.hub.start()
            atlas.plan([module.Step("reflex", "flush_spool",
                                    {"hub_url": atlas.hub.url},
                                    label="flushed")])
            flushed = atlas.run("drain")
            self.assertEqual(flushed.results[0].output,
                             {"delivered": 1, "remaining": 0})
            self.assertEqual(atlas.store.count("site-dark"), 1)

    def test_a_still_dark_hub_leaves_the_spool_intact(self):
        """Draining into nothing must not silently empty the spool."""
        with wired() as (module, atlas, _, _):
            hub_url = atlas.hub.url
            atlas.hub.stop()
            atlas.plan(module.spoke_cycle("site-dark", "cpu", hub_url,
                                          "drop_caches"))
            atlas.run("hub is dark")
            atlas.plan([module.Step("reflex", "flush_spool",
                                    {"hub_url": hub_url}, label="flushed")])
            flushed = atlas.run("drain into a dark hub")
            self.assertEqual(flushed.results[0].output,
                             {"delivered": 0, "remaining": 1})
            self.assertTrue(
                [l for l in atlas.spool.read_text().splitlines() if l])


class TestTheHubDoesNotExecute(unittest.TestCase):
    def test_the_hub_may_dispatch_but_not_remediate(self):
        with wired() as (module, atlas, _, _):
            atlas.plan([module.Step("hub", "dispatch_remote_action",
                                    {"site": "s", "action": "drop_caches"},
                                    label="d")])
            self.assertTrue(atlas.run("dispatch").ok)

            atlas.plan([module.Step(
                "hub", "remediate_drop_caches",
                {"report": {"site": "s", "violations": [
                    {"invariant": "cpu_percent",
                     "remediation": "drop_caches"}]}}, label="x")])
            denied = atlas.run("hub executes", halt_on_error=False)
            self.assertFalse(denied.ok)
            self.assertIn("may not call", str(denied.results[0].error))

    def test_every_remediation_is_scoped_to_the_spoke(self):
        with wired() as (module, atlas, _, _):
            for kind in module.REMEDIATION_RISK:
                tool = atlas.tools.get(f"remediate_{kind}")
                with self.subTest(kind):
                    self.assertTrue(tool.allows("reflex"))
                    self.assertFalse(tool.allows("hub"))


class TestAutofixIsGated(unittest.TestCase):
    def test_a_high_risk_remediation_needs_approval(self):
        with wired() as (module, atlas, approvals, decisions):
            decisions["approve"] = False
            atlas.plan(module.spoke_cycle("site-x", "dead", atlas.hub.url,
                                          "reimage_spoke"))
            refused = atlas.run("reimage refused", halt_on_error=False)
            errors = " ".join(str(r.error) for r in refused.results
                              if not r.ok)
            self.assertIn("not approved", errors)
            self.assertEqual(
                [a for a in approvals
                 if a[0] == "remediate_reimage_spoke"],
                [("remediate_reimage_spoke", "high", False)])

    def test_a_low_risk_remediation_does_not(self):
        with wired() as (module, atlas, approvals, _):
            atlas.plan(module.spoke_cycle("site-y", "cpu", atlas.hub.url,
                                          "drop_caches"))
            self.assertTrue(atlas.run("cheap fix").ok)
            self.assertEqual(approvals, [])

    def test_approval_survives_a_raised_threshold(self):
        """Why `needs_approval` is set as well as the risk ceiling.

        `approval_at=Risk.HIGH` already forces a question for a HIGH-risk
        action, so removing `needs_approval` changes nothing while the policy
        stays as written. It matters when the threshold moves: an operator who
        raises `approval_at` to CRITICAL must not thereby make a site reimage
        silent. The flag is what keeps that promise.
        """
        module = load()
        approvals: list = []
        decisions = {"approve": False}
        with tempfile.TemporaryDirectory() as workspace:
            atlas = module.build(Path(workspace), approvals,
                                 decisions=decisions)
            atlas.policy = module.Policy(
                deny_prefixes=("fetch_artifact_at_runtime",),
                risk_ceiling=module.Risk.CRITICAL,
                approval_at=module.Risk.CRITICAL)
            atlas.governor.policy = atlas.policy
            atlas.hub.start()
            try:
                atlas.plan(module.spoke_cycle("site-z", "dead", atlas.hub.url,
                                              "reimage_spoke"))
                refused = atlas.run("reimage", halt_on_error=False)
                errors = " ".join(str(r.error) for r in refused.results
                                  if not r.ok)
                self.assertIn("not approved", errors)
            finally:
                with contextlib.suppress(Exception):
                    atlas.hub.stop()
                atlas.store.close()
                atlas.close()

    def test_the_risk_table_is_what_the_tools_carry(self):
        with wired() as (module, atlas, _, _):
            for kind, risk in module.REMEDIATION_RISK.items():
                tool = atlas.tools.get(f"remediate_{kind}")
                with self.subTest(kind):
                    self.assertEqual(tool.risk, risk)
                    self.assertEqual(tool.needs_approval,
                                     risk is module.Risk.HIGH)


class TestArtifactAdmission(unittest.TestCase):
    def test_a_complete_artifact_is_admitted_and_cached(self):
        with wired() as (module, atlas, _, _):
            good = module.artifact("agent", "payload")
            atlas.plan([module.Step("admission", "admit_artifact",
                                    {"artifact": good}, label="a")])
            self.assertTrue(atlas.run("admit").ok)
            self.assertTrue((atlas.cache / "agent.json").exists())

    def test_missing_provenance_is_refused_and_not_cached(self):
        with wired() as (module, atlas, _, _):
            bad = module.artifact("mystery", "payload", commit=None, deps=None)
            atlas.plan([module.Step("admission", "admit_artifact",
                                    {"artifact": bad}, label="a")])
            outcome = atlas.run("admit", halt_on_error=False)
            self.assertFalse(outcome.ok)
            self.assertFalse((atlas.cache / "mystery.json").exists())

    def test_a_tampered_payload_is_refused(self):
        with wired() as (module, atlas, _, _):
            bad = module.artifact("tampered", "payload", corrupt=True)
            atlas.plan([module.Step("admission", "admit_artifact",
                                    {"artifact": bad}, label="a")])
            outcome = atlas.run("admit", halt_on_error=False)
            self.assertFalse(outcome.ok)
            self.assertIn("checksum", str(outcome.results[0].error))

    def test_a_runtime_fetch_is_denied_by_policy(self):
        """And the tool raises if it ever runs, so a silent pass is impossible."""
        with wired() as (module, atlas, _, _):
            atlas.plan([module.Step(
                "admission", "fetch_artifact_at_runtime",
                {"name": "agent", "url": "https://example.com/a"}, label="f")])
            denied = atlas.run("runtime fetch", halt_on_error=False)
            self.assertFalse(denied.ok)
            self.assertIn("deny list", str(denied.results[0].error))


class TestTheAdmissionGateIsEnforcedTwice(unittest.TestCase):
    """Two mechanisms, two different jobs - worth pinning separately.

    The first attempt at this test asserted that removing the postcondition
    would let a tampered artifact into the cache. It does not: `admit_artifact`
    refuses the write itself. So the postcondition is not what protects the
    cache - it is what stops the *run* from reporting success over a refused
    artifact, which is how an unadmitted build would otherwise slip through a
    pipeline that trusts `result.ok`.
    """

    def test_the_tool_guards_the_cache_on_its_own(self):
        with wired() as (module, atlas, _, _):
            atlas.verifier._scoped = [
                rule for rule in atlas.verifier._scoped
                if rule.action != "admit_artifact"]
            bad = module.artifact("tampered", "payload", corrupt=True)
            atlas.plan([module.Step("admission", "admit_artifact",
                                    {"artifact": bad}, label="a")])
            atlas.run("admit without the postcondition")
            self.assertFalse((atlas.cache / "tampered.json").exists())

    def test_without_the_postcondition_the_run_falsely_reports_success(self):
        with wired() as (module, atlas, _, _):
            atlas.verifier._scoped = [
                rule for rule in atlas.verifier._scoped
                if rule.action != "admit_artifact"]
            bad = module.artifact("tampered", "payload", corrupt=True)
            atlas.plan([module.Step("admission", "admit_artifact",
                                    {"artifact": bad}, label="a")])
            outcome = atlas.run("admit without the postcondition")
            self.assertTrue(outcome.ok)
            self.assertFalse(outcome.results[0].output["admitted"])

    def test_with_the_postcondition_the_run_fails(self):
        with wired() as (module, atlas, _, _):
            bad = module.artifact("tampered", "payload", corrupt=True)
            atlas.plan([module.Step("admission", "admit_artifact",
                                    {"artifact": bad}, label="a")])
            outcome = atlas.run("admit", halt_on_error=False)
            self.assertFalse(outcome.ok)


class TestBoundedHubStorage(unittest.TestCase):
    def test_a_site_is_trimmed_to_the_newest_thousand(self):
        module = load()
        with tempfile.TemporaryDirectory() as tmp:
            store = module.HubStore(Path(tmp) / "events.sqlite")
            try:
                now = time.time()
                for index in range(module.EVENTS_PER_SITE + 25):
                    store.push("s", "v", now, {"n": index})
                self.assertEqual(store.count("s"), module.EVENTS_PER_SITE)
                rows = store.db.execute(
                    "SELECT payload FROM events WHERE site = ?"
                    " ORDER BY id ASC LIMIT 1", ("s",)).fetchone()
                self.assertIn('"n": 25', rows[0])
            finally:
                store.close()

    def test_sites_are_bounded_independently(self):
        module = load()
        with tempfile.TemporaryDirectory() as tmp:
            store = module.HubStore(Path(tmp) / "events.sqlite")
            try:
                now = time.time()
                for index in range(module.EVENTS_PER_SITE + 10):
                    store.push("busy", "v", now, {"n": index})
                store.push("quiet", "v", now, {"n": 0})
                self.assertEqual(store.count("busy"), module.EVENTS_PER_SITE)
                self.assertEqual(store.count("quiet"), 1)
            finally:
                store.close()


class TestTheCorrelator(unittest.TestCase):
    def setUp(self):
        self.module = load()

    def test_the_same_violation_across_sites_crosses_the_threshold(self):
        with wired() as (module, atlas, _, _):
            now = time.time()
            for site in ("a", "b", "c"):
                atlas.store.push(site, "disk_free_percent", now, {})
            atlas.plan([
                module.Step("correlate", "correlate_violations",
                            {"violation": "disk_free_percent", "now": now},
                            label="c"),
                module.Step("correlate", "compile_feedback",
                            {"correlation": "${c}"}, label="f")])
            result = atlas.run("correlate")
            self.assertTrue(result.results[-1].output["filed"])

    def test_one_site_does_not(self):
        with wired() as (module, atlas, _, _):
            now = time.time()
            atlas.store.push("a", "cpu_percent", now, {})
            atlas.plan([
                module.Step("correlate", "correlate_violations",
                            {"violation": "cpu_percent", "now": now},
                            label="c"),
                module.Step("correlate", "compile_feedback",
                            {"correlation": "${c}"}, label="f")])
            result = atlas.run("correlate")
            self.assertFalse(result.results[-1].output["filed"])

    def test_events_outside_the_window_do_not_count(self):
        module = self.module
        with tempfile.TemporaryDirectory() as tmp:
            store = module.HubStore(Path(tmp) / "e.sqlite")
            try:
                now = time.time()
                stale = now - module.CORRELATION_WINDOW_S - 1
                for site in ("a", "b", "c"):
                    store.push(site, "v", stale, {})
                _, correlate, _ = module.make_hub_tools(store, None)
                self.assertFalse(
                    correlate("v", now)["crosses_threshold"])
            finally:
                store.close()


class TestInvariantEvaluation(unittest.TestCase):
    def setUp(self):
        self.module = load()

    def test_a_healthy_reading_has_no_violations(self):
        report = self.module.evaluate_invariants(
            self.module.sample_host("s", "none"))
        self.assertTrue(report["healthy"])
        self.assertEqual(report["violations"], [])

    def test_each_pressure_names_its_prescribed_remediation(self):
        expected = {"cpu": "drop_caches", "disk": "prune_images",
                    "drift": "resync_config", "dead": "reimage_spoke"}
        for pressure, remediation in expected.items():
            with self.subTest(pressure):
                report = self.module.evaluate_invariants(
                    self.module.sample_host("s", pressure))
                self.assertFalse(report["healthy"])
                self.assertEqual(
                    [v["remediation"] for v in report["violations"]],
                    [remediation])

    def test_evaluation_has_no_side_effects(self):
        reading = self.module.sample_host("s", "cpu")
        before = dict(reading)
        self.module.evaluate_invariants(reading)
        self.assertEqual(reading, before)

    def test_config_drift_is_measured_against_the_golden_hash(self):
        module = self.module
        self.assertEqual(
            module.GOLDEN_HASH,
            hashlib.sha256(module.GOLDEN_CONFIG.encode()).hexdigest()[:16])
        drifted = module.sample_host("s", "drift")
        self.assertNotEqual(drifted["config_hash"], module.GOLDEN_HASH)

    def test_resync_writes_the_golden_config_back(self):
        with wired() as (module, atlas, _, _):
            atlas.plan(module.spoke_cycle("site-d", "drift", atlas.hub.url,
                                          "resync_config"))
            self.assertTrue(atlas.run("resync").ok)
            self.assertEqual((atlas.cache / "config.json").read_text(),
                             module.GOLDEN_CONFIG)


if __name__ == "__main__":
    unittest.main()
