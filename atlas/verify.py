"""Postconditions: measure the outcome instead of trusting the report.

A worker saying "done" is a claim. A verifier is a measurement. Every rule here
receives the step and the actual output and returns pass/fail with a reason.

A rule may be scoped to the steps it is about::

    verifier.add(has_keys("count"), action="count_words")

An unscoped rule applies to every step, which is only what you want for rules
that are true of all output (``not_empty``). A postcondition about one action -
the common case - must say so, or it fails every other step in the plan.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Sequence

from .errors import VerificationFailed
from .model import Step

Rule = Callable[[Step, Any], "bool | tuple[bool, str]"]


@dataclass(frozen=True)
class ScopedRule:
    """A rule plus the steps it speaks about. ``None`` means "any"."""

    rule: Rule
    action: str | None = None
    capability: str | None = None
    label: str | None = None

    def applies_to(self, step: Step) -> bool:
        return (
            (self.action is None or step.action == self.action)
            and (self.capability is None or step.capability == self.capability)
            and (self.label is None or step.label == self.label)
        )


class Verifier:
    """Runs rules against step output. No rules means nothing is asserted."""

    def __init__(self, rules: Sequence[Rule] = ()):
        self._scoped: list[ScopedRule] = [ScopedRule(r) for r in rules]

    @property
    def rules(self) -> list[Rule]:
        """Every registered rule, scope discarded."""
        return [scoped.rule for scoped in self._scoped]

    def add(
        self,
        rule: Rule,
        *,
        action: str | None = None,
        capability: str | None = None,
        label: str | None = None,
    ) -> "Verifier":
        """Register ``rule``. With no scope it applies to every step."""
        self._scoped.append(ScopedRule(rule, action, capability, label))
        return self

    def verify(self, step: Step, output: Any) -> tuple[bool, str]:
        for scoped in self._scoped:
            if not scoped.applies_to(step):
                continue
            result = scoped.rule(step, output)
            if isinstance(result, tuple):
                ok, reason = result
            else:
                ok, reason = bool(result), ""
            if not ok:
                name = getattr(scoped.rule, "__name__", scoped.rule)
                return False, reason or f"rule {name!r} failed"
        return True, ""

    def require(self, step: Step, output: Any) -> None:
        ok, reason = self.verify(step, output)
        if not ok:
            raise VerificationFailed(f"{step.describe()}: {reason}")


# -- rules that cover the common cases ---------------------------------

def not_empty(step: Step, output: Any) -> tuple[bool, str]:
    if output is None:
        return False, "output is None"
    if isinstance(output, (str, list, dict, tuple, set)) and len(output) == 0:
        return False, "output is empty"
    return True, ""


def has_keys(*keys: str) -> Rule:
    def rule(step: Step, output: Any) -> tuple[bool, str]:
        if not isinstance(output, dict):
            return False, f"expected an object, got {type(output).__name__}"
        missing = [k for k in keys if k not in output]
        return (not missing, f"missing keys: {missing}" if missing else "")
    rule.__name__ = f"has_keys({', '.join(keys)})"
    return rule


def min_length(n: int) -> Rule:
    def rule(step: Step, output: Any) -> tuple[bool, str]:
        try:
            size = len(output)
        except TypeError:
            return False, f"output has no length: {type(output).__name__}"
        return size >= n, f"length {size} < {n}"
    rule.__name__ = f"min_length({n})"
    return rule
