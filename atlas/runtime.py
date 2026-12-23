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
import inspect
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


#: The runtime's own orchestrator answers to this name on the bus, so no
#: worker or supervisor may take it. See ``Atlas._claim_name``.
ORCHESTRATOR_NAME = "orchestrator"

_INIT_KEYWORDS: frozenset[str] | None = None


def _init_keywords() -> frozenset[str]:
    """Every keyword ``Atlas(...)`` accepts, read off its own signature.

    Read rather than listed, so a keyword added later is covered without
    anyone remembering to add it here. See ``Atlas.__setattr__``.
    """
    global _INIT_KEYWORDS
    if _INIT_KEYWORDS is None:
        _INIT_KEYWORDS = frozenset(
            name for name in inspect.signature(Atlas.__init__).parameters
            if name != "self")
    return _INIT_KEYWORDS


#: Attributes that each worker is given when it is made. Assigning one later
#: would change what this object says and not what the workers use.
_HANDED_OUT = ("budget", "workspace")


class Atlas:
    """A complete, governed agent runtime in one object."""

    #: False until ``__init__`` finishes. Only then does assigning a
    #: construction-time keyword become an error - during ``__init__`` those
    #: assignments are how the attributes come to exist at all.
    _ready = False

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
        self.governor = Governor(self._bind_policy(policy), self.audit,
                                 approver=approver, echo=echo)
        self.memory = MemoryStore(memory_path)
        self.verifier = Verifier()
        self.planner: Planner = planner or StaticPlanner([])

        self._workers: dict[str, Worker] = {}
        self._supervisors: dict[str, Supervisor] = {}
        self._routes: dict[str, str] = {}
        self._orchestrator: Orchestrator | None = None
        self._ready = True

    def __setattr__(self, name: str, value: Any) -> None:
        """Refuse an assignment to a knob that nothing would read.

        ``atlas.approver = my_gate`` used to bind a brand new attribute no
        code looked at: the gate appeared replaced while the old one kept
        deciding. ``approver`` is a property now, but that shape belongs to
        every constructor keyword which is not also an attribute, so the
        shape is refused rather than each instance of it as it is found.

        Deliberately narrow: only constructor keywords are refused. A system
        that stashes its own collaborators on the runtime - ``atlas.hub``,
        ``atlas.spool`` - is doing something this does not second-guess.
        """
        if (self._ready and name in _init_keywords()
                and (name not in self.__dict__ or name in _HANDED_OUT)
                and not hasattr(type(self), name)):
            raise AttributeError(
                f"{name!r} is read while the runtime is being built and "
                f"never again, so this assignment would change nothing and "
                f"say nothing. Pass {name}= to Atlas(...) instead.")
        object.__setattr__(self, name, value)

    @property
    def echo(self) -> bool:
        """Whether decisions are printed as they are made.

        A property for the same reason ``approver`` is one: ``echo`` is a
        constructor keyword, so ``atlas.echo = True`` reads as turning
        printing on, and it used to bind a dead attribute instead. The flag
        lives on the audit sink and the governor, and both are set here.
        """
        return self.audit.echo

    @echo.setter
    def echo(self, echo: bool) -> None:
        self.audit.echo = echo
        self.governor.echo = echo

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

    @property
    def policy(self) -> Policy:
        """The rules in force, which live on the governor.

        A property for the reason ``approver`` is one, and it mattered more.
        ``atlas.policy = stricter`` replaced an attribute that the governor
        had already read, so an action the new policy denied still ran.
        """
        return self.governor.policy

    @policy.setter
    def policy(self, policy: Policy | None) -> None:
        self.governor.policy = self._bind_policy(policy)

    @property
    def approver(self) -> Approver | None:
        """The human gate, which lives on the governor.

        A property rather than a plain attribute because the constructor
        takes ``approver=`` and the governor is what consults it. Without
        this, ``atlas.approver = my_gate`` bound a new attribute nothing
        read: the gate looked replaced and the old one kept deciding. A
        test of this library made exactly that mistake, which is reason
        enough to close it.
        """
        return self.governor.approver

    @approver.setter
    def approver(self, approver: Approver | None) -> None:
        self.governor.approver = approver

    def _claim_name(self, name: str, kind: str) -> None:
        """Refuse a name already addressable on the bus.

        Agents are addressed by name, so two holders of one name is a
        silent misroute: a reply goes to whichever is listening and the
        step it belonged to reports success with no output. That is the
        worst failure this library can have - a run that says ok and
        quietly dropped a result - so the name is refused at
        registration, where there is still someone to tell.

        ``orchestrator`` is reserved because the runtime's own
        orchestrator answers to it; a worker registered under that name
        shadowed it and the run timed out waiting for itself.
        """
        if name == ORCHESTRATOR_NAME:
            raise ValueError(
                f"{kind} name {name!r} is reserved: the runtime's own "
                f"orchestrator answers to it, and a second holder would "
                f"silently take its replies. Name the agent for its role "
                f"instead, e.g. {name}_role, and keep capability={name!r}.")
        if name in self._workers:
            raise ValueError(
                f"worker {name!r} already exists. A name is the agent's "
                f"address on the bus, so a second holder would share the "
                f"first's inbox; give this one its own name and pass "
                f"capability= for the work it does.")
        if name in self._supervisors:
            raise ValueError(
                f"supervisor {name!r} already exists. A name is the agent's "
                f"address on the bus, so a second holder would share the "
                f"first's inbox; give this one its own name.")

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
        self._claim_name(name, "worker")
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
        self._claim_name(name, "supervisor")
        supervisor = Supervisor(name=name, bus=self.bus, routes=routes,
                                memory=self.memory)
        self._supervisors[name] = supervisor
        for capability, target in routes.items():
            self._routes[capability] = name
        return supervisor

    def route(self, capability: str, target: str) -> None:
        if target not in self._workers and target not in self._supervisors:
            known = sorted([*self._workers, *self._supervisors])
            raise ValueError(
                f"route target {target!r} is not registered, so this "
                f"capability would route to nobody. Call "
                f"atlas.worker({target!r}, capability={capability!r}) or "
                f"atlas.supervisor({target!r}, ...) first. Registered now: "
                f"{known if known else 'nothing'}")
        self._routes[capability] = target

    def plan_with(self, planner: Planner) -> None:
        self.planner = planner

    def plan(self, steps: Sequence[Step]) -> None:
        self.planner = StaticPlanner(steps)

    # -- execution -----------------------------------------------------
    def _ensure_orchestrator(self, halt_on_error: bool) -> Orchestrator:
        self._orchestrator = Orchestrator(
            name=ORCHESTRATOR_NAME, bus=self.bus, planner=self.planner,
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
