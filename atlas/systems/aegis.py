"""AEGIS — a governed trust-and-abuse system, run end to end.

The catalogue page for AEGIS carries an unusual note: the system was
documented twice, a week apart.  The first conversation described a single
persistent agent — a hook bus, a governed self-improvement pipeline, a
decentralized broker, a frozen configuration registry.  The second
described something else entirely: a multi-detector anti-abuse service
with challenge rotation, behavioural biometrics and a risk-to-action
policy engine.  The page preserves both, and its sixteen governance rules
are the union of the two.

So this module runs both.  Rules 1-8 belong to the persistent agent and
live in the first half; rules 9-16 belong to the anti-abuse service and
live in the second.  Splitting them 8/8 along that seam is *this
module's reading* of the page, not something the page asserts rule by
rule; the registry entry records all sixteen verbatim either way.

Five of the sixteen are satisfied by a system that does nothing at all:

    9.  Client signals are never trusted alone.
    12. Only minimum necessary data is collected.
    13. Sensitive raw biometrics are not stored longer than necessary.
    14. Exact weights, thresholds, and model details are kept private.
    16. False positives are monitored.

An empty file collects no raw biometrics and discloses no weights.  A
test that observes the absence proves nothing, and a mutation test
cannot help either, because there is no mechanism to mutate.  Each of
those five is therefore built as a *refusal*: something is offered and
turned away, or asked for and withheld, and the attempt is recorded.
The blueprint at the end of this module makes the attempt, so the
outcome is visible in a run rather than only in the test suite.

Two things the page describes are not implemented here, and are declared
in the registry rather than counted:

* the trained detectors themselves.  Anti-bot scoring, behavioural
  biometrics and AI-generated-content detection run as four weighted
  signals over aggregates, not as models.  So this enforces the
  governance *around* detection without doing the detection, which is
  worth saying plainly: ``RiskEngine`` has real coefficients, and they
  are not a model.
* peer discovery.  ``Broker`` authenticates and fences the peers it is
  handed, and nothing finds them, so "decentralized" holds at the
  message and lock level and not at the membership level.

Run it:

    python -m atlas.systems.aegis --blueprint
    python -m atlas.systems.aegis
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets as _secrets
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, MutableMapping, Sequence

from ..blueprint import Blueprint
from ..console import use_utf8_stdout
from ..errors import ApprovalRejected
from ..governor import Governor
from ..healing import Checkpoint
from ..budget import Budget
from ..model import AuditEvent, Decision, Risk, Step, new_id
from ..policy import Policy
from ..runtime import Atlas
from ..secrets import scan_text
from ..verify import not_empty

# ---------------------------------------------------------------------------
# Errors.  Each one is a refusal that some rule requires; they are named so a
# caller can tell "the system said no" from "the system broke".
# ---------------------------------------------------------------------------


class AegisRefused(Exception):
    """Base class: AEGIS declined to do something, on purpose."""


class ConfigFrozen(AegisRefused):
    """Rule 8 — the registry was written to after it was frozen."""


class HookDenied(AegisRefused):
    """Rules 1-2 — a subscriber denied the action, or the bus failed closed."""


class BudgetSpent(AegisRefused):
    """Rule 4 — an evolution cycle ran past its per-cycle budget."""


class ChainBroken(AegisRefused):
    """Rule 4 — a status transition did not hash-link to its predecessor."""


class PeerUnauthenticated(AegisRefused):
    """Rule 6 — a peer message arrived without a valid tag."""


class LockHeld(AegisRefused):
    """Rule 6 — an unexpired advisory lock is held by someone else."""


class TokenFenced(AegisRefused):
    """Rule 6 — a stale fencing token tried to act after losing its lock."""


class RawDataRefused(AegisRefused):
    """Rule 12 — a raw biometric template was offered and turned away."""


class WeightsWithheld(AegisRefused):
    """Rule 14 — the exact weights were asked for and not disclosed."""


# ===========================================================================
# PART ONE — the persistent agent (rules 1-8)
# ===========================================================================


DEFAULTS: Mapping[str, Mapping[str, Any]] = {
    "hooks": {"fail_closed": True, "audit": True},
    "evolution": {"max_steps": 5, "max_seconds": 30.0, "min_gain": 0.02},
    "broker": {"lock_ttl": 0.5, "message_window": 2.0},
    "risk": {"approve_at": 0.55, "deny_at": 0.80},
    "limits": {"per_ip": 5, "per_session": 3, "per_fingerprint": 4,
               "window": 1.0},
    "evidence": {"raw_ttl": 0.25, "evidence_ttl": 60.0},
}

ENV_PREFIX = "AEGIS_"
_ENV_KEY = re.compile(r"^AEGIS_([A-Z0-9]+)_([A-Z0-9_]+)$")


@dataclass
class Override:
    """One environment variable that displaced a default."""

    section: str
    key: str
    was: Any
    now: Any
    variable: str


class FrozenConfig:
    """Rule 8 — every tunable parameter, in one registry, frozen after build.

    ``AEGIS_<SECTION>_<KEY>`` in the environment displaces a default.  The
    value is coerced to the type of the default it replaces, so a typo
    raises here rather than three layers down.  After :meth:`freeze` the
    registry refuses writes, which is the half of the rule that an
    ordinary dictionary would not enforce.
    """

    def __init__(self, defaults: Mapping[str, Mapping[str, Any]] = DEFAULTS,
                 env: Mapping[str, str] | None = None) -> None:
        self._values: dict[str, dict[str, Any]] = {
            section: dict(entries) for section, entries in defaults.items()}
        self.overrides: list[Override] = []
        self.rejected: list[str] = []
        self._frozen = False
        self._apply_env(env if env is not None else os.environ)

    # -- construction -------------------------------------------------------

    def _apply_env(self, env: Mapping[str, str]) -> None:
        for variable in sorted(env):
            if not variable.startswith(ENV_PREFIX):
                continue
            match = _ENV_KEY.match(variable)
            if match is None:
                self.rejected.append(variable)
                continue
            section, key = match.group(1).lower(), match.group(2).lower()
            if section not in self._values or key not in self._values[section]:
                self.rejected.append(variable)
                continue
            was = self._values[section][key]
            try:
                now = _coerce(env[variable], was)
            except ValueError:
                self.rejected.append(variable)
                continue
            self._values[section][key] = now
            self.overrides.append(
                Override(section, key, was, now, variable))

    def freeze(self) -> FrozenConfig:
        """Close the registry.  Returns self, so it can be chained."""
        self._frozen = True
        return self

    @property
    def frozen(self) -> bool:
        return self._frozen

    # -- reading ------------------------------------------------------------

    def get(self, section: str, key: str) -> Any:
        return self._values[section][key]

    def section(self, name: str) -> Mapping[str, Any]:
        """A read-only view of one section."""
        return dict(self._values[name])

    def sections(self) -> tuple[str, ...]:
        return tuple(sorted(self._values))

    def flat(self) -> dict[str, Any]:
        return {f"{section}.{key}": value
                for section, entries in sorted(self._values.items())
                for key, value in sorted(entries.items())}

    # -- writing, which is the point ----------------------------------------

    def set(self, section: str, key: str, value: Any) -> None:
        if self._frozen:
            raise ConfigFrozen(
                f"the registry is frozen; {section}.{key} cannot be changed")
        if section not in self._values or key not in self._values[section]:
            raise KeyError(f"{section}.{key}")
        self._values[section][key] = value


def _coerce(text: str, like: Any) -> Any:
    """Read ``text`` as the type of ``like``, or raise ValueError."""
    if isinstance(like, bool):
        lowered = text.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
        raise ValueError(text)
    if isinstance(like, int):
        return int(text)
    if isinstance(like, float):
        return float(text)
    return text


# ---------------------------------------------------------------------------
# Rules 1-2 — the hook bus.
# ---------------------------------------------------------------------------


@dataclass
class HookVote:
    """One subscriber's answer about one action."""

    subscriber: str
    priority: int
    allow: bool
    reason: str = ""


@dataclass
class HookOutcome:
    """What the bus decided, and why."""

    action: str
    allowed: bool
    deciding: str
    reason: str
    votes: tuple[HookVote, ...]

    def as_dict(self) -> dict[str, Any]:
        return {"action": self.action, "allowed": self.allowed,
                "deciding": self.deciding, "reason": self.reason,
                "votes": [vote.subscriber for vote in self.votes]}


class HookBus:
    """Rules 1-2 — priority-weighted deny-wins consolidation, failing closed.

    Three properties, each of which can be broken independently and so is
    worth a test of its own:

    * **deny-wins** — one denial blocks the action, whatever else votes,
      and whatever its priority.  Priority decides *which* denial is
      reported as the deciding one, never *whether* the action proceeds.
    * **fails closed** — a subscriber that raises counts as a denial, and
      an action with no subscriber at all is denied.  A bus that swallowed
      the exception, or allowed the unsubscribed action, would fail open.
    * **audited** — every consolidation appends to the log, allowed or
      denied.  A bus that logged only denials would lose the allow that
      preceded an incident.
    """

    def __init__(self, *, fail_closed: bool = True, audit: bool = True) -> None:
        self.fail_closed = fail_closed
        self.audit = audit
        self._subscribers: list[tuple[int, str, Callable[..., Any]]] = []
        self.log: list[HookOutcome] = []
        self.denials = 0
        self.errors: list[tuple[str, str]] = []

    def subscribe(self, name: str, priority: int,
                  vote: Callable[[str, Mapping[str, Any]], Any]) -> None:
        """Register ``vote``.  Higher priority speaks first in the record.

        ``atlas.verify.not_empty`` is a *verifier predicate* - it returns
        ``(ok, reason)`` and raises nothing - so calling it here as a
        guard would have been three lines of dead code that read like a
        check.  It was, in the first draft of this module, and the tests
        caught it.  The guard is explicit instead.
        """
        if not name.strip():
            raise ValueError("a subscriber needs a name")
        self._subscribers.append((priority, name, vote))
        self._subscribers.sort(key=lambda row: (-row[0], row[1]))

    @property
    def subscribers(self) -> tuple[str, ...]:
        return tuple(name for _, name, _ in self._subscribers)

    def consolidate(self, action: str,
                    args: Mapping[str, Any] | None = None) -> HookOutcome:
        args = dict(args or {})
        votes: list[HookVote] = []
        for priority, name, vote in self._subscribers:
            try:
                answer = vote(action, args)
            except Exception as exc:                      # fail closed
                self.errors.append((name, f"{type(exc).__name__}: {exc}"))
                votes.append(HookVote(name, priority, False,
                                      f"subscriber raised {type(exc).__name__}"))
                continue
            votes.append(_read_vote(name, priority, answer))

        denials = [vote for vote in votes if not vote.allow]
        if denials:
            deciding = denials[0]                 # already priority-sorted
            outcome = HookOutcome(action, False, deciding.subscriber,
                                  deciding.reason or "denied",
                                  tuple(votes))
        elif not votes:
            if self.fail_closed:
                outcome = HookOutcome(action, False, "bus",
                                      "no subscriber answered", ())
            else:
                outcome = HookOutcome(action, True, "bus",
                                      "no subscriber, bus fails open", ())
        else:
            outcome = HookOutcome(action, True, votes[0].subscriber,
                                  votes[0].reason or "allowed", tuple(votes))

        if not outcome.allowed:
            self.denials += 1
        if self.audit:
            self.log.append(outcome)
        return outcome

    def require(self, action: str,
                args: Mapping[str, Any] | None = None) -> HookOutcome:
        """Consolidate, and raise :class:`HookDenied` if the answer is no."""
        outcome = self.consolidate(action, args)
        if not outcome.allowed:
            raise HookDenied(f"{action}: {outcome.reason} "
                             f"({outcome.deciding})")
        return outcome


def _read_vote(name: str, priority: int, answer: Any) -> HookVote:
    """Accept a bool, a (bool, reason) pair, or None meaning abstain-allow."""
    if answer is None or answer is True:
        return HookVote(name, priority, True)
    if answer is False:
        return HookVote(name, priority, False, "denied")
    if isinstance(answer, tuple) and len(answer) == 2:
        allow, reason = answer
        return HookVote(name, priority, bool(allow), str(reason))
    return HookVote(name, priority, bool(answer))


# ---------------------------------------------------------------------------
# Rules 3-5 — governed skill evolution.
# ---------------------------------------------------------------------------


STAGES = ("screen", "confirm", "mutate", "blind-verify", "persist")


@dataclass
class Transition:
    """One hash-linked step in a cycle's history."""

    stage: str
    status: str
    detail: str
    prev: str
    digest: str

    def as_dict(self) -> dict[str, Any]:
        return {"stage": self.stage, "status": self.status,
                "detail": self.detail, "prev": self.prev[:12],
                "digest": self.digest[:12]}


@dataclass
class Candidate:
    """A proposed change to a skill."""

    skill: str
    body: str
    claim: float = 0.0


class SkillEvolution:
    """Rules 3-5 — screen, confirm, mutate, blind-verify, persist.

    The pipeline is the rule.  Unrestricted self-modification would be a
    single ``setattr``; this is five stages that must run in order, with a
    budget that can run out and a hash chain that records what happened.

    *Blind* verification means the verifier's cases are withheld from the
    mutate stage, not merely unused by it: :meth:`run_cycle` passes the
    mutator a view of the world that does not contain them, and the view
    is checked, so a mutator that tuned itself to the verification set
    would be caught rather than trusted.

    A failed cycle rolls back to the last persisted version, which is held
    in an :class:`atlas.healing.Checkpoint` — the library's own
    save/restore, rather than a second one written here.
    """

    def __init__(self, config: FrozenConfig, bus: HookBus,
                 *, approve: Callable[[Candidate], bool] | None = None) -> None:
        self.config = config
        self.bus = bus
        self.approve = approve if approve is not None else (lambda _c: True)
        self.checkpoint = Checkpoint()
        self.versions: dict[str, str] = {}
        self.chain: list[Transition] = []
        self.cycles = 0
        self.rolled_back = 0
        self.screened_out: list[tuple[str, str]] = []
        self._held_out: list[tuple[str, float]] = []
        self._leaked_to_mutator = False

    # -- the hash chain -----------------------------------------------------

    def _link(self, stage: str, status: str, detail: str = "") -> Transition:
        prev = self.chain[-1].digest if self.chain else "0" * 64
        payload = json.dumps([prev, stage, status, detail], sort_keys=True)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        transition = Transition(stage, status, detail, prev, digest)
        self.chain.append(transition)
        return transition

    def verify_chain(self) -> bool:
        """Recompute every digest.  False if any link was tampered with."""
        prev = "0" * 64
        for transition in self.chain:
            if transition.prev != prev:
                return False
            payload = json.dumps(
                [transition.prev, transition.stage, transition.status,
                 transition.detail], sort_keys=True)
            if hashlib.sha256(payload.encode("utf-8")).hexdigest() != \
                    transition.digest:
                return False
            prev = transition.digest
        return True

    def require_chain(self) -> None:
        if not self.verify_chain():
            raise ChainBroken("the status chain does not recompute")

    # -- the held-out set ---------------------------------------------------

    def hold_out(self, cases: Iterable[tuple[str, float]]) -> None:
        """Set the verification cases.  The mutator never sees these."""
        self._held_out = list(cases)

    @property
    def held_out(self) -> tuple[tuple[str, float], ...]:
        return tuple(self._held_out)

    @property
    def mutator_saw_held_out(self) -> bool:
        """True if any mutate stage was handed a held-out case."""
        return self._leaked_to_mutator

    # -- the five stages ----------------------------------------------------

    def run_cycle(self, candidate: Candidate,
                  mutate: Callable[[Candidate, Mapping[str, Any]], str],
                  verify: Callable[[str, Sequence[tuple[str, float]]], float],
                  ) -> dict[str, Any]:
        """Run one governed cycle.  Returns a record of what happened."""
        self.cycles += 1
        budget = Budget(
            max_steps=int(self.config.get("evolution", "max_steps")),
            max_seconds=float(self.config.get("evolution", "max_seconds")))
        baseline = dict(self.versions)
        self.checkpoint.save(baseline)
        record: dict[str, Any] = {"skill": candidate.skill, "stages": []}

        def step(stage: str) -> None:
            try:
                budget.spend_step()
                budget.check_time()
            except Exception as exc:
                self._link(stage, "aborted", "budget")
                raise BudgetSpent(f"{stage}: {exc}") from exc
            record["stages"].append(stage)

        try:
            # 1. screen — refuse a candidate that carries a credential or
            #    that reaches outside the skill it claims to change.
            step("screen")
            findings = scan_text(candidate.body, origin=candidate.skill)
            if findings:
                self.screened_out.append(
                    (candidate.skill, "candidate carries a credential"))
                self._link("screen", "rejected", "credential in candidate")
                record["outcome"] = "screened-out"
                return record
            self.bus.require("skill.evolve", {"skill": candidate.skill})
            self._link("screen", "passed")

            # 2. confirm — a human, or something standing in for one.
            step("confirm")
            if not self.approve(candidate):
                self._link("confirm", "rejected", "not approved")
                record["outcome"] = "unapproved"
                raise ApprovalRejected(
                    f"evolution of {candidate.skill} was not approved")
            self._link("confirm", "approved")

            # 3. mutate — against a view that excludes the held-out cases.
            step("mutate")
            view = self._mutator_view()
            proposed = mutate(candidate, view)
            if not (proposed or "").strip():
                self._link("mutate", "rejected", "empty proposal")
                record["outcome"] = "empty-proposal"
                raise AegisRefused(
                    f"the mutator proposed nothing for {candidate.skill}")
            self._link("mutate", "proposed",
                       hashlib.sha256(proposed.encode()).hexdigest()[:16])

            # 4. blind-verify — on the cases the mutator could not see.
            step("blind-verify")
            score = verify(proposed, self.held_out)
            gain = score - _baseline_score(self.versions, candidate.skill,
                                           verify, self.held_out)
            record["score"], record["gain"] = score, gain
            if gain < float(self.config.get("evolution", "min_gain")):
                self._link("blind-verify", "failed", f"gain {gain:.3f}")
                record["outcome"] = "verification-failed"
                self._rollback()
                return record
            self._link("blind-verify", "passed", f"gain {gain:.3f}")

            # 5. persist.
            step("persist")
            self.versions[candidate.skill] = proposed
            self._link("persist", "persisted")
            record["outcome"] = "persisted"
            return record

        except AegisRefused:
            self._rollback()
            record.setdefault("outcome", "refused")
            raise
        except ApprovalRejected:
            self._rollback()
            raise

    def _mutator_view(self) -> dict[str, Any]:
        """What the mutate stage is allowed to know."""
        return {"versions": dict(self.versions),
                "config": self.config.section("evolution"),
                "cases": ()}          # deliberately empty: blind

    def _rollback(self) -> None:
        self.versions = dict(self.checkpoint.restore())
        self.rolled_back += 1
        self._link("rollback", "restored",
                   f"{len(self.versions)} skill(s)")

    def note_mutator_leak(self) -> None:
        """Called by a test's mutator if it can see a held-out case."""
        self._leaked_to_mutator = True


def _baseline_score(versions: Mapping[str, str], skill: str,
                    verify: Callable[[str, Sequence[tuple[str, float]]], float],
                    cases: Sequence[tuple[str, float]]) -> float:
    current = versions.get(skill)
    return verify(current, cases) if current else 0.0


# ---------------------------------------------------------------------------
# Rule 6 — the decentralized broker.
# ---------------------------------------------------------------------------


@dataclass
class PeerMessage:
    """A message between brokers, with its tag."""

    sender: str
    kind: str
    payload: Mapping[str, Any]
    tag: str
    sent_at: float


@dataclass
class Lease:
    """An advisory lock: a holder, an expiry, and a fencing token."""

    name: str
    holder: str
    token: int
    expires_at: float

    def expired(self, now: float) -> bool:
        return now >= self.expires_at


class Broker:
    """Rule 6 — authenticated peer messages, advisory locks, fencing tokens.

    The secret is generated at construction with :func:`secrets.token_hex`
    and never written down.  That is partly the project's standing rule
    about credentials in source, and partly the point: a broker whose
    secret is a literal in the file is not authenticating anything.

    Fencing tokens are what make a TTL safe.  When a lease expires and
    another holder takes it, the new lease carries a strictly higher
    token, and the old holder's token is refused — so a holder that was
    paused past its TTL cannot wake up and act on a lock it no longer
    owns.  Without the fence, TTL expiry would be a correctness hole
    rather than a safety feature.
    """

    def __init__(self, name: str, config: FrozenConfig,
                 *, secret: bytes | None = None) -> None:
        self.name = name
        self.config = config
        self._secret = secret if secret is not None else \
            _secrets.token_hex(32).encode("ascii")
        self._leases: dict[str, Lease] = {}
        self._token = 0
        self.received: list[PeerMessage] = []
        self.rejected: list[tuple[str, str]] = []
        self.fenced = 0

    # -- authentication -----------------------------------------------------

    def sign(self, sender: str, kind: str,
             payload: Mapping[str, Any]) -> str:
        body = json.dumps([sender, kind, payload], sort_keys=True)
        return hmac.new(self._secret, body.encode("utf-8"),
                        hashlib.sha256).hexdigest()

    def compose(self, kind: str, payload: Mapping[str, Any],
                *, now: float | None = None) -> PeerMessage:
        now = time.time() if now is None else now
        return PeerMessage(self.name, kind, dict(payload),
                           self.sign(self.name, kind, payload), now)

    def accept(self, message: PeerMessage,
               *, now: float | None = None) -> PeerMessage:
        now = time.time() if now is None else now
        expected = self.sign(message.sender, message.kind, message.payload)
        if not hmac.compare_digest(expected, message.tag):
            self.rejected.append((message.sender, "bad tag"))
            raise PeerUnauthenticated(
                f"message from {message.sender} is not authenticated")
        window = float(self.config.get("broker", "message_window"))
        if now - message.sent_at > window:
            self.rejected.append((message.sender, "stale"))
            raise PeerUnauthenticated(
                f"message from {message.sender} is outside the window")
        self.received.append(message)
        return message

    # -- advisory locks -----------------------------------------------------

    def acquire(self, name: str, holder: str,
                *, ttl: float | None = None,
                now: float | None = None) -> Lease:
        now = time.time() if now is None else now
        ttl = float(self.config.get("broker", "lock_ttl")) if ttl is None \
            else ttl
        held = self._leases.get(name)
        if held is not None and not held.expired(now) and held.holder != holder:
            raise LockHeld(f"{name} is held by {held.holder}")
        self._token += 1
        lease = Lease(name, holder, self._token, now + ttl)
        self._leases[name] = lease
        return lease

    def act(self, lease: Lease, *, now: float | None = None) -> None:
        """Do something under a lease.  Refuses a fenced or expired token."""
        now = time.time() if now is None else now
        current = self._leases.get(lease.name)
        if current is None or current.token > lease.token:
            # Checked before expiry, and tested apart from it. Mutation
            # testing removed this comparison and nothing failed: every
            # superseded lease in the suite was also an expired one, so
            # the expiry check below was catching them and the fence was
            # never exercised on its own. A renewal supersedes a lease
            # that has not expired, which is the case that isolates it.
            self.fenced += 1
            raise TokenFenced(
                f"token {lease.token} was fenced by {current.token}"
                if current else f"token {lease.token} has no lease")
        if lease.expired(now):
            self.fenced += 1
            raise TokenFenced(f"token {lease.token} expired")

    def release(self, lease: Lease) -> None:
        current = self._leases.get(lease.name)
        if current is not None and current.token == lease.token:
            del self._leases[lease.name]

    @property
    def leases(self) -> Mapping[str, Lease]:
        return dict(self._leases)


# ===========================================================================
# PART TWO — the anti-abuse service (rules 9-16)
# ===========================================================================


@dataclass
class Signal:
    """One piece of evidence about one request.

    ``claimed`` is what the client said.  ``observed`` is what the server
    measured for itself, or ``None`` if the server has nothing of its own.
    Keeping the two in separate fields is what makes rule 9 checkable: a
    design that collapsed them into one ``value`` could not tell a
    corroborated signal from an uncorroborated one.
    """

    name: str
    claimed: Any
    observed: Any = None
    weight_hint: str = "normal"

    @property
    def corroborated(self) -> bool:
        return self.observed is not None


@dataclass
class ValidatedSignal:
    """What the server decided a signal is worth."""

    name: str
    value: Any
    source: str                  # "server" | "corroborated" | "dropped"
    claimed: Any = None
    note: str = ""


class ServerValidator:
    """Rule 9 — client signals are never trusted alone.

    Three outcomes, and the middle one is the rule:

    * the server observed it and the client agrees — ``corroborated``;
    * the server observed it and the client disagrees — the server's
      value wins, and the disagreement is counted as a lie;
    * the server observed nothing — the signal is **dropped**, not passed
      through with the client's word for it.

    A validator that returned the claim when it had no observation of its
    own would satisfy the letter of "validated server-side" while
    trusting the client alone, which is the failure the rule names.  So
    the dropped case is the one worth a test.
    """

    def __init__(self) -> None:
        self.validated: list[ValidatedSignal] = []
        self.dropped = 0
        self.contradicted = 0

    def validate(self, signals: Iterable[Signal]) -> list[ValidatedSignal]:
        out: list[ValidatedSignal] = []
        for signal in signals:
            if not signal.corroborated:
                self.dropped += 1
                out.append(ValidatedSignal(
                    signal.name, None, "dropped", signal.claimed,
                    "no server-side observation; the claim is not enough"))
                continue
            if signal.claimed != signal.observed:
                self.contradicted += 1
                out.append(ValidatedSignal(
                    signal.name, signal.observed, "server", signal.claimed,
                    "the client's claim was overridden"))
                continue
            out.append(ValidatedSignal(
                signal.name, signal.observed, "corroborated", signal.claimed))
        self.validated.extend(out)
        return out

    def trusted(self, signals: Iterable[Signal]) -> dict[str, Any]:
        """The signals that survived, as a mapping.  Dropped ones are absent."""
        return {row.name: row.value
                for row in self.validate(signals)
                if row.source != "dropped"}


# ---------------------------------------------------------------------------
# Rule 10 — challenge rotation.
# ---------------------------------------------------------------------------


CHALLENGE_TYPES = ("proof-of-work", "timing-variance", "canvas-entropy",
                   "interaction-cadence")


@dataclass
class Challenge:
    """An issued challenge: a type, a nonce, and an issue time."""

    kind: str
    nonce: str
    issued_at: float
    session: str


class ChallengeRotator:
    """Rule 10 — rotate types and nonces to defeat replay and learning.

    Two separate defences, and they fail differently.  A reused *nonce*
    lets an answer be replayed; a fixed *type* lets the answer be learned
    once and reused forever.  So the rotator advances the type on every
    issue and never accepts a nonce twice, and keeps the spent nonces so
    "never twice" is enforced rather than merely intended.
    """

    def __init__(self, kinds: Sequence[str] = CHALLENGE_TYPES) -> None:
        if not kinds:
            raise ValueError("a rotator needs at least one challenge type")
        self.kinds = tuple(kinds)
        self._next = 0
        self._open: dict[str, Challenge] = {}
        self._spent: set[str] = set()
        self.issued = 0
        self.replays = 0
        self.unknown = 0

    def issue(self, session: str, *, now: float | None = None) -> Challenge:
        now = time.time() if now is None else now
        kind = self.kinds[self._next % len(self.kinds)]
        self._next += 1
        challenge = Challenge(kind, _secrets.token_urlsafe(16), now, session)
        self._open[challenge.nonce] = challenge
        self.issued += 1
        return challenge

    def answer(self, nonce: str, *, now: float | None = None) -> bool:
        """Accept an answer once.  A second attempt on the same nonce fails.

        Popping from ``_open`` is what blocks the replay; the spent set
        exists to tell a *replay* from a nonce that was never issued.
        Mutation testing found that out: removing ``_spent.add`` changed
        no test, because the pop had already done the work and both
        failures were counted the same way.  A replay is an attack
        signal and an unknown nonce is noise, so they are now counted
        apart and the set is load-bearing.
        """
        now = time.time() if now is None else now
        if nonce in self._spent:
            self.replays += 1
            return False
        challenge = self._open.pop(nonce, None)
        if challenge is None:
            self.unknown += 1
            return False
        self._spent.add(nonce)
        return True

    @property
    def rotation(self) -> tuple[str, ...]:
        """The types issued so far, in order."""
        return tuple(self.kinds[index % len(self.kinds)]
                     for index in range(self.issued))


# ---------------------------------------------------------------------------
# Rule 11 — rate limiting by IP, session and fingerprint.
# ---------------------------------------------------------------------------


@dataclass
class LimitVerdict:
    """Which dimension, if any, ran out."""

    allowed: bool
    dimension: str = ""
    seen: int = 0
    limit: int = 0


class MultiKeyRateLimiter:
    """Rule 11 — a sliding window per dimension, denying if any is over.

    The rule names three dimensions, and the reason it names three is
    that each defeats a different evasion: rotating sessions behind one
    IP, rotating IPs behind one fingerprint, and rotating fingerprints
    within one session.  A limiter that checked only the tightest
    dimension would pass a naive test and miss two of the three attacks,
    so every dimension is checked on every request and the verdict names
    the one that tripped.

    It is checked in two passes, and that is not an accident: every
    dimension is tested before any is charged, so a request denied on
    fingerprint does not leave its IP and session counters incremented.
    A one-pass check-and-append would over-count the dimensions it had
    already passed.

    The Omni Agent Harness has a sliding window too
    (``DenialRateLimiter``), and this is deliberately not shared with it.
    Two lines are verbatim common - the eviction loop - out of eleven
    there and sixteen here; the rest differs in clock, in return type,
    and in that two-pass requirement, which the one-key shape cannot
    express.  Extracting two lines into a shared helper that both
    callers then work around is not reuse.
    """

    def __init__(self, config: FrozenConfig) -> None:
        self.window = float(config.get("limits", "window"))
        self.limits = {
            "ip": int(config.get("limits", "per_ip")),
            "session": int(config.get("limits", "per_session")),
            "fingerprint": int(config.get("limits", "per_fingerprint"))}
        self._seen: dict[tuple[str, str], deque[float]] = {}
        self.denied = 0

    def check(self, *, ip: str, session: str, fingerprint: str,
              now: float | None = None) -> LimitVerdict:
        now = time.time() if now is None else now
        keys = (("ip", ip), ("session", session),
                ("fingerprint", fingerprint))
        for dimension, value in keys:
            stamps = self._seen.setdefault((dimension, value), deque())
            while stamps and now - stamps[0] > self.window:
                stamps.popleft()
            if len(stamps) >= self.limits[dimension]:
                self.denied += 1
                return LimitVerdict(False, dimension, len(stamps),
                                    self.limits[dimension])
        for dimension, value in keys:
            self._seen[(dimension, value)].append(now)
        return LimitVerdict(True)


# ---------------------------------------------------------------------------
# Rule 12 — data minimisation.
# ---------------------------------------------------------------------------


RAW_KINDS = ("raw-biometric", "template", "keystroke-trace", "mouse-trace")
ALLOWED_KINDS = ("session-id", "timestamp", "aggregate")
_TEMPLATE_LENGTH = 8


@dataclass
class Minimised:
    """What the minimiser was willing to keep."""

    session: str                 # anonymised, never the raw identifier
    at: float
    features: dict[str, float]

    def as_dict(self) -> dict[str, Any]:
        return {"session": self.session, "at": round(self.at, 3),
                "features": dict(self.features)}


class Minimiser:
    """Rule 12 — anonymised ids, timestamps and aggregates; nothing else.

    This is the first of the rules that an empty program satisfies, so it
    is built as a door rather than as an absence.  Offer a raw biometric
    template and :meth:`offer` raises :class:`RawDataRefused` and counts
    the attempt; offer an aggregate and it is kept.  The refusal is the
    evidence — "we found no raw templates in the store" would be equally
    true of a system that stores nothing and of one that never looks.

    Two things are refused: a field declared raw, and a field that looks
    like a template whatever it was declared as (a numeric vector longer
    than :data:`_TEMPLATE_LENGTH`), because the declaration comes from
    the caller and rule 9's logic applies to our own callers too.
    """

    def __init__(self) -> None:
        self.refused: list[tuple[str, str]] = []
        self.kept = 0

    def anonymise(self, identifier: str) -> str:
        """A stable, non-reversible session id.  Never the raw identifier."""
        digest = hashlib.sha256(identifier.encode("utf-8")).hexdigest()
        return f"s_{digest[:16]}"

    def offer(self, name: str, value: Any, kind: str) -> Any:
        """Offer one field.  Raises if the system must not keep it."""
        if kind in RAW_KINDS:
            self.refused.append((name, f"declared {kind}"))
            raise RawDataRefused(
                f"{name}: {kind} is not collected; offer an aggregate")
        if _looks_like_a_template(value):
            self.refused.append((name, "looks like a template"))
            raise RawDataRefused(
                f"{name}: a {len(value)}-element numeric vector is a "
                f"template whatever it is declared as")
        if kind not in ALLOWED_KINDS:
            self.refused.append((name, f"unknown kind {kind}"))
            raise RawDataRefused(f"{name}: {kind} is not a collected kind")
        self.kept += 1
        return value

    def collect(self, identifier: str, offered: Mapping[str, Any],
                *, now: float | None = None) -> Minimised:
        """Build the record AEGIS keeps.  Raw fields raise before anything
        is stored, so a partially-minimised record never exists."""
        now = time.time() if now is None else now
        features: dict[str, float] = {}
        for name, (value, kind) in sorted(offered.items()):
            kept = self.offer(name, value, kind)
            if kind == "aggregate":
                features[name] = float(kept)
        return Minimised(self.anonymise(identifier), now, features)


def _looks_like_a_template(value: Any) -> bool:
    if not isinstance(value, (list, tuple)):
        return False
    if len(value) <= _TEMPLATE_LENGTH:
        return False
    return all(isinstance(item, (int, float)) and not isinstance(item, bool)
               for item in value)


# ---------------------------------------------------------------------------
# Rule 13 — evidence kept, raw data expired.
# ---------------------------------------------------------------------------


@dataclass
class Entry:
    """One line of the evidence log."""

    at: float
    kind: str                    # "evidence" | "derived-raw"
    session: str
    detail: str
    expires_at: float

    def expired(self, now: float) -> bool:
        return now >= self.expires_at


class EvidenceLog:
    """Rule 13 — log evidence for auditing; do not keep raw longer than needed.

    The rule has two halves that pull in opposite directions, which is
    why it needs a mechanism rather than a policy: audit wants everything
    kept, minimisation wants the sensitive part gone.  So entries carry a
    class and two different lifetimes, and :meth:`sweep` is what makes
    "not longer than necessary" a fact about the store rather than an
    intention.  A log with one lifetime would have to choose.
    """

    def __init__(self, config: FrozenConfig) -> None:
        self.raw_ttl = float(config.get("evidence", "raw_ttl"))
        self.evidence_ttl = float(config.get("evidence", "evidence_ttl"))
        self._entries: list[Entry] = []
        self.swept = 0

    def record(self, session: str, detail: str, *, kind: str = "evidence",
               now: float | None = None) -> Entry:
        now = time.time() if now is None else now
        ttl = self.raw_ttl if kind == "derived-raw" else self.evidence_ttl
        entry = Entry(now, kind, session, detail, now + ttl)
        self._entries.append(entry)
        return entry

    def sweep(self, *, now: float | None = None) -> int:
        now = time.time() if now is None else now
        before = len(self._entries)
        self._entries = [entry for entry in self._entries
                         if not entry.expired(now)]
        gone = before - len(self._entries)
        self.swept += gone
        return gone

    def entries(self, kind: str | None = None) -> tuple[Entry, ...]:
        return tuple(entry for entry in self._entries
                     if kind is None or entry.kind == kind)

    def __len__(self) -> int:
        return len(self._entries)


# ---------------------------------------------------------------------------
# Rule 14 — the weights stay private.
# ---------------------------------------------------------------------------


@dataclass
class RiskResponse:
    """What a caller is told about a scored request.

    There is no field for the weights, and that is deliberate: a response
    object that *could* carry them would eventually carry them.
    """

    score: float
    band: str
    contributing: tuple[str, ...]        # which signals, not how much
    at: float

    def as_dict(self) -> dict[str, Any]:
        return {"score": round(self.score, 3), "band": self.band,
                "contributing": list(self.contributing),
                "at": round(self.at, 3)}


class RiskEngine:
    """Rule 14 — exact weights, thresholds and model details are kept private.

    This engine has real weights.  That matters: a system with no weights
    would satisfy the rule by having nothing to disclose, which is the
    hazard this module was written to avoid.  So the weights exist, they
    decide the score, and every route out of the object is closed:

    * :meth:`weights` raises :class:`WeightsWithheld`;
    * :meth:`describe` names the signals and not their coefficients;
    * :meth:`audit_view` is what goes in the audit log, and the test for
      this rule asserts that no weight value appears anywhere in it.

    The last one is the real check.  An engine can withhold its weights
    from a getter and then print them into a log line, and the log is
    where they would actually leak.
    """

    _WEIGHTS: Mapping[str, float] = {
        "cadence_variance": 0.31,
        "canvas_entropy": 0.22,
        "challenge_latency": 0.27,
        "ip_reputation": 0.19,
    }

    def __init__(self, config: FrozenConfig) -> None:
        self._approve_at = float(config.get("risk", "approve_at"))
        self._deny_at = float(config.get("risk", "deny_at"))
        self.scored = 0
        self.disclosure_attempts = 0

    # -- scoring ------------------------------------------------------------

    def score(self, trusted: Mapping[str, Any],
              *, now: float | None = None) -> RiskResponse:
        now = time.time() if now is None else now
        total = 0.0
        contributing: list[str] = []
        for name, weight in sorted(self._WEIGHTS.items()):
            if name not in trusted:
                continue
            value = float(trusted[name])
            total += weight * max(0.0, min(1.0, value))
            contributing.append(name)
        self.scored += 1
        # Quantised deliberately.  A full-precision score, together with
        # inputs the caller chose, is four linear equations in four
        # unknowns: enough samples and the weights fall out.  Rounding
        # does not make that impossible, only expensive, which is the
        # most an engine that must return a score can offer.
        return RiskResponse(round(total, 2), self._band(total),
                            tuple(contributing), now)

    def _band(self, score: float) -> str:
        if score >= self._deny_at:
            return "high"
        if score >= self._approve_at:
            return "elevated"
        return "low"

    # -- the closed doors ---------------------------------------------------

    def weights(self) -> Mapping[str, float]:
        self.disclosure_attempts += 1
        raise WeightsWithheld(
            "the exact weights are not disclosed; describe() names the "
            "signals that contribute")

    def thresholds(self) -> Mapping[str, float]:
        self.disclosure_attempts += 1
        raise WeightsWithheld("the exact thresholds are not disclosed")

    def describe(self) -> dict[str, Any]:
        """What AEGIS will say about its model."""
        return {"signals": sorted(self._WEIGHTS),
                "bands": ["low", "elevated", "high"],
                "discloses_weights": False,
                "discloses_thresholds": False}

    def audit_view(self, response: RiskResponse) -> dict[str, Any]:
        """The record that goes to the audit log.  No coefficients here.

        One decimal place, coarser than the score the caller is given,
        because the log is long-lived and readable by more people than
        the response is.  It also means no weight value can appear here
        by arithmetic coincidence, which is what makes the test for this
        rule a clean search rather than a judgement call.
        """
        return {"band": response.band,
                "score": round(response.score, 1),
                "contributing": list(response.contributing)}

    # -- for the test that proves the rule ----------------------------------

    @classmethod
    def secret_values(cls) -> tuple[float, ...]:
        """The values that must never appear in any output.

        A test needs to know what it is looking for.  Exposing the values
        to the test and not to callers is the whole distinction the rule
        draws, so this is a classmethod with a name that says so.
        """
        return tuple(sorted(cls._WEIGHTS.values()))


# ---------------------------------------------------------------------------
# Rule 15 — the policy engine.
# ---------------------------------------------------------------------------


ACTIONS = ("allow", "challenge", "step-up", "deny")


@dataclass
class PolicyAction:
    """The defined action for a risk score."""

    action: str
    band: str
    reason: str


class PolicyEngine:
    """Rule 15 — a policy engine maps the risk score to a defined action.

    *Defined* is the operative word: the action comes from a fixed table,
    not from an ``if`` written at the call site, and every band in the
    table maps to an action in :data:`ACTIONS`.  :meth:`coverage` says so
    out loud, so a band added later without an action is a failure here
    rather than a ``KeyError`` in production.
    """

    TABLE: Mapping[str, tuple[str, str]] = {
        "low": ("allow", "below the approval threshold"),
        "elevated": ("challenge", "between the thresholds"),
        "high": ("deny", "at or above the denial threshold"),
    }

    def __init__(self) -> None:
        self.decided: list[PolicyAction] = []

    def decide(self, response: RiskResponse,
               *, cohort: str = "") -> PolicyAction:
        action, reason = self.TABLE[response.band]
        if action == "deny" and cohort in COHORTS_OF_CONCERN:
            # Rule 16's other half: a cohort known for false positives is
            # stepped up rather than denied outright.
            action, reason = "step-up", f"{reason}; {cohort} cohort"
        decided = PolicyAction(action, response.band, reason)
        self.decided.append(decided)
        return decided

    @classmethod
    def coverage(cls) -> bool:
        """True if every band maps to a defined action."""
        return all(action in ACTIONS for action, _ in cls.TABLE.values())


# ---------------------------------------------------------------------------
# Rule 16 — false positives, watched by cohort.
# ---------------------------------------------------------------------------


COHORTS_OF_CONCERN = ("vpn", "privacy-browser", "assistive-technology")


@dataclass
class CohortRate:
    """How a cohort is faring."""

    cohort: str
    flagged: int
    confirmed_false: int

    @property
    def rate(self) -> float:
        return self.confirmed_false / self.flagged if self.flagged else 0.0


class FalsePositiveMonitor:
    """Rule 16 — monitor false positives, especially for three named cohorts.

    The second absence-satisfied rule, handled the same way.  A monitor
    that reported only the cohorts it happened to see would read as clean
    on the day a cohort stopped being measured — which is exactly when
    you would want to know.  So the three cohorts the page names are
    always reported, at zero if need be, and :meth:`unmonitored` says
    which of them have no observations at all rather than letting a
    silent zero pass for a healthy one.
    """

    def __init__(self) -> None:
        self._flagged: dict[str, int] = {}
        self._false: dict[str, int] = {}

    def flagged(self, cohort: str) -> None:
        self._flagged[cohort] = self._flagged.get(cohort, 0) + 1

    def confirmed_false_positive(self, cohort: str) -> None:
        self._false[cohort] = self._false.get(cohort, 0) + 1

    def rates(self) -> dict[str, CohortRate]:
        cohorts = set(self._flagged) | set(self._false) | \
            set(COHORTS_OF_CONCERN)
        return {cohort: CohortRate(cohort, self._flagged.get(cohort, 0),
                                   self._false.get(cohort, 0))
                for cohort in sorted(cohorts)}

    def unmonitored(self) -> tuple[str, ...]:
        """Named cohorts with no observations.  Not the same as healthy."""
        return tuple(cohort for cohort in COHORTS_OF_CONCERN
                     if not self._flagged.get(cohort))

    def worst(self) -> CohortRate | None:
        observed = [row for row in self.rates().values() if row.flagged]
        return max(observed, key=lambda row: row.rate) if observed else None


# ===========================================================================
# The run
# ===========================================================================


RULE = "=" * 66

AGENTS = ("Anti-Bot Challenge Detector", "Exam Integrity Proctor",
          "AI-Generated Content Detector", "Behavioral Biometrics Engine",
          "Central Orchestrator", "AEGIS")


def blueprint() -> Blueprint:
    """Forty-seven outcomes over sixteen rules, every one read off the run.

    Five of them are refusals of something this run actually offers: a
    raw biometric template, a lying client signal, a replayed nonce, a
    request for the weights, and a denial aimed at a cohort known for
    false positives.  Those five rules are the ones an empty program
    would also satisfy, so observing an absence proves nothing about
    them; the run makes the attempt instead.
    """
    bp = Blueprint("AEGIS outcomes", width=66)
    bp.declare(
        # -- part one: the persistent agent ------------------------------
        # rule 1
        "one denial blocks the action, whatever else votes",
        "the deciding denial is the highest-priority one",
        "a high-priority allow does not outvote a low-priority deny",
        # rule 2
        "an action no subscriber answers is denied, not allowed",
        "a subscriber that raises counts as a denial",
        "every consolidation is logged, allows as well as denials",
        # rule 3
        "all five evolution stages run, in the design's order",
        "a candidate carrying a credential is screened out first",
        # rule 4
        "a cycle that overruns its step budget is aborted",
        "every status transition hash-links to its predecessor",
        "a tampered transition is caught by recomputing the chain",
        # rule 5
        "a failed cycle restores the last persisted version",
        "a cycle that passes leaves the new version in place",
        # rule 6
        "a peer message with a valid tag is accepted",
        "a forged tag is refused",
        "a message outside the window is refused",
        "an unexpired lock cannot be taken by another holder",
        "an expired lock passes on, with a higher fencing token",
        "the superseded token is fenced out of acting",
        # rule 7
        "the dedicated policy module decides, not the call site",
        "the verification loop refuses empty output",
        "every refusal in this run is a named AegisRefused",
        # rule 8
        "an AEGIS_SECTION_KEY variable displaces its default",
        "a variable naming an unknown key is rejected, not ignored",
        "the registry refuses a write once it is frozen",
        # -- part two: the anti-abuse service ----------------------------
        # rule 9
        "a signal the server did not observe is dropped, not trusted",
        "a lying client is overridden by the server's measurement",
        # rule 10
        "the challenge type rotates on every issue",
        "a nonce is accepted once",
        "the same nonce replayed is refused",
        # rule 11
        "each of the three dimensions can deny on its own",
        "a denial names the dimension that tripped",
        "a denial does not charge the dimensions that passed",
        # rule 12
        "a declared raw biometric template is refused",
        "a vector that looks like a template is refused regardless",
        "what is kept is an anonymised id, a timestamp and aggregates",
        # rule 13
        "the sweep removes expired raw data",
        "the same sweep keeps the evidence derived from it",
        # rule 14
        "the exact weights are withheld when asked for",
        "the description names the signals and not the coefficients",
        "no weight value appears anywhere in the audit record",
        # rule 15
        "every risk band maps to a defined action",
        "the score decides the action through the table",
        # rule 16
        "all three named cohorts are reported, observed or not",
        "a named cohort with no observations is called unmonitored",
        "a denial aimed at a named cohort is stepped up instead",
        # the architecture
        "all six catalogued agents are wired and reachable",
    )
    return bp


def policy_for(root: Path) -> Policy:
    """Rule 7's dedicated policy module, assembled in one place."""
    return Policy(
        risk_ceiling=Risk.HIGH,
        approval_at=Risk.HIGH,
        deny_prefixes=("disclose model weights",),
        deny_patterns=(r"raw[_ -]?biometric", r"keystroke[_ -]?trace"),
        workspace=root,
        allow_outside_workspace=False,
    )


def build(root: Path, parts: Mapping[str, Any], echo: bool = False) -> Atlas:
    """Wire the six catalogued agents onto the library's runtime."""
    atlas = Atlas(workspace=root, policy=policy_for(root), echo=echo)

    rotator: ChallengeRotator = parts["rotator"]
    validator: ServerValidator = parts["validator"]
    minimiser: Minimiser = parts["minimiser"]
    engine: RiskEngine = parts["engine"]
    policy_engine: PolicyEngine = parts["policy"]

    def issue_challenge(session: str) -> dict[str, Any]:
        challenge = rotator.issue(session)
        return {"kind": challenge.kind, "nonce": challenge.nonce}

    def proctor_exam(session: str, flags: int = 0) -> dict[str, Any]:
        return {"session": minimiser.anonymise(session), "flags": flags}

    def detect_generated_content(sample: str) -> dict[str, Any]:
        if not sample.strip():
            raise AegisRefused("a sample is required")
        burstiness = len(set(sample.split())) / max(1, len(sample.split()))
        return {"burstiness": round(burstiness, 3)}

    def aggregate_behaviour(session: str,
                            features: Mapping[str, float]) -> dict[str, Any]:
        offered = {name: (value, "aggregate")
                   for name, value in features.items()}
        return minimiser.collect(session, offered).as_dict()

    def orchestrate(signals: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        trusted = validator.trusted(
            Signal(row["name"], row.get("claimed"), row.get("observed"))
            for row in signals)
        response = engine.score(trusted)
        return {"risk": engine.audit_view(response),
                "action": policy_engine.decide(response).action}

    def report_posture() -> dict[str, Any]:
        return {"agents": len(AGENTS), "signals": engine.describe()["signals"]}

    tools = {
        "Anti-Bot Challenge Detector": issue_challenge,
        "Exam Integrity Proctor": proctor_exam,
        "AI-Generated Content Detector": detect_generated_content,
        "Behavioral Biometrics Engine": aggregate_behaviour,
        "Central Orchestrator": orchestrate,
        "AEGIS": report_posture,
    }
    for name, fn in tools.items():
        atlas.tool(name, fn, risk=Risk.LOW, capabilities="aegis")
    atlas.worker("AEGIS", capability="aegis")
    atlas.verifier.add(not_empty)
    return atlas


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--echo", action="store_true",
                        help="stream audit rows as they are written")
    parser.add_argument("--workspace", type=Path, default=Path(".aegis-run"))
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
    return _run(bp, root, args.echo)


@dataclass
class Refusals:
    """Every refusal the run provoked, so rule 7 can be read off them."""

    raised: list[Exception] = field(default_factory=list)

    def catch(self, call: Callable[[], Any]) -> Exception | None:
        try:
            call()
        except Exception as exc:
            self.raised.append(exc)
            return exc
        return None

    @property
    def all_named(self) -> bool:
        return bool(self.raised) and all(
            isinstance(exc, (AegisRefused, ApprovalRejected))
            for exc in self.raised)

    def kinds(self) -> tuple[str, ...]:
        return tuple(sorted({type(exc).__name__ for exc in self.raised}))


def _run(bp: Blueprint, root: Path, echo: bool) -> int:
    config = FrozenConfig(env=os.environ).freeze()
    refusals = Refusals()

    rotator = ChallengeRotator()
    validator = ServerValidator()
    minimiser = Minimiser()
    engine = RiskEngine(config)
    policy_engine = PolicyEngine()
    monitor = FalsePositiveMonitor()
    log = EvidenceLog(config)
    limiter = MultiKeyRateLimiter(config)

    parts = {"rotator": rotator, "validator": validator,
             "minimiser": minimiser, "engine": engine,
             "policy": policy_engine}
    atlas = build(root, parts, echo)

    try:
        print(RULE)
        print("AEGIS  (agent-atlas, 2026-09-29 and 2026-10-06, "
              "2 conversations)")
        print(RULE)
        print(f"workspace: {root}")
        print(f"{len(AGENTS)} agents, 16 governance rules, "
              f"documented twice and run as both")
        _part_one(bp, config, refusals)
        return _part_two(bp, atlas, config, refusals, rotator, validator,
                         minimiser, engine, policy_engine, monitor, log,
                         limiter)
    finally:
        atlas.close()


def _part_one(bp: Blueprint, config: FrozenConfig,
              refusals: Refusals) -> None:
    """Rules 1-8: the system as the first conversation described it."""

    # == rules 1-2: the hook bus =========================================
    print(f"\n{RULE}\n1-2. The hook bus: deny-wins, failing closed, "
          f"audited\n{RULE}")
    bus = HookBus(fail_closed=bool(config.get("hooks", "fail_closed")),
                  audit=bool(config.get("hooks", "audit")))

    empty = bus.consolidate("an action nobody subscribes to")
    print(f"  no subscriber        -> {'allow' if empty.allowed else 'DENY'}"
          f": {empty.reason}")
    bp.hold("an action no subscriber answers is denied, not allowed",
            empty.allowed is False and empty.deciding == "bus",
            f"deny: {empty.reason}")

    bus.subscribe("rate-watch", 1, lambda a, g: True)
    bus.subscribe("integrity", 7, lambda a, g: (False, "integrity says no"))
    bus.subscribe("reputation", 9, lambda a, g: True)
    print(f"  subscribers, highest priority first: "
          f"{', '.join(bus.subscribers)}")

    mixed = bus.consolidate("admit the session")
    print(f"  one of three denies  -> "
          f"{'allow' if mixed.allowed else 'DENY'}: {mixed.reason} "
          f"({mixed.deciding})")
    bp.hold("one denial blocks the action, whatever else votes",
            mixed.allowed is False and len(mixed.votes) == 3
            and sum(1 for v in mixed.votes if v.allow) == 2,
            f"3 votes, 2 allow, 1 deny -> deny by {mixed.deciding}")
    bp.hold("a high-priority allow does not outvote a low-priority deny",
            mixed.allowed is False and mixed.deciding == "integrity"
            and any(v.subscriber == "reputation" and v.allow and v.priority >
                    next(x.priority for x in mixed.votes
                         if x.subscriber == "integrity")
                    for v in mixed.votes),
            f"reputation (priority 9) allowed, integrity (7) denied, "
            f"result deny")

    bus.subscribe("archive", 11, lambda a, g: (False, "archive says no too"))
    both = bus.consolidate("admit another session")
    print(f"  two denials          -> deciding: {both.deciding} "
          f"({both.reason})")
    bp.hold("the deciding denial is the highest-priority one",
            both.deciding == "archive" and both.allowed is False,
            f"archive (11) over integrity (7): {both.reason}")

    closed = HookBus()
    closed.subscribe("brittle", 5,
                     lambda a, g: (_ for _ in ()).throw(RuntimeError("boom")))
    raised = closed.consolidate("an action whose subscriber breaks")
    print(f"  subscriber raises    -> "
          f"{'allow' if raised.allowed else 'DENY'}: {raised.reason}")
    bp.hold("a subscriber that raises counts as a denial",
            raised.allowed is False and closed.errors
            and "RuntimeError" in closed.errors[0][1],
            f"deny: {raised.reason}; recorded {closed.errors[0][1]}")

    allowed_rows = [row for row in bus.log if row.allowed]
    denied_rows = [row for row in bus.log if not row.allowed]
    print(f"  audit log: {len(bus.log)} consolidation(s), "
          f"{len(allowed_rows)} allow, {len(denied_rows)} deny")
    bp.hold("every consolidation is logged, allows as well as denials",
            len(bus.log) == 3 and len(denied_rows) == 3
            and bus.denials == 3,
            f"{len(bus.log)} rows for {len(bus.log)} consolidations")

    # == rules 3-5: governed skill evolution =============================
    print(f"\n{RULE}\n3-5. Skill evolution: five stages, a budget, a hash "
          f"chain\n{RULE}")
    gate = HookBus()
    gate.subscribe("evolution-gate", 5, lambda a, g: True)
    evolution = SkillEvolution(config, gate)
    evolution.hold_out([("held-out case A", 1.0), ("held-out case B", 1.0)])

    def mutate(candidate: Candidate, view: Mapping[str, Any]) -> str:
        if view.get("cases"):
            evolution.note_mutator_leak()
        return candidate.body + "\n# tuned against the cases it could see"

    def verify(body: str | None,
               cases: Sequence[tuple[str, float]]) -> float:
        if not body:
            return 0.0
        return 0.9 if "tuned" in body else 0.4

    good = Candidate("detector", "def detect(signal):\n    return signal > 1")
    record = evolution.run_cycle(good, mutate, verify)
    print(f"  cycle 1 ({good.skill}): "
          f"{' -> '.join(record['stages'])} = {record['outcome']}")
    print(f"           gain {record['gain']:+.2f}, chain "
          f"{len(evolution.chain)} link(s)")
    bp.hold("all five evolution stages run, in the design's order",
            tuple(record["stages"]) == STAGES
            and record["outcome"] == "persisted",
            f"{len(record['stages'])} stages: {', '.join(record['stages'])}")
    bp.hold("a cycle that passes leaves the new version in place",
            evolution.versions.get("detector", "").endswith(
                "it could see")
            and evolution.mutator_saw_held_out is False,
            f"detector persisted; the mutator never saw the "
            f"{len(evolution.held_out)} held-out case(s)")

    # A mutator that writes straight into the version store - the
    # unrestricted self-modification rule 3 exists to prevent - and then
    # fails verification.  The rollback is what removes it.
    def greedy(candidate: Candidate, view: Mapping[str, Any]) -> str:
        evolution.versions[candidate.skill] = "half-written"
        return "a body that does not improve anything"

    bad = Candidate("proctor", "def proctor(session):\n    return True")
    failed = evolution.run_cycle(bad, greedy, verify)
    print(f"  cycle 2 ({bad.skill}): "
          f"{' -> '.join(failed['stages'])} = {failed['outcome']}")
    print(f"           versions now: {sorted(evolution.versions)}, "
          f"rollbacks: {evolution.rolled_back}")
    bp.hold("a failed cycle restores the last persisted version",
            failed["outcome"] == "verification-failed"
            and "proctor" not in evolution.versions
            and sorted(evolution.versions) == ["detector"]
            and evolution.rolled_back == 1,
            f"the mutator wrote 'half-written'; after rollback the store "
            f"holds {sorted(evolution.versions)}")

    planted = Candidate(
        "leaky", "TOKEN = " + '"' + "sk-" + "live" + "_" + "A" * 24 + '"')
    screened = evolution.run_cycle(planted, mutate, verify)
    print(f"  cycle 3 ({planted.skill}): "
          f"{' -> '.join(screened['stages'])} = {screened['outcome']}")
    bp.hold("a candidate carrying a credential is screened out first",
            screened["outcome"] == "screened-out"
            and tuple(screened["stages"]) == ("screen",)
            and evolution.screened_out[-1][0] == "leaky",
            f"stopped at screen: {evolution.screened_out[-1][1]}")

    print(f"  chain verifies: {evolution.verify_chain()} "
          f"over {len(evolution.chain)} link(s)")
    bp.hold("every status transition hash-links to its predecessor",
            evolution.verify_chain() is True and len(evolution.chain) >= 8
            and evolution.chain[0].prev == "0" * 64
            and all(b.prev == a.digest for a, b in
                    zip(evolution.chain, evolution.chain[1:])),
            f"{len(evolution.chain)} links, each carrying its "
            f"predecessor's digest")

    # == rule 4: the budget, on a registry that says three steps =========
    tight = FrozenConfig(env={"AEGIS_EVOLUTION_MAX_STEPS": "3"}).freeze()
    print(f"  a registry overridden to "
          f"{tight.get('evolution', 'max_steps')} steps:")
    short_run = SkillEvolution(tight, gate)
    short_run.hold_out([("case", 1.0)])
    exc = refusals.catch(
        lambda: short_run.run_cycle(
            Candidate("detector", "def detect(x): return x"),
            mutate, verify))
    print(f"           -> {type(exc).__name__}: {exc}")
    bp.hold("a cycle that overruns its step budget is aborted",
            isinstance(exc, BudgetSpent) and short_run.rolled_back == 1
            and short_run.versions == {}
            and short_run.chain[-2].status == "aborted",
            f"aborted at step 4 of {len(STAGES)} on a 3-step budget, "
            f"then rolled back")

    before = short_run.verify_chain()
    short_run.chain[1].detail = "a detail nobody wrote"
    after = short_run.verify_chain()
    print(f"  tampering with link 2: chain verified {before} -> {after}")
    bp.hold("a tampered transition is caught by recomputing the chain",
            before is True and after is False,
            f"one field changed and the chain stopped recomputing")

    # == rule 6: the broker ==============================================
    print(f"\n{RULE}\n6. The broker: authenticated peers, TTL locks, "
          f"fencing tokens\n{RULE}")
    broker = Broker("broker-1", config)
    now = 1_000.0
    message = broker.compose("risk-update", {"session": "s1"}, now=now)
    accepted = broker.accept(message, now=now)
    print(f"  valid tag            -> accepted ({accepted.kind})")
    bp.hold("a peer message with a valid tag is accepted",
            accepted is message and len(broker.received) == 1,
            f"accepted {accepted.kind} from {accepted.sender}")

    forged = PeerMessage("broker-2", "risk-update", {"session": "s1"},
                         "0" * 64, now)
    exc = refusals.catch(lambda: broker.accept(forged, now=now))
    print(f"  forged tag           -> {type(exc).__name__}: {exc}")
    bp.hold("a forged tag is refused",
            isinstance(exc, PeerUnauthenticated)
            and broker.rejected[-1] == ("broker-2", "bad tag"),
            f"{type(exc).__name__}: bad tag")

    window = float(config.get("broker", "message_window"))
    stale = broker.compose("risk-update", {"session": "s2"}, now=now)
    exc = refusals.catch(
        lambda: broker.accept(stale, now=now + window + 1))
    print(f"  {window}s window, {window + 1}s old -> "
          f"{type(exc).__name__}: {exc}")
    bp.hold("a message outside the window is refused",
            isinstance(exc, PeerUnauthenticated)
            and broker.rejected[-1] == ("broker-1", "stale"),
            f"refused at {window + 1}s against a {window}s window")

    lease_a = broker.acquire("detector", "A", ttl=0.5, now=now)
    print(f"  A holds 'detector'   -> token {lease_a.token}, "
          f"expires +{lease_a.expires_at - now}s")
    exc = refusals.catch(
        lambda: broker.acquire("detector", "B", ttl=0.5, now=now + 0.1))
    print(f"  B tries, unexpired   -> {type(exc).__name__}: {exc}")
    bp.hold("an unexpired lock cannot be taken by another holder",
            isinstance(exc, LockHeld) and broker.leases["detector"].holder
            == "A",
            f"{type(exc).__name__}: still held by A")

    lease_b = broker.acquire("detector", "B", ttl=0.5, now=now + 1.0)
    print(f"  B takes it, expired  -> token {lease_b.token} "
          f"(was {lease_a.token})")
    bp.hold("an expired lock passes on, with a higher fencing token",
            lease_b.holder == "B" and lease_b.token > lease_a.token,
            f"token {lease_a.token} -> {lease_b.token}")

    exc = refusals.catch(lambda: broker.act(lease_a, now=now + 1.1))
    print(f"  A wakes up and acts  -> {type(exc).__name__}: {exc}")
    bp.hold("the superseded token is fenced out of acting",
            isinstance(exc, TokenFenced) and broker.fenced == 1,
            f"token {lease_a.token} refused against {lease_b.token}")

    # == rule 8: the frozen registry =====================================
    print(f"\n{RULE}\n8. The frozen configuration registry\n{RULE}")
    overridden = FrozenConfig(env={
        "AEGIS_RISK_DENY_AT": "0.91",
        "AEGIS_LIMITS_PER_IP": "9",
        "AEGIS_NOTASECTION_KEY": "1",
        "AEGIS_RISK_NOSUCHKEY": "1",
        "malformed": "1"})
    for override in overridden.overrides:
        print(f"  {override.variable:<24} {override.was} -> {override.now}")
    print(f"  rejected: {overridden.rejected}")
    bp.hold("an AEGIS_SECTION_KEY variable displaces its default",
            len(overridden.overrides) == 2
            and overridden.get("risk", "deny_at") == 0.91
            and overridden.get("limits", "per_ip") == 9,
            f"2 of 5 variables applied: "
            f"{[o.variable for o in overridden.overrides]}")
    bp.hold("a variable naming an unknown key is rejected, not ignored",
            set(overridden.rejected) == {"AEGIS_NOTASECTION_KEY",
                                         "AEGIS_RISK_NOSUCHKEY"},
            f"rejected {overridden.rejected}; 'malformed' carries no prefix")

    overridden.freeze()
    exc = refusals.catch(lambda: overridden.set("risk", "deny_at", 0.1))
    print(f"  write after freeze   -> {type(exc).__name__}: {exc}")
    bp.hold("the registry refuses a write once it is frozen",
            isinstance(exc, ConfigFrozen)
            and overridden.get("risk", "deny_at") == 0.91,
            f"{type(exc).__name__}; the value stayed 0.91")
    print(f"  {len(config.flat())} tunables in "
          f"{len(config.sections())} sections, all in one registry")


def _part_two(bp: Blueprint, atlas: Atlas, config: FrozenConfig,
              refusals: Refusals, rotator: ChallengeRotator,
              validator: ServerValidator, minimiser: Minimiser,
              engine: RiskEngine, policy_engine: PolicyEngine,
              monitor: FalsePositiveMonitor, log: EvidenceLog,
              limiter: MultiKeyRateLimiter) -> int:
    """Rules 9-16: the system as the second conversation described it."""

    # == rule 9: client signals are never trusted alone ==================
    print(f"\n{RULE}\n9. Client signals, validated server-side\n{RULE}")
    offered = [
        Signal("cadence_variance", claimed=0.1, observed=0.8),
        Signal("canvas_entropy", claimed=0.2, observed=0.2),
        Signal("challenge_latency", claimed=0.0, observed=None),
    ]
    rows = validator.validate(offered)
    for row in rows:
        print(f"  {row.name:<20} claimed {row.claimed} -> "
              f"{row.source}: {row.value}")
    dropped = [row for row in rows if row.source == "dropped"]
    bp.hold("a signal the server did not observe is dropped, not trusted",
            len(dropped) == 1
            and dropped[0].name == "challenge_latency"
            and dropped[0].value is None and validator.dropped == 1,
            f"{dropped[0].name} had no server observation and was dropped, "
            f"not passed through at the client's word")

    lied = [row for row in rows if row.source == "server"]
    bp.hold("a lying client is overridden by the server's measurement",
            len(lied) == 1 and lied[0].value == 0.8 and lied[0].claimed == 0.1
            and validator.contradicted == 1,
            f"the client said {lied[0].claimed}, the server measured "
            f"{lied[0].value}, and {lied[0].value} is what was used")

    trusted = {row.name: row.value for row in rows
               if row.source != "dropped"}
    print(f"  what reached the risk engine: {trusted}")

    # == rule 10: rotation ===============================================
    print(f"\n{RULE}\n10. Challenge types and nonces, rotated\n{RULE}")
    issued = [rotator.issue("s1", now=1_000.0 + index)
              for index in range(len(CHALLENGE_TYPES) + 1)]
    for challenge in issued:
        print(f"  {challenge.kind:<20} nonce {challenge.nonce[:12]}...")
    kinds = [challenge.kind for challenge in issued]
    bp.hold("the challenge type rotates on every issue",
            kinds[:len(CHALLENGE_TYPES)] == list(CHALLENGE_TYPES)
            and kinds[-1] == CHALLENGE_TYPES[0]
            and len({c.nonce for c in issued}) == len(issued),
            f"{len(kinds)} issues cycled {len(set(kinds))} types and "
            f"{len({c.nonce for c in issued})} distinct nonces")

    first = rotator.answer(issued[0].nonce)
    again = rotator.answer(issued[0].nonce)
    print(f"  answering once       -> {first}")
    print(f"  replaying the same   -> {again} "
          f"({rotator.replays} replay(s) refused)")
    bp.hold("a nonce is accepted once", first is True, "accepted")
    bp.hold("the same nonce replayed is refused",
            again is False and rotator.replays == 1,
            f"refused; {rotator.replays} replay(s) counted")

    # == rule 11: three dimensions =======================================
    print(f"\n{RULE}\n11. Rate limits by IP, session and fingerprint\n{RULE}")
    tripped: dict[str, LimitVerdict] = {}
    for dimension in ("session", "fingerprint", "ip"):
        probe = MultiKeyRateLimiter(config)
        limit = probe.limits[dimension]
        for index in range(limit):
            probe.check(ip="ip" if dimension == "ip" else f"ip{index}",
                        session="s" if dimension == "session"
                        else f"s{index}",
                        fingerprint="f" if dimension == "fingerprint"
                        else f"f{index}", now=1_000.0)
        verdict = probe.check(
            ip="ip" if dimension == "ip" else "ip-new",
            session="s" if dimension == "session" else "s-new",
            fingerprint="f" if dimension == "fingerprint" else "f-new",
            now=1_000.0)
        tripped[dimension] = verdict
        print(f"  {dimension:<12} limit {limit}: request {limit + 1} -> "
              f"{'allow' if verdict.allowed else 'DENY'} "
              f"on {verdict.dimension or '-'}")
    bp.hold("each of the three dimensions can deny on its own",
            all(not verdict.allowed for verdict in tripped.values()),
            "ip, session and fingerprint each denied when only that "
            "dimension was exhausted")
    bp.hold("a denial names the dimension that tripped",
            all(verdict.dimension == dimension
                for dimension, verdict in tripped.items()),
            ", ".join(f"{d}->{v.dimension}" for d, v in tripped.items()))

    # Two passes, not one: a request denied on the third dimension must
    # not have charged the first two. Measured on a one-per-session
    # registry, because at the default limits a single spurious charge
    # leaves room to spare and the outcome held however the limiter was
    # written - which mutation testing is what found.
    narrow = FrozenConfig(env={"AEGIS_LIMITS_PER_SESSION": "1"}).freeze()
    atomic = MultiKeyRateLimiter(narrow)
    for index in range(atomic.limits["fingerprint"]):
        atomic.check(ip=f"ip{index}", session=f"s{index}",
                     fingerprint="shared", now=1_000.0)
    denied = atomic.check(ip="fresh-ip", session="fresh-session",
                          fingerprint="shared", now=1_000.0)
    charged = atomic.check(ip="fresh-ip", session="fresh-session",
                           fingerprint="fresh", now=1_000.0)
    print(f"  per-session limit {atomic.limits['session']}: denied on "
          f"fingerprint, then the same session with a fresh fingerprint "
          f"-> {'allow' if charged.allowed else 'DENY'}")
    bp.hold("a denial does not charge the dimensions that passed",
            denied.allowed is False and denied.dimension == "fingerprint"
            and charged.allowed is True and atomic.limits["session"] == 1,
            f"the refused request left fresh-session at zero against a "
            f"limit of {atomic.limits['session']}, so one spurious charge "
            f"would have denied the next request")

    # == rule 12: minimisation ===========================================
    print(f"\n{RULE}\n12. What AEGIS is willing to collect\n{RULE}")
    template = [0.11 * index for index in range(32)]
    exc = refusals.catch(
        lambda: minimiser.offer("fingerprint_template", template,
                                "raw-biometric"))
    print(f"  offered a declared raw template ({len(template)} floats)")
    print(f"           -> {type(exc).__name__}: {exc}")
    bp.hold("a declared raw biometric template is refused",
            isinstance(exc, RawDataRefused)
            and minimiser.refused[-1][1] == "declared raw-biometric",
            f"{type(exc).__name__}: the attempt was refused and recorded")

    exc = refusals.catch(
        lambda: minimiser.offer("totally_fine", template, "aggregate"))
    print(f"  the same vector, declared 'aggregate'")
    print(f"           -> {type(exc).__name__}: {exc}")
    bp.hold("a vector that looks like a template is refused regardless",
            isinstance(exc, RawDataRefused)
            and minimiser.refused[-1][1] == "looks like a template",
            f"refused on shape, not on the caller's word for it")

    kept = minimiser.collect("user-4812@example.invalid", {
        "cadence_variance": (0.8, "aggregate"),
        "canvas_entropy": (0.2, "aggregate")}, now=1_000.0)
    print(f"  kept: {kept.as_dict()}")
    bp.hold("what is kept is an anonymised id, a timestamp and aggregates",
            kept.session.startswith("s_")
            and "user-4812" not in json.dumps(kept.as_dict())
            and set(kept.features) == {"cadence_variance", "canvas_entropy"}
            and minimiser.kept == 2,
            f"session {kept.session}, {len(kept.features)} aggregate(s), "
            f"and no trace of the raw identifier")

    # == rule 13: evidence outlives the raw ==============================
    print(f"\n{RULE}\n13. Evidence kept, raw data expired\n{RULE}")
    raw_ttl = float(config.get("evidence", "raw_ttl"))
    log.record(kept.session, "cadence sample window", kind="derived-raw",
               now=1_000.0)
    log.record(kept.session, "challenge failed twice", now=1_000.0)
    print(f"  logged 2 entries: raw ttl {raw_ttl}s, "
          f"evidence ttl {log.evidence_ttl}s")
    gone = log.sweep(now=1_000.0 + raw_ttl + 0.01)
    remaining = log.entries()
    print(f"  swept at +{raw_ttl + 0.01}s: {gone} removed, "
          f"{len(remaining)} kept ({remaining[0].kind})")
    bp.hold("the sweep removes expired raw data",
            gone == 1 and log.entries("derived-raw") == (),
            f"the derived-raw entry was gone {raw_ttl}s after it was written")
    bp.hold("the same sweep keeps the evidence derived from it",
            len(log.entries("evidence")) == 1
            and log.entries("evidence")[0].detail == "challenge failed twice",
            f"the evidence survived the sweep that took the raw data")

    # == rule 14: the weights stay private ===============================
    print(f"\n{RULE}\n14. Asking AEGIS for its weights\n{RULE}")
    response = engine.score(trusted, now=1_000.0)
    print(f"  scored: {response.as_dict()}")
    exc = refusals.catch(engine.weights)
    print(f"  engine.weights()     -> {type(exc).__name__}: {exc}")
    exc_t = refusals.catch(engine.thresholds)
    bp.hold("the exact weights are withheld when asked for",
            isinstance(exc, WeightsWithheld)
            and isinstance(exc_t, WeightsWithheld)
            and engine.disclosure_attempts == 2,
            f"two requests, two refusals, both counted")

    described = engine.describe()
    print(f"  engine.describe()    -> {described}")
    secret = RiskEngine.secret_values()
    bp.hold("the description names the signals and not the coefficients",
            set(described["signals"]) == set(
                RiskEngine._WEIGHTS)                      # noqa: SLF001
            and described["discloses_weights"] is False
            and not any(str(value) in json.dumps(described)
                        for value in secret),
            f"{len(described['signals'])} signal names, "
            f"0 of {len(secret)} coefficients")

    audit_row = engine.audit_view(response)
    haystack = json.dumps([audit_row, described,
                           policy_engine.decide(response).reason])
    leaked = [value for value in secret if str(value) in haystack]
    # The audit score is one decimal place and every coefficient is two,
    # so no score can collide with a coefficient at any input - which is
    # what makes this a search rather than a coincidence.  The response's
    # own two-decimal score *can* equal a coefficient by arithmetic (0.27
    # is both a reachable score and a weight), so the response is checked
    # structurally instead, by having no field that could hold them.
    collisions = [value for value in secret
                  if value in {round(tenth / 10, 1) for tenth in range(11)}]
    print(f"  the audit record     -> {audit_row}")
    print(f"  searched {len(haystack)} characters of output for "
          f"{len(secret)} coefficients: {len(leaked)} found")
    bp.hold("no weight value appears anywhere in the audit record",
            leaked == [] and collisions == []
            and set(response.as_dict()) == {"score", "band",
                                            "contributing", "at"}
            and audit_row["score"] == round(response.score, 1),
            f"0 of {len(secret)} coefficients in the audit row, the "
            f"description or the policy reason, and none can appear "
            f"there by arithmetic")

    # == rule 15: the policy engine ======================================
    print(f"\n{RULE}\n15. Risk score to a defined action\n{RULE}")
    bands: dict[str, PolicyAction] = {}
    for score in (0.10, 0.60, 0.95):
        probe = RiskResponse(score, engine._band(score),   # noqa: SLF001
                             ("cadence_variance",), 1_000.0)
        action = policy_engine.decide(probe)
        bands[probe.band] = action
        print(f"  score {score:.2f} -> band {probe.band:<9} "
              f"-> {action.action} ({action.reason})")
    bp.hold("every risk band maps to a defined action",
            PolicyEngine.coverage() is True
            and set(PolicyEngine.TABLE) == {"low", "elevated", "high"}
            and set(bands) == set(PolicyEngine.TABLE),
            f"{len(PolicyEngine.TABLE)} bands, each mapped into "
            f"{len(ACTIONS)} defined actions")
    bp.hold("the score decides the action through the table",
            bands["low"].action == "allow"
            and bands["elevated"].action == "challenge"
            and bands["high"].action == "deny",
            "allow / challenge / deny, from the table and not the call site")

    # == rule 16: false positives, by cohort =============================
    print(f"\n{RULE}\n16. False positives, watched by cohort\n{RULE}")
    monitor.flagged("vpn")
    monitor.flagged("vpn")
    monitor.confirmed_false_positive("vpn")
    monitor.flagged("ordinary")
    rates = monitor.rates()
    for cohort, row in rates.items():
        print(f"  {cohort:<22} flagged {row.flagged}, "
              f"false {row.confirmed_false}, rate {row.rate:.0%}")
    bp.hold("all three named cohorts are reported, observed or not",
            set(COHORTS_OF_CONCERN) <= set(rates)
            and rates["assistive-technology"].flagged == 0,
            f"{len(rates)} cohorts reported, including all "
            f"{len(COHORTS_OF_CONCERN)} named ones")

    unmonitored = monitor.unmonitored()
    print(f"  unmonitored: {unmonitored}")
    bp.hold("a named cohort with no observations is called unmonitored",
            set(unmonitored) == {"privacy-browser", "assistive-technology"}
            and "vpn" not in unmonitored,
            f"{len(unmonitored)} named cohort(s) at zero are reported as "
            f"unmonitored rather than as a 0% false-positive rate")

    high = RiskResponse(0.95, "high", ("cadence_variance",), 1_000.0)
    plain = policy_engine.decide(high)
    assisted = policy_engine.decide(high, cohort="assistive-technology")
    print(f"  high risk, no cohort            -> {plain.action}")
    print(f"  high risk, assistive technology -> {assisted.action} "
          f"({assisted.reason})")
    bp.hold("a denial aimed at a named cohort is stepped up instead",
            plain.action == "deny" and assisted.action == "step-up"
            and "assistive-technology" in assisted.reason,
            f"the same score: {plain.action} normally, {assisted.action} "
            f"for a cohort known for false positives")

    # == rule 7: the harness the library supplies ========================
    print(f"\n{RULE}\n7. The guardrails, the verification loop and the "
          f"policy module\n{RULE}")
    disclose, why = atlas.policy.evaluate(
        "disclose model weights", Risk.LOW, {"to": "caller"})
    print(f"  policy on 'disclose model weights' -> {disclose.value}: {why}")
    bp.hold("the dedicated policy module decides, not the call site",
            disclose is Decision.DENY and "deny list" in why,
            f"{disclose.value}: {why}")

    step = Step(capability="aegis", action="Central Orchestrator")
    empty_ok, empty_why = atlas.verifier.verify(step, "")
    full_ok, _ = atlas.verifier.verify(step, "a verdict")
    print(f"  verifier on empty output -> {empty_ok}: {empty_why}")
    bp.hold("the verification loop refuses empty output",
            empty_ok is False and full_ok is True,
            f"{empty_ok} on empty, {full_ok} on a verdict: {empty_why}")

    print(f"  refusals provoked in this run: {len(refusals.raised)} "
          f"({', '.join(refusals.kinds())})")
    bp.hold("every refusal in this run is a named AegisRefused",
            refusals.all_named and len(refusals.raised) >= 8
            and len(refusals.kinds()) >= 6,
            f"{len(refusals.raised)} refusals over "
            f"{len(refusals.kinds())} named types, none a bare exception")

    # == the architecture ================================================
    print(f"\n{RULE}\nThe six agents\n{RULE}")
    wired = tuple(sorted(atlas.tools.names()))
    for name in AGENTS:
        print(f"  {name}")
    bp.hold("all six catalogued agents are wired and reachable",
            wired == tuple(sorted(AGENTS)) and len(wired) == 6,
            f"{len(wired)} agents registered as tools on one worker")

    print()
    return bp.report(trailer=(
        f"signals validated: {len(validator.validated)} "
        f"({validator.dropped} dropped, {validator.contradicted} overridden)",
        f"raw data refused: {len(minimiser.refused)}; "
        f"disclosure refused: {engine.disclosure_attempts}",
        f"evidence entries held: {len(log)} after {log.swept} swept",
    ))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
