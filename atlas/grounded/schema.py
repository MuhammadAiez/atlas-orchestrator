"""A small JSON Schema subset, enough to hold a model to a reply shape.

Supported keywords: ``type``, ``properties``, ``required``,
``additionalProperties`` (false only), ``items``, ``enum``, ``minLength``,
``maxLength``, ``minItems``, ``maxItems``. Unknown keywords are refused
rather than ignored, so a schema never looks stricter than it is.
"""
from __future__ import annotations

import json
import re
from typing import Any

_TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,), "array": (list,), "string": (str,),
    "boolean": (bool,), "integer": (int,), "number": (int, float), "null": (type(None),),
}
_KNOWN = {"type", "properties", "required", "additionalProperties", "items",
          "enum", "minLength", "maxLength", "minItems", "maxItems", "description"}


class SchemaError(ValueError):
    """The value does not match the schema. ``errors`` lists every miss."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


def validate(value: Any, schema: dict, path: str = "$") -> list[str]:
    unknown = set(schema) - _KNOWN
    if unknown:
        raise ValueError(f"unsupported schema keywords at {path}: {sorted(unknown)}")
    errors: list[str] = []
    expected = schema.get("type")
    if expected:
        allowed = _TYPES[expected]
        is_bool = isinstance(value, bool)
        if not isinstance(value, allowed) or (is_bool and expected in ("integer", "number")):
            return [f"{path}: expected {expected}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} is not one of {schema['enum']}")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            errors.append(f"{path}: shorter than {schema['minLength']} characters")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: longer than {schema['maxLength']} characters")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            errors.append(f"{path}: fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: more than {schema['maxItems']} items")
        if "items" in schema:
            for i, item in enumerate(value):
                errors.extend(validate(item, schema["items"], f"{path}[{i}]"))
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing required key {key!r}")
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in props:
                    errors.append(f"{path}: unexpected key {key!r}")
        for key, sub in props.items():
            if key in value:
                errors.extend(validate(value[key], sub, f"{path}.{key}"))
    return errors


_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


def parse_json_reply(text: str, schema: dict) -> Any:
    """Parse a model's reply as JSON and check it against ``schema``.

    Models wrap JSON in code fences often enough that refusing a fenced
    reply would be refusing a correct answer, so one fence is unwrapped.
    Nothing else is repaired here: repair is the caller's retry.
    """
    body = text.strip()
    fenced = _FENCE.match(body)
    if fenced:
        body = fenced.group(1)
    try:
        value = json.loads(body)
    except json.JSONDecodeError as exc:
        raise SchemaError([f"$: not valid JSON ({exc.msg} at char {exc.pos})"]) from exc
    errors = validate(value, schema)
    if errors:
        raise SchemaError(errors)
    return value
