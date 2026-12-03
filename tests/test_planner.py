"""Tests for planners and the verify helpers."""
import unittest

from atlas.errors import PlanError
from atlas.model import Step
from atlas.planner import (
    CallablePlanner,
    StaticPlanner,
    coerce_steps,
    parse_plan_text,
)
from atlas.verify import Verifier, has_keys, min_length, not_empty


class TestPlanner(unittest.TestCase):
    def test_static(self):
        steps = [Step("c", "a", {"x": 1})]
        self.assertEqual(StaticPlanner(steps).plan("req", {}), steps)

    def test_callable_accepts_dicts(self):
        planner = CallablePlanner(
            lambda req, ctx: [{"capability": "c", "action": "a", "args": {"k": 1}}])
        steps = planner.plan("req", {})
        self.assertEqual(steps[0].capability, "c")
        self.assertEqual(steps[0].args, {"k": 1})

    def test_parse_plan_text_plain(self):
        raw = '[{"capability": "c", "action": "a", "args": {}}]'
        self.assertEqual(parse_plan_text(raw)[0]["action"], "a")

    def test_parse_plan_text_fenced(self):
        raw = 'Here you go:\n```json\n[{"capability": "c", "action": "b"}]\n```\n'
        self.assertEqual(parse_plan_text(raw)[0]["action"], "b")

    def test_parse_plan_text_garbage(self):
        with self.assertRaises(PlanError):
            parse_plan_text("no json here")

    def test_coerce_rejects_missing_action(self):
        with self.assertRaises(PlanError):
            coerce_steps([{"capability": "c"}])

    def test_coerce_rejects_non_list(self):
        with self.assertRaises(PlanError):
            coerce_steps({"capability": "c", "action": "a"})

    def test_coerce_empty(self):
        self.assertEqual(coerce_steps([]), [])


class TestVerify(unittest.TestCase):
    def test_not_empty(self):
        step = Step("c", "a")
        self.assertTrue(not_empty(step, "x")[0])
        self.assertFalse(not_empty(step, "")[0])
        self.assertFalse(not_empty(step, None)[0])

    def test_has_keys(self):
        rule = has_keys("a", "b")
        step = Step("c", "a")
        self.assertTrue(rule(step, {"a": 1, "b": 2})[0])
        ok, reason = rule(step, {"a": 1})
        self.assertFalse(ok)
        self.assertIn("b", reason)

    def test_min_length(self):
        rule = min_length(3)
        step = Step("c", "a")
        self.assertTrue(rule(step, [1, 2, 3])[0])
        self.assertFalse(rule(step, [1])[0])

    def test_verifier_combines_rules(self):
        v = Verifier([not_empty, has_keys("value")])
        step = Step("c", "a")
        ok, _ = v.verify(step, {"value": 1})
        self.assertTrue(ok)
        ok, reason = v.verify(step, {})
        self.assertFalse(ok)
        self.assertTrue(reason)


if __name__ == "__main__":
    unittest.main()
