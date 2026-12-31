"""The shipped catalogue of 40 agent systems.

Two things are easy to get wrong here and both would be dishonest rather
than merely broken.

The first is overclaiming. The catalogue records designs that were never
executed; 57 of its 240 agents have tools named at all. If the API lets that
read as 240 working agents, the package is lying about what it contains.

The second is the scaffolder. Generating code that *looks* like a running
system - stubs that return None, governance rules as satisfied-looking
config - would produce something that appears to work and governs nothing.
Every stub must refuse, and the rules must arrive as text that is plainly
unenforced.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import atlas
from atlas import catalog
from atlas.errors import UnknownSystem

PACKAGE_ROOT = Path(atlas.__file__).resolve().parent.parent


def child_env() -> dict:
    """A subprocess that can import the same ``atlas`` this test imported.

    Python puts the *script's* directory on sys.path, not the caller's, so a
    scaffold written to a temp directory cannot find the package on its own.
    Deriving the path from ``atlas.__file__`` works from the repo, from an
    unpacked sdist and from an installed wheel alike.
    """
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (str(PACKAGE_ROOT) + os.pathsep + existing
                         if existing else str(PACKAGE_ROOT))
    return env


class TestTheSnapshot(unittest.TestCase):
    def test_it_holds_the_whole_catalogue(self):
        totals = catalog.totals()
        self.assertEqual(totals["systems"], 40)
        self.assertEqual(totals["agents"], 240)
        self.assertEqual(len(catalog.systems()), 40)

    def test_the_agent_count_is_the_sum_of_the_systems(self):
        self.assertEqual(
            catalog.totals()["agents"],
            sum(len(system.agents) for system in catalog.systems()))

    def test_it_records_where_it_came_from(self):
        source = catalog.source()
        self.assertEqual(source["repository"], "MuhammadAiez/agent-atlas")
        self.assertRegex(source["commit"], r"^[0-9a-f]{40}$")

    def test_every_system_has_a_slug_name_and_category(self):
        for system in catalog.systems():
            with self.subTest(system.slug):
                self.assertTrue(system.slug and system.name and system.category)
                self.assertIn(system.maturity,
                              {"concept", "partial", "specified"})

    def test_slugs_are_unique_and_ordered(self):
        slugs = catalog.slugs()
        self.assertEqual(len(slugs), len(set(slugs)))
        self.assertEqual(list(slugs), sorted(slugs))

    def test_the_data_file_ships_inside_the_package(self):
        """Not alongside it - a wheel that omits this imports and then fails."""
        self.assertTrue(catalog.DATA.is_file())
        self.assertEqual(catalog.DATA.parent.parent.name, "atlas")


class TestItDoesNotOverclaim(unittest.TestCase):
    """The catalogue is designs. The API has to keep saying so."""

    def test_twenty_five_systems_are_implemented(self):
        """A hard count, so growth is a deliberate edit rather than a drift."""
        implemented = catalog.implemented()
        self.assertEqual(len(implemented), 25)
        self.assertEqual(
            [system.slug for system in implemented],
            ["aegis",
             "agent-engineering-concepts",
             "agentgate",
             "ai-care-companion",
             "aurgus-control-plane",
             "c-finance-ai-skills",
             "digital-housing-enterprise-agent-system",
             "dockerized-rag-records-agent",
             "fde-reflex-arc-infrastructure",
             "financial-system-stack-agi",
             "hub-of-agents-data-integrity-layer",
             "multi-agent-financial-trading-system",
             "nexus-personal-automation-system",
             "nexus-play-entertainment-graph",
             "omni-agent-harness",
             "personal-memory-exocortex-protocol",
             "phone-orchestra-under-laptop-command",
             "project-nexus",
             "real-time-agent-source-allocation-pipeline",
             "reddit-remote-skills",
             "scalable-economy-ai-agent",
             "sovereign-agent",
             "spim-agent-hub",
             "urdu-language-algorithms-multi-agent-platform",
             "urdu-learning-multi-agent-platform"])
        for system in implemented:
            self.assertTrue(system.implementation.startswith("https://"))

    def test_the_implemented_set_matches_the_runnable_registry(self):
        """Two sources of truth for the same fact; they must not diverge."""
        from atlas import systems
        self.assertEqual(sorted(s.slug for s in catalog.implemented()),
                         sorted(systems.slugs()))

    def test_the_other_fifteen_say_they_are_not(self):
        unbuilt = [s for s in catalog.systems() if not s.is_implemented]
        self.assertEqual(len(unbuilt), 15)
        for system in unbuilt:
            self.assertIsNone(system.implementation)

    def test_most_agents_have_no_tools_named(self):
        """183 of 240. An API that hid this would be selling a fiction."""
        totals = catalog.totals()
        self.assertEqual(totals["agents_with_tools_specified"], 57)
        self.assertLess(totals["agents_with_tools_specified"],
                        totals["agents"] / 2)

    def test_tools_specified_tracks_the_tools_themselves(self):
        for system in catalog.systems():
            for agent in system.agents:
                with self.subTest(f"{system.slug}/{agent.name}"):
                    self.assertEqual(agent.tools_specified, bool(agent.tools))
                    if not agent.tools:
                        self.assertEqual(agent.tools_text, "")

    def test_a_system_with_no_named_tools_reports_none(self):
        bare = next(s for s in catalog.systems() if s.tools_specified == 0)
        self.assertEqual(bare.tools(), ())

    def test_system_tools_are_distinct_and_in_order(self):
        system = catalog.get("hub-of-agents-data-integrity-layer")
        tools = system.tools()
        self.assertEqual(len(tools), len(set(tools)))
        self.assertIn("libgit2", tools)


class TestLookup(unittest.TestCase):
    def test_get_returns_the_system(self):
        system = catalog.get("agentcommerce")
        self.assertEqual(system.name, "AgentCommerce")
        self.assertEqual(system.category, "commerce")

    def test_an_unknown_slug_raises_and_suggests(self):
        with self.assertRaises(UnknownSystem) as caught:
            catalog.get("hub")
        self.assertIn("hub-of-agents-data-integrity-layer", str(caught.exception))
        self.assertEqual(caught.exception.slug, "hub")

    def test_a_slug_with_no_near_miss_still_raises_cleanly(self):
        with self.assertRaises(UnknownSystem) as caught:
            catalog.get("zzzz-not-a-system")
        self.assertEqual(caught.exception.close, ())
        self.assertIn("zzzz-not-a-system", str(caught.exception))

    def test_find_filters_compose(self):
        orchestration = catalog.find(category="orchestration")
        self.assertTrue(orchestration)
        both = catalog.find(category="orchestration", with_tools=True)
        self.assertTrue(set(both) <= set(orchestration))
        for system in both:
            self.assertGreater(system.tools_specified, 0)

    def test_find_matches_text_case_insensitively(self):
        self.assertTrue(catalog.find("HUB"))
        self.assertEqual(catalog.find("HUB"), catalog.find("hub"))

    def test_find_with_no_arguments_is_everything(self):
        self.assertEqual(catalog.find(), catalog.systems())

    def test_categories_counts_add_up(self):
        self.assertEqual(sum(catalog.categories().values()), 40)


class TestTheSnapshotIsImmutable(unittest.TestCase):
    """It is cached and shared; a caller must not be able to edit it."""

    def test_systems_are_frozen(self):
        system = catalog.get("agentcommerce")
        with self.assertRaises(Exception):
            system.name = "something else"

    def test_collections_are_tuples_not_lists(self):
        system = catalog.get("hub-of-agents-data-integrity-layer")
        self.assertIsInstance(system.agents, tuple)
        self.assertIsInstance(system.governance, tuple)
        self.assertIsInstance(system.sources, tuple)
        self.assertIsInstance(system.agents[0].tools, tuple)

    def test_source_returns_a_copy(self):
        catalog.source()["commit"] = "tampered"
        self.assertNotEqual(catalog.source()["commit"], "tampered")


class TestTheScaffoldRefuses(unittest.TestCase):
    """The load-bearing property: generated code must not pretend to work."""

    def test_every_stub_raises_not_implemented(self):
        system = catalog.get("hub-of-agents-data-integrity-layer")
        source = system.scaffold()
        self.assertEqual(source.count("raise NotImplementedError"),
                         len(system.tools()))
        self.assertNotIn("    pass", source)

    def test_the_stubs_actually_raise_when_called(self):
        """Compiling is not enough - run one."""
        system = catalog.get("hub-of-agents-data-integrity-layer")
        namespace: dict = {}
        exec(compile(system.scaffold(), "<scaffold>", "exec"), namespace)
        with self.assertRaises(NotImplementedError):
            namespace["libgit2"]()

    def test_governance_arrives_verbatim_and_unenforced(self):
        system = catalog.get("hub-of-agents-data-integrity-layer")
        source = system.scaffold()
        self.assertIn("Unenforced", source)
        for rule in system.governance:
            self.assertIn(rule, source)

    def test_a_system_with_no_tools_gets_no_stubs(self):
        bare = next(s for s in catalog.systems() if s.tools_specified == 0)
        source = bare.scaffold()
        self.assertNotIn("raise NotImplementedError", source)
        self.assertIn("named no tools", source)

    def test_a_tool_is_scoped_to_the_agents_that_named_it(self):
        system = catalog.get("hub-of-agents-data-integrity-layer")
        source = system.scaffold()
        # libgit2 belongs to the Git Hub alone; it must not be reachable
        # from every capability in the system.
        line = next(l for l in source.splitlines() if "'libgit2', libgit2" in l)
        following = source.splitlines()[source.splitlines().index(line) + 1]
        self.assertIn("capabilities='git_hub'", following)

    def test_it_names_the_commit_it_was_generated_from(self):
        source = catalog.get("agentcommerce").scaffold()
        self.assertIn(catalog.source()["commit"][:8], source)


class TestEveryScaffoldRuns(unittest.TestCase):
    """All 40, in a subprocess, end to end. Compiling proves less than running."""

    def test_all_forty_build_an_atlas(self):
        failures = []
        with tempfile.TemporaryDirectory() as tmp:
            for system in catalog.systems():
                workspace = Path(tmp) / system.slug
                path = Path(tmp) / f"{system.slug.replace('-', '_')}.py"
                path.write_text(system.scaffold(workspace=str(workspace)),
                                encoding="utf-8")
                done = subprocess.run(
                    [sys.executable, str(path)], capture_output=True, text=True,
                    env=child_env())
                if done.returncode != 0:
                    failures.append((system.slug, done.stderr.strip()[-300:]))
        self.assertEqual(failures, [], f"{len(failures)} scaffolds failed")


class TestTheDataFileIsWellFormed(unittest.TestCase):
    def test_it_is_json_with_the_expected_schema(self):
        payload = json.loads(catalog.DATA.read_text(encoding="utf-8"))
        self.assertEqual(payload["schema"], 1)
        self.assertEqual(len(payload["systems"]), 40)
        for raw in payload["systems"]:
            self.assertEqual(
                set(raw),
                {"slug", "name", "summary", "category", "maturity",
                 "confidence", "agents", "architecture", "governance",
                 "sources", "implementation"})

    def test_every_system_cites_at_least_one_conversation(self):
        for system in catalog.systems():
            with self.subTest(system.slug):
                self.assertTrue(system.sources)
                for entry in system.sources:
                    self.assertRegex(entry.date, r"^\d{4}-\d{2}-\d{2}$")


if __name__ == "__main__":
    unittest.main()
