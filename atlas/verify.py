"""Postconditions: measure the outcome instead of trusting the report.

A worker saying "done" is a claim. A verifier is a measurement. Every rule here
receives the step and the actual output and returns pass/fail with a reason.
"""
from __future__ import annotations

from typing import Any, Callable, Sequence

from .errors import VerificationFailed
from .model import Step

Rule = Callable[[Step, Any], "bool | tuple[bool, str]"]


class Verifier:
    """Runs rules against step output. No rules means nothing is asserted."""

    def __init__(self, rules: Sequence[Rule] = ()):
        self.rules = list(rules)

    def add(self, rule: Rule) -> "Verifier":
        self.rules.append(rule)
        return self

    def verify(self, step: Step, output: Any) -> tuple[bool, str]:
        for rule in self.rules:
            result = rule(step, output)
            if isinstance(result, tuple):
                ok, reason = result
            else:
                ok, reason = bool(result), ""
            if not ok:
                return False, reason or f"rule {getattr(rule, '__name__', rule)!r} failed"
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
