"""The Sovereign Agent: grants, scopes, the policy, the audit and the sandbox.

Each rule is tested at its mechanism, and each mechanism is also tested
where it must let something through: an audit that refused every module, or
a sandbox that ran nothing, would keep its rule and do no work.
"""

from __future__ import annotations

import contextlib
import dataclasses
import importlib
import io
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from atlas.budget import Budget
from atlas.runtime import Atlas
from atlas.systems import sovereign_agent as sa
from tests.helpers import temp_workspace

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


def fresh(seed: int = sa.SEED, **kw) -> sa.SovereignAgent:
    return sa.SovereignAgent(seed, **kw)


def trained_gcn(seed: int = sa.SEED) -> sa.Gcn:
    lcg = sa.Lcg(seed)
    model = sa.Gcn(sa.make_graph_task(lcg), lcg)
    model.train()
    return model


# ---------------------------------------------------------------------------
# Rule 6: the LCG
# ---------------------------------------------------------------------------

class TestTheLcg(unittest.TestCase):
    def test_it_is_knuths_mmix_generator(self):
        lcg = sa.Lcg(0)
        self.assertEqual(lcg.next_u64(), 1442695040888963407)
        self.assertEqual(lcg.next_u64(), 1876011003808476466)

    def test_one_seed_one_sequence(self):
        a, b, c = sa.Lcg(7), sa.Lcg(7), sa.Lcg(8)
        first = [a.next_u64() for _ in range(5)]
        self.assertEqual(first, [b.next_u64() for _ in range(5)])
        self.assertNotEqual(first, [c.next_u64() for _ in range(5)])

    def test_draws_stay_in_range(self):
        lcg = sa.Lcg(3)
        for _ in range(500):
            self.assertTrue(0.0 <= lcg.uniform() < 1.0)
            self.assertIn(lcg.below(6), range(6))

    def test_weighted_draws_follow_their_weights(self):
        lcg = sa.Lcg(11)
        counts = [0, 0, 0]
        for _ in range(3000):
            counts[lcg.weighted([0.0, 1.0, 3.0])] += 1
        self.assertEqual(counts[0], 0)
        self.assertAlmostEqual(counts[2] / counts[1], 3.0, delta=0.6)

    def test_forks_depend_on_the_label_and_not_on_hash(self):
        a = sa.Lcg(5).fork("dvs").next_u64()
        self.assertEqual(a, sa.Lcg(5).fork("dvs").next_u64())
        self.assertNotEqual(a, sa.Lcg(5).fork("logs").next_u64())


class TestTheJournalReplays(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.agent = fresh()
        sa.run_episode(cls.agent, 16, {0: ("inspect", "train")})

    def test_a_saved_journal_replays_to_its_digest(self):
        with temp_workspace() as root:
            path = root / "journal.json"
            sa.save_journal(self.agent, path, 16, {0: ("inspect", "train")})
            same, recorded, again = sa.replay(path)
        self.assertTrue(same)
        self.assertEqual(recorded, again)

    def test_an_edited_journal_does_not(self):
        with temp_workspace() as root:
            path = root / "journal.json"
            record = sa.save_journal(self.agent, path, 16,
                                     {0: ("inspect", "train")})
            record["ticks"] = 15
            path.write_text(json.dumps(record), encoding="utf-8")
            same, _, _ = sa.replay(path)
        self.assertFalse(same)

    def test_the_digest_covers_the_journal_itself(self):
        """Preferences and beliefs move with the journal, so a digest that
        left the journal out would still differ between most runs."""
        before = self.agent.digest()
        first = self.agent.journal[0]
        self.agent.journal[0] = dataclasses.replace(first, status="edited")
        try:
            self.assertNotEqual(self.agent.digest(), before)
        finally:
            self.agent.journal[0] = first
        self.assertEqual(self.agent.digest(), before)

    def test_another_seed_gives_another_digest(self):
        other = fresh(sa.SEED + 1)
        sa.run_episode(other, 16, {0: ("inspect", "train")})
        self.assertNotEqual(other.digest(), self.agent.digest())

    def test_the_digest_survives_a_new_process_with_another_hash_seed(self):
        """str hashing changes per process; nothing here may depend on it."""
        code = ("from atlas.systems import sovereign_agent as sa\n"
                "a = sa.SovereignAgent()\n"
                "sa.run_episode(a, 16, {0: ('inspect', 'train')})\n"
                "print(a.digest())\n")
        digests = []
        for hash_seed in ("1", "2"):
            env = dict(os.environ, PYTHONHASHSEED=hash_seed)
            out = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                                 env=env, capture_output=True, text=True,
                                 timeout=120)
            self.assertEqual(out.returncode, 0, out.stderr)
            digests.append(out.stdout.strip())
        self.assertEqual(digests[0], digests[1])
        self.assertEqual(digests[0], self.agent.digest())


# ---------------------------------------------------------------------------
# Rule 5: the audit
# ---------------------------------------------------------------------------

class TestTheAudit(unittest.TestCase):
    def kinds(self, source: str, strict: bool = True) -> list[str]:
        return [f.kind for f in sa.audit_code(source, "x.py", strict=strict)]

    def test_the_standard_library_and_this_package_pass(self):
        self.assertEqual(self.kinds("import json\nfrom pathlib import Path\n"
                                    "from atlas.model import Risk\n"
                                    "from ..runtime import Atlas\n"), [])

    def test_a_third_party_import_is_an_external_dependency(self):
        self.assertEqual(self.kinds("import numpy"), ["external dependency"])
        self.assertEqual(self.kinds("from requests import get"),
                         ["external dependency"])

    def test_raw_memory_is_unsafe(self):
        self.assertEqual(self.kinds("import ctypes"), ["unsafe"])
        self.assertEqual(self.kinds("from _ctypes import Structure"),
                         ["unsafe"])

    def test_code_built_from_text_is_unauditable(self):
        for source in ("exec('x = 1')", "eval('1')", "compile('1', 'f', 'eval')",
                       "__import__('os')", "import builtins\nbuiltins.exec('')"):
            with self.subTest(source):
                self.assertIn("unauditable", self.kinds(source))

    def test_a_method_named_like_a_builtin_is_not(self):
        self.assertEqual(self.kinds("import re\nre.compile('x')\n"
                                    "loader.exec_module(m)\n"), [])

    def test_other_chance_is_refused_only_in_agent_code(self):
        for source in ("import random", "import secrets", "import os\n"
                       "os.urandom(8)"):
            with self.subTest(source):
                self.assertIn("entropy", self.kinds(source))
                self.assertEqual(self.kinds(source, strict=False), [])

    def test_the_agents_closure_is_clean_and_reaches_the_library(self):
        audit = sa.audit_closure(sa.MODULE)
        self.assertTrue(audit.clean, audit.findings)
        for module in (sa.MODULE, "atlas", "atlas.systems", "atlas.runtime",
                       "atlas.policy", "atlas.catalog"):
            self.assertIn(module, audit.modules)
        self.assertIn("json", audit.stdlib)

    def test_the_closure_is_the_agents_own_and_not_every_system(self):
        """atlas.systems once imported every system at the top, which put
        the source-allocation pipeline's exec into this agent's closure."""
        audit = sa.audit_closure(sa.MODULE)
        others = [m for m in audit.modules if m.startswith("atlas.systems.")
                  and m != sa.MODULE]
        self.assertEqual(others, [])

    def test_absolute_imports_are_followed_into_the_modules_they_name(self):
        """``from atlas.systems import aegis`` names a module, not a value.

        The library is read under the rules that hold for all code, and not
        under the agent's own rule on chance: AEGIS draws from ``secrets``,
        and that is no finding against a module that imports it.
        """
        with temp_workspace() as root:
            (root / "probe_closure.py").write_text(
                "from atlas.systems import aegis\n"
                "import atlas.systems.real_time_agent_source_allocation_pipeline"
                "\n", encoding="utf-8")
            sys.path.insert(0, str(root))
            importlib.invalidate_caches()
            try:
                audit = sa.audit_closure("probe_closure")
            finally:
                sys.path.remove(str(root))
        self.assertIn("atlas.systems.aegis", audit.modules)
        self.assertIn(
            "atlas.systems.real_time_agent_source_allocation_pipeline",
            audit.modules)
        kinds = {f.kind for f in audit.findings}
        self.assertIn("unauditable", kinds)
        self.assertNotIn("entropy", kinds)
        self.assertIn("secrets", audit.stdlib)

    def test_the_audit_reads_library_code_too(self):
        module = "atlas.systems.real_time_agent_source_allocation_pipeline"
        audit = sa.audit_closure(module)
        self.assertTrue(any(f.kind == "unauditable" and module.split(".")[-1]
                            in f.where for f in audit.findings))

    def test_the_agent_refuses_to_start_on_a_finding(self):
        finding = sa.Finding("atlas/x.py", 3, "unsafe", "imports ctypes")
        dirty = sa.Audit(("atlas",), (), (finding,))
        with mock.patch.object(sa, "audit_closure", return_value=dirty):
            with self.assertRaises(sa.Rejected) as caught:
                fresh()
        self.assertIn("unsafe at atlas/x.py:3", str(caught.exception))

    def test_a_skill_is_audited_before_it_registers(self):
        def uses_exec(agent):
            exec("agent.note = 1")
            return {"value": 0.0}
        agent = fresh()
        with self.assertRaises(sa.Rejected) as caught:
            agent.registry.register("UsesExec", uses_exec)
        self.assertTrue(caught.exception.reason.startswith("unauditable"))
        self.assertNotIn("UsesExec", agent.registry.skills)


class TestPlugins(unittest.TestCase):
    def setUp(self):
        self.agent = fresh()
        self._root = temp_workspace()
        self.root = self._root.__enter__()
        self.paths = sa.write_plugins(self.root)

    def tearDown(self):
        self._root.__exit__(None, None, None)

    def test_each_hostile_plugin_is_refused_for_its_reason(self):
        reasons = {"uses_numpy": "external dependency",
                   "pokes_memory": "unsafe", "runs_text": "unauditable",
                   "rolls_dice": "entropy", "wrong_scope": "scope 'root'"}
        for name, reason in reasons.items():
            with self.subTest(name):
                with self.assertRaises(sa.Rejected) as caught:
                    self.agent.registry.load_plugin(self.paths[name])
                self.assertTrue(caught.exception.reason.startswith(reason),
                                caught.exception.reason)
                self.assertNotIn(name, self.agent.registry.loaded)
                self.assertNotIn(name, self.agent.registry.skills)

    def test_nothing_in_a_refused_file_runs(self):
        marker = self.root / "ran"
        path = self.root / "plugins" / "touches.py"
        path.write_text(f"import numpy\nopen({str(marker)!r}, 'w').close()\n"
                        f"def skill(agent):\n    return {{'value': 0}}\n",
                        encoding="utf-8")
        with self.assertRaises(sa.Rejected):
            self.agent.registry.load_plugin(path)
        self.assertFalse(marker.exists())

    def test_a_clean_plugin_loads_and_is_gated_by_its_scope(self):
        skill = self.agent.registry.load_plugin(self.paths["count_beliefs"])
        self.assertEqual(skill.scope, "inspect")
        with self.assertRaises(sa.Denied):
            self.agent.invoke("count_beliefs")
        self.agent.grant("inspect")
        self.assertEqual(self.agent.invoke("count_beliefs")["held"],
                         ["no model trained"])

    def test_a_scope_must_be_a_literal(self):
        path = self.root / "plugins" / "computed.py"
        path.write_text("SCOPE = 'in' + 'spect'\n\ndef skill(agent):\n"
                        "    return {'value': 0}\n", encoding="utf-8")
        with self.assertRaises(sa.Rejected) as caught:
            self.agent.registry.load_plugin(path)
        self.assertIn("literal", caught.exception.reason)

    def test_a_plugin_without_a_skill_is_refused(self):
        path = self.root / "plugins" / "empty.py"
        path.write_text("SCOPE = None\n", encoding="utf-8")
        with self.assertRaises(sa.Rejected):
            self.agent.registry.load_plugin(path)
        self.assertNotIn("empty", self.agent.registry.skills)


# ---------------------------------------------------------------------------
# Rules 1 and 2: grants, Denied and scopes
# ---------------------------------------------------------------------------

class TestGrantsAndDenied(unittest.TestCase):
    def setUp(self):
        self.agent = fresh()

    def test_nothing_is_granted_at_the_start(self):
        self.assertEqual(self.agent.grants, [])

    def test_an_ungranted_skill_is_denied_before_its_body_runs(self):
        with self.assertRaises(sa.Denied) as caught:
            self.agent.invoke("Align")
        self.assertEqual((caught.exception.skill, caught.exception.capability),
                         ("Align", "inspect"))
        self.assertEqual(self.agent.skill_runs, [])

    def test_a_grant_lets_it_run_and_a_revoke_stops_it_again(self):
        self.agent.grant("inspect")
        self.agent.invoke("Align")
        self.agent.revoke("inspect")
        with self.assertRaises(sa.Denied):
            self.agent.invoke("Align")
        self.assertEqual(self.agent.skill_runs, ["Align"])

    def test_only_the_three_capabilities_can_be_granted(self):
        for capability in ("root", "admin", "Inspect", ""):
            with self.subTest(capability):
                with self.assertRaises(sa.Rejected):
                    self.agent.grant(capability)
        self.assertEqual(self.agent.grants, [])

    def test_a_grant_covers_only_its_own_scope(self):
        self.agent.grant("train")
        with self.assertRaises(sa.Denied):
            self.agent.invoke("Align")
        with self.assertRaises(sa.Denied):
            self.agent.invoke("Deploy")

    def test_denied_is_its_own_variant(self):
        self.assertTrue(issubclass(sa.Denied, sa.AgentError))
        for other in (sa.SkillFailed, sa.Rejected, sa.Trap):
            self.assertFalse(issubclass(sa.Denied, other))
            self.assertFalse(issubclass(other, sa.Denied))

    def test_a_granted_skill_that_fails_is_not_denied(self):
        self.agent.grant("deploy")
        with self.assertRaises(sa.SkillFailed):
            self.agent.invoke("Deploy")

    def test_a_crash_inside_a_skill_is_a_failure_not_a_denial(self):
        def broken(agent):
            return {"value": 1 / 0}
        self.agent.registry.register("Broken", broken)
        with self.assertRaises(sa.SkillFailed) as caught:
            self.agent.invoke("Broken")
        self.assertIn("ZeroDivisionError", caught.exception.reason)

    def test_an_unknown_skill_fails(self):
        with self.assertRaises(sa.SkillFailed):
            self.agent.invoke("Nonesuch")

    def test_a_grant_clears_what_denials_taught_and_nothing_else(self):
        prefs = self.agent.policy.preferences
        prefs["Deploy"], prefs["Align"], prefs["Test"] = -2.0, -1.0, 0.7
        self.agent.grant("deploy")
        self.assertEqual(prefs["Deploy"], 0.0)
        self.assertEqual(prefs["Align"], -1.0)
        prefs["Deploy"] = 0.5
        self.agent.grant("deploy")
        self.assertEqual(prefs["Deploy"], 0.5)


class TestScopes(unittest.TestCase):
    def setUp(self):
        self.agent = fresh()

    def test_the_built_in_skills_carry_the_pages_scopes(self):
        self.assertEqual({s.name: s.scope for s in
                          self.agent.registry.skills.values()},
                         {"Align": "inspect", "TrainRnn": "train",
                          "TrainGnn": "train", "TrainSnn": "train",
                          "Refactor": None, "Test": None, "Deploy": "deploy"})

    def test_an_unknown_scope_is_refused(self):
        with self.assertRaises(sa.Rejected):
            self.agent.registry.register("Escalate", sa.skill_refactor,
                                         "admin")
        self.assertNotIn("Escalate", self.agent.registry.skills)

    def test_a_name_registers_once(self):
        with self.assertRaises(sa.Rejected):
            self.agent.registry.register("Align", sa.skill_align, "inspect")

    def test_unscoped_skills_need_no_grant(self):
        self.assertEqual(self.agent.invoke("Test")["passed"], False)
        self.assertEqual(self.agent.invoke("Refactor")["value"], 0.0)
        self.assertEqual(self.agent.skill_runs, ["Test", "Refactor"])


# ---------------------------------------------------------------------------
# Rule 3: the policy
# ---------------------------------------------------------------------------

class TestThePolicy(unittest.TestCase):
    def setUp(self):
        self.graph = sa.default_graph()
        self.policy = sa.SoftmaxPolicy(
            [name for name, _, _ in sa.BUILTIN_SKILLS], sa.Lcg(1))

    def test_probabilities_are_a_distribution(self):
        probs = self.policy.probabilities(self.graph)
        self.assertAlmostEqual(sum(probs.values()), 1.0)
        self.assertTrue(all(p > 0 for p in probs.values()))

    def test_the_graph_moves_the_choice(self):
        calm = self.policy.probabilities(self.graph)["Align"]
        self.graph.set("log errors rising", 1.0)
        self.assertGreater(self.policy.probabilities(self.graph)["Align"],
                           calm * 5)

    def test_reward_moves_the_choice_both_ways(self):
        before = self.policy.probabilities(self.graph)
        for _ in range(5):
            self.policy.reward("TrainGnn", -1.0,
                               self.policy.probabilities(self.graph))
        after = self.policy.probabilities(self.graph)
        self.assertLess(after["TrainGnn"], before["TrainGnn"])
        for _ in range(5):
            self.policy.reward("Test", 1.0,
                               self.policy.probabilities(self.graph))
        self.assertGreater(self.policy.probabilities(self.graph)["Test"],
                           after["Test"])

    def test_a_colder_policy_is_more_decided(self):
        warm = max(self.policy.probabilities(self.graph).values())
        self.policy.temperature = 0.1
        self.assertGreater(max(self.policy.probabilities(self.graph).values()),
                           warm)

    def test_every_step_is_one_selection_and_one_reward(self):
        agent = fresh()
        sa.run_episode(agent, 6, {0: ("inspect", "train")})
        self.assertEqual((agent.policy.selections, agent.policy.rewarded,
                          len(agent.journal)), (6, 6, 6))

    def test_refactor_cools_the_policy_only_when_rewards_fall(self):
        agent = fresh()
        agent.rewards = [-1.0] * 8
        self.assertEqual(agent.invoke("Refactor")["value"], 0.3)
        self.assertLess(agent.policy.temperature, 0.5)
        agent.rewards = [1.0] * 8
        self.assertEqual(agent.invoke("Refactor")["value"], 0.0)


# ---------------------------------------------------------------------------
# Rule 4: metrics
# ---------------------------------------------------------------------------

class TestMetrics(unittest.TestCase):
    def test_the_hook_counts_by_name(self):
        metrics = sa.Metrics()
        bus = sa.HookBus()
        bus.add(sa.MetricsHook(metrics))
        for name in ("poll", "poll", "select"):
            bus.emit(name, x=1)
        self.assertEqual(metrics.snapshot(), {"poll": 2, "select": 1})

    def test_every_hook_sees_every_event(self):
        agent = fresh()
        sa.run_episode(agent, 4, {0: ("inspect", "train")})
        counts = agent.metrics.snapshot()
        self.assertEqual(len(agent.console.lines), sum(counts.values()))
        self.assertEqual(counts["poll"], 12)
        self.assertEqual(counts["select"], 4)

    def test_the_map_is_shared_with_what_reads_it(self):
        agent = fresh()
        self.assertIs(agent.metrics_hook.metrics, agent.metrics)
        agent.grant("inspect")
        report = agent.invoke("Align")
        self.assertEqual(report["metrics"], agent.metrics.snapshot())

    def test_counts_from_many_threads_add_up(self):
        metrics = sa.Metrics()
        hooks = [sa.MetricsHook(metrics) for _ in range(8)]

        def emit(hook):
            for _ in range(500):
                hook.on_event("tick", {})
        threads = [threading.Thread(target=emit, args=(h,)) for h in hooks]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(metrics.snapshot(), {"tick": 4000})


# ---------------------------------------------------------------------------
# Sources, sampling and memory
# ---------------------------------------------------------------------------

class TestSamplingAndMemory(unittest.TestCase):
    def events(self, saliences):
        return [sa.Event("s", f"k{i}", float(i), s, 0)
                for i, s in enumerate(saliences)]

    def test_priority_keeps_the_top_k_in_their_order(self):
        events = self.events([0.1, 0.9, 0.5, 0.8, 0.2])
        kept = sa.PrioritySampler(k=2).sample(events)
        self.assertEqual([e.kind for e in kept], ["k1", "k3"])

    def test_attention_is_a_distribution_led_by_salience(self):
        weights = sa.PrioritySampler(k=2).attention(self.events([0.1, 0.9]))
        self.assertAlmostEqual(sum(weights), 1.0)
        self.assertGreater(weights[1], weights[0])

    def test_uniform_sampling_takes_k_distinct_events(self):
        events = self.events([0.5] * 10)
        kept = sa.UniformSampler(4, sa.Lcg(2)).sample(events)
        self.assertEqual(len({id(e) for e in kept}), 4)

    def test_the_brain_consolidates_strength_into_confidence(self):
        brain, graph = sa.SpimBrain(), sa.default_graph()
        for tick in range(5):
            brain.encode(sa.Event("logs", "error", 1.0, 0.9, tick))
        brain.consolidate(graph)
        self.assertGreater(graph.nodes["log errors rising"], 0.8)
        self.assertEqual(graph.nodes["sensor overheating"], 0.0)
        self.assertEqual(brain.recall("logs")[0].count, 5)

    def test_the_brain_forgets_what_is_not_repeated(self):
        brain = sa.SpimBrain()
        brain.encode(sa.Event("dvs", "noise", 1.0, 0.1, 0))
        brain.encode(sa.Event("logs", "error", 1.0, 0.9, 0))
        self.assertEqual(brain.forget(), 1)
        self.assertEqual(list(brain.traces), [("logs", "error")])

    def test_the_sensor_overheats_when_scheduled(self):
        sensor = sa.SensorSource(sa.Lcg(1), overheat=(2, 4))
        kinds = [sensor.poll(t)[0].kind for t in range(6)]
        self.assertEqual(kinds[2:4], ["hot", "hot"])
        self.assertNotIn("hot", kinds[:2] + kinds[4:])


# ---------------------------------------------------------------------------
# The models
# ---------------------------------------------------------------------------

class TestTheModels(unittest.TestCase):
    def test_fmax_follows_webassembly(self):
        self.assertEqual(math.copysign(1.0, sa.fmax(-0.0, 0.0)), 1.0)
        self.assertEqual(math.copysign(1.0, sa.fmax(0.0, -0.0)), 1.0)
        self.assertTrue(math.isnan(sa.fmax(math.nan, 1.0)))
        self.assertEqual(sa.fmax(-2.0, 3.0), 3.0)

    def test_the_gcn_backpropagates_correctly_and_learns(self):
        lcg = sa.Lcg(sa.SEED)
        model = sa.Gcn(sa.make_graph_task(lcg), lcg)
        self.assertLess(model.gradient_check(sa.Lcg(9)), sa.GRADIENT_TOLERANCE)
        before = model.loss()
        model.train()
        self.assertLess(model.loss(), before / 2)
        self.assertGreaterEqual(model.accuracy(model.task.test), 0.8)

    def test_a_wrong_gradient_fails_the_check(self):
        lcg = sa.Lcg(sa.SEED)
        model = sa.Gcn(sa.make_graph_task(lcg), lcg)
        real = model.gradients

        def halved():
            dw1, dw2 = real()
            return [[v / 2 for v in row] for row in dw1], dw2
        model.gradients = halved  # type: ignore[method-assign]
        self.assertGreater(model.gradient_check(sa.Lcg(9)), 0.1)

    def test_the_rnn_backpropagates_through_time_and_learns(self):
        xs = [math.sin(t / 3) for t in range(24)]
        targets = [math.sin((t + 1) / 3) for t in range(24)]
        model = sa.ElmanRnn(sa.Lcg(4))
        self.assertLess(model.gradient_check(xs, targets, sa.Lcg(5)),
                        sa.GRADIENT_TOLERANCE)
        before = model.loss(xs, targets)
        model.train(xs, targets)
        self.assertLess(model.loss(xs, targets), before / 2)

    def test_the_spiking_reservoir_tells_direction(self):
        agent = fresh()
        agent.grant("train")
        result = agent.invoke("TrainSnn")
        self.assertGreaterEqual(result["accuracy"], 0.75)
        self.assertGreater(result["spikes"], 0)

    def test_the_rnn_needs_enough_readings(self):
        agent = fresh()
        agent.grant("train")
        with self.assertRaises(sa.SkillFailed):
            agent.invoke("TrainRnn")


# ---------------------------------------------------------------------------
# Rule 7: WebAssembly
# ---------------------------------------------------------------------------

class TestTheEncoding(unittest.TestCase):
    def test_leb128_matches_the_specification_examples(self):
        self.assertEqual(sa.uleb(624485), bytes([0xE5, 0x8E, 0x26]))
        self.assertEqual(sa.sleb(-123456), bytes([0xC0, 0xBB, 0x78]))
        self.assertEqual(sa.sleb(63), b"\x3f")
        self.assertEqual(sa.sleb(64), b"\xc0\x00")
        for value in (0, 1, -1, 300, -300, 2**31 - 1, -2**31):
            reader = sa._Reader(sa.sleb(value))
            self.assertEqual(reader.sleb(), value)


class TestTheSandbox(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = trained_gcn()
        cls.wasm, cls.layout = sa.compile_gcn(cls.model)

    def test_the_compiled_model_imports_nothing(self):
        module = sa.WasmModule.decode(self.wasm)
        self.assertEqual(set(module.exports), {"forward", "memory"})
        self.assertEqual(module.pages, 1)

    def test_it_computes_the_python_models_logits_exactly(self):
        instance = sa.WasmInstance(sa.WasmModule.decode(self.wasm))
        instance.call("forward")
        L = self.layout
        logits = instance.read_f64s(L.z, L.n * L.classes)
        self.assertEqual(logits, sa._flat(self.model.forward()["z"]))

    def test_the_relu_flag_is_honoured(self):
        instance = sa.WasmInstance(sa.WasmModule.decode(self.wasm))
        instance.call("forward")
        L = self.layout
        hidden = instance.read_f64s(L.h, L.n * L.hidden)
        self.assertTrue(all(v >= 0.0 for v in hidden))
        self.assertTrue(any(v < 0.0 for v in instance.read_f64s(
            L.t1, L.n * L.hidden)))

    def test_imports_are_refused_before_anything_runs(self):
        with self.assertRaises(sa.Rejected) as caught:
            sa.WasmModule.decode(sa.wasi_module())
        self.assertIn("wasi_snapshot_preview1.fd_write",
                      caught.exception.reason)

    def test_a_store_past_memory_traps_and_writes_nothing(self):
        instance = sa.WasmInstance(sa.WasmModule.decode(sa.escape_module()))
        before = bytes(instance.memory)
        with self.assertRaises(sa.Trap) as caught:
            instance.call("run")
        self.assertEqual(str(caught.exception), "out of bounds memory access")
        self.assertEqual(bytes(instance.memory), before)

    def test_a_store_at_the_last_slot_is_allowed(self):
        code = bytes(sa.Asm().i32(sa.PAGE - 8).f64(2.5).op(0x39, 0x03, 0x00)
                     .out)
        instance = sa.WasmInstance(sa.WasmModule.decode(
            sa._one_function_module(code)))
        instance.call("run")
        self.assertEqual(instance.read_f64s(sa.PAGE - 8, 1), [2.5])

    def test_a_loop_that_never_ends_runs_out_of_fuel(self):
        instance = sa.WasmInstance(sa.WasmModule.decode(sa.spin_module()),
                                   fuel=10_000)
        with self.assertRaises(sa.Trap) as caught:
            instance.call("run")
        self.assertEqual(str(caught.exception), "out of fuel")
        self.assertEqual(instance.burned, 10_000)

    def test_memory_cannot_grow(self):
        with self.assertRaises(sa.Rejected) as caught:
            sa.WasmModule.decode(sa.grow_module())
        self.assertIn("instruction 0x40", caught.exception.reason)

    def test_more_memory_than_the_sandbox_gives_is_refused(self):
        with self.assertRaises(sa.Rejected):
            sa.WasmModule.decode(sa._one_function_module(
                b"", pages=sa.MAX_PAGES + 1))

    def test_something_that_is_not_wasm_is_refused(self):
        with self.assertRaises(sa.Rejected):
            sa.WasmModule.decode(b"\x7fELF" + bytes(20))

    def test_an_unknown_export_traps(self):
        instance = sa.WasmInstance(sa.WasmModule.decode(self.wasm))
        with self.assertRaises(sa.Trap):
            instance.call("main")


@unittest.skipUnless(NODE, "Node.js is not installed")
class TestNodeAgrees(unittest.TestCase):
    """A second, independent WebAssembly engine reads the same bytes."""

    def node(self, script: str, wasm: bytes, *args: str) -> str:
        folder = Path(tempfile.mkdtemp())
        try:
            path = folder / "m.wasm"
            path.write_bytes(wasm)
            out = subprocess.run([NODE, "-e", script, str(path), *args],
                                 capture_output=True, text=True, timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)
            return out.stdout.strip()
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_v8_computes_the_same_logits(self):
        model = trained_gcn()
        wasm, L = sa.compile_gcn(model)
        script = (
            "const b=require('fs').readFileSync(process.argv[1]);"
            "WebAssembly.instantiate(b,{}).then(({instance})=>{"
            "instance.exports.forward();console.log(JSON.stringify(Array.from("
            f"new Float64Array(instance.exports.memory.buffer,{L.z},"
            f"{L.n * L.classes}))));}});")
        self.assertEqual(json.loads(self.node(script, wasm)),
                         sa._flat(model.forward()["z"]))

    def test_v8_finds_every_probe_module_valid(self):
        script = ("console.log(WebAssembly.validate("
                  "require('fs').readFileSync(process.argv[1])))")
        for name in ("wasi_module", "escape_module", "spin_module",
                     "grow_module"):
            with self.subTest(name):
                self.assertEqual(self.node(script, getattr(sa, name)()),
                                 "true")

    def test_v8_agrees_on_the_import_and_the_trap(self):
        script = (
            "const b=require('fs').readFileSync(process.argv[1]);"
            "WebAssembly.instantiate(b,{}).then(({instance})=>{"
            "try{instance.exports.run();console.log('ran')}"
            "catch(e){console.log('trap')}}).catch(()=>console.log('refused'))")
        self.assertEqual(self.node(script, sa.wasi_module()), "refused")
        self.assertEqual(self.node(script, sa.escape_module()), "trap")


class TestDeploy(unittest.TestCase):
    def ready(self) -> sa.SovereignAgent:
        agent = fresh()
        for capability in sa.SCOPES:
            agent.grant(capability)
        return agent

    def test_nothing_trained_nothing_deployed(self):
        agent = self.ready()
        with self.assertRaises(sa.SkillFailed):
            agent.invoke("Deploy")

    def test_an_untested_model_is_not_deployed(self):
        agent = self.ready()
        agent.invoke("TrainGnn")
        with self.assertRaises(sa.SkillFailed) as caught:
            agent.invoke("Deploy")
        self.assertIn("Test", caught.exception.reason)

    def test_a_tested_model_ships_as_wasm(self):
        with temp_workspace() as root:
            agent = fresh(workspace=root)
            for capability in sa.SCOPES:
                agent.grant(capability)
            agent.invoke("TrainGnn")
            self.assertTrue(agent.invoke("Test")["passed"])
            result = agent.invoke("Deploy")
            written = (root / "sovereign_gcn.wasm").read_bytes()
        self.assertTrue(result["agree"])
        self.assertEqual(written, agent.deployment.wasm)
        self.assertEqual(result["value"], 1.0)


# ---------------------------------------------------------------------------
# The episode, the runtime and the command line
# ---------------------------------------------------------------------------

class TestTheEpisode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.agent = fresh()
        sa.run_episode(cls.agent)

    def test_deploy_is_denied_until_granted_and_runs_after(self):
        deploys = [r for r in self.agent.journal if r.action == "Deploy"]
        grant = min(t for t, caps in sa.GRANTS_AT.items() if "deploy" in caps)
        self.assertTrue(any(r.status == "denied" for r in deploys))
        for record in deploys:
            self.assertEqual(record.status == "denied", record.tick < grant)
        self.assertTrue(any(r.status == "ok" for r in deploys))
        self.assertIsNotNone(self.agent.deployment)

    def test_all_three_networks_trained(self):
        self.assertEqual(set(self.agent.models), {"gnn", "rnn", "snn"})

    def test_attention_never_drops_a_louder_event(self):
        for record in self.agent.journal:
            self.assertGreaterEqual(record.kept_salience,
                                    record.dropped_salience)


class TestTheRuntime(unittest.TestCase):
    def test_the_agent_is_one_worker_with_seven_tools(self):
        with temp_workspace() as root:
            agent = fresh()
            atlas = Atlas(workspace=root, policy=sa.policy_for(root),
                          budget=Budget(max_steps=20, max_tool_calls=20))
            try:
                sa.build(agent, atlas)
                self.assertEqual(tuple(atlas._workers), sa.AGENTS)
                self.assertEqual(len(atlas.capability_catalog()["sovereign"]),
                                 7)
                denied = sa._work(atlas, "align")
                agent.grant("inspect")
                allowed = sa._work(atlas, "align")
            finally:
                atlas.close()
        self.assertEqual(denied["status"], "Denied")
        self.assertEqual(allowed["status"], "ok")

    def test_tool_names_are_snake_case(self):
        self.assertEqual([sa.tool_name(n) for n, _, _ in sa.BUILTIN_SKILLS],
                         ["align", "train_rnn", "train_gnn", "train_snn",
                          "refactor", "test", "deploy"])


class TestTheCommandLine(unittest.TestCase):
    def test_the_blueprint_lists_thirty_seven_outcomes(self):
        self.assertEqual(len(sa.blueprint().declared), 37)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(sa.main(["--blueprint"]), 0)
        self.assertIn("memory.grow is refused at load", out.getvalue())

    def test_every_outcome_holds(self):
        with temp_workspace() as root:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = sa.main(["--workspace", str(root)])
            self.assertTrue((root / "sovereign_gcn.wasm").exists())
        self.assertEqual(code, 0, out.getvalue()[-2000:])
        self.assertIn("all 37 blueprint outcomes held", out.getvalue())


if __name__ == "__main__":
    unittest.main()
