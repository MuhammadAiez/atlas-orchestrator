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


if __name__ == "__main__":
    unittest.main()
