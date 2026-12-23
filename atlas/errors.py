"""Exception types for Atlas.

Fail-closed is the rule: anything unexpected surfaces as an exception rather
than being swallowed. A system that hides its failures cannot be audited.
"""
from __future__ import annotations

from collections.abc import Sequence


class AtlasError(Exception):
    """Base class for everything raised by Atlas."""


class Refusal(AtlasError):
    """An answer of no, and not a fault.

    Raise it, or a subclass, from a tool that decides something. A worker
    makes the attempt once: it does not retry, runs no fallback, and reports
    the error under its own name rather than as :class:`ToolFailed`. Any
    other exception a tool raises might go differently next time, so it is
    retried.

    The difference matters most where the attempt changed something. A policy
    gate that holds an answer in quarantine and says no must not be asked
    again, because the second attempt finds what the first one left behind.
    """


class PolicyDenied(Refusal):
    """The governor refused an action."""

    def __init__(self, action: str, reason: str):
        self.action = action
        self.reason = reason
        super().__init__(f"denied {action!r}: {reason}")


class ApprovalRejected(Refusal):
    """An action required approval and the approver said no."""

    def __init__(self, action: str, reason: str = "approval rejected"):
        self.action = action
        super().__init__(f"{action!r} not approved: {reason}")


class BudgetExceeded(AtlasError):
    """A hard resource limit was hit."""


class CircuitOpen(AtlasError):
    """Too many consecutive failures; the component is quarantined."""


class UnknownRecipient(AtlasError):
    """A message was addressed to an agent that is not registered."""


class NameCollision(AtlasError):
    """Two holders claimed one name on the bus.

    The quietest failure this library can have, and the reason it is an
    error rather than a warning. Registration is idempotent per loop, so a
    second holder overwrites nothing - it is handed *the same queue*. Both
    then await that queue, one message arrives, and whichever happens to
    await first takes it. The other waits out its timeout while the step
    whose reply was stolen reports success with its output dropped.
    """


class UnknownTool(AtlasError):
    """The requested action is not in the tool registry."""


class InvalidArguments(Refusal):
    """The arguments do not fit the tool's signature.

    Distinct from :class:`ToolFailed`, which means the tool ran and raised.
    This call never ran and never can: no retry, no delay and no amount of
    waiting changes whether a keyword argument exists. It is the failure a
    planner produces when it guesses argument names.
    """

    def __init__(self, action: str, reason: str):
        self.action = action
        self.reason = reason
        super().__init__(f"cannot call {action!r}: {reason}")


class ToolFailed(AtlasError):
    """A tool raised while executing, and what it raised was no Refusal."""


class VerificationFailed(AtlasError):
    """A step completed but did not satisfy its postcondition."""


class PlanError(AtlasError):
    """The planner produced something unrunnable."""


class Timeout(AtlasError):
    """A reply did not arrive in time."""


class BlueprintBroken(AtlasError):
    """An outcome was claimed that the blueprint does not declare, or twice.

    Not a failure of the system under test - a failure of its own honesty
    machinery, which is why it raises instead of being recorded as a failed
    outcome. A run that can invent outcomes as it goes cannot be trusted to
    report how many it kept.
    """


class UnknownSystem(AtlasError):
    """No catalogued system has that slug.

    Carries the near misses, because the slugs are long and the difference
    between a typo and a system that was never catalogued matters.
    """

    def __init__(self, slug: str, close: Sequence[str] = ()):
        self.slug = slug
        self.close = tuple(close)
        message = f"no catalogued system {slug!r}"
        if self.close:
            message += f" (did you mean: {', '.join(sorted(self.close))})"
        super().__init__(message)
