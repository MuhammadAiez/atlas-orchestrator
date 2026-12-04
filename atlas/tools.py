"""Tool registry: the only place an agent touches the outside world.

A tool is a name, a callable, a JSON-schema-ish description, and a risk level.
Risk is declared by the author, not guessed by a model - which is what makes the
governor's decisions meaningful.

``risk`` and ``needs_approval`` are independent. ``risk`` is how dangerous the
call is, and it is measured against the policy's ceiling. ``needs_approval``
says a human must agree to this call whatever its risk. A tool wanting a prompt
is not the same as a tool too dangerous to run, and the two must not be encoded
as one number.
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .budget import Budget
from .errors import PolicyDenied, ToolFailed, UnknownTool
from .governor import Governor
from .model import Decision, Risk


def _is_json_schema(schema: Mapping[str, Any]) -> bool:
    """Distinguish a JSON Schema from a flat ``name -> type`` mapping.

    It matters: a JSON Schema's own keywords are not argument names. Reading
    ``{"type": "object", "properties": {}}`` as a flat mapping would tell a
    planner the tool accepts ``type`` and ``properties``, which is worse than
    telling it nothing.
    """
    return "properties" in schema or schema.get("type") == "object"


@dataclass
class Tool:
    name: str
    fn: Callable[..., Any]
    description: str = ""
    risk: Risk = Risk.LOW
    schema: dict[str, Any] = field(default_factory=dict)
    needs_approval: bool = False

    def parameters(self) -> list[str]:
        """The argument names this tool accepts.

        Taken from an explicit ``schema`` when one was given, otherwise read
        off the callable itself. A planner that is told an action exists but
        not what it takes will guess the argument names - a live model asked
        for ``write_note(filename=..., content=...)`` against a tool that
        takes ``path`` and ``text`` - so this is what makes the catalogue
        usable rather than merely suggestive.
        """
        if _is_json_schema(self.schema):
            properties = self.schema.get("properties")
            if isinstance(properties, Mapping) and properties:
                return list(properties)
        elif self.schema:
            # A flat mapping of name -> type, which is how most of these get
            # written by hand. Keys beginning with "$" are schema metadata.
            return [k for k in self.schema if not k.startswith("$")]
        try:
            signature = inspect.signature(self.fn)
        except (TypeError, ValueError):  # builtins without introspection
            return []
        return [
            name for name, param in signature.parameters.items()
            if param.kind in (param.POSITIONAL_OR_KEYWORD, param.KEYWORD_ONLY)
        ]

    def signature(self) -> str:
        """``write_note(path, text)`` - for prompts and the CLI."""
        return f"{self.name}({', '.join(self.parameters())})"

    def spec(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "risk": self.risk.value,
            "needs_approval": self.needs_approval,
            "parameters": self.schema,
            "accepts": self.parameters(),
            "signature": self.signature(),
        }


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(
        self,
        name: str,
        fn: Callable[..., Any],
        *,
        risk: Risk = Risk.LOW,
        description: str = "",
        schema: Mapping[str, Any] | None = None,
        needs_approval: bool = False,
    ) -> Tool:
        if name in self._tools:
            raise ValueError(f"tool {name!r} is already registered")
        tool = Tool(
            name=name, fn=fn, description=description, risk=risk,
            schema=dict(schema or {}), needs_approval=needs_approval,
        )
        self._tools[name] = tool
        return tool

    def get(self, name: str) -> Tool:
        try:
            return self._tools[name]
        except KeyError:
            raise UnknownTool(f"no such tool: {name!r}") from None

    def has(self, name: str) -> bool:
        return name in self._tools

    def names(self) -> list[str]:
        return sorted(self._tools)

    def specs(self) -> list[dict[str, Any]]:
        return [t.spec() for t in sorted(self._tools.values(), key=lambda t: t.name)]

    async def call(
        self,
        name: str,
        args: Mapping[str, Any] | None = None,
        *,
        actor: str,
        correlation_id: str,
        governor: Governor,
        budget: Budget,
    ) -> Any:
        tool = self.get(name)
        args = dict(args or {})
        budget.spend_tool_call()

        risk = tool.risk
        decision, reason = await governor.review(
            action=name, risk=risk, args=args, actor=actor,
            correlation_id=correlation_id,
            requires_approval=tool.needs_approval,
        )
        if decision is not Decision.ALLOW:
            raise PolicyDenied(name, reason)

        try:
            result = tool.fn(**args)
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:  # noqa: BLE001 - surface as ToolFailed
            governor.record_outcome(
                name, risk, actor, correlation_id, outcome="error",
                detail=f"{type(exc).__name__}: {exc}")
            raise ToolFailed(f"{name} failed: {exc}") from exc

        governor.record_outcome(name, risk, actor, correlation_id, outcome="ok")
        return result
