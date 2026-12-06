"""Core data model: risk, decisions, the message envelope, and audit events.

Every message in the system is the same five fields plus a correlation id. That
single contract is what lets workers be added, replaced, or scaled without the
rest of the system knowing.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping


class Risk(str, Enum):
    """How much damage an action could do if it goes wrong."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"
    #: The action is not registered, so its author never declared a risk.
    #: Sorts above ``CRITICAL`` so that anything undeclared fails closed if it
    #: is ever measured against a ceiling. Never guess a level for it: guessing
    #: is what made ``needs_approval`` refuse instead of ask.
    UNKNOWN = "unknown"

    @property
    def level(self) -> int:
        return _RISK_LEVEL[self.value]

    def __ge__(self, other: "Risk") -> bool:  # type: ignore[override]
        return self.level >= other.level

    def __gt__(self, other: "Risk") -> bool:  # type: ignore[override]
        return self.level > other.level


_RISK_LEVEL = {"low": 0, "medium": 1, "high": 2, "critical": 3, "unknown": 4}


class Decision(str, Enum):
    """What the governor decided about one action."""

    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    DENY = "deny"


def new_id() -> str:
    return uuid.uuid4().hex


def step_id(run_id: str, index: int) -> str:
    """The correlation id for one step of a run: ``<run_id>.<index>``.

    Each step needs its own id - the bus matches a worker's reply by
    correlation id, so two steps sharing one would cross-match. But an id
    drawn fresh from :func:`new_id` has nothing in it that ties it back to
    the run, which left ``audit.for_run`` with no way to find a run's rows:
    every step was filed under an identifier the caller never saw. Deriving
    it keeps the steps distinct and the run recoverable.
    """
    return f"{run_id}.{index}"


@dataclass(frozen=True)
class AgentMessage:
    """The one envelope every component speaks.

    `kind` is task / result / error / event. `correlation_id` ties a reply back
    to its request, and `reply_to` lives in the payload so any worker can answer
    the original requester directly instead of routing back through a chain.
    """

    kind: str
    sender: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    recipient: str | None = None
    correlation_id: str = field(default_factory=new_id)
    parent_id: str | None = None
    risk: Risk = Risk.LOW
    created_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        if self.kind not in ("task", "result", "error", "event"):
            raise ValueError(f"unknown message kind: {self.kind!r}")
        if not self.sender:
            raise ValueError(
                f"sender is required on a {self.kind!r} message: a message "
                f"with no recipient goes to everyone except its sender, so "
                f"an unnamed sender would be handed its own message. Pass "
                f"the sending agent's name as sender=.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "sender": self.sender,
            "recipient": self.recipient,
            "correlation_id": self.correlation_id,
            "parent_id": self.parent_id,
            "risk": self.risk.value,
            "created_at": self.created_at,
            "payload": dict(self.payload),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AgentMessage":
        return cls(
            kind=data["kind"],
            sender=data["sender"],
            payload=data.get("payload") or {},
            recipient=data.get("recipient"),
            correlation_id=data.get("correlation_id") or new_id(),
            parent_id=data.get("parent_id"),
            risk=Risk(data.get("risk", "low")),
            created_at=float(data.get("created_at") or time.time()),
        )


@dataclass(frozen=True)
class AuditEvent:
    """One immutable record of something that happened."""

    actor: str
    action: str
    risk: Risk
    decision: Decision
    reason: str
    correlation_id: str
    outcome: str = ""
    detail: str = ""
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts": self.ts,
            "actor": self.actor,
            "action": self.action,
            "risk": self.risk.value,
            "decision": self.decision.value,
            "reason": self.reason,
            "outcome": self.outcome,
            "detail": self.detail,
            "correlation_id": self.correlation_id,
        }


@dataclass(frozen=True)
class Step:
    """One unit of planned work: which capability, which action, what arguments."""

    capability: str
    action: str
    args: Mapping[str, Any] = field(default_factory=dict)
    label: str = ""

    def describe(self) -> str:
        return self.label or f"{self.capability}:{self.action}"


@dataclass
class StepResult:
    step: Step
    ok: bool
    output: Any = None
    error: str = ""
    attempts: int = 1
    duration: float = 0.0
    correlation_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "step": self.step.describe(),
            "ok": self.ok,
            "output": self.output,
            "error": self.error,
            "attempts": self.attempts,
            "duration": round(self.duration, 4),
            "correlation_id": self.correlation_id,
        }


@dataclass
class RunResult:
    """What a whole run produced."""

    ok: bool
    request: str
    results: list[StepResult]
    run_id: str
    duration: float = 0.0
    halted_reason: str = ""

    @property
    def outputs(self) -> list[Any]:
        return [r.output for r in self.results if r.ok]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "request": self.request,
            "run_id": self.run_id,
            "duration": round(self.duration, 4),
            "halted_reason": self.halted_reason,
            "results": [r.to_dict() for r in self.results],
        }
