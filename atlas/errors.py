"""Exception types for Atlas.

Fail-closed is the rule: anything unexpected surfaces as an exception rather
than being swallowed. A system that hides its failures cannot be audited.
"""
from __future__ import annotations


class AtlasError(Exception):
    """Base class for everything raised by Atlas."""


class PolicyDenied(AtlasError):
    """The governor refused an action."""

    def __init__(self, action: str, reason: str):
        self.action = action
        self.reason = reason
        super().__init__(f"denied {action!r}: {reason}")


class ApprovalRejected(AtlasError):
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


class UnknownTool(AtlasError):
    """The requested action is not in the tool registry."""


class InvalidArguments(AtlasError):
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
    """A tool raised while executing."""


class VerificationFailed(AtlasError):
    """A step completed but did not satisfy its postcondition."""


class PlanError(AtlasError):
    """The planner produced something unrunnable."""


class Timeout(AtlasError):
    """A reply did not arrive in time."""
