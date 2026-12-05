"""The catalogued systems that actually run.

``atlas.catalog`` holds all 40 designs. This holds the four with code behind
them, and - more usefully - says for each of their governance rules whether a
mechanism enforces it or whether it is merely written down:

    from atlas import systems

    systems.coverage()
    # {'systems_catalogued': 40, 'systems_runnable': 4,
    #  'rules_catalogued': 265, 'rules_enforced': 19, 'rules_declared_unmet': 2}

    for rule in systems.get("fde-reflex-arc").rules:
        print("+" if rule.implemented else "-", rule.rule)

The point of that second figure is that it is small. 265 governance rules were
designed and 19 are enforced in code. A platform that reported "40 systems,
265 rules" would be describing a catalogue and calling it a runtime.

Each rule's text is checked against the catalogue page it came from, so a
system cannot claim to enforce a rule nobody wrote, nor quietly drop one.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass
from functools import lru_cache

from . import (aurgus_control_plane, fde_reflex_arc, hub_of_agents,
               urdu_language_algorithms, urdu_learning)
from .. import catalog
from ..errors import UnknownSystem

__all__ = ["Mechanism", "RunnableSystem", "coverage", "get", "runnable",
           "slugs"]


@dataclass(frozen=True)
class Mechanism:
    """One governance rule, and what - if anything - enforces it."""

    rule: str
    mechanism: str

    @property
    def implemented(self) -> bool:
        return bool(self.mechanism)


@dataclass(frozen=True)
class RunnableSystem:
    """A catalogued system with code behind it."""

    slug: str
    module: str
    summary: str
    substitutions: tuple[str, ...]
    not_implemented: tuple[str, ...]
    rules: tuple[Mechanism, ...]

    @property
    def catalogued(self):
        """The catalogue page this implements."""
        return catalog.get(self.slug)

    @property
    def enforced(self) -> tuple[Mechanism, ...]:
        return tuple(rule for rule in self.rules if rule.implemented)

    @property
    def unmet(self) -> tuple[Mechanism, ...]:
        """Rules the design states and this implementation does not keep."""
        return tuple(rule for rule in self.rules if not rule.implemented)

    def run(self, argv: list[str] | None = None) -> int:
        """Execute it. Returns the process exit code it would have used."""
        return importlib.import_module(self.module).main(argv or [])

    def blueprint(self):
        """The outcomes its run promises, declared before anything runs.

        Separate from ``rules``: a rule is what the design states, and an
        outcome is a specific thing this implementation demonstrates. One
        rule usually needs several outcomes, and a run that leaves any of
        them unanswered exits non-zero rather than reporting a smaller
        number of checks as a pass.
        """
        return importlib.import_module(self.module).blueprint()


_HUB = RunnableSystem(
    slug="hub-of-agents-data-integrity-layer",
    module="atlas.systems.hub_of_agents",
    summary="Swarm and Particular Hubs pull, validate, fix and push "
            "repository data behind one Charter interface.",
    substitutions=("urllib for libcurl", "zlib.crc32 for zlib",
                   "sqlite3 for sqlite3"),
    not_implemented=("libgit2 commit repair",),
    rules=(
        Mechanism(
            "Data must pass Charter validation (CRC32 checksum, schema, "
            "required fields) before it is pushed to storage.",
            "scoped verifier postcondition on fix_record; the run halts "
            "before push_record"),
        Mechanism(
            "Corrupt payloads are repaired through the fix stage (refetch, "
            "fill defaults, retry) prior to persistence.",
            "fix_record, and the worker's retry of transient failures"),
        Mechanism(
            "Only repositories marked approved are stored in the central "
            "approved-repositories SQLite database.",
            "push_record carries needs_approval=True"),
        Mechanism(
            "A pthread mutex (db_lock) serializes access to the central "
            "database.",
            "push_record is scoped to the storage capability - an access "
            "boundary, not a lock; the runtime serializes steps"),
        Mechanism(
            "Every hub is constrained to the uniform pull/validate/fix/push "
            "Charter interface.",
            "capability scoping per hub, and the tool catalogue"),
    ),
)

_FDE = RunnableSystem(
    slug="fde-reflex-arc-infrastructure",
    module="atlas.systems.fde_reflex_arc",
    summary="Edge Spokes sample host state, autofix locally and escalate to "
            "a Hub that governs but does not execute.",
    substitutions=("http.server for FastAPI", "sqlite3 for Redis",
                   "urllib for httpx", "synthetic telemetry for psutil",
                   "JSON for invariants.yaml"),
    not_implemented=("Rego/OPA policy evaluation", "NATS JetStream",
                     "image signing"),
    rules=(
        Mechanism(
            "Spokes must not depend on the Hub for runtime operation; the "
            "Hub governs and evolves but does not execute, so sites degrade "
            "gracefully instead of failing if it goes dark.",
            "measured with the Hub's socket closed: the Spoke cycle still "
            "succeeds and the event spools; remediation tools are scoped to "
            "the reflex capability, so the Hub can only dispatch"),
        Mechanism(
            "Every Spoke runs a pull-based GitOps reconciliation agent that "
            "fetches desired state on its own schedule.",
            ""),
        Mechanism(
            "Policy-as-code checks, static analysis, and vulnerability "
            "scanning gate every artifact before it enters the distribution "
            "channel.",
            "admit_artifact refuses the cache write, and a scoped "
            "postcondition fails the run"),
        Mechanism(
            "Container images are signed and every artifact carries "
            "provenance metadata (source commit, build timestamp, dependency "
            "manifest).",
            ""),
        Mechanism(
            "Security policies, admission controls, and network segmentation "
            "rules are enforced locally at each Spoke rather than centrally.",
            "the policy gate and verifier run in the Spoke's own process; "
            "nothing consults the Hub to decide"),
        Mechanism(
            "Each Spoke keeps a local artifact cache and does not fetch "
            "images at runtime.",
            "fetch_artifact_at_runtime is on the policy deny list"),
        Mechanism(
            "Remediation rules live as Rego policy files "
            "(policies/remediation.rego) alongside declarative "
            "invariants.yaml, with autofix gated on a local query.",
            "one risk-rated tool per remediation through the policy gate; "
            "reimage_spoke is HIGH and needs approval. Declarative rules "
            "are JSON, not Rego - no Rego is evaluated"),
        Mechanism(
            "Hub event storage is bounded per site via Redis ltrim to the "
            "newest 1,000 events, and logs are retained 30 days searchable / "
            "1 year cold for audit and compliance.",
            "the sqlite ingester trims each site to 1,000 on every write. "
            "Retention tiers are not implemented"),
    ),
)

_URDU_ALGO = RunnableSystem(
    slug="urdu-language-algorithms-multi-agent-platform",
    module="atlas.systems.urdu_language_algorithms",
    summary="One Superintendent backed by an LLM mind, seven domain "
            "supervisors and forty workers on one asynchronous bus.",
    substitutions=(
        "http.server for FastAPI",
        "a local stub endpoint for gpt-4-turbo",
        "the in-process EventBus for Redis Pub/Sub",
        "sqlite3 for the local cache",
    ),
    not_implemented=(
        "machine translation",
        "docker-compose deployment",
    ),
    rules=(
        Mechanism(
            "A self_healing decorator wraps each agent's process method, "
            "capping work at 3 retries with exponential backoff and a "
            "fallback value.",
            "Worker(max_retries=3, retry_delay, retry_backoff=2.0, "
            "fallback) on every worker. The attempt count and the 1:2:4 "
            "backoff ratio are measured on the worker that serves the "
            "request, not on one built for the test, and the fallback is "
            "marked so it cannot pass for a result. Deterministic refusals "
            "return before any retry or fallback runs"),
        Mechanism(
            "Every agent reports errors to the Superintendent Agent, which "
            "drives global healing and coordinates recovery.",
            "every worker's error reply is addressed to the Superintendent, "
            "which counts faults per agent and trips that agent's breaker. "
            "A refusal is not a fault: PolicyDenied, ApprovalRejected and "
            "InvalidArguments are recorded and never sent for a recovery "
            "plan"),
        Mechanism(
            "Error analysis and recovery plans are routed through the LLM "
            "(GeneralIntelligence.analyze_error) acting as a fault-tolerant "
            "system architect.",
            "GeneralIntelligenceMind posts to an OpenAI-compatible "
            "/chat/completions endpoint over a real socket, and the "
            "Superintendent holds no local decision logic. Closing that "
            "socket yields a plan labelled source='default', never "
            "attributed to a model that did not answer. The model behind "
            "the endpoint is a stub, not gpt-4-turbo"),
        Mechanism(
            "recover_state() resets an agent to its last known good state "
            "after repeated failures.",
            "SelfHealingAgent.checkpoint and recover_state, deep-copied so "
            "a later mutation cannot reach backwards into the checkpoint "
            "and make the restore a no-op. Restoring without a checkpoint "
            "refuses rather than inventing state"),
    ),
)


_URDU_LEARNING = RunnableSystem(
    slug="urdu-learning-multi-agent-platform",
    module="atlas.systems.urdu_learning",
    summary="An L0 orchestrator, five named domain supervisors, an error "
            "monitor and four self-healing workers.",
    substitutions=(
        "the in-process EventBus for Redis Pub/Sub",
        "a local stub endpoint for GPT-4 or Llama 3 via Ollama",
        "atlas.secrets for Pydantic settings' env loading",
        "atlas.model dataclasses for the Pydantic AgentMessage schema",
    ),
    not_implemented=(
        "Docker and docker-compose deployment",
        "Kubernetes manifests and nginx",
        "the 40-45 unnamed L2 workers",
    ),
    rules=(
        Mechanism(
            "Every agent runs a self-error-rectification loop: runtime "
            "exceptions increment a failure count and invoke _self_heal(), "
            "which may consult the LLM to retry, fall back, or reconfigure.",
            "SelfHealingAgent.record_failure counts the exception, then "
            "_self_heal routes to GeneralIntelligenceMind.analyze_error. "
            "The logged count is asserted rather than the live counter, "
            "which a successful heal resets"),
        Mechanism(
            "An agent whose _self_heal() fails is logged as critical and "
            "stops itself by clearing its running flag.",
            "go_critical sets critical, clears _running and stops the task. "
            "The other ten agents are asserted to keep serving and the "
            "platform to keep answering, because the rule is worth nothing "
            "if the platform dies with the agent"),
        Mechanism(
            "The L0 SystemOrchestrator performs global health monitoring, "
            "load balancing, and agent lifecycle control across the "
            "hierarchy.",
            "SystemOrchestrator.health, .dispatch (least-loaded of the "
            "candidates that can serve a capability, critical agents "
            "excluded from the pool) and .retire. One inbox is skewed and "
            "first-fit is shown to have picked differently"),
        Mechanism(
            "LLM API credentials are supplied through environment variables "
            "(OPENAI_API_KEY) loaded via Pydantic settings from a "
            ".env.example template rather than hardcoded keys.",
            "the mind reads its key from os.environ at call time and holds "
            "no default, and atlas.secrets scans the shipped package by AST "
            "for an embedded credential. Three probes show the check is not "
            "vacuous: a prefixed key, an unprefixed one under a sensitive "
            "name, and prose that merely looks key-shaped"),
    ),
)

_AURGUS = RunnableSystem(
    slug='aurgus-control-plane',
    module='atlas.systems.aurgus_control_plane',
    summary="A curator agent's skill proposals are swept for credentials, "
            "scored on a held-out set, gated by policy and a human, then "
            "promoted with evidence and rolled back on canary regression.",
    substitutions=('path containment and capability scoping for CELL sandboxes',
                   'append-only JSONL and SQLite for an immutable audit log',
                   'a second held-out pass for oracle or second-model review'),
    not_implemented=('token-per-day budget accounting',
                     'consent, data minimization, bias check and incident disclosure',
                     'routing blocked proposals to a governance-audit MCP server',
                     'the negative-evidence pull request after an auto-rollback'),
    rules=(
        Mechanism(
            'Sessions are created with an explicit capability set and '
            'the tool list is filtered by capability, enforcing least '
            'privilege.',
            'one capability per role and every tool scoped to the roles'
            ' entitled to it, so capability_catalog() IS the filtered '
            'list. The run shows no role seeing all seven tools and '
            'five roles entitled to nothing'),
        Mechanism(
            'A policy engine gates every action with allow / ask / '
            'refuse before execution.',
            'Policy, exercised to all three verdicts in one run - allow'
            ' on MEDIATE, require_approval on promote, deny on the '
            "frozen core. The check reads the audit trail's own "
            "decision words rather than the design's"),
        Mechanism(
            'Execute only inside CELL sandboxes with scoped capability.',
            'workspace containment plus capability scoping. Weaker than'
            ' a CELL: it refuses the request, where a sandbox would '
            'confine the process. The run proves the refusal by letting'
            ' the tool really write when allowed'),
        Mechanism(
            'Every call produces a trace, DAG edge, and immutable audit'
            ' entry retrievable via the audit endpoint.',
            'AuditSink, with executed steps counted against retrievable'
            ' rows. Append-only by construction, not tamper-proof - the'
            ' measurable half'),
        Mechanism(
            'Human approval plus a promotion-request artifact is '
            'required before a skill is promoted (Gate 3).',
            'promote carries needs_approval=True and the approver '
            'writes the promotion-request artifact. The run checks the '
            'artifact exists, names its approver, and that promotions '
            'and approvals are one for one'),
        Mechanism(
            'L1 skills require oracle or second-model review; '
            'L0-adjacent proposals are blocked and routed to '
            'governance-audit MCP for manual review.',
            'a second held-out pass for L1, and L0-adjacent blocked two'
            " ways: the policy's deny_patterns on the arguments, and "
            'tier_permitted on the resolved tier. A candidate named '
            'innocuously proves the tier gate does the work alone. '
            'Routing to governance-audit MCP is not built'),
        Mechanism(
            'The L0 frozen core (constitution, keys, audit root, '
            'disclosure protocol) never evolves; L0 violations block '
            'promotion.',
            'deny_prefixes on edit_core, which the policy evaluates '
            'before it asks anyone, so no approval reaches past it; and'
            ' the L0 tree is hashed before and after the whole run and '
            'compared file by file'),
        Mechanism(
            'Candidates must pass sandboxed evals on a held-out task '
            'set with a positive score delta and a blast-radius '
            'classification before promotion.',
            'eval_cleared, a verifier postcondition on the eval step: a'
            ' non-positive delta or a missing blast class halts the '
            'plan before promote is reached. A candidate scoring -0.034'
            ' is refused there'),
        Mechanism(
            'Per-plugin budgets cap tokens per day and wallclock per '
            'run, resolved during MEDIATE.',
            ""),
        Mechanism(
            'Rollback to any prior version is always available, and '
            'regression in canary triggers auto-rollback plus a '
            'negative-evidence PR.',
            'Checkpoint around the canary: the promoted file is '
            'checkpointed, the canary regresses it, and the restore is '
            'compared byte for byte. The run also shows the bytes '
            'really had changed, so the compare is not vacuous. The '
            'negative-evidence PR needs a network and is not built'),
        Mechanism(
            'The curator agent runs read-only except writing to '
            '_proposals/, and a threat-detection job scans all '
            'proposals.',
            "the curator's only tool is refused outside the workspace, "
            'and atlas.secrets sweeps every proposal by AST before any '
            "is gated. The sweep reports a finding's kind and line, "
            'never its value'),
        Mechanism(
            'Human-override controls, consent, data minimization, '
            'redaction, rate limits, bias check, explainability, and '
            'incident disclosure are mandatory guardrails.',
            ""),
    ),
)

_REGISTRY = (_FDE, _HUB, _URDU_ALGO, _URDU_LEARNING, _AURGUS)


@lru_cache(maxsize=1)
def runnable() -> tuple[RunnableSystem, ...]:
    """The systems with code behind them, ordered by slug."""
    return tuple(sorted(_REGISTRY, key=lambda system: system.slug))


def slugs() -> tuple[str, ...]:
    return tuple(system.slug for system in runnable())


def get(slug: str) -> RunnableSystem:
    """One runnable system by slug."""
    for system in runnable():
        if system.slug == slug:
            return system
    close = [s for s in slugs() if slug.lower() in s]
    raise UnknownSystem(slug, close)


def coverage() -> dict[str, int]:
    """How much of the catalogue's governance is actually enforced."""
    all_systems = catalog.systems()
    return {
        "systems_catalogued": len(all_systems),
        "systems_runnable": len(runnable()),
        "rules_catalogued": sum(len(s.governance) for s in all_systems),
        "rules_enforced": sum(len(s.enforced) for s in runnable()),
        "rules_declared_unmet": sum(len(s.unmet) for s in runnable()),
    }
