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

import difflib
import inspect
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping

from .budget import Budget
from .errors import (InvalidArguments, PolicyDenied, Refusal, ToolFailed,
                     UnknownTool)
from .governor import Governor
from .model import Decision, Risk


#: Annotations simple enough to check a value against. Anything else - a
#: union, a generic, a custom class, a forward reference we cannot resolve -
#: is skipped, because refusing a call on a guess is worse than letting it
#: fail honestly.
_CHECKABLE: Mapping[str, type | tuple[type, ...]] = {
    "str": str, "int": int, "float": (int, float), "bool": bool,
    "bytes": bytes, "list": list, "dict": dict, "tuple": tuple, "set": set,
}


def _annotation_name(annotation: Any) -> str:
    """The annotation's bare name, whether it is a type or a string.

    With ``from __future__ import annotations`` in the tool's module - which
    most modern code has - annotations arrive as strings, so a check that
    only understood real types would silently do nothing in exactly the
    codebases most likely to rely on it.
    """
    if isinstance(annotation, str):
        return annotation.strip()
    return getattr(annotation, "__name__", "")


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
    capabilities: frozenset[str] | None = None
    returns: tuple[str, ...] | str | None = None

    def allows(self, capability: str | None) -> bool:
        """Whether a worker with this capability may call this tool.

        ``capabilities=None`` means any of them, which is the default and
        what every tool did before this existed. Declaring them turns the
        capability from a routing label into a boundary, and makes
        ``capability_catalog()`` tell a planner the truth about which
        actions each capability can actually reach.
        """
        if self.capabilities is None or capability is None:
            return True
        return capability in self.capabilities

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

    def argument_error(self, args: Mapping[str, Any]) -> str:
        """Why ``args`` cannot be passed to this tool, or ``""`` if they can.

        Checked before the call rather than discovered by making it. A
        ``TypeError`` from a bad keyword argument is deterministic, so a
        worker that retries it burns its budget and writes the same failure
        into the audit trail once per attempt - four allow/error pairs for a
        call that was never going to work.
        """
        try:
            signature = inspect.signature(self.fn)
        except (TypeError, ValueError):
            return ""   # not introspectable: nothing to check against
        try:
            bound = signature.bind(**args)
        except TypeError as exc:
            return str(exc)

        # Names and arity fit. Now the declared types, where they are simple
        # enough to be sure about. A model that resolves ${words.count} to an
        # integer and passes it to `text: str` produces a call that fails
        # inside the tool, on a type the plan never mentioned; caught here it
        # names the parameter, what was expected and what arrived.
        for name, value in bound.arguments.items():
            parameter = signature.parameters[name]
            if parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
                continue
            expected = _CHECKABLE.get(_annotation_name(parameter.annotation))
            if expected is None or isinstance(value, expected):
                continue
            wanted = _annotation_name(parameter.annotation)
            return (f"argument {name!r} expects {wanted}, got "
                    f"{type(value).__name__}")
        return ""

    def signature(self) -> str:
        """``write_note(path, text)`` - for prompts and the CLI."""
        return f"{self.name}({', '.join(self.parameters())})"

    def returns_hint(self) -> str:
        """How this tool's output is described to a planner, or ``""``.

        Knowing the argument names is not enough to write a runnable plan.
        A step's output is referenced as ``${label}`` for the whole value or
        ``${label.key}`` for one field, and a model told only that
        ``count_words`` exists cannot know which it needs: a live model wrote
        ``${words}`` where the tool downstream wanted a string, passing it a
        whole dict and failing on a type it never saw. Declaring the shape is
        what lets it write ``${words.count}``.
        """
        if self.returns is None:
            return ""
        if isinstance(self.returns, str):
            return self.returns
        return "{" + ", ".join(self.returns) + "}"

    def full_signature(self) -> str:
        """``count_words(text) -> {count, chars}`` when the shape is known."""
        hint = self.returns_hint()
        return f"{self.signature()} -> {hint}" if hint else self.signature()

    def spec(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "risk": self.risk.value,
            "needs_approval": self.needs_approval,
            "parameters": self.schema,
            "accepts": self.parameters(),
            "signature": self.signature(),
            "capabilities": (None if self.capabilities is None
                             else sorted(self.capabilities)),
            "returns": self.returns_hint() or None,
            "full_signature": self.full_signature(),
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
        capabilities: Iterable[str] | str | None = None,
        returns: Iterable[str] | str | None = None,
    ) -> Tool:
        if name in self._tools:
            raise ValueError(
                f"tool {name!r} is already registered. Replacing it here "
                f"would change what every plan that already calls {name!r} "
                f"runs, including plans a planner writes later, so it is "
                f"refused; register the new behaviour under its own name.")
        if isinstance(capabilities, str):
            capabilities = [capabilities]
        tool = Tool(
            name=name, fn=fn, description=description, risk=risk,
            schema=dict(schema or {}), needs_approval=needs_approval,
            capabilities=None if capabilities is None else frozenset(capabilities),
            returns=(returns if returns is None or isinstance(returns, str)
                     else tuple(returns)),
        )
        self._tools[name] = tool
        return tool

    def get(self, name: str) -> Tool:
        try:
            return self._tools[name]
        except KeyError:
            close = difflib.get_close_matches(name, self._tools, n=3)
            if close:
                # The tool exists and the name was mistyped. Telling the
                # caller to register it as well would be contradictory
                # advice, so a near match is the only thing said.
                raise UnknownTool(
                    f"no such tool: {name!r}. Did you mean "
                    f"{' or '.join(repr(c) for c in close)}?") from None
            if self._tools:
                known = self.names()
                shown = ", ".join(known[:10])
                more = f", and {len(known) - 10} more" if len(known) > 10 else ""
                where = f"Registered: {shown}{more}."
            else:
                where = "No tools are registered yet."
            raise UnknownTool(
                f"no such tool: {name!r}. {where} Register it with "
                f"registry.register({name!r}, fn) before a plan calls it."
            ) from None

    def has(self, name: str) -> bool:
        return name in self._tools

    def names(self) -> list[str]:
        return sorted(self._tools)

    def for_capability(self, capability: str) -> list[str]:
        """The actions a worker with this capability may actually call."""
        return sorted(name for name, tool in self._tools.items()
                      if tool.allows(capability))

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
        capability: str | None = None,
    ) -> Any:
        tool = self.get(name)
        args = dict(args or {})
        budget.spend_tool_call()

        if not tool.allows(capability):
            # Refused before policy sees it: policy rules are about the
            # action, and this is about who may ask for it. It still belongs
            # in the audit trail, for the same reason an invented action does.
            reason = (f"capability {capability!r} may not call {name!r} "
                      f"(allowed: {', '.join(sorted(tool.capabilities or ()))})")
            governor.record_refusal(
                action=name, actor=actor, correlation_id=correlation_id,
                reason=reason, risk=tool.risk)
            raise PolicyDenied(name, reason)

        problem = tool.argument_error(args)
        if problem:
            reason = f"{problem} (accepts: {tool.signature()})"
            governor.record_refusal(
                action=name, actor=actor, correlation_id=correlation_id,
                reason=reason, risk=tool.risk)
            raise InvalidArguments(name, reason)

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
        except Refusal as exc:
            # The tool ran and its answer is no. Wrapped as ToolFailed it
            # would read as a fault, and a worker would ask again.
            governor.record_outcome(
                name, risk, actor, correlation_id, outcome="refused",
                detail=f"{type(exc).__name__}: {exc}")
            raise
        except Exception as exc:  # noqa: BLE001 - surface as ToolFailed
            governor.record_outcome(
                name, risk, actor, correlation_id, outcome="error",
                detail=f"{type(exc).__name__}: {exc}")
            raise ToolFailed(f"{name} failed: {exc}") from exc

        governor.record_outcome(name, risk, actor, correlation_id, outcome="ok")
        return result
