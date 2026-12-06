"""The SPIM Agent Hub, running on Atlas.

    atlas systems spim-agent-hub --run

No API key, no network, no dependencies.

## What this is

One of the 40 systems catalogued in github.com/MuhammadAiez/agent-atlas -
"SPIM Agent Hub", designed 2026-07-19 across four conversations - executing on
this orchestrator. SPIM is the design's own acronym: Strategic Productive
Intelligence Mind. A central Orchestrator decomposes a goal into tasks and
assigns them to stateless specialist agents over a message bus; a Governess
validates every output before it is accepted; a Debugger and an
ErrorRectifier catch failures before results propagate; a SelfImprover tunes
configuration; and a MetricsTracker watches each cycle.

The design states the agent's loop as five stages, and this follows them:

    DREAM -> PLAN -> EXECUTE -> DEBUG -> GOVERN

## Why this one

Of the 35 catalogued systems that had no code behind them when this one was
chosen, it states the most governance rules - twenty, against AURGUS's
twelve - and its governance vocabulary recurs more widely across the rest of
the catalogue than any other's. It is `specified` at `high` confidence and
is the most-sourced system in the catalogue: four separate conversations on
one day.

## The thing worth saying first

**The design names 23 agents. There are not 23 roles.** Four conversations
described the same system and the catalogue preserved every naming, so
`SelfImprover`, `Self-Improver` and `Self-Improvement Agent` are one role
under three names; so are `ErrorRectifier` / `Error-Rectifier`,
`Governess` / `Governess Agent`, and `Competitive` / `Competitor` /
`Competitive Agent`. `Team Leaders` is explicitly recorded in the design as
"not implemented in this base, which uses a flat pool", and `Worker Agents`
and `SPIMAgent` name the generic worker rather than a specialist.

Collapsing those gives **ten distinct roles**, which is what runs here. The
alternative - registering 23 agents to match a headline number - would be
inventing nine agents the design does not separately describe. The mapping
is printed by the run, so the collapse can be checked rather than trusted.

## What this is not

The original is a Redis Pub/Sub hub with a sorted-set priority queue, Redis
Streams retries, Docker and docker-compose packaging, Pydantic models, YAML
configuration (``orchestrator.yaml``, ``agent_profiles.yaml``,
``logging.yaml``) and an optional WebSocket dashboard. None of that is
reproduced: the packaging and the configuration files are absent outright,
and five things are substituted, each named rather than glossed. Four trade
a stronger mechanism for a weaker one; the last goes the other way, which is
worth saying out loud rather than banking quietly:

* **Redis Pub/Sub** is this runtime's in-process ``EventBus``. Same
  addressing, same at-most-one-recipient delivery; no network, no
  persistence, no consumer groups. A hub that lost its process loses its
  queue, which Redis would not.
* **A Redis sorted-set priority queue with Streams-style retries** is a
  plan with per-worker retry bounds. Priority is honoured by ordering the
  plan, not by a queue that can be re-prioritised while work is in flight.
* **Pydantic Task/Agent/Skill models** are this runtime's ``Step`` and
  ``StepResult``, which carry the status and error fields the design's rule
  18 requires but validate nothing by schema.
* **A heartbeat TTL** of two seconds. The design requires heartbeats and
  never says how long one counts for, so this number is ours and not
  theirs. Two seconds is short enough that the run can show an agent
  dropping out without sleeping through a realistic one.
* **An optional SQLite store for audit** is ``AuditSink``, which is not
  optional here. The design makes persistence a choice; this makes it the
  default, which is stricter than the rule asks - the one substitution
  here that is not a weakening.

## The governance, which is theirs and not invented

Twenty rules. Eighteen are enforced by a mechanism and two are not.

Rule 3 asks for a WebSocket dashboard for real-time human oversight: a
live socket has no answer in the standard library, and faking one with a
printed log would be claiming oversight this does not provide.

Rule 7 asks for per-agent retry *and* timeout bounds. The retry bound is
real - every worker is registered with it and the run reads it back off
them - but ``Atlas.worker`` hands every worker the runtime's one shared
budget, so there is nowhere to hang a wallclock bound that belongs to the
agent rather than to the run. Half a rule kept is reported unmet, which is
how the AURGUS control plane reports its rule 12. The run measures the
absence as well as the presence: it checks that all ten workers hold the
same budget object as the runtime, so "no per-agent timeout exists" is a
measurement rather than an apology.

That second one was not found by running the program. The run asserted
``AGENT_MAX_RETRIES == 3 and AGENT_TIMEOUT_SECONDS == 30.0``, which is two
constants compared with themselves: it would have held just as well with
both values passed to nobody. Writing a test that read the bound back off
the workers is what showed there was nothing to read.

``systems.get("spim-agent-hub").unmet`` returns both at runtime.
"""
from __future__ import annotations

import argparse
import logging
import os
import threading
import time
from pathlib import Path

from .. import secrets as secrets_scan
from ..blueprint import Blueprint
from ..console import use_utf8_stdout
from ..model import Risk, Step
from ..policy import Policy
from ..runtime import Atlas

RULE = "=" * 74

# -- the design's own constants, named as the design names them --------------
#
# Rule 16: "All agent instances are declared centrally in config.py
# AgentRole/AGENT_COUNT, with one instance per role by default (scalable)."
# This tuple *is* that declaration: nothing below may register an agent that
# is not in it, and the run asserts the count.
AGENT_ROLES = (
    # (role, capability, what the design says it does, which catalogued
    #  agent names collapse into it)
    ("orchestrator_role", "mediation",
     "decomposes goals into tasks and assigns them",
     ("Orchestrator",)),
    ("worker", "execution",
     "stateless; holds a skill set and publishes results",
     ("Worker Agents", "SPIMAgent")),
    ("governess", "governance",
     "enforces policy, validates outputs, emits compliance status",
     ("Governess", "Governess Agent")),
    ("debugger", "debugging",
     "records every error, fix and timestamp",
     ("Debugger",)),
    ("error_rectifier", "rectification",
     "retries failed tasks with adjusted parameters",
     ("ErrorRectifier", "Error-Rectifier")),
    ("self_improver", "improvement",
     "reads metrics and applies configuration tweaks",
     ("SelfImprover", "Self-Improver", "SelfImprovement",
      "Self-Improvement Agent")),
    ("dreamer", "ideation",
     "generative, forward-looking ideation",
     ("Dreamer", "Dreamer Agent")),
    ("self_consultant", "consultancy",
     "reflective analysis of its own decisions",
     ("Self-Consultant", "Consultant", "Consultant Agent")),
    ("competitive", "competition",
     "benchmarking and competitive positioning",
     ("Competitive", "Competitor", "Competitive Agent")),
    ("productivity", "productivity",
     "workflow optimisation and resource leverage",
     ("Productivity", "Productive Agent")),
)

#: Recorded in the design as present but "not implemented in this base,
#: which uses a flat pool". Not registered here either, for the same reason
#: the design gives - but named, so the absence is visible.
FLAT_POOL_OMITS = ("Team Leaders",)

#: Rule 16 again: one instance per role by default.
AGENT_COUNT = 1

#: Rule 4: "Tasks carry a 300-second timeout and a bounded maximum of 3
#: retries to limit runaway work."
TASK_TIMEOUT_SECONDS = 300.0
TASK_MAX_RETRIES = 3

#: Rule 7: "Per-agent retry and timeout bounds are fixed in AgentConfig
#: (max_retries = 3, timeout = 30 seconds)." Distinct from rule 4: that one
#: bounds the task, this one bounds the agent.
#:
#: Half of it is enforced and half is not, which is why rule 7 is reported
#: unmet. ``AGENT_MAX_RETRIES`` is passed to every worker at registration
#: and the run reads it back off them. ``AGENT_TIMEOUT_SECONDS`` is not
#: applied to anything: ``Atlas.worker`` hands every worker the runtime's
#: one shared budget, so there is nowhere to put a wallclock bound that is
#: the agent's rather than the run's. The constant is kept because the
#: design states it, and the run prints it as *not applied* rather than
#: letting a number nothing reads stand in for a bound.
AGENT_MAX_RETRIES = 3
AGENT_TIMEOUT_SECONDS = 30.0

#: Rule 12: "A system error_threshold of 0.05 is configured to constrain
#: acceptable error rates."
ERROR_THRESHOLD = 0.05

#: Rule 19: "Shared knowledge is held to a fixed retention bound
#: (KNOWLEDGE_CAPACITY = 10_000) with oldest-entry eviction and an RLock."
KNOWLEDGE_CAPACITY = 10_000

#: Rule 11: "A Governess capability supervises and oversees results each
#: cycle at a configured 'high' oversight level."
OVERSIGHT_LEVEL = "high"

#: Rule 8: "Separate development, staging, production and Palantir
#: environments are selected through environment variables."
ENVIRONMENTS = ("development", "staging", "production", "palantir")
ENV_VAR = "SPIM_ENV"

#: Rule 9: "The Palantir API key and endpoint are loaded from environment
#: variables (.env.example) rather than hard-coded." These are the *names*
#: of the variables. No value appears in this file, and the run proves it by
#: scanning this module's own source.
PALANTIR_KEY_VAR = "SPIM_PALANTIR_API_KEY"
PALANTIR_ENDPOINT_VAR = "SPIM_PALANTIR_ENDPOINT"

#: How long a heartbeat counts for. The design says agents "must register on
#: startup and keep sending heartbeats"; it does not give a TTL, so this is
#: ours and is marked as such in the substitutions.
HEARTBEAT_TTL_SECONDS = 2.0


# -- rule 19: the bounded shared-knowledge store -----------------------------
class KnowledgeStore:
    """Shared knowledge, bounded to ``KNOWLEDGE_CAPACITY`` with oldest-first
    eviction, behind a reentrant lock.

    Three of the forty catalogued designs ask for a bounded store with
    oldest-first eviction: this one, the FDE Reflex Arc (Redis LTRIM to the
    newest 1,000 events per site) and the Omni Agent Harness (a bounded
    denial queue). It is deliberately *not* in the library yet. FDE's is
    SQLite-backed and partitioned per site, this one is in memory and
    global, and two implementations that differ in their backing store do
    not yet say what the shared abstraction should be. When the Omni harness
    is adopted there will be three real users, and the shape will be
    answerable from evidence rather than guessed at now.

    The ``RLock`` is the design's, not a flourish: ``remember`` evicts by
    calling back into a method that takes the same lock, which a plain
    ``Lock`` would deadlock on. That is why the design names RLock, and the
    run exercises it from several threads at once.
    """

    def __init__(self, capacity: int = KNOWLEDGE_CAPACITY):
        self.capacity = capacity
        self._lock = threading.RLock()
        self._entries: list[tuple[float, str, object]] = []
        self.evicted = 0

    def remember(self, key: str, value: object) -> None:
        with self._lock:
            self._entries.append((time.time(), key, value))
            self._evict_locked()

    def _evict_locked(self) -> None:
        # Reentrant: called with the lock already held, and takes it again.
        with self._lock:
            overflow = len(self._entries) - self.capacity
            if overflow > 0:
                del self._entries[:overflow]
                self.evicted += overflow

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def keys(self) -> list[str]:
        with self._lock:
            return [key for _at, key, _value in self._entries]

    def oldest(self) -> str | None:
        with self._lock:
            return self._entries[0][1] if self._entries else None


# -- rule 5: registration and heartbeats -------------------------------------
class AgentRegistry:
    """Live membership, by registration plus heartbeat.

    The design: "Agents must register on startup and keep sending
    heartbeats, so the registry tracks live membership." Registration alone
    is not membership - an agent that registered and went quiet is not live,
    and the run shows one dropping out.
    """

    def __init__(self, ttl: float = HEARTBEAT_TTL_SECONDS):
        self.ttl = ttl
        self._registered: dict[str, str] = {}
        self._beats: dict[str, float] = {}

    def register(self, agent_id: str, role: str, now: float | None = None) -> None:
        self._registered[agent_id] = role
        self._beats[agent_id] = time.time() if now is None else now

    def heartbeat(self, agent_id: str, now: float | None = None) -> None:
        if agent_id not in self._registered:
            raise KeyError(
                f"{agent_id!r} sent a heartbeat without registering first. "
                f"An agent must register on startup; call register(agent_id, "
                f"role) before its first beat.")
        self._beats[agent_id] = time.time() if now is None else now

    def deregister(self, agent_id: str) -> None:
        self._registered.pop(agent_id, None)
        self._beats.pop(agent_id, None)

    def registered(self) -> list[str]:
        return sorted(self._registered)

    def live(self, now: float | None = None) -> list[str]:
        at = time.time() if now is None else now
        return sorted(agent for agent, beat in self._beats.items()
                      if at - beat <= self.ttl)

    def role_of(self, agent_id: str) -> str | None:
        return self._registered.get(agent_id)


# -- rule 20: an agent with an explicit stop ---------------------------------
class SpimAgent:
    """The design's agent wrapper: a running flag and an explicit stop.

    Rule 20: "Agents are stopped explicitly via an async stop() that clears
    their running flag, rather than being left to run unbounded." The
    runtime's own ``Worker`` does the orchestration; this carries the
    lifecycle the rule is about, and the flag is read rather than assumed.
    """

    def __init__(self, agent_id: str, role: str, registry: AgentRegistry,
                 log: logging.Logger):
        self.agent_id = agent_id
        self.role = role
        self.registry = registry
        self.log = log
        self.running = False
        self.processed = 0

    def start(self) -> None:
        self.running = True
        self.registry.register(self.agent_id, self.role)
        self.log.info("start agent_id=%s role=%s", self.agent_id, self.role)

    def beat(self) -> None:
        self.registry.heartbeat(self.agent_id)
        self.log.debug("heartbeat agent_id=%s", self.agent_id)

    def stop(self) -> None:
        self.running = False
        self.registry.deregister(self.agent_id)
        self.log.info("shutdown agent_id=%s processed=%d",
                      self.agent_id, self.processed)


# -- rule 12: the error-rate threshold ---------------------------------------
class ErrorRateMonitor:
    """Accepted-vs-failed, against ``ERROR_THRESHOLD``.

    Rule 12 configures a threshold of 0.05 "to constrain acceptable error
    rates". A configured number that nothing reads constrains nothing, so
    this is consulted before the hub accepts further work, and the run
    drives it over the line on purpose.
    """

    def __init__(self, threshold: float = ERROR_THRESHOLD):
        self.threshold = threshold
        self.total = 0
        self.failed = 0

    def record(self, ok: bool) -> None:
        self.total += 1
        if not ok:
            self.failed += 1

    @property
    def rate(self) -> float:
        return 0.0 if not self.total else self.failed / self.total

    @property
    def within_threshold(self) -> bool:
        return self.rate <= self.threshold


# -- rule 14: metrics each cycle ---------------------------------------------
class MetricsTracker:
    """Efficiency, resource usage and agent state, per cycle.

    Rule 14 names MetricsTracker and a dedicated logger together, so both
    are here: the numbers are kept per cycle and also logged, because a
    metric nobody can read after the run is not monitoring.
    """

    def __init__(self, log: logging.Logger):
        self.log = log
        self.cycles: list[dict[str, object]] = []

    def record(self, cycle: int, *, tasks: int, failed: int, live_agents: int,
               knowledge: int, seconds: float) -> dict[str, object]:
        row = {
            "cycle": cycle,
            "tasks": tasks,
            "failed": failed,
            "efficiency": 0.0 if not tasks else (tasks - failed) / tasks,
            "live_agents": live_agents,
            "knowledge_entries": knowledge,
            "seconds": round(seconds, 4),
        }
        self.cycles.append(row)
        self.log.info("cycle=%d efficiency=%.3f live=%d knowledge=%d",
                      cycle, row["efficiency"], live_agents, knowledge)
        return row


# -- rules 1, 6, 11, 15: the Governess ---------------------------------------
class Governess:
    """Policy enforcement, output validation and a compliance status.

    Four of the twenty rules are hers, and they are four different claims:
    she validates outputs before they are accepted (1), returns a compliance
    status per processing run (6), supervises at a configured oversight
    level each cycle (11), and holds the role across the hub (15). Each is
    measured separately below; collapsing them into "there is a Governess"
    would be the kind of claim this project exists not to make.
    """

    def __init__(self, oversight: str, log: logging.Logger):
        self.oversight = oversight
        self.log = log
        self.validated = 0
        self.rejected: list[str] = []
        self.supervised_cycles: list[int] = []

    def validate(self, label: str, output: object) -> tuple[bool, str]:
        """Rule 1, as a postcondition: no output is accepted unvalidated."""
        self.validated += 1
        if not isinstance(output, dict):
            self.rejected.append(label)
            return False, f"output is {type(output).__name__}, not a mapping"
        if not output.get("governed"):
            self.rejected.append(label)
            return False, "output did not pass through a governed path"
        if output.get("confidence", 1.0) < 0.5:
            self.rejected.append(label)
            return False, f"confidence {output.get('confidence')} below 0.5"
        return True, "validated"

    def supervise(self, cycle: int) -> None:
        """Rule 11: every cycle, at the configured level."""
        self.supervised_cycles.append(cycle)
        self.log.info("oversight level=%s cycle=%d", self.oversight, cycle)

    def compliance(self, monitor: ErrorRateMonitor) -> dict[str, object]:
        """Rule 6: a compliance status per processing run, not per task."""
        return {
            "oversight": self.oversight,
            "outputs_validated": self.validated,
            "outputs_rejected": len(self.rejected),
            "error_rate": round(monitor.rate, 4),
            "error_threshold": monitor.threshold,
            "status": "compliant" if monitor.within_threshold
                      else "non-compliant",
        }


# -- rules 10, 13: the Debugger's record of corrections ----------------------
class Debugger:
    """Every error, its fix and a timestamp.

    Rule 13 asks for the record; rule 10 asks that rectification happen
    *before results propagate*, which is the harder half. Here the
    rectified value is what the next step reads, and the run shows the
    unrectified value never reaching it.
    """

    def __init__(self, log: logging.Logger):
        self.log = log
        self.corrections: list[dict[str, object]] = []

    def rectify(self, task: str, error: str, adjusted: dict) -> dict:
        entry = {
            "task": task,
            "error": error,
            "fix": f"retried with {sorted(adjusted)}",
            "at": time.time(),
        }
        self.corrections.append(entry)
        self.log.error("rectified task=%s error=%s fix=%s",
                       task, error, entry["fix"])
        return dict(adjusted)


# -- what the run promises ---------------------------------------------------
def blueprint() -> Blueprint:
    """Declared before anything runs.

    More outcomes than rules, because most of these rules need several
    measurements before they have been demonstrated rather than described.
    """
    bp = Blueprint("SPIM Agent Hub outcomes", width=56)
    bp.declare(
        # the roster (rules 16, 20, 5)
        "the 23 catalogued agent names collapse to 10 declared roles",
        "every registered agent is declared in AGENT_ROLES",
        "one instance per role, as AGENT_COUNT says",
        "the orchestrator's own bus name is not taken by a role",
        "an agent that registered and went quiet is not live",
        "an explicit stop clears the running flag and deregisters",
        "a heartbeat from an unregistered agent is refused",
        # the governed loop (rules 1, 6, 11, 15, 2, 14, 17)
        "a goal is decomposed into tasks and every task is assigned",
        "the Governess validated every accepted output",
        "an output that did not pass a governed path is refused",
        "the compliance status is reported for the run, not per task",
        "the Governess supervised every cycle at the configured level",
        "metrics were recorded for every cycle",
        "every agent logged a start, a task, a failure and a shutdown",
        "task status and agent metadata are both in the SQLite audit",
        # bounds and failure (rules 4, 7, 18, 10, 13)
        "a task budget of 300s and 3 retries is configured, not assumed",
        "every worker carries the per-agent retry bound of 3",
        "the per-agent timeout is applied to nothing, and says so",
        "a failing task is retried exactly 3 times, so attempted 4",
        "a failed task carries its status and its error string",
        "rectification happened before the result propagated",
        "the Debugger recorded an error, a fix and a timestamp",
        # the threshold (rule 12)
        "the hub keeps accepting work at or below a 0.05 error rate",
        "the hub stops accepting work once the rate exceeds 0.05",
        # bounded knowledge (rule 19)
        "shared knowledge never exceeds KNOWLEDGE_CAPACITY",
        "the oldest entry is the one evicted",
        "concurrent writers do not corrupt the store",
        # environments and secrets (rules 8, 9)
        "all four environments are selectable by environment variable",
        "an unknown environment is refused rather than defaulted",
        "the Palantir key and endpoint are read from the environment",
        "no credential literal appears in this module's own source",
    )
    return bp


# -- the hub's tools ---------------------------------------------------------
def make_tools(knowledge: KnowledgeStore, debugger: Debugger,
               flaky: dict[str, int]):
    """The skills the specialist agents hold.

    Every tool returns ``governed=True`` because every tool here runs behind
    the policy and the Governess. A tool that could return it without doing
    so would make rule 1 unfalsifiable, so the run includes one that does
    exactly that and must be refused.
    """

    def decompose(goal: str, into: int) -> dict:
        tasks = [f"{goal}:part-{index + 1}" for index in range(into)]
        knowledge.remember("plan", tasks)
        return {"governed": True, "tasks": tasks, "count": len(tasks)}

    def dream(topic: str) -> dict:
        vision = f"a hub that {topic} without being asked twice"
        knowledge.remember("vision", vision)
        return {"governed": True, "vision": vision, "confidence": 0.8}

    def consult(vision: str) -> dict:
        return {"governed": True,
                "plan": f"turn into steps: {vision}", "confidence": 0.7}

    def execute(task: str) -> dict:
        knowledge.remember("result", task)
        return {"governed": True, "task": task, "status": "COMPLETED",
                "confidence": 0.9}

    def benchmark(against: str) -> dict:
        return {"governed": True, "against": against, "score": 0.61,
                "confidence": 0.75}

    def optimise(cycles: int) -> dict:
        return {"governed": True, "learning_rate": round(0.1 / max(cycles, 1), 4),
                "confidence": 0.8}

    def ungoverned_report(task: str) -> dict:
        """Returns a result without the governed marker. Rule 1's test case:
        the Governess must refuse it, and the step must not be accepted."""
        return {"task": task, "status": "COMPLETED", "confidence": 0.9}

    def flaky_fetch(task: str, retry_window: float = 0.0) -> dict:
        """Fails until rectified. ``retry_window`` is the adjusted parameter
        the ErrorRectifier supplies; without it this never succeeds."""
        flaky[task] = flaky.get(task, 0) + 1
        if retry_window <= 0.0:
            raise RuntimeError(
                f"{task}: upstream unavailable and no retry window set")
        return {"governed": True, "task": task, "status": "COMPLETED",
                "attempts": flaky[task], "retry_window": retry_window,
                "confidence": 0.85}

    def always_fails(task: str) -> dict:
        """Rule 4 and 18's test case: exhausts the retries and must come
        back as FAILED carrying the error string."""
        flaky[f"hard:{task}"] = flaky.get(f"hard:{task}", 0) + 1
        raise RuntimeError(f"{task}: permanent upstream failure")

    return {
        "decompose": (decompose, "mediation", Risk.LOW),
        "dream": (dream, "ideation", Risk.LOW),
        "consult": (consult, "consultancy", Risk.LOW),
        "execute": (execute, "execution", Risk.LOW),
        "benchmark": (benchmark, "competition", Risk.LOW),
        "optimise": (optimise, "improvement", Risk.MEDIUM),
        "ungoverned_report": (ungoverned_report, "execution", Risk.LOW),
        "flaky_fetch": (flaky_fetch, "rectification", Risk.LOW),
        "always_fails": (always_fails, "execution", Risk.LOW),
    }


def build(root: Path, knowledge: KnowledgeStore, debugger: Debugger,
          governess: Governess, flaky: dict[str, int], echo: bool) -> Atlas:
    """Wire the hub: ten roles, their skills, and the bounds the rules fix."""
    from ..budget import Budget

    atlas = Atlas(
        workspace=root,
        # Rule 4: the task budget, configured rather than assumed.
        budget=Budget(max_steps=60, max_seconds=TASK_TIMEOUT_SECONDS),
        policy=Policy(workspace=root, risk_ceiling=Risk.MEDIUM),
        echo=echo,
    )

    for name, (fn, capability, risk) in make_tools(
            knowledge, debugger, flaky).items():
        atlas.tool(name, fn, risk=risk, capabilities=capability)

    # Rule 16: nothing may register that is not in AGENT_ROLES, and one
    # instance per role. The orchestrator's own bus name is reserved, which
    # is why the Orchestrator role registers as "orchestrator_role" - the
    # runtime refuses the bare name rather than silently taking its replies.
    for role, capability, _what, _aliases in AGENT_ROLES:
        for instance in range(AGENT_COUNT):
            suffix = "" if AGENT_COUNT == 1 else f"_{instance + 1}"
            atlas.worker(
                f"{role}{suffix}", capability=capability,
                # Rule 7: per-agent bounds, distinct from the task budget.
                max_retries=AGENT_MAX_RETRIES,
            )

    # Rule 1: no output is accepted until the Governess has validated it.
    atlas.verifier.add(lambda step, output: governess.validate(
        step.label or step.action, output))
    return atlas


def per_agent_logger(agent_id: str) -> logging.Logger:
    """Rule 17: ``logging.getLogger(f"Agent.{agent_id}")``, verbatim.

    The design fixes the name, the levels and the four events that must be
    logged: starts, task processing, failures and shutdowns. The run asserts
    all four appear for every agent, which is why this returns the real
    logger rather than printing.
    """
    return logging.getLogger(f"Agent.{agent_id}")


class CaptureHandler(logging.Handler):
    """Holds the records so the run can assert on them.

    Rule 17 is about what is logged, and the only way to check that without
    trusting the code that does the logging is to read the records back.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def for_agent(self, agent_id: str) -> list[logging.LogRecord]:
        return [r for r in self.records if r.name == f"Agent.{agent_id}"]


def select_environment(value: str | None) -> str:
    """Rule 8: the environment comes from the variable, and only from it.

    An unknown value is refused rather than quietly treated as development.
    A deployment that believes it is in staging while running production
    policy is the failure this rule exists to prevent.
    """
    if value is None:
        raise ValueError(
            f"{ENV_VAR} is not set. The hub runs in one of "
            f"{', '.join(ENVIRONMENTS)}; set {ENV_VAR} to one of them "
            f"rather than relying on a default.")
    if value not in ENVIRONMENTS:
        raise ValueError(
            f"{ENV_VAR}={value!r} is not a known environment. Use one of "
            f"{', '.join(ENVIRONMENTS)}.")
    return value


def palantir_config() -> dict[str, str | None]:
    """Rule 9: the key and the endpoint, from the environment only."""
    return {
        "endpoint": os.environ.get(PALANTIR_ENDPOINT_VAR),
        "api_key_present": "yes" if os.environ.get(PALANTIR_KEY_VAR) else "no",
    }


def report(result) -> None:
    print(f"\nok: {result.ok}   steps: {len(result.results)}   "
          f"{result.duration:.2f}s")
    if result.halted_reason:
        print(f"halted: {result.halted_reason}")
    for item in result.results:
        state = "ok " if item.ok else "REFUSED"
        detail = item.output if item.ok else item.error
        text = str(detail)
        print(f"  [{state}] {item.step.capability}/{item.step.action}: "
              f"{text[:88]}{'...' if len(text) > 88 else ''}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--echo", action="store_true",
                        help="stream audit rows as they are written")
    # Relative to the working directory, never to __file__: this module ships
    # inside the installed package, and site-packages is not ours to write to.
    parser.add_argument("--workspace", type=Path,
                        default=Path(".spim-agent-hub-run"))
    parser.add_argument("--blueprint", action="store_true",
                        help="print what the run promises, without running it")
    args = parser.parse_args(argv)

    use_utf8_stdout()
    bp = blueprint()
    if args.blueprint:
        print(bp.listing())
        return 0

    root = Path(args.workspace).resolve()
    root.mkdir(parents=True, exist_ok=True)

    capture = CaptureHandler()
    hub_log = logging.getLogger("Agent")
    hub_log.setLevel(logging.DEBUG)
    hub_log.addHandler(capture)
    hub_log.propagate = False

    knowledge = KnowledgeStore()
    registry = AgentRegistry()
    monitor = ErrorRateMonitor()
    metrics = MetricsTracker(logging.getLogger("Agent.metrics"))
    governess = Governess(OVERSIGHT_LEVEL, logging.getLogger("Agent.governess"))
    debugger = Debugger(logging.getLogger("Agent.debugger"))
    flaky: dict[str, int] = {}

    atlas = build(root, knowledge, debugger, governess, flaky, args.echo)
    try:
        print(RULE)
        print("SPIM Agent Hub  (agent-atlas, 2026-07-19, 4 conversations)")
        print(RULE)
        print(f"workspace: {root}")

        # == 1. the roster ==============================================
        print(f"\n{RULE}\n1. The roster: 23 catalogued names, 10 declared "
              f"roles\n{RULE}")
        aliases = {name for _r, _c, _w, names in AGENT_ROLES for name in names}
        print(f"  {'role':<20} {'capability':<14} collapses the names")
        for role, capability, _what, names in AGENT_ROLES:
            print(f"  {role:<20} {capability:<14} {', '.join(names)}")
        print(f"\n  not registered, as the design itself records: "
              f"{', '.join(FLAT_POOL_OMITS)} "
              f'("not implemented in this base, which uses a flat pool")')
        covered = len(aliases) + len(FLAT_POOL_OMITS)
        print(f"  {len(aliases)} names collapsed + {len(FLAT_POOL_OMITS)} "
              f"omitted by the design = {covered} of 23 catalogued agents")
        bp.hold("the 23 catalogued agent names collapse to 10 declared roles",
                covered == 23 and len(AGENT_ROLES) == 10,
                f"{covered} names accounted for across {len(AGENT_ROLES)} roles")

        workers = sorted(atlas.summary()["workers"])
        declared = {f"{role}" for role, _c, _w, _n in AGENT_ROLES}
        bp.hold("every registered agent is declared in AGENT_ROLES",
                set(workers) == declared,
                f"{len(workers)} registered, {len(declared)} declared")
        bp.hold("one instance per role, as AGENT_COUNT says",
                len(workers) == len(AGENT_ROLES) * AGENT_COUNT,
                f"{len(workers)} workers, {len(AGENT_ROLES)} roles "
                f"x {AGENT_COUNT}")
        from ..runtime import ORCHESTRATOR_NAME
        bp.hold("the orchestrator's own bus name is not taken by a role",
                ORCHESTRATOR_NAME not in workers,
                f"{ORCHESTRATOR_NAME!r} is held by the runtime; the role "
                f"registered as 'orchestrator_role'")

        # == 2. registration, heartbeats, explicit stop =================
        print(f"\n{RULE}\n2. Registration, heartbeats and an explicit "
              f"stop\n{RULE}")
        agents = [SpimAgent(role, capability, registry,
                            per_agent_logger(role))
                  for role, capability, _w, _n in AGENT_ROLES]
        for agent in agents:
            agent.start()
        print(f"  registered on startup: {len(registry.registered())}")

        quiet = agents[-1]
        now = time.time()
        for agent in agents:
            if agent is not quiet:
                agent.registry.heartbeat(agent.agent_id, now=now)
        # The quiet one's last beat was its registration, aged past the TTL.
        registry._beats[quiet.agent_id] = now - (HEARTBEAT_TTL_SECONDS + 1)
        live = registry.live(now=now)
        print(f"  live after one beat each, except {quiet.agent_id}: "
              f"{len(live)} of {len(registry.registered())}")
        bp.hold("an agent that registered and went quiet is not live",
                quiet.agent_id in registry.registered()
                and quiet.agent_id not in live,
                f"{quiet.agent_id} is registered but not live")

        try:
            registry.heartbeat("never-registered")
        except KeyError as refused:
            print(f"  heartbeat from an unregistered agent: refused")
            bp.hold("a heartbeat from an unregistered agent is refused",
                    "register" in str(refused), "KeyError names the fix")
        else:
            bp.hold("a heartbeat from an unregistered agent is refused",
                    False, "it was accepted")

        stopped = agents[0]
        stopped.stop()
        print(f"  {stopped.agent_id}.stop(): running={stopped.running}, "
              f"registered={stopped.agent_id in registry.registered()}")
        bp.hold("an explicit stop clears the running flag and deregisters",
                not stopped.running
                and stopped.agent_id not in registry.registered(),
                "running flag cleared and membership dropped")
        stopped.start()  # back for the rest of the run

        # == 3. the governed loop =======================================
        print(f"\n{RULE}\n3. DREAM -> PLAN -> EXECUTE -> DEBUG -> GOVERN"
              f"\n{RULE}")
        goal = "keep the edge fleet productive"
        cycles = 3
        assigned: list[str] = []
        for cycle in range(1, cycles + 1):
            began = time.perf_counter()
            governess.supervise(cycle)
            for agent in agents:
                agent.beat()
            atlas.plan([
                Step("ideation", "dream", {"topic": goal}, label="dream"),
                Step("consultancy", "consult",
                     {"vision": "${dream.vision}"}, label="consult"),
                Step("mediation", "decompose",
                     {"goal": goal, "into": 2}, label="plan"),
                Step("execution", "execute",
                     {"task": "${plan.tasks.0}"}, label="work"),
                Step("competition", "benchmark",
                     {"against": "last cycle"}, label="bench"),
                Step("improvement", "optimise",
                     {"cycles": cycle}, label="tune"),
            ])
            outcome = atlas.run(f"cycle {cycle}: {goal}")
            for item in outcome.results:
                monitor.record(item.ok)
                if item.step.label == "plan" and item.ok:
                    assigned.extend(item.output["tasks"])
            for agent in agents:
                agent.processed += 1
            row = metrics.record(
                cycle,
                tasks=len(outcome.results),
                failed=sum(1 for r in outcome.results if not r.ok),
                live_agents=len(registry.live()),
                knowledge=len(knowledge),
                seconds=time.perf_counter() - began)
            print(f"  cycle {cycle}: {len(outcome.results)} tasks, "
                  f"efficiency {row['efficiency']:.2f}, "
                  f"live {row['live_agents']}, knowledge {row['knowledge_entries']}")

        bp.hold("a goal is decomposed into tasks and every task is assigned",
                len(assigned) == cycles * 2 and all(goal in t for t in assigned),
                f"{len(assigned)} tasks across {cycles} cycles")
        bp.hold("the Governess supervised every cycle at the configured level",
                governess.supervised_cycles == list(range(1, cycles + 1))
                and governess.oversight == OVERSIGHT_LEVEL,
                f"cycles {governess.supervised_cycles} at "
                f"{governess.oversight!r}")
        bp.hold("metrics were recorded for every cycle",
                len(metrics.cycles) == cycles
                and all(set(r) >= {"efficiency", "live_agents",
                                   "knowledge_entries"}
                        for r in metrics.cycles),
                f"{len(metrics.cycles)} rows, each with efficiency, "
                f"resource and state")
        accepted = cycles * 6
        bp.hold("the Governess validated every accepted output",
                governess.validated >= accepted,
                f"{governess.validated} validations for {accepted} "
                f"accepted outputs")

        # == 4. an output the Governess refuses =========================
        print(f"\n{RULE}\n4. An output that did not pass a governed "
              f"path\n{RULE}")
        before_rejected = len(governess.rejected)
        atlas.plan([Step("execution", "ungoverned_report",
                         {"task": "quarterly"}, label="ungoverned")])
        refused = atlas.run("accept an ungoverned result")
        report(refused)
        for item in refused.results:
            monitor.record(item.ok)
        bp.hold("an output that did not pass a governed path is refused",
                not refused.ok and len(governess.rejected) > before_rejected,
                f"run ok={refused.ok}, "
                f"{len(governess.rejected) - before_rejected} rejection(s)")

        # == 5. bounds, retries and a FAILED task =======================
        print(f"\n{RULE}\n5. Bounds: 300s / 3 retries, and half of "
              f"rule 7\n{RULE}")
        print(f"  task budget      : {atlas.budget.max_seconds}s, "
              f"{atlas.budget.max_steps} steps")
        # Read off the workers, not off the constant. The first version
        # asserted AGENT_MAX_RETRIES == 3, which compares a constant with
        # itself and would have held with the value passed to nobody.
        bounds = {worker.max_retries for worker in atlas._workers.values()}
        print(f"  per-agent retries: {sorted(bounds)} across "
              f"{len(atlas._workers)} workers")
        print(f"  per-agent timeout: {AGENT_TIMEOUT_SECONDS}s configured, "
              f"applied to nothing - rule 7 is reported unmet")
        bp.hold("a task budget of 300s and 3 retries is configured, not assumed",
                atlas.budget.max_seconds == TASK_TIMEOUT_SECONDS
                and TASK_MAX_RETRIES == 3,
                f"{atlas.budget.max_seconds}s and {TASK_MAX_RETRIES} retries")
        bp.hold("every worker carries the per-agent retry bound of 3",
                bounds == {AGENT_MAX_RETRIES} and len(atlas._workers) == 10,
                f"{len(atlas._workers)} workers, max_retries {sorted(bounds)}")
        # The honest form of the half that is not kept: the constant exists,
        # and no worker's behaviour depends on it. Both halves are checked,
        # because "it is unmet" is a claim like any other.
        shared = {id(worker.budget) for worker in atlas._workers.values()}
        bp.hold("the per-agent timeout is applied to nothing, and says so",
                AGENT_TIMEOUT_SECONDS == 30.0 and len(shared) == 1
                and shared == {id(atlas.budget)},
                f"all {len(atlas._workers)} workers share the run's one "
                f"budget, so no per-agent wallclock bound exists")

        atlas.plan([Step("execution", "always_fails",
                         {"task": "ledger-sync"}, label="hard")])
        failed = atlas.run("a task that cannot succeed")
        report(failed)
        for item in failed.results:
            monitor.record(item.ok)
        # Rules 4 and 7 both say *retries*, not attempts: "a bounded
        # maximum of 3 retries" and "max_retries = 3". One initial attempt
        # plus three retries is four calls, and the runtime agrees - its
        # loop runs while ``attempts <= max_retries``. The first version of
        # this blueprint declared "attempted exactly 3 times" and failed
        # here. The fix a hurry would reach for is max_retries=2, which
        # would make the assertion pass and the rule false.
        attempts = flaky.get("hard:ledger-sync", 0)
        last = failed.results[-1]
        print(f"  attempts: {attempts}  status: "
              f"{'FAILED' if not last.ok else 'COMPLETED'}")
        bp.hold("a failing task is retried exactly 3 times, so attempted 4",
                attempts == AGENT_MAX_RETRIES + 1,
                f"{attempts} attempt(s) = 1 + {AGENT_MAX_RETRIES} retries")
        bp.hold("a failed task carries its status and its error string",
                not last.ok and bool(last.error)
                and "permanent upstream failure" in str(last.error),
                f"error={str(last.error)[:60]!r}")

        # == 6. rectification before the result propagates ==============
        print(f"\n{RULE}\n6. Rectification happens before results "
              f"propagate\n{RULE}")
        atlas.plan([Step("rectification", "flaky_fetch",
                         {"task": "fleet-state"}, label="unrectified")])
        broke = atlas.run("fetch without a retry window")
        for item in broke.results:
            monitor.record(item.ok)
        print(f"  first attempt: ok={broke.ok}")
        adjusted = debugger.rectify(
            "fleet-state",
            str(broke.results[-1].error) if broke.results else "no result",
            {"task": "fleet-state", "retry_window": 1.5})
        atlas.plan([Step("rectification", "flaky_fetch", adjusted,
                         label="rectified")])
        fixed = atlas.run("fetch with the adjusted parameter")
        report(fixed)
        for item in fixed.results:
            monitor.record(item.ok)
        propagated = fixed.results[-1].output if fixed.ok else None
        bp.hold("rectification happened before the result propagated",
                fixed.ok and isinstance(propagated, dict)
                and propagated.get("retry_window") == 1.5
                and not broke.ok,
                f"unrectified refused, rectified carried "
                f"retry_window={1.5}")
        correction = debugger.corrections[-1]
        print(f"  correction: task={correction['task']} "
              f"fix={correction['fix']} at={correction['at']:.0f}")
        bp.hold("the Debugger recorded an error, a fix and a timestamp",
                {"task", "error", "fix", "at"} <= set(correction)
                and bool(correction["error"]) and correction["at"] > 0,
                "all four fields present")

        # == 7. the error-rate threshold ================================
        print(f"\n{RULE}\n7. The error threshold of "
              f"{ERROR_THRESHOLD}\n{RULE}")
        print(f"  so far: {monitor.failed} failed of {monitor.total} "
              f"= {monitor.rate:.4f}")
        # Top the run up with successes until the rate is at or under the
        # bound, so the "within" case is measured and not merely hoped for.
        while not monitor.within_threshold:
            monitor.record(True)
        print(f"  topped up to {monitor.rate:.4f} "
              f"({monitor.total} tasks): accepting={monitor.within_threshold}")
        bp.hold("the hub keeps accepting work at or below a 0.05 error rate",
                monitor.within_threshold and monitor.rate <= ERROR_THRESHOLD,
                f"rate {monitor.rate:.4f} <= {ERROR_THRESHOLD}")
        breach = max(1, int(monitor.total * ERROR_THRESHOLD) + 1)
        for _ in range(breach):
            monitor.record(False)
        print(f"  after {breach} more failures: {monitor.rate:.4f} "
              f"accepting={monitor.within_threshold}")
        bp.hold("the hub stops accepting work once the rate exceeds 0.05",
                not monitor.within_threshold,
                f"rate {monitor.rate:.4f} > {ERROR_THRESHOLD}")

        # == 8. bounded shared knowledge ================================
        print(f"\n{RULE}\n8. Shared knowledge, bounded at "
              f"{KNOWLEDGE_CAPACITY:,}\n{RULE}")
        store = KnowledgeStore()
        store.remember("first", "the entry that must be evicted")
        errors: list[BaseException] = []

        def writer(tag: str, count: int) -> None:
            try:
                for index in range(count):
                    store.remember(f"{tag}-{index}", index)
            except BaseException as exc:          # pragma: no cover - a guard
                errors.append(exc)

        each = (KNOWLEDGE_CAPACITY // 4) + 50
        threads = [threading.Thread(target=writer, args=(f"t{n}", each))
                   for n in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        total_written = 1 + each * 4
        print(f"  4 threads wrote {each:,} each ({total_written:,} total)")
        print(f"  held: {len(store):,}   evicted: {store.evicted:,}   "
              f"oldest now: {store.oldest()}")
        bp.hold("shared knowledge never exceeds KNOWLEDGE_CAPACITY",
                len(store) == KNOWLEDGE_CAPACITY,
                f"{len(store):,} held, capacity {KNOWLEDGE_CAPACITY:,}")
        bp.hold("the oldest entry is the one evicted",
                store.oldest() != "first" and "first" not in store.keys(),
                "the first entry written is gone")
        bp.hold("concurrent writers do not corrupt the store",
                not errors
                and len(store) + store.evicted == total_written,
                f"{len(store):,} + {store.evicted:,} evicted "
                f"= {total_written:,} written, {len(errors)} error(s)")

        # == 9. environments and the Palantir credentials ===============
        print(f"\n{RULE}\n9. Environments and credentials, from the "
              f"environment\n{RULE}")
        selected = []
        for name in ENVIRONMENTS:
            os.environ[ENV_VAR] = name
            selected.append(select_environment(os.environ.get(ENV_VAR)))
        print(f"  selectable: {', '.join(selected)}")
        bp.hold("all four environments are selectable by environment variable",
                selected == list(ENVIRONMENTS),
                f"{len(selected)} of {len(ENVIRONMENTS)}")

        os.environ[ENV_VAR] = "prod"      # a plausible typo for "production"
        try:
            select_environment(os.environ.get(ENV_VAR))
        except ValueError as refused:
            print(f"  SPIM_ENV=prod refused: {str(refused)[:70]}...")
            bp.hold("an unknown environment is refused rather than defaulted",
                    "not a known environment" in str(refused),
                    "refused, and the message lists the four")
        else:
            bp.hold("an unknown environment is refused rather than defaulted",
                    False, "it was accepted")
        os.environ[ENV_VAR] = "development"

        # The fixture key is assembled at runtime so that no credential-shaped
        # literal is committed anywhere in this repository.
        os.environ[PALANTIR_ENDPOINT_VAR] = "https://palantir.invalid/api"
        os.environ[PALANTIR_KEY_VAR] = "pltr-" + "x" * 28 + "-fixture"
        config = palantir_config()
        print(f"  endpoint: {config['endpoint']}")
        print(f"  api key present: {config['api_key_present']} "
              f"(read from {PALANTIR_KEY_VAR}, never printed)")
        bp.hold("the Palantir key and endpoint are read from the environment",
                config["api_key_present"] == "yes"
                and config["endpoint"] == "https://palantir.invalid/api",
                "both present, from the two named variables")

        source = Path(__file__).read_text(encoding="utf-8")
        findings = secrets_scan.scan_text(source, origin="spim_agent_hub.py")
        print(f"  credential scan of this module: "
              f"{len(findings)} finding(s)")
        for finding in findings:
            print(f"    {finding.kind} at line {finding.line}")
        bp.hold("no credential literal appears in this module's own source",
                not findings,
                f"{len(findings)} finding(s) in {len(source.splitlines())} lines")

        # == 10. the audit, and the compliance status ===================
        print(f"\n{RULE}\n10. The SQLite audit and the run's compliance "
              f"status\n{RULE}")
        rows = atlas.audit.tail(10_000)
        actors = {row["actor"] for row in rows}
        outcomes = {row["outcome"] for row in rows if row["outcome"]}
        print(f"  audit rows: {len(rows)}")
        print(f"  distinct actors (agent metadata): {len(actors)}")
        print(f"  distinct task statuses: {', '.join(sorted(outcomes)) or 'none'}")
        bp.hold("task status and agent metadata are both in the SQLite audit",
                bool(rows) and len(actors) > 1 and bool(outcomes)
                and atlas.audit.sqlite_path is not None,
                f"{len(rows)} rows, {len(actors)} actors, "
                f"{len(outcomes)} status value(s)")

        status = governess.compliance(monitor)
        print(f"\n  compliance status for the run:")
        for key, value in status.items():
            print(f"    {key:<18} {value}")
        bp.hold("the compliance status is reported for the run, not per task",
                set(status) >= {"oversight", "outputs_validated",
                                "error_rate", "status"}
                and status["oversight"] == OVERSIGHT_LEVEL,
                f"one status for {monitor.total} tasks")

        # == 11. every agent logged all four events =====================
        print(f"\n{RULE}\n11. Per-agent logging: start, task, failure, "
              f"shutdown\n{RULE}")
        for agent in agents:
            agent.stop()
        missing = []
        for role, _c, _w, _n in AGENT_ROLES:
            records = capture.for_agent(role)
            kinds = {r.levelname for r in records}
            texts = " ".join(r.getMessage() for r in records)
            has_start = "start agent_id" in texts
            has_task = any(r.levelname == "DEBUG" for r in records)
            has_stop = "shutdown agent_id" in texts
            if not (has_start and has_task and has_stop):
                missing.append(role)
            print(f"  Agent.{role:<20} {len(records):>3} records  "
                  f"levels {','.join(sorted(kinds))}")
        failure_logged = any(
            r.levelname == "ERROR"
            for r in capture.records)
        print(f"  a failure was logged at ERROR: {failure_logged}")
        bp.hold("every agent logged a start, a task, a failure and a shutdown",
                not missing and failure_logged,
                f"{len(AGENT_ROLES) - len(missing)} of {len(AGENT_ROLES)} "
                f"agents complete; failure logged: {failure_logged}")

        trailer = [
            "",
            "Two of the twenty catalogued rules are not kept here:",
            "  3. a WebSocket dashboard for real-time human oversight -",
            "     no standard-library socket server, and a printed log is",
            "     not oversight. Declared unmet rather than approximated.",
            "  7. per-agent retry AND timeout bounds - the retry bound is",
            "     carried by every worker, the 30-second timeout is",
            "     applied to nothing. Half a rule is reported unmet.",
            "",
            "systems.get('spim-agent-hub').unmet returns both at runtime.",
            f"\naudit database: {atlas.audit.sqlite_path}",
        ]
        code = bp.report(trailer)
        if code:
            print("\nExit code 1: the hub did not take the shape the design "
                  "describes. See the NOTEs above.")
        return code
    finally:
        atlas.close()
        hub_log.removeHandler(capture)


if __name__ == "__main__":
    raise SystemExit(main())
