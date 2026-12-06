"""Bounded recovery: self-healing that cannot quietly become success.

Four catalogued systems ask for the same thing in nearly the same words - a
retry policy capped at three tries with exponential backoff and a fallback
(``agent-engineering-concepts``, ``spim-agent-hub``, ``supreme-agent-forge``,
``urdu-language-algorithms-multi-agent-platform``). Two more ask for an agent
that heals itself and stops when it cannot. That recurrence is why this is a
library module and not something each system re-implements.

The retry and fallback half lives on :class:`atlas.agents.Worker`, because it
belongs to the thing that calls tools. This module holds the rest:

``Checkpoint``
    Last-known-good state, and the restore that returns to it.

``SelfHealingAgent``
    An agent that counts its failures, tries to heal, and - when healing
    fails - records the fact as critical and stops itself rather than
    continuing in an unknown state.

``GeneralIntelligenceMind``
    An OpenAI-compatible chat endpoint consulted for a recovery plan, with
    the one rule that matters: when it cannot be reached, this module does
    not invent a plan and attribute it to a model. It returns a conservative
    default and says, in the plan itself, that the model never answered.

The danger in all automatic recovery is that it turns a refusal into a value.
A policy denial that becomes a fallback is worse than a crash, because the
caller is told it succeeded. Nothing here can reach a refusal: ``Worker``
returns deterministic refusals before any retry or fallback runs, and the
plans below have no action that re-attempts a denied call.
"""
from __future__ import annotations

import copy
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Mapping

from .agents import BaseAgent
from .bus import EventBus
from .memory import MemoryStore
from .model import AgentMessage
from .planner import USER_AGENT

#: What a recovery plan is allowed to say. ``retry`` and ``fallback`` describe
#: work the worker already bounds; ``reset`` restores a checkpoint;
#: ``quarantine`` takes the agent out of service. There is deliberately no
#: action meaning "ignore the policy and try anyway".
RECOVERY_ACTIONS = ("retry", "fallback", "reset", "quarantine")


@dataclass(frozen=True)
class RecoveryPlan:
    """What to do about a failure, and who said so."""

    action: str
    reason: str
    #: ``"mind"`` when a model answered, ``"default"`` when one did not.
    source: str

    def __post_init__(self) -> None:
        if self.action not in RECOVERY_ACTIONS:
            raise ValueError(
                f"unknown recovery action {self.action!r}; "
                f"expected one of {RECOVERY_ACTIONS}")

    @property
    def from_model(self) -> bool:
        return self.source == "mind"


@dataclass
class Checkpoint:
    """The last state an agent was known to be healthy in.

    ``save`` deep-copies, so a later mutation of the live state cannot reach
    backwards and corrupt the checkpoint - which would make the restore a
    no-op and the governance rule unfalsifiable.
    """

    state: dict[str, Any] = field(default_factory=dict)
    saved_at: float | None = None
    saves: int = 0
    restores: int = 0

    def save(self, state: Mapping[str, Any]) -> None:
        self.state = copy.deepcopy(dict(state))
        self.saved_at = time.time()
        self.saves += 1

    def restore(self) -> dict[str, Any]:
        if self.saved_at is None:
            raise RuntimeError(
                "no checkpoint has been saved, so there is nothing to roll "
                "back to. Call save(state) before the step that might need "
                "undoing, or test the .exists property before restoring.")
        self.restores += 1
        return copy.deepcopy(self.state)

    @property
    def exists(self) -> bool:
        return self.saved_at is not None


class SelfHealingAgent(BaseAgent):
    """An agent that heals, counts, and stops itself when healing fails.

    ``urdu-learning-multi-agent-platform`` states the rule this implements:

        An agent whose ``_self_heal()`` fails is logged as critical and stops
        itself by clearing its running flag.

    Stopping is the point. An agent that keeps serving after its own recovery
    failed is an agent in an unknown state, and the surrounding system has no
    way to tell its answers from healthy ones.
    """

    #: Consecutive failures tolerated before healing is attempted.
    heal_after: int = 1
    #: Failed heals tolerated before the agent takes itself out of service.
    critical_after: int = 1

    def __init__(self, name: str, bus: EventBus, memory: MemoryStore | None = None,
                 heal_after: int = 1, critical_after: int = 1):
        super().__init__(name, bus, memory)
        self.heal_after = max(1, heal_after)
        self.critical_after = max(1, critical_after)
        self.failure_count = 0
        self.heal_attempts = 0
        self.failed_heals = 0
        self.critical = False
        self.checkpoint = Checkpoint()
        self.state: dict[str, Any] = {}
        self.events: list[dict[str, Any]] = []

    # -- state ---------------------------------------------------------
    def mark_healthy(self) -> None:
        """Checkpoint the current state and clear the failure count."""
        self.checkpoint.save(self.state)
        self.failure_count = 0

    def recover_state(self) -> bool:
        """Reset to the last known good state. False when there is none."""
        if not self.checkpoint.exists:
            self._log("recover_failed", reason="no checkpoint")
            return False
        self.state = self.checkpoint.restore()
        self._log("recovered", restores=self.checkpoint.restores)
        return True

    # -- healing -------------------------------------------------------
    async def record_failure(self, error: str) -> bool:
        """Count a failure and heal if the threshold is reached.

        Returns True while the agent is still in service.
        """
        self.failure_count += 1
        self._log("failure", error=error[:200], count=self.failure_count)
        if self.failure_count < self.heal_after:
            return True

        self.heal_attempts += 1
        try:
            healed = await self._self_heal(error)
        except Exception as exc:  # noqa: BLE001 - a raising heal is a failed heal
            healed = False
            self._log("heal_raised", error=f"{type(exc).__name__}: {exc}"[:200])

        if healed:
            self.failure_count = 0
            self._log("healed", attempts=self.heal_attempts)
            return True

        self.failed_heals += 1
        self._log("heal_failed", failed_heals=self.failed_heals)
        if self.failed_heals >= self.critical_after:
            await self.go_critical(error)
            return False
        return True

    async def _self_heal(self, error: str) -> bool:
        """Attempt recovery. Subclasses override; the default restores state."""
        return self.recover_state()

    async def go_critical(self, error: str) -> None:
        """Log critical and take this agent out of service."""
        self.critical = True
        self._log("critical", error=error[:200])
        self._running = False
        await self.stop()

    # -- bookkeeping ---------------------------------------------------
    def _log(self, event: str, **detail: Any) -> None:
        record = {"agent": self.name, "event": event, "at": time.time(), **detail}
        self.events.append(record)
        if self.memory is not None:
            try:
                self.memory.add_episode(self.name, f"heal:{event}", detail)
            except Exception:  # noqa: BLE001 - bookkeeping never breaks the agent
                pass

    async def handle(self, message: AgentMessage) -> AgentMessage | None:
        raise NotImplementedError


class GeneralIntelligenceMind:
    """An OpenAI-compatible chat endpoint asked what to do about a failure.

    The catalogued rule is that error analysis and recovery plans are *routed
    through* the model rather than decided locally. What this class enforces
    is exactly that routing, and its honesty: an unreachable endpoint yields a
    plan whose ``source`` is ``"default"``, never ``"mind"``. Callers that
    care whether a model actually spoke can ask ``plan.from_model``.

    The key is read from the environment. It is never a parameter default,
    never written to disk, and never logged - which is the whole of
    ``urdu-learning``'s credential rule.
    """

    SYSTEM = (
        "You are the fault-tolerance architect for an agent platform. Given an "
        "agent's error, reply with ONLY a JSON object: "
        '{"action": one of ["retry","fallback","reset","quarantine"], '
        '"reason": "<one short sentence>"}. '
        "Choose quarantine when the agent cannot be trusted to continue."
    )

    def __init__(
        self,
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-4-turbo",
        api_key_env: str = "OPENAI_API_KEY",
        timeout: float = 10.0,
        default_action: str = "quarantine",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key_env = api_key_env
        self.timeout = timeout
        if default_action not in RECOVERY_ACTIONS:
            raise ValueError(f"unknown default action {default_action!r}")
        # Conservative on purpose. If the model that was meant to decide is
        # unreachable, taking the agent out of service is the choice that
        # cannot invent a success.
        self.default_action = default_action
        self.calls = 0
        self.failures = 0

    @property
    def api_key(self) -> str | None:
        """Read at call time, so a key added later is picked up."""
        return os.environ.get(self.api_key_env) or None

    def analyze_error(self, agent: str, error: str,
                      history: Mapping[str, Any] | None = None) -> RecoveryPlan:
        prompt = json.dumps({
            "agent": agent, "error": error[:500], "history": dict(history or {}),
        }, ensure_ascii=False)
        self.calls += 1
        try:
            raw = self._complete(prompt)
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            self.failures += 1
            return RecoveryPlan(
                action=self.default_action,
                reason=f"the mind did not answer ({type(exc).__name__}); "
                       f"defaulting to {self.default_action}",
                source="default")

        try:
            verdict = json.loads(raw)
            action = str(verdict["action"]).strip().lower()
            reason = str(verdict.get("reason", "")).strip() or "no reason given"
            if action not in RECOVERY_ACTIONS:
                raise ValueError(f"unknown action {action!r}")
        except Exception as exc:  # noqa: BLE001
            self.failures += 1
            return RecoveryPlan(
                action=self.default_action,
                reason=f"the mind's reply was unusable ({type(exc).__name__}); "
                       f"defaulting to {self.default_action}",
                source="default")

        return RecoveryPlan(action=action, reason=reason, source="mind")

    def _complete(self, user: str) -> str:
        body = json.dumps({
            "model": self.model,
            "messages": [{"role": "system", "content": self.SYSTEM},
                         {"role": "user", "content": user}],
            "temperature": 0,
        }).encode()
        headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT}
        key = self.api_key
        if key:
            headers["Authorization"] = f"Bearer {key}"
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions", data=body,
            headers=headers, method="POST")
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            payload = json.loads(response.read().decode())
        return payload["choices"][0]["message"]["content"]
