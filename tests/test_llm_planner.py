"""Tests for the LLM planner, over a real HTTP server on loopback.

``LLMPlanner`` shipped with no test, no example, and no place in the demo: the
one component that talks to a model had never been run. These tests exercise
the actual HTTP path - headers, request body, status handling, response parsing
- against a stub that speaks the OpenAI chat-completions shape, so they need no
network, no API key and no vendor.

The replies are recorded from the shapes a model really produces: bare JSON, a
fenced block, JSON buried in prose, a refusal with no JSON at all, and a plan
that invents an action nobody registered.
"""
from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from atlas import Atlas, LLMPlanner, Step
from atlas.planner import USER_AGENT
from atlas.errors import PlanError
from atlas.model import Decision, Risk
from tests.helpers import temp_workspace

# Replies as models actually emit them.
REPLY_BARE = '[{"capability":"analysis","action":"count_words",' \
             '"args":{"text":"hello there"},"label":"counts"}]'
REPLY_FENCED = '```json\n[{"capability":"analysis","action":"count_words",' \
               '"args":{"text":"x"}}]\n```'
REPLY_PROSE = ('Sure! Here is the plan:\n'
               '[{"capability":"analysis","action":"count_words","args":{"text":"x"}}]\n'
               'Hope that helps.')
REPLY_REFUSAL = "I'm sorry, I can't help with that."
REPLY_INVENTED = '[{"capability":"nonexistent","action":"rm_rf","args":{"path":"/"}}]'
REPLY_WRONG_ACTION = '[{"capability":"analysis","action":"delete_everything","args":{}}]'

CATALOG = {"analysis": ["count_words"], "writing": ["write_note"]}


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 - http.server's interface
        length = int(self.headers.get("Content-Length", 0))
        self.server.last_request = json.loads(self.rfile.read(length))
        self.server.last_headers = dict(self.headers)
        self.server.last_path = self.path

        status, body = self.server.responder()
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):  # silence the test run
        pass


class StubEndpoint:
    """An OpenAI-compatible endpoint on loopback, for one test."""

    def __init__(self, responder):
        self.server = HTTPServer(("127.0.0.1", 0), _Handler)
        self.server.responder = responder
        self.server.last_request = None
        self.server.last_headers = {}
        self.server.last_path = ""
        # poll_interval drives how long shutdown() blocks; the 0.5s
        # default made these tests dominate the suite runtime.
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc_info):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    @property
    def base_url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}/v1"

    @property
    def request(self):
        return self.server.last_request


def ok(content: str):
    return lambda: (200, json.dumps(
        {"choices": [{"message": {"role": "assistant", "content": content}}]}))


def status(code: int, body: str):
    return lambda: (code, body)


class TestLLMPlannerOverHTTP(unittest.TestCase):
    def plan_with(self, responder, request="count the words", **kwargs):
        with StubEndpoint(responder) as endpoint:
            planner = LLMPlanner(
                base_url=endpoint.base_url, model="test-model",
                api_key="sk-test", capabilities=CATALOG, **kwargs)
            try:
                return planner.plan(request, {}), endpoint
            finally:
                self.endpoint = endpoint

    def test_parses_a_bare_json_array(self):
        steps, _ = self.plan_with(ok(REPLY_BARE))
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0].capability, "analysis")
        self.assertEqual(steps[0].action, "count_words")
        self.assertEqual(steps[0].args, {"text": "hello there"})
        self.assertEqual(steps[0].label, "counts")

    def test_parses_a_fenced_block(self):
        steps, _ = self.plan_with(ok(REPLY_FENCED))
        self.assertEqual([(s.capability, s.action) for s in steps],
                         [("analysis", "count_words")])

    def test_parses_json_buried_in_prose(self):
        steps, _ = self.plan_with(ok(REPLY_PROSE))
        self.assertEqual(len(steps), 1)

    def test_sends_a_well_formed_request(self):
        _, endpoint = self.plan_with(ok(REPLY_BARE))
        body = endpoint.request
        self.assertEqual(endpoint.server.last_path, "/v1/chat/completions")
        self.assertEqual(body["model"], "test-model")
        self.assertEqual(body["temperature"], 0)
        self.assertEqual(len(body["messages"]), 2)
        self.assertEqual(body["messages"][0]["role"], "system")
        self.assertEqual(
            endpoint.server.last_headers.get("Authorization"), "Bearer sk-test")
        self.assertEqual(
            endpoint.server.last_headers.get("Content-Type"), "application/json")

    def test_the_catalogue_reaches_the_model(self):
        _, endpoint = self.plan_with(ok(REPLY_BARE))
        prompt = endpoint.request["messages"][1]["content"]
        self.assertIn("analysis", prompt)
        self.assertIn("count_words", prompt)
        self.assertIn("count the words", prompt)

    def test_no_api_key_sends_no_authorization_header(self):
        with StubEndpoint(ok(REPLY_BARE)) as endpoint:
            LLMPlanner(base_url=endpoint.base_url, api_key=None,
                       capabilities=CATALOG).plan("go", {})
            self.assertNotIn("Authorization", endpoint.server.last_headers)

    def test_it_identifies_itself(self):
        """Not cosmetic: the default ``Python-urllib/3.x`` is refused.

        Groq's Cloudflare front end answered a planning call with
        403 "error code: 1010" - a browser-signature block, not an auth
        failure - so the planner could not reach an endpoint this project
        claims to support. The header has to go out, and must not leak
        anything about the user.
        """
        _, endpoint = self.plan_with(ok(REPLY_BARE))
        sent = endpoint.server.last_headers.get("User-Agent")
        self.assertEqual(sent, USER_AGENT)
        self.assertNotIn("urllib", sent)
        self.assertIn("atlas", sent.lower())
        self.assertEqual(
            endpoint.server.last_headers.get("Accept"), "application/json")

    def test_a_caller_may_override_the_user_agent(self):
        _, endpoint = self.plan_with(ok(REPLY_BARE), user_agent="my-app/2.0")
        self.assertEqual(
            endpoint.server.last_headers.get("User-Agent"), "my-app/2.0")

    def test_signatures_reach_the_model(self):
        """A plan is only runnable if the argument names are right.

        A live model, given the action list but no signatures, called
        ``write_note(filename=..., content=...)`` against a tool taking
        ``path`` and ``text``. The step died on a ``TypeError``. Sending the
        signatures is what fixed it, so the prompt must carry them.
        """
        specs = [{"name": "write_note", "signature": "write_note(path, text)",
                  "accepts": ["path", "text"], "description": "Write a note",
                  "risk": "medium", "needs_approval": False}]
        _, endpoint = self.plan_with(ok(REPLY_BARE), tool_specs=specs)
        prompt = endpoint.request["messages"][1]["content"]
        self.assertIn("write_note(path, text)", prompt)
        self.assertIn("Write a note", prompt)
        self.assertIn("risk: medium", prompt)

    def test_approval_and_low_risk_are_reported_honestly(self):
        specs = [
            {"name": "ping", "signature": "ping()", "risk": "low",
             "needs_approval": False, "description": ""},
            {"name": "wire", "signature": "wire(amount)", "risk": "high",
             "needs_approval": True, "description": "Move money"},
        ]
        _, endpoint = self.plan_with(ok(REPLY_BARE), tool_specs=specs)
        prompt = endpoint.request["messages"][1]["content"]
        self.assertIn("- ping()", prompt)
        self.assertNotIn("risk: low", prompt)   # noise, and the default
        self.assertIn("needs human approval", prompt)

    def test_output_shapes_reach_the_model(self):
        """Argument names are half of a runnable plan; the shape is the rest."""
        specs = [{"name": "count_words", "signature": "count_words(text)",
                  "full_signature": "count_words(text) -> {count, chars}",
                  "returns": "{count, chars}", "description": "Count words",
                  "risk": "low", "needs_approval": False}]
        _, endpoint = self.plan_with(ok(REPLY_BARE), tool_specs=specs)
        prompt = endpoint.request["messages"][1]["content"]
        self.assertIn("count_words(text) -> {count, chars}", prompt)
        self.assertIn("${label.a}", prompt)

    def test_a_tool_with_no_declared_shape_still_shows_its_arguments(self):
        specs = [{"name": "ping", "signature": "ping()",
                  "full_signature": "ping()", "returns": None,
                  "description": "", "risk": "low", "needs_approval": False}]
        _, endpoint = self.plan_with(ok(REPLY_BARE), tool_specs=specs)
        self.assertIn("- ping()", endpoint.request["messages"][1]["content"])

    def test_the_rules_name_the_reference_syntax(self):
        """The same live run also wrote ``{{count}}``, which never resolves."""
        _, endpoint = self.plan_with(ok(REPLY_BARE))
        system = endpoint.request["messages"][0]["content"]
        self.assertIn("${label}", system)
        self.assertIn("${label.key}", system)
        self.assertIn("{{label}}", system)       # named as what does not work
        self.assertIn("argument names", system)

    def test_context_values_are_offered_as_references(self):
        with StubEndpoint(ok(REPLY_BARE)) as endpoint:
            LLMPlanner(base_url=endpoint.base_url, capabilities=CATALOG).plan(
                "go", {"today": "2026-12-04", "owner": "ops"})
            prompt = endpoint.server.last_headers and \
                endpoint.request["messages"][1]["content"]
        self.assertIn("${name}", prompt)
        self.assertIn("owner", prompt)
        self.assertIn("today", prompt)

    def test_no_tool_specs_means_no_signature_section(self):
        _, endpoint = self.plan_with(ok(REPLY_BARE))
        prompt = endpoint.request["messages"][1]["content"]
        self.assertNotIn("Action signatures", prompt)

    def test_a_reply_with_no_json_is_refused(self):
        with self.assertRaises(PlanError) as caught:
            self.plan_with(ok(REPLY_REFUSAL))
        self.assertIn("no JSON array", str(caught.exception))

    def test_an_invented_capability_is_refused_by_name(self):
        """The reply is untrusted input; it is checked against the catalogue."""
        with self.assertRaises(PlanError) as caught:
            self.plan_with(ok(REPLY_INVENTED))
        message = str(caught.exception)
        self.assertIn("outside the catalogue", message)
        self.assertIn("nonexistent", message)

    def test_an_invented_action_on_a_real_capability_is_refused(self):
        with self.assertRaises(PlanError) as caught:
            self.plan_with(ok(REPLY_WRONG_ACTION))
        message = str(caught.exception)
        self.assertIn("delete_everything", message)
        self.assertIn("does not provide", message)

    def test_no_catalogue_means_no_catalogue_check(self):
        """With nothing to check against, inventing a restriction is worse."""
        with StubEndpoint(ok(REPLY_INVENTED)) as endpoint:
            steps = LLMPlanner(base_url=endpoint.base_url).plan("go", {})
        self.assertEqual(steps[0].capability, "nonexistent")

    def test_http_error_carries_the_vendor_message(self):
        """HTTPError subclasses URLError, so this was once a bare '401'."""
        body = '{"error":{"message":"Incorrect API key provided","type":"x"}}'
        with self.assertRaises(PlanError) as caught:
            self.plan_with(status(401, body))
        message = str(caught.exception)
        self.assertIn("401", message)
        self.assertIn("Incorrect API key provided", message)

    def test_rate_limit_message_survives(self):
        body = '{"error":{"message":"Rate limit reached for test-model"}}'
        with self.assertRaises(PlanError) as caught:
            self.plan_with(status(429, body))
        self.assertIn("Rate limit reached", str(caught.exception))

    def test_unexpected_payload_shows_what_came_back(self):
        with self.assertRaises(PlanError) as caught:
            self.plan_with(lambda: (200, '{"nope": true}'))
        message = str(caught.exception)
        self.assertIn("unexpected planner response shape", message)
        self.assertIn("nope", message)

    def test_invalid_json_body_is_reported_as_such(self):
        with self.assertRaises(PlanError) as caught:
            self.plan_with(lambda: (200, "not json at all"))
        self.assertIn("invalid JSON", str(caught.exception))

    def test_an_unreachable_endpoint_fails_as_a_plan_error(self):
        planner = LLMPlanner(base_url="http://127.0.0.1:1/v1", timeout=2.0)
        with self.assertRaises(PlanError) as caught:
            planner.plan("go", {})
        self.assertIn("planner request failed", str(caught.exception))


class TestLLMPlannerInsideAtlas(unittest.TestCase):
    """The planner driving a real governed run."""

    def test_a_model_authored_plan_runs_and_is_audited(self):
        with temp_workspace() as tmp, StubEndpoint(ok(REPLY_BARE)) as endpoint:
            atlas = Atlas(workspace=tmp)
            atlas.tool("count_words", lambda text: {"count": len(text.split())})
            atlas.worker("analyst", capability="analysis")
            atlas.plan_with(LLMPlanner(
                base_url=endpoint.base_url, api_key="sk-test",
                capabilities=atlas.capability_catalog()))

            result = atlas.run("count the words")
            self.assertTrue(result.ok, result.halted_reason)
            self.assertEqual(result.outputs, [{"count": 2}])
            actions = [row["action"] for row in atlas.audit.tail(10)]
            self.assertIn("count_words", actions)
            atlas.close()

    def test_a_refused_plan_is_written_down(self):
        """A model proposing an unregistered action must leave a trace.

        Regression: the plan was refused before any step existed, so nothing
        downstream could record it and the audit trail stayed empty - in the
        one library whose claim is that you can see what was attempted.
        """
        with temp_workspace() as tmp, StubEndpoint(ok(REPLY_INVENTED)) as endpoint:
            atlas = Atlas(workspace=tmp)
            atlas.tool("count_words", lambda text: {"count": len(text.split())})
            atlas.worker("analyst", capability="analysis")
            atlas.plan_with(LLMPlanner(
                base_url=endpoint.base_url, api_key="sk-test",
                capabilities=atlas.capability_catalog()))

            result = atlas.run("delete everything", halt_on_error=False)
            self.assertFalse(result.ok)
            self.assertIn("outside the catalogue", result.halted_reason)

            rows = atlas.audit.for_correlation(result.run_id)
            self.assertEqual(len(rows), 1, "the refusal must be in the trail")
            self.assertEqual(rows[0]["decision"], Decision.DENY.value)
            self.assertEqual(rows[0]["outcome"], "refused")
            self.assertEqual(rows[0]["risk"], Risk.UNKNOWN.value)
            self.assertIn("nonexistent", rows[0]["reason"])
            atlas.close()


class TestUnroutableStepIsAudited(unittest.TestCase):
    """A step no worker can serve, however the plan was written."""

    def test_unroutable_step_is_refused_and_recorded(self):
        with temp_workspace() as tmp:
            atlas = Atlas(workspace=tmp)
            atlas.tool("count_words", lambda text: {"count": len(text.split())})
            atlas.worker("analyst", capability="analysis")
            atlas.plan([Step("nonexistent", "rm_rf", {"path": "/"})])

            result = atlas.run("go", halt_on_error=False)
            self.assertFalse(result.ok)
            step = result.results[0]
            self.assertIn("no route for capability", step.error)
            self.assertTrue(step.correlation_id, "the refusal must be linkable")

            rows = atlas.audit.for_correlation(step.correlation_id)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["decision"], Decision.DENY.value)
            self.assertEqual(rows[0]["action"], "rm_rf")
            self.assertEqual(rows[0]["risk"], Risk.UNKNOWN.value)
            atlas.close()

    def test_undeclared_risk_fails_closed_against_any_ceiling(self):
        """An unregistered action has no declared risk, so it is not allowed."""
        from atlas.policy import Policy
        decision, reason = Policy(risk_ceiling=Risk.CRITICAL).evaluate(
            "mystery", Risk.UNKNOWN, {})
        self.assertIs(decision, Decision.DENY)
        self.assertIn("unknown", reason)


if __name__ == "__main__":
    unittest.main()


# Recorded verbatim from openai/gpt-oss-120b via Groq's OpenAI-compatible
# endpoint on 2026-12-04, for the request in TestRecordedLiveReply below. This
# is the artifact of actually running the planner against a model, kept so CI
# exercises the real reply shape - pretty-printed JSON, labels on some steps
# and not others - without a network call or an API key.
#
# It is also evidence: every step is routed to "analysis", including two
# actions registered against other capabilities. See the test.
RECORDED_LIVE_REPLY = '''[
  {
    "capability": "analysis",
    "action": "count_words",
    "args": {
      "text": "the meeting ran long today"
    },
    "label": "count"
  },
  {
    "capability": "analysis",
    "action": "write_note",
    "args": {
      "path": "summary.md",
      "text": "${count}"
    },
    "label": "note"
  },
  {
    "capability": "analysis",
    "action": "send_email",
    "args": {
      "to": "lead@example.com",
      "subject": "word count"
    }
  }
]'''

LIVE_REQUEST = ("Count the words in 'the meeting ran long today', write the "
                "count to summary.md, then email it to lead@example.com with "
                "subject 'word count'")


class TestRecordedLiveReply(unittest.TestCase):
    """Replay of a real model's reply, with no network.

    What this pins is the thing a hand-written stub cannot: that a live model,
    given this catalogue and these signatures, returns a plan Atlas can
    actually execute. Before the signatures were sent it did not - it called
    ``write_note(filename=..., content=...)`` and wrote ``{{count}}``.
    """

    CATALOG = {"analysis": ["count_words", "write_note", "send_email"],
               "writing": ["count_words", "write_note", "send_email"],
               "delivery": ["count_words", "write_note", "send_email"]}

    def plan(self):
        with StubEndpoint(ok(RECORDED_LIVE_REPLY)) as endpoint:
            planner = LLMPlanner(base_url=endpoint.base_url,
                                 capabilities=self.CATALOG)
            return planner.plan(LIVE_REQUEST, {})

    def test_the_real_reply_parses_into_three_steps(self):
        steps = self.plan()
        self.assertEqual([s.action for s in steps],
                         ["count_words", "write_note", "send_email"])

    def test_it_uses_the_tools_real_argument_names(self):
        """The regression this round existed to fix."""
        steps = self.plan()
        self.assertEqual(set(steps[1].args), {"path", "text"})
        self.assertEqual(set(steps[2].args), {"to", "subject"})

    def test_it_uses_the_reference_syntax_that_resolves(self):
        steps = self.plan()
        self.assertEqual(steps[0].label, "count")
        self.assertEqual(steps[1].args["text"], "${count}")

    def test_a_step_with_no_label_is_not_an_error(self):
        self.assertEqual(self.plan()[2].label, "")

    def test_the_recorded_plan_runs_end_to_end(self):
        with temp_workspace() as workspace:
            asked = []
            atlas = Atlas(workspace=workspace,
                          approver=lambda a, r, g: asked.append(a) or True)
            atlas.tool("count_words", lambda text: {"count": len(text.split())})
            atlas.tool("write_note", lambda path, text: {"wrote": path},
                       risk=Risk.MEDIUM)
            atlas.tool("send_email", lambda to, subject: {"queued": True},
                       risk=Risk.HIGH)
            atlas.worker("analyst", capability="analysis")
            try:
                atlas.plan(self.plan())
                result = atlas.run(LIVE_REQUEST, halt_on_error=False)
                self.assertTrue(result.ok, [r.error for r in result.results])
                self.assertEqual(result.results[0].output, {"count": 5})
                self.assertEqual(asked, ["send_email"])
            finally:
                atlas.close()

    def test_everything_was_routed_to_one_capability(self):
        """Not an assertion that this is desirable - a record that it happened.

        ``capability_catalog()`` advertises every registered tool under every
        capability, so the model was told truthfully that "analysis" could
        send email, and it believed us. The catalogue check cannot refuse a
        mis-route it was never told was one. Governance still held - the
        high-risk step went to the approver - but the worker separation the
        capabilities imply is not a boundary the planner is given.
        """
        self.assertEqual({s.capability for s in self.plan()}, {"analysis"})
