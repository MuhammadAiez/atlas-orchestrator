"""The Omni Agent Harness: the seventh system, and eight of eight rules.

Eight of eight is the result in this registry most likely to mean nothing.
The page's rules read like a description of ``atlas`` - policy gate, risk
ceiling, path containment, capability switches, audit trail, bounded
retention - because this catalogue is where those features came from. So
these tests are written against the hazard rather than the happy path:
each mechanism is checked by breaking its input, not by watching it work,
and the denylist is checked in both directions because a denylist that
denies everything passes a one-directional test.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import unittest
from unittest import mock

from atlas import catalog, systems
from atlas.model import Decision, Risk, Step
from atlas.policy import Policy
from atlas.systems import omni_agent_harness as omni

from .helpers import temp_workspace

SLUG = "omni-agent-harness"


def denied_by(command: str, policy: Policy) -> tuple[Decision, str]:
    return policy.evaluate(
        "shell command execution", Risk.HIGH, {"command": command})


class TestTheRunHoldsItsBlueprint(unittest.TestCase):
    def test_the_run_exits_zero_and_answers_every_outcome(self):
        with temp_workspace() as ws:
            code = omni.main(["--workspace", str(ws)])
        self.assertEqual(code, 0)

    def test_the_blueprint_can_be_printed_without_running(self):
        bp = omni.blueprint()
        self.assertEqual(omni.main(["--blueprint"]), 0)
        self.assertGreaterEqual(len(bp.declared), len(
            systems.get(SLUG).rules))

    def test_a_blueprint_that_has_not_run_cannot_report_a_pass(self):
        """The promise is empty until the run answers it.

        An earlier version of this test asserted that the number of
        unreached outcomes equalled the number declared *after* calling
        ``main`` - which is true of any fresh ``blueprint()`` and says
        nothing about the run, since ``main`` builds its own. What is
        actually checkable from out here is the Stage 6 property: a
        blueprint with unanswered outcomes is not ok. That a real run
        answers all of them is what the run's exit code asserts, and
        breaking each mechanism to confirm it was checked by mutation.
        """
        bp = omni.blueprint()
        self.assertEqual(len(bp.unreached), len(bp.declared))
        self.assertFalse(bp.ok)
        self.assertGreater(len(bp.declared), 0)


class TestTheRulesAreTheCataloguesOwn(unittest.TestCase):
    def test_the_rules_match_the_catalogue_page_verbatim(self):
        page = catalog.get(SLUG)
        registered = [rule.rule for rule in systems.get(SLUG).rules]
        self.assertEqual(registered, list(page.governance))

    def test_all_eight_are_enforced_and_none_declared_unmet(self):
        system = systems.get(SLUG)
        self.assertEqual((len(system.rules), len(system.enforced),
                          len(system.unmet)), (8, 8, 0))

    def test_every_enforced_rule_names_a_mechanism(self):
        for rule in systems.get(SLUG).rules:
            with self.subTest(rule.rule[:40]):
                self.assertTrue(rule.mechanism.strip())


class TestTheShellDenylist(unittest.TestCase):
    """Both directions. A denylist that denies everything is not a denylist.

    The design names seven patterns. Writing them cost three corrections,
    all found here rather than by reading: ``rm -rf /`` did not match the
    design's own example because the policy matches against
    ``json.dumps(args)`` and the root directory lands against a closing
    quote; ``\\bformat\\b`` denied ``git log --format=%H``; and the
    command-position patterns denied ``git commit -m "reboot the box"``
    until they learned that an escaped quote is not an opening one.
    """

    HOSTILE = {
        "rm -rf /": "rm -rf /",
        "rm -fr / --no-preserve-root": "rm -rf /",
        "sudo rm -rf /": "rm -rf /",
        "mkfs.ext4 /dev/sda1": "mkfs",
        "dd if=/dev/zero of=/dev/sda bs=1M": "dd to a device",
        ":(){ :|:& };:": "fork bomb",
        "shutdown -h now": "shutdown",
        "reboot": "reboot",
        "sudo reboot": "reboot",
        "format C:": "format",
        "format /dev/sda": "format",
        "ls; reboot": "reboot",
        "true && shutdown now": "shutdown",
    }

    BENIGN = (
        "echo hello", "ls -la /tmp", "python3 -c 'print(1)'",
        "rm -rf ./build", "rm /tmp/scratch", "rm -rf /home/user/x",
        "cat notes.txt", "git status", "dd if=in.img of=out.img",
        "git log --format=%H", 'git commit -m "reboot the box"',
        'echo "please format the report"', "black --format .",
        "systemctl status reboot.target", 'echo "shutdown is scheduled"',
        'printf "%s" "reboot"',
    )

    def which(self, command: str) -> str | None:
        blob = json.dumps({"command": command}, sort_keys=True)
        for name, pattern in omni.SHELL_DENYLIST:
            if re.search(pattern, blob):
                return name
        return None

    def test_the_design_names_seven_patterns(self):
        self.assertEqual(len(omni.SHELL_DENYLIST), 7)

    def test_every_destructive_command_is_denied(self):
        for command, expected in self.HOSTILE.items():
            with self.subTest(command):
                self.assertEqual(self.which(command), expected)

    def test_no_ordinary_command_is_denied(self):
        for command in self.BENIGN:
            with self.subTest(command):
                self.assertIsNone(self.which(command))

    def test_the_patterns_reach_the_gate_and_not_only_the_regex(self):
        """The list is only a mechanism if the policy carries it."""
        with temp_workspace() as ws:
            policy = omni.policy_for(ws, omni.Capabilities())
            decision, why = denied_by("rm -rf /", policy)
            self.assertIs(decision, Decision.DENY)
            self.assertIn("pattern", why)
            ordinary, _ = denied_by("echo hello", policy)
            self.assertIsNot(ordinary, Decision.DENY)


class TestTheCapabilitySwitches(unittest.TestCase):
    """Each switch alone, which is what "independently" means."""

    PROBES = {
        "write": ("file read and write",
                  {"path": "notes.txt", "mode": "write", "content": "x"},
                  Risk.LOW),
        "shell": ("shell command execution", {"command": "echo hi"},
                  Risk.HIGH),
        "network": ("network access via urllib",
                    {"url": "https://example.invalid/"}, Risk.LOW),
    }

    def verdicts(self, ws, caps):
        policy = omni.policy_for(ws, caps)
        return {name: policy.evaluate(action, risk, args)[0]
                for name, (action, args, risk) in self.PROBES.items()}

    def test_with_all_three_on_none_is_denied(self):
        with temp_workspace() as ws:
            for name, decision in self.verdicts(
                    ws, omni.Capabilities()).items():
                with self.subTest(name):
                    self.assertIsNot(decision, Decision.DENY)

    def test_each_switch_denies_only_its_own_capability(self):
        with temp_workspace() as ws:
            for switch in omni.SWITCHES:
                caps = omni.Capabilities(**{switch: False})
                verdicts = self.verdicts(ws, caps)
                with self.subTest(switch):
                    self.assertIs(verdicts[switch], Decision.DENY)
                    for other in omni.SWITCHES:
                        if other != switch:
                            self.assertIsNot(verdicts[other], Decision.DENY,
                                             f"{switch} off also denied "
                                             f"{other}")

    def test_the_write_switch_leaves_reading_alone(self):
        with temp_workspace() as ws:
            policy = omni.policy_for(ws, omni.Capabilities(write=False))
            read, _ = policy.evaluate(
                "file read and write", Risk.LOW,
                {"path": "notes.txt", "mode": "read"})
            self.assertIs(read, Decision.ALLOW)

    def test_off_reports_which_switches_are_down(self):
        self.assertEqual(omni.Capabilities(shell=False).off(), ("shell",))
        self.assertEqual(omni.Capabilities().off(), ())


class TestTheHardLimits(unittest.TestCase):
    def test_the_runner_records_the_bound_it_actually_passed(self):
        runner = omni.ShellRunner()
        self.assertIsNone(runner.last_timeout)
        runner.run("echo hi")
        self.assertEqual(runner.last_timeout, omni.SHELL_TIMEOUT_SECONDS)

    def test_a_command_that_overruns_its_bound_is_killed(self):
        runner = omni.ShellRunner(timeout=0.4)
        result = runner.run_python("import time; time.sleep(5)")
        self.assertTrue(result["killed"])
        self.assertLess(result["elapsed"], 2.0)
        self.assertEqual(runner.killed, 1)

    def test_output_past_the_bound_is_clipped_to_it(self):
        runner = omni.ShellRunner(max_output=500)
        result = runner.run_python("print('x' * 2000)")
        self.assertTrue(result["clipped"])
        self.assertEqual(result["chars"], 500)
        self.assertEqual(result["full_chars"], 2001)

    def test_output_within_the_bound_is_untouched(self):
        runner = omni.ShellRunner(max_output=500)
        result = runner.run("echo short")
        self.assertFalse(result["clipped"])
        self.assertEqual(result["chars"], result["full_chars"])

    def test_the_shell_is_the_platform_s_own_and_not_a_fixed_path(self):
        """Hard-coding ``/bin/sh`` is what broke every Windows CI job.

        Both branches are checked here, on whichever platform runs the
        suite, because a check that only reads the current platform's
        branch is the branch that was already right.
        """
        with mock.patch.object(omni.os, "name", "posix"):
            self.assertEqual(omni.ShellRunner.shell_prefix(),
                             ("/bin/sh", "-c"))
        with mock.patch.object(omni.os, "name", "nt"), \
                mock.patch.dict(omni.os.environ,
                                {"COMSPEC": r"C:\Windows\cmd.exe"}):
            self.assertEqual(omni.ShellRunner.shell_prefix(),
                             (r"C:\Windows\cmd.exe", "/c"))
        with mock.patch.object(omni.os, "name", "nt"), \
                mock.patch.dict(omni.os.environ, {}, clear=True):
            self.assertEqual(omni.ShellRunner.shell_prefix(),
                             ("cmd.exe", "/c"))

    def test_the_shell_path_really_runs_a_shell(self):
        """The prefix is not decoration: a shell builtin resolves."""
        runner = omni.ShellRunner()
        result = runner.run("echo shell-is-live")
        self.assertIn("shell-is-live", result["output"])
        self.assertEqual(result["status"], 0)

    def test_the_python_path_spawns_the_interpreter_with_no_shell(self):
        """``run_python`` must not route through a shell at all.

        That is the whole reason it exists: no shell means no per-platform
        quoting, and the two bound probes need none.
        """
        runner = omni.ShellRunner()
        seen = {}
        real = omni.subprocess.run

        def spy(argv, **kw):
            seen["argv"] = argv
            return real(argv, **kw)

        with mock.patch.object(omni.subprocess, "run", spy):
            result = runner.run_python("print('no-shell')")
        self.assertEqual(seen["argv"][:2], [sys.executable, "-c"])
        self.assertNotIn("/bin/sh", seen["argv"])
        self.assertIn("no-shell", result["output"])

    def test_both_paths_go_through_the_one_bounded_spawn(self):
        """Both entry points must reach ``_spawn``, which holds the bounds.

        If either grew its own ``subprocess.run`` the bounds would have two
        implementations and only one of them would be under test.
        """
        runner = omni.ShellRunner()
        reached = []
        with mock.patch.object(omni.ShellRunner, "_spawn",
                               lambda self, argv: reached.append(argv)):
            runner.run("echo hi")
            runner.run_python("print(1)")
        self.assertEqual(len(reached), 2)
        self.assertEqual(reached[0][:2], list(omni.ShellRunner.shell_prefix()))
        self.assertEqual(reached[1][:2], [sys.executable, "-c"])

    def test_the_bound_is_enforced_on_the_shared_spawn_itself(self):
        runner = omni.ShellRunner(timeout=0.4)
        runner._spawn([sys.executable, "-c", "import time; time.sleep(5)"])
        self.assertEqual(runner.killed, 1)

    def test_the_design_values_are_the_wired_defaults(self):
        """The constants are the design's; this checks they reach an object.

        Asserting the constants against themselves is what Stage 9 shipped
        by mistake, so what is read here is a constructed runner's state.
        """
        runner = omni.ShellRunner()
        self.assertEqual(runner.timeout, 30.0)
        self.assertEqual(runner.max_output, 20_000)
        self.assertEqual(omni.HarnessLimits().max_steps, 12)

    def test_a_plan_of_thirteen_steps_is_refused(self):
        limits = omni.HarnessLimits()
        steps = [Step(capability="omni_agent", action="SQLite memory store")
                 for _ in range(13)]
        admitted, why = limits.admit(steps)
        self.assertFalse(admitted)
        self.assertIn("13", why)
        self.assertEqual(limits.refused, [13])

    def test_a_plan_of_twelve_steps_is_admitted(self):
        limits = omni.HarnessLimits()
        steps = [Step(capability="omni_agent", action="SQLite memory store")
                 for _ in range(12)]
        admitted, _ = limits.admit(steps)
        self.assertTrue(admitted)
        self.assertEqual(limits.admitted, [12])

    def test_the_risk_ceiling_is_the_fourth_limit(self):
        with temp_workspace() as ws:
            policy = omni.policy_for(ws, omni.Capabilities())
            decision, why = policy.evaluate(
                "SQLite memory store", Risk.CRITICAL, {"key": "k"})
            self.assertIs(decision, Decision.DENY)
            self.assertIn("ceiling", why)


class TestTheBoundedRetention(unittest.TestCase):
    """Rule 8, and the third bounded store in the package."""

    def test_the_denial_queue_holds_its_bound(self):
        queue = omni.BoundedDenialQueue(capacity=10)
        for i in range(25):
            queue.add(f"action-{i}", "because")
        self.assertEqual(len(queue), 10)
        self.assertEqual(queue.offered, 25)
        self.assertEqual(queue.dropped, 15)

    def test_the_oldest_denial_is_the_one_dropped(self):
        queue = omni.BoundedDenialQueue(capacity=3)
        for name in ("a", "b", "c", "d"):
            queue.add(name, "because")
        self.assertEqual(queue.oldest_action(), "b")
        self.assertEqual([item["action"] for item in queue.tail(3)],
                         ["b", "c", "d"])

    def test_nothing_is_dropped_under_the_bound(self):
        queue = omni.BoundedDenialQueue(capacity=10)
        for i in range(10):
            queue.add(f"a{i}", "because")
        self.assertEqual(queue.dropped, 0)
        self.assertEqual(len(queue), 10)

    def test_denials_of_one_action_are_rate_limited(self):
        limiter = omni.DenialRateLimiter(limit=3, window=60.0)
        recorded = sum(limiter.allow_record("noisy") for _ in range(10))
        self.assertEqual(recorded, 3)
        self.assertEqual(limiter.suppressed, 7)

    def test_the_limit_is_per_action_and_not_global(self):
        limiter = omni.DenialRateLimiter(limit=1, window=60.0)
        self.assertTrue(limiter.allow_record("one"))
        self.assertFalse(limiter.allow_record("one"))
        self.assertTrue(limiter.allow_record("another"))

    def test_the_window_lets_recording_resume(self):
        """Time is passed in rather than slept, so the test does not wait."""
        limiter = omni.DenialRateLimiter(limit=1, window=2.0)
        self.assertTrue(limiter.allow_record("a", now=100.0))
        self.assertFalse(limiter.allow_record("a", now=101.0))
        self.assertTrue(limiter.allow_record("a", now=103.0))

    def test_the_lesson_book_holds_its_bound(self):
        book = omni.LessonBook(capacity=5)
        for i in range(12):
            book.learn(f"failure {i}")
        self.assertEqual(len(book), 5)
        self.assertEqual(book.offered, 12)
        self.assertTrue(all(l.startswith("avoid: ") for l in book.lessons()))

    def test_a_lesson_is_clipped_so_one_failure_cannot_fill_the_book(self):
        book = omni.LessonBook(capacity=2)
        book.learn("x" * 5000)
        self.assertLessEqual(len(book.lessons()[0]), 140)


class TestThePolicyTunerOnlyTightens(unittest.TestCase):
    def test_it_does_nothing_below_the_threshold(self):
        tuner = omni.PolicyTuner(after=2)
        tuner.observe("once")
        self.assertIsNone(tuner.tune(Policy()))

    def test_it_adds_the_action_to_the_deny_list(self):
        tuner = omni.PolicyTuner(after=2)
        tuner.observe("twice")
        tuner.observe("twice")
        tightened = tuner.tune(Policy())
        self.assertIsNotNone(tightened)
        self.assertIn("twice", tightened.deny_prefixes)

    def test_it_never_moves_the_ceiling_or_the_approval_point(self):
        before = Policy(risk_ceiling=Risk.MEDIUM, approval_at=Risk.MEDIUM,
                        deny_patterns=("secret",))
        tuner = omni.PolicyTuner(after=1)
        tuner.observe("noisy")
        after = tuner.tune(before)
        self.assertEqual(after.risk_ceiling, before.risk_ceiling)
        self.assertEqual(after.approval_at, before.approval_at)
        self.assertEqual(after.deny_patterns, before.deny_patterns)
        self.assertEqual(after.allow_outside_workspace,
                         before.allow_outside_workspace)

    def test_it_only_ever_grows_the_deny_list(self):
        before = Policy(deny_prefixes=("already denied",))
        tuner = omni.PolicyTuner(after=1)
        tuner.observe("new")
        after = tuner.tune(before)
        self.assertLess(set(before.deny_prefixes), set(after.deny_prefixes))

    def test_it_does_not_add_the_same_action_twice(self):
        tuner = omni.PolicyTuner(after=1)
        tuner.observe("noisy")
        once = tuner.tune(Policy())
        self.assertIsNone(tuner.tune(once))


class TestTheJudge(unittest.TestCase):
    def test_it_answers_on_a_word_from_the_question(self):
        judge = omni.DeterministicJudge()
        verdict, why = judge.judge("did the harness run", "the harness ran")
        self.assertTrue(verdict)
        self.assertIn("harness", why)

    def test_it_refuses_output_that_reads_as_an_error(self):
        judge = omni.DeterministicJudge()
        verdict, why = judge.judge("did it work", "Traceback: RuntimeError")
        self.assertFalse(verdict)
        self.assertIn("error", why)

    def test_it_refuses_empty_output(self):
        judge = omni.DeterministicJudge()
        verdict, why = judge.judge("anything", "   ")
        self.assertFalse(verdict)
        self.assertIn("empty", why)

    def test_it_refuses_output_that_answers_a_different_question(self):
        judge = omni.DeterministicJudge()
        verdict, _ = judge.judge("list the database tables", "hello there")
        self.assertFalse(verdict)

    def test_it_records_every_verdict(self):
        judge = omni.DeterministicJudge()
        judge.judge("a question", "an answer")
        judge.judge("another", "")
        self.assertEqual(len(judge.verdicts), 2)

    def test_it_says_it_is_not_a_model(self):
        """The judge seat is filled by the design's offline fallback.

        Named rather than disguised: a run that reported an LLM judgement
        without calling one would be the overclaim this project exists to
        avoid.
        """
        self.assertEqual(omni.DeterministicJudge().model,
                         "deterministic-offline")


class TestTheRegexPostcondition(unittest.TestCase):
    def test_it_passes_on_matching_output(self):
        rule = omni.regex_postcondition(r"\d+ rows")
        ok, why = rule(Step(capability="c", action="a"), "42 rows")
        self.assertTrue(ok)
        self.assertIn("matched", why)

    def test_it_fails_on_output_that_does_not_match(self):
        rule = omni.regex_postcondition(r"\d+ rows")
        ok, why = rule(Step(capability="c", action="a"), "no rows at all")
        self.assertFalse(ok)
        self.assertIn("did not match", why)

    def test_it_reads_a_non_string_output(self):
        rule = omni.regex_postcondition(r"wrote")
        ok, _ = rule(Step(capability="c", action="a"), {"wrote": "x"})
        self.assertTrue(ok)


class TestTheClippingAudit(unittest.TestCase):
    """Rule 2, and the library gap behind it.

    ``Governor.review`` receives the arguments and records none of them, so
    ``tools.py`` audits every invocation without them. These tests assert
    the subclass adds them and that the plain governor does not - the
    second half matters, because a test that only checked the subclass
    would pass if the gap had never existed.
    """

    def audit_for(self, governor_class):
        async def go():
            with temp_workspace() as ws:
                runner = omni.ShellRunner()
                atlas = omni.build(ws, runner, omni.Capabilities(),
                                   omni.SwitchableApprover(answer=True))
                if governor_class is not omni.ClippingAudit:
                    from atlas.governor import Governor
                    atlas.governor = Governor(
                        atlas.policy, atlas.audit,
                        approver=omni.SwitchableApprover(answer=True))
                harness = omni.Harness(
                    atlas, runner=runner, limits=omni.HarnessLimits(),
                    judge=omni.DeterministicJudge(),
                    denials=omni.BoundedDenialQueue(),
                    limiter=omni.DenialRateLimiter(),
                    lessons=omni.LessonBook(), tuner=omni.PolicyTuner())
                result = await harness.handle(
                    "echo hi", question="hi", expect="hi")
                cid = result["results"][0]["cid"]
                rows = atlas.audit.for_correlation(cid)
                atlas.close()
                return rows
        return asyncio.run(go())

    def test_the_arguments_reach_the_trail(self):
        rows = self.audit_for(omni.ClippingAudit)
        args = [r for r in rows if r["outcome"] == "arguments"]
        self.assertEqual(len(args), 1)
        self.assertIn("command", args[0]["detail"])

    def test_the_plain_governor_records_no_arguments(self):
        """The gap this mechanism exists to close, asserted directly."""
        from atlas.governor import Governor
        rows = self.audit_for(Governor)
        self.assertEqual([r for r in rows if r["outcome"] == "arguments"], [])
        self.assertTrue(rows, "the invocation was not audited at all")

    def test_every_row_of_one_invocation_shares_its_correlation_id(self):
        rows = self.audit_for(omni.ClippingAudit)
        self.assertEqual(len({r["correlation_id"] for r in rows}), 1)
        self.assertGreaterEqual(len(rows), 2)

    def test_an_over_long_argument_is_clipped(self):
        from atlas.audit import AuditSink
        from atlas.governor import Governor
        with temp_workspace() as ws:
            sink = AuditSink(jsonl_path=ws / "a.jsonl",
                             sqlite_path=ws / "a.sqlite")
            gov = omni.ClippingAudit(Policy(), sink, clip=50)
            text, clipped = gov.rendered({"content": "x" * 400})
            self.assertTrue(clipped)
            self.assertEqual(len(text), 53)
            self.assertTrue(text.endswith("..."))
            sink.close()

    def test_a_short_argument_is_not_clipped(self):
        from atlas.audit import AuditSink
        with temp_workspace() as ws:
            sink = AuditSink(jsonl_path=ws / "a.jsonl")
            gov = omni.ClippingAudit(Policy(), sink, clip=200)
            text, clipped = gov.rendered({"path": "notes.txt"})
            self.assertFalse(clipped)
            self.assertNotIn("...", text)
            sink.close()


class TestTheNineStages(unittest.TestCase):
    def harness(self, ws, **kwargs):
        runner = omni.ShellRunner()
        atlas = omni.build(ws, runner, omni.Capabilities(),
                           omni.SwitchableApprover(answer=True))
        return atlas, omni.Harness(
            atlas, runner=runner, limits=omni.HarnessLimits(),
            judge=omni.DeterministicJudge(),
            denials=omni.BoundedDenialQueue(),
            limiter=omni.DenialRateLimiter(),
            lessons=omni.LessonBook(), tuner=omni.PolicyTuner())

    def test_a_handled_command_walks_all_nine_in_order(self):
        async def go():
            with temp_workspace() as ws:
                atlas, harness = self.harness(ws)
                atlas.verifier.add(omni.regex_postcondition("hi"))
                await harness.handle("echo hi", question="hi", expect="hi")
                stages = tuple(harness.stages_run)
                atlas.close()
                return stages
        self.assertEqual(asyncio.run(go()), omni.HARNESS_STAGES)

    def test_a_refused_plan_stops_at_respond_without_acting(self):
        async def go():
            with temp_workspace() as ws:
                atlas, harness = self.harness(ws)
                steps = [Step(capability="omni_agent",
                              action="SQLite memory store", args={"key": "k"})
                         for _ in range(13)]
                result = await harness.handle(
                    "too long", question="x", expect="x", steps=steps)
                stages = tuple(harness.stages_run)
                atlas.close()
                return result, stages
        result, stages = asyncio.run(go())
        self.assertFalse(result["ok"])
        self.assertNotIn("act", stages)
        self.assertEqual(stages[-1], "respond")

    def test_all_four_memory_tiers_are_written(self):
        async def go():
            with temp_workspace() as ws:
                atlas, harness = self.harness(ws)
                atlas.verifier.add(omni.regex_postcondition("hi"))
                await harness.handle("echo hi", question="hi", expect="hi")
                written = set(harness.tiers_written)
                atlas.close()
                return written
        self.assertEqual(asyncio.run(go()), set(omni.MEMORY_TIERS))

    def test_the_harness_never_calls_a_tool_function_directly(self):
        """Every invocation must go through the gate.

        Checked on the source rather than by observation: a harness that
        called ``self.tools[name](...)`` on any path would have an
        ungoverned path, and that path might simply not be exercised.
        """
        import ast
        import inspect
        source = inspect.getsource(omni.Harness)
        tree = ast.parse(source.lstrip())
        calls = {node.func.attr for node in ast.walk(tree)
                 if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Attribute)}
        self.assertIn("call", calls)
        for forbidden in ("fn", "invoke_unchecked"):
            self.assertNotIn(forbidden, calls)


class TestItDoesNotOverclaim(unittest.TestCase):
    def test_the_module_names_the_library_gap_it_works_around(self):
        doc = omni.__doc__ or ""
        self.assertIn("record arguments", doc)

    def test_the_substitutions_name_the_offline_judge(self):
        subs = " ".join(systems.get(SLUG).substitutions).lower()
        self.assertIn("judge", subs)
        self.assertIn("no network call is made", subs)

    def test_the_stricter_substitution_is_labelled_as_such(self):
        subs = " ".join(systems.get(SLUG).substitutions)
        self.assertIn("stricter than the design", subs)

    def test_no_credential_shaped_literal_is_in_the_source(self):
        from atlas import secrets
        import inspect
        findings = secrets.scan_text(inspect.getsource(omni))
        self.assertEqual(findings, [], f"credential-shaped literal: {findings}")


if __name__ == "__main__":
    unittest.main()
