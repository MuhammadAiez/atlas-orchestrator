"""The governor: the single point every action must pass.

Two rules make it trustworthy:

* **Fail closed.** If a decision needs a human and no approver is configured,
  the answer is no.
* **Record everything.** The audit row is written before the action runs, so a
  crash mid-action still leaves evidence of intent.
"""
from __future__ import annotations

import inspect
from typing import Any, Awaitable, Callable, Mapping

from .audit import AuditSink
from .errors import ApprovalRejected, PolicyDenied
from .model import AuditEvent, Decision, Risk
from .policy import Policy

#: An approver may be sync or async. Written unquoted so that the alias
#: is evaluated here, where Awaitable is imported: quoted, it was
#: resolved in whichever module used it, and typing.get_type_hints on
#: Atlas.__init__ raised NameError for a public signature.
Approver = Callable[[str, Risk, Mapping[str, Any]], bool | Awaitable[bool]]


class Governor:
    """Evaluates policy, resolves approvals, and writes the audit trail."""

    def __init__(
        self,
        policy: Policy,
        audit: AuditSink,
        approver: Approver | None = None,
        echo: bool = False,
    ) -> None:
        self.policy = policy
        self.audit = audit
        self.approver = approver
        self.echo = echo
        self.denied: list[str] = []

    async def review(
        self,
        action: str,
        risk: Risk,
        args: Mapping[str, Any] | None = None,
        actor: str = "unknown",
        correlation_id: str = "-",
        requires_approval: bool = False,
    ) -> tuple[Decision, str]:
        args = args or {}
        decision, reason = self.policy.evaluate(
            action, risk, args, requires_approval=requires_approval)

        if decision is Decision.REQUIRE_APPROVAL:
            if self.approver is None:
                decision = Decision.DENY
                reason = "approval required but no approver is configured (fail closed)"
            else:
                self.audit.record(AuditEvent(
                    actor=actor, action=action, risk=risk,
                    decision=Decision.REQUIRE_APPROVAL, reason=reason,
                    correlation_id=correlation_id, outcome="pending_approval"))
                approved = await _call_approver(self.approver, action, risk, args)
                if approved:
                    decision = Decision.ALLOW
                    reason = "approved by approver"
                    self.audit.record(AuditEvent(
                        actor=actor, action=action, risk=risk, decision=decision,
                        reason=reason, correlation_id=correlation_id,
                        outcome="approved"))
                    return decision, reason
                decision = Decision.DENY
                reason = "approval rejected"
                self._deny(actor, action, risk, reason, correlation_id)
                raise ApprovalRejected(action, reason)

        if decision is Decision.DENY:
            self._deny(actor, action, risk, reason, correlation_id)
        elif decision is Decision.ALLOW:
            # Audit the decision itself, before anything executes, so the trail
            # shows intent even if the process dies mid-action.
            self.audit.record(AuditEvent(
                actor=actor, action=action, risk=risk, decision=Decision.ALLOW,
                reason=reason, correlation_id=correlation_id, outcome="allowed"))

        return decision, reason

    async def guard(
        self,
        action: str,
        risk: Risk,
        args: Mapping[str, Any] | None = None,
        actor: str = "unknown",
        correlation_id: str = "-",
        requires_approval: bool = False,
    ) -> str:
        """Review and raise if not allowed. Returns the reason when allowed."""
        decision, reason = await self.review(
            action, risk, args, actor, correlation_id,
            requires_approval=requires_approval)
        if decision is not Decision.ALLOW:
            raise PolicyDenied(action, reason)
        return reason

    def record_outcome(
        self,
        action: str,
        risk: Risk,
        actor: str,
        correlation_id: str,
        outcome: str,
        detail: str = "",
    ) -> None:
        self.audit.record(AuditEvent(
            actor=actor, action=action, risk=risk, decision=Decision.ALLOW,
            reason="executed", correlation_id=correlation_id,
            outcome=outcome, detail=detail))

    def record_refusal(
        self,
        action: str,
        actor: str,
        correlation_id: str,
        reason: str,
        risk: Risk = Risk.UNKNOWN,
        detail: str = "",
    ) -> None:
        """Audit a refusal that policy never got to see.

        Not every refusal comes from evaluating a rule. An action the system
        does not have - a capability no worker provides, typically because a
        model invented it - is refused before any policy applies. It is still
        an attempt on the system, and the most interesting kind, so it belongs
        in the trail. Without this the audit was silent about plans it never
        ran, which is the one thing an audit trail must not be.
        """
        self.denied.append(f"{actor}:{action}")
        self.audit.record(AuditEvent(
            actor=actor, action=action, risk=risk, decision=Decision.DENY,
            reason=reason, correlation_id=correlation_id,
            outcome="refused", detail=detail))

    def _deny(self, actor: str, action: str, risk: Risk, reason: str,
              correlation_id: str) -> None:
        self.denied.append(f"{actor}:{action}")
        self.audit.record(AuditEvent(
            actor=actor, action=action, risk=risk, decision=Decision.DENY,
            reason=reason, correlation_id=correlation_id, outcome="blocked"))


async def _call_approver(
    approver: Approver, action: str, risk: Risk, args: Mapping[str, Any]
) -> bool:
    result = approver(action, risk, args)
    if inspect.isawaitable(result):
        result = await result
    return bool(result)
