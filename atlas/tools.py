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


@dataclass
class Tool:
    name: str
    fn: Callable[..., Any]
    description: str = ""
    risk: Risk = Risk.LOW
    schema: dict[str, Any] = field(default_factory=dict)
    needs_approval: bool = False

    def spec(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "risk": self.risk.value,
            "needs_approval": self.needs_approval,
            "parameters": self.schema,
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
