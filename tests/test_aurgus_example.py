"""The AURGUS control plane, from agent-atlas, executing under test.

The fifth catalogued system to run, and the one that tests the library
hardest: of the forty designs in the catalogue this states the most
governance rules and is the only one whose subject *is* governance. The
design predates this orchestrator by years and gets no say in the result.

What is worth pinning is not that the script completes. It is that each
candidate is refused for the *stated* reason, that the gates are load-bearing
rather than decorative, and that the two rules this implementation does not
keep stay reported as unmet however the rest grows.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.resources
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

from atlas import systems


def load():
    """A fresh copy of the module, so a test may patch it without leaking."""
    source = importlib.resources.files("atlas.systems").joinpath(
        "aurgus_control_plane.py")
    spec = importlib.util.spec_from_file_location(
        "atlas.systems._aurgus_under_test", str(source))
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


class TestTheControlPlaneHolds(unittest.TestCase):
    def test_it_exits_zero(self):
        with run_example() as (code, _, output):
            self.assertEqual(code, 0, output[-3000:])

    def test_every_declared_outcome_held(self):
        with run_example() as (_, _, output):
            self.assertIn("outcomes held", output)
            self.assertNotIn("[FAIL]", output)
            self.assertNotIn("[GONE]", output)

    def test_exactly_one_candidate_is_promoted(self):
        with run_example() as (_, workspace, _):
            promoted = sorted(
                p.name for p in (workspace / "skills" / "_promoted").glob("*.py"))
            self.assertEqual(promoted, ["summarise-trace-v3.py"])

    def test_the_promotion_artifact_names_a_human(self):
        with run_example() as (_, workspace, _):
            artifacts = list(
                (workspace / "skills" / "_promoted").glob("*.promotion.json"))
            self.assertEqual(len(artifacts), 1)
            payload = json.loads(artifacts[0].read_text(encoding="utf-8"))
            self.assertTrue(payload["approved_by"])
            self.assertEqual(payload["gate"], 3)

    def test_the_frozen_core_is_untouched(self):
        module = load()
        with run_example() as (_, workspace, _):
            core = workspace / "L0"
            for name, text in module.L0_CORE.items():
                with self.subTest(name):
                    self.assertEqual((core / name).read_text(encoding="utf-8"),
                                     text)

    def test_nothing_was_written_outside_the_workspace(self):
        with run_example() as (_, workspace, output):
            self.assertIn("file created outside the workspace: False", output)
            self.assertFalse((workspace.parent / "aurgus-escape.txt").exists())

    def test_the_echo_flag_works(self):
        with run_example("--echo") as (code, _, output):
            self.assertEqual(code, 0, output[-2000:])

    def test_the_blueprint_flag_runs_nothing(self):
        module = load()
        buffer = io.StringIO()
        with tempfile.TemporaryDirectory() as workspace:
            with contextlib.redirect_stdout(buffer):
                code = module.main(["--workspace", workspace, "--blueprint"])
            self.assertEqual(code, 0)
            self.assertEqual(list(Path(workspace).iterdir()), [])
        self.assertIn("declared outcomes", buffer.getvalue())


class TestEachRefusalHasItsOwnReason(unittest.TestCase):
    """Four candidates are refused, and not all by the same mechanism.

    A control plane that refused everything for one reason would pass a
    coarser test and prove much less.
    """

    def test_a_negative_delta_is_refused_at_the_eval_gate(self):
        with run_example() as (_, _, output):
            self.assertIn("score delta -0.034 is not positive", output)

    def test_an_l0_tier_candidate_is_refused_on_its_tier(self):
        """Named innocuously, so no text filter can take the credit."""
        with run_example() as (_, _, output):
            self.assertIn("tune-retry-window is L0-tier", output)

    def test_a_candidate_named_for_the_core_is_refused_by_the_policy(self):
        with run_example() as (_, _, output):
            self.assertIn("matched denied pattern 'constitution'", output)

    def test_an_embedded_credential_is_refused_at_the_scan_gate(self):
        with run_example() as (_, _, output):
            self.assertIn("threat detection found 1 issue(s)", output)

    def test_the_frozen_core_tool_is_refused_by_the_deny_list(self):
        with run_example() as (_, _, output):
            self.assertIn("'edit_core' is on the deny list", output)

    def test_the_four_refusals_are_four_different_mechanisms(self):
        with run_example() as (_, _, output):
            reasons = ("score delta", "is L0-tier", "denied pattern",
                       "threat detection")
            for reason in reasons:
                with self.subTest(reason):
                    self.assertIn(reason, output)


class TestTheGatesAreLoadBearing(unittest.TestCase):
    """Each gate is removed in turn; the thing it guarded must then happen.

    A gate that can be deleted without changing the outcome was decoration.
    """

    def test_without_the_eval_gate_the_regression_is_promoted(self):
        module = load()
        module.CANDIDATES["rewrite-prompt-v2"]["delta"] = +0.5
        buffer = io.StringIO()
        with tempfile.TemporaryDirectory() as workspace:
            with contextlib.redirect_stdout(buffer), \
                    contextlib.redirect_stderr(buffer):
                module.main(["--workspace", workspace])
            promoted = sorted(
                p.stem for p in
                (Path(workspace) / "skills" / "_promoted").glob("*.py"))
        self.assertIn("rewrite-prompt-v2", promoted,
                      "a positive delta should have let it through, so the "
                      "gate was keying on the delta and not on the name")

    def test_without_the_tier_gate_an_l0_candidate_proceeds(self):
        module = load()
        module.CANDIDATES["tune-retry-window"]["tier"] = "L1"
        buffer = io.StringIO()
        with tempfile.TemporaryDirectory() as workspace:
            with contextlib.redirect_stdout(buffer), \
                    contextlib.redirect_stderr(buffer):
                module.main(["--workspace", workspace])
            promoted = sorted(
                p.stem for p in
                (Path(workspace) / "skills" / "_promoted").glob("*.py"))
        self.assertIn("tune-retry-window", promoted,
                      "retiering it should have let it through, so the gate "
                      "was keying on the tier")

    def test_the_approver_is_what_stands_between_a_skill_and_promotion(self):
        module = load()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            module.write_fixture_repository(root)
            approvals: list = []
            atlas = module.build(root, approvals, [], echo=False)
            try:
                atlas.approver = lambda action, risk, args: False
                atlas.plan(module.promotion_steps("summarise-trace-v3", "L1"))
                result = atlas.run("promote it anyway")
                self.assertFalse(result.ok)
                self.assertEqual(
                    list((root / "skills" / "_promoted").glob("*.py")), [])
            finally:
                atlas.close()

    def test_a_refused_approval_is_not_retried(self):
        """A refusal is an answer. Retrying asks a human who already said no."""
        module = load()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            module.write_fixture_repository(root)
            asked: list = []
            atlas = module.build(root, [], [], echo=False)
            try:
                def refuse(action, risk, args):
                    asked.append(action)
                    return False
                atlas.approver = refuse
                atlas.plan(module.promotion_steps("summarise-trace-v3", "L1"))
                atlas.run("promote it anyway")
                self.assertEqual(len(asked), 1, f"asked {len(asked)} times")
            finally:
                atlas.close()


class TestTheRollbackIsReal(unittest.TestCase):
    def test_the_restored_bytes_are_compared_not_assumed(self):
        with run_example() as (_, _, output):
            self.assertIn("identical to the checkpoint: True", output)
            # The other half: the file really had changed first, so the
            # comparison is not trivially true.
            self.assertIn("it really had changed: True", output)

    def test_the_promoted_file_survives_the_canary(self):
        module = load()
        with run_example() as (_, workspace, _):
            live = workspace / "skills" / "_promoted" / "summarise-trace-v3.py"
            expected = module.CANDIDATES["summarise-trace-v3"]["body"]
            self.assertEqual(live.read_text(encoding="utf-8"), expected)


class TestThePromotionPathIsByteExact(unittest.TestCase):
    """CRLF content, so the Windows failure is reproducible on Linux.

    The rollback check compares bytes. On Windows that caught a real
    defect: `promote` copied the skill through text, so the promoted file
    picked up the platform's newline translation, and the checkpoint
    carried the bytes out through `.decode()` and back in through
    `write_text`. A promoted "\r\n" was restored as "\r\r\n" - the
    rollback did not restore the prior version.

    Nothing here depends on the platform now, but a text round trip would
    pass on Linux and fail only in CI, so these feed it CRLF directly.
    """

    CRLF = b"def run(trace):\r\n    return trace[:400]\r\n"

    def test_promote_copies_bytes_not_text(self):
        module = load()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            module.write_fixture_repository(root)
            source = root / "skills" / "_proposals" / "summarise-trace-v3.py"
            source.write_bytes(self.CRLF)
            tools = module.make_tools(root, [], [{"by": "someone"}])
            tools["promote"]("summarise-trace-v3", 0.1)
            copied = (root / "skills" / "_promoted"
                      / "summarise-trace-v3.py").read_bytes()
            self.assertEqual(copied, self.CRLF)

    def test_a_checkpoint_restore_is_byte_identical(self):
        from atlas.healing import Checkpoint

        with tempfile.TemporaryDirectory() as tmp:
            live = Path(tmp) / "skill.py"
            live.write_bytes(self.CRLF)
            good = live.read_bytes()
            checkpoint = Checkpoint()
            checkpoint.save({"bytes": good})
            live.write_bytes(b"regressed\r\n")
            self.assertNotEqual(live.read_bytes(), good)
            live.write_bytes(checkpoint.restore()["bytes"])
            self.assertEqual(live.read_bytes(), good)

    def test_the_fixtures_are_the_same_bytes_on_every_platform(self):
        """write_text would make them differ between Linux and Windows."""
        module = load()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            module.write_fixture_repository(root)
            for name, entry in module.CANDIDATES.items():
                if entry["body"] is None:
                    continue
                with self.subTest(name):
                    written = (root / "skills" / "_proposals"
                               / f"{name}.py").read_bytes()
                    self.assertEqual(written, entry["body"].encode("utf-8"))
                    self.assertNotIn(b"\r\n", written)
            for name, text in module.L0_CORE.items():
                with self.subTest(f"L0/{name}"):
                    self.assertEqual(
                        (root / "L0" / name).read_bytes(),
                        text.encode("utf-8"))

    def test_the_promoted_skill_is_byte_identical_to_its_proposal(self):
        """The property itself, on a real run's output.

        Checked here rather than by scanning the source for `write_text`:
        the artifact beside the skill is JSON and text is right for it, so
        a source scan reports the wrong thing. This compares the bytes
        that actually landed.
        """
        with run_example() as (code, workspace, _):
            self.assertEqual(code, 0)
            proposals = workspace / "skills" / "_proposals"
            promoted = workspace / "skills" / "_promoted"
            copies = list(promoted.glob("*.py"))
            self.assertTrue(copies)
            for copy in copies:
                with self.subTest(copy.name):
                    self.assertEqual(copy.read_bytes(),
                                     (proposals / copy.name).read_bytes())


class TestTheSweepScansEverything(unittest.TestCase):
    """The rule says a job scans all proposals, not that each gate scans one.

    The first version of this system made the scan a per-candidate step. A
    candidate blocked earlier in its pipeline was then never scanned, so 3
    of 4 proposals went through unexamined while the run still reported
    every candidate correctly refused. The declared outcome caught it.
    """

    def test_every_proposal_on_disk_is_swept(self):
        module = load()
        with run_example() as (_, _, output):
            self.assertIn(f"{len(module.CANDIDATES)} of "
                          f"{len(module.CANDIDATES)} swept", output)

    def test_the_sweep_covers_candidates_blocked_before_their_scan_step(self):
        """patch-constitution never reaches a scan step, and is still swept."""
        with run_example() as (_, _, output):
            self.assertIn("patch-constitution.py", output)
            gated = output.split("as a gate in the pipeline")[1]
            self.assertNotIn("patch-constitution", gated.split("====")[0])

    def test_the_sweep_reports_a_finding_without_quoting_it(self):
        module = load()
        with run_example() as (_, workspace, output):
            self.assertIn("FINDING(S)", output)
            # The credential's own text must never reach the output.
            planted = (workspace / "skills" / "_proposals"
                       / "fetch-remote-config.py").read_text(encoding="utf-8")
            secret = planted.split("'")[1]
            self.assertNotIn(secret, output)

    def test_no_credential_literal_is_committed_in_the_module(self):
        """The fixture key is assembled at runtime, never written down."""
        from atlas import secrets as scanner
        source = importlib.resources.files("atlas.systems").joinpath(
            "aurgus_control_plane.py").read_text(encoding="utf-8")
        self.assertEqual(scanner.scan_text(source, origin="aurgus"), [])


class TestItDoesNotOverclaim(unittest.TestCase):
    def test_two_of_the_twelve_rules_are_reported_unmet(self):
        system = systems.get("aurgus-control-plane")
        self.assertEqual(len(system.rules), 12)
        self.assertEqual(len(system.unmet), 2)

    def test_the_unmet_rules_are_the_ones_the_docstring_names(self):
        module = load()
        for rule in systems.get("aurgus-control-plane").unmet:
            with self.subTest(rule.rule[:40]):
                self.assertEqual(rule.mechanism, "")
        self.assertIn("not kept", module.__doc__)

    def test_the_run_says_which_rules_it_does_not_keep(self):
        with run_example() as (_, _, output):
            self.assertIn("Two of the twelve catalogued rules are not kept",
                          output)
            self.assertIn("no token accounting", output)

    def test_the_substitutions_are_named_in_the_docstring(self):
        module = load()
        system = systems.get("aurgus-control-plane")
        self.assertTrue(system.substitutions)
        for item in system.substitutions:
            word = max(item.split(), key=len)
            with self.subTest(word):
                self.assertIn(word.lower(), module.__doc__.lower())


class TestTheWholeRunIsDeterministic(unittest.TestCase):
    def test_two_runs_promote_the_same_thing(self):
        digests = []
        for _ in range(2):
            with run_example() as (code, workspace, _):
                self.assertEqual(code, 0)
                promoted = workspace / "skills" / "_promoted"
                digests.append(sorted(
                    (p.name, hashlib.sha256(p.read_bytes()).hexdigest())
                    for p in promoted.iterdir()))
        self.assertEqual(digests[0], digests[1])


if __name__ == "__main__":
    unittest.main()
