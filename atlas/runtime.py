"""Public entry point: wire the pieces together and run a request.

    from atlas import Atlas, Step

    atlas = Atlas(workspace=".")
    atlas.tool("word_count", lambda text: len(text.split()), risk="low")
    atlas.worker("analyst", capability="analysis")
    atlas.plan([Step("analysis", "word_count", {"text": "hello there"}, label="count")])
    result = atlas.run("count the words")
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .agents import Supervisor, Worker
from .audit import AuditSink
from .budget import Budget, CircuitBreaker
from .bus import EventBus
from .governor import Approver, Governor
from .memory import MemoryStore
from .model import Risk, RunResult, Step
from .orchestrator import Orchestrator
from .planner import Planner, StaticPlanner
from .policy import Policy
from .tools import Tool, ToolRegistry
from .verify import Verifier


class Atlas:
    """A complete, governed agent runtime in one object."""

    def __init__(
        self,
        workspace: str | Path | None = None,
        *,
        audit_dir: str | Path | None = None,
        policy: Policy | None = None,
        approver: Approver | None = None,
        budget: Budget | None = None,
        memory_path: str | Path = ":memory:",
        echo: bool = False,
        planner: Planner | None = None,
    ):
        self.workspace = Path(workspace or Path.cwd()).resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        audit_root = Path(audit_dir) if audit_dir else self.workspace / ".atlas"
        audit_root.mkdir(parents=True, exist_ok=True)

        self.bus = EventBus()
        self.tools = ToolRegistry()
        self.budget = budget or Budget()
        self.audit = AuditSink(
            jsonl_path=audit_root / "audit.jsonl",
            sqlite_path=audit_root / "audit.sqlite",
            echo=echo,
        )
        self.policy = self._bind_policy(policy)
        self.governor = Governor(self.policy, self.audit, approver=approver, echo=echo)
        self.memory = MemoryStore(memory_path)
        self.verifier = Verifier()
        self.planner: Planner = planner or StaticPlanner([])

        self._workers: dict[str, Worker] = {}
        self._supervisors: dict[str, Supervisor] = {}
        self._routes: dict[str, str] = {}
        self._orchestrator: Orchestrator | None = None

    def _bind_policy(self, policy: Policy | None) -> Policy:
        """Give the policy this runtime's workspace as its containment root.

        A policy built without a ``workspace`` performs no containment at all.
        Accepting one as given would mean ``Atlas(workspace=here, policy=mine)``
        silently ran with the boundary switched off - failing open, in the one
        place this library promises not to. The root is bound instead. To run
        without containment, say so: ``allow_outside_workspace=True``.
        """
        if policy is None:
            return Policy(workspace=self.workspace)
        if policy.workspace is None and not policy.allow_outside_workspace:
            return replace(policy, workspace=self.workspace)
        return policy

    # -- registration --------------------------------------------------
    def tool(
        self,
        name: str,
        fn,
        *,
        risk: Risk | str = Risk.LOW,
        description: str = "",
        schema: Mapping[str, Any] | None = None,
        needs_approval: bool = False,
        capabilities: Iterable[str] | str | None = None,
        returns: Iterable[str] | str | None = None,
    ) -> Tool:
        return self.tools.register(
            name, fn, risk=Risk(risk) if isinstance(risk, str) else risk,
            description=description, schema=schema, needs_approval=needs_approval,
            capabilities=capabilities, returns=returns,
        )

    def worker(
        self,
        name: str,
        capability: str,
        *,
        max_retries: int = 1,
        retry_delay: float = 0.0,
        retry_backoff: float = 1.0,
        retry_max_delay: float | None = None,
        fallback: Callable[[str, Mapping[str, Any], str], Any] | None = None,
        breaker: CircuitBreaker | None = None,
    ) -> Worker:
        """Register a worker for one capability.

        ``retry_backoff`` defaults to 1.0 - a constant ``retry_delay``, which
        is what this did before backoff existed. ``fallback`` is called only
        after the retries are spent on errors that might have gone either
        way; it is never reached from a policy denial, a rejected approval or
        bad arguments, so it cannot hand back a value the governor refused.
        """
        if name in self._workers:
            raise ValueError(f"worker {name!r} already exists")
        worker = Worker(
            name=name, bus=self.bus, tools=self.tools, governor=self.governor,
            budget=self.budget, capability=capability, memory=self.memory,
            max_retries=max_retries, retry_delay=retry_delay,
            retry_backoff=retry_backoff, retry_max_delay=retry_max_delay,
            fallback=fallback, breaker=breaker,
        )
        self._workers[name] = worker
        self._routes.setdefault(capability, name)
        return worker

    def supervisor(self, name: str, routes: Mapping[str, str]) -> Supervisor:
        if name in self._supervisors:
            raise ValueError(f"supervisor {name!r} already exists")
        supervisor = Supervisor(name=name, bus=self.bus, routes=routes,
                                memory=self.memory)
        self._supervisors[name] = supervisor
        for capability, target in routes.items():
            self._routes[capability] = name
        return supervisor

    def route(self, capability: str, target: str) -> None:
        if target not in self._workers and target not in self._supervisors:
            raise ValueError(f"route target {target!r} is not registered")
        self._routes[capability] = target

    def plan_with(self, planner: Planner) -> None:
        self.planner = planner

    def plan(self, steps: Sequence[Step]) -> None:
        self.planner = StaticPlanner(steps)

    # -- execution -----------------------------------------------------
    def _ensure_orchestrator(self, halt_on_error: bool) -> Orchestrator:
        self._orchestrator = Orchestrator(
            name="orchestrator", bus=self.bus, planner=self.planner,
            routes=self._routes, budget=self.budget, governor=self.governor,
            verifier=self.verifier, memory=self.memory, halt_on_error=halt_on_error,
        )
        return self._orchestrator

    async def arun(
        self,
        request: str,
        context: Mapping[str, Any] | None = None,
        *,
        halt_on_error: bool = True,
    ) -> RunResult:
        """Run one request. Starts agents, executes, always stops them."""
        if not self._workers:
            raise ValueError("no workers registered; add one with atlas.worker(...)")

        orchestrator = self._ensure_orchestrator(halt_on_error)
        agents: list[Any] = [*self._workers.values(), *self._supervisors.values()]
        started: list[Any] = []
        try:
            for agent in agents:
                await agent.start()
                started.append(agent)
            return await orchestrator.run(request, context)
        finally:
            for agent in reversed(started):
                await agent.stop()
            self.bus.clear()

    def run(
        self,
        request: str,
        context: Mapping[str, Any] | None = None,
        *,
        halt_on_error: bool = True,
    ) -> RunResult:
        """Synchronous wrapper. Inside a running loop, use ``await arun(...)``."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.arun(request, context, halt_on_error=halt_on_error))
        raise RuntimeError(
            "atlas.run() cannot be called from inside an event loop; "
            "use 'await atlas.arun(...)' instead"
        )

    # -- introspection -------------------------------------------------
    def capability_catalog(self) -> dict[str, list[str]]:
        return {capability: self.tools.for_capability(capability)
                for capability in sorted(self._routes)}

    def summary(self) -> dict[str, Any]:
        return {
            "workspace": str(self.workspace),
            "tools": self.tools.names(),
            "workers": sorted(self._workers),
            "supervisors": sorted(self._supervisors),
            "routes": dict(sorted(self._routes.items())),
            "audit": str(self.audit.sqlite_path),
            "budget": self.budget.snapshot(),
        }

    def close(self) -> None:
        self.audit.close()
        self.memory.close()

    def __enter__(self) -> "Atlas":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()
