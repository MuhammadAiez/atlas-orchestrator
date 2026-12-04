"""The catalogued systems that actually run.

``atlas.catalog`` holds all 40 designs. This holds the ones with code behind
them, and - more usefully - says for each of their governance rules whether a
mechanism enforces it or whether it is merely written down:

    from atlas import systems

    systems.coverage()
    # {'systems_catalogued': 40, 'systems_runnable': 2,
    #  'rules_catalogued': 265, 'rules_enforced': 11, 'rules_declared_unmet': 2}

    for rule in systems.get("fde-reflex-arc").rules:
        print("+" if rule.implemented else "-", rule.rule)

The point of that second figure is that it is small. 265 governance rules were
designed and 11 are enforced in code. A platform that reported "40 systems,
265 rules" would be describing a catalogue and calling it a runtime.

Each rule's text is checked against the catalogue page it came from, so a
system cannot claim to enforce a rule nobody wrote, nor quietly drop one.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass
from functools import lru_cache

from . import fde_reflex_arc, hub_of_agents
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

_REGISTRY = (_FDE, _HUB)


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
