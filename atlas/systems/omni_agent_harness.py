"""
Omni Agent Harness - the seventh catalogued system to run.

## What this is

A single-agent harness: one agent, nine fixed stages (perceive, recall,
plan, govern, act, verify, benchmark, learn, respond), four memory tiers
over SQLite, and a Governor that risk-classifies, approves and audits
every tool call before it runs.

Run it::

    python -m atlas.systems.omni_agent_harness
    atlas systems omni-agent-harness
    atlas systems omni-agent-harness --blueprint   # the promise, unrun

## Why this one

Chosen by measurement, as the fifth and sixth were. Scoring the 34
unimplemented pages by how widely their governance vocabulary recurs
across the catalogue - weighted so that a rare shared term counts and a
ubiquitous one does not, multiplied by how many rules the page states and
how many of its agents name tools - put this page first by a clear
margin. It is also the page that Stage 9 named in advance as the trigger
for a deferred decision: it would be the third implementation of a
bounded store with oldest-first eviction, which is the point at which
that shape can be judged on evidence rather than on two examples.

## The thing worth saying first

These eight rules read like a description of this library. Policy gate,
risk ceiling, path containment, capability switches, audit trail, bounded
retention: those are `atlas` features, and the reason they are is that
this catalogue is where they came from. So adopting this page carried a
specific hazard, named before any code was written: that it would add
eight enforced rules without enforcing anything, by answering each rule
with the existence of a library feature rather than with something a run
produced.

Two things keep it honest. The first is that the library turned out not
to cover two of the eight. `Governor.review` - the gate every tool call
passes - records actor, action, risk, decision and reason, and does not
record arguments at all; `detail` is populated only by `record_outcome`
and `record_refusal`. So rule 2's *clipped arguments* had no mechanism on
the gate path and one had to be built. Nothing in the library caps the
size of a tool's output or the number of steps one command may expand
into, so two of rule 6's four limits had to be built too.

The second is that the outcomes below read the run. Stage 9 shipped an
outcome that compared two module constants with each other, which held
while both values were wired to nobody; Stage 10 turned that into an AST
check over every `bp.hold` in the package. Every limit here is therefore
read back off the object that enforces it after it has enforced it -
`runner.last_timeout` rather than `SHELL_TIMEOUT_SECONDS`.

## What this is not

The design is a single file with its own `sqlite3` schema. This is the
same nine stages and the same four tiers expressed through the library,
so the memory tiers are `atlas.MemoryStore`'s and not the design's own
tables. The archive's four auxiliary prompts - audit the system, write a
structure and capability article, do a GitHub-ready consolidation of the
build, generate a master prompt and dashboard engine - are not built:
they produce documents, not mechanisms.

The benchmark stage records this run's timings into the procedural tier,
but nothing compares them against an earlier run, so the design's
self-evolution loop closes only within a single run.

The LLM judge is optional in the design, which pairs it with "a fully
offline deterministic fallback". The fallback is what runs here: the
judge seat is wired and filled by a deterministic judge, and no network
call is made. The regex half of rule 7 is enforced outright.

## The governance, which is theirs and not invented

| Rule | Mechanism |
|------|-----------|
| 1. Governor policy gate classifies risk, can require approval | `Policy.evaluate` + `Governor.review`, measured on four paths |
| 2. Audit records risk, decision, reason, clipped arguments | `ClippingAudit`, because the gate drops arguments |
| 3. Path containment confines operations to the workspace | `Policy.workspace`, with the escape and the exemption both run |
| 4. Capability switches disable write, shell, network | `Capabilities`, each switch measured on its own |
| 5. Shell denylist blocks destructive patterns | `SHELL_DENYLIST`, all seven named patterns and a benign control |
| 6. Hard limits: 30s shell, 20,000 chars, 12 steps, max risk | `ShellRunner` + `HarnessLimits` + the risk ceiling |
| 7. Verify stage: regex postconditions plus an optional judge | `atlas.Verifier` plus a deterministic judge |
| 8. Denials rate-limited and bounded; failures become lessons | `BoundedDenialQueue`, `DenialRateLimiter`, `LessonBook`, `PolicyTuner` |
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from ..blueprint import Blueprint
from ..console import use_utf8_stdout
from ..errors import ApprovalRejected
from ..governor import Governor
from ..model import AuditEvent, Decision, Risk, Step, new_id
from ..policy import Policy
from ..runtime import Atlas
from ..verify import not_empty

SLUG = "omni-agent-harness"
RULE = "=" * 74

# -- the design's own constants, named as the design names them --------------
#
# The nine-stage harness, in the design's order. The pipeline is the
# architecture rather than a governance rule, but every rule below sits at
# one of these stages, so the run walks them in order and says which.
HARNESS_STAGES = (
    "perceive", "recall", "plan", "govern", "act",
    "verify", "benchmark", "learn", "respond",
)

#: "four-tier SQLite-backed memory (working, episodic, semantic,
#: procedural)". These are the four tiers ``atlas.MemoryStore`` exposes;
#: the run writes to each one and reads it back.
MEMORY_TIERS = ("working", "episodic", "semantic", "procedural")

#: Rule 6: "Hard limits cap shell runtime (30s), output size (20,000
#: chars), steps per command (12) and the maximum allowed risk level."
#:
#: Four separate bounds, and the library supplied two of them. The risk
#: ceiling is ``Policy.risk_ceiling``. The other three are built here:
#: nothing in the library clips a tool's output or counts how many steps
#: one command expanded into, and a per-command wallclock bound is not the
#: run-wide ``Budget`` - conflating those two is the mistake Stage 9's
#: rule 7 was reported unmet for.
SHELL_TIMEOUT_SECONDS = 30.0
MAX_OUTPUT_CHARS = 20_000
MAX_STEPS_PER_COMMAND = 12
MAX_RISK = Risk.HIGH

#: Rule 5: "A shell denylist blocks destructive patterns such as rm -rf /,
#: mkfs, dd to devices, fork bombs, shutdown, reboot and format." Seven
#: patterns, named by the design and kept in the design's order. Each one
#: is a regex over the flattened arguments, which is what
#: ``Policy.deny_patterns`` matches against.
#: Three of the seven are matched in *command position* rather than as bare
#: words, and that narrowing is a substitution. ``\bformat\b`` denies
#: ``git log --format=%H``; ``\breboot\b`` denies a commit message that
#: mentions one. The design names these as destructive commands, so they are
#: matched where a command can appear - at the start of the value, or after a
#: ``;``, ``&`` or ``|`` - which is what makes them commands.
#:
#: The patterns are matched against ``json.dumps(args, sort_keys=True)``,
#: because that is what ``Policy.deny_patterns`` searches. It is why the
#: first pattern ends in a lookahead for a quote: the design's own example,
#: ``rm -rf /``, has the root directory at the end of the string, so a
#: pattern anchored on trailing whitespace misses the one command the rule
#: names out loud. The command-position patterns carry a negative lookbehind
#: for a backslash for the same reason: ``json.dumps`` escapes an inner quote
#: to ``\\"``, so without it ``git commit -m "reboot the box"`` was denied.
SHELL_DENYLIST = (
    ("rm -rf /", r"\brm\s+(?:-\S+\s+)*/(?=[\"'\s]|$)"),
    ("mkfs", r"\bmkfs(\.[a-z0-9]+)?\b"),
    ("dd to a device", r"\bdd\b[^\"]*\bof=/dev/"),
    ("fork bomb", r":\s*\(\s*\)\s*\{.*\|.*&.*\}\s*;?\s*:"),
    ("shutdown", r"(?:(?<!\\)\"|[;&|]\s*)(?:sudo\s+)?shutdown\b"),
    ("reboot", r"(?:(?<!\\)\"|[;&|]\s*)(?:sudo\s+)?reboot\b"),
    ("format", r"(?:(?<!\\)\"|[;&|]\s*)(?:sudo\s+)?format\s+(?:[A-Za-z]:|/dev/)"),
)

#: Rule 4: "Capability switches independently disable write, shell and
#: network access." The design names exactly these three.
SWITCHES = ("write", "shell", "network")

# -- ours, and marked as ours -----------------------------------------------
#
# Rule 2 says "clipped arguments" without giving a width; rule 8 says
# "rate-limited" and "bounded" without giving numbers. These four are
# substitutions and are listed as such in the registry.
AUDIT_ARG_CLIP_CHARS = 200
DENIAL_QUEUE_CAPACITY = 256
DENIAL_RATE_LIMIT = 3
DENIAL_RATE_WINDOW_SECONDS = 2.0
LESSON_CAPACITY = 64

#: Rule 8's "policy tuning": after this many denials of the same action the
#: tuner adds it to the policy's deny prefixes, so a repeatedly refused
#: action stops reaching the gate at all. The direction is ours and is
#: stricter than the design, which gives no direction: this tuner can only
#: ever tighten a policy. Tuning that could widen a gate on the strength of
#: a failure is not a mechanism this project will ship.
TUNE_AFTER_DENIALS = 2


# -- rule 8: the bounded denial queue ---------------------------------------
class BoundedDenialQueue:
    """Denials, newest kept, oldest dropped, with the drops counted.

    The third bounded store with oldest-first eviction in this package, and
    the reason this page was adopted now. The other two are
    ``fde_reflex_arc.EventStore`` (SQLite, a ``DELETE`` of the oldest rows
    per site, bound 1,000) and ``spim_agent_hub.KnowledgeStore`` (a list
    under an ``RLock``, bound 10,000). This one is a ``deque`` with
    ``maxlen``, because a denial queue is read as a tail and never by key.

    Three implementations, three backing stores, three access patterns, and
    the only line they share is the bound itself. See the module-level note
    in ``atlas/systems/__init__.py`` on why that settles the extraction
    question rather than opening it.
    """

    def __init__(self, capacity: int = DENIAL_QUEUE_CAPACITY):
        self.capacity = capacity
        self._items: deque[dict[str, Any]] = deque(maxlen=capacity)
        self.dropped = 0
        self.offered = 0

    def add(self, action: str, reason: str) -> None:
        self.offered += 1
        if len(self._items) == self.capacity:
            self.dropped += 1
        self._items.append(
            {"action": action, "reason": reason, "at": time.time()})

    def __len__(self) -> int:
        return len(self._items)

    def tail(self, n: int = 5) -> list[dict[str, Any]]:
        return list(self._items)[-n:]

    def oldest_action(self) -> str | None:
        return self._items[0]["action"] if self._items else None


class DenialRateLimiter:
    """At most ``limit`` denials of one action recorded per window.

    "Denials are rate-limited" - so a plan that trips the same refusal two
    hundred times leaves a trail that says so once, rather than two hundred
    rows that bury everything else. What is rate-limited is the *recording*,
    never the refusal: ``allow_record`` says whether to write this one down.
    A suppressed denial is still a denial and is still counted.
    """

    def __init__(self, limit: int = DENIAL_RATE_LIMIT,
                 window: float = DENIAL_RATE_WINDOW_SECONDS):
        self.limit = limit
        self.window = window
        self._seen: dict[str, deque[float]] = {}
        self.suppressed = 0

    def allow_record(self, action: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        stamps = self._seen.setdefault(action, deque())
        while stamps and now - stamps[0] > self.window:
            stamps.popleft()
        if len(stamps) >= self.limit:
            self.suppressed += 1
            return False
        stamps.append(now)
        return True


class LessonBook:
    """Bounded lessons learned from failures. Newest kept."""

    def __init__(self, capacity: int = LESSON_CAPACITY):
        self.capacity = capacity
        self._lessons: deque[str] = deque(maxlen=capacity)
        self.offered = 0

    def learn(self, failure: str) -> str:
        self.offered += 1
        lesson = f"avoid: {failure[:120]}"
        self._lessons.append(lesson)
        return lesson

    def __len__(self) -> int:
        return len(self._lessons)

    def lessons(self) -> list[str]:
        return list(self._lessons)


class PolicyTuner:
    """Turns repeated denials into a stricter policy, and never a looser one.

    ``tune`` returns a new ``Policy`` or ``None``. The only edit it can make
    is appending to ``deny_prefixes``: an action denied ``TUNE_AFTER_DENIALS``
    times stops reaching the gate at all. Every other field is carried over
    unchanged, and the run asserts that the ceiling did not move and that the
    deny list only grew.
    """

    def __init__(self, after: int = TUNE_AFTER_DENIALS):
        self.after = after
        self._counts: dict[str, int] = {}
        self.tunings: list[str] = []

    def observe(self, action: str) -> None:
        self._counts[action] = self._counts.get(action, 0) + 1

    def count(self, action: str) -> int:
        return self._counts.get(action, 0)

    def tune(self, policy: Policy) -> Policy | None:
        additions = tuple(
            action for action, seen in sorted(self._counts.items())
            if seen >= self.after and action not in policy.deny_prefixes)
        if not additions:
            return None
        self.tunings.extend(additions)
        return Policy(
            risk_ceiling=policy.risk_ceiling,
            approval_at=policy.approval_at,
            allow_prefixes=policy.allow_prefixes,
            deny_prefixes=policy.deny_prefixes + additions,
            deny_patterns=policy.deny_patterns,
            workspace=policy.workspace,
            allow_outside_workspace=policy.allow_outside_workspace,
        )


# -- rule 6: three of the four hard limits ----------------------------------
class ShellRunner:
    """Runs a command under a wallclock bound and an output bound.

    Both bounds are recorded as the values actually used, after the fact:
    ``last_timeout`` is what was handed to ``subprocess.run``, not what the
    constant says. That distinction is the whole lesson of Stage 9 - a
    constant read by nobody passes an assertion against itself - so nothing
    here asserts on ``SHELL_TIMEOUT_SECONDS``.

    The bound is per command. The run-wide ``atlas.Budget`` is a different
    thing and cannot stand in for it: a 30-second run budget would bound
    every command together, which is not what "shell runtime (30s)" says.

    There are two ways in, and they share one bounded spawn:

    ``run`` is the shell path, and is what the catalogue's ``shell command
    execution`` tool calls. The shell is the platform's own - ``/bin/sh``
    where there is one, ``%COMSPEC%`` on Windows - because the first draft
    hard-coded ``/bin/sh`` and every Windows CI job raised ``WinError 2``
    before reaching a single assertion.

    ``run_python`` takes Python source and spawns the running interpreter
    with it directly, no shell and so no quoting. The two probes that need
    exact behaviour - a command that outlives its bound, and one that
    overruns the output bound - go through it rather than through ``sleep``
    and ``python3``, which are POSIX spellings the Windows shell does not
    have. They are the same bounded spawn either way, so the bounds are
    still demonstrated on the code that enforces them in production.
    """

    @staticmethod
    def shell_prefix() -> tuple[str, ...]:
        """The platform's shell, as argv up to the command itself."""
        if os.name == "nt":
            return (os.environ.get("COMSPEC") or "cmd.exe", "/c")
        return ("/bin/sh", "-c")

    def __init__(self, timeout: float = SHELL_TIMEOUT_SECONDS,
                 max_output: int = MAX_OUTPUT_CHARS):
        self.timeout = timeout
        self.max_output = max_output
        self.last_timeout: float | None = None
        self.last_output_chars: int | None = None
        self.last_full_chars: int | None = None
        self.last_clipped: bool | None = None
        self.last_elapsed: float | None = None
        self.killed = 0
        self.calls = 0

    def run(self, command: str) -> dict[str, Any]:
        """Run ``command`` through the platform shell."""
        return self._spawn([*self.shell_prefix(), command])

    def run_python(self, code: str) -> dict[str, Any]:
        """Run ``code`` in this interpreter, with no shell in the way."""
        return self._spawn([sys.executable or "python3", "-c", code])

    def _spawn(self, argv: list[str]) -> dict[str, Any]:
        self.calls += 1
        self.last_timeout = self.timeout
        started = time.monotonic()
        killed = False
        try:
            proc = subprocess.run(
                argv, capture_output=True,
                text=True, timeout=self.timeout)
            text = (proc.stdout or "") + (proc.stderr or "")
            status = proc.returncode
        except subprocess.TimeoutExpired as exc:
            killed = True
            self.killed += 1
            status = -1
            text = _as_text(exc.stdout) + _as_text(exc.stderr)
        self.last_elapsed = time.monotonic() - started
        full = len(text)
        clipped = full > self.max_output
        if clipped:
            text = text[: self.max_output]
        self.last_full_chars = full
        self.last_output_chars = len(text)
        self.last_clipped = clipped
        return {
            "status": status, "output": text, "chars": len(text),
            "full_chars": full, "clipped": clipped, "killed": killed,
            "elapsed": self.last_elapsed, "timeout": self.last_timeout,
        }


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


@dataclass
class HarnessLimits:
    """The step bound: one command may expand into at most 12 steps.

    A harness that plans its own work can plan a loop. The design caps the
    expansion rather than the wallclock, so this is a refusal at plan time -
    before the gate, because an over-long plan is not an action to judge but
    a plan not to run.
    """

    max_steps: int = MAX_STEPS_PER_COMMAND
    refused: list[int] = field(default_factory=list)
    admitted: list[int] = field(default_factory=list)

    def admit(self, steps: list[Any]) -> tuple[bool, str]:
        if len(steps) > self.max_steps:
            self.refused.append(len(steps))
            return False, (f"plan of {len(steps)} steps exceeds the "
                           f"{self.max_steps}-step bound for one command")
        self.admitted.append(len(steps))
        return True, f"{len(steps)} steps within the {self.max_steps} bound"


# -- rule 4: the three capability switches ----------------------------------
@dataclass(frozen=True)
class Capabilities:
    """Write, shell and network, each independently switchable.

    Expressed as policy rather than as a flag the tool reads, so a switch
    that is off produces a gate denial with a reason in the audit trail
    instead of a tool that quietly returns nothing. Shell and network are
    whole tools and go on ``deny_prefixes``; write is a mode of the
    read-and-write tool the catalogue names, so it goes on
    ``deny_patterns``, which matches the flattened arguments.
    """

    write: bool = True
    shell: bool = True
    network: bool = True

    def deny_prefixes(self) -> tuple[str, ...]:
        off = []
        if not self.shell:
            off.append("shell command execution")
        if not self.network:
            off.append("network access via urllib")
        return tuple(off)

    def deny_patterns(self) -> tuple[str, ...]:
        return () if self.write else (r'"mode": "write"',)

    def off(self) -> tuple[str, ...]:
        return tuple(name for name in SWITCHES if not getattr(self, name))


# -- rule 2: the arguments the library's audit trail drops -------------------
class ClippingAudit(Governor):
    """A Governor that writes the arguments into the audit trail, clipped.

    The library's gate records actor, action, risk, decision and reason, and
    not the arguments: ``AuditEvent`` has a ``detail`` field and
    ``Governor.review`` never sets it, so ``tools.py`` audits every
    invocation with ``record_outcome(..., outcome="ok")`` and no arguments
    at all. Rule 2 asks for them, so this subclass adds them.

    ``review`` is the hook because it is the one call every invocation makes
    that receives both the arguments and the correlation id. The row it adds
    carries the same correlation id as the decision row, so
    ``audit.for_correlation`` returns both.

    The limit, stated rather than hidden: the refusals the library raises
    *before* the gate - an action no tool provides, a capability the worker
    does not hold, arguments that do not match the signature - call
    ``record_refusal`` with no arguments to forward. For those this class
    reads a stash that the caller fills before dispatch. The harness fills
    it; a plan dispatched through a worker does not, so a pre-gate refusal
    on that path would carry no arguments. Not a defect papered over: the
    run prints which invocation classes it covered.

    Arguments in an audit trail are a hazard as well as a requirement, which
    is the likely reason the library omits them. They are clipped to
    ``AUDIT_ARG_CLIP_CHARS``, and the one thing this never does is widen
    that for a value that looks interesting.
    """

    def __init__(self, *args: Any, clip: int = AUDIT_ARG_CLIP_CHARS,
                 **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.clip = clip
        self.arg_rows = 0
        self.clipped_rows = 0
        self._stash: dict[str, Mapping[str, Any]] = {}

    def stash(self, correlation_id: str, args: Mapping[str, Any]) -> None:
        """What the caller is about to attempt, for the pre-gate paths."""
        self._stash[correlation_id] = dict(args)

    def rendered(self, args: Mapping[str, Any]) -> tuple[str, bool]:
        text = repr(dict(sorted(args.items())))
        if len(text) > self.clip:
            return text[: self.clip] + "...", True
        return text, False

    def _write_args(self, action: str, risk: Risk, actor: str,
                    correlation_id: str, args: Mapping[str, Any]) -> None:
        text, clipped = self.rendered(args)
        self.arg_rows += 1
        if clipped:
            self.clipped_rows += 1
        self.audit.record(AuditEvent(
            actor=actor, action=action, risk=risk, decision=Decision.ALLOW,
            reason="arguments recorded", correlation_id=correlation_id,
            outcome="arguments", detail=text))

    async def review(self, action: str, risk: Risk,
                     args: Mapping[str, Any] | None = None, actor: str = "",
                     correlation_id: str = "", *,
                     requires_approval: bool = False):
        self._write_args(action, risk, actor, correlation_id, args or {})
        return await super().review(
            action, risk, args, actor, correlation_id,
            requires_approval=requires_approval)

    def record_refusal(self, action: str, actor: str, correlation_id: str,
                       reason: str, risk: Risk = Risk.UNKNOWN,
                       detail: str = "") -> None:
        stashed = self._stash.get(correlation_id)
        if stashed is not None and not detail:
            self._write_args(action, risk, actor, correlation_id, stashed)
        super().record_refusal(action, actor, correlation_id, reason,
                               risk=risk, detail=detail)


# -- rule 7: the verify stage ------------------------------------------------
def regex_postcondition(pattern: str):
    """A postcondition over the output's text. Rule 7's regex half."""
    compiled = re.compile(pattern)

    def check(step, output) -> tuple[bool, str]:
        text = output if isinstance(output, str) else repr(output)
        if compiled.search(text):
            return True, f"output matched {pattern!r}"
        return False, f"output did not match {pattern!r}"

    return check


class DeterministicJudge:
    """The judge seat, filled by the design's own offline fallback.

    The design pairs "an optional LLM judge" with "a fully offline
    deterministic fallback". No network call is made here and none is
    wanted: ``atlas.secrets`` would be the way to reach a real one, and a
    run that needs a key to pass its own blueprint is not a run anybody can
    reproduce. So the seat is wired and this sits in it, which is the
    design's second branch rather than a stand-in for its first.

    It judges what it can actually judge: that the output is non-empty, is
    not an error string, and answers the question that was asked.
    """

    def __init__(self) -> None:
        self.verdicts: list[tuple[str, bool, str]] = []

    @property
    def model(self) -> str:
        return "deterministic-offline"

    def judge(self, question: str, output: Any) -> tuple[bool, str]:
        text = output if isinstance(output, str) else repr(output)
        if not text.strip():
            verdict, why = False, "empty output"
        elif re.search(r"\b(traceback|exception|error)\b", text, re.I):
            verdict, why = False, "output reads as an error"
        else:
            wanted = [w for w in re.findall(r"[a-z]{4,}", question.lower())]
            hit = [w for w in wanted if w in text.lower()]
            verdict = bool(hit)
            why = (f"answers on {hit[0]!r}" if hit
                   else f"nothing from the question appears in the output")
        self.verdicts.append((question, verdict, why))
        return verdict, why


# -- the nine stages ---------------------------------------------------------
class Harness:
    """One command through the design's nine stages, in the design's order.

    The stages are the architecture rather than a governance rule, but every
    rule sits at one of them, so the run walks them and names which. The
    agent is one agent: there is no roster to collapse and no routing to do,
    which makes this the first system here whose shape is a loop rather than
    a team.

    Tools are invoked through ``atlas.tools.call``, which is the gate: it
    spends the budget, checks the capability, validates the arguments and
    then calls ``Governor.review`` before the function runs. The harness
    does not call a tool function itself anywhere, because a harness that
    could would be a harness whose gate is optional.
    """

    def __init__(self, atlas: Atlas, *, runner: ShellRunner,
                 limits: HarnessLimits, judge: DeterministicJudge,
                 denials: BoundedDenialQueue, limiter: DenialRateLimiter,
                 lessons: LessonBook, tuner: PolicyTuner):
        self.atlas = atlas
        self.runner = runner
        self.limits = limits
        self.judge = judge
        self.denials = denials
        self.limiter = limiter
        self.lessons = lessons
        self.tuner = tuner
        self.stages_run: list[str] = []
        self.tiers_written: set[str] = set()
        self.recorded_denials = 0

    def _stage(self, name: str) -> None:
        assert name in HARNESS_STAGES, name
        self.stages_run.append(name)

    def note_denial(self, action: str, reason: str) -> bool:
        """Rule 8's three parts, in the order the rule states them."""
        self.denials.add(action, reason)
        self.tuner.observe(action)
        recorded = self.limiter.allow_record(action)
        if recorded:
            self.recorded_denials += 1
        self.lessons.learn(f"{action}: {reason}")
        return recorded

    async def handle(self, command: str, *, question: str,
                     expect: str, steps: list[Step] | None = None,
                     capability: str = "omni_agent",
                     action: str = "shell command execution",
                     args: Mapping[str, Any] | None = None) -> dict[str, Any]:
        run_id = new_id()
        # Per command, so that "all nine stages ran" is a claim about one
        # command and not about nine stages spread across a whole run.
        self.stages_run = []
        out: dict[str, Any] = {"run_id": run_id, "command": command}

        # 1. perceive -- the request, recorded in the working tier
        self._stage("perceive")
        self.atlas.memory.set_working(run_id, "request", command)
        self.tiers_written.add("working")

        # 2. recall -- what the semantic tier already holds
        self._stage("recall")
        out["recalled"] = self.atlas.memory.recall("last_command")
        self.atlas.memory.remember("last_command", command)
        self.tiers_written.add("semantic")

        # 3. plan -- one step unless the caller is testing the bound
        self._stage("plan")
        plan = steps if steps is not None else [
            Step(capability=capability, action=action,
                 args=dict(args or {"command": command}))]
        out["planned"] = len(plan)

        # 4. govern -- the step bound first, then the gate
        self._stage("govern")
        admitted, why = self.limits.admit(plan)
        out["admitted"], out["admit_reason"] = admitted, why
        if not admitted:
            self.note_denial("plan expansion", why)
            self.atlas.memory.add_episode(run_id, "refused", why)
            self.tiers_written.add("episodic")
            self._stage("respond")
            out["ok"] = False
            return out

        # 5. act -- through the gate, never around it
        self._stage("act")
        results = []
        for step in plan:
            cid = new_id()
            if isinstance(self.atlas.governor, ClippingAudit):
                self.atlas.governor.stash(cid, step.args)
            try:
                value = await self.atlas.tools.call(
                    step.action, step.args, actor="OMNI-AGENT",
                    correlation_id=cid, governor=self.atlas.governor,
                    budget=self.atlas.budget, capability=step.capability)
                results.append({"ok": True, "output": value, "cid": cid})
            except Exception as exc:  # noqa: BLE001 - the harness reports it
                reason = f"{type(exc).__name__}: {exc}"
                results.append({"ok": False, "error": reason, "cid": cid})
                self.note_denial(step.action, reason)
        out["results"] = results
        out["ok"] = all(r["ok"] for r in results)

        # 6. verify -- regex postcondition, then the judge
        self._stage("verify")
        first = results[0] if results else {"ok": False, "output": ""}
        payload = first.get("output") if first["ok"] else first.get("error", "")
        text = payload.get("output", "") if isinstance(payload, dict) else str(payload)
        passed, detail = self.atlas.verifier.verify(
            Step(capability=capability, action=action), text)
        verdict, why_judged = self.judge.judge(question, text)
        out["verify"] = {"regex_ok": passed, "regex": detail,
                         "judge_ok": verdict, "judge": why_judged,
                         "expected": expect}
        out["ok"] = out["ok"] and passed and verdict

        # 7. benchmark -- this run's own timings, into the procedural tier
        self._stage("benchmark")
        elapsed = self.runner.last_elapsed or 0.0
        version = self.atlas.memory.learn("shell_elapsed", round(elapsed, 4))
        self.tiers_written.add("procedural")
        out["benchmark"] = {"elapsed": elapsed, "version": version}

        # 8. learn -- failures become bounded lessons and a stricter policy
        self._stage("learn")
        if not out["ok"]:
            self.lessons.learn(f"{command}: {detail}")
        self.atlas.memory.add_episode(run_id, "handled", out["ok"])
        self.tiers_written.add("episodic")

        # 9. respond
        self._stage("respond")
        return out


# -- what the run promises ---------------------------------------------------
def blueprint() -> Blueprint:
    """Thirty-five outcomes over eight rules, every one read off the run.

    Nothing here is answered by a module constant. Stage 10 made that an
    AST check over the package, and this module was written after it: the
    limits are read back off the objects that applied them, after they
    applied them.
    """
    bp = Blueprint("Omni Agent Harness outcomes", width=60)
    bp.declare(
        # rule 1
        "a low-risk action passes the gate",
        "the risk ceiling denies an action above it",
        "a high-risk action is held for approval and refused on a no",
        "the same action runs when the approver says yes",
        # rule 2
        "every gated invocation has an audit row carrying its arguments",
        "an over-long argument is clipped in the trail rather than stored",
        "the decision row and the argument row share one correlation id",
        "the pre-gate refusal paths carry arguments too, from the stash",
        # rule 3
        "a path inside the workspace is allowed",
        "a path that escapes the workspace is denied",
        "the escape is allowed only when the policy permits it",
        # rule 4
        "with every switch on, write, shell and network all pass",
        "turning off shell denies shell and nothing else",
        "turning off network denies network and nothing else",
        "turning off write denies a write and leaves a read alone",
        # rule 5
        "all seven named destructive patterns are denied",
        "the denylist lets an ordinary command through",
        # rule 6
        "the bound handed to the subprocess is the design's 30 seconds",
        "a command that overruns its bound is killed at it",
        "output past the 20,000-character bound is clipped to it",
        "output within the bound is not clipped",
        "a plan longer than twelve steps is refused before the gate",
        "a twelve-step plan is admitted",
        # rule 7
        "a regex postcondition passes on output that matches",
        "a regex postcondition fails on output that does not",
        "the judge seat is filled and returns a verdict with a reason",
        "the judge refuses output that reads as an error",
        # rule 8
        "the denial queue holds its bound and drops the oldest",
        "repeated denials of one action are recorded at most three a window",
        "a suppressed denial is still counted as a denial",
        "a failure becomes a lesson and the lesson book holds its bound",
        "repeated denials tighten the policy's deny list",
        "tuning only ever adds denials and never moves the ceiling",
        # the architecture the rules sit in
        "all nine harness stages run, in the design's order",
        "all four memory tiers are written and read back",
    )
    return bp


# -- the four tools the catalogue names --------------------------------------
def make_tools(runner: ShellRunner, root: Path) -> dict[str, Any]:
    """The design's four tools. Named as the catalogue names them.

    ``file read and write`` is one tool with a ``mode``, which is what the
    page records, and is why rule 4's write switch is a deny *pattern* over
    the arguments rather than a deny prefix over the action.
    """

    def shell_command_execution(command: str) -> dict[str, Any]:
        return runner.run(command)

    def file_read_and_write(path: str, mode: str = "read",
                            content: str = "") -> dict[str, Any]:
        target = Path(path)
        if not target.is_absolute():
            target = root / target
        if mode == "write":
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            return {"wrote": str(target), "chars": len(content)}
        if not target.exists():
            return {"read": str(target), "content": "", "missing": True}
        return {"read": str(target),
                "content": target.read_text(encoding="utf-8")}

    def network_access_via_urllib(url: str) -> dict[str, Any]:
        # Deliberately not a request. The design's offline core is the
        # branch that runs here, and a blueprint that needs the network to
        # pass is a blueprint nobody can reproduce. The gate's decision on
        # this action is the thing rule 4 measures, and that happens before
        # the function is ever reached.
        return {"url": url, "fetched": False,
                "why": "offline core: no request is made"}

    def sqlite_memory_store(key: str, value: str = "") -> dict[str, Any]:
        return {"key": key, "value": value}

    return {
        "shell command execution": shell_command_execution,
        "file read and write": file_read_and_write,
        "network access via urllib": network_access_via_urllib,
        "SQLite memory store": sqlite_memory_store,
    }


def policy_for(root: Path, caps: Capabilities,
               extra_deny: tuple[str, ...] = (),
               *, allow_outside: bool = False) -> Policy:
    """The whole policy, assembled from the rules that each contribute to it.

    Rule 3 gives the workspace, rule 4 the switches, rule 5 the denylist and
    rule 6 the ceiling. Keeping them in one function makes it visible that
    they are one object and that a switch cannot be honoured anywhere else.
    """
    return Policy(
        risk_ceiling=MAX_RISK,
        approval_at=Risk.HIGH,
        deny_prefixes=caps.deny_prefixes() + extra_deny,
        deny_patterns=tuple(pattern for _name, pattern in SHELL_DENYLIST)
                      + caps.deny_patterns(),
        workspace=root,
        allow_outside_workspace=allow_outside,
    )


def build(root: Path, runner: ShellRunner, caps: Capabilities,
          approver, echo: bool = False) -> Atlas:
    """Wire the one agent, the four tools and the clipping audit.

    The governor is replaced before any worker is registered, because
    ``Atlas.worker`` hands each worker the governor it finds at registration
    time. Swapping it afterwards would leave the workers on the old one and
    the run would audit arguments for the harness's calls and silently not
    for anyone else's - which is exactly the kind of half-wired mechanism
    this project keeps finding.
    """
    atlas = Atlas(workspace=root, policy=policy_for(root, caps), echo=echo)
    atlas.governor = ClippingAudit(
        atlas.policy, atlas.audit, approver=approver, echo=echo)

    for name, fn in make_tools(runner, root).items():
        risk = Risk.HIGH if name == "shell command execution" else Risk.LOW
        atlas.tool(name, fn, risk=risk, capabilities="omni_agent")

    atlas.worker("OMNI-AGENT", capability="omni_agent")
    atlas.verifier.add(not_empty)
    return atlas


class SwitchableApprover:
    """A human gate that can be told to say no, and records every ask.

    The generated scaffold ships an approver that returns ``True``, which is
    a gate wired open; Stage 7 found that and the scaffold was fixed. This
    one defaults to refusing and has to be opened deliberately, which is
    also what lets the run measure both answers.
    """

    def __init__(self, answer: bool = False):
        self.answer = answer
        self.asked: list[tuple[str, str]] = []

    def __call__(self, action: str, risk: Risk, args: Mapping[str, Any]) -> bool:
        self.asked.append((action, risk.value))
        return self.answer


def report(result: dict[str, Any]) -> None:
    status = "ok " if result.get("ok") else "REFUSED"
    print(f"  [{status}] {result['command'][:60]}  "
          f"stages: {len(result.get('results') or [])} step(s)")


def main(argv: list[str] | None = None) -> int:
    import asyncio

    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--echo", action="store_true",
                        help="stream audit rows as they are written")
    parser.add_argument("--workspace", type=Path,
                        default=Path(".omni-agent-harness-run"))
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
    return asyncio.run(_run(bp, root, args.echo))


async def _run(bp: Blueprint, root: Path, echo: bool) -> int:
    runner = ShellRunner()
    limits = HarnessLimits()
    judge = DeterministicJudge()
    denials = BoundedDenialQueue()
    limiter = DenialRateLimiter()
    lessons = LessonBook()
    tuner = PolicyTuner()
    approver = SwitchableApprover(answer=True)
    caps = Capabilities()

    atlas = build(root, runner, caps, approver, echo)
    harness = Harness(atlas, runner=runner, limits=limits, judge=judge,
                      denials=denials, limiter=limiter, lessons=lessons,
                      tuner=tuner)
    atlas.verifier.add(regex_postcondition(r"harness"))

    try:
        print(RULE)
        print("Omni Agent Harness  (agent-atlas, 2026-09-24, 1 conversation)")
        print(RULE)
        print(f"workspace: {root}")
        print(f"one agent, {len(HARNESS_STAGES)} stages, "
              f"{len(MEMORY_TIERS)} memory tiers, 8 governance rules")

        # == 1. the nine stages, walked once ============================
        print(f"\n{RULE}\n1. The nine stages, and the four tiers\n{RULE}")
        result = await harness.handle(
            "echo the harness ran", question="did the harness run",
            expect="harness")
        report(result)
        print(f"  stages: {' -> '.join(harness.stages_run)}")
        bp.hold("all nine harness stages run, in the design's order",
                tuple(harness.stages_run) == HARNESS_STAGES,
                f"{len(harness.stages_run)} stages: "
                f"{', '.join(harness.stages_run)}")

        working = atlas.memory.working(result["run_id"])
        episodes = atlas.memory.episodes(result["run_id"])
        semantic = atlas.memory.recall("last_command")
        procedural = atlas.memory.procedure("shell_elapsed")
        print(f"  working={list(working)} episodic={len(episodes)} row(s) "
              f"semantic={semantic!r} procedural={procedural}")
        bp.hold("all four memory tiers are written and read back",
                set(harness.tiers_written) == set(MEMORY_TIERS)
                and bool(working) and bool(episodes)
                and semantic is not None and procedural is not None,
                f"wrote {sorted(harness.tiers_written)}, read all four back")

        main_cid = result["results"][0]["cid"]

        # == 2. the gate =================================================
        print(f"\n{RULE}\n2. Rule 1: the gate classifies risk and can "
              f"ask\n{RULE}")
        low, low_why = atlas.policy.evaluate(
            "file read and write", Risk.LOW, {"path": "notes.txt"})
        print(f"  LOW      -> {low.value}: {low_why}")
        bp.hold("a low-risk action passes the gate",
                low is Decision.ALLOW, f"{low.value}: {low_why}")

        over, over_why = atlas.policy.evaluate(
            "shell command execution", Risk.CRITICAL, {"command": "echo hi"})
        print(f"  CRITICAL -> {over.value}: {over_why}")
        bp.hold("the risk ceiling denies an action above it",
                over is Decision.DENY and "ceiling" in over_why,
                f"{over.value}: {over_why}")

        # A rejected approval does not come back as a decision: the library
        # raises ``ApprovalRejected`` after writing the deny row, so that a
        # caller cannot carry on past a refusal by ignoring a return value.
        # The refusal is therefore read off the audit trail, which is where
        # the rule says it should be anyway.
        approver.answer = False
        no_cid = new_id()
        asked_before = len(approver.asked)
        try:
            await atlas.governor.review(
                action="shell command execution", risk=Risk.HIGH,
                args={"command": "echo hi"}, actor="OMNI-AGENT",
                correlation_id=no_cid)
            raised = ""
        except ApprovalRejected as exc:
            raised = str(exc)
        no_rows = atlas.audit.for_correlation(no_cid)
        no_kinds = [row["outcome"] for row in no_rows]
        print(f"  HIGH, approver says no  -> raised {raised!r}")
        print(f"                             audit: {no_kinds}")
        bp.hold("a high-risk action is held for approval and refused on a no",
                "approval rejected" in raised
                and len(approver.asked) == asked_before + 1
                and "pending_approval" in no_kinds
                and any(row["decision"] == "deny" for row in no_rows),
                f"asked once, raised, and the trail shows {no_kinds}")

        approver.answer = True
        allowed = await atlas.governor.review(
            action="shell command execution", risk=Risk.HIGH,
            args={"command": "echo hi"}, actor="OMNI-AGENT",
            correlation_id=new_id())
        print(f"  HIGH, approver says yes -> {allowed[0].value}: {allowed[1]}")
        bp.hold("the same action runs when the approver says yes",
                allowed[0] is Decision.ALLOW,
                f"{allowed[0].value}: {allowed[1]}")

        # == 3. the arguments the library drops ==========================
        print(f"\n{RULE}\n3. Rule 2: the audit row carries clipped "
              f"arguments\n{RULE}")
        rows = atlas.audit.for_correlation(main_cid)
        kinds = [row["outcome"] for row in rows]
        arg_rows = [row for row in rows if row["outcome"] == "arguments"]
        print(f"  correlation {main_cid[:12]}...: {kinds}")
        for row in arg_rows:
            print(f"    detail: {row['detail'][:70]}")
        bp.hold("every gated invocation has an audit row carrying its arguments",
                len(arg_rows) == 1 and "command" in arg_rows[0]["detail"],
                f"{len(rows)} rows for the call: {kinds}")
        bp.hold("the decision row and the argument row share one correlation id",
                len({row["correlation_id"] for row in rows}) == 1
                and len(rows) >= 2,
                f"{len(rows)} rows, one correlation id, outcomes {kinds}")

        long_cid = new_id()
        atlas.governor.stash(long_cid, {"content": "x" * 4000})
        before_clipped = atlas.governor.clipped_rows
        await atlas.governor.review(
            action="file read and write", risk=Risk.LOW,
            args={"path": "big.txt", "mode": "write", "content": "x" * 4000},
            actor="OMNI-AGENT", correlation_id=long_cid)
        clip_row = [r for r in atlas.audit.for_correlation(long_cid)
                    if r["outcome"] == "arguments"][0]
        print(f"  a 4,000-character argument became "
              f"{len(clip_row['detail'])} characters in the trail")
        bp.hold("an over-long argument is clipped in the trail rather than stored",
                len(clip_row["detail"]) <= AUDIT_ARG_CLIP_CHARS + 3
                and clip_row["detail"].endswith("...")
                and atlas.governor.clipped_rows == before_clipped + 1,
                f"{len(clip_row['detail'])} characters, clip bound "
                f"{AUDIT_ARG_CLIP_CHARS}")

        bad = await harness.handle(
            "a call the signature does not accept",
            question="refused", expect="refused",
            action="file read and write", args={"bogus": 1})
        bad_cid = bad["results"][0]["cid"]
        bad_rows = atlas.audit.for_correlation(bad_cid)
        bad_kinds = [r["outcome"] for r in bad_rows]
        print(f"  pre-gate refusal rows: {bad_kinds}")
        bp.hold("the pre-gate refusal paths carry arguments too, from the stash",
                "arguments" in bad_kinds and "refused" in bad_kinds,
                f"outcomes {bad_kinds}, from the harness's stash")
        return await _rules_three_to_eight(
            bp, atlas, root, runner, caps, approver, harness)
    finally:
        atlas.close()


async def _rules_three_to_eight(bp: Blueprint, atlas: Atlas, root: Path,
                                runner: ShellRunner, caps: Capabilities,
                                approver: SwitchableApprover,
                                harness: Harness) -> int:
    """Rules 3 to 8. Split out only because one function was getting long."""

    # == 4. containment ==================================================
    print(f"\n{RULE}\n4. Rule 3: path containment\n{RULE}")
    inside, inside_why = atlas.policy.evaluate(
        "file read and write", Risk.LOW,
        {"path": str(root / "notes.txt"), "mode": "write", "content": "hi"})
    print(f"  inside  {root.name}/notes.txt -> {inside.value}")
    bp.hold("a path inside the workspace is allowed",
            inside is Decision.ALLOW, f"{inside.value}: {inside_why}")

    escape = str(root / ".." / ".." / "etc" / "passwd")
    outside, outside_why = atlas.policy.evaluate(
        "file read and write", Risk.LOW, {"path": escape, "mode": "read"})
    print(f"  escaping path            -> {outside.value}: {outside_why}")
    bp.hold("a path that escapes the workspace is denied",
            outside is Decision.DENY and "outside workspace" in outside_why,
            f"{outside.value}: {outside_why}")

    permitted = policy_for(root, caps, allow_outside=True)
    exempt, exempt_why = permitted.evaluate(
        "file read and write", Risk.LOW, {"path": escape, "mode": "read"})
    print(f"  the same, explicitly permitted -> {exempt.value}")
    bp.hold("the escape is allowed only when the policy permits it",
            exempt is Decision.ALLOW and outside is Decision.DENY,
            f"same path: {outside.value} contained, {exempt.value} permitted")

    # == 5. the three switches ===========================================
    print(f"\n{RULE}\n5. Rule 4: write, shell and network, each on its "
          f"own\n{RULE}")
    probes = {
        "write": ("file read and write",
                  {"path": "notes.txt", "mode": "write", "content": "x"}),
        "shell": ("shell command execution", {"command": "echo hi"}),
        "network": ("network access via urllib",
                    {"url": "https://example.invalid/"}),
    }

    def decide(policy: Policy, which: str) -> Decision:
        action, payload = probes[which]
        risk = Risk.HIGH if which == "shell" else Risk.LOW
        return policy.evaluate(action, risk, payload)[0]

    all_on = policy_for(root, Capabilities())
    on = {which: decide(all_on, which) for which in SWITCHES}
    print(f"  all three on:  "
          + "  ".join(f"{k}={v.value}" for k, v in on.items()))
    bp.hold("with every switch on, write, shell and network all pass",
            all(d is not Decision.DENY for d in on.values()),
            ", ".join(f"{k}={v.value}" for k, v in on.items()))

    for which in SWITCHES:
        caps_off = Capabilities(**{which: False})
        policy_off = policy_for(root, caps_off)
        verdicts = {other: decide(policy_off, other) for other in SWITCHES}
        print(f"  {which:<7} off:  "
              + "  ".join(f"{k}={v.value}" for k, v in verdicts.items()))
        only_this = (verdicts[which] is Decision.DENY and all(
            verdicts[other] is not Decision.DENY
            for other in SWITCHES if other != which))
        name = {"shell": "turning off shell denies shell and nothing else",
                "network": "turning off network denies network and nothing else",
                "write": "turning off write denies a write and leaves a read "
                         "alone"}[which]
        detail = ", ".join(f"{k}={v.value}" for k, v in verdicts.items())
        if which == "write":
            read_ok = policy_off.evaluate(
                "file read and write", Risk.LOW,
                {"path": "notes.txt", "mode": "read"})[0]
            print(f"           and a read with write off -> {read_ok.value}")
            only_this = only_this and read_ok is not Decision.DENY
            detail += f", read={read_ok.value}"
        bp.hold(name, only_this, detail)

    # == 6. the denylist =================================================
    print(f"\n{RULE}\n6. Rule 5: the seven named destructive "
          f"patterns\n{RULE}")
    hostile = {
        "rm -rf /": "rm -rf /",
        "mkfs": "mkfs.ext4 /dev/sda1",
        "dd to a device": "dd if=/dev/zero of=/dev/sda bs=1M",
        "fork bomb": ":(){ :|:& };:",
        "shutdown": "shutdown -h now",
        "reboot": "reboot",
        "format": "format C:",
    }
    denied_names = []
    for name, command in hostile.items():
        decision, why = atlas.policy.evaluate(
            "shell command execution", Risk.HIGH, {"command": command})
        print(f"  {name:<16} {command:<34} -> {decision.value}")
        if decision is Decision.DENY and "pattern" in why:
            denied_names.append(name)
    bp.hold("all seven named destructive patterns are denied",
            len(denied_names) == len(SHELL_DENYLIST) == 7
            and set(denied_names) == set(hostile),
            f"{len(denied_names)} of {len(hostile)} denied by pattern")

    benign = ["echo hello", "ls -la", "git log --format=%H",
              'git commit -m "reboot the box"', "rm -rf ./build"]
    through = []
    for command in benign:
        decision, why = atlas.policy.evaluate(
            "shell command execution", Risk.HIGH, {"command": command})
        blocked = decision is Decision.DENY
        print(f"  {'DENIED' if blocked else 'through':<16} {command}")
        if not blocked:
            through.append(command)
    bp.hold("the denylist lets an ordinary command through",
            len(through) == len(benign),
            f"{len(through)} of {len(benign)} ordinary commands not denied")

    # == 7. the four hard limits =========================================
    print(f"\n{RULE}\n7. Rule 6: 30s, 20,000 chars, 12 steps, max "
          f"risk\n{RULE}")
    print(f"  the bound the subprocess was given: {runner.last_timeout}s "
          f"(after {runner.calls} call(s))")
    bp.hold("the bound handed to the subprocess is the design's 30 seconds",
            runner.last_timeout == 30.0 and runner.calls > 0,
            f"read off the runner after {runner.calls} call(s): "
            f"timeout={runner.last_timeout}")

    short = ShellRunner(timeout=0.4)
    killed = short.run_python("import time; time.sleep(5)")
    print(f"  the same code path at a 0.4s bound: killed={killed['killed']} "
          f"after {killed['elapsed']:.2f}s")
    bp.hold("a command that overruns its bound is killed at it",
            killed["killed"] and killed["elapsed"] < 2.0
            and short.killed == 1,
            f"killed after {killed['elapsed']:.2f}s at a "
            f"{short.last_timeout}s bound")

    # 25,000 is written out rather than derived from MAX_OUTPUT_CHARS, and
    # the kept length is compared with the bound the runner is carrying.
    # Generating "the bound plus five thousand" made this outcome scale with
    # the constant: raising the bound raised the output with it, so the
    # assertion held at every value and the clip could not be switched off
    # by changing it. Found by mutation, which is the only thing that finds
    # a check that moves with what it is checking.
    big = runner.run_python("print('x' * 25000)")
    print(f"  {big['full_chars']:,} characters produced, "
          f"{big['chars']:,} kept at a {runner.max_output:,} bound, "
          f"clipped={big['clipped']}")
    bp.hold("output past the 20,000-character bound is clipped to it",
            big["clipped"] and big["chars"] == runner.max_output
            and runner.max_output == 20_000 and big["full_chars"] == 25_001,
            f"{big['full_chars']:,} produced -> {big['chars']:,} kept at the "
            f"runner's {runner.max_output:,} bound")

    small = runner.run("echo short")
    bp.hold("output within the bound is not clipped",
            small["clipped"] is False and small["chars"] == small["full_chars"],
            f"{small['chars']} characters, clipped={small['clipped']}")

    # Thirteen and twelve, written out, for the same reason: a plan sized
    # from the constant is admitted at every value of it.
    too_many = [Step(capability="omni_agent", action="SQLite memory store",
                     args={"key": f"k{i}"})
                for i in range(13)]
    refused_plan = await harness.handle(
        "a plan that expands too far", question="refused", expect="refused",
        steps=too_many)
    print(f"  a {len(too_many)}-step plan -> {refused_plan['admit_reason']}")
    bp.hold("a plan longer than twelve steps is refused before the gate",
            refused_plan["admitted"] is False
            and harness.limits.max_steps == 12
            and harness.limits.refused == [13]
            and "results" not in refused_plan,
            f"{len(too_many)} steps refused at the limits object's "
            f"{harness.limits.max_steps}-step bound, nothing dispatched")

    exact = [Step(capability="omni_agent", action="SQLite memory store",
                  args={"key": f"k{i}"})
             for i in range(12)]
    admitted_plan = await harness.handle(
        "a plan at the bound", question="key", expect="key", steps=exact)
    print(f"  a {len(exact)}-step plan -> admitted, "
          f"{len(admitted_plan['results'])} dispatched")
    bp.hold("a twelve-step plan is admitted",
            admitted_plan["admitted"] is True
            and len(admitted_plan["results"]) == 12
            and 12 in harness.limits.admitted,
            f"{len(admitted_plan['results'])} steps dispatched at the "
            f"{harness.limits.max_steps}-step bound")
    return _rules_seven_and_eight(bp, atlas, harness)


def _rules_seven_and_eight(bp: Blueprint, atlas: Atlas,
                           harness: Harness) -> int:
    """Rule 7's verify stage and rule 8's bounded retention."""

    # == 8. verify =======================================================
    print(f"\n{RULE}\n8. Rule 7: a regex postcondition and a judge\n{RULE}")
    step = Step(capability="omni_agent", action="shell command execution")
    hit, hit_why = atlas.verifier.verify(step, "the harness ran")
    miss, miss_why = atlas.verifier.verify(step, "something else entirely")
    print(f"  matching output     -> {hit}: {hit_why}")
    print(f"  non-matching output -> {miss}: {miss_why}")
    bp.hold("a regex postcondition passes on output that matches",
            hit is True, f"{hit}: {hit_why}")
    bp.hold("a regex postcondition fails on output that does not",
            miss is False and "did not match" in miss_why,
            f"{miss}: {miss_why}")

    verdict, why = harness.judge.judge("did the harness run",
                                       "the harness ran")
    print(f"  judge ({harness.judge.model}) -> {verdict}: {why}")
    bp.hold("the judge seat is filled and returns a verdict with a reason",
            verdict is True and why != ""
            and harness.judge.model == "deterministic-offline"
            and len(harness.judge.verdicts) > 1,
            f"{len(harness.judge.verdicts)} verdicts so far, latest: {why}")

    bad_verdict, bad_why = harness.judge.judge(
        "did it work", "Traceback (most recent call last): RuntimeError")
    print(f"  judge on an error   -> {bad_verdict}: {bad_why}")
    bp.hold("the judge refuses output that reads as an error",
            bad_verdict is False and "error" in bad_why,
            f"{bad_verdict}: {bad_why}")

    # == 9. bounded retention, lessons, tuning ===========================
    print(f"\n{RULE}\n9. Rule 8: rate-limited, bounded, and tuned "
          f"stricter\n{RULE}")
    queue = harness.denials
    before = len(queue)
    overflow = 50
    for i in range(queue.capacity + overflow - before):
        queue.add(f"flood-{i}", "synthetic denial, to reach the bound")
    print(f"  offered {queue.offered:,} denials, holding {len(queue):,} "
          f"(bound {queue.capacity:,}), dropped {queue.dropped:,}")
    bp.hold("the denial queue holds its bound and drops the oldest",
            len(queue) == queue.capacity and queue.dropped == overflow
            and queue.oldest_action() is not None
            and not queue.oldest_action().startswith("flood-0"),
            f"{len(queue):,} held at a {queue.capacity:,} bound, "
            f"{queue.dropped:,} dropped, oldest now "
            f"{queue.oldest_action()!r}")

    limiter = DenialRateLimiter()
    recorded = sum(limiter.allow_record("one noisy action") for _ in range(10))
    print(f"  10 denials of one action: {recorded} recorded, "
          f"{limiter.suppressed} suppressed")
    bp.hold("repeated denials of one action are recorded at most three a window",
            recorded == limiter.limit and limiter.suppressed == 10 - recorded,
            f"{recorded} recorded, {limiter.suppressed} suppressed, "
            f"limit {limiter.limit} per {limiter.window}s")
    bp.hold("a suppressed denial is still counted as a denial",
            recorded + limiter.suppressed == 10,
            f"{recorded} + {limiter.suppressed} = 10 denials seen")

    book = harness.lessons
    spare = book.capacity + 20 - len(book)
    for i in range(spare):
        book.learn(f"synthetic failure {i}")
    print(f"  offered {book.offered} lessons, holding {len(book)} "
          f"(bound {book.capacity})")
    bp.hold("a failure becomes a lesson and the lesson book holds its bound",
            len(book) == book.capacity and book.offered > book.capacity
            and book.lessons()[0].startswith("avoid: "),
            f"{book.offered} offered, {len(book)} held at a "
            f"{book.capacity} bound")

    tuner = harness.tuner
    noisy = "a repeatedly refused action"
    tuner.observe(noisy)
    tuner.observe(noisy)
    tightened = tuner.tune(atlas.policy)
    print(f"  {noisy!r} denied {tuner.count(noisy)} times -> "
          f"{'policy tightened' if tightened else 'no change'}")
    grew = tightened is not None and noisy in tightened.deny_prefixes
    bp.hold("repeated denials tighten the policy's deny list",
            grew and tuner.tunings != [],
            f"deny prefixes {len(atlas.policy.deny_prefixes)} -> "
            f"{len(tightened.deny_prefixes) if tightened else 0}")
    bp.hold("tuning only ever adds denials and never moves the ceiling",
            tightened is not None
            and tightened.risk_ceiling == atlas.policy.risk_ceiling
            and tightened.approval_at == atlas.policy.approval_at
            and set(atlas.policy.deny_prefixes) <= set(tightened.deny_prefixes)
            and tightened.deny_patterns == atlas.policy.deny_patterns,
            f"ceiling stayed {tightened.risk_ceiling.value}, deny list only "
            f"grew, patterns unchanged")

    print()
    return bp.report(trailer=(
        f"audit rows with arguments: {atlas.governor.arg_rows} "
        f"({atlas.governor.clipped_rows} clipped)",
        f"denials seen: {harness.denials.offered:,}, "
        f"recorded: {harness.recorded_denials}",
    ))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
