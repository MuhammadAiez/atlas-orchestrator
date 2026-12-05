"""Urdu Learning Multi-Agent Platform - agent-atlas, 2026-04-30.

The earlier of the catalogue's two Urdu platforms, and the same architecture
as the later one: an L0 orchestrator, L1 domain supervisors, L2 workers, one
asynchronous bus, every agent self-correcting. Designed 25 days before
``urdu-language-algorithms-multi-agent-platform``, with confidence recorded
as *medium* rather than *high* - the retry numbers are not yet in it, and the
self-heal is described rather than specified.

What runs here is the eleven agents the source names: SystemOrchestrator;
the SearchSupervisor, ResourceSupervisor, StudyPatternSupervisor,
UrduLanguageSupervisor and UserInteractionSupervisor; the ErrorMonitor; and
the UrduWebScraper, BookParser, CourseApiAgent and OpenResourceAgent workers.

The design states a total of 47-52 agents, of which 40-45 are L2 workers that
the source never names. Those are not instantiated here. Inventing thirty-six
agent names to reach a headline figure would be the catalogue's one
prohibition - "nothing here was invented" - broken for the sake of a number.
The consequence is visible in the run: three of the five named supervisors
have no named worker, and refuse rather than guess. That refusal is the
honest shape of an incomplete design, so it is asserted rather than hidden.

Governance, verbatim from the catalogue page (4 of 4 enforced):

  1. "Every agent runs a self-error-rectification loop: runtime exceptions
     increment a failure count and invoke _self_heal(), which may consult the
     LLM to retry, fall back, or reconfigure."
       -> SelfHealingAgent.record_failure counts, then calls _self_heal,
          which routes to GeneralIntelligenceMind.analyze_error.

  2. "An agent whose _self_heal() fails is logged as critical and stops
     itself by clearing its running flag."
       -> SelfHealingAgent.go_critical sets critical, clears _running and
          stops the task. Scene 3 drives a worker to that state and asserts
          the other ten keep serving - the rule is worth nothing if the
          platform dies with the agent.

  3. "The L0 SystemOrchestrator performs global health monitoring, load
     balancing, and agent lifecycle control across the hierarchy."
       -> SystemOrchestrator.health, .dispatch (least-loaded of the workers
          that can serve a capability) and .retire. Scene 4 skews one inbox
          and asserts the dispatch goes elsewhere, and that first-fit would
          have chosen the loaded worker.

  4. "LLM API credentials are supplied through environment variables
     (OPENAI_API_KEY) loaded via Pydantic settings from a .env.example
     template rather than hardcoded keys."
       -> the mind reads its key from the environment at call time and holds
          no default, and atlas.secrets scans the shipped package for an
          embedded credential. Scene 5 plants one in a temporary file to show
          the check is not vacuous.

Standing in for the designed stack: the in-process EventBus for Redis
Pub/Sub; a local stub endpoint for GPT-4 or a local Llama 3 via Ollama;
atlas.secrets for Pydantic settings' env loading; plain dataclasses for the
Pydantic AgentMessage schema, which atlas.model already provides.

Not implemented: Docker and docker-compose deployment, the optional
Kubernetes manifests and nginx, the 40-45 unnamed L2 workers.
"""
from __future__ import annotations

import argparse
import asyncio
import time
from pathlib import Path
from typing import Any, Mapping

from .. import secrets
from ..agents import Supervisor
from ..audit import AuditSink
from ..budget import Budget, CircuitBreaker
from ..blueprint import Blueprint
from ..console import banner, use_utf8_stdout
from ..bus import EventBus
from ..governor import Governor
from ..healing import GeneralIntelligenceMind, SelfHealingAgent
from ..model import AgentMessage, Risk
from ..policy import Policy
from ..tools import ToolRegistry
from .urdu_language_algorithms import (MindHandler, MindServer, URDU_SAMPLE,
                                       detect_script, discriminate_urdu_arabic,
                                       normalize_text)

#: The eleven agents the source names, by level.
L0 = "SystemOrchestrator"
L1 = ("SearchSupervisor", "ResourceSupervisor", "StudyPatternSupervisor",
      "UrduLanguageSupervisor", "UserInteractionSupervisor")
MONITOR = "ErrorMonitor"
L2 = ("UrduWebScraper", "BookParser", "CourseApiAgent", "OpenResourceAgent")

#: Which capability each named supervisor owns. The source names the
#: supervisors and their domains but never says which worker serves which, so
#: the four named workers are all placed on `resource` - the one domain all
#: four of their names describe. The other supervisors have no named worker.
SUPERVISOR_CAPABILITY = {
    "SearchSupervisor": "search",
    "ResourceSupervisor": "resource",
    "StudyPatternSupervisor": "study_pattern",
    "UrduLanguageSupervisor": "urdu_language",
    "UserInteractionSupervisor": "user_interaction",
}
SUPERVISORS_WITHOUT_A_NAMED_WORKER = (
    "SearchSupervisor", "StudyPatternSupervisor",
    "UrduLanguageSupervisor", "UserInteractionSupervisor")


class LearningWorker(SelfHealingAgent):
    """An L2 worker with the self-error-rectification loop the design states.

    ``_run_task`` and ``_self_heal`` are the two overrides the source names.
    """

    def __init__(self, name: str, bus: EventBus, tools: ToolRegistry,
                 mind: GeneralIntelligenceMind, *, critical_after: int = 1):
        super().__init__(name, bus, heal_after=1, critical_after=critical_after)
        self.tools = tools
        self.mind = mind
        self.completed = 0
        self.heal_plans: list[Any] = []
        self.state = {"tasks_done": 0}

    async def _run_task(self, action: str, args: Mapping[str, Any]) -> Any:
        fn = getattr(self, f"task_{action}", None)
        if fn is None:
            raise ValueError(f"{self.name} cannot perform {action!r}")
        return fn(**dict(args))

    async def _self_heal(self, error: str) -> bool:
        """Consult the mind, then do what it says. Never decide locally."""
        plan = self.mind.analyze_error(
            self.name, error, {"failures": self.failure_count,
                               "completed": self.completed})
        self.heal_plans.append(plan)
        self._log("consulted_the_mind", action=plan.action, source=plan.source)
        if plan.action in ("retry", "fallback"):
            return True
        if plan.action == "reset":
            return self.recover_state()
        # quarantine: healing has not succeeded, so this returns False and the
        # base class takes the agent out of service.
        return False

    async def handle(self, message: AgentMessage) -> AgentMessage | None:
        if message.kind != "task":
            return None
        action = message.payload.get("action", "")
        args = message.payload.get("args") or {}
        reply_to = message.payload.get("reply_to") or message.sender
        try:
            output = await self._run_task(action, args)
        except Exception as exc:  # noqa: BLE001 - the loop the design describes
            error = f"{type(exc).__name__}: {exc}"
            in_service = await self.record_failure(error)
            payload = {"error": error, "in_service": in_service,
                       "critical": self.critical}
            # The source names a dedicated ErrorMonitor agent. A reply
            # addressed to whoever asked would never reach it, so it gets its
            # own copy. Published rather than returned because handle() can
            # only return one message.
            try:
                await self.bus.publish(AgentMessage(
                    kind="error", sender=self.name, recipient=MONITOR,
                    correlation_id=message.correlation_id,
                    parent_id=message.correlation_id, payload=dict(payload)))
            except Exception:  # noqa: BLE001 - monitoring never breaks the worker
                pass
            return AgentMessage(
                kind="error", sender=self.name, recipient=reply_to,
                correlation_id=message.correlation_id,
                parent_id=message.correlation_id, payload=payload)
        self.completed += 1
        self.state["tasks_done"] = self.completed
        self.mark_healthy()
        return AgentMessage(
            kind="result", sender=self.name, recipient=reply_to,
            correlation_id=message.correlation_id,
            parent_id=message.correlation_id,
            payload={"output": output, "action": action, "worker": self.name})

    # -- the concrete tasks the four named workers perform ---------------
    def task_scrape(self, url: str = "lesson-1") -> dict:
        text = normalize_text(URDU_SAMPLE)["normalized"]
        return {"url": url, "text": text,
                "language": discriminate_urdu_arabic(text)["language"]}

    def task_parse(self, line: str = URDU_SAMPLE) -> dict:
        return {"script": detect_script(line)["script"],
                "rtl": detect_script(line)["rtl"],
                "normalized": normalize_text(line)["normalized"]}

    def task_fail(self) -> dict:
        raise RuntimeError("the upstream course API returned 503")


class ErrorMonitor(SelfHealingAgent):
    """The dedicated error-monitoring agent the source names."""

    def __init__(self, name: str, bus: EventBus):
        super().__init__(name, bus)
        self.seen: list[dict] = []

    async def handle(self, message: AgentMessage) -> AgentMessage | None:
        if message.kind == "error":
            self.seen.append({"agent": message.sender,
                              "error": str(message.payload.get("error", "")),
                              "critical": bool(message.payload.get("critical"))})
        return None


class SystemOrchestrator(SelfHealingAgent):
    """L0: global health, load balancing, and agent lifecycle."""

    def __init__(self, name: str, bus: EventBus):
        super().__init__(name, bus)
        self.workers: dict[str, LearningWorker] = {}
        self.results: list[AgentMessage] = []
        self.errors: list[AgentMessage] = []
        self.retired: list[str] = []
        self.dispatches: list[tuple[str, str]] = []

    def enrol(self, worker: LearningWorker, capability: str) -> None:
        worker.capability = capability  # type: ignore[attr-defined]
        self.workers[worker.name] = worker

    # -- load balancing -------------------------------------------------
    def candidates(self, capability: str) -> list[LearningWorker]:
        return [w for w in self.workers.values()
                if getattr(w, "capability", None) == capability
                and not w.critical and w._running]

    def first_fit(self, capability: str) -> str | None:
        """What a non-balancing orchestrator would have picked."""
        pool = self.candidates(capability)
        return pool[0].name if pool else None

    def least_loaded(self, capability: str) -> str | None:
        pool = self.candidates(capability)
        if not pool:
            return None
        return min(pool, key=lambda w: (self.bus.inbox_size(w.name), w.name)).name

    async def dispatch(self, capability: str, action: str,
                       args: Mapping[str, Any] | None = None) -> str | None:
        target = self.least_loaded(capability)
        if target is None:
            return None
        self.dispatches.append((capability, target))
        await self.bus.publish(AgentMessage(
            kind="task", sender=self.name, recipient=target,
            payload={"action": action, "args": dict(args or {}),
                     "reply_to": self.name}))
        return target

    # -- lifecycle ------------------------------------------------------
    async def retire(self, name: str) -> bool:
        worker = self.workers.get(name)
        if worker is None:
            return False
        await worker.stop()
        self.retired.append(name)
        return True

    def health(self) -> dict:
        return {
            "agents": len(self.bus.registered()),
            "workers": len(self.workers),
            "in_service": sum(1 for w in self.workers.values()
                              if w._running and not w.critical),
            "critical": sorted(w.name for w in self.workers.values() if w.critical),
            "retired": list(self.retired),
            "inboxes": {n: self.bus.inbox_size(n) for n in self.workers},
        }

    async def handle(self, message: AgentMessage) -> AgentMessage | None:
        if message.kind == "result":
            self.results.append(message)
        elif message.kind == "error":
            self.errors.append(message)
        return None


class Institute:
    """The eleven named agents, wired as the design describes."""

    def __init__(self, root: Path, echo: bool = False):
        self.root = root
        self.bus = EventBus()
        self.audit = AuditSink(sqlite_path=root / ".atlas" / "audit.sqlite", echo=echo)
        self.budget = Budget(max_steps=1000, max_tool_calls=1000, max_seconds=60.0)
        self.policy = Policy(workspace=root, risk_ceiling=Risk.MEDIUM)
        self.governor = Governor(policy=self.policy, audit=self.audit, echo=echo)
        self.tools = ToolRegistry()
        self.mind_server = MindServer()
        # The key is named, never embedded. GeneralIntelligenceMind reads the
        # environment at call time and holds no default value for it.
        self.mind = GeneralIntelligenceMind(
            base_url=self.mind_server.base_url, model="gpt-4",
            api_key_env="OPENAI_API_KEY", timeout=5.0,
            default_action="quarantine")
        self.orchestrator = SystemOrchestrator(L0, self.bus)
        self.monitor = ErrorMonitor(MONITOR, self.bus)
        self.supervisors: list[Supervisor] = []
        self.workers: list[LearningWorker] = []

    async def start(self) -> None:
        for name in L2:
            worker = LearningWorker(name, self.bus, self.tools, self.mind)
            self.orchestrator.enrol(worker, "resource")
            self.workers.append(worker)

        for name in L1:
            capability = SUPERVISOR_CAPABILITY[name]
            # Only ResourceSupervisor has named workers to route to. The rest
            # route nothing, because the source names no worker for them.
            routes = ({capability: L2[0]} if capability == "resource" else {})
            self.supervisors.append(Supervisor(name, self.bus, routes=routes))

        await self.orchestrator.start()
        await self.monitor.start()
        for supervisor in self.supervisors:
            await supervisor.start()
        for worker in self.workers:
            await worker.start()

    async def stop(self) -> None:
        for worker in self.workers:
            await worker.stop()
        for supervisor in self.supervisors:
            await supervisor.stop()
        await self.monitor.stop()
        await self.orchestrator.stop()
        self.mind_server.stop()
        self.audit.close()

    def named_agents(self) -> tuple[str, ...]:
        return (L0,) + L1 + (MONITOR,) + L2


async def _settle(seconds: float = 0.15) -> None:
    await asyncio.sleep(seconds)





def blueprint() -> Blueprint:
    """What this run promises, declared before it runs.

    Grouped by the governance rule each outcome belongs to, so a rule
    whose scene is skipped shows up as outcomes nobody reached rather
    than as a smaller headline number.
    """
    bp = Blueprint("Blueprint outcomes")
    bp.declare(
        'every named agent is running',
        "the named count matches the catalogue's 11",
        'the unnamed 40-45 workers are absent, not invented',
        'a supervisor with no named worker refuses rather than guessing',
        'L0 dispatches and an L2 worker answers',
        'a runtime exception increments the failure count',
        'the failure invoked _self_heal',
        '_self_heal consulted the LLM rather than deciding locally',
        'a successful heal leaves the agent in service',
        'the ErrorMonitor saw it too',
        'a failed heal marks the agent critical',
        'and the agent clears its running flag, stopping itself',
        'the critical state is logged by the agent itself',
        'the other ten agents keep serving',
        'the platform still answers after losing an agent',
        'a critical agent is removed from the candidate pool',
        'and so is never dispatched to again',
        'the loaded inbox really is loaded',
        'load balancing avoids the loaded worker',
        'and first-fit would not have: the choice is doing work',
        'L0 reports global health across the hierarchy',
        'L0 controls agent lifecycle',
        'no credential is embedded anywhere in the shipped package',
        "the mind holds no key of its own, only the variable's name",
        'the scan catches a credential when one is there',
        'and the finding never quotes the credential it found',
        'a key under an innocuous name is caught by its prefix alone',
        'a key with no recognisable prefix is caught by its name',
        'and stays quiet on prose that merely looks key-shaped',
    )
    return bp

async def run(root: Path, echo: bool, bp: Blueprint) -> Blueprint:
    check = bp.hold

    institute = Institute(root, echo=echo)
    await institute.start()
    orch = institute.orchestrator
    try:
        # ── Scene 1 ─ the eleven named agents ────────────────────────────
        banner("Scene 1 - the eleven agents the source names")
        registered = institute.bus.registered()
        print(f"  L0       {L0}")
        print(f"  L1       {', '.join(L1)}")
        print(f"  monitor  {MONITOR}")
        print(f"  L2       {', '.join(L2)}")
        check("every named agent is running",
              set(institute.named_agents()) <= set(registered),
              f"{len(institute.named_agents())} named, {len(registered)} registered")
        check("the named count matches the catalogue's 11",
              len(institute.named_agents()) == 11,
              "1 L0 + 5 L1 + 1 monitor + 4 L2")
        # The design's 47-52 is not reached, and that is stated rather than
        # papered over with invented names.
        check("the unnamed 40-45 workers are absent, not invented",
              len(institute.workers) == 4,
              "4 named L2 workers instantiated; the rest are undocumented")
        unrouted = [s for s in institute.supervisors if not s.routes]
        check("a supervisor with no named worker refuses rather than guessing",
              sorted(s.name for s in unrouted) == sorted(SUPERVISORS_WITHOUT_A_NAMED_WORKER),
              f"{len(unrouted)} supervisors have no route")

        target = await orch.dispatch("resource", "parse", {"line": URDU_SAMPLE})
        await _settle()
        check("L0 dispatches and an L2 worker answers",
              target is not None and len(orch.results) >= 1,
              f"dispatched to {target}, {len(orch.results)} result(s)")

        # ── Scene 2 ─ rule 1: the self-error-rectification loop ──────────
        banner("Scene 2 - the self-error-rectification loop (rule 1)")
        MindHandler.verdict = {"action": "retry", "reason": "transient upstream error"}
        worker = institute.workers[2]          # CourseApiAgent
        before = institute.mind.calls
        await institute.bus.publish(AgentMessage(
            kind="task", sender=L0, recipient=worker.name,
            payload={"action": "fail", "args": {}, "reply_to": L0}))
        await _settle(0.3)
        print(f"  {worker.name}: failures={worker.failure_count} "
              f"heal_attempts={worker.heal_attempts} "
              f"critical={worker.critical}")
        if worker.heal_plans:
            plan = worker.heal_plans[-1]
            print(f"  plan: action={plan.action} source={plan.source} "
                  f"reason={plan.reason}")
        # Read the logged event, not the live counter: a successful heal
        # resets the counter, so asserting on it after the fact would pass
        # whether or not it ever incremented.
        logged = [e for e in worker.events if e["event"] == "failure"]
        check("a runtime exception increments the failure count",
              len(logged) == 1 and logged[0]["count"] == 1,
              f"logged failure count={logged[0]['count'] if logged else 'none'}"
              f", reset to {worker.failure_count} by the successful heal")
        check("the failure invoked _self_heal",
              worker.heal_attempts >= 1, f"{worker.heal_attempts} attempt(s)")
        check("_self_heal consulted the LLM rather than deciding locally",
              institute.mind.calls > before and bool(worker.heal_plans)
              and worker.heal_plans[-1].from_model,
              f"{institute.mind.calls - before} mind call(s), source='mind'")
        check("a successful heal leaves the agent in service",
              worker._running and not worker.critical,
              "the mind said retry, so the agent kept serving")
        check("the ErrorMonitor saw it too",
              any(e["agent"] == worker.name for e in institute.monitor.seen),
              f"{len(institute.monitor.seen)} error(s) monitored")

        # ── Scene 3 ─ rule 2: a failed heal stops the agent ──────────────
        banner("Scene 3 - a failed heal takes the agent out of service (rule 2)")
        MindHandler.verdict = {"action": "quarantine",
                               "reason": "the agent cannot be trusted to continue"}
        doomed = institute.workers[3]          # OpenResourceAgent
        await institute.bus.publish(AgentMessage(
            kind="task", sender=L0, recipient=doomed.name,
            payload={"action": "fail", "args": {}, "reply_to": L0}))
        await _settle(0.4)
        print(f"  {doomed.name}: critical={doomed.critical} "
              f"running={doomed._running} failed_heals={doomed.failed_heals}")
        events = [e["event"] for e in doomed.events]
        print(f"  its own log: {events}")
        check("a failed heal marks the agent critical",
              doomed.critical, "critical=True")
        check("and the agent clears its running flag, stopping itself",
              not doomed._running, "running=False")
        check("the critical state is logged by the agent itself",
              "critical" in events, "a 'critical' event is in its log")
        survivors = [w for w in institute.workers if w._running and not w.critical]
        check("the other ten agents keep serving",
              len(survivors) == 3 and len(institute.bus.registered()) >= 11,
              f"{len(survivors)} of 4 workers still in service")
        # The rule is worth nothing if the platform cannot still do work.
        orch.results.clear()
        again = await orch.dispatch("resource", "parse", {"line": URDU_SAMPLE})
        await _settle()
        check("the platform still answers after losing an agent",
              again is not None and again != doomed.name and len(orch.results) >= 1,
              f"dispatched to {again}")
        check("a critical agent is removed from the candidate pool",
              doomed.name not in [w.name for w in orch.candidates("resource")],
              f"pool = {[w.name for w in orch.candidates('resource')]}")
        check("and so is never dispatched to again",
              doomed.name not in [t for _, t in orch.dispatches],
              f"{len(orch.dispatches)} dispatches, none to {doomed.name}")

        # ── Scene 4 ─ rule 3: health, load balancing, lifecycle ──────────
        banner("Scene 4 - global health, load balancing, lifecycle (rule 3)")
        healthy = institute.workers[0]         # UrduWebScraper
        other = institute.workers[1]           # BookParser
        # Skew one inbox without letting it drain: publish while it is stopped.
        await healthy.stop()
        for _ in range(5):
            await institute.bus.publish(AgentMessage(
                kind="task", sender=L0, recipient=healthy.name,
                payload={"action": "parse", "args": {}, "reply_to": L0}))
        loaded = institute.bus.inbox_size(healthy.name)
        await healthy.start()
        print(f"  inboxes: {healthy.name}={loaded}  {other.name}="
              f"{institute.bus.inbox_size(other.name)}")
        first = orch.first_fit("resource")
        balanced = orch.least_loaded("resource")
        print(f"  first-fit would pick : {first}")
        print(f"  least-loaded picks   : {balanced}")
        check("the loaded inbox really is loaded",
              loaded >= 5, f"{loaded} queued messages")
        check("load balancing avoids the loaded worker",
              balanced != healthy.name, f"picked {balanced}")
        check("and first-fit would not have: the choice is doing work",
              first == healthy.name and first != balanced,
              f"first-fit={first} vs balanced={balanced}")
        health = orch.health()
        print(f"  health: in_service={health['in_service']} "
              f"critical={health['critical']}")
        check("L0 reports global health across the hierarchy",
              health["agents"] >= 11 and health["critical"] == [doomed.name],
              f"{health['agents']} agents, critical={health['critical']}")
        retired = await orch.retire(other.name)
        check("L0 controls agent lifecycle",
              retired and not other._running and other.name in orch.retired,
              f"retired {other.name}")

        # ── Scene 5 ─ rule 4: credentials live in the environment ────────
        banner("Scene 5 - credentials come from the environment (rule 4)")
        findings = secrets.scan_package()
        print(f"  atlas package scanned: {len(findings)} embedded credential(s)")
        check("no credential is embedded anywhere in the shipped package",
              not findings, f"{len(findings)} findings across atlas/")
        check("the mind holds no key of its own, only the variable's name",
              institute.mind.api_key_env == "OPENAI_API_KEY",
              "reads os.environ at call time")
        # Non-vacuous: the check must be able to fail.
        planted = root / "planted.py"
        fake = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"      # built here, never stored
        planted.write_text(f'client = OpenAI(api_key="{fake}")\n')
        caught = secrets.scan_path(planted)
        planted.unlink()
        print(f"  planted key detected: {caught[0].kind}/{caught[0].name}"
              if caught else "  planted key MISSED")
        check("the scan catches a credential when one is there",
              len(caught) == 1 and caught[0].kind in ("provider", "assignment"),
              "a planted key in a temporary file was found")
        check("and the finding never quotes the credential it found",
              caught and fake not in str(caught[0]),
              "reports file, line and length only")
        # A bare literal under an innocuous name: only the provider-prefix
        # rule can catch this one, so it tests that rule on its own rather
        # than letting the sensitive-name rule cover for it.
        bare = root / "bare.py"
        bare.write_text(f'CONFIG = {{"value": "{fake}"}}\n')
        by_prefix = secrets.scan_path(bare)
        bare.unlink()
        check("a key under an innocuous name is caught by its prefix alone",
              len(by_prefix) == 1 and by_prefix[0].kind == "provider",
              f"{by_prefix[0].name if by_prefix else 'nothing'} matched with no "
              f"sensitive name present")
        # The converse probe: no provider prefix, so only the sensitive-name
        # rule can catch it. Without this, disabling that rule breaks nothing
        # any check would notice.
        opaque = root / "opaque.py"
        unprefixed = "9f8e7d6c5b4a39281706f5e4d3c2b1a0"
        opaque.write_text(f'API_KEY = "{unprefixed}"\n')
        by_name = secrets.scan_path(opaque)
        opaque.unlink()
        check("a key with no recognisable prefix is caught by its name",
              len(by_name) == 1 and by_name[0].kind == "assignment",
              f"{by_name[0].kind if by_name else 'nothing'} matched a "
              f"{len(unprefixed)}-character literal under a sensitive name")
        # And the scanner must stay quiet on text that merely looks key-like.
        # "risk-management" contains "sk-"; a scanner that cries wolf on prose
        # is a scanner nobody runs twice.
        innocent = root / "innocent.py"
        innocent.write_text(
            'TAG = "risk-management-framework-version-two"\n'
            'api_key_env = "OPENAI_API_KEY"\n'
            'NOTE = "keys beginning sk- belong to OpenAI"\n'
            'secret_backend = "atlas.secrets.environment.backend"\n')
        noise = secrets.scan_path(innocent)
        innocent.unlink()
        check("and stays quiet on prose that merely looks key-shaped",
              not noise,
              f"{len(noise)} findings across four false-positive traps")

        return bp
    finally:
        MindHandler.verdict = {"action": "quarantine",
                               "reason": "repeated failures, cannot be trusted"}
        await institute.stop()


def main(argv: list[str] | None = None) -> int:
    # Before anything prints. This run emits Urdu, and a console
    # defaulting to cp1252 cannot encode Arabic script at all - the
    # first such line killed the Windows CI job before any check ran.
    use_utf8_stdout()
    parser = argparse.ArgumentParser(
        prog="urdu-learning",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--echo", action="store_true",
                        help="stream audit rows as they are written")
    parser.add_argument("--workspace", type=Path,
                        default=Path(".urdu-learning-run"))
    parser.add_argument("--blueprint", action="store_true",
                        help="print what the run promises, without running it")
    args = parser.parse_args(argv)

    bp = blueprint()
    if args.blueprint:
        print(bp.listing())
        return 0

    root = Path(args.workspace).resolve()
    root.mkdir(parents=True, exist_ok=True)

    print("Urdu Learning Multi-Agent Platform  (agent-atlas, 2026-04-30)")
    print("11 named agents of a designed 47-52; the unnamed ones are declared, "
          "not invented")
    asyncio.run(run(root, args.echo, bp))
    return bp.report([f"\naudit database: {root / '.atlas' / 'audit.sqlite'}"])


if __name__ == "__main__":
    raise SystemExit(main())
