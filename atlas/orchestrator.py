"""The L0 orchestrator: plans, dispatches, verifies, and reports.

It is deliberately not an agent loop. It is the driver that owns the run: it
publishes tasks, waits for the correlated replies, checks the postconditions,
and decides whether to continue or halt.
"""
from __future__ import annotations

import re
import time
from typing import Any, Mapping

from .budget import Budget
from .bus import EventBus
from .errors import AtlasError, BudgetExceeded, PlanError, Timeout
from .governor import Governor
from .memory import MemoryStore
from .model import AgentMessage, RunResult, StepResult, new_id, step_id
from .planner import Planner
from .verify import Verifier


class Orchestrator:
    def __init__(
        self,
        name: str,
        bus: EventBus,
        planner: Planner,
        routes: Mapping[str, str],
        budget: Budget,
        governor: Governor | None = None,
        verifier: Verifier | None = None,
        memory: MemoryStore | None = None,
        halt_on_error: bool = True,
    ):
        self.name = name
        self.bus = bus
        self.planner = planner
        self.routes = dict(routes)
        self.budget = budget
        self.governor = governor
        self.verifier = verifier
        self.memory = memory
        self.halt_on_error = halt_on_error
        self._stash: list[AgentMessage] = []

    async def run(
        self, request: str, context: Mapping[str, Any] | None = None
    ) -> RunResult:
        run_id = new_id()
        started = time.monotonic()
        self.bus.register(self.name, owner=self)
        self.budget.reset()
        self._stash.clear()

        try:
            steps = self.planner.plan(request, dict(context or {}))
        except AtlasError as exc:
            # A rejected plan is a governance event, not just a failed call.
            # When the planner is a model, this is where "it tried to do
            # something it was never given" gets written down - the plan is
            # refused before any step exists, so nothing downstream can record
            # it. Reason carries the planner's own message, which names the
            # offending capability or action.
            if self.governor is not None:
                self.governor.record_refusal(
                    action="plan", actor=self.name, correlation_id=run_id,
                    reason=f"planning failed: {exc}",
                    detail=f"request: {request[:200]}")
            return RunResult(ok=False, request=request, results=[], run_id=run_id,
                             duration=time.monotonic() - started,
                             halted_reason=f"planning failed: {exc}")

        results: list[StepResult] = []
        halted = ""
        # Context values are addressable in args (${request}), and step outputs
        # are added to the same namespace as the run progresses.
        outputs: dict[str, Any] = dict(context or {})

        for index, step in enumerate(steps):
            try:
                self.budget.spend_step()
            except BudgetExceeded as exc:
                halted = str(exc)
                break

            target = self.routes.get(step.capability) or self.routes.get("*")
            if target is None:
                # An action the system does not have. Usually a planner - most
                # often an LLM - proposing a capability nobody registered. It
                # never reaches a worker, so no policy check happens, so this
                # is the only place it can be written down. Record it: a plan
                # that was refused is evidence, and the trail used to be silent
                # about it entirely.
                reason = f"no route for capability {step.capability!r}"
                correlation_id = step_id(run_id, index)
                if self.governor is not None:
                    self.governor.record_refusal(
                        action=step.action or "(unnamed)",
                        actor=self.name,
                        correlation_id=correlation_id,
                        reason=reason,
                        detail=f"planned step {step.describe()} was never dispatched",
                    )
                results.append(StepResult(
                    step=step, ok=False, error=reason,
                    correlation_id=correlation_id))
                if self.halt_on_error:
                    halted = f"unroutable capability {step.capability!r}"
                    break
                continue

            correlation_id = step_id(run_id, index)
            try:
                args = _resolve(step.args, outputs)
            except AtlasError as exc:
                # A step refused before dispatch. No worker saw it, so no
                # policy check did either, which is precisely why it has to
                # be written down here - the same reason an unroutable step is.
                if self.governor is not None:
                    self.governor.record_refusal(
                        action=step.action or "(unnamed)", actor=self.name,
                        correlation_id=correlation_id,
                        reason=f"argument resolution: {exc}",
                        detail=f"planned step {step.describe()} was never dispatched",
                    )
                results.append(StepResult(
                    step=step, ok=False, error=f"argument resolution: {exc}",
                    correlation_id=correlation_id))
                if self.halt_on_error:
                    halted = f"argument resolution failed for {step.describe()}"
                    break
                continue

            step_started = time.monotonic()
            message = AgentMessage(
                kind="task", sender=self.name, recipient=target,
                correlation_id=correlation_id,
                payload={
                    "capability": step.capability,
                    "action": step.action,
                    "args": args,
                    "reply_to": self.name,
                },
            )

            try:
                await self.bus.publish(message)
                reply = await self._await_reply(
                    correlation_id,
                    timeout=max(0.05, self.budget.remaining_seconds),
                )
            except Timeout as exc:
                results.append(StepResult(step=step, ok=False,
                                          error=f"timeout: {exc}",
                                          duration=time.monotonic() - step_started,
                                          correlation_id=correlation_id))
                if self.halt_on_error:
                    halted = "timeout"
                    break
                continue
            except AtlasError as exc:
                results.append(StepResult(step=step, ok=False, error=str(exc),
                                          duration=time.monotonic() - step_started,
                                          correlation_id=correlation_id))
                if self.halt_on_error:
                    halted = str(exc)
                    break
                continue

            duration = time.monotonic() - step_started
            if reply.kind == "error":
                error = str(reply.payload.get("error") or "worker error")
                results.append(StepResult(step=step, ok=False, error=error,
                                          attempts=int(reply.payload.get("attempts") or 1),
                                          duration=duration,
                                          correlation_id=correlation_id))
                if self.halt_on_error:
                    halted = f"{step.describe()} failed: {error}"
                    break
                continue

            output = reply.payload.get("output")
            attempt_count = int(reply.payload.get("attempts") or 1)

            if self.verifier is not None:
                ok, reason = self.verifier.verify(step, output)
                if not ok:
                    results.append(StepResult(
                        step=step, ok=False, output=output,
                        error=f"verification failed: {reason}",
                        attempts=attempt_count, duration=duration,
                        correlation_id=correlation_id))
                    if self.halt_on_error:
                        halted = f"verification failed for {step.describe()}"
                        break
                    continue

            results.append(StepResult(step=step, ok=True, output=output,
                                      attempts=attempt_count, duration=duration,
                                      correlation_id=correlation_id))

            outputs[step.label or f"step{index}"] = output
            outputs[step.action] = output
            if self.memory is not None:
                self.memory.add_episode(run_id, "step_ok", {
                    "step": step.describe(), "output": _short(output)})

        total = time.monotonic() - started
        ok = bool(results) and all(r.ok for r in results) and not halted

        if self.memory is not None:
            self.memory.add_episode(run_id, "run_finished", {
                "ok": ok, "steps": len(results), "halted": halted,
                "seconds": round(total, 3)})

        return RunResult(ok=ok, request=request, results=results, run_id=run_id,
                         duration=total, halted_reason=halted)

    async def _await_reply(self, correlation_id: str, timeout: float) -> AgentMessage:
        for index, message in enumerate(self._stash):
            if message.correlation_id == correlation_id:
                return self._stash.pop(index)

        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Timeout(f"no reply for {correlation_id} within {timeout:.2f}s")
            message = await self.bus.receive(self.name, timeout=remaining)
            if message.correlation_id == correlation_id:
                return message
            self._stash.append(message)


def _short(value: Any, limit: int = 200) -> Any:
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + "..."
    return value


_REF = re.compile(r"\$\{([A-Za-z0-9_.\-]+)\}")


def _resolve(value: Any, outputs: Mapping[str, Any]) -> Any:
    """Interpolate ${label}, ${label.key} and ${action} against earlier outputs."""
    if isinstance(value, str):
        whole = _REF.fullmatch(value.strip())
        if whole:
            return _lookup(whole.group(1), outputs)
        return _REF.sub(lambda m: str(_lookup(m.group(1), outputs)), value)
    if isinstance(value, Mapping):
        return {k: _resolve(v, outputs) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_resolve(v, outputs) for v in value]
    return value


def _lookup(path: str, outputs: Mapping[str, Any]) -> Any:
    head, _, rest = path.partition(".")
    if head not in outputs:
        raise PlanError(
            f"unknown reference {path!r}; available: {sorted(outputs)}")
    current: Any = outputs[head]
    for part in (p for p in rest.split(".") if p):
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        elif isinstance(current, (list, tuple)) and part.isdigit():
            index = int(part)
            if index >= len(current):
                raise PlanError(f"index {index} out of range in {path!r}")
            current = current[index]
        else:
            raise PlanError(f"cannot resolve {part!r} in {path!r}")
    return current
