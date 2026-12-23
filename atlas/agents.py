"""Agents: the worker that does, the supervisor that routes.

Every agent is a loop over its inbox. It never calls another agent directly -
it publishes a message - which is what makes the topology changeable without
touching business logic.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Mapping

from .budget import Budget, CircuitBreaker
from .bus import EventBus
from .errors import AtlasError, CircuitOpen, Refusal
from .governor import Governor
from .memory import MemoryStore
from .model import AgentMessage, Risk, new_id
from .tools import ToolRegistry


class BaseAgent:
    """A named participant with an inbox and a handle() method."""

    def __init__(self, name: str, bus: EventBus, memory: MemoryStore | None = None):
        self.name = name
        self.bus = bus
        self.memory = memory
        self.processed = 0
        self.errors = 0
        self._task: asyncio.Task[None] | None = None
        self._running = False

    async def start(self) -> None:
        self.bus.register(self.name, owner=self)
        self._running = True
        self._task = asyncio.create_task(self._loop(), name=f"agent:{self.name}")

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None

    async def _loop(self) -> None:
        while self._running:
            try:
                message = await self.bus.receive(self.name)
            except asyncio.CancelledError:
                break
            except Exception:  # noqa: BLE001 - inbox failure must not kill the loop
                continue

            reply: AgentMessage | None
            try:
                reply = await self.handle(message)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                self.errors += 1
                reply = self._error_reply(message, f"{type(exc).__name__}: {exc}")

            self.processed += 1
            if reply is not None:
                try:
                    await self.bus.publish(reply)
                except Exception:  # noqa: BLE001
                    pass

    async def handle(self, message: AgentMessage) -> AgentMessage | None:
        raise NotImplementedError

    def _error_reply(self, message: AgentMessage, error: str) -> AgentMessage:
        target = message.payload.get("reply_to") or message.sender
        return AgentMessage(
            kind="error", sender=self.name, recipient=target,
            correlation_id=message.correlation_id, parent_id=message.correlation_id,
            payload={"error": error},
        )


class Worker(BaseAgent):
    """Executes one capability by calling tools through the governor."""

    def __init__(
        self,
        name: str,
        bus: EventBus,
        tools: ToolRegistry,
        governor: Governor,
        budget: Budget,
        capability: str,
        memory: MemoryStore | None = None,
        max_retries: int = 1,
        retry_delay: float = 0.0,
        retry_backoff: float = 1.0,
        retry_max_delay: float | None = None,
        fallback: Callable[[str, Mapping[str, Any], str], Any] | None = None,
        breaker: CircuitBreaker | None = None,
    ):
        super().__init__(name, bus, memory)
        self.tools = tools
        self.governor = governor
        self.budget = budget
        self.capability = capability
        self.max_retries = max(0, max_retries)
        self.retry_delay = max(0.0, retry_delay)
        # 1.0 is a constant delay, which is what this class did before backoff
        # existed. Defaulting to anything else would silently change the timing
        # of every caller that already passes retry_delay.
        self.retry_backoff = max(1.0, retry_backoff)
        self.retry_max_delay = retry_max_delay
        self.fallback = fallback
        self.breaker = breaker or CircuitBreaker()
        self.tool_calls = 0
        self.fallbacks_used = 0

    def delay_before(self, attempt: int) -> float:
        """Seconds to wait before ``attempt`` (1-based), exposed so it is testable.

        Attempt 1 is never delayed. Attempt 2 waits ``retry_delay``, and each
        later attempt multiplies by ``retry_backoff``, capped at
        ``retry_max_delay`` when one is set.
        """
        if attempt <= 1 or not self.retry_delay:
            return 0.0
        delay = self.retry_delay * (self.retry_backoff ** (attempt - 2))
        if self.retry_max_delay is not None:
            delay = min(delay, self.retry_max_delay)
        return delay

    async def handle(self, message: AgentMessage) -> AgentMessage | None:
        if message.kind != "task":
            return None

        action = message.payload.get("action")
        args = message.payload.get("args") or {}
        reply_to = message.payload.get("reply_to") or message.sender
        if not action:
            return self._reply(message, reply_to, kind="error",
                               payload={"error": "task has no action"})

        try:
            self.breaker.guard(self.name)
        except CircuitOpen as exc:
            return self._reply(message, reply_to, kind="error",
                               payload={"error": str(exc), "quarantined": True})

        attempts = 0
        last_error = ""
        while attempts <= self.max_retries:
            attempts += 1
            try:
                started = time.monotonic()
                output = await self.tools.call(
                    action, args, actor=self.name,
                    correlation_id=message.correlation_id,
                    governor=self.governor, budget=self.budget,
                    capability=self.capability,
                )
                self.tool_calls += 1
                self.breaker.record_success()
                if self.memory is not None:
                    self.memory.add_episode(
                        message.correlation_id, "tool_ok",
                        {"worker": self.name, "action": action,
                         "seconds": round(time.monotonic() - started, 4)})
                return self._reply(
                    message, reply_to, kind="result",
                    payload={"output": output, "action": action,
                             "attempts": attempts, "worker": self.name})

            except Refusal as exc:
                # The governor's refusals and a tool's own. Retrying cannot
                # change the answer, and retrying would double-log the denial.
                # Arguments that do not fit the signature belong here for the
                # same reason: the call was never made, and making it again
                # fails identically. ``refused`` says so to a supervisor,
                # which cannot know the name of every tool's exception.
                self.breaker.record_failure()
                return self._reply(
                    message, reply_to, kind="error",
                    payload={"error": f"{type(exc).__name__}: {exc}",
                             "attempts": attempts, "refused": True})
            except AtlasError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            except Exception as exc:  # noqa: BLE001
                last_error = f"{type(exc).__name__}: {exc}"

            if attempts <= self.max_retries:
                delay = self.delay_before(attempts + 1)
                if delay:
                    await asyncio.sleep(delay)

        self.breaker.record_failure()
        if self.memory is not None:
            self.memory.add_episode(
                message.correlation_id, "tool_error",
                {"worker": self.name, "action": action, "error": last_error})

        # A fallback runs only once the retries are spent on errors that might
        # have gone either way. It is deliberately unreachable from the
        # refusal branch above: a policy denial, a rejected approval, bad
        # arguments or a tool's own Refusal return before this point, so no
        # fallback can paper over a refusal and hand the caller a value that
        # something declined to produce.
        if self.fallback is not None:
            try:
                value = self.fallback(action, args, last_error)
            except Exception as exc:  # noqa: BLE001 - a broken fallback is still a failure
                return self._reply(
                    message, reply_to, kind="error",
                    payload={"error": last_error, "attempts": attempts,
                             "fallback_error": f"{type(exc).__name__}: {exc}"})
            self.fallbacks_used += 1
            return self._reply(
                message, reply_to, kind="result",
                payload={"output": value, "action": action, "attempts": attempts,
                         "worker": self.name, "fallback": True,
                         "fallback_after": last_error})

        return self._reply(message, reply_to, kind="error",
                           payload={"error": last_error, "attempts": attempts})

    def _reply(self, message: AgentMessage, to: str, kind: str,
               payload: Mapping[str, Any]) -> AgentMessage:
        return AgentMessage(
            kind=kind, sender=self.name, recipient=to,
            correlation_id=message.correlation_id,
            parent_id=message.correlation_id, payload=dict(payload),
        )


class Supervisor(BaseAgent):
    """Routes a capability to the worker that owns it. Never does the work."""

    def __init__(
        self,
        name: str,
        bus: EventBus,
        routes: Mapping[str, str],
        memory: MemoryStore | None = None,
    ):
        super().__init__(name, bus, memory)
        self.routes = dict(routes)
        self.routed: list[str] = []

    def target_for(self, capability: str) -> str | None:
        return self.routes.get(capability) or self.routes.get("*")

    async def handle(self, message: AgentMessage) -> AgentMessage | None:
        if message.kind != "task":
            return None

        capability = message.payload.get("capability") or ""
        target = self.target_for(capability)
        if target is None:
            reply_to = message.payload.get("reply_to") or message.sender
            return AgentMessage(
                kind="error", sender=self.name, recipient=reply_to,
                correlation_id=message.correlation_id,
                parent_id=message.correlation_id,
                payload={"error": f"no worker for capability {capability!r}",
                         "capability": capability},
            )

        forward = dict(message.payload)
        forward.setdefault("reply_to", message.payload.get("reply_to") or message.sender)
        self.routed.append(capability)
        await self.bus.publish(AgentMessage(
            kind="task", sender=self.name, recipient=target,
            correlation_id=message.correlation_id,
            parent_id=message.correlation_id,
            risk=message.risk, payload=forward,
        ))
        return None
