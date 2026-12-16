"""Real-Time Agent Source Allocation Pipeline: the tenth system, eight of eight.

Every rule is enforced, so most of this file breaks an input and checks the
refusal, rather than watching the mechanism work. The controller and the
sources are real HTTP servers here too: the health probe is a socket call,
and a test that stubbed it would be testing the stub.

Rule 5, that agents hardcode nothing, is satisfied perfectly by an agent
that does nothing. So it is tested the way AEGIS's absence rules are, by
offering the defect and watching it refused: an endpoint, an address, a
credential, ``eval`` and a shell, each in otherwise clean agent code.
"""
from __future__ import annotations

import ast
import inspect
import json
import textwrap
import threading
import unittest
import urllib.error
import urllib.request

from atlas import catalog, systems
from atlas.runtime import Atlas
from atlas.systems import real_time_agent_source_allocation_pipeline as ap

from .helpers import temp_workspace

SLUG = "real-time-agent-source-allocation-pipeline"


class Live(unittest.TestCase):
    """A controller and its sources, serving, with the starting manifests."""

    def setUp(self) -> None:
        self.fleet = ap.assemble()
        self.addCleanup(self.fleet.close)
        self.repo = self.fleet.repo
        self.controller = self.fleet.controller
        self.clock = self.fleet.clock
        self.rev = self.repo.commit(ap.initial_tree(), "test", "start")
        self.controller.apply(self.repo, self.rev)

    def set_capacity(self, name: str, capacity: int) -> str:
        type_, pool, _ = ap.SOURCES[name]
        revision = self.repo.commit(
            {f"{ap.SOURCES_DIR}{name}.json":
             ap.manifest(name, type_, pool, capacity)}, "operator", "cut")
        self.controller.apply(self.repo, revision)
        return revision

    def get(self, url: str, headers=None) -> int:
        request = urllib.request.Request(url, headers=dict(headers or {}))
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code

    def post(self, path: str, body) -> tuple[int, dict]:
        request = urllib.request.Request(
            self.fleet.controller_server.url + path,
            data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")


# ===========================================================================
# The run, and the catalogue
# ===========================================================================


class TestTheRunHoldsItsBlueprint(unittest.TestCase):
    def test_the_run_exits_zero_and_answers_every_outcome(self):
        with temp_workspace() as ws:
            self.assertEqual(ap.main(["--workspace", str(ws)]), 0)

    def test_the_blueprint_can_be_printed_without_running(self):
        self.assertEqual(ap.main(["--blueprint"]), 0)

    def test_forty_two_outcomes_over_eight_rules(self):
        self.assertEqual(len(ap.blueprint().declared), 42)

    def test_a_blueprint_that_has_not_run_cannot_report_a_pass(self):
        bp = ap.blueprint()
        self.assertEqual(len(bp.unreached), len(bp.declared))
        self.assertFalse(bp.ok)

    def test_a_second_run_in_the_same_workspace_passes_too(self):
        with temp_workspace() as ws:
            self.assertEqual(ap.main(["--workspace", str(ws)]), 0)
            self.assertEqual(ap.main(["--workspace", str(ws)]), 0)


class TestTheRulesAreTheCataloguesOwn(unittest.TestCase):
    def test_the_rules_match_the_catalogue_page_verbatim(self):
        registered = [r.rule for r in systems.get(SLUG).rules]
        self.assertEqual(registered, list(catalog.get(SLUG).governance))

    def test_all_eight_are_enforced(self):
        system = systems.get(SLUG)
        self.assertEqual((len(system.rules), len(system.enforced),
                          len(system.unmet)), (8, 8, 0))

    def test_the_five_agents_are_the_pages_own(self):
        named = tuple(agent.name for agent in catalog.get(SLUG).agents)
        self.assertEqual(ap.AGENTS, named)

    def test_what_was_not_built_is_in_the_module_too(self):
        for entry in systems.get(SLUG).not_implemented:
            longest = max(entry.split(), key=len).strip(",:")
            self.assertIn(longest, ap.__doc__, entry)


# ===========================================================================
# Rule 1: sixty-second leases
# ===========================================================================


class TestLeases(Live):
    def test_a_lease_is_issued_for_sixty_seconds(self):
        lease = self.controller.allocate("a", "contended", 10)
        self.assertEqual(lease.expires - lease.issued, ap.LEASE_SECONDS)
        self.assertEqual(ap.LEASE_SECONDS, 60.0)

    def test_renewal_counts_from_the_renewal_not_the_old_expiry(self):
        lease = self.controller.allocate("a", "contended", 10)
        self.clock.advance(45)
        renewed = self.controller.renew("a", lease.lease)
        self.assertEqual(renewed.expires, 45 + 60)

    def test_a_lease_ends_at_exactly_sixty_seconds(self):
        lease = self.controller.allocate("a", "contended", 100)
        self.clock.advance(59.9)
        self.assertEqual(self.controller.reap(), [])
        self.clock.advance(0.1)
        self.assertEqual(self.controller.reap(), [lease.lease])

    def test_a_dead_agents_source_is_reassigned(self):
        self.controller.allocate("dead", "contended", 100)
        with self.assertRaises(ap.AllocationRefused):
            self.controller.allocate("next", "contended", 100)
        self.clock.advance(60)
        self.assertEqual(
            self.controller.allocate("next", "contended", 100).source,
            "contended")

    def test_a_lapsed_lease_cannot_be_renewed(self):
        lease = self.controller.allocate("a", "contended", 10)
        self.clock.advance(61)
        with self.assertRaises(ap.LeaseExpired) as caught:
            self.controller.renew("a", lease.lease)
        self.assertEqual(caught.exception.error, "lease expired")

    def test_an_expired_token_is_refused_before_anything_reaps_it(self):
        lease = self.controller.allocate("a", "contended", 10)
        self.clock.advance(60)
        self.assertIn(lease.lease, self.controller.leases)
        self.assertEqual(self.controller.authorize("contended", lease.token),
                         (False, "lease expired"))

    def test_an_unknown_lease_is_not_renewed(self):
        with self.assertRaises(ap.UnknownLease):
            self.controller.renew("a", "L9999")


# ===========================================================================
# Rule 2: only the owner renews
# ===========================================================================


class TestOwnership(Live):
    def test_another_agent_is_told_not_owner(self):
        lease = self.controller.allocate("owner", "contended", 10)
        with self.assertRaises(ap.NotOwner) as caught:
            self.controller.renew("intruder", lease.lease)
        self.assertEqual(caught.exception.error, "not owner")

    def test_the_refusal_changes_nothing(self):
        lease = self.controller.allocate("owner", "contended", 10)
        self.clock.advance(30)
        with self.assertRaises(ap.NotOwner):
            self.controller.renew("intruder", lease.lease)
        self.assertEqual(self.controller.leases[lease.lease].expires, 60)
        self.assertEqual(self.controller.leases[lease.lease].agent, "owner")
        self.assertEqual(self.controller.renew("owner", lease.lease).expires,
                         90)

    def test_names_alike_are_still_different_owners(self):
        """Pods are named by kind and number, so neighbours share a prefix."""
        lease = self.controller.allocate("scraper-1", "contended", 10)
        with self.assertRaises(ap.NotOwner):
            self.controller.renew("scraper-12", lease.lease)
        with self.assertRaises(ap.NotOwner):
            self.controller.renew("scraper-", lease.lease)

    def test_over_http_it_is_a_403_saying_not_owner(self):
        status, body = self.post("/allocate", {"agent": "owner",
                                               "pool": "contended",
                                               "rate": 10})
        self.assertEqual(status, 200)
        refused = self.post("/renew", {"agent": "intruder",
                                       "lease": body["lease"]})
        self.assertEqual(refused, (403, {"error": "not owner"}))

    def test_the_check_runs_before_the_capacity_check(self):
        """An intruder must not learn the source is over capacity."""
        lease = self.controller.allocate("owner", "contended", 100)
        self.set_capacity("contended", 10)
        with self.assertRaises(ap.NotOwner):
            self.controller.renew("intruder", lease.lease)


# ===========================================================================
# Rule 3: capacity
# ===========================================================================


class TestCapacity(Live):
    def test_a_lease_past_capacity_is_refused(self):
        self.controller.allocate("a", "contended", 70)
        with self.assertRaises(ap.AllocationRefused) as caught:
            self.controller.allocate("b", "contended", 31)
        self.assertIn("no capacity", caught.exception.error)

    def test_filling_capacity_exactly_is_allowed(self):
        self.controller.allocate("a", "contended", 70)
        self.controller.allocate("b", "contended", 30)
        self.assertEqual(self.controller.load("contended"), 100)

    def test_concurrent_allocation_never_overshoots(self):
        gate = threading.Barrier(20)
        granted = []

        def ask(n: int) -> None:
            gate.wait()
            try:
                granted.append(self.controller.allocate(f"a{n}", "contended",
                                                        15))
            except ap.AllocationRefused:
                pass

        threads = [threading.Thread(target=ask, args=(n,)) for n in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(len(granted), 6)
        self.assertEqual(self.controller.load("contended"), 90)

    def test_a_lowered_capacity_stops_new_assignments(self):
        self.controller.allocate("a", "contended", 40)
        self.set_capacity("contended", 40)
        with self.assertRaises(ap.AllocationRefused):
            self.controller.allocate("b", "contended", 1)

    def test_capacity_zero_stops_every_assignment(self):
        self.set_capacity("contended", 0)
        with self.assertRaises(ap.AllocationRefused):
            self.controller.allocate("a", "contended", 1)

    def test_a_renewal_that_keeps_a_source_over_capacity_is_refused(self):
        lease = self.controller.allocate("a", "contended", 60)
        self.set_capacity("contended", 50)
        with self.assertRaises(ap.AllocationRefused) as caught:
            self.controller.renew("a", lease.lease)
        self.assertEqual(caught.exception.error, "over capacity")

    def test_a_renewal_within_a_lowered_capacity_is_allowed(self):
        lease = self.controller.allocate("a", "contended", 30)
        self.set_capacity("contended", 30)
        self.assertEqual(self.controller.renew("a", lease.lease).lease,
                         lease.lease)

    def test_a_rate_must_be_a_positive_whole_number(self):
        for rate in (0, -5, 2.5, True, "10"):
            with self.subTest(rate=rate), self.assertRaises(ap.BadRequest):
                self.controller.allocate("a", "contended", rate)

    def test_pools_are_separate(self):
        self.controller.allocate("a", "contended", 100)
        self.assertEqual(self.controller.allocate("b", "public-api", 100)
                         .source, "api-slot-a")


# ===========================================================================
# Rule 4: health before assignment
# ===========================================================================


class TestHealth(Live):
    def test_a_failed_source_is_never_assigned(self):
        self.fleet.gateway.fail("cache-0")
        for n in range(4):
            lease = self.controller.allocate(f"a{n}", "feature-cache", 10)
            self.assertEqual(lease.source, "cache-1")
        self.assertFalse(self.controller.sources["cache-0"].available)

    def test_the_probe_comes_immediately_before_the_issue(self):
        lease = self.controller.allocate("a", "archive", 10)
        probe, issued = self.controller.events[-2:]
        self.assertEqual((probe.kind, probe.source, probe.detail["healthy"]),
                         ("probe", lease.source, True))
        self.assertEqual((issued.kind, issued.seq), ("issued", probe.seq + 1))

    def test_with_every_candidate_failed_nothing_is_issued(self):
        self.fleet.gateway.fail("archive-a")
        self.fleet.gateway.fail("archive-b")
        with self.assertRaises(ap.AllocationRefused):
            self.controller.allocate("a", "archive", 10)
        self.assertEqual(self.controller.issued, {})

    def test_a_source_nobody_answers_for_is_unhealthy(self):
        controller = ap.AllocationController(
            self.clock, {"source-gateway": "http://127.0.0.1:9"})
        controller.apply(self.repo, self.rev)
        self.assertFalse(controller.check_health(
            controller.sources["archive-a"]))

    def test_reconcile_moves_leases_and_resync_reports_them(self):
        lease = self.controller.allocate("a", "archive", 10)
        self.assertEqual(lease.source, "archive-a")
        self.fleet.gateway.fail("archive-a")
        report = self.controller.reconcile()
        self.assertEqual(report["unavailable"], ["archive-a"])
        moved = self.controller.resync("a")
        self.assertEqual([m["source"] for m in moved], ["archive-b"])
        self.assertNotEqual(moved[0]["lease"], lease.lease)
        self.assertEqual(self.controller.authorize("archive-a", lease.token),
                         (False, "no live lease carries this token"))

    def test_the_mark_holds_until_reconcile_probes_again(self):
        """Marking is what takes a source out of rotation. A source that
        comes back is not re-probed on every request; reconcile does that."""
        self.fleet.gateway.fail("cache-0")
        self.controller.allocate("a", "feature-cache", 10)
        self.fleet.gateway.recover("cache-0")
        mark = len(self.controller.events)
        lease = self.controller.allocate("b", "feature-cache", 10)
        self.assertEqual(lease.source, "cache-1")
        self.assertEqual(sum(e.kind == "probe" and e.source == "cache-0"
                             for e in self.controller.events[mark:]), 0)

    def test_a_recovered_source_is_assigned_again(self):
        self.fleet.gateway.fail("archive-a")
        self.controller.reconcile()
        self.fleet.gateway.recover("archive-a")
        self.controller.reconcile()
        self.assertTrue(self.controller.sources["archive-a"].available)
        self.assertEqual(self.controller.allocate("a", "archive", 10).source,
                         "archive-a")

    def test_a_renewal_on_a_failed_source_is_refused(self):
        lease = self.controller.allocate("a", "archive", 10)
        self.fleet.gateway.fail(lease.source)
        self.controller.check_health(self.controller.sources[lease.source])
        with self.assertRaises(ap.AllocationRefused):
            self.controller.renew("a", lease.lease)


class TestTheSelectionStrategies(Live):
    def test_least_loaded_spreads(self):
        sources = [self.controller.allocate(f"a{n}", "archive", 10).source
                   for n in range(4)]
        self.assertEqual(sources.count("archive-a"), 2)

    def test_priority_prefers_the_higher(self):
        controller = ap.AllocationController(self.clock,
                                             self.controller.services,
                                             strategy="priority")
        revision = self.repo.commit({f"{ap.SOURCES_DIR}archive-b.json":
                                     ap.manifest("archive-b", "s3", "archive",
                                                 100, priority=3)}, "o", "p")
        controller.apply(self.repo, revision)
        self.assertEqual({controller.allocate(f"a{n}", "archive", 10).source
                          for n in range(3)}, {"archive-b"})

    def test_round_robin_alternates(self):
        controller = ap.AllocationController(self.clock,
                                             self.controller.services,
                                             strategy="round-robin")
        controller.apply(self.repo, self.rev)
        self.assertEqual([controller.allocate(f"a{n}", "archive", 1).source
                          for n in range(4)],
                         ["archive-a", "archive-b", "archive-a", "archive-b"])

    def test_an_unknown_strategy_is_refused(self):
        with self.assertRaises(ValueError):
            ap.AllocationController(self.clock, {}, strategy="random")


# ===========================================================================
# Rule 5: nothing hardcoded
# ===========================================================================


class TestNothingHardcoded(Live):
    def test_the_agent_code_is_clean(self):
        self.assertEqual(ap.security_findings(ap.AGENT_PATH, ap.AGENT_SOURCE),
                         [])
        self.assertNotIn(ap.LEASE_HEADER, ap.AGENT_SOURCE)
        for name in ap.SOURCES:
            self.assertNotIn(name, ap.AGENT_SOURCE)

    def test_each_kind_of_hardcoding_is_found(self):
        offered = {
            "a URL": 'ENDPOINT = "https://bucket.example/archive"\n',
            "a redis URL": 'CACHE = "redis://cache-0:6379"\n',
            "an address": 'HOST = "10.0.4.17:8080"\n',
            "a credential": f'api_key = "{ap._fake_credential()}"\n',
            "eval": 'x = eval("1")\n',
            "a shell": ('import subprocess\n'
                        'subprocess.run("ls", shell=True)\n'),
            "os.system": 'import os\nos.system("ls")\n',
        }
        for what, text in offered.items():
            with self.subTest(what):
                self.assertTrue(ap.security_findings("agents/x.py", text))

    def test_an_environment_variable_name_is_not_a_finding(self):
        text = 'url = env["CONTROLLER_URL"]\nkey_env = "API_KEY"\n'
        self.assertEqual(ap.security_findings("agents/x.py", text), [])

    def test_the_lease_carries_the_endpoint_and_a_header(self):
        lease = self.controller.allocate("a", "contended", 10)
        told = self.controller.describe(lease)
        self.assertEqual(told["endpoint"],
                         self.fleet.gateway.url + "/sources/contended")
        self.assertEqual(told["headers"], {ap.LEASE_HEADER: lease.token})

    def test_tokens_are_per_lease(self):
        tokens = {self.controller.allocate(f"a{n}", "contended", 1).token
                  for n in range(20)}
        self.assertEqual(len(tokens), 20)

    def test_the_sources_refuse_without_a_live_lease(self):
        lease = self.controller.allocate("a", "contended", 10)
        url = self.controller.describe(lease)["endpoint"] + "/data"
        self.assertEqual(self.get(url), 401)
        self.assertEqual(self.get(url, {ap.LEASE_HEADER: "guess"}), 403)
        self.assertEqual(self.get(url, {ap.LEASE_HEADER: lease.token}), 200)

    def test_a_lease_opens_only_its_own_source(self):
        lease = self.controller.allocate("a", "contended", 10)
        other = self.controller.endpoint(
            self.controller.sources["api-slot-a"]) + "/data"
        self.assertEqual(self.get(other, {ap.LEASE_HEADER: lease.token}), 403)

    def test_an_agent_from_the_image_learns_everything_at_startup(self):
        agent_class = ap.load_agent_class(ap.AGENT_SOURCE, "image")
        agent = agent_class.from_env({
            "AGENT_NAME": "pod-1", "AGENT_KIND": "scraper",
            "SOURCE_POOL": "public-api", "AGENT_RATE": "10",
            "CONTROLLER_URL": self.fleet.controller_server.url})
        self.assertIsNone(agent.lease)
        agent.start()
        self.assertEqual(agent.work()[0], 200)
        self.assertEqual(agent.lease["source"], "api-slot-a")


# ===========================================================================
# Rule 6: the policy path
# ===========================================================================


class TestThePolicyRepository(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = ap.PolicyRepo()
        self.first = self.repo.commit({"a.txt": "one\n"}, "x", "first")
        self.second = self.repo.commit({"a.txt": "two\n", "b.txt": "b\n"},
                                       "y", "second")

    def test_a_commit_id_covers_its_content_parent_author_and_message(self):
        ids = {ap.PolicyRepo._commit_id({"a": "1"}, None, "x", "m"),
               ap.PolicyRepo._commit_id({"a": "2"}, None, "x", "m"),
               ap.PolicyRepo._commit_id({"a": "1"}, "p", "x", "m"),
               ap.PolicyRepo._commit_id({"a": "1"}, None, "z", "m"),
               ap.PolicyRepo._commit_id({"a": "1"}, None, "x", "n")}
        self.assertEqual(len(ids), 5)

    def test_files_are_read_at_a_revision(self):
        self.assertEqual(self.repo.read(self.first, "a.txt"), "one\n")
        self.assertEqual(self.repo.read(self.second, "a.txt"), "two\n")
        self.assertNotIn("b.txt", self.repo.files(self.first))

    def test_a_deletion_is_a_commit_too(self):
        third = self.repo.commit({"b.txt": None}, "y", "drop b")
        self.assertNotIn("b.txt", self.repo.files(third))

    def test_a_commit_needs_an_author_and_a_message(self):
        with self.assertRaises(ValueError):
            self.repo.commit({"c": "c"}, "", "m")
        with self.assertRaises(ValueError):
            self.repo.commit({"c": "c"}, "x", "")

    def test_the_diff_is_line_by_line(self):
        diff = self.repo.diff(self.first, self.second)
        self.assertIn("-one", diff)
        self.assertIn("+two", diff)
        self.assertIn("+++ b/b.txt", diff)

    def test_the_history_verifies_and_each_kind_of_tamper_is_found(self):
        self.assertEqual(self.repo.verify(), [])
        blob = self.repo.commits[self.first].tree["a.txt"]
        edited = self.repo.copy()
        edited.blobs[blob] = "uno\n"
        reordered = self.repo.copy()
        reordered.order.reverse()
        renamed = self.repo.copy()
        commit = renamed.commits[self.second]
        renamed.commits[self.second] = ap.Commit(
            commit.id, commit.parent, commit.tree, "mallory", commit.message)
        for twin in (edited, reordered, renamed):
            with self.subTest():
                self.assertTrue(twin.verify())


class TestApplyingSources(Live):
    def test_each_source_records_the_revision_it_came_from(self):
        self.assertEqual({s.revision for s in
                          self.controller.sources.values()}, {self.rev})

    def test_a_revision_never_committed_is_refused(self):
        with self.assertRaises(ap.ApplyRefused):
            self.controller.apply(self.repo, "0" * 64)

    def test_one_bad_manifest_refuses_the_whole_revision(self):
        before = {n: s.capacity for n, s in self.controller.sources.items()}
        bad = self.repo.commit({
            f"{ap.SOURCES_DIR}archive-a.json":
                ap.manifest("archive-a", "s3", "archive", 50),
            f"{ap.SOURCES_DIR}zz.json": "{not json"}, "o", "bad")
        with self.assertRaises(ap.ApplyRefused):
            self.controller.apply(self.repo, bad)
        self.assertEqual({n: s.capacity for n, s in
                          self.controller.sources.items()}, before)
        self.assertEqual(self.controller.revision, self.rev)

    def test_a_manifest_outside_the_directory_is_not_applied(self):
        self.assertIn("k8s/drafts/archive-c.json", self.repo.files(self.rev))
        self.assertNotIn("archive-c", self.controller.sources)

    def test_only_apply_writes_the_source_table(self):
        """There is no second path: no other method assigns a source."""
        tree = ast.parse(textwrap.dedent(
            inspect.getsource(ap.AllocationController)))
        writers = set()
        for method in tree.body[0].body:
            if not isinstance(method, ast.FunctionDef):
                continue
            for node in ast.walk(method):
                if isinstance(node, ast.Subscript) and \
                        isinstance(node.ctx, ast.Store) and \
                        ast.unparse(node.value) == "self.sources":
                    writers.add(method.name)
        self.assertEqual(writers, {"apply"})

    def test_the_schema_refuses_each_kind_of_mistake(self):
        good = json.loads(ap.manifest("s", "s3", "p", 10))
        mistakes = {
            "apiVersion": lambda m: m.update(apiVersion="v2"),
            "kind": lambda m: m.update(kind="Pod"),
            "metadata.name": lambda m: m["metadata"].update(name="other"),
            "spec.type": lambda m: m["spec"].update(type="ftp"),
            "a negative capacity": lambda m: m["spec"].update(capacity=-1),
            "a fractional capacity": lambda m: m["spec"].update(capacity=1.5),
            "a boolean capacity": lambda m: m["spec"].update(capacity=True),
            "spec.pool": lambda m: m["spec"].pop("pool"),
            "spec.service": lambda m: m["spec"].update(service=""),
            "spec.path": lambda m: m["spec"].update(path="sources/s"),
            "spec.priority": lambda m: m["spec"].update(priority="high"),
        }
        self.assertEqual(ap.validate_source("k8s/sources/s.json",
                                            json.dumps(good))["capacity"], 10)
        for what, mistake in mistakes.items():
            manifest = json.loads(json.dumps(good))
            mistake(manifest)
            with self.subTest(what), self.assertRaises(ap.ApplyRefused):
                ap.validate_source("k8s/sources/s.json", json.dumps(manifest))

    def test_availability_survives_a_reapply(self):
        self.fleet.gateway.fail("archive-a")
        self.controller.check_health(self.controller.sources["archive-a"])
        self.controller.apply(self.repo, self.set_capacity("archive-a", 50))
        self.assertFalse(self.controller.sources["archive-a"].available)


# ===========================================================================
# Rule 7: the CI test stage
# ===========================================================================


def repo_with(agent_source: str, test_source: str = ap.TEST_SOURCE):
    repo = ap.PolicyRepo()
    tree = ap.initial_tree()
    tree[ap.AGENT_PATH] = agent_source
    tree[ap.TEST_PATH] = test_source
    return repo, repo.commit(tree, "dev", "change")


class TestTheTestStage(unittest.TestCase):
    def test_the_clean_tree_passes(self):
        report = ap.TestStage().run(*repo_with(ap.AGENT_SOURCE))
        self.assertTrue(report.passed, report.summary())
        self.assertEqual(report.tests_run, 5)

    def test_each_defect_fails_for_its_own_reason(self):
        reasons = {"lint": "imported and unused", "credential": "credential",
                   "endpoint": "hardcoded endpoint", "tests": "test failed"}
        for defect, reason in reasons.items():
            report = ap.TestStage().run(*repo_with(ap.defects()[defect]))
            with self.subTest(defect):
                self.assertFalse(report.passed)
                self.assertIn(reason, report.summary())

    def test_the_crash_passes_ci_which_is_why_the_rollout_gate_exists(self):
        self.assertTrue(ap.TestStage().run(
            *repo_with(ap.defects()["crash"])).passed)

    def test_lint_finds_each_thing_it_claims_to(self):
        cases = {
            "syntax error": "def f(:\n",
            "line too long": "x = 1" + " " * 0 + "#" * 100 + "\n",
            "trailing whitespace": "x = 1 \n",
            "imported and unused": "import os\n",
            "bare except": "try:\n    pass\nexcept:\n    pass\n",
        }
        for word, text in cases.items():
            with self.subTest(word):
                self.assertTrue(any(word in finding for finding in
                                    ap.lint("x.py", text)), ap.lint("x.py",
                                                                    text))

    def test_lint_passes_both_files_of_the_clean_tree(self):
        self.assertEqual(ap.lint(ap.AGENT_PATH, ap.AGENT_SOURCE), [])
        self.assertEqual(ap.lint(ap.TEST_PATH, ap.TEST_SOURCE), [])

    def test_a_test_file_with_no_tests_does_not_pass(self):
        report = ap.TestStage().run(*repo_with(ap.AGENT_SOURCE,
                                               "import unittest\n"
                                               "assert unittest\n"))
        self.assertEqual(report.tests_run, 0)
        self.assertFalse(report.passed)
        self.assertIn("no tests ran", report.summary())

    def test_agent_code_that_will_not_load_fails_the_tests(self):
        ran, failures = ap.run_unit_tests("raise SystemError('no')\n",
                                          ap.TEST_SOURCE)
        self.assertEqual(ran, 0)
        self.assertIn("could not load", failures[0])


class TestTheBuildStage(unittest.TestCase):
    def test_build_needs_a_report(self):
        repo, revision = repo_with(ap.AGENT_SOURCE)
        with self.assertRaises(ap.BuildRefused):
            ap.BuildStage().build(repo, revision, None)

    def test_build_refuses_a_failing_report(self):
        repo, revision = repo_with(ap.defects()["lint"])
        report = ap.TestStage().run(repo, revision)
        with self.assertRaises(ap.BuildRefused) as caught:
            ap.BuildStage().build(repo, revision, report)
        self.assertIn("the test stage failed", str(caught.exception))

    def test_build_refuses_a_report_for_another_tree(self):
        repo, clean = repo_with(ap.AGENT_SOURCE)
        report = ap.TestStage().run(repo, clean)
        dirty = repo.commit({ap.AGENT_PATH: ap.defects()["endpoint"]}, "d",
                            "sneak")
        with self.assertRaises(ap.BuildRefused) as caught:
            ap.BuildStage().build(repo, dirty, report)
        self.assertEqual(str(caught.exception),
                         "the test report is for a different tree")

    def test_a_manifest_change_does_not_invalidate_the_report(self):
        """The report covers the code; policy changes do not need retesting."""
        repo, clean = repo_with(ap.AGENT_SOURCE)
        report = ap.TestStage().run(repo, clean)
        later = repo.commit({f"{ap.SOURCES_DIR}contended.json":
                             ap.manifest("contended", "api", "contended", 5)},
                            "o", "cut")
        image = ap.BuildStage().build(repo, later, report)
        self.assertEqual(image.source, ap.AGENT_SOURCE)

    def test_the_image_is_keyed_by_its_content(self):
        stage = ap.BuildStage()
        repo, first = repo_with(ap.AGENT_SOURCE)
        second = repo.commit({"README": "x"}, "d", "docs")
        tests = ap.TestStage()
        one = stage.build(repo, first, tests.run(repo, first))
        two = stage.build(repo, second, tests.run(repo, second))
        self.assertEqual(one.digest, two.digest)
        self.assertEqual(len(stage.registry), 1)


# ===========================================================================
# Rule 8: the rollout gate
# ===========================================================================


class TestTheRolloutGate(Live):
    def pipeline_for(self, agent_source: str) -> ap.PipelineRun:
        revision = self.repo.commit({ap.AGENT_PATH: agent_source}, "d", "c")
        return self.fleet.pipeline.run(revision)

    def test_a_clean_pipeline_completes_after_every_pod_is_ready(self):
        run = self.pipeline_for(ap.AGENT_SOURCE)
        self.assertTrue(run.completed)
        self.assertEqual(list(run.stages), ["test", "build", "deploy",
                                            "realtime-sync"])
        self.assertGreater(run.completed_seq,
                           max(pod.ready_seq for pod in run.rollout.pods))

    def test_a_crashing_image_fails_and_the_old_pods_stay(self):
        good = self.pipeline_for(ap.AGENT_SOURCE)
        bad = self.pipeline_for(ap.defects()["crash"])
        self.assertFalse(bad.completed)
        self.assertEqual(bad.rollout.status, "failed")
        self.assertIs(self.fleet.cluster.current, good.rollout)
        self.assertEqual(len(self.fleet.cluster.ready()), 8)

    def test_a_first_rollout_that_crashes_leaves_nothing_running(self):
        bad = self.pipeline_for(ap.defects()["crash"])
        self.assertFalse(bad.completed)
        self.assertIsNone(self.fleet.cluster.current)

    def test_a_rollout_that_never_finishes_times_out(self):
        image = ap.Image("d" * 64, self.rev, ap.AGENT_SOURCE)
        stuck = ap.Rollout(image, [ap.Pod("p", "k", image.digest, {})],
                           threading.Event())
        self.assertEqual(self.fleet.pipeline.deploy.rollout_status(
            stuck, timeout=0.05), "timed out")

    def test_the_same_image_is_not_rolled_out_twice(self):
        first = self.pipeline_for(ap.AGENT_SOURCE)
        again = self.fleet.pipeline.run(self.repo.commit(
            {"README": "x"}, "d", "docs"))
        self.assertTrue(again.completed)
        self.assertIsNone(again.rollout)
        self.assertIs(self.fleet.cluster.current, first.rollout)

    def test_a_failing_test_stage_reaches_no_later_stage(self):
        run = self.pipeline_for(ap.defects()["lint"])
        self.assertEqual(list(run.stages), ["test"])
        self.assertIsNone(self.fleet.cluster.current)

    def test_a_new_image_terminates_the_old_pods(self):
        first = self.pipeline_for(ap.AGENT_SOURCE)
        second = self.pipeline_for(ap.AGENT_SOURCE + "\n# second build\n")
        self.assertTrue(second.completed)
        self.assertEqual({pod.state for pod in first.rollout.pods},
                         {"terminated"})
        self.assertEqual(self.fleet.cluster.ready(),
                         second.rollout.pods)
        old = {pod.agent.lease["lease"] for pod in first.rollout.pods}
        self.fleet.cluster.tick(61)
        self.controller.reap()
        self.assertFalse(old & set(self.controller.leases))
        self.assertEqual(len(self.controller.leases), 8)

    def test_terminated_pods_stop_renewing_and_their_leases_lapse(self):
        first = self.pipeline_for(ap.AGENT_SOURCE)
        self.fleet.cluster.promote(ap.Rollout(first.rollout.image, [],
                                              threading.Event()))
        self.fleet.cluster.tick(61)
        self.controller.reap()
        self.assertEqual(self.controller.leases, {})


# ===========================================================================
# The five agents
# ===========================================================================


class TestTheFiveAgents(unittest.TestCase):
    def test_each_agent_is_a_worker_with_its_tool(self):
        fleet = ap.assemble()
        self.addCleanup(fleet.close)
        with temp_workspace() as ws:
            atlas = Atlas(workspace=ws, policy=ap.policy_for(ws))
            try:
                ap.build(fleet, atlas)
                self.assertEqual(tuple(atlas._workers), ap.AGENTS)
                catalog_ = atlas.capability_catalog()
                self.assertEqual(catalog_["controller"], ["reconcile"])
                for _, capability, tool in ap.WORKLOADS:
                    self.assertEqual(catalog_[capability], [tool])
            finally:
                atlas.close()


if __name__ == "__main__":
    unittest.main()
