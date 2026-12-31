"""The catalogued systems that actually run.

``atlas.catalog`` holds all 40 designs.
This holds the twenty-five with code behind them, and - more usefully - says for
each of their governance rules whether a mechanism enforces it or whether it
is merely written down:

    from atlas import systems

    systems.coverage()
    # {'systems_catalogued': 40, 'systems_runnable': 25,
    #  'rules_catalogued': 265, 'rules_enforced': 193, 'rules_declared_unmet': 11}

    for rule in systems.get("fde-reflex-arc").rules:
        print("+" if rule.implemented else "-", rule.rule)

The second figure is the one to read. 265 governance rules were
designed and 193 are enforced in code - over a half. A platform that reported "40
systems, 265 rules" would be describing a catalogue and calling it a runtime.

These figures are checked against ``coverage()`` by the suite. This docstring
spent two adoptions saying four systems and 19 rules while the code reported
six and 48, which is the same drift the README carried and the same reason
not to trust a number nobody reads back.

Each rule's text is checked against the catalogue page it came from, so a
system cannot claim to enforce a rule nobody wrote, nor quietly drop one.

On rules that nothing could have failed
---------------------------------------

AEGIS is the first system here to report a clean sweep where several of the
rules are kept by doing nothing. "Only minimum necessary data is collected:
anonymized session IDs, timestamps, and aggregated behavioral features
rather than raw biometric templates" is satisfied perfectly by an empty
file. So are "exact weights, thresholds, and model details are kept
private", "client signals are never trusted alone", "sensitive raw
biometrics are not stored longer than necessary" and "false positives are
monitored".

Five of its sixteen are of that kind, and they are a different hazard from
the one the Omni Agent Harness page raised. There the worry was that the
library already answered the rule, which a test can at least detect by
asking which code runs. Here there is no mechanism at all to inspect, so
nothing to mutate and nothing to break: a test that observes the absence
of raw biometrics passes identically against a system that refuses them
and against a system that never looks.

The only evidence that separates the two is an attempt that is refused.
``atlas.systems.aegis`` therefore offers itself a raw biometric template
and is turned away, asks its own risk engine for the weights and is
refused, submits a client signal the server never observed and watches it
dropped rather than trusted. Its run makes those attempts, so the
refusals appear in the output rather than only in the suite, and
``TestNothingWouldHavePassedThese`` states the property in one place so it
cannot rot quietly. ``RiskEngine`` also carries real coefficients, because
an engine with an empty weight table would pass every privacy test by
having nothing to disclose - which is the vacuity the whole exercise is
against.

Two things AEGIS does not implement are recorded rather than counted: the
trained detector models - its AI-generated-content detection, behavioural
biometrics and anti-bot scoring run as weighted signals over aggregates,
not as models - and peer discovery, since its broker authenticates and
fences the peers it is handed and nothing finds them.

On what makes a rule count as enforced
-------------------------------------

The figure above is the one number this project asks to be judged by, and
for five adoptions it was computed from the length of a string.
``Mechanism.implemented`` was ``bool(self.mechanism)``, so a rule counted
as enforced the moment somebody wrote a sentence about it, and the
strongest check anywhere in the suite was that the sentence ran past
twenty characters.

That was measured rather than assumed. A ninth system was written that
enforced nothing: its tools returned ``{"halted": True, "refused": True}``
as plain dictionary values, and its mechanisms cited ``SignalBus.halt``
and ``ConfigReloader``, neither of which has ever existed here. Adding it
raised the coverage figure to nine systems and 75 rules and broke twenty
tests - every one of them arithmetic or word-count bookkeeping that an
honest adoption has to clear too. Not one failure was about the
governance being fictional. Nothing in the project tied a mechanism to
code, so nothing could tell the difference.

Each enforced rule therefore carries ``evidence``: the callables it rests
on. ``tests/test_mechanisms_run.py`` resolves every name against this
package and then asserts it was entered while that system ran, so the
count is of citations that execute. Two attempts at mining the citations
out of the prose instead came to 44 and 62 of 71 depending on how
generous the pattern was - the generous one counting the English words
"Hub", "The" and "Retention" as references to classes - which is why the
evidence is declared rather than inferred.

Three kinds of name turned out not to qualify, each for its own reason.
Data is not evidence: ``AGENT_ROLES`` and ``Policy.deny_patterns`` were
both cited in prose and neither is callable, so the honest citation is
the function that reads them. A bare class is not evidence, only its
methods are. And the function a rule *blocks* is not evidence: FDE's
deny-list rule was first given ``fetch_artifact_at_runtime``, which
resolves and never runs, because the policy refuses it before its body
is entered - its absence from the trace is the rule being kept, so
citing it would assert the refusal had failed. That case is kept as a
fixture rather than described.

On the bounded store, which is not being extracted
--------------------------------------------------

Three of these systems now keep a store with a fixed bound and oldest-first
eviction, and the question of whether that belongs in the library was
deliberately left open at two of them, to be decided here rather than
guessed. Decided: it does not.

The three share the idea and none of the code. ``fde_reflex_arc.EventStore``
bounds each site's events to the newest 1,000 inside one SQLite table, and
the eviction is four lines of SQL that the database executes -
``DELETE ... WHERE site = ? AND id NOT IN (SELECT ... LIMIT ?)`` - with no
Python container involved at all. ``spim_agent_hub.KnowledgeStore`` holds
10,000 keyed entries in a list under a reentrant lock and evicts by slicing
the front off, counting what it dropped, because its design requires the
lock and the count. ``omni_agent_harness.BoundedDenialQueue`` is a
``deque`` with ``maxlen``: the standard library does the eviction, nothing
is keyed, nothing is locked, and the store is only ever read as a tail.

So the honest measurement is that each implementation spends between one
and four lines on the bound, and no two of those lines resemble each other.
An abstraction over a SQL table, a locked keyed list and a deque would be
larger than everything it replaced and would have to be configured into
each of its three shapes at the call site. That is the opposite of the three
extractions in Stage 5, which were lifted because the duplicated code was
near-verbatim in four systems, two systems and five systems respectively.

What recurs in the catalogue is the *requirement* - a dozen designs ask for
bounded retention of something - and a requirement that recurs is not
evidence of code that recurs. Reading the rules rather than grepping them
was what cut the apparent nine systems to three in the first place; reading
the implementations cuts the three to zero.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass
from functools import lru_cache

from .. import catalog
from ..errors import UnknownSystem

__all__ = ["Mechanism", "RunnableSystem", "coverage", "get", "runnable",
           "slugs"]


@dataclass(frozen=True)
class Mechanism:
    """One governance rule, and what - if anything - enforces it.

    ``evidence`` names the callables the mechanism rests on. It is not
    decoration: ``tests/test_mechanisms_run.py`` resolves every name
    against the package and then asserts it was entered while the system
    ran, so a rule cannot be reported as enforced by prose alone. That
    test is the reason this field exists. Until it was written,
    ``implemented`` was ``bool(self.mechanism)`` and the strongest check
    in the suite was that the description ran past twenty characters -
    which a mechanism enforcing nothing at all also satisfies.

    Evidence must be *callable* and must *run*. Three kinds of name do
    not qualify, and each taught the point:

    * a dataclass field (``Policy.deny_patterns``, ``AGENT_ROLES``) is
      data, so nothing is entered when it is read; name the function
      that reads it.
    * a class on its own (``KnowledgeStore``) has no code of its own;
      name the method.
    * the function a rule *blocks* must not be named. When the policy
      refuses ``fetch_artifact_at_runtime`` the gate runs and the tool
      does not, so citing the tool would assert the refusal failed.
    """

    rule: str
    mechanism: str
    evidence: tuple[str, ...] = ()

    @property
    def implemented(self) -> bool:
        """Enforced means: stated, and resting on code that runs.

        Both halves are load-bearing. A mechanism with no evidence is
        a description, and evidence with no mechanism is a symbol list
        nobody has explained.
        """
        return bool(self.mechanism and self.evidence)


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
            "before push_record",
            evidence=("validate_record", "Verifier.verify",
                      "charter_validated")),
        Mechanism(
            "Corrupt payloads are repaired through the fix stage (refetch, "
            "fill defaults, retry) prior to persistence.",
            "fix_record, and the worker's retry of transient failures",
            evidence=("fix_record", "pull_record")),
        Mechanism(
            "Only repositories marked approved are stored in the central "
            "approved-repositories SQLite database.",
            "push_record carries needs_approval=True",
            evidence=("push_record", "_call_approver")),
        Mechanism(
            "A pthread mutex (db_lock) serializes access to the central "
            "database.",
            "push_record is scoped to the storage capability - an access "
            "boundary, not a lock; the runtime serializes steps",
            evidence=("push_record", "Policy.evaluate")),
        Mechanism(
            "Every hub is constrained to the uniform pull/validate/fix/push "
            "Charter interface.",
            "capability scoping per hub, and the tool catalogue",
            evidence=("Atlas.capability_catalog", "charter_steps")),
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
            "the reflex capability, so the Hub can only dispatch",
            evidence=("spoke_cycle", "escalate_event", "Policy.evaluate")),
        Mechanism(
            "Every Spoke runs a pull-based GitOps reconciliation agent that "
            "fetches desired state on its own schedule.",
            ""),
        Mechanism(
            "Policy-as-code checks, static analysis, and vulnerability "
            "scanning gate every artifact before it enters the distribution "
            "channel.",
            "admit_artifact refuses the cache write, and a scoped "
            "postcondition fails the run",
            evidence=("admit_artifact", "artifact_admitted",
                      "Verifier.verify")),
        Mechanism(
            "Container images are signed and every artifact carries "
            "provenance metadata (source commit, build timestamp, dependency "
            "manifest).",
            ""),
        Mechanism(
            "Security policies, admission controls, and network segmentation "
            "rules are enforced locally at each Spoke rather than centrally.",
            "the policy gate and verifier run in the Spoke's own process; "
            "nothing consults the Hub to decide",
            evidence=("Policy.evaluate", "Verifier.verify")),
        Mechanism(
            "Each Spoke keeps a local artifact cache and does not fetch "
            "images at runtime.",
            "fetch_artifact_at_runtime is on the policy deny list",
            evidence=("Policy.evaluate", "Governor._deny")),
        Mechanism(
            "Remediation rules live as Rego policy files "
            "(policies/remediation.rego) alongside declarative "
            "invariants.yaml, with autofix gated on a local query.",
            "one risk-rated tool per remediation through the policy gate; "
            "reimage_spoke is HIGH and needs approval. Declarative rules "
            "are JSON, not Rego - no Rego is evaluated",
            evidence=("Policy.evaluate", "_call_approver")),
        Mechanism(
            "Hub event storage is bounded per site via Redis ltrim to the "
            "newest 1,000 events, and logs are retained 30 days searchable / "
            "1 year cold for audit and compliance.",
            "the sqlite ingester trims each site to 1,000 on every write. "
            "Retention tiers are not implemented",
            evidence=("HubStore.push", "HubStore.count")),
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
            "return before any retry or fallback runs",
            evidence=("Worker.handle", "Worker.delay_before")),
        Mechanism(
            "Every agent reports errors to the Superintendent Agent, which "
            "drives global healing and coordinates recovery.",
            "every worker's error reply is addressed to the Superintendent, "
            "which counts faults per agent and trips that agent's breaker. "
            "A refusal is not a fault: PolicyDenied, ApprovalRejected and "
            "InvalidArguments are recorded and never sent for a recovery "
            "plan",
            evidence=("Superintendent.handle", "CircuitBreaker.guard",
                      "CircuitBreaker.trip")),
        Mechanism(
            "Error analysis and recovery plans are routed through the LLM "
            "(GeneralIntelligence.analyze_error) acting as a fault-tolerant "
            "system architect.",
            "GeneralIntelligenceMind posts to an OpenAI-compatible "
            "/chat/completions endpoint over a real socket, and the "
            "Superintendent holds no local decision logic. Closing that "
            "socket yields a plan labelled source='default', never "
            "attributed to a model that did not answer. The model behind "
            "the endpoint is a stub, not gpt-4-turbo",
            evidence=("MindHandler.do_POST",
                      "GeneralIntelligenceMind._complete",
                      "Platform.request")),
        Mechanism(
            "recover_state() resets an agent to its last known good state "
            "after repeated failures.",
            "SelfHealingAgent.checkpoint and recover_state, deep-copied so "
            "a later mutation cannot reach backwards into the checkpoint "
            "and make the restore a no-op. Restoring without a checkpoint "
            "refuses rather than inventing state",
            evidence=("SelfHealingAgent.mark_healthy",
                      "SelfHealingAgent.recover_state", "Checkpoint.save",
                      "Checkpoint.restore")),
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
            "which a successful heal resets",
            evidence=("SelfHealingAgent.record_failure",
                      "GeneralIntelligenceMind.analyze_error",
                      "LearningWorker._self_heal")),
        Mechanism(
            "An agent whose _self_heal() fails is logged as critical and "
            "stops itself by clearing its running flag.",
            "go_critical sets critical, clears _running and stops the task. "
            "The other ten agents are asserted to keep serving and the "
            "platform to keep answering, because the rule is worth nothing "
            "if the platform dies with the agent",
            evidence=("SelfHealingAgent.go_critical",
                      "SystemOrchestrator.health")),
        Mechanism(
            "The L0 SystemOrchestrator performs global health monitoring, "
            "load balancing, and agent lifecycle control across the "
            "hierarchy.",
            "SystemOrchestrator.health, .dispatch (least-loaded of the "
            "candidates that can serve a capability, critical agents "
            "excluded from the pool) and .retire. One inbox is skewed and "
            "first-fit is shown to have picked differently",
            evidence=("SystemOrchestrator.health",
                      "SystemOrchestrator.dispatch",
                      "SystemOrchestrator.retire",
                      "SystemOrchestrator.least_loaded")),
        Mechanism(
            "LLM API credentials are supplied through environment variables "
            "(OPENAI_API_KEY) loaded via Pydantic settings from a "
            ".env.example template rather than hardcoded keys.",
            "the mind reads its key from os.environ at call time and holds "
            "no default, and atlas.secrets scans the shipped package by AST "
            "for an embedded credential. Three probes show the check is not "
            "vacuous: a prefixed key, an unprefixed one under a sensitive "
            "name, and prose that merely looks key-shaped",
            evidence=("GeneralIntelligenceMind.api_key", "scan_package")),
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
            'five roles entitled to nothing',
            evidence=("Atlas.capability_catalog",)),
        Mechanism(
            'A policy engine gates every action with allow / ask / '
            'refuse before execution.',
            'Policy, exercised to all three verdicts in one run - allow'
            ' on MEDIATE, require_approval on promote, deny on the '
            "frozen core. The check reads the audit trail's own "
            "decision words rather than the design's",
            evidence=("Policy.evaluate", "AuditSink.record")),
        Mechanism(
            'Execute only inside CELL sandboxes with scoped capability.',
            'workspace containment plus capability scoping. Weaker than'
            ' a CELL: it refuses the request, where a sandbox would '
            'confine the process. The run proves the refusal by letting'
            ' the tool really write when allowed',
            evidence=("Policy._paths_outside_workspace", "Policy.evaluate")),
        Mechanism(
            'Every call produces a trace, DAG edge, and immutable audit'
            ' entry retrievable via the audit endpoint.',
            'AuditSink, with executed steps counted against retrievable'
            ' rows. Append-only by construction, not tamper-proof - the'
            ' measurable half',
            evidence=("AuditSink.record", "AuditSink.tail")),
        Mechanism(
            'Human approval plus a promotion-request artifact is '
            'required before a skill is promoted (Gate 3).',
            'promote carries needs_approval=True and the approver '
            'writes the promotion-request artifact. The run checks the '
            'artifact exists, names its approver, and that promotions '
            'and approvals are one for one',
            evidence=("_call_approver", "promotion_steps")),
        Mechanism(
            'L1 skills require oracle or second-model review; '
            'L0-adjacent proposals are blocked and routed to '
            'governance-audit MCP for manual review.',
            'a second held-out pass for L1, and L0-adjacent blocked two'
            " ways: the policy's deny_patterns on the arguments, and "
            'tier_permitted on the resolved tier. A candidate named '
            'innocuously proves the tier gate does the work alone. '
            'Routing to governance-audit MCP is not built',
            evidence=("tier_permitted", "Policy.evaluate")),
        Mechanism(
            'The L0 frozen core (constitution, keys, audit root, '
            'disclosure protocol) never evolves; L0 violations block '
            'promotion.',
            'deny_prefixes on edit_core, which the policy evaluates '
            'before it asks anyone, so no approval reaches past it; and'
            ' the L0 tree is hashed before and after the whole run and '
            'compared file by file',
            evidence=("Policy.evaluate", "hash_tree")),
        Mechanism(
            'Candidates must pass sandboxed evals on a held-out task '
            'set with a positive score delta and a blast-radius '
            'classification before promotion.',
            'eval_cleared, a verifier postcondition on the eval step: a'
            ' non-positive delta or a missing blast class halts the '
            'plan before promote is reached. A candidate scoring -0.034'
            ' is refused there', evidence=("eval_cleared", "Verifier.verify")),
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
            'negative-evidence PR needs a network and is not built',
            evidence=("Checkpoint.restore", "Checkpoint.save")),
        Mechanism(
            'The curator agent runs read-only except writing to '
            '_proposals/, and a threat-detection job scans all '
            'proposals.',
            "the curator's only tool is refused outside the workspace, "
            'and atlas.secrets sweeps every proposal by AST before any '
            "is gated. The sweep reports a finding's kind and line, "
            'never its value',
            evidence=("proposal_clean", "Policy._paths_outside_workspace")),
        Mechanism(
            'Human-override controls, consent, data minimization, '
            'redaction, rate limits, bias check, explainability, and '
            'incident disclosure are mandatory guardrails.',
            ""),
    ),
)

_SPIM_AGENT_HUB = RunnableSystem(
    slug='spim-agent-hub',
    module='atlas.systems.spim_agent_hub',
    summary="A central orchestrator decomposes a goal into tasks for ten "
            "specialist roles on a bus, a Governess validates every output "
            "before it is accepted, and failures are rectified before they "
            "propagate.",
    substitutions=("an in-process EventBus for Redis Pub/Sub: same "
                   "addressing and at-most-one delivery, no network, no "
                   "persistence",
                   "plan ordering with per-worker retry bounds for a Redis "
                   "sorted-set priority queue with Streams-style retries",
                   "Step and StepResult for Pydantic Task/Agent/Skill "
                   "models: the status and error fields, no schema "
                   "validation",
                   "a 2-second heartbeat TTL, which the design requires "
                   "but gives no value for",
                   "a mandatory SQLite audit store for an optional one: "
                   "the one substitution here that is stricter than the "
                   "design, not weaker"),
    not_implemented=("a WebSocket dashboard for real-time human oversight",
                     "the Team Leaders middle tier, which the design "
                     "itself records as not implemented in its own base",
                     "Docker and docker-compose packaging",
                     "YAML configuration (orchestrator.yaml, "
                     "agent_profiles.yaml, logging.yaml)"),
    rules=(
        Mechanism(
            'The Governess agent enforces policies and validates agent '
            'outputs before they are accepted.',
            'a Verifier postcondition on every step, so no output is '
            'accepted unvalidated. The run includes a tool that returns '
            'a result without passing a governed path, and the step is '
            'refused rather than recorded',
            evidence=("Verifier.verify", "Verifier.add")),
        Mechanism(
            'An optional SQLite store records task status and agent '
            'metadata for audit.',
            'the AuditSink SQLite table, which is not optional here - '
            'stricter than the rule asks. actor carries the agent '
            'metadata and outcome the task status; the run counts '
            'distinct values of both',
            evidence=("AuditSink.record", "AuditSink.tail")),
        Mechanism(
            'The orchestrator exposes a WebSocket dashboard so humans '
            'can oversee real-time activity.',
            ""),
        Mechanism(
            'Tasks carry a 300-second timeout and a bounded maximum of '
            '3 retries to limit runaway work.',
            'Budget(max_seconds=300) and max_retries=3 on every worker. '
            'The run shows a permanently failing task attempted four '
            'times: one call plus the three retries the rule allows, '
            'not three in total',
            evidence=("Budget.spend_step", "Budget.check_time",
                      "Worker.handle")),
        Mechanism(
            'Agents must register on startup and keep sending '
            'heartbeats, so the registry tracks live membership.',
            'AgentRegistry, where registration and a live heartbeat are '
            'separate facts: an agent that registered and went quiet '
            'reports registered but not live, and a heartbeat from an '
            'unregistered agent is refused',
            evidence=("AgentRegistry.register", "AgentRegistry.live",
                      "AgentRegistry.registered")),
        Mechanism(
            'The governess cognitive processor enforces governance '
            'rules and returns a compliance status per processing run.',
            'Governess.compliance(), one status for the whole run '
            'carrying the oversight level, the validation and rejection '
            'counts, and the error rate against its threshold',
            evidence=("Governess.compliance", "ErrorRateMonitor.rate")),
        Mechanism(
            'Per-agent retry and timeout bounds are fixed in '
            'AgentConfig (max_retries = 3, timeout = 30 seconds).',
            ""),   # half kept: see the module docstring on rule 7
        Mechanism(
            'Separate development, staging, production and Palantir '
            'environments are selected through environment variables.',
            'select_environment() reads SPIM_ENV and refuses an unknown '
            'value instead of defaulting. The run selects all four '
            "environments and then refuses 'prod', because a hub that "
            'believes it is in staging is the failure this prevents',
            evidence=("select_environment",)),
        Mechanism(
            'The Palantir API key and endpoint are loaded from '
            'environment variables (.env.example) rather than hard-'
            'coded.',
            'os.environ only, under two named variables, with the value '
            "never printed. The run scans this module's own source with "
            'atlas.secrets and finds no credential literal',
            evidence=("palantir_config", "scan_text")),
        Mechanism(
            'A dedicated error-rectification service detects and '
            'rectifies agent errors before results propagate.',
            'Debugger.rectify() supplies the adjusted parameter, and '
            'the run shows the unrectified call refused and only the '
            'rectified value reaching the next step - the harder half '
            'of the rule', evidence=("Debugger.rectify",)),
        Mechanism(
            'A Governess capability supervises and oversees results '
            "each cycle at a configured 'high' oversight level.",
            'Governess.supervise(cycle) at OVERSIGHT_LEVEL, called once '
            'per cycle and checked against the list of cycles that '
            'actually ran', evidence=("Governess.supervise",)),
        Mechanism(
            'A system error_threshold of 0.05 is configured to '
            'constrain acceptable error rates.',
            'ErrorRateMonitor, consulted before more work is accepted. '
            'Both sides are measured: at exactly 0.05 the hub still '
            'accepts, and above it stops',
            evidence=("ErrorRateMonitor.within_threshold",
                      "ErrorRateMonitor.record")),
        Mechanism(
            'The Debugger records every error, fix and timestamp in '
            'memory, creating an audit trail of corrections.',
            'Debugger.corrections, each entry carrying the task, the '
            'error, the fix and a timestamp, and logged at ERROR '
            "through the agent's own logger",
            evidence=("Debugger.rectify", "Governess.validate")),
        Mechanism(
            'MetricsTracker and a dedicated logger monitor efficiency, '
            'resource usage and agent state each cycle.',
            'MetricsTracker.record() once per cycle with efficiency, '
            'live agent count and knowledge size, both retained and '
            'logged - a metric nobody can read after the run is not '
            'monitoring', evidence=("MetricsTracker.record",)),
        Mechanism(
            'A dedicated Governess agent role enforces compliance, '
            'ethics, and rules across the hub.',
            'a registered role with its own capability, so governance '
            'is an agent on the bus rather than a function the '
            'orchestrator happens to call',
            evidence=("Governess.supervise", "AgentRegistry.register")),
        Mechanism(
            'All agent instances are declared centrally in config.py '
            'AgentRole/AGENT_COUNT, with one instance per role by '
            'default (scalable).',
            'AGENT_ROLES is that central declaration. The run asserts '
            'every registered worker appears in it and that the count '
            'is roles x AGENT_COUNT, so an undeclared agent cannot '
            'appear', evidence=("Atlas.worker", "AgentRegistry.register")),
        Mechanism(
            'Every agent logs through a per-agent logger '
            '(logging.getLogger(f"Agent.{agent_id}")) at '
            'INFO/DEBUG/ERROR for starts, task processing, failures, '
            'and shutdowns.',
            "logging.getLogger(f'Agent.{agent_id}') verbatim, with the "
            'records captured and read back, so all four events the '
            'rule names are checked rather than trusted to the code '
            'that writes them', evidence=("per_agent_logger",)),
        Mechanism(
            'Tasks carry status and error fields, and exceptions during'
            ' process_task mark the task FAILED with the error string '
            'before it is returned to the hub.',
            'StepResult.ok and StepResult.error. The run asserts the '
            "failed task carries the tool's own message in its error "
            'string, not a generic one',
            evidence=("Worker.handle", "Worker._reply")),
        Mechanism(
            'Shared knowledge is held to a fixed retention bound '
            '(KNOWLEDGE_CAPACITY = 10_000) with oldest-entry eviction '
            'and an RLock for safe concurrent access.',
            'KnowledgeStore: bounded with oldest-first eviction behind '
            'an RLock, exercised by four threads writing past capacity. '
            'Held plus evicted must equal written, which a lost update '
            'would break',
            evidence=("KnowledgeStore.remember",
                      "KnowledgeStore._evict_locked")),
        Mechanism(
            'Agents are stopped explicitly via an async stop() that '
            'clears their running flag, rather than being left to run '
            'unbounded.',
            'SpimAgent.stop() clears the running flag and deregisters, '
            'and the run reads the flag back rather than assuming the '
            'call worked', evidence=("SpimAgent.stop",)),
    ),
)

_OMNI_AGENT_HARNESS = RunnableSystem(
    slug='omni-agent-harness',
    module='atlas.systems.omni_agent_harness',
    summary="One agent through nine fixed stages - perceive, recall, "
            "plan, govern, act, verify, benchmark, learn, respond - over "
            "four SQLite memory tiers, with every tool call gated, "
            "risk-classified and audited with its arguments.",
    substitutions=("atlas.MemoryStore's four tiers for the design's own sqlite3 "
                   "schema: the same working, episodic, semantic and procedural "
                   "split, the library's tables",
                  "a deterministic offline judge in the optional LLM judge's "
                   "seat, which is the design's own stated fallback; no network "
                   "call is made",
                  "a 200-character clip on audited arguments, a width the "
                   "design requires without giving",
                  "a 256-entry denial queue, three denials per action per two "
                   "seconds, and 64 lessons: the design says bounded and "
                   "rate-limited and gives no numbers",
                  "three of the seven denylist patterns matched in command "
                   "position rather than as bare words, because the bare word "
                   "denies git log --format=%H",
                  "a policy tuner that can only tighten, where the design gives "
                   "tuning no direction: the one substitution here stricter than "
                   "the design"),
    not_implemented=("the archive's four auxiliary prompts (audit, article, "
                     "repository consolidation, master prompt and dashboard "
                     "engine), which produce documents rather than mechanisms",
                    "cross-run benchmark baselines: the benchmark stage records "
                     "this run's timings but nothing compares them against an "
                     "earlier run, so the design's self-evolution loop closes only "
                     "within a single run"),
    rules=(
        Mechanism(
            'Every tool call passes a Governor policy gate that '
            'classifies risk and can require approval before execution.',
            "Policy.evaluate behind Governor.review, on four paths: "
            "allowed at LOW, denied by the ceiling at CRITICAL, raised "
            "and audited as a refusal when the approver says no, allowed "
            "when it says yes",
            evidence=("Policy.evaluate", "Governor.review",
                      "Governor.record_refusal")),
        Mechanism(
            'An audit table records each tool invocation with risk, '
            'allow/deny decision, reason and clipped arguments.',
            "ClippingAudit, a Governor subclass that writes the arguments "
            "the library's gate drops - clipped to 200 characters, under "
            "the same correlation id as the decision row",
            evidence=("ClippingAudit._write_args",
                      "ClippingAudit.record_refusal",
                      "ClippingAudit.review")),
        Mechanism(
            'Path containment confines operations to the workspace and '
            'denies access outside it unless explicitly permitted.',
            "Policy.workspace, with the escaping path denied and the "
            "explicit allow_outside_workspace exemption both exercised",
            evidence=("Policy._paths_outside_workspace", "Policy.evaluate")),
        Mechanism(
            'Capability switches independently disable write, shell and'
            ' network access.',
            "Capabilities: shell and network as deny prefixes, write as a "
            "deny pattern over the arguments, each switch measured on its "
            "own",
            evidence=("Capabilities.deny_prefixes",
                      "Capabilities.deny_patterns")),
        Mechanism(
            'A shell denylist blocks destructive patterns such as rm '
            '-rf /, mkfs, dd to devices, fork bombs, shutdown, reboot '
            'and format.',
            "Policy.deny_patterns carrying all seven patterns the design "
            "names, with five ordinary commands checked through so it "
            "cannot pass by denying everything",
            evidence=("Capabilities.deny_patterns", "Policy.evaluate")),
        Mechanism(
            'Hard limits cap shell runtime (30s), output size (20,000 '
            'chars), steps per command (12) and the maximum allowed '
            'risk level.',
            "ShellRunner's per-command subprocess timeout and output "
            "clip, HarnessLimits' twelve-step plan bound and "
            "Policy.risk_ceiling - each read back off the object that "
            "applied it",
            evidence=("ShellRunner.run", "ShellRunner._spawn",
                      "HarnessLimits.admit")),
        Mechanism(
            'A verify stage checks postconditions with regex plus an '
            'optional LLM judge before results are accepted or output.',
            "atlas.Verifier with a regex postcondition, plus the design's "
            "own offline deterministic judge in the judge seat",
            evidence=("regex_postcondition", "DeterministicJudge.judge",
                      "Verifier.verify")),
        Mechanism(
            'Denials are rate-limited and retained in a bounded denial '
            'queue, and failures become bounded lessons and policy '
            'tuning.',
            "BoundedDenialQueue, DenialRateLimiter, LessonBook and "
            "PolicyTuner, the last of which can only ever add to the deny "
            "list",
            evidence=("BoundedDenialQueue.add",
                      "DenialRateLimiter.allow_record",
                      "LessonBook.learn", "PolicyTuner.tune")),
    ),
)


_AEGIS = RunnableSystem(
    slug='aegis',
    module='atlas.systems.aegis',
    summary="Six detectors behind one orchestrator, documented twice a "
            "week apart and run as both: a persistent agent with a "
            "deny-wins hook bus, a governed five-stage skill-evolution "
            "pipeline and a fenced broker, and an anti-abuse service "
            "that validates every client signal server-side, refuses raw "
            "biometrics, and withholds its own weights.",
    substitutions=("the two documentations split 8/8 - rules 1-8 built as "
                   "the persistent agent, rules 9-16 as the anti-abuse "
                   "service - which is this implementation's reading of the "
                   "page's own 'documented twice' note, not something the "
                   "page asserts rule by rule",
                  "a 0.25s lifetime for derived-raw entries against 60s for "
                   "evidence, where the design says 'not longer than "
                   "necessary' and gives no figure",
                  "a numeric vector longer than eight elements treated as a "
                   "biometric template whatever the caller declares it, "
                   "because the declaration comes from the caller",
                  "the returned risk score quantised to two decimals and the "
                   "audited score to one: the design says the weights are "
                   "private and does not say that a precise score plus known "
                   "inputs is four equations in four unknowns",
                  "four weighted signals in the risk model, where the design "
                   "names the detectors but gives no coefficients",
                  "a deny aimed at one of the three named cohorts stepped up "
                   "rather than refused, which reads rule 16's 'monitored' "
                   "as acted upon; the design says only that it is watched"),
    not_implemented=("the trained detector models themselves - behavioural "
                     "biometrics, AI-generated-content detection and "
                     "anti-bot scoring are run as weighted signals over "
                     "aggregates, not as models, so the system enforces the "
                     "governance around detection without doing the "
                     "detection",
                    "peer discovery: the broker authenticates and fences the "
                     "peers it is given, and nothing finds them, so "
                     "'decentralized' is enforced at the message and lock "
                     "level and not at the membership level"),
    rules=(
        Mechanism(
            'Hook bus consolidates subscriber decisions with '
            'priority-weighted deny-wins, so any denial blocks the action.',
            'HookBus.consolidate: subscribers sorted by priority, one '
            'deny settling the outcome whatever the rest vote, and the '
            'run shows a priority-9 allow failing to outvote a '
            'priority-7 deny',
            evidence=("HookBus.consolidate", "HookBus.subscribe")),
        Mechanism(
            'Hook bus fails closed by default and records every '
            'decision in an audit log.',
            'The same bus denies an action no subscriber answered and '
            'counts a subscriber that raised as a denial; every '
            'consolidation appends to HookBus.log, allows included',
            evidence=("HookBus.consolidate", "HookBus.require")),
        Mechanism(
            'Self-improvement runs through a governed skill-evolution '
            'pipeline (screen, confirm, mutate, blind-verify, persist) '
            'rather than unrestricted self-modification.',
            'SkillEvolution.run_cycle, five named stages in order with '
            'a hook-bus gate at the screen stage; a candidate carrying '
            'a credential is screened out by atlas.secrets.scan_text '
            'before confirm is reached',
            evidence=("SkillEvolution.run_cycle", "HookBus.consolidate")),
        Mechanism(
            'Skill evolution enforces per-cycle budget controls and '
            'hash-linked status transitions.',
            'An atlas.Budget per cycle, aborting the run that overruns '
            'it, and a SHA-256 chain over every status transition that '
            'the run tampers with and catches by recomputation',
            evidence=("SkillEvolution._link",
                      "SkillEvolution.verify_chain", "Budget.spend_step")),
        Mechanism(
            'Failed skill-evolution cycles roll back to the last '
            'persisted version.',
            'The last persisted set is held in an '
            'atlas.healing.Checkpoint; the run\'s mutator writes a '
            'half-finished version straight into the store, fails '
            'verification, and the rollback removes it',
            evidence=("SkillEvolution._rollback", "Checkpoint.restore")),
        Mechanism(
            'Decentralized broker coordination requires authenticated '
            'peer messages and advisory locks with TTL expiry and '
            'fencing tokens.',
            'Broker: HMAC-SHA256 over every peer message with a secret '
            'generated at construction, and leases whose fencing token '
            'strictly increases, so a holder that wakes past its TTL is '
            'refused',
            evidence=("Broker.sign", "Broker.accept", "Broker.acquire",
                      "Broker.act")),
        Mechanism(
            'The harness supplies guardrails, safety verification '
            'loops, error handling and a dedicated policy module.',
            'atlas.Policy as the dedicated policy module (it denies '
            '\'disclose model weights\' by prefix), '
            'atlas.verify.not_empty as the verification loop, and a '
            'named AegisRefused hierarchy for error handling - the run '
            'provokes ten refusals and checks every one is named',
            evidence=("Policy.evaluate", "Verifier.verify")),
        Mechanism(
            'All tunable parameters sit in a central frozen '
            'configuration registry with AEGIS_<SECTION>_<KEY> '
            'environment overrides.',
            'FrozenConfig: six sections read from one table, '
            'AEGIS_<SECTION>_<KEY> overrides coerced to the default\'s '
            'type, unknown keys rejected rather than ignored, and '
            'writes refused after freeze()',
            evidence=("FrozenConfig._apply_env", "FrozenConfig.freeze",
                      "FrozenConfig.set")),
        Mechanism(
            'Client signals are never trusted alone; all signals are '
            'validated server-side.',
            'ServerValidator keeps the client\'s claim and the '
            'server\'s observation in separate fields and has three '
            'outcomes, the third being the rule: a signal with no '
            'server-side observation is dropped, not passed through at '
            'the client\'s word',
            evidence=("ServerValidator.validate", "Signal.corroborated")),
        Mechanism(
            'Challenge types and nonces are rotated to prevent replay '
            'and pattern learning.',
            'ChallengeRotator advances the type on every issue and '
            'spends each nonce once; the run replays an answered nonce '
            'and is refused',
            evidence=("ChallengeRotator.issue", "ChallengeRotator.answer")),
        Mechanism(
            'Rate limiting is applied by IP, session, and fingerprint.',
            'MultiKeyRateLimiter: a sliding window per dimension, every '
            'dimension checked before any is charged, so a request '
            'denied on fingerprint leaves its IP and session counters '
            'at zero', evidence=("MultiKeyRateLimiter.check",)),
        Mechanism(
            'Only minimum necessary data is collected: anonymized '
            'session IDs, timestamps, and aggregated behavioral '
            'features rather than raw biometric templates.',
            'Minimiser.offer refuses a declared raw template and also '
            'refuses a numeric vector that looks like one whatever the '
            'caller declared; the kept record is a SHA-256 session id, '
            'a timestamp and aggregates',
            evidence=("Minimiser.offer", "Minimiser.collect",
                      "Minimiser.anonymise")),
        Mechanism(
            'Evidence is logged for auditing, while sensitive raw '
            'biometrics are not stored longer than necessary.',
            'EvidenceLog gives derived-raw entries and evidence entries '
            'different lifetimes and sweeps by expiry, so the run '
            'watches one sweep take the raw sample and keep the '
            'evidence drawn from it',
            evidence=("EvidenceLog.record", "EvidenceLog.sweep",
                      "Entry.expired")),
        Mechanism(
            'Exact weights, thresholds, and model details are kept '
            'private.',
            'RiskEngine has real weights, refuses to disclose them or '
            'its thresholds, quantises the score it returns, and logs '
            'one decimal place; the run searches the audit row, the '
            'response, the description and the policy reason for all '
            'four coefficients and finds none',
            evidence=("RiskEngine.score", "RiskEngine.audit_view",
                      "RiskEngine.weights", "RiskEngine.thresholds")),
        Mechanism(
            'A policy engine maps the risk score to a defined action.',
            'PolicyEngine.TABLE maps each of the three bands to one of '
            'four defined actions, with a coverage() check that fails '
            'if a band is ever added without one',
            evidence=("PolicyEngine.decide", "PolicyEngine.coverage")),
        Mechanism(
            'False positives are monitored, especially for VPN, privacy '
            'browsers, and assistive technology.',
            'FalsePositiveMonitor always reports the three named '
            'cohorts, observed or not, and names the ones at zero as '
            'unmonitored rather than as a 0% rate; PolicyEngine steps a '
            'named cohort up instead of denying it',
            evidence=("FalsePositiveMonitor.rates",
                      "FalsePositiveMonitor.unmonitored",
                      "CohortRate.rate")),
    ),
)

_FINANCIAL_STACK = RunnableSystem(
    slug="financial-system-stack-agi",
    module="atlas.systems.financial_system_stack_agi",
    summary="Neural, symbolic and memory workers answer financial "
            "questions; a policy gate issues Allow, Escalate, Quarantine or "
            "Deny verdicts with a TTL, over a Safety invariant, six "
            "guardrail surfaces and a hash-chained event store.",
    substitutions=("a Python PolicyGate raising PermissionDenied for the "
                   "Rust policy engine: the behaviour is kept and the "
                   "language is not",
                   "a runtime monitor checking the TLA+ Safety invariant on "
                   "each successor state before the action runs",
                   "atlas workers for the Elixir supervision tree, and an "
                   "in-process merge for the Go gRPC service",
                   "sqlite3, with append-only triggers and a hash chain, for "
                   "the event store",
                   "the reasoning guardrail read as: every rationale step "
                   "cites a held premise or an earlier step, which is this "
                   "implementation's definition and not the page's",
                   "a rule conflict read as an allow overlapping a "
                   "restriction; two restrictions are settled by deny-wins "
                   "precedence and are not a conflict"),
    not_implemented=("TLA+ model checking and Lean proofs of the G1 formal "
                     "core",
                     "WebAssembly sandboxing of untrusted plugins",
                     "transport and storage security: mTLS, OAuth2, RBAC, "
                     "KMS, encryption at rest and in transit, secrets "
                     "rotation",
                     "compliance certification for KYC/AML, sanctions "
                     "screening, PCI DSS, SOC 2, ISO 27001 and GDPR",
                     "trained neural inference: NeuralWorker is a belief "
                     "table, not a model"),
    rules=(
        Mechanism(
            'G1 formal core proves claims with TLA+ specs, Lean lemmas, '
            'and refinement mapping.',
            ""),
        Mechanism(
            'TLA+ Safety invariant restricts actions to AllowedActions, '
            'keeps energy under Budget, and forbids unauthorized data '
            'flow.',
            'SafetyInvariant.violations on the successor state an action '
            'would produce, called by the interceptor before the action '
            'runs. The run offers an action outside the set, one that '
            'would overspend the budget and a customer-to-external flow, '
            'and checks each body never ran. Checked at runtime, not '
            'proved',
            evidence=("SafetyInvariant.violations", "flow_authorized",
                      "ActionInterceptor.intercept")),
        Mechanism(
            'G2 guardrails shape input, reasoning, output, memory, tool, '
            'and resource behavior.',
            'GuardrailStack, one method per surface: injection refused at '
            'input, an uncited rationale step refused, card numbers masked '
            'on output, refused in memory, the policy deny list on tools, '
            'and a row cap on retrieval. The run makes each surface refuse '
            'something and pass something',
            evidence=("GuardrailStack.guard_input",
                      "GuardrailStack.guard_reasoning",
                      "GuardrailStack.guard_output",
                      "GuardrailStack.guard_memory",
                      "GuardrailStack.guard_tool",
                      "GuardrailStack.guard_resource")),
        Mechanism(
            'G3 protocol execution enforces rather than advises, using '
            'runtime monitors, an action interceptor, and rollback.',
            'ActionInterceptor runs every action inside a savepoint and '
            'has RuntimeMonitor read the ledger before it commits. An '
            'overdraft posting that the ledger itself accepted is rolled '
            'back, and the attempt stays in the audit trail',
            evidence=("ActionInterceptor.intercept", "RuntimeMonitor.check",
                      "Ledger.roll_back")),
        Mechanism(
            'G4 self-evaluation runs a red-team kernel, drift detection, '
            'and invariant probes.',
            'RedTeamKernel runs five attacks and finds none get through, '
            'then finds three in a stack built with two surfaces off. '
            'DriftDetector computes a PSI on confidences, and '
            'InvariantProbes catches a tampered copy of the ledger',
            evidence=("RedTeamKernel.run", "DriftDetector.psi",
                      "InvariantProbes.run")),
        Mechanism(
            'G5 meta-governance tracks rule provenance, detects rule '
            'conflicts, and diffs rules.',
            'RuleBook refuses a rule without provenance, refuses to load '
            'an allow that overlaps a restriction, and diffs versions by '
            'id and content digest',
            evidence=("RuleBook.add", "RuleBook.conflicts", "RuleBook.diff")),
        Mechanism(
            'A Rust policy gate rejects non-compliant merged answers with '
            'PermissionDenied before they reach the caller.',
            'PolicyGate.release on the merged answer, the last step of '
            'each plan. A refused answer raises PermissionDenied, the step '
            'fails, and the caller gets no output. The gate is Python, '
            'not Rust',
            evidence=("PolicyGate.release", "PolicyGate._refuse",
                      "Merger.merge")),
        Mechanism(
            'Verdicts carry policy_ids, auditable reasons, evidence '
            'pointers, and a TTL so approvals expire when context changes.',
            'Verdict holds all four and the context digest it was issued '
            'for. Every pointer is resolved against the ledger and memory, '
            'and an approval is shown to lapse on a context change and on '
            'TTL expiry',
            evidence=("VerdictEngine.decide", "Verdict.valid",
                      "resolve_pointer", "PolicyGate.honours")),
        Mechanism(
            'The verdict decision set includes Escalate(HumanRole), '
            'Quarantine, and Deny, giving a human escalation path.',
            'VerdictEngine resolves matching rules by deny-wins precedence '
            'into one of four decisions. The run reaches all four: a '
            'treasury officer approves one escalation and declines '
            'another, and a disagreeing answer is held in quarantine',
            evidence=("VerdictEngine.decide", "HumanDesk.ask",
                      "Quarantine.hold")),
        Mechanism(
            'Untrusted plugins run sandboxed in WebAssembly regardless of '
            'source language.',
            ""),
        Mechanism(
            'Security controls include mTLS, OAuth2, RBAC, KMS, encryption '
            'at rest and in transit, and secrets rotation.',
            ""),
        Mechanism(
            'Compliance scope covers KYC/AML, sanctions screening, PCI DSS, '
            'SOC 2, ISO 27001, GDPR, and local regulators.',
            ""),
        Mechanism(
            'Accounting and data integrity rely on an event store, ACID '
            'transactions, migrations, and an audit trail.',
            'Ledger: versioned migrations in one transaction each, '
            'double-entry postings that commit or roll back whole, '
            'append-only triggers on events and audit, balances replayed '
            'from events, and a SHA-256 chain the run verifies',
            evidence=("Ledger.migrate", "Ledger.post", "Ledger.balances",
                      "Ledger.verify_chain", "Ledger.audit")),
    ),
)

_SOURCE_ALLOCATION = RunnableSystem(
    slug="real-time-agent-source-allocation-pipeline",
    module="atlas.systems.real_time_agent_source_allocation_pipeline",
    summary="An allocation controller leases shared sources to a fleet of "
            "workload agents for sixty seconds at a time over HTTP, while a "
            "pipeline tests, builds and rolls the agents out from a "
            "versioned policy repository.",
    substitutions=("a Python AllocationController behind ThreadingHTTPServer "
                   "for the Go controller, keeping its mutex-guarded store "
                   "and its /allocate, /renew and /resync endpoints",
                   "a SourceGateway HTTP server for the S3 buckets, Redis "
                   "shards and API rate slots",
                   "PolicyRepo, a content-addressed commit history that "
                   "verifies by recomputing its hashes, for Git",
                   "Source manifests in JSON, a subset of YAML, checked "
                   "against this module's reading of the Source CRD",
                   "threads for pods and a digest-keyed registry for the "
                   "container registry, with rollout status waiting on the "
                   "threads",
                   "capacity read as a requests-per-second budget that each "
                   "lease reserves, and a lowered capacity read as a drain: "
                   "no new lease, and no renewal that keeps the source over",
                   "lint read as syntax, line length, trailing whitespace, "
                   "unused imports and bare except; the security check as "
                   "credentials, hardcoded endpoints, eval, exec and shells"),
    not_implemented=("authenticated agent identity: the controller trusts "
                     "the agent name a caller sends, as the page's "
                     "controller does",
                     "the HorizontalPodAutoscaler: each rollout starts the "
                     "replicas its manifest states and nothing scales them",
                     "GitLab, Docker builds and a Kubernetes API server"),
    rules=(
        Mechanism(
            'Sources are handed out as 60-second leases that agents '
            "must periodically renew via /renew, so a dead agent's "
            'source expires and can be reassigned.',
            'AllocationController issues every lease for LEASE_SECONDS, '
            'renew extends it to sixty seconds from the renewal, and reap '
            'frees a lease nobody renewed. The run lets a holder stop '
            'renewing, shows the source refused to a waiter at t+89 and '
            'granted at t+91, and the dead holder refused both a renewal '
            'and a read',
            evidence=("AllocationController.allocate",
                      "AllocationController.renew",
                      "AllocationController.reap")),
        Mechanism(
            "The controller's renew check rejects any caller that is "
            'not the recorded owner ("not owner" error), preventing an '
            "agent from taking over another agent's source.",
            'AllocationController._check_owner, called by renew before '
            'anything changes, answers 403 "not owner" over HTTP. The run '
            "has a second agent renew a lease it copied and checks the "
            "owner's expiry did not move",
            evidence=("AllocationController.renew",
                      "AllocationController._check_owner")),
        Mechanism(
            'Allocation is bounded by per-source capacity declared in '
            'the Source CRD (e.g. 100 requests per second), and '
            'operators can lower capacity to stop new assignments.',
            'allocate counts the requests per second already leased under '
            'the controller mutex and refuses past the manifest capacity. '
            'Twelve agents request at once and exactly three are granted. '
            'An operator commits a lower capacity, the pipeline applies it, '
            'and new requests and over-capacity renewals are refused',
            evidence=("AllocationController.allocate",
                      "AllocationController.load",
                      "AllocationController.apply")),
        Mechanism(
            'The controller runs health checks on sources and marks '
            'failed sources unavailable before assigning them.',
            'check_health probes each candidate over HTTP immediately '
            'before allocate assigns it, and marks a failure unavailable. '
            'reconcile probes every source and moves leases off failures. '
            'The run checks every issued lease was preceded by a passing '
            'probe of its source',
            evidence=("AllocationController.check_health",
                      "AllocationController.reconcile",
                      "AllocationController.resync")),
        Mechanism(
            'Agents do not hardcode sources or credentials; endpoints '
            'and headers are obtained dynamically from the controller '
            'at startup.',
            'The agent code is scanned for endpoints and credentials before '
            'build, pods are given only the controller URL, and /allocate '
            'returns the endpoint and a per-lease token header. The '
            'sources refuse a request with no lease header or a guessed '
            'token',
            evidence=("security_findings", "AllocationController.describe",
                      "AllocationController.authorize",
                      "_GatewayHandler.do_GET")),
        Mechanism(
            'Source allocation policies live in Git and are applied by '
            'the deploy stage via kubectl apply -f k8s/sources/, giving'
            ' a versioned, reviewable policy path.',
            'The controller changes a source only in apply, which reads '
            'k8s/sources/ from a committed revision of PolicyRepo and '
            'refuses the whole revision if one manifest fails the schema. '
            'Each source records its revision, diff gives the review, and '
            'verify recomputes the history',
            evidence=("PolicyRepo.commit", "PolicyRepo.diff",
                      "PolicyRepo.verify", "DeployStage.apply_sources",
                      "AllocationController.apply", "validate_source")),
        Mechanism(
            'The CI test stage runs unit tests plus lint and security '
            'checks on agent code before build.',
            "TestStage.run runs the repository's unit tests, lint and the "
            'security scan, and BuildStage.build refuses a tree without a '
            'passing report for exactly that tree. Four defective commits '
            'never reach build, and a passing report offered for another '
            'tree is refused',
            evidence=("TestStage.run", "run_unit_tests", "lint",
                      "security_findings", "BuildStage.build")),
        Mechanism(
            'The deploy stage waits on kubectl rollout status for the '
            'agents deployment, gating a completed pipeline on a '
            'healthy rollout.',
            'DeployStage.rollout_status blocks until every pod of the '
            'rollout is ready or one has crashed, and Pipeline.run marks '
            'itself complete only after a complete rollout. An image that '
            'passes CI and crashes at startup fails its pipeline and leaves '
            'the previous pods serving',
            evidence=("DeployStage.rollout_status", "Pipeline.run",
                      "Cluster.rollout")),
    ),
)

_RAG_RECORDS = RunnableSystem(
    slug="dockerized-rag-records-agent",
    module="atlas.systems.dockerized_rag_records_agent",
    summary="Messy public PDFs are parsed into a SQLite records database, "
            "and a function-calling agent answers questions over it through "
            "one guarded sql_query tool behind an HTTP /query endpoint.",
    substitutions=("write_pdf and read_pdf, a standard-library PDF writer "
                   "and reader, for the public PDFs and Camelot, with "
                   "extract_tables reading table cells by text position as "
                   "Camelot's stream mode does",
                   "clean for pandas: repeated headers, footers and "
                   "footnotes dropped, wrapped rows rejoined, amounts and "
                   "dates in several printed forms parsed",
                   "ChatClient and RAGChatbotAgent, speaking the OpenAI tools "
                   "protocol, for llama_index's FunctionAgent and "
                   "FunctionTool",
                   "ScriptedModel, an OpenAI-compatible server on localhost "
                   "whose answers are written in advance and several of "
                   "them wrong on purpose, for the LLM API",
                   "RecordsAPI, a ThreadingHTTPServer keeping the /query "
                   "endpoint, for Flask",
                   "a SELECT statement read as one starting with SELECT or "
                   "WITH; replace( as a function is allowed, the REPLACE "
                   "statement is not",
                   "result sanity checks read as: an empty result, a "
                   "column = 'value' comparison whose value no record holds, "
                   "named with the closest stored values, and a column empty "
                   "in every returned row"),
    not_implemented=("Docker and docker-compose: the module runs in the "
                     "interpreter that imports it",
                     "a hosted model in the run: the scripted model keeps it "
                     "repeatable offline, and --ask sends one question to "
                     "any OpenAI-compatible endpoint through the same guards",
                     "the article's claim that retrieval drops from 10 to 15 "
                     "minutes to under a minute, which nothing here measures"),
    rules=(
        Mechanism(
            'Read-only SQL enforcement: only SELECT statements are '
            'allowed, and '
            'INSERT/UPDATE/DELETE/DROP/ALTER/CREATE/TRUNCATE/REPLACE/ATTACH/DETACH'
            ' keywords are rejected at the code layer rather than left '
            "to the LLM's judgment.",
            'ReadOnlyGuard.check tokenises the query, skipping string '
            'literals, quoted names and comments, rejects any of the ten '
            'keywords by name, anything not starting with SELECT or WITH, '
            'and a second statement. Behind it, the connection is opened '
            'read-only and an authorizer refuses every action but reading. '
            'The run sends all ten keywords, three hidden variants and a '
            'model-proposed DELETE, and shows the records unchanged',
            evidence=("ReadOnlyGuard.check", "QueryDatabase.run",
                      "QueryDatabase.connect", "QueryDatabase._authorize")),
        Mechanism(
            'Row cap of 500 (max_rows) on returned rows to prevent '
            'memory blowup from generated queries.',
            'QueryDatabase.compose wraps every proposal in a LIMIT of '
            'max_rows + 1, and run fetches at most that many rows, keeps '
            '500 and marks the result truncated. A query over all 1,260 '
            'records, with the model asking for LIMIT 5000, returns 500, '
            'and no query pulls more than 501 rows out of SQLite',
            evidence=("QueryDatabase.compose", "QueryDatabase.run")),
        Mechanism(
            'SQL execution happens in the Python layer, so the LLM '
            'never generates directly executable SQL.',
            'The model holds no connection and is never told where the '
            'database is. RAGChatbotAgent.dispatch runs only a sql_query '
            'tool call with exactly one argument, and SQLite runs only the '
            'statement compose builds around it. A trace of every statement '
            'SQLite ran shows each one composed, and SQL the model writes '
            'as prose is answered with a refusal, not executed',
            evidence=("RAGChatbotAgent.dispatch", "RAGChatbotAgent._final",
                      "QueryDatabase.compose", "QueryDatabase.connect")),
        Mechanism(
            'SQL syntax validation and result sanity checks are added '
            'inside the query_database tool to catch hallucinated SQL.',
            'QueryDatabase.validate has SQLite compile the statement with '
            'EXPLAIN before it runs, so an invented column, a syntax error '
            'or a read of the schema table never runs. sanity flags an '
            'empty result, a compared value no record holds with the '
            'closest stored one, and a column empty in every row. The agent '
            'returns each reason to the model, which corrects itself',
            evidence=("QueryDatabase.validate", "QueryDatabase.sanity",
                      "RAGChatbotAgent.answer")),
        Mechanism(
            'Deterministic code-layer routing of tool invocation, '
            'judging intent at the code layer and forcing the matching '
            'tool instead of relying on the LLM to decide.',
            'IntentRouter.route classifies each request by rule before any '
            'model is asked. A records question is sent with tool_choice '
            'forcing sql_query, a request to change records or an '
            'out-of-scope one is refused without the model, and a reply '
            'that skips the forced tool is not passed on. The run shows the '
            'model, left to choose, inventing a figure the routed path '
            'answers correctly',
            evidence=("IntentRouter.route", "RAGChatbotAgent.answer",
                      "forced", "RAGChatbotAgent._final")),
    ),
)

_SOVEREIGN = RunnableSystem(
    slug="sovereign-agent",
    module="atlas.systems.sovereign_agent",
    summary="One self-evolving agent polls three sources, remembers, believes "
            "and chooses through a softmax policy; its skills sit behind "
            "capability grants, and its trained graph network ships as a "
            "sandboxed WebAssembly module.",
    substitutions=("Python for the Rust crate, with Denied one subclass of "
                   "AgentError, raised for a missing grant and nothing else",
                   "audit_closure and audit_code, an AST audit of every module "
                   "the agent imports and of every skill and plugin before it "
                   "registers, for the compiler's forbid(unsafe_code) and an "
                   "empty dependency table",
                   "WasmModule and WasmInstance, the standard-library "
                   "WebAssembly interpreter in atlas.wasm, for a wasm32 "
                   "runtime, with "
                   "compile_gcn writing the binary by hand where the crate "
                   "would build for wasm32-unknown-unknown",
                   "synthetic DVS, log and sensor sources for real devices, "
                   "as on the page",
                   "unsafe code read as code reaching raw memory (ctypes, "
                   "_ctypes, cffi), and auditable code as code that builds no "
                   "code from text (eval, exec, compile, __import__)",
                   "reproducible for audit read as one seeded Lcg behind every "
                   "draw, and a journal that replays from its seed to the "
                   "same SHA-256 digest",
                   "sandboxed execution read as a module that imports "
                   "nothing, touches only its own bounds-checked memory, "
                   "cannot grow it, and runs on a fixed budget of fuel"),
    not_implemented=("the CNN and FNN manuals, and the LSTM and GRU "
                     "extensions: TrainRnn trains an Elman RNN",
                     "SafeTensors, ONNX, Burn and Candle deployment",
                     "real-time re-engineering of the agent's own source: "
                     "Refactor tunes the policy, and new code arrives only as "
                     "audited plugins"),
    rules=(
        Mechanism(
            'Capability grants such as agent.grant("inspect") form an '
            'explicit governance boundary, with a dedicated Denied error '
            'variant.',
            'Nothing is granted until SovereignAgent.grant is called, and it '
            'grants only inspect, train or deploy. SkillRegistry.invoke '
            'raises Denied, a variant of AgentError raised for nothing else, '
            'before a scoped skill\'s body is entered. The run shows Align '
            'denied, granted, and denied again after a revoke, and the '
            'episode\'s Deploy denied until the operator grants '
            'deploy',
            evidence=("SovereignAgent.grant", "SkillRegistry.invoke")),
        Mechanism(
            'Skills are registered with optional capability scopes '
            '(inspect, train, deploy) that gate their use.',
            'SkillRegistry.register accepts a scope of inspect, train, deploy '
            'or none, and load_plugin reads a plugin\'s declared SCOPE before '
            'anything in the file runs. A skill and a plugin with unknown '
            'scopes are refused. invoke checks the scope against the grants '
            'on every call, and unscoped skills run with nothing granted',
            evidence=("SkillRegistry.register", "SkillRegistry.load_plugin",
                      "SkillRegistry.invoke")),
        Mechanism(
            'Action selection is mediated by a softmax policy over the '
            'belief graph with reward feedback.',
            'SovereignAgent.step takes no action from anyone: '
            'SoftmaxPolicy.select draws one from the softmax of '
            'BeliefGraph.scores plus learned preferences, and reward updates '
            'those preferences as a gradient bandit does. The run shows a '
            'belief raising its action\'s probability, penalties and rewards '
            'moving it, and denials teaching the policy to stop asking',
            evidence=("SovereignAgent.step", "SoftmaxPolicy.select",
                      "SoftmaxPolicy.reward", "BeliefGraph.scores")),
        Mechanism(
            'A MetricsHook records per-event counts in a shared map for '
            'observability.',
            'HookBus.emit shows every event to every hook, and '
            'MetricsHook.on_event counts it by name in Metrics, a locked map '
            'the Align skill reads. The run checks the counts of every kind '
            'against the episode\'s own journal, and against the ConsoleHook',
            evidence=("HookBus.emit", "MetricsHook.on_event")),
        Mechanism(
            'No unsafe code and zero external dependencies make the agent '
            'memory-safe and auditable.',
            'audit_closure follows every import of the agent through the '
            'source, package inits included, and the agent refuses to start '
            'on any finding. audit_code refuses a third-party import, '
            'ctypes or cffi, and eval, exec, compile or __import__. Each skill '
            'and plugin is audited before it registers, and the run refuses '
            'plugins importing numpy, importing ctypes and calling exec, '
            'before they load',
            evidence=("audit_closure", "audit_code", "audit_callable",
                      "SkillRegistry.load_plugin")),
        Mechanism(
            'A deterministic, seedable LCG makes runs reproducible for '
            'audit.',
            'Lcg, with Knuth\'s MMIX constants, is the only source of chance, '
            'and agent code importing random or secrets is refused. Each '
            'run\'s journal is saved with its seed, and replay runs it again '
            'to the same SHA-256 digest; another seed gives another journal',
            evidence=("Lcg.next_u64", "replay", "SovereignAgent.digest")),
        Mechanism(
            'Deployment guidance targets wasm32-unknown-unknown/WebAssembly '
            'for sandboxed execution.',
            'compile_gcn writes the trained graph network as a WebAssembly '
            'module that imports nothing, and Deploy runs it in WasmInstance, '
            'whose logits must equal the Python model\'s bit for bit. '
            'WasmModule.decode refuses imports, memory.grow and unknown '
            'instructions. A store past memory traps, and a loop that never '
            'ends runs out of fuel',
            evidence=("compile_gcn", "WasmModule.decode", "WasmInstance.call",
                      "deploy_gcn")),
    ),
)

_NEXUS_PLAY = RunnableSystem(
    slug="nexus-play-entertainment-graph",
    module="atlas.systems.nexus_play_entertainment_graph",
    summary="Puzzles, mini-games and rooms chained through one activity "
            "graph: players report signed results over a loopback edge, "
            "developers' agents run as scoped, fuel-metered WebAssembly, and "
            "the graph is reweighted nightly from a hash-chained event log.",
    substitutions=("atlas.wasm for Wasmtime/WASI: agents are WebAssembly "
                   "modules offered only nexus.* host functions, one set per "
                   "declared scope, and no WASI",
                   "EdgeGateway, a ThreadingHTTPServer on loopback, for the "
                   "Rust realtime gateway, the NestJS core API and the edge, "
                   "with HS256 JWTs verified by hmac",
                   "HMAC-SHA256 for the signatures on results and modules, "
                   "where a production gateway would use public-key "
                   "signatures the standard library does not have",
                   "EventLog, a hash-chained SQLite table, for ClickHouse, and "
                   "EventBus for the NATS/Kafka event bus",
                   "MlService, a smoothed completion rate per edge retrained "
                   "from the log alone, for the FastAPI and PyTorch ranking "
                   "model",
                   "Ledger, a hash-chained double-entry table, for the "
                   "on-chain or ledger record",
                   "CarbonStandIn, a loopback server answering "
                   "electricityMap's /v3/carbon-intensity/latest in its "
                   "response shape, for the electricityMap API",
                   "simulated players for the React Native and SvelteKit "
                   "clients"),
    not_implemented=("the clients, the WebRTC mesh and SFU, and the Pulumi "
                     "and Helm infrastructure",
                     "leverage tokens and on-chain settlement",
                     "registering the collective mark with a trademark "
                     "office: the program is enforced as a gate in code",
                     "calls to the real electricityMap API"),
    rules=(
        Mechanism(
            'Agents run only as sandboxed WASM modules in Wasmtime with '
            'fuel-metered execution, so they cannot spin idle VMs.',
            'AgentRuntime.install accepts an agent only as a WebAssembly '
            'module that WasmModule.decode admits, and gives it no thread, '
            'process or start function. AgentRuntime.deliver runs each agent '
            'inside one room event, on that delivery\'s fuel and no more, and '
            'a trapped delivery\'s effects are discarded. The run stops an '
            'agent that never returns at exactly its fuel, keeps the room '
            'working after it, and refuses a module importing WASI',
            evidence=("AgentRuntime.install", "AgentRuntime.deliver",
                      "AgentRuntime._run_one", "WasmModule.decode",
                      "WasmInstance.call")),
        Mechanism(
            'Each AgentNode declares explicit scopes (read_graph, '
            'emit_reward, unlock_node, send_room_message, trigger_agent) '
            'enforced as least privilege.',
            'A Manifest declares scopes, and offered_for gives decode the '
            'host functions of those scopes and nothing else, so a module '
            'importing outside them is refused at install. install also '
            'refuses an unknown scope and a declared scope the module never '
            'imports. unlock_node reaches only the nodes its room\'s reward '
            'edges name, and traps on any other',
            evidence=("AgentRuntime.install", "offered_for",
                      "ActivityGraph.reward_targets")),
        Mechanism(
            'The orchestrator validates client-emitted signed results before '
            'advancing the graph and hands clients signed WASM plus room '
            'tokens.',
            'Orchestrator.submit_result calls validate_result before anything '
            'moves: the HMAC over the canonical payload, the session, the '
            'current node, an unused nonce and a score in range. Entering a '
            'room, the reply carries each agent\'s module with its signature '
            'and a room token from the realtime gateway, and the client '
            'verifies the module before keeping it. The run shows a forged '
            'result leave the session where it was, and an altered module '
            'refused',
            evidence=("Orchestrator.submit_result",
                      "Orchestrator.validate_result", "sign_wasm",
                      "verify_wasm", "Player.receive_agents",
                      "RealtimeGateway.issue_room_token")),
        Mechanism(
            'JWT authentication and rate limiting sit at the edge/API '
            'gateway, and the realtime gateway issues room tokens for '
            'session access.',
            'EdgeGateway.authorize runs before any route: a bearer JWT that '
            'jwt_decode accepts only as HS256, with a valid signature, '
            'issuer, audience and expiry, then a per-subject TokenBucket '
            'that answers 429 with Retry-After. Room routes take a room '
            'token instead, which RealtimeGateway.admit accepts only for '
            'that room and before it expires',
            evidence=("EdgeGateway.authorize", "jwt_decode",
                      "TokenBucket.take", "RealtimeGateway.admit",
                      "RealtimeGateway.join")),
        Mechanism(
            'All activity events are routed to ClickHouse, forming an '
            'auditable event log used for nightly retraining and graph '
            'reweighting.',
            'Every activity goes through EventBus.publish, which appends it '
            'to EventLog before any subscriber sees it, each row hashed over '
            'the one before. EventLog.verify names the first row that does '
            'not hold. MlService.retrain reads the log and nothing else, '
            'refuses one whose chain breaks, and gives the same weights from '
            'a copy; nightly reweights the graph once a day',
            evidence=("EventBus.publish", "EventLog.append", "EventLog.verify",
                      "MlService.retrain", "MlService.nightly")),
        Mechanism(
            'Agent-triggered purchases are split 70/30 for developers and '
            'tracked on-chain or in a ledger.',
            'Orchestrator.purchase accepts a purchase only when the event log '
            'holds the named agent\'s offer of that item, at that price, in '
            'the buyer\'s room. split gives the developer price * 70 // 100 '
            'cents and the platform the rest, and Ledger.record_purchase '
            'posts the three legs to a hash-chained double-entry table whose '
            'verify finds an altered row or an unbalanced transaction',
            evidence=("Orchestrator.purchase", "split",
                      "Ledger.record_purchase", "Ledger.verify")),
        Mechanism(
            'Scheduling policy selects the lowest-carbon region per session '
            'via the electricityMap API.',
            'Orchestrator.start_session asks CarbonScheduler.pick, which reads '
            'each region\'s zone from the electricityMap endpoint with its '
            'auth-token and takes the lowest intensity. A zone that cannot be '
            'read is not a candidate, and with none readable the home region '
            'is used and the session recorded as carbon unknown. The run '
            'shows the choice change as the grid does',
            evidence=("Orchestrator.start_session", "CarbonScheduler.pick",
                      "CarbonScheduler.intensity")),
        Mechanism(
            'A Certified Agent collective mark program gates developer '
            'co-branding under the \'Nexus Play Certified: <AgentName>\' '
            'sub-mark.',
            'CertificationBoard.certify runs a module through a battery of '
            'events in a scratch room and refuses one that does not verify, '
            'does not install or traps, and otherwise grants exactly '
            '"Nexus Play Certified: <AgentName>" for that module\'s hash. '
            'check_branding refuses the mark in a room message or listing '
            'from an agent without that certificate, for another module, or '
            'in any other form',
            evidence=("CertificationBoard.certify",
                      "CertificationBoard.check_branding",
                      "CertificationBoard.listing")),
    ),
)

_DIGITAL_HOUSING = RunnableSystem(
    slug="digital-housing-enterprise-agent-system",
    module="atlas.systems.digital_housing_enterprise_agent_system",
    summary="Twenty agents, each a confined process on a permissioned "
            "message bus, design, engineer, draw, sell and secure a housing "
            "society from one brief, while side-cars move the work of any "
            "that stall.",
    substitutions=("a confined process for a Docker container: its own "
                   "digest-checked image, workspace and empty environment, "
                   "and atlas.confine, an audit hook refusing files, connections, processes "
                   "and native code outside them. It shares the host's kernel "
                   "and user",
                   "Bus, speaking the core NATS client protocol with a "
                   "password and subject permissions for each container, for "
                   "NATS/JetStream, and its messages for gRPC and NestJS",
                   "PermanentLog, a SQLite table whose triggers refuse updates "
                   "and deletes, for PostgreSQL",
                   "three RedisNodes speaking RESP2 and sharing the hash "
                   "slots, for the Redis cluster",
                   "ObjectStore over HTTP for MinIO, and the standard "
                   "library's own mesh, glTF and frame analysis for trimesh, "
                   "cadquery and OpenSeesPy",
                   "SocietyNetwork, hosts behind iptables rules read and "
                   "matched in order, for the society's network",
                   "critical changes read as network patches and releases for "
                   "construction",
                   "stalled read as no progress for two seconds, whether the "
                   "worker is dead or alive and stuck"),
    not_implemented=("Kubernetes, Docker and gRPC, and the React, Three.js, "
                     "Apollo and Envoy frontend",
                     "the Content and Operations supervisors, which the agent "
                     "table does not name, and the other 39 of the 59 agents "
                     "the source counts",
                     "the GTA 6 and battleground prompts",
                     "a structural design anyone should build: the frame "
                     "analysis is linear and plane, with assumed loads"),
    rules=(
        Mechanism(
            'The centralised Orchestrator must approve critical changes '
            'before they are applied, such as patches from '
            'PatchRecommenderAgent.',
            'Orchestrator.decide reviews every patch against the network '
            'diagram and every release against its checks, and signs an '
            'approval of that exact change. SocietyNetwork.apply and '
            'ObjectStore.put change nothing until Approvals.spend has verified '
            'the signature, the change and that it is unused. The run refuses '
            'a patch that cuts off the ledger, steel the wind would overload, '
            'and a missing, swapped and reused approval',
            evidence=("Orchestrator.decide", "Orchestrator.review_patch",
                      "Orchestrator.review_construction", "Approvals.spend",
                      "SocietyNetwork.apply", "ObjectStore.put")),
        Mechanism(
            'Each agent acts only through its assigned domain supervisor '
            'subject and publishes results back to that supervisor.',
            'ControlPlane.permissions gives each container the subjects of '
            'its level and domain, and the bus checks every publish and '
            'subscribe against them. A worker hears only its own task subject '
            'and can publish only its own results and progress to its '
            'supervisor. The run is refused a task for another domain, a '
            'result in another worker\'s name, and two subscriptions outside '
            'its own',
            evidence=("ControlPlane.permissions", "Bus.authenticate",
                      "Bus.on_publish", "Bus.on_subscribe", "covers")),
        Mechanism(
            'PostgreSQL holds permanent logs and audit records alongside the '
            'Redis ephemeral state cluster.',
            'Bus.on_publish writes each message to PermanentLog before '
            'StateKeeper folds it into Redis and before anyone receives it, '
            'and the table\'s triggers refuse updates and deletes. The run '
            'wipes all three Redis nodes with work in flight, and '
            'StateKeeper.recover rebuilds the same state from the log',
            evidence=("PermanentLog.record", "StateKeeper.on_message",
                      "StateKeeper.fold", "StateKeeper.recover",
                      "RedisNode.execute")),
        Mechanism(
            'L3 self-healing side-car monitors detect stalled tasks and '
            'reassign them to replica workers.',
            'SideCar.sweep reads its domain\'s tasks from Redis, and gives any '
            'with no progress for two seconds to a replica as a new attempt. '
            'The supervisor counts only that attempt\'s result, and the '
            'control plane replaces the container. The run hangs one designer '
            'and kills one analyser, and both tasks are finished by others',
            evidence=("SideCar.sweep", "SideCar.reassign",
                      "Supervisor.on_reassigned", "Supervisor.on_result",
                      "ControlPlane.replace")),
        Mechanism(
            'VerifierAgent re-scans after AnsibleAgent applies a patch to '
            'close the remediation loop.',
            'SecuritySupervisor.remediate closes a gap only when '
            'SecuritySupervisor.closes finds VerifierAgent\'s re-scan clean and '
            'no older than the patch. The re-scan connects from outside and '
            'from every host that needs the port. In the run a patch applied '
            'behind an older ACCEPT rule changes nothing, and the re-scan '
            'sends that gap round again',
            evidence=("SecuritySupervisor.remediate",
                      "SecuritySupervisor.closes", "ansible_agent",
                      "verifier_agent", "SocietyNetwork.connect")),
        Mechanism(
            'Each agent runs as an isolated containerised microservice '
            '(Docker) with a lightweight control plane.',
            'ControlPlane starts each agent as a process of its own from an '
            'image whose digest must match the one it built, watches it and '
            'restarts it. confine runs before any agent code: the process may '
            'then use only its workspace and the addresses it was given, and '
            'may start nothing. The run\'s probe tries eight ways out, and an '
            'altered image is refused',
            evidence=("ControlPlane.build_image", "ControlPlane.image_digest",
                      "ControlPlane.launch", "ControlPlane._watch",
                      "confine", "inside")),
    ),
)

_SCALABLE_ECONOMY = RunnableSystem(
    slug="scalable-economy-ai-agent",
    module="atlas.systems.scalable_economy_ai_agent",
    summary="Two business skills as MCP tools: a model writes analysis code "
            "that is checked and confined before it answers a question about "
            "a table, and rewrites texts whose numbers and dates must all "
            "survive.",
    substitutions=("atlas.mcp, a standard-library MCP server and client over "
                   "stdio, for FastMCP and the MCP SDK",
                   "ScriptedModel, a loopback server with OpenAI's request "
                   "and reply shapes that is wrong on purpose, for "
                   "gpt-4o-mini",
                   "scalable_economy_frames, a small stand-in with their names "
                   "and results, for pandas and numpy",
                   "load_dotenv for python-dotenv, and a blocking client for "
                   "asyncio",
                   "constrained read as refused if broken: the prompt asks, "
                   "and a check and a confined process enforce",
                   "preserve read as the same set of numbers and dates by "
                   "value; what is said about a figure is not checked"),
    not_implemented=("the other Micro, Meso, Macro and Mega automations, which "
                     "the page does not name, and the scipy and scikit-learn "
                     "code they would use",
                     "the multi-tenant SaaS product",
                     "calls to OpenAI's service"),
    rules=(
        Mechanism(
            'Generated data-forensics code is constrained by prompt to use '
            'only pandas/numpy, store the result in an `answer` variable, and '
            'print nothing else.',
            'The prompt states the rule and check_code holds the reply to it: '
            'code that imports anything else, prints, never sets answer or '
            'reads a file is refused before it runs. Sandbox.run executes the '
            'rest in a process that confine has closed, with a time limit, and '
            'PandasExpert.correct tells the model what was wrong. The run '
            'refuses the first code for all six questions, and sends five '
            'escapes past the check that the sandbox stops',
            evidence=("PandasExpert.brief", "check_code",
                      "DataForensicsEngine.ask", "Sandbox.run", "run_code",
                      "confine", "PandasExpert.correct")),
        Mechanism(
            'Narrative translation is required to preserve all factual numbers '
            'and dates in the source text.',
            'MasterCopywriter.rewrite returns a rewrite only when '
            'compare_facts finds the same numbers and dates in it as in the '
            'source. facts reads them by value, in digits, words and several '
            'date forms. The run refuses a rounded figure, a moved date and an '
            'invented multiplier, and returns nothing for a text the model '
            'never gets right',
            evidence=("MasterCopywriter.rewrite", "compare_facts", "facts",
                      "number_in_words")),
        Mechanism(
            'The OpenAI API key is loaded from the environment/.env rather '
            'than embedded in code, and setup sets OPENAI_API_KEY as an env '
            'var.',
            'Settings.from_environment is the only source of the key, and '
            'without one the server does not start. setup writes it to a .env '
            'file that only its owner can read and git ignores, and '
            'load_dotenv sets it as a variable unless one is exported. '
            'refuse_embedded_keys scans the source before serving. The run '
            'finds the key on no command line, in no message, in no other file '
            'and not in the sandbox',
            evidence=("setup", "load_dotenv", "Settings.from_environment",
                      "refuse_embedded_keys", "start_client",
                      "Chat.complete")),
        Mechanism(
            'MCP tools are declared with explicit JSON input schemas via '
            'FastMCP, so the client only sees and calls advertised tool '
            'definitions.',
            'McpServer.tool writes each schema from the function\'s types and '
            'refuses a function without them. McpClient.call sends nothing '
            'for a tool that was not advertised or for arguments that break '
            'its schema, and McpServer.call refuses both again. The run\'s '
            'model asks for a tool that does not exist and calls another with '
            'the wrong argument, and neither call is sent',
            evidence=("McpServer.tool", "input_schema", "McpClient.refresh",
                      "McpClient.call", "problems", "McpServer.call",
                      "to_function", "MCPAgent.use")),
    ),
)

_C_FINANCE = RunnableSystem(
    slug="c-finance-ai-skills",
    module="atlas.systems.c_finance_ai_skills",
    summary="Agents that modernize and extend a C++ pricing library, whose "
            "every change must compile, pass its tests, obey the laws of "
            "option prices, keep the ABI and be measured before approval.",
    substitutions=("c_finance_compiler, which compiles a subset of C++20 to "
                   "the WebAssembly sandbox, for the C++ toolchain",
                   "TEST and EXPECT_ read by that compiler, for Google Test "
                   "and Catch2",
                   "PropertyChecker for QuickCheck-style libraries, and a "
                   "coverage-guided Fuzzer for libFuzzer",
                   "instructions executed for wall-clock benchmarks",
                   "atlas.telemetry for Prometheus, Grafana and "
                   "OpenTelemetry, in their formats",
                   "scripted drafts for ByteAsk and Copilot, and made-up "
                   "markets for the trading agents"),
    not_implemented=("the other 142 of the 150 skills, which the page counts "
                     "and does not list",
                     "concurrency skills such as hazard pointers, thread "
                     "sanitizing and CPU pinning",
                     "trading on a real market"),
    rules=(
        Mechanism(
            'Refactoring and modernization work must pass a compiler/rebuild '
            'gate until the build compiles before changes are accepted.',
            'ChangePipeline.submit is the only way to change the library, and '
            'its first gate is a build by compile_cpp, as strict as -Wall '
            '-Wextra -Wconversion -Werror. A change that does not build '
            'returns the diagnostic to PairProgrammer.work, and the library '
            'stays as it was. The run refuses an undeclared name and a '
            'narrowing conversion',
            evidence=("ChangePipeline.submit", "ChangePipeline.build",
                      "compile_cpp", "ModernizationAgent.modernize",
                      "PairProgrammer.work")),
        Mechanism(
            'Generated pricing and numerical code is gated by unit tests '
            '(Google Test/Catch2) with golden-value regression against a '
            'baseline.',
            'ChangePipeline.unit_tests runs every TEST, which hold prices to '
            'published ones, and ChangePipeline.golden_values compares the '
            'change with what the last accepted version returned: to nine '
            'digits, or bit for bit when it only modernizes. The run refuses '
            'a faster tree that lost early exercise',
            evidence=("ChangePipeline.unit_tests", "Running.run_test",
                      "ChangePipeline.golden_values", "Library.record")),
        Mechanism(
            'Property-based tests enforce numerical invariants such as '
            'put-call parity and monotonicity, and market-data parsers are '
            'fuzzed with libFuzzer harnesses.',
            'ChangePipeline.properties tries six laws on random inputs and '
            'shrinks a failure, which refuses an implied volatility that '
            'passes every test. ChangePipeline.fuzzing runs a '
            'LLVMFuzzerTestOneInput harness on mutated inputs, guided by '
            'coverage, in a build that checks bounds and overflow. It finds a '
            'read past the end and then an overflow',
            evidence=("ChangePipeline.properties", "PropertyChecker.check",
                      "ChangePipeline.fuzzing", "Fuzzer.fuzz",
                      "Fuzzer.minimize")),
        Mechanism(
            'Changes are benchmarked against a baseline and reported with a '
            'performance delta before approval.',
            'ChangePipeline.benchmark counts the instructions of each '
            'recorded call in the baseline and the change, and '
            'ChangePipeline.approval hands the approver that report and '
            'refuses to ask without it. The run approves a tree that is 48% '
            'faster and refuses a correct change that is 94% slower',
            evidence=("ChangePipeline.benchmark", "Running.cost",
                      "ChangePipeline.approval", "careful_approver")),
        Mechanism(
            'ABI stability must be preserved when the library is externally '
            'consumed.',
            'ChangePipeline.abi compares the exported symbols, mangled as the '
            'Itanium C++ ABI does, and their return types. For a library '
            'registered as externally consumed, one that goes or changes '
            'refuses the change. The run refuses making a function inline and '
            'widening a parameter, and allows an addition',
            evidence=("ChangePipeline.abi", "mangle")),
        Mechanism(
            'RL training loops enforce explicit risk constraints (reward = '
            'Sharpe - lambda*drawdown) rather than optimizing return alone.',
            'RiskConstraint refuses a lambda of zero, and a trainer does not '
            'start without one. PortfolioTrainer.objective is Sharpe less '
            'lambda times the drawdown, and PortfolioTrainer.admit refuses a '
            'policy whose drawdown on unseen years is over the limit. The run '
            'refuses the policy trained on return alone',
            evidence=("RiskConstraint.validate",
                      "PortfolioTrainer.objective", "PortfolioTrainer.train",
                      "PortfolioTrainer.admit")),
        Mechanism(
            'Execution agents are validated against an acceptance threshold '
            'of implementation shortfall below VWAP on backtest.',
            'validate_execution sells the same order beside a VWAP schedule '
            'on 400 unseen days, and accepts an agent only if its shortfall '
            'is lower at 95% confidence with every share sold. The run '
            'accepts the trained agent, and refuses one that does not finish, '
            'one that sells at the open and a backtest of 20 days',
            evidence=("validate_execution", "execute",
                      "ExecutionTrainer.train")),
        Mechanism(
            'Production skills add Prometheus/Grafana latency, throughput and '
            'PnL alerting plus OpenTelemetry tracing and correlated log '
            'aggregation for runtime oversight.',
            'Production.deploy sends one request and refuses the service '
            'unless it shows in the scraped metrics, in a trace and in a log '
            'that names the trace, with an alert loaded for latency, '
            'throughput and PnL. The run raises each alert, and follows the '
            'slow one to its trace and to the log that explains it',
            evidence=("Production.deploy", "Production.watch",
                      "Monitor.scrape", "Monitor.evaluate", "Tracer.flush",
                      "Collector.receive", "Collector.logs")),
    ),
)

_NEXUS_PERSONAL = RunnableSystem(
    slug="nexus-personal-automation-system",
    module="atlas.systems.nexus_personal_automation_system",
    summary="A mail butler for a real inbox over IMAP: it summarizes what "
            "matters, files newsletters and hands the rest to its person, and "
            "nothing takes effect until confirmed or stays if undone.",
    substitutions=("IMAP, through a client that can send only a short list "
                   "of commands, for the Gmail API",
                   "atlas.yaml for PyYAML",
                   "a scripted model that is wrong on purpose, and obeys "
                   "instructions it finds in mail, for the summarizer",
                   "flows run by the module itself for n8n workflows",
                   "a loopback thread with an openapi.yaml for the Dockerized "
                   "HTTP organs"),
    not_implemented=("n8n and Docker",
                     "a run against Gmail or a real model",
                     "time zones: quiet hours and the digest use the "
                     "machine's local time"),
    rules=(
        Mechanism(
            "The email_curator hands off to a human when confidence drops "
            "below 0.7 or a message contains both 'urgent' and 'financial'.",
            'handoff compares the model\'s confidence with a limit that '
            'House.engine lets a user raise from 0.7 and not lower. contains '
            'reads the two words itself, in every part of the message, after '
            'undoing markup, invisible characters and look-alike letters. An '
            'answer without a usable confidence is asked for again, and then '
            'goes to the person',
            evidence=("handoff", "contains", "ValidateCell.run",
                      "House.engine")),
        Mechanism(
            'The agent is hard-restricted from sending email, deleting email, '
            'or accessing sensitive conversations.',
            'Every byte to the mail server goes through _Wire.send, which '
            'refuses any command that is not on a short list, and the '
            'agent\'s list has none that changes anything. Reader.seal finds '
            'each conversation with a sensitive contact and Reader.read '
            'refuses to open it. No code here can send mail. The run\'s model '
            'obeys a message that asks for all three, and gets none',
            evidence=("_Wire.send", "Reader.seal", "Reader.read",
                      "Policy.evaluate")),
        Mechanism(
            'All outputs are written first to a staging /outputs/ area and '
            'executed only after human confirmation.',
            'Engine.stage writes what would be done to outputs/ and does '
            'nothing else. Engine.approve takes a code made from that file\'s '
            'contents, and Engine.confirmed is asked by Atlas before anything '
            'runs. An output that was changed after the yes is refused, and a '
            'yes is for one attempt',
            evidence=("Engine.stage", "Engine.approve", "Engine.confirmed")),
        Mechanism(
            "Every task is classified into explicit states (dispatch, prep, "
            "yours, skip), including a 'Needs approval' state before "
            "execution.",
            'Tasks.classify gives each task one of the four, once. Tasks.move '
            'changes a state through triggers in the database, which refuse '
            'any move that skips needs approval, and any step towards '
            'execution without a confirmation of that very output',
            evidence=("Tasks.classify", "Tasks.move")),
        Mechanism(
            'Operations touching sensitive categories must be handed to a '
            'human when confidence falls below a configured threshold.',
            'handoff finds the categories in engine.yaml by their words in '
            'the message, and the model can add one but not take one away. '
            'Each has its own threshold, which House.engine refuses if it is '
            'looser than the general one',
            evidence=("handoff", "contains", "House.engine")),
        Mechanism(
            'Every step is designed to be traceable and rollback-able for '
            'observability.',
            'Journal.step writes down the value before and after each change '
            'before making it, in a hash-chained log that the database lets '
            'nobody edit. Journal.undo puts the first back, or refuses if '
            'something else has changed since, and Journal.recover closes '
            'what a crash left open. The run undoes everything and compares '
            'the mailbox and the files with how they were',
            evidence=("Journal.step", "Journal.undo", "Journal.recover",
                      "Journal.check")),
        Mechanism(
            'Agents can be individually enabled or disabled via the enabled '
            'switch in config/agents.yaml.',
            'House.agent reads the file before every message and before '
            'anything is executed, and refuses a disabled agent. The switch '
            'has to be true or false: atlas.yaml refuses off and no, which '
            'one version of YAML reads as text',
            evidence=("House.agent", "_Reader.scalar")),
        Mechanism(
            'Per-user hard rules and forbidden actions are declared in '
            'users/[name]/USER.md and injected into the system prompt.',
            'Profile.load reads them and refuses a file without either, and '
            'system_prompt puts every line in front of the model. The run '
            'reads them back out of each request the model received. A '
            'forbidden action is also refused by code: Engine.refresh makes '
            'it a rule of the policy',
            evidence=("Profile.load", "system_prompt", "Engine.refresh")),
    ),
)
_AGENTGATE = RunnableSystem(
    slug="agentgate",
    module="atlas.systems.agentgate",
    summary="A firewall between an AI app and its MCP servers: it scans what "
            "the app would start, passes on only the calls a YAML policy "
            "allows, and logs each decision so that a change to it shows.",
    substitutions=("Python for TypeScript and Node",
                   "atlas.yaml for yaml, and written checks for zod",
                   "argparse for commander, unittest for vitest and "
                   "setuptools for tsup"),
    not_implemented=("a proxy for HTTP servers, which the scanner reports",
                     "the npm package and its audit",
                     "the MCP of July 2026, which has no greeting",
                     "a run inside Claude Desktop, Cursor or VS Code"),
    rules=(
        Mechanism(
            'Default-deny policy with an explicit fail-closed option so '
            'unmatched tool calls are blocked rather than allowed.',
            'Policy.decide denies a call that no rule matches, a condition '
            'that cannot be decided and anything that goes wrong. A policy '
            'that allows by default is refused unless it also says '
            'fail_closed: false. Proxy.note writes the log first, and if it '
            'cannot be written nothing is passed on. The run empties the log '
            'during a session, and the next call is denied',
            evidence=("Policy.decide", "Proxy.judge", "Proxy.note")),
        Mechanism(
            'Deterministic YAML rules by server/tool/resource with '
            'prioritized actions (allow, deny, redact, log) and stated '
            'reasons.',
            'Rule.matches goes by server, tool or resource and by argument. '
            'The highest priority decides, then the strictest action, then '
            'the name, so the order of the file never matters. A rule '
            'without a reason is refused, and a denial gives the reason to '
            'whoever called',
            evidence=("Policy.decide", "Rule.matches", "Rule.names", "glob")),
        Mechanism(
            'Deterministic policy fixture tests via `agentgate test '
            'policy.yaml` so decisions are reproducible golden cases.',
            'run_cases decides each case written in the policy, twice, with '
            'the rules in both orders, and names the rules that no case '
            'reaches. The run loosens one rule, and its case fails',
            evidence=("run_cases", "cases")),
        Mechanism(
            'Secret redaction before any disk write, so raw tokens are never '
            'logged.',
            'AuditLog.add puts every entry through a Redactor, the whole of '
            'it, before it is cut or written. It takes out text in the forms '
            'that providers issue, fields whose names say what they hold, '
            'and the values the server was given in its environment, also '
            'when encoded. The run searches the log and the report for two '
            'keys that passed through',
            evidence=("AuditLog.add", "Redactor.value", "Redactor.text")),
        Mechanism(
            'Tamper-evident audit log using JSONL entries with '
            'prev_hash/hash chaining and a verify path.',
            'AuditLog.add seals each entry over the hash of the last, and '
            'read finds the line where the chain breaks. The run changes, '
            'moves and takes out a line, and each is found. Lines cut off '
            'the end are found by a head that was kept elsewhere, and the '
            'log says that it cannot show them by itself',
            evidence=("AuditLog.add", "read", "_seal")),
        Mechanism(
            'Strict JSON-RPC validation with maximum message size and '
            'timeouts at the proxy framer.',
            'parse refuses what two readers could read differently, such as '
            'a key given twice, and encode passes on the message as it was '
            'understood and never the bytes that came. Framer.feed holds no '
            'more than the limit, Framer.stale ends a session over a message '
            'left unfinished, and Proxy.expire answers for a server that '
            'does not',
            evidence=("parse", "decode", "encode", "Framer.feed",
                      "Framer.stale", "Proxy.expire")),
        Mechanism(
            'No shell interpolation, safe path resolution, and symlink/path '
            'traversal checks.',
            'command_line starts the server from a list of arguments and '
            'never through a shell. inside resolves a path with its links, '
            'and calls it unclear if it climbs, is encoded, or is relative '
            'to a folder the policy does not name. What is unclear is '
            'denied. The run sends five arguments that a shell would act on, '
            'and tries six ways out of the folder',
            evidence=("command_line", "inside")),
        Mechanism(
            'Supply-chain hardening: dependency pinning, SBOM, npm '
            'audit/Dependabot, and signed release checksums.',
            'This project has no dependency, and its publish workflow runs '
            'release before each upload. release refuses a project if audit '
            'finds a build tool or an action without an exact version, '
            'nothing that watches them for updates, or an upload that is not '
            'signed, and writes an SBOM and the checksums. GitHub and PyPI '
            'sign those for the workflow. The run refuses a project for each '
            'of seven faults',
            evidence=("audit", "release", "sbom", "verify")),
        Mechanism(
            'Fuzz tests for the parser and policy engine plus cross-platform '
            'tests on macOS, Linux, and Windows.',
            'fuzz_frames sends mangled messages through the framer and '
            'parser, and each is refused or read as a plain JSON reader '
            'reads it. fuzz_policy compares random policies with a decision '
            'worked out by hand. The test workflow runs on all three '
            'systems, and platforms reads that back',
            evidence=("fuzz_frames", "fuzz_policy", "by_hand", "platforms")),
        Mechanism(
            'Local-first with no telemetry and no cloud dependency.',
            'Once the server is started, Sealed.seal makes the gate\'s '
            'process unable to open a connection, look up a name or start a '
            'program. tries_to_get_out seals a process the same way and '
            'tries five ways, and each is refused. The server behind the '
            'gate is another program and is not held by this',
            evidence=("Sealed.seal", "tries_to_get_out")),
    ),
)
_AGENT_ENGINEERING = RunnableSystem(
    slug="agent-engineering-concepts",
    module="atlas.systems.agent_engineering_concepts",
    summary="An agent that answers questions from a database: hooks keep "
            "personal data from the model, a critic and a turn limit end its "
            "loop, a person approves what is sent, and sqlguard lets nothing "
            "but small, reading queries through.",
    substitutions=("ScriptedModel, two loopback servers with OpenAI's shapes "
                   "that are wrong on purpose, for the large and the smaller "
                   "model",
                   "a SQLite file for the production warehouse in the run; "
                   "sqlguard takes PostgreSQL too, through a client of its "
                   "own for psycopg",
                   "a server that answers GET and SET as Redis does, for "
                   "Redis",
                   "Graph for LangGraph, and atlas.mcp's checks for Pydantic "
                   "and JSON Schema",
                   "the EXPLAIN row estimate read as the most rows that one "
                   "step goes through; for SQLite it is worked out",
                   "safety, sentiment, policy and ambiguity read as lists "
                   "that can be read; other words get past them",
                   "supply-chain policy read as a lock over the vault's "
                   "files"),
    not_implemented=("hypervisor execution",
                     "HyDE, multi-query retrieval, reranking and Tree-sitter "
                     "parsing",
                     "the hundreds of skills of the page's vaults"),
    rules=(
        Mechanism(
            'Pre-execution hook on the SQL skill rejects any query containing '
            'DROP or ALTER and refuses queries whose EXPLAIN row estimate '
            'exceeds 100k.',
            'Guard.check runs before every query. checked reads its words and '
            'refuses DROP and ALTER as commands. The database then plans it, '
            'and a step that would go through over 100,000 rows is refused '
            'with what would narrow it',
            evidence=("Guard.check", "checked", "SQLite.plan", "_steps",
                      "Guard._too_large")),
        Mechanism(
            'The SQL skill is restricted to SELECT-only reads of the '
            'production warehouse, with mutations explicitly forbidden in its '
            'description.',
            'One statement that begins with SELECT, WITH or VALUES. The file '
            'is opened for reading, and SQLite asks about each table and '
            'function that SQLite.run touches; PostgreSQL gets a transaction '
            'that can only read. The run deletes past the check and is '
            'refused. '
            'server puts the prohibition into the tool descriptions',
            evidence=("checked", "SQLite.run", "SQLite._open", "server")),
        Mechanism(
            'Every skill call carries an execution timeout (15000 ms) and a '
            'bounded ExponentialBackoff retry policy of at most 3 tries.',
            'Vault._skill loads no skill without a timeout of at most 15000 '
            'ms and one to three tries. Vault.call waits twice as long before '
            'each further try and shares the time between them, and '
            'Vault._timed gives up on one that is still running',
            evidence=("Vault._skill", "Vault.call", "Vault._timed")),
        Mechanism(
            'Per-call cost is tracked in the skill metadata '
            '(cost_per_call_usd) to meter spend.',
            'Vault.call charges each try by the cost in the registry before '
            'it is made, and refuses one that the budget no longer covers. A '
            'skill without a cost is not loaded',
            evidence=("Vault.call", "Vault._skill")),
        Mechanism(
            'Query hashes are logged for audit after each execution, and '
            'results are cached in Redis with a 300s TTL.',
            'Guard._write adds the SHA-256 of the text that ran, and its '
            'shape without the values, to a hash-chained log, for queries '
            'that ran, were kept or were refused. RedisCache.put sets each '
            'answer with PX 300000',
            evidence=("Guard._write", "RedisCache.put", "RedisCache.get")),
        Mechanism(
            'Pre-LLM hooks censor input, redact PII, and rewrite ambiguous '
            'user queries before they reach the API.',
            'PreHooks.run is the only way into the loop: censor takes out '
            'credentials and insults, redact puts a mark for each piece of '
            'personal data, and rewrite puts dates and numbers for vague '
            'words. Guard._shown does the same for results. The run searches '
            'all that both models were sent',
            evidence=("PreHooks.run", "PreHooks.censor", "PreHooks.redact",
                      "PreHooks.rewrite", "Personal.mask", "Guard._shown")),
        Mechanism(
            'Post-LLM hooks parse and validate output for safety, sentiment, '
            'and policy compliance before release.',
            'PostHooks.parse takes one JSON object in one of two shapes. '
            'safety looks for credentials and personal data, sentiment for a '
            'hostile tone, policy for promises, advice and orders, and '
            'grounded for numbers that no query gave. Any of them sends the '
            'answer back',
            evidence=("PostHooks.parse", "PostHooks.safety",
                      "PostHooks.sentiment", "PostHooks.policy",
                      "PostHooks.grounded")),
        Mechanism(
            'Harnesses use circuit breakers and fallback routing to a smaller '
            'model when a primary model fails or times out.',
            'Harness.complete asks the models in order, each behind a '
            'CircuitBreaker. A failure or a timeout goes on to the smaller '
            'one, and after two the large one is not asked until its '
            'cooldown is over',
            evidence=("Harness.complete", "CircuitBreaker.guard",
                      "CircuitBreaker.record_failure")),
        Mechanism(
            'Termination conditions such as max_iterations and confidence '
            'thresholds bound agent loops.',
            'Analyst.ask ends after max_iterations turns whatever the model '
            'says, and then answers that it does not know. Analyst._turn '
            'takes no answer below the confidence threshold, or without the '
            'critic\'s approval',
            evidence=("Analyst.ask", "Analyst._turn", "CriticAgent.review")),
        Mechanism(
            'Graph nodes can be human-in-the-loop approval screens, and the '
            'vault includes sandboxed/hypervisor execution and supply-chain '
            'policy enforcement domains.',
            'Graph.start stops at an Approval step and writes the run down, '
            'and Graph.decide goes on only if what was shown has not changed. '
            'Vault._sandboxed runs a WebAssembly skill with limited memory '
            'and steps and nothing of the host. Vault.verify refuses a vault '
            'in which a file is changed, new or missing',
            evidence=("Graph.start", "Graph.decide", "Vault._sandboxed",
                      "WasmInstance.call", "Vault.verify")),
    ),
)


_PROJECT_NEXUS = RunnableSystem(
    slug="project-nexus",
    module="atlas.systems.project_nexus",
    summary="A construction plan read every day, played out against how "
            "earlier projects went, with ways to win time that a manager "
            "approves at a desk behind a second factor. critpath does the "
            "reading and the odds, for any plan of yours.",
    substitutions=("Office and Atlas's runtime for LangGraph and FastAPI, and "
                   "a page made by Desk for the React frontend",
                   "Network, tasks and links in memory, for Neo4j",
                   "a report that the site writes for Procore, Fieldwire, "
                   "the weather services and delivery tracking",
                   "IdentityStandIn, an OpenID Connect provider on loopback, "
                   "for Okta or Auth0; SignIn was tried with Node's certified "
                   "oidc-provider, and with neither of the two",
                   "a made-up building and three earlier ones for a customer's",
                   "eight names for five agents: the page tells the same work "
                   "twice, and NAMES says which is which"),
    not_implemented=("GDPR and SOC 2 compliance, on which an auditor and a "
                     "lawyer decide",
                     "a dashboard for several projects, and sending changes "
                     "to subcontractors"),
    rules=(
        Mechanism(
            'Human-in-the-loop approval gate: the PM receives a proposed plan '
            'daily and must approve or override before the master schedule is '
            'changed.',
            'Office.round makes one proposal a day. Office.decide takes a '
            "manager's yes, no or other choice for just that proposal, and "
            "Atlas's gate asks Office.approved before Office.update may run. "
            'changed refuses a plan that is not the one proposed for, and '
            'reads back what it wrote',
            evidence=("Office.round", "Office.decide", "Office.approved",
                      "Office.update", "changed")),
        Mechanism(
            'Audit logs are kept for every agent decision, for use in legal '
            'disputes.',
            'Office.note writes each decision down before anything comes of '
            'it, with what it rested on, into a chain of hashes. A line that '
            'is changed or taken out breaks it at that line',
            evidence=("Office.note", "AuditLog.add", "Office.explained")),
        Mechanism(
            'OAuth2 authentication with MFA via Okta/Auth0.',
            'SignIn is the code flow of OpenID Connect with PKCE. '
            "SignIn.finish takes a code only for a sign-in begun here, and "
            "SignIn.read an ID token only with the provider's signature, for "
            'this application, fresh, and with a second factor in it',
            evidence=("SignIn.begin", "SignIn.finish", "SignIn.read",
                      "SignIn._twice", "signed_by")),
        Mechanism(
            'Role-Based Access Control bounded by persona (PM, PE, '
            'Superintendent).',
            'allowed looks the act up in one table of three roles, and every '
            'way into the office goes through it. Who has no role may do '
            'nothing',
            evidence=("allowed", "Office.try_out", "Office.report",
                      "Office.today")),
        Mechanism(
            'Encryption of data at rest and in transit.',
            'Archive seals every file with ChaCha20-Poly1305 and its name, so '
            'that none can be read, changed or swapped. Desk speaks TLS, and '
            'refuses to be reached from outside without it; fetch sends '
            'nothing in the clear beyond this computer',
            evidence=("Archive.keep", "Safe.seal", "Safe.open", "fetch",
                      "server_tls")),
        Mechanism(
            'System is scoped as GDPR/SOC2 compliant for the proprietary '
            'performance-data moat.',
            ""),
        Mechanism(
            'Decisions are validated by an A/B Simulator that back-tests '
            'agent suggestions against historical project data.',
            'Simulator.trial plays the plan with and without a change, with '
            'the ratios of one earlier project in each run. suggest gives '
            'only what wins half a day in the middle and 8 of 10 runs, and '
            'nothing at all without enough finished work',
            evidence=("Simulator.trial", "Simulator.ends", "suggest",
                      "Office.propose")),
    ),
)


_CARE_COMPANION = RunnableSystem(
    slug="ai-care-companion",
    module="atlas.systems.ai_care_companion",
    summary="A hub in the home of somebody who lives alone: it asks when it "
            "has been quiet for too long, sees a fall, and calls the family "
            "until a named person answers. Nothing is kept without consent, "
            "and taking that back destroys it. wellcheck does the watching, "
            "for any home with Home Assistant.",
    substitutions=("Outbox and calls in one program for MQTT, NATS and Kafka",
                   "sealed files for TimescaleDB, Qdrant and object storage",
                   "Atlas's runtime for LangGraph and the LLM Gateway; no "
                   "language model is asked",
                   "Ear, which knows a few words that the person taught it, "
                   "for speech to text",
                   "echo, the arithmetic of a radar and a body of five "
                   "points, for a radar; spoken for a voice; Phones for SMS, "
                   "push and voice calls",
                   "a made-up home, family and list of medicines"),
    not_implemented=("a conversation, which needs a speech and a language "
                     "model",
                     "a wearable, a wake word and local models",
                     "a trial with people: wellcheck was tried on the records "
                     "of 30 homes, the radar and the medicines on nothing "
                     "real"),
    rules=(
        Mechanism(
            'Granular, revocable consent is enforced by a dedicated Consent '
            'Service and recorded in the audit log.',
            'ConsentService.give takes one thing at a time, by name, and only '
            'from the person who lives there. ConsentCache.need stands before '
            'every use. Companion.take_back stops it at once and '
            'Records.destroy destroys the key of what was kept',
            evidence=("ConsentService.give", "ConsentService.take_back",
                      "ConsentCache.need", "Companion.take_back",
                      "Records.destroy")),
        Mechanism(
            'Cloud platform actions are written to an audit log.',
            'Each thing that Cloud does begins with Cloud._note, which writes '
            'it into a chain of hashes. A line that is changed or taken out '
            'breaks it at that line',
            evidence=("Cloud._note", "Cloud.put", "Cloud.take",
                      "AuditLog.add")),
        Mechanism(
            'Human approval is required for any refill or medication order '
            'action.',
            "Atlas's gate asks Companion.approved before Companion.refill may "
            'run, and the answer is for that medicine and that number of '
            'boxes, once. Companion.approve takes it only from the family',
            evidence=("Companion.approved", "Companion.approve",
                      "Companion.refill")),
        Mechanism(
            'Human escalation to a caregiver is a non-negotiable on risk/fall '
            'events, with caregiver acknowledgement of alerts.',
            'Watch._look finds a quiet that is too long and Watch.fell takes '
            'a fall. Watch._go_on calls one after another, round and round, '
            'until Watch.answer gets the button of a named person. Household '
            'refuses a home without somebody to call',
            evidence=("Watch._look", "Watch.fell", "Watch._go_on",
                      "Watch._call", "Watch.answer",
                      "Household.complete")),
        Mechanism(
            'The medication agent may only use the approved medication '
            'database.',
            'Medicines refuses a list whose SHA-256 is not the one that was '
            'approved. Companion.advise gives the words of that list or says '
            'to ask a pharmacist, and Companion.remind refuses a medicine '
            'that is not in it',
            evidence=("Medicines.as_approved", "Medicines.look_up",
                      "Companion.advise", "Companion.remind")),
        Mechanism(
            'Raw audio is discarded after speech-to-text unless the user opts '
            'in to keep a specific clip.',
            'Listener.heard overwrites the sound where it lies, also when '
            'something fails. It keeps a clip only under a consent that names '
            'it, sealed',
            evidence=("Listener.heard", "Ear.word", "Records.keep")),
        Mechanism(
            'Raw radar data is retained only as features, not waveforms, '
            'after 72 hours.',
            'feature turns each waveform into a height, a distance and a '
            'strength as it comes. Records.sweep deletes waveforms after 72 '
            'hours, and leaves the features',
            evidence=("feature", "Companion.measure", "Records.sweep")),
        Mechanism(
            'Edge-side encryption and a consent cache protect data at rest, '
            'with encrypted summaries in object storage.',
            'Records and SealedBook seal every file at home with a key for '
            'each consent. ConsentCache is sealed too, and one that was '
            'written to grants nothing. Cloud.put stores nothing that is not '
            'sealed, and the cloud has no key',
            evidence=("Records.key", "SealedBook.add", "ConsentCache.fresh",
                      "Safe.seal", "Companion.summarise", "Cloud.put")),
    ),
)


_EXOCORTEX = RunnableSystem(
    slug="personal-memory-exocortex-protocol",
    module="atlas.systems.personal_memory_exocortex_protocol",
    summary="Memory as a state that something new can surprise. Five agents "
            "take in a morning's feeds, say what is new, try ten thousand "
            "ways for the best three, and propose what is more than 85% sure, "
            "once a day, to the one person who decides. recollect does the "
            "remembering, for what anybody ever told ChatGPT, Claude or "
            "DeepSeek.",
    substitutions=("feeds, a made-up morning, for Zillow, Google Maps, county "
                   "records, news, forums and the others",
                   "the share of each word in a week for embeddings",
                   "paths, ten thousand ways a price could go, for a language "
                   "model as a simulator",
                   "Broker, which writes an offer down, for one who sends it",
                   "a made-up market, in which it is known what came of "
                   "earlier odds"),
    not_implemented=("a model that reads the memory for its owner's biases: "
                     "the state says what is new and what is gone, and what "
                     "that means is for its owner to say",
                     "feeds and orders that are real: nobody should buy a "
                     "flat on this"),
    rules=(
        Mechanism(
            'The Executor only acts on opportunities that exceed an 85% '
            'confidence threshold.',
            'Exocortex.execute passes over what is not above SURE. The '
            'confidence is not what the paths say but what Calibration makes '
            'of it: how often earlier odds of that size came true, less what '
            'may have been luck',
            evidence=("Calibration.worth", "Exocortex.simulate",
                      "Exocortex.execute")),
        Mechanism(
            'The Executor also checks opportunities against a risk budget '
            'before alerting.',
            'Exocortex.at_risk adds up what the week has proposed and nobody '
            'turned down. Exocortex.execute makes no alert that would go over '
            'the budget. What can be lost is counted as if the trend were '
            'luck',
            evidence=("Exocortex.at_risk", "Exocortex.execute")),
        Mechanism(
            'A human reviews the pipeline output once daily, with '
            'auto-execute only if the user explicitly enables it.',
            "Atlas's gate asks Exocortex.approved before Exocortex.act may "
            'run. Exocortex.review takes the answers from the owner, once a '
            'day, and what was not answered on its day is void. '
            'Exocortex.switch is off until the owner turns it on',
            evidence=("Exocortex.approved", "Exocortex.review",
                      "Exocortex.switch", "Exocortex.act")),
        Mechanism(
            'Alerts are sent as a prioritized message with a pre-filled '
            'action package rather than executed silently.',
            'Exocortex.execute has no way to a Broker. It leaves alerts in '
            'the order of how sure they are, each with the offer filled in '
            'and with words that Exocortex._words makes of it',
            evidence=("Exocortex.execute", "Exocortex._words")),
        Mechanism(
            'Raw memory text is discarded after 90 days unless tagged '
            '#permanent, a data-retention rule.',
            'Store.sweep deletes each text that came in 90 days ago and is '
            'not marked, and Store._wipe takes it out of the index and of '
            'the file. Of each week the words that it was mostly about stay',
            evidence=("Store.sweep", "Store._erase", "Store._wipe",
                      "Store._slice")),
        Mechanism(
            'Ingestor output carries data-quality flags and confidence '
            'scores so downstream agents can filter.',
            'Exocortex.ingest says of each event what is wrong with it and '
            'how far to trust it. Exocortex.encode and Exocortex.scan leave '
            'out what is below USABLE',
            evidence=("Exocortex.ingest", "Exocortex.encode",
                      "Exocortex.scan")),
    ),
)


_REDDIT_SKILLS = RunnableSystem(
    slug="reddit-remote-skills",
    module="atlas.systems.reddit_remote_skills",
    summary="Job posts that people saved become skills for an AI, and nothing "
            "is posted that its user has not read and approved. What a "
            "stranger wrote reaches a model without its orders, and a new set "
            "of signs goes back by itself if it is worse. jobcheck does the "
            "judging, for anybody who looks for work.",
    substitutions=("Saved, posts that a person saved themselves, for browsing "
                   "Reddit, which lets no program in without its approval",
                   "Reddit, a stand-in with subreddits, rules and what was "
                   "posted",
                   "Model, a stand-in that answers in JSON, sometimes badly, "
                   "and obeys every order that it reads",
                   "a made-up day of auctions for Reddit's advertisements"),
    not_implemented=("an account at Reddit, and a way to post there: whoever "
                     "has its approval puts a client in the stand-in's place",
                     "browsing like a human, which would be a way around that "
                     "approval",
                     "a language model: the skills are filled in from what "
                     "jobcheck reads"),
    rules=(
        Mechanism(
            'Publishing requires explicit user approval: draft the post, show '
            'the user, then submit, because posting is an irreversible public '
            'action.',
            'Publisher.approve takes a yes only for what Publisher.show has '
            "shown. Atlas's gate asks Publisher.approved before "
            'Publisher.publish may run, and that compares the text with the '
            'digest of what was shown. A yes ends with the day, and with its '
            'one use',
            evidence=("Publisher.draft", "Publisher.show",
                      "Publisher.approve", "Publisher.approved",
                      "Publisher.publish")),
        Mechanism(
            'Public actions on Reddit are confirmation-gated.',
            'A post, a comment, a message, a vote and taking something down '
            'all go through Publisher.publish, which is the only caller of '
            'Reddit.act and the only tool with a high risk',
            evidence=("Publisher.approved", "Publisher.publish",
                      "Reddit.act")),
        Mechanism(
            'Subreddit rules must be checked first, before publishing any '
            'content.',
            'Publisher.draft holds a text to Publisher.rulebook, which was '
            'read on that day, before there is anything to approve. The rules '
            'that only a person can judge are shown with the draft',
            evidence=("Publisher.rulebook", "Publisher.draft",
                      "Reddit.rules")),
        Mechanism(
            'AI features must be designed for data isolation, permissioning, '
            'and auditability.',
            'Spaces seals what each user saves with a key of their own. '
            'Spaces.read opens it to somebody else only after Spaces.grant, '
            'and writes each look and each refusal into a chain of hashes',
            evidence=("Spaces.save", "Spaces.grant", "Spaces.read",
                      "AuditLog.add")),
        Mechanism(
            'LLM and agent workflows require structured outputs, retries, '
            'cost controls, and tracing.',
            'Reader.read holds each answer to SHAPE through Reader._formed, '
            'tells the model what was wrong, asks at most three times, stops '
            'before a call that its budget does not cover, and leaves a Trace '
            'of every call',
            evidence=("Reader.read", "Reader._formed", "Model.ask")),
        Mechanism(
            'AI systems get reusable security primitives: guardrails, '
            'scanners, policy checks, and sandboxes.',
            'Guards is made once. Guards.scan stands before and Guards.answer '
            'behind each model, Guards.tool says which tools a task has, and '
            "Guards.sandbox runs the engineer's code",
            evidence=("Guards.scan", "Guards.answer", "Guards.tool",
                      "Guards.sandbox")),
        Mechanism(
            'Prompt injection, jailbreaks, tool misuse, and data leakage must '
            'be detected and prevented.',
            'Guards.scan takes out what is hidden and every sentence that '
            'to_ai finds. What gets by meets a model without tools: '
            'Guards.tool refuses them, and Guards.answer keeps back the '
            'planted word, credentials and links that the post does not have',
            evidence=("to_ai", "Guards.scan", "Guards.tool",
                      "Guards.answer")),
        Mechanism(
            'Deployments use progressive rollouts with automated rollbacks.',
            'Rollout.start gives a new version to 5 posts in a hundred. '
            'Rollout.report counts what was wrong with it and with the old '
            'one, and goes on to 25, 50 and all, or Rollout.back takes it '
            'from everybody. A version that fails is taken back at once',
            evidence=("Rollout.start", "Rollout.verdict", "Rollout.report",
                      "Rollout.back")),
    ),
)


_PHONE_ORCHESTRA = RunnableSystem(
    slug="phone-orchestra-under-laptop-command",
    module="atlas.systems.phone_orchestra_under_laptop_command",
    summary="Old phones help a laptop with its work, and one spoken sentence "
            "is enough to begin. Each gets what it is fast enough for, what "
            "comes back is checked, and a wrong answer is done again by "
            "another. orchestra is the part for everybody: a phone scans a "
            "code, and its browser is the helper.",
    substitutions=("a page in the phone's browser, for Termux, ADB, Celery "
                   "and Redis",
                   "Phone, a program that talks to the hall as the page does, "
                   "and that can be slow, silent, broken or a liar",
                   "Babbler, a stand-in for llama.cpp's server with a model "
                   "that has learned nothing",
                   "the phone's own dictation and voice, for Whisper and "
                   "pyttsx3"),
    not_implemented=("randomness from radioactivity, 59 agents on one phone "
                     "and the neural network integrated device, which the "
                     "catalogue calls narrative",
                     "one language model split over ten phones: the network "
                     "between them would make it slower than on one",
                     "scraping and text recognition, for which a browser has "
                     "no engine"),
    rules=(
        Mechanism(
            "Every command and code entry point funnels through the single "
            "'boss' holding AI, because the owner has only voice to deal with "
            "the orchestra.",
            "Boss.hear is the only way in, from the laptop and from a phone "
            "with the owner's code. Only Boss.go gives the hall a job, and "
            "Atlas's gate asks Orchestra.approved for the owner's yes before "
            "code runs or anything is deleted",
            evidence=("Boss.hear", "Boss.go", "Boss.act",
                      "Orchestra.approved", "Hall.start")),
        Mechanism(
            "The planner prompt forces strict JSON-only output ('You output "
            "only JSON. No extra text.'), and a parse failure triggers a "
            "spoken 'Plan parsing failed. Please rephrase.' instead of "
            "executing.",
            'plan_prompt says so in those words. read_plan '
            'takes JSON with nothing around it and in the one form, whoever '
            'wrote it, or Boss._hear answers with that sentence and does '
            'nothing',
            evidence=("plan_prompt", "read_plan",
                      "Boss._hear")),
        Mechanism(
            'llama.cpp grammar-based sampling is used to reliably constrain '
            'the model to valid JSON commands.',
            'Form.gbnf writes the form of a plan as a grammar for llama.cpp, '
            'with the folders and phones that there are, and Local.plan sends '
            'it with each question. constrained does the '
            'same for any other model, sign by sign',
            evidence=("plan_form", "Form.gbnf",
                      "Local.plan", "constrained")),
        Mechanism(
            'Dispatch is a simple round-robin that is intended to be replaced '
            'by a battery-, load-, and role-aware scheduler trained on phone '
            'performance logs.',
            'Learned.pick has replaced Turns.pick, which stays to compare. It '
            'counts what each phone still has to do and how fast it was, from '
            'train_on_log. Player.rests keeps a low battery out, and '
            'Player.may a phone without the role',
            evidence=("Learned.pick", "Turns.pick", "train_on_log",
                      "Player.rests", "Player.may")),
        Mechanism(
            'A supervising intelligence is specified to rectify errors in '
            'real time so the orchestra emits better output.',
            'Hall.bring keeps nothing unchecked and gives what is wrong to '
            'another phone. Lines._keep has the first portion of each phone '
            'done twice, lets a third decide, and Lines._out has all that a '
            'wrong phone did done again. Learned._late gives away what does '
            'not come back',
            evidence=("Hall.bring", "Hall._back", "Lines._check",
                      "Lines._keep", "Lines._out", "Learned._late")),
    ),
)


_TRADING = RunnableSystem(
    slug="multi-agent-financial-trading-system",
    module="atlas.systems.multi_agent_financial_trading_system",
    summary="Four agents watch four made-up markets, learn as they go, elect a "
            "leader and trade with made-up money. Then luckcheck tests what "
            "they earned, and does not call it skill. luckcheck is the part "
            "for everybody: would a trading idea have beaten simply holding, "
            "or was it luck?",
    substitutions=("Feed, four made-up markets with the faults of real feeds, "
                   "for streams from an exchange",
                   "Topics, for Redis or ZeroMQ, with the same three calls",
                   "Dashboard, an ASGI application that FastAPI can carry, "
                   "and that serve carries without it"),
    not_implemented=("real money, and a broker's API to it",
                     "the Gumroad product: the whole of it is free"),
    rules=(
        Mechanism(
            'A spam controller sanitises incoming market data by removing '
            'outliers and invalid ticks before agents act on it.',
            'BaseAgent.see takes a tick only from SpamController.clean, which '
            'refuses what is no price, late, from another market or far from '
            'the usual change. Three in a row at a new level are believed, so '
            'that a real jump is not lost',
            evidence=("SpamController.clean", "SpamController._wrong",
                      "BaseAgent.see")),
        Mechanism(
            'Self-governance routine adjusts risk and position sizing when '
            'Sharpe ratio exceeds 0.5 and balance is above 1000.',
            'BaseAgent.govern runs after each price. It raises the part of '
            'the money at risk only if both are so, lowers it otherwise, and '
            'BaseAgent.want takes no more than that. Mesh.fill refuses to buy '
            'at 1000 or less',
            evidence=("BaseAgent.govern", "BaseAgent.want",
                      "SlidingMetrics.sharpe", "Mesh.fill")),
        Mechanism(
            'Agents elect local leaders by peer performance, and elected '
            'leaders coordinate group strategies.',
            'BaseAgent.vote is for the best of the others who were heard '
            'lately. BaseAgent.count makes a leader of who has more than '
            'half, for one term. BaseAgent.lead says how much each may risk, '
            'and BaseAgent.follow takes that from nobody else',
            evidence=("BaseAgent.vote", "BaseAgent.count", "BaseAgent.lead",
                      "BaseAgent.follow", "Mesh.elect")),
        Mechanism(
            "Self-awareness routine publishes each agent's balance, MAE, "
            'Sharpe ratio, and leader flag to the metrics topic for '
            'monitoring.',
            'BaseAgent.aware says these four and the time on the topic '
            'metrics through Topics.publish, every ten ticks and after each '
            'election',
            evidence=("BaseAgent.aware", "Topics.publish",
                      "SlidingMetrics.mae", "BaseAgent.leads")),
        Mechanism(
            'A monitoring and control layer exposes real-time metrics through '
            'a FastAPI dashboard.',
            'Dashboard is an ASGI application, so FastAPI mounts it as it is. '
            'Dashboard.answer gives what the agents said last, and pauses or '
            'resumes one for who has the word',
            evidence=("Dashboard.answer", "serve")),
        Mechanism(
            'Simulated capital is bounded by a configured initial balance of '
            '10000 USD with a 0.001 commission.',
            'Account cannot begin with more, or trade for less. Account.order '
            'takes the commission from each trade and refuses one that would '
            'spend what is not there or sell what it has not',
            evidence=("Account.order", "Account.worth", "Mesh.fill")),
    ),
)


_REGISTRY = (_FDE, _HUB, _URDU_ALGO, _URDU_LEARNING, _AURGUS,
             _SPIM_AGENT_HUB, _OMNI_AGENT_HARNESS, _AEGIS, _FINANCIAL_STACK,
             _SOURCE_ALLOCATION, _RAG_RECORDS, _SOVEREIGN, _NEXUS_PLAY,
             _DIGITAL_HOUSING, _SCALABLE_ECONOMY, _C_FINANCE,
             _NEXUS_PERSONAL, _AGENTGATE, _AGENT_ENGINEERING, _PROJECT_NEXUS,
             _CARE_COMPANION, _EXOCORTEX, _REDDIT_SKILLS, _PHONE_ORCHESTRA,
             _TRADING)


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
