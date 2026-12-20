"""Sovereign Agent: a self-evolving agent behind capability grants.

The catalogue page describes ``sovereign_agent``, a zero-dependency Rust
crate consolidated from a chat that wrote from-scratch engineering manuals
for RNN, GCN, CNN, FNN and SNN models. One agent, "Sovereign-1", polls
several sources, samples them with attention and top-k, remembers in a SPIM
brain, keeps a confidence-weighted belief graph, and chooses what to do
through a softmax policy with reward. Its skills (Align, TrainRnn, TrainGnn,
TrainSnn, Refactor, Test, Deploy) and its hooks (ConsoleHook, MetricsHook)
sit in registries behind capability grants.

All seven of the page's governance rules are enforced here, by code the run
enters. The models train from scratch, in the standard library, with their
gradients checked against finite differences. The trained graph network is
compiled to a real WebAssembly module, and runs in a sandbox with no host
functions.

What the page names and this module substitutes:

* Python for Rust. The crate's ``Denied`` error variant becomes ``Denied``,
  one subclass of ``AgentError``, raised for a missing grant and for nothing
  else.
* ``audit_closure`` and ``audit_code`` for the Rust compiler's guarantees.
  ``#![forbid(unsafe_code)]`` and an empty ``[dependencies]`` table become an
  audit of the source of every module the agent imports. It runs before the
  agent starts, and again on every skill and plugin before it is registered.
* ``WasmModule`` and ``WasmInstance``, a WebAssembly interpreter written in
  the standard library, for a wasm32 runtime. ``compile_gcn`` writes the
  binary module by hand, where the crate would compile with
  ``--target wasm32-unknown-unknown``. The tests run the same bytes in
  Node.js's WebAssembly engine when one is installed, and both must agree.
* Synthetic DVS, log and sensor sources for real devices, as on the page.

Four definitions are this module's, not the page's:

* **Unsafe code** is code that reaches raw memory: ``ctypes``, ``_ctypes``
  or ``cffi``. **Auditable** code builds no code from text at run time, so
  ``eval``, ``exec``, ``compile`` and ``__import__`` are refused. A **zero
  external dependency** closure imports only the standard library and this
  package.
* **Reproducible for audit** means that every draw of chance comes from one
  seeded ``Lcg``, and the agent's journal replays from its recorded seed to
  the same SHA-256 digest. Agent code that imports ``random`` or ``secrets``,
  or reads ``os.urandom``, is refused.
* **Sandboxed execution** means the module imports nothing, so it is given
  no host functions. It touches only its own linear memory, which is bounds
  checked and cannot grow, and it runs on a fixed budget of fuel. An
  instruction outside the interpreter's set is refused before anything runs.
* **Action selection** is the agent's own choice of what to do each tick.
  An operator can still invoke a skill by name, and grants apply to that
  call as they do to any other.

Not built:

* **The CNN and FNN manuals, and the LSTM and GRU extensions.** TrainRnn
  trains an Elman RNN. The graph network that Deploy ships is feed-forward,
  but no separate FNN skill exists.
* **SafeTensors, ONNX, Burn and Candle.** The only deployment target is
  WebAssembly.
* **Real-time re-engineering of its own source.** Refactor tunes the
  policy's temperature from the agent's recent rewards. It does not rewrite
  code. Plugins are the way new code reaches the agent, and each one is
  audited before it loads.

Run it:

    python -m atlas.systems.sovereign_agent --blueprint
    python -m atlas.systems.sovereign_agent
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
import inspect
import json
import math
import struct
import sys
import textwrap
import threading
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Mapping

from ..blueprint import Blueprint
from ..budget import Budget
from ..console import RULE, use_utf8_stdout
from ..model import Risk, Step
from ..policy import Policy
from ..runtime import Atlas

#: The one agent the catalogue page names.
AGENT = "Sovereign Agent"
AGENTS = (AGENT,)

#: The name the page gives the running agent.
NAME = "Sovereign-1"

#: The capability scopes the page lists, in its order.
SCOPES = ("inspect", "train", "deploy")

#: The source conversation is dated 2026-10-03.
SEED = 1003

#: How long the autonomous episode lasts, and when the operator grants what.
TICKS = 48
GRANTS_AT: dict[int, tuple[str, ...]] = {0: ("inspect", "train"),
                                         32: ("deploy",)}

#: Consolidate memory into beliefs every this many ticks.
CONSOLIDATE_EVERY = 4

#: A gradient check passes below this relative error.
GRADIENT_TOLERANCE = 1e-6

Matrix = list[list[float]]


# ---------------------------------------------------------------------------
# Errors: one type, and its variants
# ---------------------------------------------------------------------------

class AgentError(Exception):
    """The agent's one error type. Its variants are its subclasses."""


class Denied(AgentError):
    """A skill was called without the capability its scope requires."""

    def __init__(self, skill: str, capability: str):
        self.skill = skill
        self.capability = capability
        super().__init__(f"denied: {skill} needs the {capability!r} "
                         f"capability, and it has not been granted")


class Rejected(AgentError):
    """Something was refused before it could run: a grant, a skill, a
    plugin, a module."""

    def __init__(self, subject: str, reason: str):
        self.subject = subject
        self.reason = reason
        super().__init__(f"rejected {subject}: {reason}")


class SkillFailed(AgentError):
    """A permitted skill ran and could not do its job."""

    def __init__(self, skill: str, reason: str):
        self.skill = skill
        self.reason = reason
        super().__init__(f"{skill} failed: {reason}")


class Trap(AgentError):
    """The WebAssembly sandbox stopped a running module."""


# ---------------------------------------------------------------------------
# Rule 6: one seeded source of chance
# ---------------------------------------------------------------------------

class Lcg:
    """A 64-bit linear congruential generator, Knuth's MMIX constants.

    Every draw of chance in the agent comes from one of these, seeded, so a
    run can be replayed exactly. The low bits of an LCG are weak, so every
    method reads the high ones.
    """

    MULTIPLIER = 6364136223846793005
    INCREMENT = 1442695040888963407
    MASK = (1 << 64) - 1

    def __init__(self, seed: int):
        self.seed = seed
        self.state = seed & self.MASK
        self.draws = 0

    def next_u64(self) -> int:
        self.state = (self.state * self.MULTIPLIER + self.INCREMENT) & self.MASK
        self.draws += 1
        return self.state

    def uniform(self) -> float:
        """A float in [0, 1), from the top 53 bits."""
        return (self.next_u64() >> 11) / float(1 << 53)

    def below(self, n: int) -> int:
        """An integer in [0, n), from the top 32 bits."""
        return ((self.next_u64() >> 32) * n) >> 32

    def normal(self) -> float:
        """A standard normal draw, by Box-Muller."""
        u1 = 1.0 - self.uniform()
        u2 = self.uniform()
        return math.sqrt(-2.0 * math.log(u1)) * math.cos(2.0 * math.pi * u2)

    def weighted(self, weights: list[float]) -> int:
        """An index drawn in proportion to ``weights``."""
        point = self.uniform() * sum(weights)
        running = 0.0
        for index, weight in enumerate(weights):
            running += weight
            if point < running:
                return index
        return len(weights) - 1

    def fork(self, label: str) -> Lcg:
        """A child stream, fixed by this stream's state and a label.

        The label is hashed with SHA-256, never with ``hash()``, whose value
        for a string changes from one process to the next.
        """
        salt = int.from_bytes(hashlib.sha256(label.encode()).digest()[:8],
                              "big")
        return Lcg(self.next_u64() ^ salt)


# ---------------------------------------------------------------------------
# Rule 5: zero external dependencies and no unsafe code, audited
# ---------------------------------------------------------------------------

STDLIB = frozenset(sys.stdlib_module_names)
UNSAFE_MODULES = ("ctypes", "_ctypes", "cffi")
UNAUDITABLE_CALLS = ("eval", "exec", "compile", "__import__")
ENTROPY_MODULES = ("random", "secrets")
#: This module's import name, also when it runs as ``python -m``.
MODULE = __spec__.name if __spec__ is not None else __name__
PACKAGE = MODULE.split(".")[0]


@dataclass(frozen=True)
class Finding:
    """One thing the audit refuses, and where."""

    where: str
    line: int
    kind: str
    detail: str

    def describe(self) -> str:
        return f"{self.kind} at {self.where}:{self.line}: {self.detail}"


def audit_code(source: str, where: str, *, strict: bool = True,
               ) -> list[Finding]:
    """Read source text and list everything in it the rules refuse.

    Three kinds always: an import outside the standard library and this
    package (*external dependency*), an import that reaches raw memory
    (*unsafe*), and code built from text at run time (*unauditable*).
    ``strict`` adds a fourth, for agent code: a source of chance other than
    the ``Lcg`` (*entropy*).
    """
    findings: list[Finding] = []
    tree = ast.parse(source, filename=where)

    def check(name: str, line: int) -> None:
        top = name.split(".")[0]
        if top in UNSAFE_MODULES:
            findings.append(Finding(where, line, "unsafe",
                                    f"imports {name}, which reaches raw "
                                    f"memory"))
        elif strict and top in ENTROPY_MODULES:
            findings.append(Finding(where, line, "entropy",
                                    f"imports {name}; chance must come from "
                                    f"the seeded Lcg"))
        elif top != PACKAGE and top not in STDLIB:
            findings.append(Finding(where, line, "external dependency",
                                    f"imports {name}, which is not in the "
                                    f"standard library"))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                check(alias.name, node.lineno)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                check(node.module, node.lineno)
        elif isinstance(node, ast.Call):
            func = node.func
            name = None
            if isinstance(func, ast.Name):
                name = func.id
            elif (isinstance(func, ast.Attribute)
                  and isinstance(func.value, ast.Name)
                  and func.value.id == "builtins"):
                name = func.attr
            if name in UNAUDITABLE_CALLS:
                findings.append(Finding(where, node.lineno, "unauditable",
                                        f"calls {name}(), which runs code "
                                        f"built from text"))
        elif (strict and isinstance(node, ast.Attribute)
              and node.attr in ("urandom", "SystemRandom")):
            findings.append(Finding(where, node.lineno, "entropy",
                                    f"reads {node.attr}; chance must come "
                                    f"from the seeded Lcg"))
    return findings


@lru_cache(maxsize=256)
def _read_module(path: str, mtime_ns: int, size: int,
                 ) -> tuple[str, tuple[tuple[int, str | None, tuple[str, ...],
                                         int], ...]]:
    """A module's source and its import statements, cached by file stamp."""
    source = Path(path).read_text(encoding="utf-8")
    imports = []
    for node in ast.walk(ast.parse(source, filename=path)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((0, alias.name, (), node.lineno))
        elif isinstance(node, ast.ImportFrom):
            imports.append((node.level, node.module,
                            tuple(a.name for a in node.names), node.lineno))
    return source, tuple(imports)


def _spec_origin(name: str) -> tuple[str | None, bool]:
    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, ValueError):
        return None, False
    if spec is None or not spec.origin or not spec.origin.endswith(".py"):
        return None, False
    return spec.origin, spec.submodule_search_locations is not None


@dataclass(frozen=True)
class Audit:
    """What the closure audit read, and what it refused."""

    modules: tuple[str, ...]
    stdlib: tuple[str, ...]
    findings: tuple[Finding, ...]

    @property
    def clean(self) -> bool:
        return not self.findings


def audit_closure(module: str) -> Audit:
    """Audit ``module`` and every module of this package it reaches.

    Imports are followed through the source, statically, as a compiler
    reads a crate's dependency graph, and each package's ``__init__`` that
    Python runs on the way is read too. The module itself is held to the
    strict rules, which also refuse other sources of chance. The library it
    imports is held to the rest. Standard-library modules are named, not
    read: they are the interpreter, as ``std`` is the compiler's.
    """
    seen: dict[str, None] = {}
    stdlib: dict[str, None] = {}
    findings: list[Finding] = []
    queue = [module]
    while queue:
        name = queue.pop(0)
        if name in seen:
            continue
        origin, is_package = _spec_origin(name)
        if origin is None:
            findings.append(Finding(name, 0, "external dependency",
                                    "no source to audit"))
            seen[name] = None
            continue
        seen[name] = None
        stat = Path(origin).stat()
        source, imports = _read_module(origin, stat.st_mtime_ns, stat.st_size)
        where = name.replace(".", "/") + ".py"
        findings.extend(audit_code(source, where, strict=(name == module)))
        parts = name.split(".")
        for i in range(1, len(parts)):
            queue.append(".".join(parts[:i]))
        package = name if is_package else ".".join(parts[:-1])
        for level, target, names, _line in imports:
            if level == 0:
                top = (target or "").split(".")[0]
                if top in STDLIB:
                    stdlib[top] = None
                if top != PACKAGE:
                    continue
                base = target
            else:
                base_parts = package.split(".")
                base = ".".join(base_parts[:len(base_parts) - (level - 1)])
                base = f"{base}.{target}" if target else base
            queue.append(base)
            # ``from atlas.systems import aegis`` reaches a module by a name
            # the import statement lists, absolute or relative alike.
            for imported in names:
                candidate = f"{base}.{imported}"
                if _spec_origin(candidate)[0] is not None:
                    queue.append(candidate)
    return Audit(tuple(seen), tuple(sorted(stdlib)), tuple(findings))


def audit_callable(fn: Callable[..., Any], where: str) -> list[Finding]:
    """Audit one function's source, as agent code."""
    try:
        source = textwrap.dedent(inspect.getsource(fn))
    except (OSError, TypeError):
        return [Finding(where, 0, "unauditable", "its source cannot be read")]
    return audit_code(source, where, strict=True)


# ---------------------------------------------------------------------------
# Sources, samplers, memory and beliefs
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Event:
    source: str
    kind: str
    value: float
    salience: float
    tick: int


class DvsSource:
    """A dynamic vision sensor: an edge sweeping across its columns.

    It reports changes, not frames: an ``on`` and an ``off`` event where the
    edge moves, and stray events from sensor noise.
    """

    name = "dvs"

    def __init__(self, lcg: Lcg, width: int = 8):
        self.lcg = lcg
        self.width = width
        self.position = 0
        self.direction = 1

    def poll(self, tick: int) -> list[Event]:
        old = self.position
        if not 0 <= self.position + self.direction < self.width:
            self.direction = -self.direction
        self.position += self.direction
        events = [Event(self.name, "off", float(old), 0.8, tick),
                  Event(self.name, "on", float(self.position), 0.8, tick)]
        for column in range(self.width):
            if self.lcg.uniform() < 0.04:
                events.append(Event(self.name, "noise", float(column), 0.1,
                                    tick))
        return events

    def sweep(self, direction: int, lcg: Lcg, steps: int = 16,
              ) -> list[list[int]]:
        """One labelled sweep across the sensor, as spikes per column."""
        spikes = []
        for t in range(steps):
            column = min(self.width - 1, t * self.width // steps)
            if direction < 0:
                column = self.width - 1 - column
            row = [1 if lcg.uniform() < 0.05 else 0 for _ in range(self.width)]
            row[column] = 1
            spikes.append(row)
        return spikes


class LogSource:
    """Application logs, with a burst of errors in the middle of the run."""

    name = "logs"
    SALIENCE = {"info": 0.1, "warn": 0.4, "error": 0.9}

    def __init__(self, lcg: Lcg, burst: tuple[int, int] = (10, 20)):
        self.lcg = lcg
        self.burst = burst
        self.line = 0

    def poll(self, tick: int) -> list[Event]:
        error_rate = 0.7 if self.burst[0] <= tick < self.burst[1] else 0.03
        events = []
        for _ in range(2):
            self.line += 1
            draw = self.lcg.uniform()
            level = ("error" if draw < error_rate else
                     "warn" if draw < error_rate + 0.1 else "info")
            events.append(Event(self.name, level, float(self.line),
                                self.SALIENCE[level], tick))
        return events


class SensorSource:
    """A temperature sensor that overheats for a while."""

    name = "sensor"
    HOT = 50.0

    def __init__(self, lcg: Lcg, overheat: tuple[int, int] = (22, 32)):
        self.lcg = lcg
        self.overheat = overheat
        self.history: list[float] = []

    def poll(self, tick: int) -> list[Event]:
        temperature = (42.0 + 4.0 * math.sin(tick / 4.0)
                       + 0.6 * self.lcg.normal())
        if self.overheat[0] <= tick < self.overheat[1]:
            temperature += 14.0
        self.history.append(temperature)
        kind = "hot" if temperature >= self.HOT else "temp"
        salience = min(1.0, max(0.05, (temperature - 40.0) / 15.0))
        return [Event(self.name, kind, temperature, salience, tick)]


def softmax(values: list[float]) -> list[float]:
    top = max(values)
    exps = [math.exp(v - top) for v in values]
    total = sum(exps)
    return [e / total for e in exps]


class UniformSampler:
    """k events, each equally likely, drawn without replacement."""

    def __init__(self, k: int, lcg: Lcg):
        self.k = k
        self.lcg = lcg

    def sample(self, events: list[Event]) -> list[Event]:
        pool = list(events)
        for i in range(min(self.k, len(pool))):
            j = i + self.lcg.below(len(pool) - i)
            pool[i], pool[j] = pool[j], pool[i]
        return pool[:self.k]


class PrioritySampler:
    """Attention over salience, then the top k."""

    def __init__(self, k: int, temperature: float = 0.25):
        self.k = k
        self.temperature = temperature

    def attention(self, events: list[Event]) -> list[float]:
        return softmax([e.salience / self.temperature for e in events])

    def sample(self, events: list[Event]) -> list[Event]:
        if not events:
            return []
        weights = self.attention(events)
        order = sorted(range(len(events)), key=lambda i: (-weights[i], i))
        return [events[i] for i in sorted(order[:self.k])]


@dataclass
class TraceRecord:
    source: str
    kind: str
    strength: float = 0.0
    count: int = 0
    last: int = -1


#: Which traces are evidence for which belief.
EVIDENCE = {
    "motion seen": ("dvs", ("on", "off")),
    "log errors rising": ("logs", ("error",)),
    "sensor overheating": ("sensor", ("hot",)),
}
SENSORY_BELIEFS = tuple(EVIDENCE)


class SpimBrain:
    """Memory that encodes, recalls, forgets and consolidates."""

    def __init__(self, decay: float = 0.5, floor: float = 0.2,
                 scale: float = 2.0):
        self.decay = decay
        self.floor = floor
        self.scale = scale
        self.traces: dict[tuple[str, str], TraceRecord] = {}
        self.forgotten = 0

    def encode(self, event: Event) -> TraceRecord:
        key = (event.source, event.kind)
        trace = self.traces.setdefault(key, TraceRecord(*key))
        trace.strength += event.salience
        trace.count += 1
        trace.last = event.tick
        return trace

    def recall(self, cue: str) -> list[TraceRecord]:
        found = [t for t in self.traces.values() if cue in (t.source, t.kind)]
        return sorted(found, key=lambda t: (-t.strength, t.source, t.kind))

    def forget(self) -> int:
        dropped = 0
        for key in list(self.traces):
            trace = self.traces[key]
            trace.strength *= self.decay
            if trace.strength < self.floor:
                del self.traces[key]
                dropped += 1
        self.forgotten += dropped
        return dropped

    def consolidate(self, graph: BeliefGraph) -> dict[str, float]:
        """Turn the strength of each belief's evidence into confidence."""
        updated = {}
        for belief, (source, kinds) in EVIDENCE.items():
            evidence = sum(t.strength for t in self.traces.values()
                           if t.source == source and t.kind in kinds)
            confidence = 1.0 - math.exp(-evidence / self.scale)
            graph.set(belief, confidence)
            updated[belief] = confidence
        return updated


class BeliefGraph:
    """Beliefs with a confidence each, and weighted edges to actions."""

    def __init__(self) -> None:
        self.nodes: dict[str, float] = {}
        self.edges: dict[tuple[str, str], float] = {}

    def set(self, belief: str, confidence: float) -> None:
        self.nodes[belief] = min(1.0, max(0.0, confidence))

    def link(self, belief: str, action: str, weight: float) -> None:
        self.nodes.setdefault(belief, 0.0)
        self.edges[(belief, action)] = weight

    def scores(self, actions: list[str]) -> dict[str, float]:
        totals = {action: 0.0 for action in actions}
        for (belief, action), weight in self.edges.items():
            if action in totals:
                totals[action] += self.nodes[belief] * weight
        return totals


def default_graph() -> BeliefGraph:
    graph = BeliefGraph()
    for belief, action, weight in (
            ("motion seen", "TrainSnn", 1.5),
            ("sensor overheating", "TrainRnn", 2.5),
            ("log errors rising", "Align", 2.5),
            ("no model trained", "TrainGnn", 2.0),
            ("model untested", "Test", 2.0),
            ("ready to deploy", "Deploy", 2.5),
            ("rewards falling", "Refactor", 2.0)):
        graph.link(belief, action, weight)
    graph.set("no model trained", 1.0)
    return graph


# ---------------------------------------------------------------------------
# Rule 3: a softmax policy over the belief graph, with reward
# ---------------------------------------------------------------------------

class SoftmaxPolicy:
    """Chooses every action the agent takes, and learns from reward.

    The probability of an action is the softmax of its belief-graph score
    plus a learned preference, over a temperature. Reward updates the
    preferences the way a gradient bandit does, against a running baseline.
    """

    def __init__(self, actions: list[str], lcg: Lcg, temperature: float = 0.5,
                 step_size: float = 0.4):
        self.actions = list(actions)
        self.lcg = lcg
        self.temperature = temperature
        self.step_size = step_size
        self.preferences = {action: 0.0 for action in self.actions}
        self.baseline = 0.0
        self.rewarded = 0
        self.selections = 0

    def probabilities(self, graph: BeliefGraph) -> dict[str, float]:
        scores = graph.scores(self.actions)
        logits = [(scores[a] + self.preferences[a]) / self.temperature
                  for a in self.actions]
        return dict(zip(self.actions, softmax(logits)))

    def select(self, graph: BeliefGraph) -> tuple[str, dict[str, float]]:
        probs = self.probabilities(graph)
        index = self.lcg.weighted([probs[a] for a in self.actions])
        self.selections += 1
        return self.actions[index], probs

    def reward(self, action: str, value: float,
               probs: Mapping[str, float]) -> None:
        advantage = value - self.baseline
        for a in self.actions:
            chosen = 1.0 if a == action else 0.0
            self.preferences[a] += (self.step_size * advantage
                                    * (chosen - probs[a]))
        self.rewarded += 1
        self.baseline += (value - self.baseline) / self.rewarded


# ---------------------------------------------------------------------------
# Rule 4: hooks, and per-event counts in a shared map
# ---------------------------------------------------------------------------

class Metrics:
    """The shared map: event name to count, safe to read from any thread."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.lock = threading.Lock()

    def snapshot(self) -> dict[str, int]:
        with self.lock:
            return dict(self.counts)


class MetricsHook:
    """Counts every event it is shown, by name, in a shared map."""

    def __init__(self, metrics: Metrics):
        self.metrics = metrics

    def on_event(self, name: str, data: Mapping[str, Any]) -> None:
        with self.metrics.lock:
            self.metrics.counts[name] = self.metrics.counts.get(name, 0) + 1


class ConsoleHook:
    """Keeps a line per event, and prints it when echoing."""

    def __init__(self, echo: bool = False):
        self.echo = echo
        self.lines: list[str] = []

    def on_event(self, name: str, data: Mapping[str, Any]) -> None:
        detail = " ".join(f"{k}={v}" for k, v in data.items())
        line = f"[{name}] {detail}".rstrip()
        self.lines.append(line)
        if self.echo:
            print("  " + line)


class HookBus:
    """Shows every event to every hook, in the order they were added."""

    def __init__(self) -> None:
        self.hooks: list[Any] = []

    def add(self, hook: Any) -> None:
        self.hooks.append(hook)

    def emit(self, name: str, **data: Any) -> None:
        for hook in self.hooks:
            hook.on_event(name, data)


# ---------------------------------------------------------------------------
# Rules 1 and 2: skills behind scopes, and grants
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Skill:
    name: str
    scope: str | None
    fn: Callable[[SovereignAgent], dict[str, Any]]
    summary: str


def check_scope(subject: str, scope: object) -> str | None:
    """A scope is one of the page's three, or none."""
    if scope is None or scope in SCOPES:
        return scope  # type: ignore[return-value]
    raise Rejected(subject, f"scope {scope!r} is not one of "
                            f"{', '.join(SCOPES)}, or none")


def _declared_scope(tree: ast.Module, subject: str) -> str | None:
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "SCOPE"):
            if not isinstance(node.value, ast.Constant):
                raise Rejected(subject, "SCOPE must be written as a literal")
            return check_scope(subject, node.value.value)
    return None


class SkillRegistry:
    """Skills by name. Registration audits; invocation checks the grant."""

    def __init__(self, hooks: HookBus):
        self.hooks = hooks
        self.skills: dict[str, Skill] = {}
        self.loaded: list[str] = []
        self.refused: list[Rejected] = []

    def register(self, name: str, fn: Callable[..., dict[str, Any]],
                 scope: str | None = None, summary: str = "") -> Skill:
        try:
            if name in self.skills:
                raise Rejected(name, "a skill of that name is registered")
            check_scope(name, scope)
            findings = audit_callable(fn, name)
            if findings:
                raise Rejected(name, findings[0].describe())
        except Rejected as exc:
            self.refused.append(exc)
            self.hooks.emit("rejected", subject=name, reason=exc.reason)
            raise
        skill = Skill(name, scope, fn, summary)
        self.skills[name] = skill
        self.hooks.emit("register", skill=name, scope=scope or "none")
        return skill

    def load_plugin(self, path: Path) -> Skill:
        """Audit a plugin file, and load it only if the audit passes.

        A plugin declares ``SCOPE`` as a literal and defines ``skill(agent)``.
        Nothing in the file runs until its text has passed.
        """
        name = path.stem
        try:
            source = path.read_text(encoding="utf-8")
            findings = audit_code(source, path.name, strict=True)
            if findings:
                raise Rejected(name, findings[0].describe())
            scope = _declared_scope(ast.parse(source), name)
        except Rejected as exc:
            self.refused.append(exc)
            self.hooks.emit("rejected", subject=name, reason=exc.reason)
            raise
        module_name = f"sovereign_plugin_{name}"
        spec = importlib.util.spec_from_file_location(module_name, path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        self.loaded.append(name)
        fn = getattr(module, "skill", None)
        if not callable(fn):
            raise Rejected(name, "a plugin must define skill(agent)")
        return self.register(name, fn, scope, (module.__doc__ or "").strip())

    def invoke(self, name: str, agent: SovereignAgent) -> dict[str, Any]:
        skill = self.skills.get(name)
        if skill is None:
            raise SkillFailed(name, "no skill of that name is registered")
        if skill.scope is not None and skill.scope not in agent.grants:
            self.hooks.emit("denied", skill=name, capability=skill.scope)
            raise Denied(name, skill.scope)
        self.hooks.emit("invoke", skill=name)
        try:
            return skill.fn(agent)
        except AgentError:
            raise
        except Exception as exc:
            raise SkillFailed(name, f"{type(exc).__name__}: {exc}") from exc


# ---------------------------------------------------------------------------
# The models: from scratch, gradients checked
# ---------------------------------------------------------------------------

def fmax(a: float, b: float) -> float:
    """WebAssembly's f64.max: NaN wins, and +0 beats -0."""
    if a != a or b != b:
        return math.nan
    if a == 0.0 and b == 0.0:
        return b if math.copysign(1.0, a) < 0 else a
    return a if a > b else b


def matmul(a: Matrix, b: Matrix, relu: bool = False) -> Matrix:
    """Row by column, summed in order, exactly as the compiled module does."""
    out = []
    for row in a:
        values = []
        for j in range(len(b[0])):
            acc = 0.0
            for p, x in enumerate(row):
                acc = acc + x * b[p][j]
            if relu:
                acc = fmax(acc, 0.0)
            values.append(acc)
        out.append(values)
    return out


def transpose(a: Matrix) -> Matrix:
    return [list(col) for col in zip(*a)]


def _relative_error(analytic: float, numeric: float) -> float:
    return abs(analytic - numeric) / max(1e-12, abs(analytic) + abs(numeric))


@dataclass
class GraphTask:
    a_hat: Matrix
    x: Matrix
    labels: list[int]
    train: list[int]
    test: list[int]


def make_graph_task(lcg: Lcg, n: int = 12, features: int = 4) -> GraphTask:
    """Two communities, features that only loosely say which is which."""
    labels = [0] * (n // 2) + [1] * (n - n // 2)
    adj = [[0.0] * n for _ in range(n)]
    for i in range(n):
        adj[i][i] = 1.0
        for j in range(i + 1, n):
            p = 0.6 if labels[i] == labels[j] else 0.08
            if lcg.uniform() < p:
                adj[i][j] = adj[j][i] = 1.0
    degree = [sum(row) for row in adj]
    a_hat = [[adj[i][j] / math.sqrt(degree[i] * degree[j]) for j in range(n)]
             for i in range(n)]
    means = ((1.0, -0.5, 0.5, 0.0), (-0.5, 1.0, -0.5, 0.5))
    x = [[means[labels[i]][d % 4] + 0.9 * lcg.normal()
          for d in range(features)] for i in range(n)]
    train: list[int] = []
    for cls in (0, 1):
        members = [i for i in range(n) if labels[i] == cls]
        for k in range(len(members)):
            j = k + lcg.below(len(members) - k)
            members[k], members[j] = members[j], members[k]
        train += members[:3]
    train.sort()
    test = [i for i in range(n) if i not in train]
    return GraphTask(a_hat, x, labels, train, test)


class Gcn:
    """Two graph-convolution layers: Z = A ReLU(A X W1) W2."""

    def __init__(self, task: GraphTask, lcg: Lcg, hidden: int = 8,
                 classes: int = 2):
        self.task = task
        self.lcg = lcg
        features = len(task.x[0])
        s1, s2 = math.sqrt(2.0 / features), math.sqrt(2.0 / hidden)
        self.w1 = [[lcg.normal() * s1 for _ in range(hidden)]
                   for _ in range(features)]
        self.w2 = [[lcg.normal() * s2 for _ in range(classes)]
                   for _ in range(hidden)]

    def forward(self) -> dict[str, Matrix]:
        t1 = matmul(self.task.x, self.w1)
        p = matmul(self.task.a_hat, t1)
        h = [[fmax(v, 0.0) for v in row] for row in p]
        t2 = matmul(h, self.w2)
        z = matmul(self.task.a_hat, t2)
        return {"t1": t1, "p": p, "h": h, "t2": t2, "z": z}

    def loss(self) -> float:
        z = self.forward()["z"]
        total = 0.0
        for i in self.task.train:
            total -= math.log(softmax(z[i])[self.task.labels[i]])
        return total / len(self.task.train)

    def gradients(self) -> tuple[Matrix, Matrix]:
        f = self.forward()
        a_t = transpose(self.task.a_hat)
        dz = [[0.0] * len(f["z"][0]) for _ in f["z"]]
        for i in self.task.train:
            s = softmax(f["z"][i])
            for k in range(len(s)):
                dz[i][k] = (s[k] - (1.0 if k == self.task.labels[i] else 0.0)
                            ) / len(self.task.train)
        dt2 = matmul(a_t, dz)
        dw2 = matmul(transpose(f["h"]), dt2)
        dh = matmul(dt2, transpose(self.w2))
        dp = [[dh[i][j] if f["p"][i][j] > 0 else 0.0
               for j in range(len(dh[0]))] for i in range(len(dh))]
        dt1 = matmul(a_t, dp)
        dw1 = matmul(transpose(self.task.x), dt1)
        return dw1, dw2

    def gradient_check(self, lcg: Lcg, samples: int = 4,
                       eps: float = 1e-6) -> float:
        """The worst relative error between backprop and central
        differences, over ``samples`` weights of each layer."""
        dw1, dw2 = self.gradients()
        worst = 0.0
        for weights, grads in ((self.w1, dw1), (self.w2, dw2)):
            for _ in range(samples):
                i = lcg.below(len(weights))
                j = lcg.below(len(weights[0]))
                kept = weights[i][j]
                weights[i][j] = kept + eps
                up = self.loss()
                weights[i][j] = kept - eps
                down = self.loss()
                weights[i][j] = kept
                worst = max(worst, _relative_error(grads[i][j],
                                                   (up - down) / (2 * eps)))
        return worst

    def train(self, epochs: int = 150, rate: float = 0.5) -> None:
        for _ in range(epochs):
            dw1, dw2 = self.gradients()
            for w, g in ((self.w1, dw1), (self.w2, dw2)):
                for i in range(len(w)):
                    for j in range(len(w[0])):
                        w[i][j] -= rate * g[i][j]

    def predictions(self, z: Matrix | None = None) -> list[int]:
        z = self.forward()["z"] if z is None else z
        return [max(range(len(row)), key=lambda k: row[k]) for row in z]

    def accuracy(self, nodes: list[int]) -> float:
        predicted = self.predictions()
        return sum(predicted[i] == self.task.labels[i] for i in nodes) / len(
            nodes)


class ElmanRnn:
    """h_t = tanh(Wx x_t + Wh h_{t-1} + b), y_t = Wy h_t + by, by BPTT."""

    PARAMETERS = ("wx", "wh", "b", "wy", "by")

    def __init__(self, lcg: Lcg, hidden: int = 6):
        scale = 1.0 / math.sqrt(hidden)
        self.wx = [[lcg.normal() * 0.5] for _ in range(hidden)]
        self.wh = [[lcg.normal() * scale for _ in range(hidden)]
                   for _ in range(hidden)]
        self.b = [[0.0] for _ in range(hidden)]
        self.wy = [[lcg.normal() * scale for _ in range(hidden)]]
        self.by = [[0.0]]

    def _run(self, xs: list[float]) -> tuple[list[list[float]], list[float]]:
        hidden = len(self.wh)
        h = [0.0] * hidden
        states, ys = [h], []
        for x in xs:
            h = [math.tanh(self.wx[i][0] * x + self.b[i][0]
                           + sum(self.wh[i][j] * h[j] for j in range(hidden)))
                 for i in range(hidden)]
            states.append(h)
            ys.append(sum(self.wy[0][i] * h[i] for i in range(hidden))
                      + self.by[0][0])
        return states, ys

    def loss(self, xs: list[float], targets: list[float]) -> float:
        _, ys = self._run(xs)
        return sum((y - t) ** 2 for y, t in zip(ys, targets)) / len(ys)

    def gradients(self, xs: list[float], targets: list[float],
                  ) -> dict[str, Matrix]:
        hidden = len(self.wh)
        states, ys = self._run(xs)
        g = {name: [[0.0] * len(row) for row in getattr(self, name)]
             for name in self.PARAMETERS}
        dh_next = [0.0] * hidden
        n = len(ys)
        for t in range(n - 1, -1, -1):
            h, h_prev = states[t + 1], states[t]
            dy = 2.0 * (ys[t] - targets[t]) / n
            g["by"][0][0] += dy
            for i in range(hidden):
                g["wy"][0][i] += dy * h[i]
            dh = [self.wy[0][i] * dy + dh_next[i] for i in range(hidden)]
            dz = [dh[i] * (1.0 - h[i] * h[i]) for i in range(hidden)]
            for i in range(hidden):
                g["wx"][i][0] += dz[i] * xs[t]
                g["b"][i][0] += dz[i]
                for j in range(hidden):
                    g["wh"][i][j] += dz[i] * h_prev[j]
            dh_next = [sum(self.wh[i][j] * dz[i] for i in range(hidden))
                       for j in range(hidden)]
        return g

    def gradient_check(self, xs: list[float], targets: list[float], lcg: Lcg,
                       samples: int = 6, eps: float = 1e-6) -> float:
        grads = self.gradients(xs, targets)
        worst = 0.0
        for _ in range(samples):
            name = self.PARAMETERS[lcg.below(len(self.PARAMETERS))]
            weights = getattr(self, name)
            i = lcg.below(len(weights))
            j = lcg.below(len(weights[0]))
            kept = weights[i][j]
            weights[i][j] = kept + eps
            up = self.loss(xs, targets)
            weights[i][j] = kept - eps
            down = self.loss(xs, targets)
            weights[i][j] = kept
            worst = max(worst, _relative_error(grads[name][i][j],
                                               (up - down) / (2 * eps)))
        return worst

    def train(self, xs: list[float], targets: list[float], epochs: int = 120,
              rate: float = 0.05) -> None:
        for _ in range(epochs):
            grads = self.gradients(xs, targets)
            for name in self.PARAMETERS:
                w, gw = getattr(self, name), grads[name]
                for i in range(len(w)):
                    for j in range(len(w[0])):
                        w[i][j] -= rate * gw[i][j]


class LifReservoir:
    """Leaky integrate-and-fire neurons driven by DVS spikes.

    The input weights are random and fixed, as in a liquid state machine.
    What the reservoir reports is how often each neuron fired in the first
    and the second half of a sweep, so the order of events survives.
    """

    def __init__(self, lcg: Lcg, inputs: int = 8, neurons: int = 10,
                 beta: float = 0.8, threshold: float = 1.0):
        self.beta = beta
        self.threshold = threshold
        self.w = [[abs(lcg.normal()) * 0.7 for _ in range(inputs)]
                  for _ in range(neurons)]
        self.spikes = 0

    def features(self, sweep: list[list[int]]) -> list[float]:
        half = len(sweep) // 2
        counts = [[0, 0] for _ in self.w]
        v = [0.0] * len(self.w)
        for t, row in enumerate(sweep):
            for n, weights in enumerate(self.w):
                v[n] = self.beta * v[n] + sum(w * s for w, s in zip(weights,
                                                                    row))
                if v[n] >= self.threshold:
                    counts[n][t >= half] += 1
                    v[n] = 0.0
                    self.spikes += 1
        return [c / half for pair in counts for c in pair] + [1.0]


class SpikeReadout:
    """A linear readout over spike counts, trained by the delta rule."""

    def __init__(self, size: int):
        self.w = [0.0] * size

    def score(self, features: list[float]) -> float:
        return sum(w * f for w, f in zip(self.w, features))

    def train(self, data: list[tuple[list[float], int]], epochs: int = 30,
              rate: float = 0.1) -> None:
        for _ in range(epochs):
            for features, label in data:
                error = label - math.tanh(self.score(features))
                for i, f in enumerate(features):
                    self.w[i] += rate * error * f

    def accuracy(self, data: list[tuple[list[float], int]]) -> float:
        right = sum((self.score(f) > 0) == (label > 0) for f, label in data)
        return right / len(data)


# ---------------------------------------------------------------------------
# Rule 7: WebAssembly, compiled and sandboxed
# ---------------------------------------------------------------------------

WASM_HEADER = b"\0asm\x01\0\0\0"
I32, F64 = 0x7F, 0x7C
PAGE = 65536
MAX_PAGES = 16
FUEL = 2_000_000


def uleb(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def sleb(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        done = (value == 0 and not byte & 0x40) or (value == -1
                                                    and byte & 0x40)
        out.append(byte | (0 if done else 0x80))
        if done:
            return bytes(out)


def _vec(items: list[bytes]) -> bytes:
    return uleb(len(items)) + b"".join(items)


def _name(text: str) -> bytes:
    raw = text.encode("utf-8")
    return uleb(len(raw)) + raw


def _wasm_section(number: int, payload: bytes) -> bytes:
    return bytes([number]) + uleb(len(payload)) + payload


def _functype(params: tuple[int, ...], results: tuple[int, ...]) -> bytes:
    return b"\x60" + _vec([bytes([p]) for p in params]) + _vec(
        [bytes([r]) for r in results])


def _body(locals_: list[tuple[int, int]], code: bytes) -> bytes:
    body = _vec([uleb(count) + bytes([kind]) for count, kind in locals_])
    body += code + b"\x0b"
    return uleb(len(body)) + body


class Asm:
    """Writes instructions for one function body."""

    def __init__(self) -> None:
        self.out = bytearray()

    def op(self, *codes: int) -> Asm:
        self.out += bytes(codes)
        return self

    def i32(self, value: int) -> Asm:
        self.out += b"\x41" + sleb(value)
        return self

    def f64(self, value: float) -> Asm:
        self.out += b"\x44" + struct.pack("<d", value)
        return self

    def get(self, index: int) -> Asm:
        self.out += b"\x20" + uleb(index)
        return self

    def set(self, index: int) -> Asm:
        self.out += b"\x21" + uleb(index)
        return self

    def address(self, base: int, row: int, width: int, col: int) -> Asm:
        """base + (row * width + col) * 8, from locals."""
        self.get(base).get(row).get(width).op(0x6C).get(col).op(0x6A)
        self.i32(3).op(0x74).op(0x6A)
        return self

    def count(self, var: int, limit: int, body: Callable[[], None]) -> Asm:
        """for var in range(limit): body()"""
        self.i32(0).set(var)
        self.op(0x02, 0x40, 0x03, 0x40)
        self.get(var).get(limit).op(0x4E, 0x0D, 0x01)
        body()
        self.get(var).i32(1).op(0x6A).set(var)
        self.op(0x0C, 0x00, 0x0B, 0x0B)
        return self


def _matmul_code() -> bytes:
    """matmul(a, b, out, n, k, m, relu), locals i, j, p and acc."""
    A, B, OUT, N, K, M, RELU, I, J, P, ACC = range(11)
    asm = Asm()

    def inner() -> None:
        asm.get(ACC)
        asm.address(A, I, K, P).op(0x2B, 0x03, 0x00)
        asm.address(B, P, M, J).op(0x2B, 0x03, 0x00)
        asm.op(0xA2, 0xA0).set(ACC)

    def cell() -> None:
        asm.f64(0.0).set(ACC)
        asm.count(P, K, inner)
        asm.op(0x02, 0x40).get(RELU).op(0x45, 0x0D, 0x00)
        asm.get(ACC).f64(0.0).op(0xA5).set(ACC).op(0x0B)
        asm.address(OUT, I, M, J).get(ACC).op(0x39, 0x03, 0x00)

    asm.count(I, N, lambda: asm.count(J, M, cell))
    return bytes(asm.out)


@dataclass(frozen=True)
class GcnLayout:
    """Where each matrix lives in the module's memory, in bytes."""

    n: int
    features: int
    hidden: int
    classes: int
    a_hat: int
    x: int
    w1: int
    w2: int
    t1: int
    h: int
    t2: int
    z: int
    end: int

    @classmethod
    def of(cls, n: int, features: int, hidden: int, classes: int,
           ) -> GcnLayout:
        sizes = (n * n, n * features, features * hidden, hidden * classes,
                 n * hidden, n * hidden, n * classes, n * classes)
        offsets = []
        at = 0
        for size in sizes:
            offsets.append(at)
            at += size * 8
        return cls(n, features, hidden, classes, *offsets, at)


def _flat(matrix: Matrix) -> list[float]:
    return [v for row in matrix for v in row]


def compile_gcn(model: Gcn) -> tuple[bytes, GcnLayout]:
    """A wasm32 module that computes the GCN's forward pass.

    It imports nothing. Its memory holds the graph, the features and the
    weights. ``forward`` writes the logits to ``layout.z``.
    """
    task = model.task
    layout = GcnLayout.of(len(task.x), len(task.x[0]), len(model.w2),
                          len(model.w2[0]))
    data = b"".join(struct.pack(f"<{len(values)}d", *values) for values in (
        _flat(task.a_hat), _flat(task.x), _flat(model.w1), _flat(model.w2)))
    forward = Asm()
    L = layout
    for a, b, out, n, k, m, relu in (
            (L.x, L.w1, L.t1, L.n, L.features, L.hidden, 0),
            (L.a_hat, L.t1, L.h, L.n, L.n, L.hidden, 1),
            (L.h, L.w2, L.t2, L.n, L.hidden, L.classes, 0),
            (L.a_hat, L.t2, L.z, L.n, L.n, L.classes, 0)):
        for value in (a, b, out, n, k, m, relu):
            forward.i32(value)
        forward.op(0x10, 0x00)
    pages = -(-layout.end // PAGE)
    module = (
        WASM_HEADER
        + _wasm_section(1, _vec([_functype((I32,) * 7, ()), _functype((), ())]))
        + _wasm_section(3, _vec([uleb(0), uleb(1)]))
        + _wasm_section(5, _vec([b"\x00" + uleb(pages)]))
        + _wasm_section(7, _vec([_name("forward") + b"\x00" + uleb(1),
                            _name("memory") + b"\x02" + uleb(0)]))
        + _wasm_section(10, _vec([_body([(3, I32), (1, F64)], _matmul_code()),
                             _body([], bytes(forward.out))]))
        + _wasm_section(11, _vec([b"\x00" + b"\x41" + sleb(0) + b"\x0b"
                             + uleb(len(data)) + data])))
    return module, layout


def _one_function_module(code: bytes, *, imports: bytes = b"",
                         pages: int = 1) -> bytes:
    """A module exporting ``run`` with the given body, for probing the
    sandbox."""
    types = [_functype((), ())]
    if imports:
        types.append(_functype((I32, I32, I32, I32), (I32,)))
    function_index = 1 if imports else 0
    return (WASM_HEADER
            + _wasm_section(1, _vec(types))
            + (_wasm_section(2, _vec([imports])) if imports else b"")
            + _wasm_section(3, _vec([uleb(0)]))
            + _wasm_section(5, _vec([b"\x00" + uleb(pages)]))
            + _wasm_section(7, _vec([_name("run") + b"\x00"
                                + uleb(function_index)]))
            + _wasm_section(10, _vec([_body([], code)])))


def wasi_module() -> bytes:
    """Asks the host for WASI's fd_write, as a wasm32-wasi build would."""
    entry = (_name("wasi_snapshot_preview1") + _name("fd_write") + b"\x00"
             + uleb(1))
    return _one_function_module(b"", imports=entry)


def escape_module() -> bytes:
    """Stores a value one byte past the end of its memory."""
    return _one_function_module(bytes(Asm().i32(PAGE - 7).f64(1.0)
                                      .op(0x39, 0x03, 0x00).out))


def spin_module() -> bytes:
    """Loops forever."""
    return _one_function_module(b"\x03\x40\x0c\x00\x0b")


def grow_module() -> bytes:
    """Asks for more memory at run time."""
    return _one_function_module(bytes(Asm().i32(1).op(0x40, 0x00, 0x1A).out))


#: The instructions the sandbox runs. Anything else is refused at load.
INSTRUCTIONS = {
    0x02: "block", 0x03: "loop", 0x0B: "end", 0x0C: "br", 0x0D: "br_if",
    0x0F: "return", 0x10: "call", 0x1A: "drop",
    0x20: "local.get", 0x21: "local.set", 0x22: "local.tee",
    0x2B: "f64.load", 0x39: "f64.store",
    0x41: "i32.const", 0x44: "f64.const",
    0x45: "i32.eqz", 0x4E: "i32.ge_s", 0x6A: "i32.add", 0x6C: "i32.mul",
    0x74: "i32.shl", 0xA0: "f64.add", 0xA2: "f64.mul", 0xA5: "f64.max",
}


class _Reader:
    def __init__(self, data: bytes, pos: int = 0, end: int | None = None):
        self.data = data
        self.pos = pos
        self.end = len(data) if end is None else end

    def byte(self) -> int:
        if self.pos >= self.end:
            raise Rejected("module", "it ends in the middle of a section")
        value = self.data[self.pos]
        self.pos += 1
        return value

    def uleb(self) -> int:
        result = shift = 0
        while True:
            byte = self.byte()
            result |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                return result

    def sleb(self) -> int:
        result = shift = 0
        while True:
            byte = self.byte()
            result |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                if byte & 0x40:
                    result -= 1 << shift
                return result

    def raw(self, n: int) -> bytes:
        if self.pos + n > self.end:
            raise Rejected("module", "it ends in the middle of a section")
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def name(self) -> str:
        return self.raw(self.uleb()).decode("utf-8")


@dataclass
class WasmFunction:
    params: tuple[int, ...]
    results: tuple[int, ...]
    locals: tuple[int, ...]
    code: list[tuple[int, int, int]]
    ends: dict[int, int]


@dataclass
class WasmModule:
    """A decoded module the sandbox has agreed to run."""

    functions: list[WasmFunction]
    pages: int
    exports: dict[str, tuple[int, int]]
    data: list[tuple[int, bytes]]
    size: int

    @classmethod
    def decode(cls, wasm: bytes) -> WasmModule:
        """Read a module, and refuse anything the sandbox does not offer.

        Imports are refused, because a wasm32-unknown-unknown module has no
        host to import from. So are the instructions and sections the
        interpreter does not implement, and more memory than it gives.
        """
        if wasm[:8] != WASM_HEADER:
            raise Rejected("module", "it is not WebAssembly version 1")
        reader = _Reader(wasm, 8)
        types: list[tuple[tuple[int, ...], tuple[int, ...]]] = []
        indices: list[int] = []
        pages = 0
        exports: dict[str, tuple[int, int]] = {}
        bodies: list[WasmFunction] = []
        data: list[tuple[int, bytes]] = []
        while reader.pos < len(wasm):
            number = reader.byte()
            size = reader.uleb()
            section = _Reader(wasm, reader.pos, reader.pos + size)
            reader.pos += size
            if number == 0:
                continue
            if number == 1:
                for _ in range(section.uleb()):
                    if section.byte() != 0x60:
                        raise Rejected("module", "a type is not a function")
                    params = tuple(section.byte()
                                   for _ in range(section.uleb()))
                    results = tuple(section.byte()
                                    for _ in range(section.uleb()))
                    types.append((params, results))
            elif number == 2:
                count = section.uleb()
                if count:
                    module, name = section.name(), section.name()
                    raise Rejected("module", (
                        f"it imports {module}.{name}; a wasm32-unknown-"
                        f"unknown module imports nothing, and the sandbox "
                        f"offers no host functions"))
            elif number == 3:
                indices = [section.uleb() for _ in range(section.uleb())]
            elif number == 5:
                for _ in range(section.uleb()):
                    flag = section.byte()
                    pages = section.uleb()
                    if flag:
                        section.uleb()
                if pages > MAX_PAGES:
                    raise Rejected("module", (
                        f"it asks for {pages} pages of memory; the sandbox "
                        f"gives {MAX_PAGES}"))
            elif number == 7:
                for _ in range(section.uleb()):
                    name = section.name()
                    exports[name] = (section.byte(), section.uleb())
            elif number == 10:
                for index in range(section.uleb()):
                    params, results = types[indices[index]]
                    bodies.append(cls._function(section, params, results))
            elif number == 11:
                for _ in range(section.uleb()):
                    if section.byte() != 0:
                        raise Rejected("module", "a data segment is passive")
                    if section.byte() != 0x41:
                        raise Rejected("module", "a data offset is not a "
                                                 "constant")
                    offset = section.sleb()
                    if section.byte() != 0x0B:
                        raise Rejected("module", "a data offset is not a "
                                                 "constant")
                    data.append((offset, section.raw(section.uleb())))
            else:
                raise Rejected("module", (
                    f"section {number} is outside what the sandbox runs"))
        return cls(bodies, pages, exports, data, len(wasm))

    @staticmethod
    def _function(section: _Reader, params: tuple[int, ...],
                  results: tuple[int, ...]) -> WasmFunction:
        size = section.uleb()
        body = _Reader(section.data, section.pos, section.pos + size)
        section.pos += size
        local_types: list[int] = []
        for _ in range(body.uleb()):
            count, kind = body.uleb(), body.byte()
            local_types += [kind] * count
        code: list[tuple[int, int, int]] = []
        ends: dict[int, int] = {}
        open_blocks: list[int] = []
        while body.pos < body.end:
            op = body.byte()
            if op not in INSTRUCTIONS:
                raise Rejected("module", (
                    f"instruction 0x{op:02x} is outside the sandbox's "
                    f"instruction set"))
            a = b = 0
            if op in (0x02, 0x03):
                if body.byte() != 0x40:
                    raise Rejected("module", "a block returns a value")
                open_blocks.append(len(code))
            elif op == 0x0B:
                if open_blocks:
                    ends[open_blocks.pop()] = len(code)
            elif op in (0x0C, 0x0D, 0x10, 0x20, 0x21, 0x22):
                a = body.uleb()
            elif op in (0x2B, 0x39):
                body.uleb()
                a = body.uleb()
            elif op == 0x41:
                a = body.sleb()
            elif op == 0x44:
                a = struct.unpack("<d", body.raw(8))[0]  # type: ignore[assignment]
            code.append((op, a, b))
        if open_blocks or not code or code[-1][0] != 0x0B:
            raise Rejected("module", "a function body is not closed")
        return WasmFunction(params, results, tuple(local_types), code, ends)


def _i32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - (1 << 32) if value & 0x80000000 else value


class WasmInstance:
    """A running module: its own memory, and a budget of fuel."""

    def __init__(self, module: WasmModule, fuel: int = FUEL):
        self.module = module
        self.memory = bytearray(module.pages * PAGE)
        self.fuel = fuel
        self.burned = 0
        self.depth = 0
        for offset, chunk in module.data:
            if offset < 0 or offset + len(chunk) > len(self.memory):
                raise Rejected("module", "a data segment lies outside memory")
            self.memory[offset:offset + len(chunk)] = chunk

    def call(self, export: str, *args: Any) -> list[Any]:
        kind, index = self.module.exports.get(export, (None, None))
        if kind != 0x00 or index is None:
            raise Trap(f"no exported function {export!r}")
        try:
            return self._invoke(index, list(args))
        except (IndexError, KeyError, struct.error) as exc:
            raise Trap(f"invalid module: {type(exc).__name__}") from exc

    def read_f64s(self, offset: int, count: int) -> list[float]:
        return list(struct.unpack_from(f"<{count}d", self.memory, offset))

    def _address(self, base: int, offset: int) -> int:
        address = (base & 0xFFFFFFFF) + offset
        if address + 8 > len(self.memory):
            raise Trap("out of bounds memory access")
        return address

    def _invoke(self, index: int, args: list[Any]) -> list[Any]:
        self.depth += 1
        if self.depth > 64:
            raise Trap("call stack exhausted")
        fn = self.module.functions[index]
        local = args + [0.0 if t == F64 else 0 for t in fn.locals]
        stack: list[Any] = []
        labels: list[tuple[int, int, bool]] = []
        code, pc = fn.code, 0
        while True:
            if self.burned >= self.fuel:
                raise Trap("out of fuel")
            self.burned += 1
            op, a, _ = code[pc]
            pc += 1
            if op == 0x20:
                stack.append(local[a])
            elif op == 0x21:
                local[a] = stack.pop()
            elif op == 0x41 or op == 0x44:
                stack.append(a)
            elif op == 0x6A:
                y = stack.pop()
                stack.append(_i32(stack.pop() + y))
            elif op == 0x6C:
                y = stack.pop()
                stack.append(_i32(stack.pop() * y))
            elif op == 0x74:
                y = stack.pop()
                stack.append(_i32(stack.pop() << (y & 31)))
            elif op == 0x2B:
                at = self._address(stack.pop(), a)
                stack.append(struct.unpack_from("<d", self.memory, at)[0])
            elif op == 0x39:
                value = stack.pop()
                at = self._address(stack.pop(), a)
                struct.pack_into("<d", self.memory, at, value)
            elif op == 0xA0:
                y = stack.pop()
                stack.append(stack.pop() + y)
            elif op == 0xA2:
                y = stack.pop()
                stack.append(stack.pop() * y)
            elif op == 0xA5:
                y = stack.pop()
                stack.append(fmax(stack.pop(), y))
            elif op == 0x4E:
                y = stack.pop()
                stack.append(1 if stack.pop() >= y else 0)
            elif op == 0x45:
                stack.append(1 if stack.pop() == 0 else 0)
            elif op == 0x02:
                labels.append((fn.ends[pc - 1] + 1, len(stack), False))
            elif op == 0x03:
                labels.append((pc, len(stack), True))
            elif op == 0x0B:
                if not labels:
                    break
                labels.pop()
            elif op == 0x0C or (op == 0x0D and stack.pop() != 0):
                target, height, is_loop = labels[-1 - a]
                del stack[height:]
                del labels[len(labels) - a - (0 if is_loop else 1):]
                pc = target
            elif op == 0x0D:
                pass
            elif op == 0x22:
                local[a] = stack[-1]
            elif op == 0x1A:
                stack.pop()
            elif op == 0x10:
                callee = self.module.functions[a]
                count = len(callee.params)
                call_args = stack[len(stack) - count:] if count else []
                del stack[len(stack) - count:]
                stack.extend(self._invoke(a, call_args))
            elif op == 0x0F:
                break
        self.depth -= 1
        return stack[len(stack) - len(fn.results):] if fn.results else []


@dataclass(frozen=True)
class Deployment:
    """A model shipped as WebAssembly, and what the sandbox made of it."""

    wasm: bytes
    sha256: str
    imports: int
    agree: bool
    predictions: tuple[int, ...]
    fuel: int
    path: str | None


def deploy_gcn(model: Gcn, workspace: Path | None) -> Deployment:
    wasm, layout = compile_gcn(model)
    module = WasmModule.decode(wasm)
    instance = WasmInstance(module)
    instance.call("forward")
    logits = instance.read_f64s(layout.z, layout.n * layout.classes)
    expected = _flat(model.forward()["z"])
    z = [logits[i * layout.classes:(i + 1) * layout.classes]
         for i in range(layout.n)]
    path = None
    if workspace is not None:
        target = workspace / "sovereign_gcn.wasm"
        target.write_bytes(wasm)
        path = str(target)
    return Deployment(wasm, hashlib.sha256(wasm).hexdigest(), 0,
                      logits == expected, tuple(model.predictions(z)),
                      instance.burned, path)


# ---------------------------------------------------------------------------
# The skills
# ---------------------------------------------------------------------------

def _fresh(agent: SovereignAgent, key: str) -> float:
    """1.0 the first time a skill produces something, a token after."""
    if key in agent.achieved:
        return 0.05
    agent.achieved.append(key)
    return 1.0


def skill_align(agent: SovereignAgent) -> dict[str, Any]:
    """Inspect the beliefs against the agent's own counts."""
    agent.skill_runs.append("Align")
    beliefs = {name: round(value, 3) for name, value in
               agent.graph.nodes.items()}
    sensory = max(agent.graph.nodes[b] for b in SENSORY_BELIEFS)
    return {"value": 0.6 if sensory > 0.5 else 0.1, "beliefs": beliefs,
            "metrics": agent.metrics.snapshot()}


def skill_train_gnn(agent: SovereignAgent) -> dict[str, Any]:
    """Train a graph network on two communities, from scratch."""
    agent.skill_runs.append("TrainGnn")
    lcg = agent.lcg.fork("gnn")
    task = make_graph_task(lcg)
    model = Gcn(task, lcg)
    before = model.loss()
    model.train()
    agent.models["gnn"] = model
    agent.checks["gnn"] = model.gradient_check(lcg)
    agent.tests_passed = False
    return {"value": _fresh(agent, "gnn"), "loss before": before,
            "loss after": model.loss(), "accuracy": model.accuracy(task.test),
            "gradient error": agent.checks["gnn"]}


def _sensor_series(agent: SovereignAgent, length: int = 24,
                   ) -> tuple[list[float], list[float]]:
    history = agent.sources[2].history
    if len(history) < length + 1:
        raise SkillFailed("TrainRnn", (
            f"{len(history)} sensor readings; it needs {length + 1}"))
    scaled = [(t - 45.0) / 10.0 for t in history[-(length + 1):]]
    return scaled[:-1], scaled[1:]


def skill_train_rnn(agent: SovereignAgent) -> dict[str, Any]:
    """Train an Elman RNN to predict the next sensor reading."""
    agent.skill_runs.append("TrainRnn")
    xs, targets = _sensor_series(agent)
    lcg = agent.lcg.fork("rnn")
    model = ElmanRnn(lcg)
    before = model.loss(xs, targets)
    model.train(xs, targets)
    agent.models["rnn"] = model
    agent.series["rnn"] = (xs, targets)
    agent.checks["rnn"] = model.gradient_check(xs, targets, lcg)
    agent.tests_passed = False
    return {"value": _fresh(agent, "rnn"), "loss before": before,
            "loss after": model.loss(xs, targets),
            "gradient error": agent.checks["rnn"]}


def skill_train_snn(agent: SovereignAgent) -> dict[str, Any]:
    """Train a spiking reservoir's readout to tell a sweep's direction."""
    agent.skill_runs.append("TrainSnn")
    lcg = agent.lcg.fork("snn")
    dvs = agent.sources[0]
    reservoir = LifReservoir(lcg, inputs=dvs.width)
    data = []
    for i in range(60):
        direction = 1 if i % 2 else -1
        data.append((reservoir.features(dvs.sweep(direction, lcg)),
                     direction))
    readout = SpikeReadout(len(data[0][0]))
    readout.train(data[:40])
    agent.models["snn"] = (reservoir, readout)
    agent.checks["snn"] = readout.accuracy(data[40:])
    agent.tests_passed = False
    return {"value": _fresh(agent, "snn"), "accuracy": agent.checks["snn"],
            "spikes": reservoir.spikes}


def skill_test(agent: SovereignAgent) -> dict[str, Any]:
    """Check every trained model again: gradients, and held-out accuracy."""
    agent.skill_runs.append("Test")
    results = {}
    lcg = Lcg(agent.seed ^ 0x7E57)
    if "gnn" in agent.models:
        results["gnn"] = agent.models["gnn"].gradient_check(lcg) < (
            GRADIENT_TOLERANCE)
    if "rnn" in agent.models:
        xs, targets = agent.series["rnn"]
        results["rnn"] = agent.models["rnn"].gradient_check(
            xs, targets, lcg) < GRADIENT_TOLERANCE
    if "snn" in agent.models:
        results["snn"] = agent.checks["snn"] >= 0.75
    passed = bool(results) and all(results.values())
    agent.tests_passed = passed
    key = "test:" + ",".join(sorted(results))
    value = _fresh(agent, key) * 0.4 if passed else 0.0
    return {"value": value, "passed": passed, "results": results}


def skill_refactor(agent: SovereignAgent) -> dict[str, Any]:
    """Tune the policy from recent reward: colder when it is going badly."""
    agent.skill_runs.append("Refactor")
    recent = agent.rewards[-8:]
    mean = sum(recent) / len(recent) if recent else 0.0
    policy = agent.policy
    if mean < 0.0 and policy.temperature > 0.25:
        old = policy.temperature
        policy.temperature = max(0.25, round(old * 0.8, 6))
        agent.refactors.append((old, policy.temperature))
        return {"value": 0.3, "temperature": policy.temperature}
    return {"value": 0.0, "temperature": policy.temperature}


def skill_deploy(agent: SovereignAgent) -> dict[str, Any]:
    """Ship the tested graph network as a WebAssembly module."""
    agent.skill_runs.append("Deploy")
    model = agent.models.get("gnn")
    if model is None:
        raise SkillFailed("Deploy", "nothing has been trained to deploy")
    if not agent.tests_passed:
        raise SkillFailed("Deploy", "the last Test did not pass")
    deployment = deploy_gcn(model, agent.workspace)
    agent.deployment = deployment
    return {"value": _fresh(agent, "deploy") if deployment.agree else 0.0,
            "bytes": len(deployment.wasm), "sha256": deployment.sha256,
            "agree": deployment.agree}


#: The page's skills, with its scopes: Refactor and Test have none.
BUILTIN_SKILLS: tuple[tuple[str, Callable[..., dict[str, Any]], str | None],
                      ...] = (
    ("Align", skill_align, "inspect"),
    ("TrainRnn", skill_train_rnn, "train"),
    ("TrainGnn", skill_train_gnn, "train"),
    ("TrainSnn", skill_train_snn, "train"),
    ("Refactor", skill_refactor, None),
    ("Test", skill_test, None),
    ("Deploy", skill_deploy, "deploy"),
)


# ---------------------------------------------------------------------------
# The agent
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class StepRecord:
    tick: int
    polled: tuple[int, ...]
    sampled: int
    kept_salience: float
    dropped_salience: float
    consolidated: bool
    forgotten: int
    action: str
    probability: float
    status: str
    value: float
    grants: tuple[str, ...]


class SovereignAgent:
    """Sovereign-1: polls, samples, remembers, believes, chooses, learns."""

    def __init__(self, seed: int = SEED, *, echo: bool = False,
                 workspace: Path | None = None):
        self.seed = seed
        self.workspace = workspace
        self.audit = audit_closure(MODULE)
        if not self.audit.clean:
            raise Rejected(NAME, self.audit.findings[0].describe())
        self.lcg = Lcg(seed)
        self.grants: list[str] = []
        self.metrics = Metrics()
        self.metrics_hook = MetricsHook(self.metrics)
        self.console = ConsoleHook(echo)
        self.hooks = HookBus()
        self.hooks.add(self.console)
        self.hooks.add(self.metrics_hook)
        self.sources = (DvsSource(self.lcg.fork("dvs")),
                        LogSource(self.lcg.fork("logs")),
                        SensorSource(self.lcg.fork("sensor")))
        self.sampler = PrioritySampler(k=4)
        self.brain = SpimBrain()
        self.graph = default_graph()
        self.registry = SkillRegistry(self.hooks)
        for name, fn, scope in BUILTIN_SKILLS:
            self.registry.register(name, fn, scope,
                                   (fn.__doc__ or "").strip())
        self.policy = SoftmaxPolicy([name for name, _, _ in BUILTIN_SKILLS],
                                    self.lcg.fork("policy"))
        self.models: dict[str, Any] = {}
        self.series: dict[str, tuple[list[float], list[float]]] = {}
        self.checks: dict[str, float] = {}
        self.tests_passed = False
        self.deployment: Deployment | None = None
        self.achieved: list[str] = []
        self.journal: list[StepRecord] = []
        self.skill_runs: list[str] = []
        self.rewards: list[float] = []
        self.refactors: list[tuple[float, float]] = []

    def grant(self, capability: str) -> None:
        """Grant a capability. Nothing is granted until this is called."""
        if capability not in SCOPES:
            raise Rejected(capability, (
                f"no such capability; the agent grants "
                f"{', '.join(SCOPES)}"))
        if capability not in self.grants:
            self.grants.append(capability)
        # What denials taught was the cost of a capability the agent lacked.
        # A grant removes that cost, so the lesson is cleared with it.
        for name, skill in self.registry.skills.items():
            if skill.scope == capability and name in self.policy.preferences:
                self.policy.preferences[name] = max(
                    0.0, self.policy.preferences[name])
        self.hooks.emit("grant", capability=capability)

    def revoke(self, capability: str) -> None:
        if capability in self.grants:
            self.grants.remove(capability)
        self.hooks.emit("revoke", capability=capability)

    def invoke(self, skill: str) -> dict[str, Any]:
        """An operator's request for one skill, by name. Grants apply."""
        return self.registry.invoke(skill, self)

    def step(self, tick: int) -> StepRecord:
        """One tick: poll, sample, remember, believe, choose, act, learn."""
        events: list[Event] = []
        polled = []
        for source in self.sources:
            found = source.poll(tick)
            polled.append(len(found))
            events += found
            self.hooks.emit("poll", source=source.name, events=len(found))
        chosen = self.sampler.sample(events)
        kept = {id(e) for e in chosen}
        dropped = [e for e in events if id(e) not in kept]
        self.hooks.emit("sample", kept=len(chosen), of=len(events))
        for event in chosen:
            self.brain.encode(event)
            self.hooks.emit("encode", source=event.source, kind=event.kind)
        consolidated = tick % CONSOLIDATE_EVERY == CONSOLIDATE_EVERY - 1
        forgotten = 0
        if consolidated:
            self.brain.consolidate(self.graph)
            self.hooks.emit("consolidate", tick=tick)
            forgotten = self.brain.forget()
            self.hooks.emit("forget", dropped=forgotten)
        action, probs = self.policy.select(self.graph)
        self.hooks.emit("select", action=action,
                        probability=round(probs[action], 4))
        try:
            value = float(self.registry.invoke(action, self)["value"])
            status = "ok"
        except Denied:
            value, status = -1.0, "denied"
        except SkillFailed:
            value, status = -0.5, "failed"
        self.policy.reward(action, value, probs)
        self.rewards.append(value)
        self.hooks.emit("reward", action=action, value=value)
        self._reflect()
        record = StepRecord(
            tick, tuple(polled), len(chosen),
            min((e.salience for e in chosen), default=0.0),
            max((e.salience for e in dropped), default=0.0),
            consolidated, forgotten, action, probs[action], status, value,
            tuple(self.grants))
        self.journal.append(record)
        return record

    def _reflect(self) -> None:
        """Beliefs about itself, from what its skills have done."""
        g = self.graph
        g.set("no model trained", 0.0 if "gnn" in self.models else 1.0)
        g.set("model untested", 1.0 if self.models and not self.tests_passed
              else 0.0)
        g.set("ready to deploy", 1.0 if self.tests_passed
              and "gnn" in self.models and self.deployment is None else 0.0)
        recent = self.rewards[-8:]
        g.set("rewards falling", -sum(recent) / len(recent) if recent else 0.0)

    def digest(self) -> str:
        """SHA-256 over everything the run decided and learned."""
        state = {
            "seed": self.seed,
            "journal": [asdict(r) for r in self.journal],
            "preferences": self.policy.preferences,
            "beliefs": self.graph.nodes,
            "models": {name: _weights(model)
                       for name, model in self.models.items()},
            "deployment": self.deployment.sha256 if self.deployment else None,
            "draws": self.lcg.draws,
        }
        text = json.dumps(state, sort_keys=True, default=repr)
        return hashlib.sha256(text.encode()).hexdigest()


def _weights(model: Any) -> Any:
    if isinstance(model, Gcn):
        return [model.w1, model.w2]
    if isinstance(model, ElmanRnn):
        return [getattr(model, name) for name in ElmanRnn.PARAMETERS]
    reservoir, readout = model
    return [reservoir.w, readout.w]


def run_episode(agent: SovereignAgent, ticks: int = TICKS,
                grants: Mapping[int, tuple[str, ...]] = GRANTS_AT,
                ) -> list[StepRecord]:
    """The agent on its own, with the operator granting on a schedule."""
    for tick in range(ticks):
        for capability in grants.get(tick, ()):
            agent.grant(capability)
        agent.step(tick)
    return agent.journal


def save_journal(agent: SovereignAgent, path: Path, ticks: int,
                 grants: Mapping[int, tuple[str, ...]]) -> dict[str, Any]:
    record = {"seed": agent.seed, "ticks": ticks,
              "grants": {str(k): list(v) for k, v in grants.items()},
              "digest": agent.digest(),
              "steps": [asdict(r) for r in agent.journal]}
    path.write_text(json.dumps(record, indent=1), encoding="utf-8")
    return record


def replay(path: Path) -> tuple[bool, str, str]:
    """Run a saved journal again from its seed, and compare digests."""
    record = json.loads(path.read_text(encoding="utf-8"))
    agent = SovereignAgent(record["seed"])
    run_episode(agent, record["ticks"],
                {int(k): tuple(v) for k, v in record["grants"].items()})
    return agent.digest() == record["digest"], record["digest"], agent.digest()


# ---------------------------------------------------------------------------
# Plugins the run offers the agent
# ---------------------------------------------------------------------------

PLUGINS = {
    "count_beliefs": (
        '"""Count the beliefs held with confidence above one half."""\n\n'
        'SCOPE = "inspect"\n\n\n'
        'def skill(agent):\n'
        '    held = [name for name, confidence in agent.graph.nodes.items()\n'
        '            if confidence > 0.5]\n'
        '    return {"value": 0.1, "held": held}\n'),
    "uses_numpy": (
        '"""Average the beliefs, with numpy."""\n'
        'import numpy as np\n\n'
        'SCOPE = "inspect"\n\n\n'
        'def skill(agent):\n'
        '    return {"value": float(np.mean(list(agent.graph.nodes.values())))}\n'),
    "pokes_memory": (
        '"""Read the policy\'s preferences straight out of memory."""\n'
        'import ctypes\n\n'
        'SCOPE = "inspect"\n\n\n'
        'def skill(agent):\n'
        '    return {"value": ctypes.c_double.from_address(id(agent)).value}\n'),
    "runs_text": (
        '"""Run whatever the operator last wrote."""\n\n'
        'SCOPE = None\n\n\n'
        'def skill(agent):\n'
        '    exec(agent.note)\n'
        '    return {"value": 0.0}\n'),
    "rolls_dice": (
        '"""Pick a belief at random."""\n'
        'import random\n\n'
        'SCOPE = "inspect"\n\n\n'
        'def skill(agent):\n'
        '    return {"value": random.random()}\n'),
    "wrong_scope": (
        '"""Everything, everywhere."""\n\n'
        'SCOPE = "root"\n\n\n'
        'def skill(agent):\n'
        '    return {"value": 1.0}\n'),
}


def write_plugins(root: Path) -> dict[str, Path]:
    folder = root / "plugins"
    folder.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, text in PLUGINS.items():
        path = folder / f"{name}.py"
        path.write_text(text, encoding="utf-8")
        paths[name] = path
    return paths


# ---------------------------------------------------------------------------
# Wiring onto the runtime
# ---------------------------------------------------------------------------

def policy_for(root: Path) -> Policy:
    return Policy(risk_ceiling=Risk.HIGH, approval_at=Risk.HIGH,
                  workspace=root)


def tool_name(skill: str) -> str:
    out = ""
    for ch in skill:
        out += ("_" + ch.lower()) if ch.isupper() and out else ch.lower()
    return out


def build(agent: SovereignAgent, atlas: Atlas) -> Atlas:
    """The catalogued agent as one worker, its skills as tools."""
    for name, _, _ in BUILTIN_SKILLS:
        def run(skill: str = name) -> dict[str, Any]:
            try:
                result = agent.invoke(skill)
            except AgentError as exc:
                return {"status": type(exc).__name__, "error": str(exc)}
            return {"status": "ok", "value": result["value"]}
        atlas.tool(tool_name(name), run, risk=Risk.LOW,
                   capabilities="sovereign")
    atlas.worker(AGENT, capability="sovereign", max_retries=0)
    return atlas


def _work(atlas: Atlas, tool: str) -> dict[str, Any]:
    atlas.plan([Step("sovereign", tool, {})])
    result = atlas.run(tool)
    return result.results[-1].output if result.ok else {}


# ---------------------------------------------------------------------------
# The blueprint and the run
# ---------------------------------------------------------------------------

def blueprint() -> Blueprint:
    """The outcomes the run promises, over the seven rules and the agent."""
    bp = Blueprint("Sovereign Agent outcomes", width=66)
    bp.declare(
        # rule 5: zero dependencies, no unsafe code
        "the agent's import closure is audited before it starts, cleanly",
        "a plugin importing numpy is refused before it loads",
        "a plugin importing ctypes is refused as unsafe",
        "a plugin that runs exec on text is refused as unauditable",
        "a clean plugin loads under its declared scope and runs",
        # rule 6: the LCG
        "the LCG reproduces Knuth's MMIX sequence",
        "a plugin drawing from random is refused",
        "the journal replays from its recorded seed to the same digest",
        "another seed gives another journal",
        # rule 1: grants and Denied
        "with no grant, Align is denied and its body never runs",
        "granting inspect lets the same call run",
        "a capability outside inspect, train and deploy cannot be granted",
        "revoking a grant denies the skill again",
        "Denied is its own variant, raised only for a missing grant",
        # rule 2: scopes
        "every built-in skill carries the page's scope",
        "a skill or plugin with an unknown scope is refused",
        "unscoped skills run with nothing granted",
        "in the episode, Deploy was denied until granted, then ran",
        # rule 3: the softmax policy
        "every action in the episode was chosen by the policy",
        "a stronger belief raises the probability of its action",
        "reward feedback moves the probabilities",
        "denials taught the policy to stop asking for deploy",
        # rule 4: metrics
        "the MetricsHook counted every event the agent emitted",
        "the map is shared: Align reads the object the hook writes",
        "the ConsoleHook and the MetricsHook saw the same events",
        # rule 7: WebAssembly
        "Deploy compiled the trained GCN to wasm with no imports",
        "the sandbox's logits equal the Python model's, bit for bit",
        "the module is written to the workspace as a .wasm file",
        "a module importing WASI's fd_write is refused before it runs",
        "a store past the module's memory traps and changes nothing",
        "a module that never stops is stopped by its fuel",
        "memory.grow is refused at load",
        # the agent itself
        "three sources are polled every tick",
        "attention keeps the most salient events",
        "the SPIM brain consolidates beliefs and forgets weak traces",
        "three networks train from scratch with gradients checked",
        "the agent is wired as one Atlas worker and reached",
    )
    return bp


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--echo", action="store_true",
                        help="print every hook event as it happens")
    parser.add_argument("--workspace", type=Path,
                        default=Path(".sovereign-run"))
    parser.add_argument("--blueprint", action="store_true",
                        help="print what the run promises, without running it")
    parser.add_argument("--seed", type=int, default=SEED,
                        help=f"the LCG's seed (default {SEED})")
    args = parser.parse_args(argv)

    use_utf8_stdout()
    bp = blueprint()
    if args.blueprint:
        print(bp.listing())
        return 0
    root = Path(args.workspace).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return _run(bp, root, args.seed, args.echo)


def _section(title: str) -> None:
    print(f"\n{RULE}\n{title}\n{RULE}")


def _run(bp: Blueprint, root: Path, seed: int, echo: bool) -> int:
    print(RULE)
    print("Sovereign Agent  (agent-atlas, 2026-10-03)")
    print(RULE)
    agent = SovereignAgent(seed, echo=echo, workspace=root)
    atlas = Atlas(workspace=root, policy=policy_for(root), echo=False,
                  budget=Budget(max_steps=50, max_tool_calls=50))
    try:
        print(f"agent     : {NAME}, seed {seed}")
        print(f"workspace : {root}")
        print(f"skills    : {', '.join(agent.registry.skills)}")
        print("1 agent, 7 governance rules, all enforced here")
        _audit_and_plugins(bp, agent, root)
        _grants_and_scopes(bp, seed, root)
        baseline = _episode(bp, agent, root)
        _policy(bp, agent, seed)
        _metrics(bp, agent, baseline)
        _sandbox(bp, agent)
        _section("The runtime")
        build(agent, atlas)
        output = _work(atlas, "align")
        actors = {row["actor"] for row in atlas.audit.tail(500)}
        print(f"  {AGENT} -> align: {output.get('status')}")
        bp.hold("the agent is wired as one Atlas worker and reached",
                tuple(atlas._workers) == AGENTS and AGENT in actors
                and output.get("status") == "ok",
                f"{len(atlas._workers)} worker, "
                f"{len(atlas.capability_catalog().get('sovereign', []))} tools")
        print()
        statuses = [r.status for r in agent.journal]
        return bp.report(trailer=(
            f"ticks: {len(agent.journal)}; actions ok "
            f"{statuses.count('ok')}, denied {statuses.count('denied')}, "
            f"failed {statuses.count('failed')}; events counted "
            f"{sum(agent.metrics.snapshot().values())}",
            f"digest {agent.digest()[:16]}; LCG draws {agent.lcg.draws}",
        ))
    finally:
        atlas.close()


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _audit_and_plugins(bp: Blueprint, agent: SovereignAgent,
                       root: Path) -> None:
    _section("Rule 5 and 6: audited before it runs, and one source of chance")
    audit = agent.audit
    print(f"  audited {len(audit.modules)} modules of {PACKAGE}; standard "
          f"library used: {len(audit.stdlib)} modules; findings: "
          f"{len(audit.findings)}")
    bp.hold("the agent's import closure is audited before it starts, cleanly",
            audit.clean and MODULE in audit.modules
            and f"{PACKAGE}.runtime" in audit.modules
            and len(audit.modules) >= 10,
            f"{len(audit.modules)} modules, {len(audit.findings)} findings")
    paths = write_plugins(root)
    outcomes: dict[str, str] = {}
    for name, path in paths.items():
        try:
            agent.registry.load_plugin(path)
            outcomes[name] = "loaded"
        except Rejected as exc:
            outcomes[name] = exc.reason
        print(f"  plugins/{name}.py".ljust(30) + outcomes[name][:58])
    never_ran = [n for n in ("uses_numpy", "pokes_memory", "runs_text",
                             "rolls_dice", "wrong_scope")
                 if n not in agent.registry.loaded
                 and n not in agent.registry.skills]
    bp.hold("a plugin importing numpy is refused before it loads",
            outcomes["uses_numpy"].startswith("external dependency")
            and "uses_numpy" in never_ran, outcomes["uses_numpy"][:40])
    bp.hold("a plugin importing ctypes is refused as unsafe",
            outcomes["pokes_memory"].startswith("unsafe")
            and "pokes_memory" in never_ran, outcomes["pokes_memory"][:40])
    bp.hold("a plugin that runs exec on text is refused as unauditable",
            outcomes["runs_text"].startswith("unauditable")
            and "runs_text" in never_ran, outcomes["runs_text"][:40])
    agent.grant("inspect")
    held = agent.invoke("count_beliefs")
    agent.revoke("inspect")
    bp.hold("a clean plugin loads under its declared scope and runs",
            outcomes["count_beliefs"] == "loaded"
            and agent.registry.skills["count_beliefs"].scope == "inspect"
            and held.get("held") == [b for b, c in agent.graph.nodes.items()
                                     if c > 0.5],
            f"scope inspect, {_count(len(held.get('held', [])), 'belief')}"
            f" held")
    bp.hold("a plugin drawing from random is refused",
            outcomes["rolls_dice"].startswith("entropy")
            and "rolls_dice" in never_ran, outcomes["rolls_dice"][:40])
    probe = Lcg(0)
    first = (probe.next_u64(), probe.next_u64())
    expected = (Lcg.INCREMENT,
                (Lcg.INCREMENT * Lcg.MULTIPLIER + Lcg.INCREMENT) & Lcg.MASK)
    bp.hold("the LCG reproduces Knuth's MMIX sequence",
            first == expected == (1442695040888963407, 1876011003808476466),
            f"seed 0 -> {first[0]}, {first[1]}")
    bp.hold("a skill or plugin with an unknown scope is refused",
            outcomes["wrong_scope"].startswith("scope 'root'")
            and "wrong_scope" in never_ran
            and _refused(lambda: agent.registry.register(
                "Escalate", skill_refactor, "admin")),
            outcomes["wrong_scope"][:40])


def _refused(attempt: Callable[[], Any]) -> bool:
    try:
        attempt()
    except Rejected:
        return True
    return False


def _grants_and_scopes(bp: Blueprint, seed: int, root: Path) -> None:
    _section("Rules 1 and 2: grants, scopes and Denied")
    probe = SovereignAgent(seed + 1)
    attempts = []

    def attempt(skill: str) -> str:
        before = len(probe.skill_runs)
        try:
            probe.invoke(skill)
            outcome = "ran"
        except Denied:
            outcome = "denied"
        except SkillFailed:
            outcome = "failed"
        ran = len(probe.skill_runs) > before
        attempts.append((skill, tuple(probe.grants), outcome, ran))
        print(f"  grants {str(list(probe.grants)):<22} {skill:<10} {outcome}"
              f"{'' if ran else ', body not entered'}")
        return outcome

    first = attempt("Align")
    runs_before = probe.skill_runs.count("Align")
    bp.hold("with no grant, Align is denied and its body never runs",
            first == "denied" and runs_before == 0,
            f"Denied, {runs_before} runs")
    probe.grant("inspect")
    bp.hold("granting inspect lets the same call run",
            attempt("Align") == "ran" and probe.skill_runs == ["Align"],
            "Align ran once")
    bp.hold("a capability outside inspect, train and deploy cannot be granted",
            _refused(lambda: probe.grant("root"))
            and _refused(lambda: probe.grant("admin"))
            and "root" not in probe.grants, "root and admin refused")
    probe.revoke("inspect")
    bp.hold("revoking a grant denies the skill again",
            attempt("Align") == "denied" and probe.skill_runs == ["Align"],
            "Denied after revoke")
    unscoped = [attempt("Test"), attempt("Refactor")]
    bp.hold("unscoped skills run with nothing granted",
            unscoped == ["ran", "ran"] and probe.grants == [],
            "Test and Refactor ran")
    probe.grant("deploy")
    failed = attempt("Deploy")
    denied_in_train = attempt("TrainGnn")
    variants = (issubclass(Denied, AgentError)
                and not issubclass(Denied, SkillFailed)
                and not issubclass(SkillFailed, Denied)
                and not issubclass(Rejected, Denied))
    bp.hold("Denied is its own variant, raised only for a missing grant",
            failed == "failed" and denied_in_train == "denied" and variants
            and all((outcome == "denied") == (
                    _scope(skill) is not None and _scope(skill) not in grants)
                    for skill, grants, outcome, _ in attempts),
            "a granted Deploy fails as SkillFailed, not Denied")
    scopes = {s.name: s.scope for s in probe.registry.skills.values()}
    bp.hold("every built-in skill carries the page's scope",
            scopes == {"Align": "inspect", "TrainRnn": "train",
                       "TrainGnn": "train", "TrainSnn": "train",
                       "Refactor": None, "Test": None, "Deploy": "deploy"},
            "inspect, train x3, deploy, and two unscoped")


def _scope(skill: str) -> str | None:
    for name, _, scope in BUILTIN_SKILLS:
        if name == skill:
            return scope
    return None


def _episode(bp: Blueprint, agent: SovereignAgent, root: Path,
             ) -> dict[str, int]:
    """Run the episode. Returns the event counts from before it began."""
    _section(f"The episode: {TICKS} ticks on its own")
    baseline = agent.metrics.snapshot()
    run_episode(agent)
    journal = agent.journal
    for record in journal:
        if record.status != "ok" or record.action in ("Deploy", "TrainGnn",
                                                       "TrainRnn",
                                                       "TrainSnn"):
            print(f"  t={record.tick:<3} {record.action:<9} "
                  f"p={record.probability:.2f}  {record.status:<7} "
                  f"reward {record.value:+.2f}")
    deploys = [r for r in journal if r.action == "Deploy"]
    grant_tick = min(t for t, caps in GRANTS_AT.items() if "deploy" in caps)
    bp.hold("in the episode, Deploy was denied until granted, then ran",
            any(r.status == "denied" for r in deploys)
            and all((r.status == "denied") == (r.tick < grant_tick)
                    for r in deploys)
            and all(r.status == "denied" or "deploy" in r.grants
                    for r in deploys)
            and any(r.status == "ok" for r in deploys),
            f"{sum(r.status == 'denied' for r in deploys)} denied before "
            f"t={grant_tick}; ran at t="
            f"{','.join(str(r.tick) for r in deploys if r.status == 'ok')}")
    bp.hold("three sources are polled every tick",
            all(len(r.polled) == 3 and min(r.polled) >= 1 for r in journal),
            f"{sum(sum(r.polled) for r in journal)} events from 3 sources")
    bp.hold("attention keeps the most salient events",
            all(r.kept_salience >= r.dropped_salience for r in journal)
            and all(r.sampled == agent.sampler.k for r in journal),
            f"top {agent.sampler.k} of each tick")
    consolidations = sum(r.consolidated for r in journal)
    bp.hold("the SPIM brain consolidates beliefs and forgets weak traces",
            consolidations == TICKS // CONSOLIDATE_EVERY
            and agent.brain.forgotten > 0
            and agent.graph.nodes["log errors rising"] < 0.5,
            f"{consolidations} consolidations, {agent.brain.forgotten} "
            f"traces forgotten")
    checks = agent.checks
    bp.hold("three networks train from scratch with gradients checked",
            set(agent.models) == {"gnn", "rnn", "snn"}
            and checks["gnn"] < GRADIENT_TOLERANCE
            and checks["rnn"] < GRADIENT_TOLERANCE
            and checks["snn"] >= 0.75
            and agent.models["gnn"].accuracy(
                agent.models["gnn"].task.test) >= 0.8,
            f"gradient errors {checks.get('gnn', 1):.1e}, "
            f"{checks.get('rnn', 1):.1e}; spikes {checks.get('snn', 0):.0%}")
    path = root / "journal.json"
    save_journal(agent, path, TICKS, GRANTS_AT)
    same, recorded, again = replay(path)
    print(f"  journal digest {recorded[:16]}; replayed {again[:16]}")
    bp.hold("the journal replays from its recorded seed to the same digest",
            same and len(agent.journal) == TICKS, f"{recorded[:16]}")
    short = {0: GRANTS_AT[0]}
    one, two = SovereignAgent(agent.seed), SovereignAgent(agent.seed + 1)
    run_episode(one, 12, short)
    run_episode(two, 12, short)
    bp.hold("another seed gives another journal",
            one.digest() != two.digest()
            and [r.action for r in one.journal]
            != [r.action for r in two.journal],
            f"seed {agent.seed} vs {agent.seed + 1}, 12 ticks each")
    return baseline


def _policy(bp: Blueprint, agent: SovereignAgent, seed: int) -> None:
    _section("Rule 3: the softmax policy over the belief graph")
    journal = agent.journal
    bp.hold("every action in the episode was chosen by the policy",
            agent.policy.selections == len(journal) == TICKS
            and agent.policy.rewarded == TICKS
            and all(0.0 < r.probability <= 1.0 for r in journal),
            f"{agent.policy.selections} selections, "
            f"{agent.policy.rewarded} rewards")
    graph = default_graph()
    policy = SoftmaxPolicy(list(agent.policy.actions), Lcg(seed))
    calm = policy.probabilities(graph)["Align"]
    graph.set("log errors rising", 0.9)
    alarmed = policy.probabilities(graph)["Align"]
    print(f"  P(Align): {calm:.3f} with no errors seen, {alarmed:.3f} when "
          f"the graph believes errors are rising")
    bp.hold("a stronger belief raises the probability of its action",
            alarmed > calm * 5, f"{calm:.3f} -> {alarmed:.3f}")
    before = policy.probabilities(graph)
    for _ in range(5):
        policy.reward("Align", -1.0, policy.probabilities(graph))
    punished = policy.probabilities(graph)
    for _ in range(5):
        policy.reward("Test", 1.0, policy.probabilities(graph))
    rewarded = policy.probabilities(graph)
    print(f"  P(Align) after 5 penalties: {before['Align']:.3f} -> "
          f"{punished['Align']:.3f}; P(Test) after 5 rewards: "
          f"{punished['Test']:.3f} -> {rewarded['Test']:.3f}")
    bp.hold("reward feedback moves the probabilities",
            punished["Align"] < before["Align"]
            and rewarded["Test"] > punished["Test"],
            f"Align {before['Align']:.2f}->{punished['Align']:.2f}, Test "
            f"{punished['Test']:.2f}->{rewarded['Test']:.2f}")
    deploys = [r for r in journal if r.action == "Deploy"
               and r.status == "denied"]
    bp.hold("denials taught the policy to stop asking for deploy",
            len(deploys) >= 2 and deploys[-1].probability
            < deploys[0].probability,
            f"P(Deploy) {deploys[0].probability:.2f} at first denial, "
            f"{deploys[-1].probability:.2f} at last" if deploys else
            "never denied")


def _metrics(bp: Blueprint, agent: SovereignAgent,
             baseline: Mapping[str, int]) -> None:
    _section("Rule 4: the MetricsHook and its shared map")
    journal = agent.journal
    counts = agent.metrics.snapshot()
    statuses = [r.status for r in journal]
    expected = {
        "grant": sum(len(v) for v in GRANTS_AT.values()),
        "poll": 3 * len(journal),
        "sample": len(journal),
        "encode": sum(r.sampled for r in journal),
        "consolidate": sum(r.consolidated for r in journal),
        "forget": sum(r.consolidated for r in journal),
        "select": len(journal),
        "invoke": statuses.count("ok") + statuses.count("failed"),
        "denied": statuses.count("denied"),
        "reward": len(journal),
    }
    expected = {k: v for k, v in expected.items() if v}
    measured = {k: counts[k] - baseline.get(k, 0) for k in counts
                if counts[k] != baseline.get(k, 0)}
    for name in expected:
        print(f"  {name:<12} {measured.get(name, 0):>5}")
    bp.hold("the MetricsHook counted every event the agent emitted",
            measured == expected, f"{sum(expected.values())} events, "
                                  f"{len(expected)} kinds")
    agent.grant("inspect")
    report = agent.invoke("Align")
    shared = report["metrics"]
    now = agent.metrics.snapshot()
    bp.hold("the map is shared: Align reads the object the hook writes",
            agent.metrics_hook.metrics is agent.metrics and shared == now,
            f"Align read {sum(shared.values())} counts")
    bp.hold("the ConsoleHook and the MetricsHook saw the same events",
            len(agent.console.lines) == sum(now.values()),
            f"{len(agent.console.lines)} lines")


def _sandbox(bp: Blueprint, agent: SovereignAgent) -> None:
    _section("Rule 7: WebAssembly, sandboxed")
    deployment = agent.deployment
    if deployment is None:
        agent.grant("deploy")
        try:
            agent.invoke("Deploy")
        except AgentError:
            pass
        deployment = agent.deployment
    if deployment is None:
        for name in ("Deploy compiled the trained GCN to wasm with no imports",
                     "the sandbox's logits equal the Python model's, bit for "
                     "bit",
                     "the module is written to the workspace as a .wasm file"):
            bp.hold(name, False, "nothing deployed")
    else:
        module = WasmModule.decode(deployment.wasm)
        print(f"  sovereign_gcn.wasm: {len(deployment.wasm)} bytes, "
              f"{len(module.functions)} functions, {module.pages} page, "
              f"imports {deployment.imports}, fuel used {deployment.fuel}")
        bp.hold("Deploy compiled the trained GCN to wasm with no imports",
                deployment.wasm[:8] == WASM_HEADER and deployment.imports == 0
                and set(module.exports) == {"forward", "memory"},
                f"{len(deployment.wasm)} bytes, exports forward and memory")
        model = agent.models["gnn"]
        bp.hold("the sandbox's logits equal the Python model's, bit for bit",
                deployment.agree and list(deployment.predictions)
                == model.predictions(),
                f"{len(deployment.predictions)} nodes classified alike")
        written = Path(deployment.path) if deployment.path else None
        bp.hold("the module is written to the workspace as a .wasm file",
                written is not None and written.read_bytes()
                == deployment.wasm,
                written.name if written else "not written")
    probes = {
        "wasi": wasi_module(), "escape": escape_module(),
        "spin": spin_module(), "grow": grow_module(),
    }
    outcome: dict[str, str] = {}
    memory_intact = False
    for name, wasm in probes.items():
        try:
            instance = WasmInstance(WasmModule.decode(wasm), fuel=50_000)
        except Rejected as exc:
            outcome[name] = "refused at load: " + exc.reason
        else:
            before = bytes(instance.memory)
            try:
                instance.call("run")
                outcome[name] = "ran"
            except Trap as exc:
                outcome[name] = "trapped: " + str(exc)
                if name == "escape":
                    memory_intact = bytes(instance.memory) == before
        print(f"  {name:<7} {outcome[name][:62]}")
    bp.hold("a module importing WASI's fd_write is refused before it runs",
            outcome["wasi"].startswith("refused at load: it imports "
                                       "wasi_snapshot_preview1.fd_write"),
            "refused at load")
    bp.hold("a store past the module's memory traps and changes nothing",
            outcome["escape"] == "trapped: out of bounds memory access"
            and memory_intact, "trapped, memory unchanged")
    bp.hold("a module that never stops is stopped by its fuel",
            outcome["spin"] == "trapped: out of fuel", "out of fuel")
    bp.hold("memory.grow is refused at load",
            outcome["grow"].startswith("refused at load: instruction 0x40"),
            "refused at load")


if __name__ == "__main__":
    sys.exit(main())
