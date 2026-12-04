"""End-to-end tests of the runtime."""
import unittest
from pathlib import Path

from atlas import Atlas, Budget, Policy, Risk, Step, Verifier, has_keys, not_empty
from atlas.model import Decision
from tests.helpers import temp_workspace


def make_atlas(tmp: str, **kwargs) -> Atlas:
    return Atlas(workspace=tmp, **kwargs)


class TestRuntime(unittest.TestCase):
    def setUp(self):
        self._ctx = temp_workspace()
        self.ws = self._ctx.__enter__()
        self.addCleanup(lambda: self._ctx.__exit__(None, None, None))

    def test_happy_path(self):
        atlas = make_atlas(self.ws)
        atlas.tool("upper", lambda text: text.upper())
        atlas.worker("w1", capability="text")
        atlas.plan([Step("text", "upper", {"text": "hello"}, label="up")])
        result = atlas.run("upper it")
        self.assertTrue(result.ok, result.halted_reason)
        self.assertEqual(result.outputs, ["HELLO"])
        self.assertGreaterEqual(atlas.audit.count(), 1)
        atlas.close()

    def test_data_flows_between_steps(self):
        atlas = make_atlas(self.ws)
        atlas.tool("make", lambda text: {"value": text + "!"})
        atlas.tool("shout", lambda text: text.upper())
        atlas.worker("w1", capability="text")
        atlas.plan([
            Step("text", "make", {"text": "hi"}, label="first"),
            Step("text", "shout", {"text": "${first.value}"}, label="second"),
        ])
        result = atlas.run("go")
        self.assertTrue(result.ok, result.halted_reason)
        self.assertEqual(result.results[1].output, "HI!")
        atlas.close()

    def test_missing_reference_halts(self):
        atlas = make_atlas(self.ws)
        atlas.tool("echo", lambda text: text)
        atlas.worker("w1", capability="text")
        atlas.plan([Step("text", "echo", {"text": "${nope.value}"})])
        result = atlas.run("go")
        self.assertFalse(result.ok)
        self.assertIn("argument resolution", result.halted_reason)
        atlas.close()

    def test_approval_approved(self):
        atlas = make_atlas(self.ws, approver=lambda a, r, args: True)
        atlas.tool("pay", lambda amount: {"paid": amount}, risk=Risk.HIGH)
        atlas.worker("w1", capability="money")
        atlas.plan([Step("money", "pay", {"amount": 5})])
        result = atlas.run("pay")
        self.assertTrue(result.ok, result.halted_reason)
        decisions = {row["decision"] for row in atlas.audit.tail(20)}
        self.assertIn("require_approval", decisions)
        atlas.close()

    def test_approval_rejected_blocks(self):
        atlas = make_atlas(self.ws, approver=lambda a, r, args: False)
        atlas.tool("pay", lambda amount: {"paid": amount}, risk=Risk.HIGH)
        atlas.worker("w1", capability="money")
        atlas.plan([Step("money", "pay", {"amount": 5})])
        result = atlas.run("pay")
        self.assertFalse(result.ok)
        self.assertIn("approval", result.halted_reason.lower())
        atlas.close()

    def test_no_approver_fails_closed(self):
        atlas = make_atlas(self.ws)
        atlas.tool("pay", lambda amount: {"paid": amount}, risk=Risk.HIGH)
        atlas.worker("w1", capability="money")
        atlas.plan([Step("money", "pay", {"amount": 5})])
        result = atlas.run("pay")
        self.assertFalse(result.ok)
        self.assertIn("fail closed", result.halted_reason)
        atlas.close()

    def test_policy_denies_critical(self):
        atlas = make_atlas(self.ws)
        atlas.tool("wipe", lambda: {"wiped": True}, risk=Risk.CRITICAL)
        atlas.worker("w1", capability="danger")
        atlas.plan([Step("danger", "wipe", {})])
        result = atlas.run("wipe")
        self.assertFalse(result.ok)
        self.assertIn("ceiling", result.halted_reason)
        atlas.close()

    def test_deny_prefix_blocks_even_low_risk(self):
        atlas = make_atlas(self.ws, policy=Policy(
            workspace=self.ws, deny_prefixes=("wipe",)))
        atlas.tool("wipe", lambda: {"wiped": True}, risk=Risk.LOW)
        atlas.worker("w1", capability="danger")
        atlas.plan([Step("danger", "wipe", {})])
        result = atlas.run("wipe")
        self.assertFalse(result.ok)
        self.assertIn("deny", result.halted_reason.lower())
        atlas.close()

    def test_budget_stops_run(self):
        atlas = make_atlas(self.ws, budget=Budget(max_steps=1))
        atlas.tool("echo", lambda text: text)
        atlas.worker("w1", capability="text")
        atlas.plan([
            Step("text", "echo", {"text": "1"}),
            Step("text", "echo", {"text": "2"}),
        ])
        result = atlas.run("go")
        self.assertFalse(result.ok)
        self.assertIn("budget", result.halted_reason.lower())
        self.assertEqual(len(result.results), 1)
        atlas.close()

    def test_retry_then_success(self):
        calls = {"n": 0}

        def flaky(text: str) -> str:
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("transient")
            return text

        atlas = make_atlas(self.ws)
        atlas.tool("flaky", flaky)
        atlas.worker("w1", capability="text", max_retries=1)
        atlas.plan([Step("text", "flaky", {"text": "ok"})])
        result = atlas.run("go")
        self.assertTrue(result.ok, result.halted_reason)
        self.assertEqual(result.results[0].attempts, 2)
        atlas.close()

    def test_tool_failure_reports_error(self):
        def boom(text: str) -> str:
            raise ValueError("nope")

        atlas = make_atlas(self.ws)
        atlas.tool("boom", boom)
        atlas.worker("w1", capability="text", max_retries=0)
        atlas.plan([Step("text", "boom", {"text": "x"})])
        result = atlas.run("go")
        self.assertFalse(result.ok)
        self.assertIn("nope", result.halted_reason)
        atlas.close()

    def test_policy_denial_is_not_retried(self):
        calls = {"n": 0}

        def counted(text: str) -> str:
            calls["n"] += 1
            return text

        atlas = make_atlas(self.ws, policy=Policy(
            workspace=self.ws, deny_prefixes=("counted",)))
        atlas.tool("counted", counted)
        atlas.worker("w1", capability="text", max_retries=3)
        atlas.plan([Step("text", "counted", {"text": "x"})])
        result = atlas.run("go")
        self.assertFalse(result.ok)
        self.assertEqual(calls["n"], 0, "denied tool must never execute")
        self.assertEqual(result.results[0].attempts, 1)
        denials = [r for r in atlas.audit.tail(20)
                   if r["action"] == "counted" and r["decision"] == "deny"]
        self.assertEqual(len(denials), 1, "denial should be logged once")
        atlas.close()

    def test_verifier_can_fail_a_step(self):
        atlas = make_atlas(self.ws)
        atlas.tool("empty", lambda: {})
        atlas.worker("w1", capability="text")
        atlas.verifier = Verifier([has_keys("value"), not_empty])
        atlas.plan([Step("text", "empty", {})])
        result = atlas.run("go")
        self.assertFalse(result.ok)
        self.assertIn("verification", result.halted_reason)
        atlas.close()

    def test_continue_past_error_when_not_halting(self):
        def boom() -> None:
            raise RuntimeError("bad")

        atlas = make_atlas(self.ws)
        atlas.tool("boom", boom)
        atlas.tool("ok", lambda: "fine")
        atlas.worker("w1", capability="a")
        atlas.plan([
            Step("a", "boom", {}),
            Step("a", "ok", {}),
        ])
        result = atlas.run("go", halt_on_error=False)
        self.assertEqual(len(result.results), 2)
        self.assertFalse(result.results[0].ok)
        self.assertTrue(result.results[1].ok)
        atlas.close()

    def test_missing_route_fails(self):
        atlas = make_atlas(self.ws)
        atlas.tool("echo", lambda text: text)
        atlas.worker("w1", capability="text")
        atlas.plan([Step("unknown_capability", "echo", {"text": "x"})])
        result = atlas.run("go")
        self.assertFalse(result.ok)
        self.assertIn("unroutable", result.halted_reason)
        self.assertIn("no route", result.results[0].error)
        atlas.close()

    def test_requires_a_worker(self):
        atlas = make_atlas(self.ws)
        with self.assertRaises(ValueError):
            atlas.run("nothing")
        atlas.close()

    def test_supervisor_routes(self):
        atlas = make_atlas(self.ws)
        atlas.tool("echo", lambda text: text)
        atlas.worker("w1", capability="text")
        atlas.supervisor("sup", {"text": "w1"})
        atlas.plan([Step("text", "echo", {"text": "hi"})])
        result = atlas.run("go")
        self.assertTrue(result.ok, result.halted_reason)
        self.assertEqual(result.outputs, ["hi"])
        self.assertEqual(atlas._supervisors["sup"].routed, ["text"])
        atlas.close()

    def test_step_correlation_links_to_audit(self):
        atlas = make_atlas(self.ws)
        atlas.tool("echo", lambda text: text)
        atlas.worker("w1", capability="text")
        atlas.plan([Step("text", "echo", {"text": "hi"}, label="e")])
        result = atlas.run("go")
        correlation_id = result.results[0].correlation_id
        self.assertTrue(correlation_id)
        rows = atlas.audit.for_correlation(correlation_id)
        self.assertTrue(rows, "step correlation id must resolve to audit rows")
        self.assertTrue(any(r["action"] == "echo" for r in rows))
        atlas.close()

    def test_audit_records_tool_call(self):
        atlas = make_atlas(self.ws)
        atlas.tool("echo", lambda text: text)
        atlas.worker("w1", capability="text")
        atlas.plan([Step("text", "echo", {"text": "hi"})])
        atlas.run("go")
        actions = [row["action"] for row in atlas.audit.tail(10)]
        self.assertIn("echo", actions)
        atlas.close()


class TestNeedsApprovalEndToEnd(unittest.TestCase):
    """A tool registered ``needs_approval=True`` must reach the approver.

    Regression: with stock settings the gate denied it and the approver was
    never consulted, so a run that should have paused for a human failed
    instead. This is the path a user actually takes.
    """

    def test_flagged_tool_prompts_and_runs(self):
        seen = []
        with temp_workspace() as tmp:
            atlas = Atlas(workspace=tmp,
                          approver=lambda a, r, g: seen.append(a) or True)
            atlas.tool("publish", lambda: {"ok": True}, needs_approval=True)
            atlas.worker("w", capability="c")
            atlas.plan([Step("c", "publish", {})])
            result = atlas.run("go")
            self.assertTrue(result.ok, result.results[0].error)
            self.assertEqual(seen, ["publish"])
            atlas.close()

    def test_flagged_tool_without_an_approver_is_denied(self):
        with temp_workspace() as tmp:
            atlas = Atlas(workspace=tmp)          # no approver
            atlas.tool("publish", lambda: {"ok": True}, needs_approval=True)
            atlas.worker("w", capability="c")
            atlas.plan([Step("c", "publish", {})])
            result = atlas.run("go", halt_on_error=False)
            self.assertFalse(result.ok)
            self.assertIn("fail closed", result.results[0].error)
            atlas.close()

    def test_rejected_approval_stops_the_flagged_tool(self):
        with temp_workspace() as tmp:
            atlas = Atlas(workspace=tmp, approver=lambda a, r, g: False)
            atlas.tool("publish", lambda: {"ok": True}, needs_approval=True)
            atlas.worker("w", capability="c")
            atlas.plan([Step("c", "publish", {})])
            result = atlas.run("go", halt_on_error=False)
            self.assertFalse(result.ok)
            self.assertTrue(
                any(row["decision"] == "deny" for row in atlas.audit.tail(10)))
            atlas.close()

    def test_declared_risk_survives_registration(self):
        """The flag must not rewrite the tool's risk in its own spec."""
        with temp_workspace() as tmp:
            atlas = Atlas(workspace=tmp)
            tool = atlas.tool("publish", lambda: None,
                              risk=Risk.MEDIUM, needs_approval=True)
            self.assertIs(tool.risk, Risk.MEDIUM)
            self.assertEqual(tool.spec()["risk"], "medium")
            self.assertTrue(tool.spec()["needs_approval"])
            atlas.close()


class TestContainmentWiring(unittest.TestCase):
    """A hand-built policy must not silently lose its containment root.

    Regression: ``Atlas(workspace=ws, policy=Policy(...))`` kept the policy
    verbatim. A policy built without ``workspace=`` does no containment at all,
    so the runtime ran with the filesystem boundary switched off and said
    nothing - failing open.
    """

    def test_policy_without_workspace_inherits_the_runtime_workspace(self):
        with temp_workspace() as tmp:
            atlas = Atlas(workspace=tmp, policy=Policy(risk_ceiling=Risk.HIGH))
            self.assertEqual(atlas.policy.workspace, atlas.workspace)
            decision, reason = atlas.policy.evaluate(
                "write", Risk.LOW, {"path": "/etc/passwd"})
            self.assertIs(decision, Decision.DENY, reason)
            atlas.close()

    def test_explicit_workspace_on_the_policy_is_respected(self):
        with temp_workspace() as tmp, temp_workspace() as other:
            atlas = Atlas(workspace=tmp, policy=Policy(workspace=other))
            self.assertEqual(atlas.policy.workspace, other)
            atlas.close()

    def test_opting_out_of_containment_is_honoured(self):
        with temp_workspace() as tmp:
            atlas = Atlas(
                workspace=tmp,
                policy=Policy(allow_outside_workspace=True),
            )
            self.assertIsNone(atlas.policy.workspace)
            decision, _ = atlas.policy.evaluate(
                "write", Risk.LOW, {"path": "/etc/passwd"})
            self.assertIs(decision, Decision.ALLOW)
            atlas.close()

    def test_default_policy_still_contains(self):
        with temp_workspace() as tmp:
            atlas = Atlas(workspace=tmp)
            self.assertEqual(atlas.policy.workspace, atlas.workspace)
            decision, _ = atlas.policy.evaluate(
                "write", Risk.LOW, {"path": "sub/../../escape.txt"})
            self.assertIs(decision, Decision.DENY)
            atlas.close()


class TestIntrospection(unittest.TestCase):
    def test_summary_and_catalog(self):
        with temp_workspace() as tmp:
            atlas = Atlas(workspace=tmp)
            atlas.tool("echo", lambda text: text)
            atlas.worker("w1", capability="text")
            summary = atlas.summary()
            self.assertIn("echo", summary["tools"])
            self.assertEqual(summary["routes"], {"text": "w1"})
            self.assertEqual(atlas.capability_catalog()["text"], ["echo"])
            atlas.close()


if __name__ == "__main__":
    unittest.main()


class TestCapabilityScopingEndToEnd(unittest.TestCase):
    """The boundary has to hold at execution, not only in the catalogue.

    Telling a planner the truth is half of it. A plan can arrive from
    anywhere - a static list, a function, a model that ignored the
    catalogue - so the registry refuses the call as well, and the refusal is
    audited like any other.
    """

    def build(self, workspace):
        atlas = Atlas(workspace=workspace,
                      policy=Policy(workspace=workspace, risk_ceiling=Risk.HIGH,
                                    approval_at=Risk.CRITICAL))
        atlas.tool("count_words", lambda text: {"count": len(text.split())})
        atlas.tool("send_email", lambda to, subject: {"queued": True},
                   risk=Risk.HIGH, capabilities="delivery")
        atlas.worker("analyst", capability="analysis")
        atlas.worker("courier", capability="delivery")
        return atlas

    def test_the_catalogue_no_longer_offers_every_tool_everywhere(self):
        with temp_workspace() as workspace:
            atlas = self.build(workspace)
            try:
                catalog = atlas.capability_catalog()
                self.assertEqual(catalog["analysis"], ["count_words"])
                self.assertEqual(catalog["delivery"],
                                 ["count_words", "send_email"])
            finally:
                atlas.close()

    def test_the_right_capability_may_still_call_it(self):
        with temp_workspace() as workspace:
            atlas = self.build(workspace)
            try:
                atlas.plan([Step("delivery", "send_email",
                                 {"to": "a@b.c", "subject": "hi"})])
                result = atlas.run("send it", halt_on_error=False)
                self.assertTrue(result.ok, [r.error for r in result.results])
            finally:
                atlas.close()

    def test_a_mis_routed_step_is_refused_and_recorded(self):
        with temp_workspace() as workspace:
            atlas = self.build(workspace)
            try:
                atlas.plan([Step("analysis", "send_email",
                                 {"to": "a@b.c", "subject": "hi"})])
                result = atlas.run("send it", halt_on_error=False)
                self.assertFalse(result.ok)
                self.assertIn("may not call", result.results[0].error)

                rows = atlas.audit.for_correlation(
                    result.results[0].correlation_id)
                refusals = [r for r in rows if r["outcome"] == "refused"]
                self.assertEqual(len(refusals), 1, rows)
                self.assertEqual(refusals[0]["action"], "send_email")
                self.assertEqual(refusals[0]["decision"], "deny")
                self.assertIn("delivery", refusals[0]["reason"])
            finally:
                atlas.close()

    def test_a_mis_route_is_not_retried(self):
        """A refusal is deterministic; retrying would only double-log it."""
        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace)
            atlas.tool("send_email", lambda to: None, capabilities="delivery")
            atlas.worker("analyst", capability="analysis", max_retries=3)
            try:
                atlas.plan([Step("analysis", "send_email", {"to": "a@b.c"})])
                result = atlas.run("send it", halt_on_error=False)
                self.assertFalse(result.ok)
                rows = atlas.audit.tail(10)
                self.assertEqual(
                    len([r for r in rows if r["outcome"] == "refused"]), 1, rows)
            finally:
                atlas.close()


class TestARunsTrailIsRetrievable(unittest.TestCase):
    """You must be able to ask for one run's audit trail.

    `audit.for_correlation(result.run_id)` - the call the README showed -
    returned nothing for every run, successful or not: each step was filed
    under a fresh uuid that appeared in no result the caller held, so a
    complete trail existed and was unreachable by the only identifier the
    caller had. For a tool whose whole claim is the audit trail, that is the
    defect that matters most.
    """

    def build(self, workspace):
        atlas = Atlas(workspace=workspace)
        atlas.tool("count_words", lambda text: {"count": len(text.split())})
        atlas.worker("analyst", capability="analysis")
        return atlas

    def test_a_successful_run_is_retrievable_by_its_run_id(self):
        with temp_workspace() as workspace:
            atlas = self.build(workspace)
            try:
                atlas.plan([Step("analysis", "count_words", {"text": "one two"}),
                            Step("analysis", "count_words", {"text": "three"})])
                result = atlas.run("go")
                self.assertTrue(result.ok)
                rows = atlas.audit.for_run(result.run_id)
                self.assertEqual([r["outcome"] for r in rows],
                                 ["allowed", "ok", "allowed", "ok"])
            finally:
                atlas.close()

    def test_each_step_keeps_its_own_id_within_the_run(self):
        with temp_workspace() as workspace:
            atlas = self.build(workspace)
            try:
                atlas.plan([Step("analysis", "count_words", {"text": "a"}),
                            Step("analysis", "count_words", {"text": "b"})])
                result = atlas.run("go")
                first, second = (r.correlation_id for r in result.results)
                self.assertNotEqual(first, second)
                self.assertTrue(first.startswith(result.run_id))
                self.assertTrue(second.startswith(result.run_id))
            finally:
                atlas.close()

    def test_a_single_step_is_still_retrievable_on_its_own(self):
        with temp_workspace() as workspace:
            atlas = self.build(workspace)
            try:
                atlas.plan([Step("analysis", "count_words", {"text": "a"}),
                            Step("analysis", "count_words", {"text": "b"})])
                result = atlas.run("go")
                rows = atlas.audit.for_correlation(
                    result.results[1].correlation_id)
                self.assertEqual(len(rows), 2, rows)
            finally:
                atlas.close()

    def test_an_unroutable_step_appears_in_its_runs_trail(self):
        with temp_workspace() as workspace:
            atlas = self.build(workspace)
            try:
                atlas.plan([Step("ghost", "whatever", {})])
                result = atlas.run("go", halt_on_error=False)
                rows = atlas.audit.for_run(result.run_id)
                self.assertEqual([r["outcome"] for r in rows], ["refused"])
            finally:
                atlas.close()

    def test_an_unresolvable_argument_is_audited_at_all(self):
        """This step was previously refused with no audit row whatsoever."""
        with temp_workspace() as workspace:
            atlas = self.build(workspace)
            try:
                atlas.plan([Step("analysis", "count_words", {"text": "${nope}"})])
                result = atlas.run("go", halt_on_error=False)
                self.assertFalse(result.ok)
                rows = atlas.audit.for_run(result.run_id)
                self.assertEqual(len(rows), 1, rows)
                self.assertEqual(rows[0]["decision"], "deny")
                self.assertEqual(rows[0]["outcome"], "refused")
                self.assertIn("nope", rows[0]["reason"])
                self.assertEqual(rows[0]["correlation_id"],
                                 result.results[0].correlation_id)
            finally:
                atlas.close()

    def test_a_mixed_run_comes_back_whole_and_in_order(self):
        with temp_workspace() as workspace:
            atlas = self.build(workspace)
            try:
                atlas.plan([
                    Step("analysis", "count_words", {"text": "one two"}),
                    Step("analysis", "count_words", {"text": "${nope}"}),
                    Step("ghost", "whatever", {}),
                ])
                result = atlas.run("go", halt_on_error=False)
                rows = atlas.audit.for_run(result.run_id)
                self.assertEqual([r["outcome"] for r in rows],
                                 ["allowed", "ok", "refused", "refused"])
            finally:
                atlas.close()

    def test_one_runs_rows_do_not_leak_into_anothers(self):
        with temp_workspace() as workspace:
            atlas = self.build(workspace)
            try:
                atlas.plan([Step("analysis", "count_words", {"text": "a"})])
                first = atlas.run("go")
                atlas.plan([Step("analysis", "count_words", {"text": "b"})])
                second = atlas.run("go again")
                self.assertNotEqual(first.run_id, second.run_id)
                self.assertEqual(len(atlas.audit.for_run(first.run_id)), 2)
                self.assertEqual(len(atlas.audit.for_run(second.run_id)), 2)
            finally:
                atlas.close()


class TestForRunWithoutSqlite(unittest.TestCase):
    """The JSONL sink has to answer the same question the same way.

    It is the fallback when sqlite is unavailable, and it filters in Python
    rather than in SQL, so the two implementations can disagree. They must
    not: an audit trail that depends on which backend is configured is not
    an audit trail.
    """

    def sink(self, workspace, **kwargs):
        from atlas.audit import AuditSink
        from atlas.model import AuditEvent
        sink = AuditSink(jsonl_path=workspace / "audit.jsonl", **kwargs)
        for correlation_id in ("run1", "run1.0", "run1.1", "run2", "run10.0",
                               "run1xyz"):
            sink.record(AuditEvent(
                actor="a", action="act", risk=Risk.LOW, decision=Decision.ALLOW,
                reason="r", correlation_id=correlation_id, outcome="allowed"))
        return sink

    def test_it_finds_the_run_and_its_steps(self):
        with temp_workspace() as workspace:
            with self.sink(workspace) as sink:
                found = {r["correlation_id"] for r in sink.for_run("run1")}
                self.assertEqual(found, {"run1", "run1.0", "run1.1"})

    def test_a_longer_run_id_is_not_a_prefix_match(self):
        """``run1`` must not collect ``run10.0`` or ``run1xyz``."""
        with temp_workspace() as workspace:
            with self.sink(workspace) as sink:
                found = {r["correlation_id"] for r in sink.for_run("run1")}
                self.assertNotIn("run10.0", found)
                self.assertNotIn("run1xyz", found)
                self.assertNotIn("run2", found)

    def test_an_unknown_run_is_empty_not_an_error(self):
        with temp_workspace() as workspace:
            with self.sink(workspace) as sink:
                self.assertEqual(sink.for_run("nope"), [])

    def test_the_sqlite_backend_agrees_with_the_jsonl_one(self):
        """Same events, same question, both backends - and the tricky ids.

        The SQL side matches with ``LIKE 'run1.%'`` and the Python side with
        ``startswith("run1.")``. Those are different mechanisms, so the
        near-miss ids are the interesting part: ``run10.0`` and ``run1xyz``
        must be excluded by both.
        """
        with temp_workspace() as workspace:
            jsonl_dir = workspace / "jsonl"
            sqlite_dir = workspace / "sqlite"
            jsonl_dir.mkdir()
            sqlite_dir.mkdir()

            with self.sink(jsonl_dir) as jsonl_only:
                from_jsonl = [r["correlation_id"]
                              for r in jsonl_only.for_run("run1")]
            with self.sink(sqlite_dir,
                           sqlite_path=sqlite_dir / "audit.sqlite") as both:
                from_sqlite = [r["correlation_id"] for r in both.for_run("run1")]

            self.assertEqual(from_jsonl, ["run1", "run1.0", "run1.1"])
            self.assertEqual(from_sqlite, from_jsonl)


class TestBadArgumentsAreNotRetried(unittest.TestCase):
    """A deterministic failure must not be retried.

    A live model, before it was sent the signatures, called
    ``write_note(filename=..., content=...)`` against a tool taking ``path``
    and ``text``. The worker retried it four times: four budget spends and
    four allow/error pairs in the audit trail, which read as four attempts
    that policy had approved, for a call that could never succeed.
    """

    def build(self, workspace, **kwargs):
        atlas = Atlas(workspace=workspace)
        atlas.tool("write_note", lambda path, text: {"wrote": path})
        atlas.worker("writer", capability="writing", max_retries=3, **kwargs)
        return atlas

    def run_bad(self, atlas):
        atlas.plan([Step("writing", "write_note",
                         {"filename": "x.md", "content": "hi"})])
        return atlas.run("go", halt_on_error=False)

    def test_it_is_refused_once(self):
        with temp_workspace() as workspace:
            atlas = self.build(workspace)
            try:
                result = self.run_bad(atlas)
                self.assertFalse(result.ok)
                rows = atlas.audit.for_run(result.run_id)
                self.assertEqual(len(rows), 1, rows)
                self.assertEqual(rows[0]["outcome"], "refused")
            finally:
                atlas.close()

    def test_the_error_names_the_signature_the_caller_should_have_used(self):
        with temp_workspace() as workspace:
            atlas = self.build(workspace)
            try:
                result = self.run_bad(atlas)
                self.assertIn("write_note(path, text)", result.results[0].error)
            finally:
                atlas.close()

    def test_it_is_never_reported_as_allowed(self):
        with temp_workspace() as workspace:
            atlas = self.build(workspace)
            try:
                result = self.run_bad(atlas)
                rows = atlas.audit.for_run(result.run_id)
                self.assertNotIn("allowed", [r["outcome"] for r in rows])
            finally:
                atlas.close()

    def test_it_spends_the_budget_once(self):
        with temp_workspace() as workspace:
            atlas = self.build(workspace)
            try:
                before = atlas.budget.snapshot().get("tool_calls", 0)
                self.run_bad(atlas)
                spent = atlas.budget.snapshot().get("tool_calls", 0) - before
                self.assertEqual(spent, 1)
            finally:
                atlas.close()

    def test_a_genuine_runtime_failure_is_still_retried(self):
        """The distinction is the point: this one might succeed next time."""
        with temp_workspace() as workspace:
            attempts = []

            def flaky(path, text):
                attempts.append(path)
                if len(attempts) < 3:
                    raise RuntimeError("transient")
                return {"wrote": path}

            atlas = Atlas(workspace=workspace)
            atlas.tool("write_note", flaky)
            atlas.worker("writer", capability="writing", max_retries=3)
            try:
                atlas.plan([Step("writing", "write_note",
                                 {"path": "x.md", "text": "hi"})])
                result = atlas.run("go", halt_on_error=False)
                self.assertTrue(result.ok, [r.error for r in result.results])
                self.assertEqual(len(attempts), 3)
            finally:
                atlas.close()
