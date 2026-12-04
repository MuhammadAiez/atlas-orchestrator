"""Tests for tool introspection.

A planner can only use the right argument names if the registry can state
them. A live model, told that ``write_note`` existed but not what it took,
called it as ``write_note(filename=..., content=...)`` against a tool whose
parameters are ``path`` and ``text``; the step failed with a ``TypeError``
the model could never have predicted. These tests pin the introspection
that fixed it.
"""
from __future__ import annotations

import unittest
import unittest.mock

from atlas.model import Risk
from atlas.tools import Tool, ToolRegistry


def write_note(path, text):
    return {"wrote": path}


class TestParameterNames(unittest.TestCase):
    def test_read_off_a_plain_function(self):
        tool = Tool(name="write_note", fn=write_note)
        self.assertEqual(tool.parameters(), ["path", "text"])

    def test_read_off_a_lambda(self):
        tool = Tool(name="count", fn=lambda text: {"n": len(text)})
        self.assertEqual(tool.parameters(), ["text"])

    def test_keyword_only_parameters_are_included(self):
        tool = Tool(name="send", fn=lambda to, *, subject="": None)
        self.assertEqual(tool.parameters(), ["to", "subject"])

    def test_var_args_are_not_argument_names(self):
        tool = Tool(name="anything", fn=lambda *args, **kwargs: None)
        self.assertEqual(tool.parameters(), [])

    def test_a_tool_taking_nothing_has_no_parameters(self):
        tool = Tool(name="ping", fn=lambda: "pong")
        self.assertEqual(tool.parameters(), [])

    def test_a_builtin_without_introspection_degrades_to_empty(self):
        # Some builtins raise ValueError from inspect.signature. Whatever
        # this build of Python does, a tool must not explode on inspection.
        tool = Tool(name="len", fn=len)
        self.assertIsInstance(tool.parameters(), list)


class TestSchemaWins(unittest.TestCase):
    """An explicit schema is the author's declaration and outranks the code."""

    # These two deliberately declare names the callable does not have, so the
    # assertion fails if the schema is quietly ignored in favour of
    # introspection. A schema that merely agrees with the code proves nothing.
    def test_json_schema_properties_are_used(self):
        tool = Tool(
            name="write_note", fn=lambda **kw: None,
            schema={"type": "object",
                    "properties": {"path": {"type": "string"},
                                   "text": {"type": "string"}}})
        self.assertEqual(tool.parameters(), ["path", "text"])

    def test_a_flat_schema_is_read_as_the_argument_names(self):
        tool = Tool(name="write_note", fn=lambda **kw: None,
                    schema={"path": "str", "text": "str"})
        self.assertEqual(tool.parameters(), ["path", "text"])

    def test_the_schema_wins_when_it_disagrees_with_the_callable(self):
        tool = Tool(name="write_note", fn=write_note,
                    schema={"type": "object",
                            "properties": {"destination": {"type": "string"}}})
        self.assertEqual(tool.parameters(), ["destination"])

    def test_schema_keywords_are_not_mistaken_for_arguments(self):
        tool = Tool(name="write_note", fn=write_note,
                    schema={"$schema": "https://json-schema.org/draft/2020-12/schema",
                            "path": "str"})
        self.assertEqual(tool.parameters(), ["path"])

    def test_a_schema_that_declares_no_properties_falls_back_to_the_callable(self):
        tool = Tool(name="write_note", fn=write_note,
                    schema={"type": "object", "properties": {}})
        self.assertEqual(tool.parameters(), ["path", "text"])


class TestSignature(unittest.TestCase):
    def test_signature_reads_like_a_call(self):
        tool = Tool(name="write_note", fn=write_note)
        self.assertEqual(tool.signature(), "write_note(path, text)")

    def test_a_tool_taking_nothing_still_has_parentheses(self):
        tool = Tool(name="ping", fn=lambda: "pong")
        self.assertEqual(tool.signature(), "ping()")


class TestSpec(unittest.TestCase):
    def test_spec_carries_the_argument_names_and_signature(self):
        registry = ToolRegistry()
        registry.register("write_note", write_note, risk=Risk.MEDIUM,
                          description="Write a note", needs_approval=True)
        spec, = registry.specs()
        self.assertEqual(spec["accepts"], ["path", "text"])
        self.assertEqual(spec["signature"], "write_note(path, text)")
        self.assertEqual(spec["risk"], "medium")
        self.assertTrue(spec["needs_approval"])

    def test_specs_are_sorted_by_name(self):
        registry = ToolRegistry()
        registry.register("zebra", lambda: None)
        registry.register("alpha", lambda: None)
        self.assertEqual([s["name"] for s in registry.specs()],
                         ["alpha", "zebra"])



class TestCapabilityScoping(unittest.TestCase):
    """A capability can be a boundary, not only a routing label.

    Before this, ``capability_catalog()`` advertised every registered tool
    under every capability. A live model took that at its word and routed a
    `send_email` step to "analysis"; nothing refused it, because nothing had
    ever been told it was wrong. Governance still held - the high-risk step
    went to the approver - but the worker separation the capabilities imply
    was not a boundary at all.
    """

    def registry(self):
        registry = ToolRegistry()
        registry.register("count_words", lambda text: {"n": 1})
        registry.register("write_note", write_note, capabilities="writing")
        registry.register("send_email", lambda to, subject: None,
                          capabilities=["delivery", "ops"])
        return registry

    def test_an_unscoped_tool_is_open_to_every_capability(self):
        tool = Tool(name="count_words", fn=lambda text: None)
        self.assertTrue(tool.allows("analysis"))
        self.assertTrue(tool.allows("anything-at-all"))
        self.assertTrue(tool.allows(None))

    def test_a_scoped_tool_admits_only_its_own(self):
        registry = self.registry()
        self.assertTrue(registry.get("write_note").allows("writing"))
        self.assertFalse(registry.get("write_note").allows("analysis"))

    def test_a_single_capability_may_be_given_as_a_string(self):
        self.assertEqual(self.registry().get("write_note").capabilities,
                         frozenset({"writing"}))

    def test_several_capabilities_may_share_a_tool(self):
        email = self.registry().get("send_email")
        self.assertTrue(email.allows("delivery"))
        self.assertTrue(email.allows("ops"))
        self.assertFalse(email.allows("writing"))

    def test_the_catalogue_reports_only_what_a_capability_can_reach(self):
        registry = self.registry()
        self.assertEqual(registry.for_capability("analysis"), ["count_words"])
        self.assertEqual(registry.for_capability("writing"),
                         ["count_words", "write_note"])
        self.assertEqual(registry.for_capability("delivery"),
                         ["count_words", "send_email"])

    def test_scoping_is_visible_in_the_spec_sent_to_a_planner(self):
        by_name = {s["name"]: s for s in self.registry().specs()}
        self.assertIsNone(by_name["count_words"]["capabilities"])
        self.assertEqual(by_name["send_email"]["capabilities"],
                         ["delivery", "ops"])


if __name__ == "__main__":
    unittest.main()


class TestArgumentChecking(unittest.TestCase):
    """Arguments are checked before the call, not discovered by making it."""

    def tool(self):
        return Tool(name="write_note", fn=write_note)

    def test_correct_arguments_pass(self):
        self.assertEqual(self.tool().argument_error({"path": "a", "text": "b"}), "")

    def test_an_unexpected_keyword_is_named(self):
        problem = self.tool().argument_error(
            {"filename": "a", "content": "b"})
        self.assertTrue(problem)

    def test_a_missing_argument_is_named(self):
        problem = self.tool().argument_error({"path": "a"})
        self.assertIn("text", problem)

    def test_a_tool_taking_kwargs_accepts_anything(self):
        tool = Tool(name="flexible", fn=lambda **kw: None)
        self.assertEqual(tool.argument_error({"whatever": 1}), "")

    def test_a_positional_only_parameter_cannot_be_passed_by_name(self):
        """True of several builtins: ``len(obj=[1])`` really does fail."""
        self.assertIn("obj", Tool(name="len", fn=len).argument_error({"obj": [1]}))

    def test_an_uninspectable_callable_is_not_second_guessed(self):
        """Better to let the call fail than to refuse a valid one.

        Not every callable can be introspected. Where the signature cannot be
        read there is nothing to check against, and inventing a restriction
        would refuse calls that would have worked.
        """
        class Opaque:
            def __call__(self, **kw):
                return kw

        opaque = Opaque()
        with unittest.mock.patch("atlas.tools.inspect.signature",
                                 side_effect=ValueError("no signature")):
            tool = Tool(name="opaque", fn=opaque)
            self.assertEqual(tool.argument_error({"anything": 1}), "")
            self.assertEqual(tool.parameters(), [])


class TestDeclaredOutputShape(unittest.TestCase):
    """What a tool returns is as planner-relevant as what it takes.

    A step's output is referenced as ``${label}`` for the whole value or
    ``${label.key}`` for one field. A live model told only that
    ``count_words`` exists wrote ``${words}`` and handed a whole dict to a
    tool wanting a string. Declaring the shape is what let it write
    ``${words.count}`` instead.
    """

    def test_keys_render_as_an_object(self):
        tool = Tool(name="count_words", fn=lambda text: None,
                    returns=("count", "chars"))
        self.assertEqual(tool.returns_hint(), "{count, chars}")
        self.assertEqual(tool.full_signature(),
                         "count_words(text) -> {count, chars}")

    def test_a_free_form_description_is_passed_through(self):
        tool = Tool(name="render", fn=lambda x: None, returns="a markdown string")
        self.assertEqual(tool.full_signature(),
                         "render(x) -> a markdown string")

    def test_an_undeclared_shape_adds_nothing(self):
        tool = Tool(name="ping", fn=lambda: None)
        self.assertEqual(tool.returns_hint(), "")
        self.assertEqual(tool.full_signature(), "ping()")

    def test_registration_accepts_a_sequence_or_a_string(self):
        registry = ToolRegistry()
        registry.register("a", lambda: None, returns=["x", "y"])
        registry.register("b", lambda: None, returns="a number")
        self.assertEqual(registry.get("a").returns, ("x", "y"))
        self.assertEqual(registry.get("b").returns, "a number")

    def test_the_spec_carries_it_to_the_planner(self):
        registry = ToolRegistry()
        registry.register("count_words", lambda text: None,
                          returns=["count", "chars"])
        spec, = registry.specs()
        self.assertEqual(spec["returns"], "{count, chars}")
        self.assertEqual(spec["full_signature"],
                         "count_words(text) -> {count, chars}")

    def test_an_undeclared_shape_is_none_in_the_spec(self):
        registry = ToolRegistry()
        registry.register("ping", lambda: None)
        spec, = registry.specs()
        self.assertIsNone(spec["returns"])


class TestDeclaredTypesAreChecked(unittest.TestCase):
    """A declared type is a promise the framework can keep.

    ``${words.count}`` resolves to an integer. Passed to ``text: str`` it
    produced a failure *inside* the tool, on a type the plan never mentioned
    - and because the tool had run, the worker treated it as transient and
    retried it. Checked against the signature first, it is one clear refusal.
    """

    def tool(self):
        def write_note(path: str, text: str):
            return {"wrote": path}
        return Tool(name="write_note", fn=write_note)

    def test_correct_types_pass(self):
        self.assertEqual(
            self.tool().argument_error({"path": "a.md", "text": "hi"}), "")

    def test_an_int_where_a_string_is_declared_is_named(self):
        problem = self.tool().argument_error({"path": "a.md", "text": 6})
        self.assertIn("'text'", problem)
        self.assertIn("expects str", problem)
        self.assertIn("got int", problem)

    def test_a_whole_object_where_a_string_is_declared_is_named(self):
        problem = self.tool().argument_error(
            {"path": "a.md", "text": {"count": 6}})
        self.assertIn("got dict", problem)

    def test_an_int_satisfies_float(self):
        self.assertEqual(
            Tool(name="n", fn=lambda x: x).argument_error({"x": 3}), "")
        def scale(factor: float):
            return factor
        self.assertEqual(Tool(name="scale", fn=scale).argument_error({"factor": 3}), "")

    def test_string_annotations_are_checked_too(self):
        """Modules with ``from __future__ import annotations`` are the norm."""
        namespace: dict = {}
        exec(compile("from __future__ import annotations\n"
                     "def f(a: str, b: int): return 1\n", "m", "exec"), namespace)
        problem = Tool(name="f", fn=namespace["f"]).argument_error({"a": 1, "b": 2})
        self.assertIn("expects str", problem)

    def test_an_unannotated_parameter_is_not_second_guessed(self):
        self.assertEqual(
            Tool(name="f", fn=lambda a: a).argument_error({"a": object()}), "")

    def test_a_union_is_left_alone(self):
        """Refusing on a guess is worse than letting the call fail."""
        def f(a: str | None):
            return a
        self.assertEqual(Tool(name="f", fn=f).argument_error({"a": 3}), "")

    def test_a_custom_class_is_left_alone(self):
        class Widget:
            pass

        def f(a: Widget):
            return a
        self.assertEqual(Tool(name="f", fn=f).argument_error({"a": 3}), "")

    def test_kwargs_are_not_type_checked(self):
        def f(**kw: str):
            return kw
        self.assertEqual(Tool(name="f", fn=f).argument_error({"a": 3}), "")
