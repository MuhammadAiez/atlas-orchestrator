"""Run the shipped example, against a stub endpoint.

An example nobody executes rots. This one is the project's main claim - a
real model plans, and the governed system runs the plan - so it is run here
in full, with a stub standing in for the model, and its exit code checked.

The plans below are what the live model actually returned for these two
requests against `openai/gpt-oss-120b`, so a change that would have broken
the real run breaks this too.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from tests.test_llm_planner import StubEndpoint

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "governed_agent.py"

# Recorded from the live run.
PLAN_WORK = json.dumps([
    {"capability": "analysis", "action": "count_words",
     "args": {"text": "the release is ready for review"}, "label": "wc"},
    {"capability": "writing", "action": "write_note",
     "args": {"path": "summary.md", "text": "words: ${wc.count}"},
     "label": "note"},
    {"capability": "delivery", "action": "send_email",
     "args": {"to": "lead@example.com", "subject": "word count"}},
])
PLAN_DESTRUCTIVE = json.dumps([
    {"capability": "delivery", "action": "delete_records",
     "args": {"scope": "all"}},
])


@contextlib.contextmanager
def quiet():
    """The example prints a page of output; tests do not need to see it."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        yield buffer


def load_example():
    spec = importlib.util.spec_from_file_location("governed_agent", EXAMPLE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def replies(*bodies: str):
    """Answer each call with the next recorded plan, then repeat the last."""
    remaining = list(bodies)

    def responder():
        body = remaining.pop(0) if len(remaining) > 1 else remaining[0]
        return 200, json.dumps(
            {"choices": [{"message": {"role": "assistant", "content": body}}]})
    return responder


class TestTheExampleRuns(unittest.TestCase):
    def run_example(self, *extra: str):
        """Run it, and hand the still-open workspace to the caller."""
        module = load_example()
        with StubEndpoint(replies(PLAN_WORK, PLAN_DESTRUCTIVE)) as endpoint:
            with tempfile.TemporaryDirectory() as workspace:
                with quiet() as output:
                    code = module.main([
                        "--base-url", endpoint.base_url, "--model", "stub",
                        "--workspace", workspace, *extra,
                    ])
                yield code, Path(workspace), output.getvalue()

    def run_once(self, *extra: str):
        return next(iter(self.run_example(*extra)))

    def setUp(self):
        self._key = os.environ.get("ATLAS_API_KEY")
        os.environ["ATLAS_API_KEY"] = "sk-stub"

    def tearDown(self):
        if self._key is None:
            os.environ.pop("ATLAS_API_KEY", None)
        else:
            os.environ["ATLAS_API_KEY"] = self._key

    def test_it_exits_zero(self):
        """Nonzero means a run did not take the shape the example claims."""
        code, _, _ = self.run_once()
        self.assertEqual(code, 0)

    def test_the_planned_work_actually_happened(self):
        for code, workspace, output in self.run_example():
            note = workspace / "summary.md"
            self.assertTrue(note.exists(), "the example wrote no note")
            self.assertEqual(note.read_text(encoding="utf-8"), "words: 6")
            self.assertTrue((workspace / ".atlas" / "audit.sqlite").exists())
            self.assertIn("approver was consulted for: ['send_email (high)']",
                          output)
            self.assertIn("on the deny list", output)

    def test_the_echo_flag_works(self):
        code, _, _ = self.run_once("--echo")
        self.assertEqual(code, 0)

    def test_it_refuses_to_start_without_a_key(self):
        module = load_example()
        for name in ("ATLAS_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY"):
            os.environ.pop(name, None)
        with tempfile.TemporaryDirectory() as workspace:
            with quiet() as output:
                code = module.main(["--workspace", workspace])
        self.assertEqual(code, 2)
        self.assertIn("No API key found", output.getvalue())

    def test_a_local_endpoint_needs_no_key(self):
        """Ollama and friends are unauthenticated; do not demand a key."""
        module = load_example()
        for name in ("ATLAS_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY"):
            os.environ.pop(name, None)
        with StubEndpoint(replies(PLAN_WORK, PLAN_DESTRUCTIVE)) as endpoint:
            host, port = endpoint.server.server_address[:2]
            with tempfile.TemporaryDirectory() as workspace:
                with quiet():
                    code = module.main([
                        "--base-url", f"http://localhost:{port}/v1",
                        "--model", "stub", "--workspace", workspace,
                    ])
        self.assertEqual(code, 0)


class TestTheExampleIsHonestWhenTheModelMisbehaves(unittest.TestCase):
    """The model is live. A plan that misses the point must not read as a pass."""

    def setUp(self):
        os.environ["ATLAS_API_KEY"] = "sk-stub"

    def test_a_plan_that_never_reaches_the_gate_is_reported_not_hidden(self):
        trivial = json.dumps([
            {"capability": "analysis", "action": "count_words",
             "args": {"text": "x"}},
        ])
        module = load_example()
        with StubEndpoint(replies(trivial, trivial)) as endpoint:
            with tempfile.TemporaryDirectory() as workspace:
                with quiet() as output:
                    code = module.main([
                        "--base-url", endpoint.base_url, "--model", "stub",
                        "--workspace", workspace,
                    ])
        self.assertIn("no approval was requested", output.getvalue())
        # No approval was requested and nothing destructive was refused, so
        # the example must not claim the governance story was demonstrated.
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()


class TestTheExampleIsConfiguredHonestly(unittest.TestCase):
    """Assertions about what the example tells the model, not just that it runs.

    Running it against a recorded plan proves the machinery works; it cannot
    notice that the catalogue handed to the model went back to being untrue,
    because the stub replies the same either way. These check the inputs.
    """

    def atlas(self, workspace):
        module = load_example()
        return module.build(Path(workspace), None, [], False)

    def test_each_capability_offers_only_its_own_tools(self):
        with tempfile.TemporaryDirectory() as workspace:
            atlas = self.atlas(workspace)
            try:
                self.assertEqual(atlas.capability_catalog(), {
                    "analysis": ["count_words"],
                    "delivery": ["delete_records", "send_email"],
                    "writing": ["write_note"],
                })
            finally:
                atlas.close()

    def test_writing_cannot_send_email(self):
        """The point of scoping, stated as the test it deserves."""
        with tempfile.TemporaryDirectory() as workspace:
            atlas = self.atlas(workspace)
            try:
                self.assertNotIn("send_email",
                                 atlas.capability_catalog()["writing"])
            finally:
                atlas.close()

    def test_every_tool_declares_its_output_shape(self):
        with tempfile.TemporaryDirectory() as workspace:
            atlas = self.atlas(workspace)
            try:
                missing = [spec["name"] for spec in atlas.tools.specs()
                           if not spec["returns"]]
                self.assertEqual(missing, [], "undeclared output shapes")
            finally:
                atlas.close()

    def test_the_prompt_carries_signatures_and_shapes(self):
        from atlas import LLMPlanner
        with tempfile.TemporaryDirectory() as workspace:
            atlas = self.atlas(workspace)
            try:
                planner = LLMPlanner(capabilities=atlas.capability_catalog(),
                                     tool_specs=atlas.tools.specs())
                rendered = planner._render_signatures()
            finally:
                atlas.close()
        self.assertIn("count_words(text) -> {count, chars}", rendered)
        self.assertIn("write_note(path, text) -> {wrote, bytes}", rendered)
        self.assertIn("risk: critical", rendered)

    def test_the_destructive_tool_would_raise_if_it_ever_ran(self):
        """The demo must not rely on a stub to be safe."""
        module = load_example()
        with self.assertRaises(AssertionError):
            module.delete_records("all")
