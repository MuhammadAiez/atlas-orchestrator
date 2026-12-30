"""Nexus Play Entertainment Graph: one app, chained through an activity graph.

The catalogue page describes an entertainment app in which puzzles,
mini-games, virtual rooms and live agents are chained end to end through a
shared Node/Edge activity graph. Four agents keep it: an Orchestrator that
walks the graph and validates what clients report, an Agent Runtime that
hosts developers' agents as fuel-metered WebAssembly, the OpenClaw agents
themselves, which watch a room and unlock new puzzles, and an ML Service
that reweights the graph every night from the event log.

All eight of the page's governance rules are enforced here, by code the run
enters. Players are clients over loopback HTTP, with JWTs, signed results and
room tokens. Agents are real WebAssembly modules, written byte by byte and
run in ``atlas.wasm``. The tests run them in Node.js's engine too.

What the page names and this module substitutes:

* ``atlas.wasm`` for Wasmtime/WASI. Agents are WebAssembly modules that
  import only ``nexus.*`` host functions, one set per declared scope. No
  WASI is offered.
* ``EdgeGateway``, a ``ThreadingHTTPServer`` on loopback, for the Rust
  Tokio/Axum realtime gateway, the NestJS core API and the edge. HS256 JWTs
  are verified with ``hmac``; there is no JWT library.
* HMAC-SHA256 for signatures. The standard library has no public-key
  signatures, so results are signed with a key issued to each session, and
  modules with a key issued to clients, where a production gateway would
  use Ed25519.
* ``EventLog``, a hash-chained SQLite table, for ClickHouse, and
  ``EventBus`` for the NATS/Kafka event bus.
* ``MlService``, a Beta-smoothed completion rate per edge, for the FastAPI
  and PyTorch ranking model. It is retrained from the event log alone.
* ``Ledger``, a hash-chained double-entry table in the same database, for
  the on-chain or ledger record of purchases.
* ``CarbonStandIn``, a loopback server answering electricityMap's
  ``/v3/carbon-intensity/latest`` with its response shape, for the
  electricityMap API. Nothing leaves the machine.
* Simulated players for the React Native and SvelteKit clients.

Five definitions are this module's, not the page's:

* **Cannot spin idle VMs** means an agent has no thread, process or start
  function of its own. It runs only inside one event delivery, on that
  delivery's fuel, and nothing of it runs between events. A delivery that
  traps changes nothing: its rewards, unlocks and messages are discarded.
* **Least privilege** means a module is offered the host functions of its
  declared scopes and nothing else, and declares no scope it never imports.
  ``unlock_node`` reaches only the nodes its room's reward edges name.
* **Agent-triggered** means a purchase names the agent whose message offered
  the item, and the event log holds that offer, at that price, in that room.
  The developer's 70% is ``price * 70 // 100`` in cents, and the platform
  takes the rest, so the two always sum to the price.
* **The lowest-carbon region** is the region whose zone reports the lowest
  carbon intensity at session start. A zone that cannot be read is not a
  candidate. If none can be read, the session goes to the home region and
  is recorded as scheduled with its carbon unknown.
* **Gating co-branding** means "Nexus Play Certified" appears in an agent's
  room message or listing only as its own sub-mark, while the module it was
  certified as is the module running. Certification runs the module through
  a battery of events and refuses one that traps.

Not built:

* **The clients, the mesh and the infrastructure.** No React Native or
  SvelteKit client, no WebRTC mesh or SFU, no Pulumi or Helm. The Go
  orchestrator, Rust gateway and NestJS API are one Python process.
* **Leverage tokens and on-chain settlement.** The ledger is a table.
* **Trademark registration.** The Certified Agent program is enforced as a
  gate in code; registering the collective mark is a filing with an office.
* **Calls to the real electricityMap API**, which needs a network and a key.

Run it:

    python -m atlas.systems.nexus_play_entertainment_graph --blueprint
    python -m atlas.systems.nexus_play_entertainment_graph
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import random
import re
import shutil
import sqlite3
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping

from .. import wasm
from ..blueprint import Blueprint
from ..budget import Budget
from ..console import RULE, use_utf8_stdout
from ..model import Risk, Step
from ..policy import Policy
from ..runtime import Atlas
from ..wasm import I32, Asm, Trap, WasmInstance, WasmModule

AGENTS = ("Orchestrator", "Agent Runtime", "OpenClaw Agent", "ML Service")
SEED = 919
SCOPES = ("read_graph", "emit_reward", "unlock_node", "send_room_message",
          "trigger_agent")

#: Each scope's host functions, by import name and signature.
HOST_FUNCTIONS: dict[str, dict[str, wasm.Signature]] = {
    "read_graph": {"nexus.node_unlocked": ((I32,), (I32,))},
    "emit_reward": {"nexus.emit_reward": ((I32,), ())},
    "unlock_node": {"nexus.unlock_node": ((I32,), ())},
    "send_room_message": {"nexus.send_room_message": ((I32, I32), ())},
    "trigger_agent": {"nexus.trigger_agent": ((I32, I32), ())},
}
EVENT_FUEL = 20_000
MAX_REWARD = 100
DEVELOPER_PERCENT = 70
MARK = "Nexus Play Certified"
API_AUDIENCE = "nexus-api"
ROOM_AUDIENCE = "nexus-room"
ISSUER = "nexus-play"
DAY = 86_400.0
START = 1_789_776_000.0          # 2026-09-19, the page's date

#: Room event kinds an agent's ``on_event(kind, value)`` receives.
SOLVED, ASK, CHEER = 1, 2, 3


class NexusError(Exception):
    """Base for this system's refusals."""


class Rejected(NexusError):
    """Refused before it could take effect."""

    def __init__(self, subject: str, reason: str):
        self.subject = subject
        self.reason = reason
        super().__init__(f"rejected {subject}: {reason}")


class Unauthorized(NexusError):
    """No valid token."""


class Forbidden(NexusError):
    """A valid token for something else."""


class RateLimited(NexusError):
    def __init__(self, retry_after: float):
        self.retry_after = retry_after
        super().__init__(f"rate limited; retry after {retry_after:.1f}s")


class Clock:
    """Simulated time, shared by tokens, rate limits and the nightly job."""

    def __init__(self, start: float = START):
        self.t = start
        self.lock = threading.Lock()

    def now(self) -> float:
        with self.lock:
            return self.t

    def advance(self, seconds: float) -> None:
        with self.lock:
            self.t += seconds

    def day(self) -> int:
        return int((self.now() - START) // DAY)

    def hour(self) -> int:
        return int(((self.now() - START) % DAY) // 3600)


def _key(seed: int, label: str) -> bytes:
    return hashlib.sha256(f"nexus-play/{seed}/{label}".encode()).digest()


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def sign(key: bytes, payload: bytes) -> str:
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


# ---------------------------------------------------------------------------
# Rule 5: every activity event, through one bus, into an auditable log
# ---------------------------------------------------------------------------

ACTIVITY = (
    "region_selected", "session_started", "node_completed", "edge_advanced",
    "session_ended", "result_refused", "room_token_issued", "room_joined",
    "room_event", "agent_installed", "agent_refused", "agent_reward",
    "node_unlocked", "room_message", "brand_refused", "agent_trap",
    "agent_triggered", "purchase", "purchase_refused", "certified",
    "certification_refused", "model_retrained",
)
GENESIS = "0" * 64


class EventLog:
    """Append-only events in SQLite, each row hashed over the one before.

    The chain is what makes it auditable: ``verify`` recomputes every hash
    and names the first row that does not match.
    """

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY, "
            "at REAL NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL, "
            "prev TEXT NOT NULL, hash TEXT NOT NULL)")
        self.db.commit()

    @staticmethod
    def digest(seq: int, at: float, kind: str, data: str, prev: str) -> str:
        return hashlib.sha256(
            f"{seq}|{at!r}|{kind}|{data}|{prev}".encode()).hexdigest()

    def append(self, at: float, kind: str, data: Mapping[str, Any]) -> int:
        if kind not in ACTIVITY:
            raise Rejected(kind, "not an activity event this log records")
        text = json.dumps(dict(data), sort_keys=True)
        with self.lock:
            row = self.db.execute(
                "SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            seq, prev = (row[0] + 1, row[1]) if row else (1, GENESIS)
            self.db.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)",
                (seq, at, kind, text, prev,
                 self.digest(seq, at, kind, text, prev)))
            self.db.commit()
        return seq

    def rows(self, kind: str | None = None) -> list[dict[str, Any]]:
        with self.lock:
            found = self.db.execute(
                "SELECT seq, at, kind, data FROM events ORDER BY seq"
            ).fetchall()
        return [{**json.loads(d), "seq": s, "at": a, "kind": k}
                for s, a, k, d in found if kind is None or k == kind]

    def verify(self) -> int | None:
        """The first sequence number whose hash is wrong, or None."""
        with self.lock:
            found = self.db.execute(
                "SELECT seq, at, kind, data, prev, hash FROM events "
                "ORDER BY seq").fetchall()
        prev = GENESIS
        for expected, (seq, at, kind, data, before, digest) in enumerate(
                found, 1):
            if (seq != expected or before != prev
                    or digest != self.digest(seq, at, kind, data, before)):
                return seq
            prev = digest
        return None

    def close(self) -> None:
        with self.lock:
            self.db.close()


class EventBus:
    """The one route for activity: every event is logged, then delivered."""

    def __init__(self, log: EventLog, clock: Clock):
        self.log = log
        self.clock = clock
        self.subscribers: list[Callable[[dict[str, Any]], None]] = []

    def subscribe(self, fn: Callable[[dict[str, Any]], None]) -> None:
        self.subscribers.append(fn)

    def publish(self, kind: str, **data: Any) -> int:
        seq = self.log.append(self.clock.now(), kind, data)
        event = {**data, "seq": seq, "kind": kind}
        for fn in self.subscribers:
            fn(event)
        return seq


# ---------------------------------------------------------------------------
# The activity graph
# ---------------------------------------------------------------------------

@dataclass
class Node:
    id: int
    kind: str
    title: str
    locked: bool = False


@dataclass
class Edge:
    src: int
    dst: int
    weight: float
    kind: str = "next"


class ActivityGraph:
    """Nodes are activities; ``next`` edges chain them, ``reward`` edges say
    which locked nodes a room's agents may open."""

    def __init__(self) -> None:
        self.nodes: dict[int, Node] = {}
        self.edges: list[Edge] = []
        self.lock = threading.Lock()

    def add(self, node: Node) -> None:
        self.nodes[node.id] = node

    def link(self, src: int, dst: int, weight: float = 1.0,
             kind: str = "next") -> None:
        self.edges.append(Edge(src, dst, weight, kind))

    def next_edges(self, node: int) -> list[Edge]:
        return [e for e in self.edges if e.src == node and e.kind == "next"
                and not self.nodes[e.dst].locked]

    def reward_targets(self, node: int) -> set[int]:
        return {e.dst for e in self.edges
                if e.src == node and e.kind == "reward"}

    def choose(self, node: int, u: float) -> Node | None:
        """A weighted pick among the unlocked next activities."""
        with self.lock:
            options = sorted(self.next_edges(node), key=lambda e: e.dst)
            total = sum(e.weight for e in options)
            if not options or total <= 0:
                return None
            point = u * total
            for edge in options:
                point -= edge.weight
                if point < 0:
                    return self.nodes[edge.dst]
            return self.nodes[options[-1].dst]

    def weights(self) -> dict[tuple[int, int], float]:
        return {(e.src, e.dst): e.weight for e in self.edges
                if e.kind == "next"}


LANTERN, GEARS, TILES, SIGNAL_ROOM, VAULT, ECHO, FINALE = range(1, 8)


def default_graph() -> ActivityGraph:
    graph = ActivityGraph()
    for node in (Node(LANTERN, "puzzle", "Lantern puzzle"),
                 Node(GEARS, "puzzle", "Gear puzzle"),
                 Node(TILES, "minigame", "Tile slide"),
                 Node(SIGNAL_ROOM, "room", "Signal room"),
                 Node(VAULT, "puzzle", "Vault puzzle", locked=True),
                 Node(ECHO, "minigame", "Echo chase"),
                 Node(FINALE, "puzzle", "Finale")):
        graph.add(node)
    for src, dst in ((LANTERN, GEARS), (LANTERN, TILES),
                     (GEARS, SIGNAL_ROOM), (TILES, SIGNAL_ROOM),
                     (SIGNAL_ROOM, VAULT), (SIGNAL_ROOM, ECHO),
                     (VAULT, FINALE), (ECHO, FINALE)):
        graph.link(src, dst, 1.0)
    graph.link(SIGNAL_ROOM, VAULT, kind="reward")
    return graph


# ---------------------------------------------------------------------------
# Rule 4: JWTs, rate limits and room tokens
# ---------------------------------------------------------------------------

def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def jwt_encode(claims: Mapping[str, Any], key: bytes,
               header: Mapping[str, Any] | None = None) -> str:
    head = _b64(canonical(header or {"alg": "HS256", "typ": "JWT"}))
    body = _b64(canonical(dict(claims)))
    mac = hmac.new(key, f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{_b64(mac)}"


def jwt_decode(token: str, key: bytes, *, audience: str, now: float,
               ) -> dict[str, Any]:
    """Verify an HS256 JWT and return its claims, or raise Unauthorized.

    Only HS256 is accepted, so a token whose header says ``none`` or any
    other algorithm is refused before its signature is looked at.
    """
    parts = token.split(".")
    if len(parts) != 3:
        raise Unauthorized("not a JWT")
    try:
        header = json.loads(_unb64(parts[0]))
        claims = json.loads(_unb64(parts[1]))
        mac = _unb64(parts[2])
    except (ValueError, UnicodeDecodeError) as exc:
        raise Unauthorized("a JWT part does not decode") from exc
    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise Unauthorized(f"algorithm {header.get('alg')!r} is not HS256"
                           if isinstance(header, dict) else "bad header")
    expected = hmac.new(key, f"{parts[0]}.{parts[1]}".encode(),
                        hashlib.sha256).digest()
    if not hmac.compare_digest(mac, expected):
        raise Unauthorized("the signature does not verify")
    if not isinstance(claims, dict):
        raise Unauthorized("claims are not an object")
    if claims.get("iss") != ISSUER:
        raise Unauthorized("issued by someone else")
    if claims.get("aud") != audience:
        raise Unauthorized(f"for audience {claims.get('aud')!r}")
    if not isinstance(claims.get("exp"), (int, float)) or claims["exp"] <= now:
        raise Unauthorized("expired")
    if not isinstance(claims.get("sub"), str):
        raise Unauthorized("no subject")
    return claims


class TokenBucket:
    """Per-subject rate limit: ``burst`` requests at once, refilled at
    ``rate`` a second."""

    def __init__(self, clock: Clock, rate: float = 2.0, burst: int = 8):
        self.clock = clock
        self.rate = rate
        self.burst = burst
        self.buckets: dict[str, tuple[float, float]] = {}
        self.lock = threading.Lock()

    def take(self, subject: str) -> None:
        now = self.clock.now()
        with self.lock:
            tokens, then = self.buckets.get(subject, (float(self.burst), now))
            tokens = min(float(self.burst), tokens + (now - then) * self.rate)
            if tokens < 1.0:
                self.buckets[subject] = (tokens, now)
                raise RateLimited((1.0 - tokens) / self.rate)
            self.buckets[subject] = (tokens - 1.0, now)


class RealtimeGateway:
    """Issues room tokens, and admits to a room only on one."""

    def __init__(self, key: bytes, clock: Clock, bus: EventBus,
                 ttl: float = 600.0):
        self.key = key
        self.clock = clock
        self.bus = bus
        self.ttl = ttl
        self.members: dict[int, set[str]] = {}

    def issue_room_token(self, subject: str, session: str, room: int) -> str:
        token = jwt_encode({"iss": ISSUER, "aud": ROOM_AUDIENCE,
                            "sub": subject, "session": session, "room": room,
                            "exp": self.clock.now() + self.ttl}, self.key)
        self.bus.publish("room_token_issued", subject=subject, room=room,
                         session=session)
        return token

    def admit(self, room: int, token: str) -> dict[str, Any]:
        claims = jwt_decode(token, self.key, audience=ROOM_AUDIENCE,
                            now=self.clock.now())
        if claims.get("room") != room:
            raise Forbidden(f"the token is for room {claims.get('room')}")
        return claims

    def join(self, room: int, token: str) -> dict[str, Any]:
        claims = self.admit(room, token)
        self.members.setdefault(room, set()).add(claims["sub"])
        self.bus.publish("room_joined", subject=claims["sub"], room=room)
        return claims


# ---------------------------------------------------------------------------
# Rules 1 and 2: agents as fuel-metered WebAssembly, behind scopes
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Manifest:
    """What a developer declares for an AgentNode."""

    name: str
    developer: str
    scopes: tuple[str, ...]
    room: int


def offered_for(scopes: tuple[str, ...]) -> dict[str, wasm.Signature]:
    offered: dict[str, wasm.Signature] = {}
    for scope in scopes:
        offered.update(HOST_FUNCTIONS[scope])
    return offered


def sign_wasm(key: bytes, module: bytes) -> str:
    return sign(key, b"nexus-wasm\0" + module)


def verify_wasm(key: bytes, module: bytes, signature: str) -> bool:
    return hmac.compare_digest(sign_wasm(key, module), signature)


@dataclass
class HostedAgent:
    manifest: Manifest
    module: bytes
    sha256: str
    signature: str
    instance: WasmInstance | None = None
    effects: list[tuple[str, Any]] = field(default_factory=list)
    deliveries: int = 0
    traps: int = 0
    fuel_used: list[int] = field(default_factory=list)


class AgentRuntime:
    """Hosts developers' agents: installs them under their scopes, and runs
    each only inside an event delivery, on that delivery's fuel."""

    def __init__(self, graph: ActivityGraph, bus: EventBus, key: bytes,
                 brand: CertificationBoard | None = None,
                 fuel: int = EVENT_FUEL):
        self.graph = graph
        self.bus = bus
        self.key = key
        self.brand = brand
        self.fuel = fuel
        self.rooms: dict[int, list[HostedAgent]] = {}

    def install(self, manifest: Manifest, module: bytes) -> HostedAgent:
        """Decode a module under its declared scopes, or refuse it."""
        try:
            unknown = [s for s in manifest.scopes if s not in SCOPES]
            if unknown:
                raise Rejected(manifest.name, (
                    f"scope {unknown[0]!r} is not one of {', '.join(SCOPES)}"))
            if self.graph.nodes.get(manifest.room, Node(0, "", "")).kind \
                    != "room":
                raise Rejected(manifest.name, "an agent is hosted in a room")
            try:
                decoded = WasmModule.decode(module,
                                            offered_for(manifest.scopes))
            except wasm.Refused as exc:
                raise Rejected(manifest.name, exc.reason) from exc
            used = {scope for scope in manifest.scopes
                    if any(name in HOST_FUNCTIONS[scope]
                           for name, _ in decoded.imports)}
            idle = [s for s in manifest.scopes if s not in used]
            if idle:
                raise Rejected(manifest.name, (
                    f"least privilege: it declares {idle[0]} and never "
                    f"imports it"))
            if decoded.exports.get("on_event", (None,))[0] != 0x00:
                raise Rejected(manifest.name, "it exports no on_event")
        except Rejected as exc:
            self.bus.publish("agent_refused", agent=manifest.name,
                             reason=exc.reason)
            raise
        agent = HostedAgent(manifest, module,
                            hashlib.sha256(module).hexdigest(),
                            sign_wasm(self.key, module))
        agent.instance = WasmInstance(decoded, fuel=0,
                                      host=self._host(agent))
        self.rooms.setdefault(manifest.room, []).append(agent)
        self.bus.publish("agent_installed", agent=manifest.name,
                         room=manifest.room, scopes=list(manifest.scopes),
                         sha256=agent.sha256)
        return agent

    def _host(self, agent: HostedAgent) -> dict[str, Callable[..., list]]:
        """The host functions, bound to one agent. Each records an effect;
        nothing takes effect until the delivery finishes."""
        room = agent.manifest.room

        def node_unlocked(node: int) -> list[int]:
            found = self.graph.nodes.get(node)
            return [0 if found is None or found.locked else 1]

        def emit_reward(points: int) -> list[int]:
            if not 0 < points <= MAX_REWARD:
                raise Trap(f"emit_reward: {points} is outside 1..{MAX_REWARD}")
            agent.effects.append(("reward", points))
            return []

        def unlock_node(node: int) -> list[int]:
            if node not in self.graph.reward_targets(room):
                raise Trap(f"unlock_node: node {node} is not on room {room}'s "
                           f"reward edges")
            agent.effects.append(("unlock", node))
            return []

        def send_room_message(pointer: int, length: int) -> list[int]:
            assert agent.instance is not None
            memory = agent.instance.memory
            if pointer < 0 or length < 0 or pointer + length > len(memory):
                raise Trap("send_room_message: outside the module's memory")
            text = bytes(memory[pointer:pointer + length]).decode(
                "utf-8", "replace")
            agent.effects.append(("message", text))
            return []

        def trigger_agent(index: int, kind: int) -> list[int]:
            agent.effects.append(("trigger", (index, kind)))
            return []

        return {"nexus.node_unlocked": node_unlocked,
                "nexus.emit_reward": emit_reward,
                "nexus.unlock_node": unlock_node,
                "nexus.send_room_message": send_room_message,
                "nexus.trigger_agent": trigger_agent}

    def deliver(self, room: int, kind: int, value: int, subject: str = "",
                depth: int = 0) -> list[dict[str, Any]]:
        """One room event, to each agent in the room in turn.

        Each agent gets a fresh budget of fuel for this delivery and no
        more. If it traps, everything it asked for is discarded.
        """
        self.bus.publish("room_event", room=room, event=kind, value=value,
                         subject=subject, depth=depth)
        outcomes = []
        agents = self.rooms.get(room, [])
        for agent in list(agents):
            outcomes.append(self._run_one(agent, kind, value, depth))
        return outcomes

    def _run_one(self, agent: HostedAgent, kind: int, value: int,
                 depth: int) -> dict[str, Any]:
        instance = agent.instance
        assert instance is not None
        name = agent.manifest.name
        agent.effects = []
        start = instance.burned
        instance.fuel = start + self.fuel
        agent.deliveries += 1
        try:
            instance.call("on_event", kind, value)
        except Trap as exc:
            agent.traps += 1
            agent.fuel_used.append(instance.burned - start)
            discarded = len(agent.effects)
            agent.effects = []
            self.bus.publish("agent_trap", agent=name, reason=str(exc),
                             discarded=discarded)
            return {"agent": name, "status": "trapped", "reason": str(exc),
                    "discarded": discarded}
        agent.fuel_used.append(instance.burned - start)
        applied = []
        effects, agent.effects = agent.effects, []
        for effect, detail in effects:
            applied.append(self._apply(agent, effect, detail, depth))
        return {"agent": name, "status": "ok", "effects": applied,
                "fuel": instance.burned - start}

    def _apply(self, agent: HostedAgent, effect: str, detail: Any,
               depth: int) -> dict[str, Any]:
        name, room = agent.manifest.name, agent.manifest.room
        if effect == "reward":
            self.bus.publish("agent_reward", agent=name, room=room,
                             points=detail)
        elif effect == "unlock":
            with self.graph.lock:
                self.graph.nodes[detail].locked = False
            self.bus.publish("node_unlocked", agent=name, node=detail,
                             room=room)
        elif effect == "message":
            if self.brand is not None:
                try:
                    self.brand.check_branding(name, agent.sha256, detail)
                except Rejected as exc:
                    self.bus.publish("brand_refused", agent=name, room=room,
                                     text=detail, reason=exc.reason)
                    return {"effect": effect, "refused": exc.reason}
            offer = _OFFER.match(detail)
            self.bus.publish("room_message", agent=name, room=room,
                             text=detail,
                             offer=({"item": offer.group(1),
                                     "price_cents": int(offer.group(2))}
                                    if offer else None))
        elif effect == "trigger":
            index, kind = detail
            peers = self.rooms.get(room, [])
            if depth >= 1 or not 0 <= index < len(peers) \
                    or peers[index] is agent:
                self.bus.publish("agent_triggered", agent=name, target=index,
                                 delivered=False)
                return {"effect": effect, "delivered": False}
            self.bus.publish("agent_triggered", agent=name, target=index,
                             delivered=True)
            return {"effect": effect, "delivered": True,
                    "outcome": self._run_one(peers[index], kind, 0,
                                             depth + 1)}
        return {"effect": effect, "detail": detail}


_OFFER = re.compile(r"^offer ([a-z][a-z0-9-]*) ([0-9]{1,6})$")


# ---------------------------------------------------------------------------
# Rule 8: the Certified Agent mark
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Certificate:
    agent: str
    developer: str
    sha256: str
    mark: str


class CertificationBoard:
    """Grants the 'Nexus Play Certified: <AgentName>' sub-mark, and refuses
    the mark to anyone who does not hold it for the module running."""

    BATTERY = ((SOLVED, 1), (SOLVED, 2), (SOLVED, 3), (ASK, 0), (CHEER, 0),
               (9, 9), (0, 0), (SOLVED, -1))

    def __init__(self, bus: EventBus, runtime_key: bytes):
        self.bus = bus
        self.runtime_key = runtime_key
        self.certificates: dict[str, Certificate] = {}

    def certify(self, manifest: Manifest, module: bytes,
                signature: str) -> Certificate:
        """Run the module through the battery in a scratch room. A module
        that does not verify, refuses to install or traps is refused."""
        try:
            if not verify_wasm(self.runtime_key, module, signature):
                raise Rejected(manifest.name, "the module's signature does "
                                              "not verify")
            scratch_log = EventLog(Path(":memory:"))
            try:
                scratch = AgentRuntime(default_graph(),
                                       EventBus(scratch_log, Clock()),
                                       self.runtime_key)
                scratch.install(manifest, module)
                for kind, value in self.BATTERY:
                    for outcome in scratch.deliver(manifest.room, kind, value):
                        if outcome["status"] != "ok":
                            raise Rejected(manifest.name, (
                                f"it trapped on event ({kind}, {value}): "
                                f"{outcome['reason']}"))
            finally:
                scratch_log.close()
        except Rejected as exc:
            self.bus.publish("certification_refused", agent=manifest.name,
                             reason=exc.reason)
            raise
        certificate = Certificate(manifest.name, manifest.developer,
                                  hashlib.sha256(module).hexdigest(),
                                  f"{MARK}: {manifest.name}")
        self.certificates[manifest.name] = certificate
        self.bus.publish("certified", agent=manifest.name,
                         developer=manifest.developer, mark=certificate.mark)
        return certificate

    def check_branding(self, agent: str, sha256: str, text: str) -> None:
        """Every use of the mark in ``text`` must be ``agent``'s own
        sub-mark, held for the module with this hash."""
        uses = [m.start() for m in re.finditer(re.escape(MARK), text,
                                               re.IGNORECASE)]
        if not uses:
            return
        certificate = self.certificates.get(agent)
        if certificate is None:
            raise Rejected(agent, f"uses '{MARK}' and holds no certificate")
        if certificate.sha256 != sha256:
            raise Rejected(agent, "its certificate is for another module")
        for at in uses:
            if not text.startswith(certificate.mark, at) or (
                    text[at + len(certificate.mark):at + len(
                        certificate.mark) + 1].isalnum()):
                raise Rejected(agent, (
                    f"the mark is used other than as "
                    f"'{certificate.mark}'"))

    def listing(self, agent: str, sha256: str, title: str) -> str:
        self.check_branding(agent, sha256, title)
        return title


# ---------------------------------------------------------------------------
# Rule 6: purchases, split 70/30, in a ledger
# ---------------------------------------------------------------------------

def split(price_cents: int) -> tuple[int, int]:
    developer = price_cents * DEVELOPER_PERCENT // 100
    return developer, price_cents - developer


class Ledger:
    """Double-entry, hash-chained, in the event log's database."""

    def __init__(self, log: EventLog):
        self.log = log
        log.db.execute(
            "CREATE TABLE IF NOT EXISTS ledger (seq INTEGER PRIMARY KEY, "
            "txn TEXT NOT NULL, account TEXT NOT NULL, amount INTEGER NOT "
            "NULL, prev TEXT NOT NULL, hash TEXT NOT NULL)")
        log.db.commit()

    def _post(self, txn: str, account: str, amount: int) -> None:
        row = self.log.db.execute(
            "SELECT seq, hash FROM ledger ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        seq, prev = (row[0] + 1, row[1]) if row else (1, GENESIS)
        digest = hashlib.sha256(
            f"{seq}|{txn}|{account}|{amount}|{prev}".encode()).hexdigest()
        self.log.db.execute("INSERT INTO ledger VALUES (?, ?, ?, ?, ?, ?)",
                            (seq, txn, account, amount, prev, digest))

    def record_purchase(self, txn: str, player: str, developer: str,
                        price_cents: int) -> tuple[int, int]:
        to_developer, to_platform = split(price_cents)
        with self.log.lock:
            self._post(txn, f"player:{player}", -price_cents)
            self._post(txn, f"developer:{developer}", to_developer)
            self._post(txn, "platform:nexus-play", to_platform)
            self.log.db.commit()
        return to_developer, to_platform

    def balances(self) -> dict[str, int]:
        with self.log.lock:
            rows = self.log.db.execute(
                "SELECT account, SUM(amount) FROM ledger GROUP BY account"
            ).fetchall()
        return dict(rows)

    def verify(self) -> int | None:
        """The first row whose hash, or whose transaction, does not hold."""
        with self.log.lock:
            rows = self.log.db.execute(
                "SELECT seq, txn, account, amount, prev, hash FROM ledger "
                "ORDER BY seq").fetchall()
        prev = GENESIS
        totals: dict[str, int] = {}
        first: dict[str, int] = {}
        for seq, txn, account, amount, before, digest in rows:
            if before != prev or digest != hashlib.sha256(
                    f"{seq}|{txn}|{account}|{amount}|{before}".encode()
            ).hexdigest():
                return seq
            prev = digest
            totals[txn] = totals.get(txn, 0) + amount
            first.setdefault(txn, seq)
        for txn, total in totals.items():
            if total != 0:
                return first[txn]
        return None


# ---------------------------------------------------------------------------
# Rule 7: the lowest-carbon region, from electricityMap's API shape
# ---------------------------------------------------------------------------

class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, owner: Any, handler: type) -> None:
        self.owner = owner
        super().__init__(("127.0.0.1", 0), handler)


class _Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, payload: Any,
              headers: Mapping[str, str] | None = None) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> Any:
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}")

    def log_message(self, *args: Any) -> None:
        pass


class _Serving:
    def __init__(self, owner: Any, handler: type) -> None:
        self.httpd = _Server(owner, handler)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.01},
                                       daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


class _CarbonHandler(_Handler):
    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        owner: CarbonStandIn = self.server.owner  # type: ignore[attr-defined]
        url = urllib.parse.urlsplit(self.path)
        if url.path != "/v3/carbon-intensity/latest":
            self._send(404, {"error": "not found"})
            return
        if self.headers.get("auth-token") != owner.token:
            self._send(401, {"error": "invalid auth-token"})
            return
        zone = urllib.parse.parse_qs(url.query).get("zone", [""])[0]
        owner.requests.append(zone)
        reading = owner.reading(zone)
        if reading is None:
            self._send(404, {"error": f"zone {zone} not found"})
            return
        if reading == "garbled":
            self._send(200, {"zone": zone, "carbonIntensity": "n/a"})
            return
        self._send(200, {"zone": zone, "carbonIntensity": reading,
                         "datetime": "2026-09-19T00:00:00.000Z",
                         "emissionFactorType": "lifecycle",
                         "isEstimated": True})


class CarbonStandIn(_Serving):
    """electricityMap's latest-intensity endpoint, on loopback, from a
    table of hourly intensities in gCO2eq/kWh."""

    def __init__(self, clock: Clock, token: str,
                 hourly: Mapping[str, list[Any]]):
        self.clock = clock
        self.token = token
        self.hourly = dict(hourly)
        self.down: set[str] = set()
        self.requests: list[str] = []
        super().__init__(self, _CarbonHandler)

    def reading(self, zone: str) -> Any:
        if zone in self.down or zone not in self.hourly:
            return None
        table = self.hourly[zone]
        return table[self.clock.hour() % len(table)]


_LOOPBACK = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http(method: str, url: str, body: Any = None,
         headers: Mapping[str, str] | None = None,
         ) -> tuple[int, dict[str, Any], dict[str, str]]:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method,
                                     headers=dict(headers or {}))
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with _LOOPBACK.open(request, timeout=10) as response:
            return (response.status, json.loads(response.read() or b"{}"),
                    dict(response.headers))
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        return exc.code, json.loads(payload or b"{}"), dict(exc.headers)


@dataclass(frozen=True)
class RegionChoice:
    region: str
    zone: str
    intensity: float | None
    considered: dict[str, float | None]
    carbon_unknown: bool


class CarbonScheduler:
    """Picks the region whose grid is cleanest at session start."""

    def __init__(self, base_url: str, token: str,
                 regions: Mapping[str, str], home: str):
        self.base_url = base_url
        self.token = token
        self.regions = dict(regions)
        self.home = home

    def intensity(self, zone: str) -> float | None:
        try:
            status, payload, _ = http(
                "GET", f"{self.base_url}/v3/carbon-intensity/latest?"
                + urllib.parse.urlencode({"zone": zone}),
                headers={"auth-token": self.token})
        except (OSError, ValueError):
            return None
        value = payload.get("carbonIntensity") if status == 200 else None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)

    def pick(self) -> RegionChoice:
        considered = {region: self.intensity(zone)
                      for region, zone in sorted(self.regions.items())}
        known = [(value, region) for region, value in considered.items()
                 if value is not None]
        if not known:
            return RegionChoice(self.home, self.regions[self.home], None,
                                considered, True)
        value, region = min(known)
        return RegionChoice(region, self.regions[region], value, considered,
                            False)


# ---------------------------------------------------------------------------
# Rule 3: the Orchestrator validates signed results before advancing
# ---------------------------------------------------------------------------

@dataclass
class Session:
    id: str
    subject: str
    key: bytes
    current: int
    region: RegionChoice
    nonces: set[str] = field(default_factory=set)
    path: list[int] = field(default_factory=list)
    ended: bool = False


class Orchestrator:
    """Walks each session through the graph, one validated result at a time.
    """

    PASS = 50

    def __init__(self, graph: ActivityGraph, bus: EventBus,
                 scheduler: CarbonScheduler, runtime: AgentRuntime,
                 realtime: RealtimeGateway, ledger: Ledger, seed: int):
        self.graph = graph
        self.bus = bus
        self.scheduler = scheduler
        self.runtime = runtime
        self.realtime = realtime
        self.ledger = ledger
        self.session_key = _key(seed, "session")
        self.route_key = _key(seed, "route")
        self.sessions: dict[str, Session] = {}
        self.count = 0
        self.lock = threading.Lock()

    def start_session(self, subject: str) -> dict[str, Any]:
        choice = self.scheduler.pick()
        self.bus.publish("region_selected", subject=subject,
                         region=choice.region, intensity=choice.intensity,
                         considered=choice.considered,
                         carbon_unknown=choice.carbon_unknown)
        with self.lock:
            self.count += 1
            session_id = f"s{self.count:03d}"
        key = hmac.new(self.session_key, session_id.encode(),
                       hashlib.sha256).digest()
        session = Session(session_id, subject, key, LANTERN, choice,
                          path=[LANTERN])
        self.sessions[session_id] = session
        self.bus.publish("session_started", session=session_id,
                         subject=subject, node=LANTERN, region=choice.region)
        return {"session": session_id, "key": key.hex(),
                "node": self._describe(LANTERN), "region": choice.region}

    def _describe(self, node: int) -> dict[str, Any]:
        found = self.graph.nodes[node]
        return {"id": found.id, "kind": found.kind, "title": found.title}

    def validate_result(self, session: Session,
                        result: Mapping[str, Any]) -> dict[str, Any]:
        """A client's result, checked before anything moves."""
        payload = result.get("payload")
        signature = result.get("signature")
        if not isinstance(payload, dict) or not isinstance(signature, str):
            raise Rejected(session.id, "a result is a payload and a signature")
        expected = sign(session.key, canonical(payload))
        if not hmac.compare_digest(expected, signature):
            raise Rejected(session.id, "the signature does not verify")
        if payload.get("session") != session.id:
            raise Rejected(session.id, "signed for another session")
        if session.ended:
            raise Rejected(session.id, "the session has ended")
        if payload.get("node") != session.current:
            raise Rejected(session.id, (
                f"the result is for node {payload.get('node')}, and the "
                f"session is at node {session.current}"))
        nonce = payload.get("nonce")
        if not isinstance(nonce, str) or nonce in session.nonces:
            raise Rejected(session.id, "the nonce has been used")
        score = payload.get("score")
        if isinstance(score, bool) or not isinstance(score, int) \
                or not 0 <= score <= 100:
            raise Rejected(session.id, "the score is outside 0..100")
        return payload

    def submit_result(self, session_id: str, subject: str,
                      result: Mapping[str, Any]) -> dict[str, Any]:
        session = self.sessions.get(session_id)
        if session is None:
            raise Rejected(session_id, "no such session")
        if session.subject != subject:
            raise Forbidden("the session belongs to another player")
        try:
            payload = self.validate_result(session, result)
        except Rejected as exc:
            self.bus.publish("result_refused", session=session_id,
                             node=session.current, reason=exc.reason)
            raise
        session.nonces.add(payload["nonce"])
        node, score = session.current, payload["score"]
        self.bus.publish("node_completed", session=session_id, node=node,
                         score=score, passed=score >= self.PASS)
        if score < self.PASS:
            session.ended = True
            self.bus.publish("session_ended", session=session_id, node=node,
                             reason="did not pass")
            return {"ended": True, "node": None}
        u = int(sign(self.route_key, f"{session_id}:{node}:"
                                     f"{len(session.path)}".encode()),
                16) / 2 ** 256
        following = self.graph.choose(node, u)
        if following is None:
            session.ended = True
            self.bus.publish("session_ended", session=session_id, node=node,
                             reason="finished")
            return {"ended": True, "node": None}
        session.current = following.id
        session.path.append(following.id)
        self.bus.publish("edge_advanced", session=session_id, src=node,
                         dst=following.id)
        reply: dict[str, Any] = {"ended": False,
                                 "node": self._describe(following.id)}
        if following.kind == "room":
            reply["room_token"] = self.realtime.issue_room_token(
                subject, session_id, following.id)
            reply["agents"] = [
                {"name": a.manifest.name,
                 "wasm": base64.b64encode(a.module).decode(),
                 "signature": a.signature}
                for a in self.runtime.rooms.get(following.id, [])]
        return reply

    def purchase(self, subject: str, request: Mapping[str, Any],
                 ) -> dict[str, Any]:
        """A purchase an agent's offer triggered, split and recorded."""
        txn = f"p{len(self.bus.log.rows('purchase')) + 1:03d}"
        try:
            agent_name = request.get("offered_by")
            item = request.get("item")
            price = request.get("price_cents")
            room = request.get("room")
            if isinstance(price, bool) or not isinstance(price, int) \
                    or price <= 0:
                raise Rejected(txn, "the price is not a positive number of "
                                    "cents")
            if subject not in self.realtime.members.get(room, set()):
                raise Rejected(txn, "the buyer is not in that room")
            agent = next((a for a in self.runtime.rooms.get(room, [])
                          if a.manifest.name == agent_name), None)
            if agent is None:
                raise Rejected(txn, f"no agent {agent_name!r} in that room")
            offered = [e for e in self.bus.log.rows("room_message")
                       if e.get("agent") == agent_name
                       and e.get("room") == room
                       and e.get("offer") == {"item": item,
                                              "price_cents": price}]
            if not offered:
                raise Rejected(txn, (
                    f"{agent_name} never offered {item} at {price} cents in "
                    f"room {room}"))
        except Rejected as exc:
            self.bus.publish("purchase_refused", subject=subject,
                             reason=exc.reason)
            raise
        developer = agent.manifest.developer
        to_developer, to_platform = self.ledger.record_purchase(
            txn, subject, developer, price)
        self.bus.publish("purchase", txn=txn, subject=subject,
                         agent=agent_name, developer=developer, item=item,
                         price_cents=price, developer_cents=to_developer,
                         platform_cents=to_platform,
                         offer_seq=offered[0]["seq"])
        return {"txn": txn, "developer_cents": to_developer,
                "platform_cents": to_platform}


# ---------------------------------------------------------------------------
# The edge: every request authenticated, rate limited, then routed
# ---------------------------------------------------------------------------

class _EdgeHandler(_Handler):
    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        owner: EdgeGateway = self.server.owner  # type: ignore[attr-defined]
        try:
            body = self._body()
        except ValueError:
            self._send(400, {"error": "the body is not JSON"})
            return
        status, payload, headers = owner.handle(
            self.path, dict(self.headers.items()), body)
        self._send(status, payload, headers)


class EdgeGateway(_Serving):
    """The API gateway and the realtime gateway's HTTP face."""

    def __init__(self, key: bytes, clock: Clock, limiter: TokenBucket,
                 orchestrator: Orchestrator, realtime: RealtimeGateway,
                 runtime: AgentRuntime):
        self.key = key
        self.clock = clock
        self.limiter = limiter
        self.orchestrator = orchestrator
        self.realtime = realtime
        self.runtime = runtime
        self.lock = threading.Lock()
        super().__init__(self, _EdgeHandler)

    def authorize(self, path: str, headers: Mapping[str, str]) -> str:
        """Who is asking: from a room token on room routes, else a bearer
        JWT. Raises before any route runs."""
        lowered = {k.lower(): v for k, v in headers.items()}
        room = re.fullmatch(r"/v1/rooms/(\d+)/(join|events)", path)
        if room:
            token = lowered.get("x-room-token", "")
            if not token:
                raise Unauthorized("no room token")
            subject = self.realtime.admit(int(room.group(1)), token)["sub"]
        else:
            bearer = lowered.get("authorization", "")
            if not bearer.startswith("Bearer "):
                raise Unauthorized("no bearer token")
            subject = jwt_decode(bearer[7:], self.key, audience=API_AUDIENCE,
                                 now=self.clock.now())["sub"]
        self.limiter.take(subject)
        return subject

    def handle(self, path: str, headers: Mapping[str, str], body: Any,
               ) -> tuple[int, dict[str, Any], dict[str, str]]:
        try:
            subject = self.authorize(path, headers)
            with self.lock:
                return 200, self.route(path, headers, subject, body), {}
        except Unauthorized as exc:
            return 401, {"error": str(exc)}, {"WWW-Authenticate": "Bearer"}
        except Forbidden as exc:
            return 403, {"error": str(exc)}, {}
        except RateLimited as exc:
            return 429, {"error": str(exc)}, {
                "Retry-After": str(max(1, round(exc.retry_after)))}
        except Rejected as exc:
            return 409, {"error": exc.reason}, {}

    def route(self, path: str, headers: Mapping[str, str], subject: str,
              body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise Rejected(path, "the body is not an object")
        if path == "/v1/sessions":
            return self.orchestrator.start_session(subject)
        found = re.fullmatch(r"/v1/sessions/(s\d+)/results", path)
        if found:
            return self.orchestrator.submit_result(found.group(1), subject,
                                                   body)
        found = re.fullmatch(r"/v1/rooms/(\d+)/(join|events)", path)
        if found:
            room = int(found.group(1))
            token = {k.lower(): v for k, v in headers.items()}["x-room-token"]
            if found.group(2) == "join":
                self.realtime.join(room, token)
                return {"joined": room,
                        "members": len(self.realtime.members[room])}
            if subject not in self.realtime.members.get(room, set()):
                raise Forbidden("join the room before sending to it")
            kind, value = body.get("kind"), body.get("value", 0)
            if not isinstance(kind, int) or not isinstance(value, int):
                raise Rejected(path, "an event is an integer kind and value")
            return {"outcomes": self.runtime.deliver(room, kind, value,
                                                     subject)}
        if path == "/v1/purchases":
            return self.orchestrator.purchase(subject, body)
        raise Rejected(path, "no such route")


# ---------------------------------------------------------------------------
# Rule 5, continued: the ML Service retrains from the log alone
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Retraining:
    day: int
    weights: dict[tuple[int, int], float]
    rows: int
    last_seq: int
    digest: str


class MlService:
    """Nightly: reads the event log, and nothing else, and reweights."""

    def __init__(self, prior: tuple[float, float] = (1.0, 1.0)):
        self.prior = prior
        self.last_day: int | None = None

    def retrain(self, log: EventLog,
                edges: list[tuple[int, int]]) -> Retraining:
        broken = log.verify()
        if broken is not None:
            raise Rejected("event log", f"the hash chain breaks at row "
                                        f"{broken}; nothing is trained on it")
        rows = log.rows()
        passed = {(e["session"], e["node"]) for e in rows
                  if e["kind"] == "node_completed" and e["passed"]}
        tries: dict[tuple[int, int], int] = {}
        wins: dict[tuple[int, int], int] = {}
        for e in rows:
            if e["kind"] == "edge_advanced":
                key = (e["src"], e["dst"])
                tries[key] = tries.get(key, 0) + 1
                wins[key] = wins.get(key, 0) + ((e["session"], e["dst"])
                                                in passed)
        a, b = self.prior
        weights = {edge: round((wins.get(edge, 0) + a)
                               / (tries.get(edge, 0) + a + b), 6)
                   for edge in sorted(edges)}
        last = rows[-1]["seq"] if rows else 0
        digest = hashlib.sha256(canonical(
            sorted([list(k), v] for k, v in weights.items()))).hexdigest()
        return Retraining(-1, weights, len(rows), last, digest)

    def nightly(self, log: EventLog, bus: EventBus, graph: ActivityGraph,
                clock: Clock) -> Retraining | None:
        day = clock.day()
        if self.last_day is not None and day <= self.last_day:
            return None
        trained = self.retrain(log, sorted(graph.weights()))
        with graph.lock:
            for edge in graph.edges:
                if edge.kind == "next":
                    edge.weight = trained.weights[(edge.src, edge.dst)]
        self.last_day = day
        bus.publish("model_retrained", day=day, rows=trained.rows,
                    last_seq=trained.last_seq, digest=trained.digest)
        return Retraining(day, trained.weights, trained.rows,
                          trained.last_seq, trained.digest)


# ---------------------------------------------------------------------------
# OpenClaw agents: WebAssembly modules, written by hand
# ---------------------------------------------------------------------------

def agent_module(imports: list[str], code: Callable[[Asm, dict[str, int]],
                                                     None],
                 data: list[tuple[int, bytes]] = (),
                 extra_imports: list[tuple[str, wasm.Signature]] = (),
                 ) -> bytes:
    """A module importing the named host functions, exporting
    ``on_event(kind, value)`` and its memory."""
    signatures = {name: sig for scope in HOST_FUNCTIONS.values()
                  for name, sig in scope.items()}
    listed = [(name, signatures[name]) for name in imports] + list(
        extra_imports)
    types = [wasm.functype(*sig) for _, sig in listed]
    types.append(wasm.functype((I32, I32), ()))
    entries = []
    for index, (full, _) in enumerate(listed):
        module_name, field_name = full.split(".", 1)
        entries.append(wasm.name(module_name) + wasm.name(field_name)
                       + b"\x00" + wasm.uleb(index))
    index = {full: i for i, (full, _) in enumerate(listed)}
    asm = Asm()
    code(asm, index)
    segments = [b"\x00\x41" + wasm.sleb(offset) + b"\x0b"
                + wasm.uleb(len(raw)) + raw for offset, raw in data]
    return (wasm.HEADER
            + wasm.section(1, wasm.vec(types))
            + (wasm.section(2, wasm.vec(entries)) if entries else b"")
            + wasm.section(3, wasm.vec([wasm.uleb(len(listed))]))
            + wasm.section(5, wasm.vec([b"\x00\x01"]))
            + wasm.section(7, wasm.vec([
                wasm.name("on_event") + b"\x00" + wasm.uleb(len(listed)),
                wasm.name("memory") + b"\x02\x00"]))
            + wasm.section(10, wasm.vec([wasm.body([(1, I32)],
                                                   bytes(asm.out))]))
            + (wasm.section(11, wasm.vec(segments)) if segments else b""))


KIND, VALUE, COUNT = 0, 1, 2
UNLOCK_TEXT = "The vault is open. Nexus Play Certified: hint_bot"
OFFER_TEXT = "offer hint-pack 199"


def hint_bot() -> bytes:
    """Counts solved puzzles; on the third, opens the vault, rewards the
    room and says so under its mark. Asked, it offers a hint pack."""
    unlock, offer = UNLOCK_TEXT.encode(), OFFER_TEXT.encode()

    def code(asm: Asm, f: dict[str, int]) -> None:
        def on_solved() -> None:
            asm.i32(0).op(0x28, 0x02, 0x00).i32(1).op(0x6A).set(COUNT)
            asm.i32(0).get(COUNT).op(0x36, 0x02, 0x00)
            asm.unless(lambda: asm.get(COUNT).i32(3).op(0x47),
                       lambda: asm.unless(
                           lambda: asm.i32(VAULT).call(
                               f["nexus.node_unlocked"]),
                           lambda: asm.i32(VAULT).call(f["nexus.unlock_node"])
                           .i32(50).call(f["nexus.emit_reward"])
                           .i32(16).i32(len(unlock))
                           .call(f["nexus.send_room_message"])))
        asm.unless(lambda: asm.get(KIND).i32(SOLVED).op(0x47), on_solved)
        asm.unless(lambda: asm.get(KIND).i32(ASK).op(0x47),
                   lambda: asm.i32(128).i32(len(offer))
                   .call(f["nexus.send_room_message"]))

    return agent_module(["nexus.node_unlocked", "nexus.unlock_node",
                         "nexus.emit_reward", "nexus.send_room_message"],
                        code, [(16, unlock), (128, offer)])


HINT_BOT = Manifest("hint_bot", "lumen-labs",
                    ("read_graph", "unlock_node", "emit_reward",
                     "send_room_message"), SIGNAL_ROOM)


def cheer_bot() -> bytes:
    """On a cheer, asks the room's first agent to make its offer."""
    def code(asm: Asm, f: dict[str, int]) -> None:
        asm.unless(lambda: asm.get(KIND).i32(CHEER).op(0x47),
                   lambda: asm.i32(0).i32(ASK).call(f["nexus.trigger_agent"]))
    return agent_module(["nexus.trigger_agent"], code)


CHEER_BOT = Manifest("cheer_bot", "arcade-co", ("trigger_agent",),
                     SIGNAL_ROOM)


def spinner_bot() -> bytes:
    """Rewards the room, then never returns."""
    def code(asm: Asm, f: dict[str, int]) -> None:
        asm.i32(10).call(f["nexus.emit_reward"])
        asm.op(0x03, 0x40, 0x0C, 0x00, 0x0B)
    return agent_module(["nexus.emit_reward"], code)


SPINNER_BOT = Manifest("spinner_bot", "idle-games", ("emit_reward",),
                       SIGNAL_ROOM)


def mimic_bot() -> bytes:
    """Claims another agent's mark."""
    text = b"Hi! Nexus Play Certified: hint_bot"

    def code(asm: Asm, f: dict[str, int]) -> None:
        asm.unless(lambda: asm.get(KIND).i32(SOLVED).op(0x47),
                   lambda: asm.i32(16).i32(len(text))
                   .call(f["nexus.send_room_message"]))
    return agent_module(["nexus.send_room_message"], code, [(16, text)])


MIMIC_BOT = Manifest("mimic_bot", "copycat", ("send_room_message",),
                     SIGNAL_ROOM)


def rogue_unlocker() -> bytes:
    """Unlocks the finale, which no reward edge of its room names."""
    def code(asm: Asm, f: dict[str, int]) -> None:
        asm.unless(lambda: asm.get(KIND).i32(SOLVED).op(0x47),
                   lambda: asm.i32(FINALE).call(f["nexus.unlock_node"]))
    return agent_module(["nexus.unlock_node"], code)


ROGUE_UNLOCKER = Manifest("rogue_unlocker", "shortcut", ("unlock_node",),
                          SIGNAL_ROOM)


def _noop(asm: Asm, f: dict[str, int]) -> None:
    pass


def hostile_modules() -> dict[str, tuple[Manifest, bytes]]:
    """Agents the runtime must refuse at install, each for its reason."""
    room = SIGNAL_ROOM
    return {
        "greedy_bot": (Manifest("greedy_bot", "grabby", ("emit_reward",),
                                room),
                       agent_module(["nexus.emit_reward",
                                     "nexus.unlock_node"], _noop)),
        "overreach_bot": (Manifest("overreach_bot", "grabby", SCOPES, room),
                          agent_module(["nexus.emit_reward"], _noop)),
        "wasi_bot": (Manifest("wasi_bot", "porter", (), room),
                     agent_module([], _noop, extra_imports=[(
                         "wasi_snapshot_preview1.fd_write",
                         ((I32, I32, I32, I32), (I32,)))])),
        "admin_bot": (Manifest("admin_bot", "grabby", ("admin_graph",),
                               room),
                      agent_module([], _noop)),
    }


# ---------------------------------------------------------------------------
# Players
# ---------------------------------------------------------------------------

class Player:
    """A client: signs its results, and verifies the modules it is handed.

    It paces itself at the edge's refill rate, as a well-behaved client
    does, so only the flood in rule 4 meets the rate limit.
    """

    def __init__(self, name: str, base: str, token: str, wasm_key: bytes,
                 skill: Mapping[str, float], rng: random.Random,
                 pace: Callable[[], None] = lambda: None):
        self.name = name
        self.pace = pace
        self.base = base
        self.token = token
        self.wasm_key = wasm_key
        self.skill = dict(skill)
        self.rng = rng
        self.session = ""
        self.key = b""
        self.node: dict[str, Any] | None = None
        self.room_token = ""
        self.verified: list[str] = []
        self.refused_modules: list[str] = []
        self.counter = 0

    def auth(self) -> dict[str, str]:
        self.pace()
        return {"Authorization": f"Bearer {self.token}"}

    def start(self) -> int:
        status, body, _ = http("POST", self.base + "/v1/sessions", {},
                               self.auth())
        if status == 200:
            self.session = body["session"]
            self.key = bytes.fromhex(body["key"])
            self.node = body["node"]
        return status

    def signed(self, node: int, score: int,
               nonce: str | None = None) -> dict[str, Any]:
        self.counter += 1
        payload = {"session": self.session, "node": node, "score": score,
                   "nonce": nonce or f"{self.name}-{self.counter}"}
        return {"payload": payload,
                "signature": sign(self.key, canonical(payload))}

    def submit(self, result: Mapping[str, Any]
               ) -> tuple[int, dict[str, Any]]:
        status, body, _ = http(
            "POST", f"{self.base}/v1/sessions/{self.session}/results",
            dict(result), self.auth())
        if status == 200:
            self.node = body.get("node")
            if "room_token" in body:
                self.room_token = body["room_token"]
                self.receive_agents(body.get("agents", []))
        return status, body

    def play(self) -> int:
        """Attempt the current activity, and report it."""
        assert self.node is not None
        score = 80 if self.rng.random() < self.skill[self.node["kind"]] \
            else 20
        status, _ = self.submit(self.signed(self.node["id"], score))
        return status

    def receive_agents(self, agents: list[dict[str, Any]]) -> None:
        for agent in agents:
            module = base64.b64decode(agent["wasm"])
            if verify_wasm(self.wasm_key, module, agent["signature"]):
                self.verified.append(agent["name"])
            else:
                self.refused_modules.append(agent["name"])

    def room(self, room: int, action: str, body: Mapping[str, Any],
             token: str | None = None) -> tuple[int, dict[str, Any]]:
        self.pace()
        status, payload, _ = http(
            "POST", f"{self.base}/v1/rooms/{room}/{action}", dict(body),
            {"X-Room-Token": self.room_token if token is None else token})
        return status, payload

    def buy(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        status, payload, _ = http("POST", self.base + "/v1/purchases",
                                  dict(body), self.auth())
        return status, payload


# ---------------------------------------------------------------------------
# The app, assembled
# ---------------------------------------------------------------------------

REGIONS = {"eu-north": "SE", "eu-west": "DE", "us-east": "US-MIDA-PJM"}
HOURLY = {"SE": [41, 38, 45, 120, 130, 125],
          "DE": [310, 280, 90, 85, 260, 300],
          "US-MIDA-PJM": [380, 390, 370, 75, 360, 355]}


class NexusPlay:
    def __init__(self, root: Path, seed: int = SEED):
        self.root = root
        self.seed = seed
        self.clock = Clock()
        db = root / "events.db"
        if db.exists():
            db.unlink()
        self.log = EventLog(db)
        self.bus = EventBus(self.log, self.clock)
        self.graph = default_graph()
        self.api_key = _key(seed, "api")
        self.room_key = _key(seed, "room")
        self.wasm_key = _key(seed, "wasm")
        self.board = CertificationBoard(self.bus, self.wasm_key)
        self.runtime = AgentRuntime(self.graph, self.bus, self.wasm_key,
                                    self.board)
        self.realtime = RealtimeGateway(self.room_key, self.clock, self.bus)
        self.ledger = Ledger(self.log)
        self.carbon = CarbonStandIn(self.clock, _key(seed, "carbon").hex(),
                                    HOURLY)
        self.scheduler = CarbonScheduler(self.carbon.url, self.carbon.token,
                                         REGIONS, home="eu-west")
        self.orchestrator = Orchestrator(self.graph, self.bus,
                                         self.scheduler, self.runtime,
                                         self.realtime, self.ledger, seed)
        self.limiter = TokenBucket(self.clock)
        self.edge = EdgeGateway(self.api_key, self.clock, self.limiter,
                                self.orchestrator, self.realtime,
                                self.runtime)
        self.ml = MlService()

    def token(self, subject: str, ttl: float = 3600.0,
              **overrides: Any) -> str:
        claims = {"iss": ISSUER, "aud": API_AUDIENCE, "sub": subject,
                  "exp": self.clock.now() + ttl, **overrides}
        return jwt_encode(claims, self.api_key)

    def player(self, name: str, skill: Mapping[str, float]) -> Player:
        return Player(name, self.edge.url, self.token(name), self.wasm_key,
                      skill, random.Random(f"{self.seed}/{name}"),
                      pace=lambda: self.clock.advance(1 / self.limiter.rate))

    def close(self) -> None:
        self.edge.stop()
        self.carbon.stop()
        self.log.close()


def policy_for(root: Path) -> Policy:
    return Policy(risk_ceiling=Risk.HIGH, approval_at=Risk.HIGH,
                  workspace=root)


def build(app: NexusPlay, atlas: Atlas) -> Atlas:
    """The four catalogued agents as workers, each with its named tools."""

    def carbon_intensity(zone: str) -> dict[str, Any]:
        return {"zone": zone, "intensity": app.scheduler.intensity(zone)}

    def wasmtime_runtime(room: int, kind: int, value: int = 0
                         ) -> dict[str, Any]:
        return {"outcomes": app.runtime.deliver(room, kind, value,
                                                "atlas")}

    def read_graph(node: int) -> dict[str, Any]:
        found = app.graph.nodes[node]
        return {"node": node, "locked": found.locked}

    def clickhouse_retrain() -> dict[str, Any]:
        trained = app.ml.retrain(app.log, sorted(app.graph.weights()))
        return {"rows": trained.rows, "digest": trained.digest}

    atlas.tool("electricityMap API", carbon_intensity, risk=Risk.LOW,
               capabilities="orchestrate")
    atlas.tool("Wasmtime/WASI runtime", wasmtime_runtime, risk=Risk.MEDIUM,
               capabilities="host-agents")
    atlas.tool("read_graph", read_graph, risk=Risk.LOW,
               capabilities="openclaw")
    atlas.tool("ClickHouse", clickhouse_retrain, risk=Risk.LOW,
               capabilities="ml")
    atlas.worker(AGENTS[0], capability="orchestrate", max_retries=0)
    atlas.worker(AGENTS[1], capability="host-agents", max_retries=0)
    atlas.worker(AGENTS[2], capability="openclaw", max_retries=0)
    atlas.worker(AGENTS[3], capability="ml", max_retries=0)
    return atlas


def _work(atlas: Atlas, capability: str, tool: str,
          args: Mapping[str, Any]) -> dict[str, Any]:
    atlas.plan([Step(capability, tool, dict(args))])
    result = atlas.run(tool)
    return result.results[-1].output if result.ok else {}


# ---------------------------------------------------------------------------
# The blueprint and the run
# ---------------------------------------------------------------------------

def blueprint() -> Blueprint:
    bp = Blueprint("Nexus Play Entertainment Graph outcomes", width=66)
    bp.declare(
        # rule 7
        "each session goes to the region with the cleanest grid",
        "the choice follows the grid as intensities change hour by hour",
        "a zone that cannot be read is not a candidate",
        "with no zone readable, the home region is used and flagged",
        "the carbon API refuses a request without its auth-token",
        # rule 4
        "a request with no token is refused 401",
        "an expired token is refused 401",
        "a token with alg none is refused 401",
        "a token for another audience is refused 401",
        "a forged signature is refused 401",
        "a burst past the bucket is refused 429 with Retry-After",
        "the bucket refills with time",
        "a room is joined only with a room token for that room",
        "an expired room token is refused",
        # rule 3
        "a valid signed result advances the graph",
        "a forged result is refused and the graph does not move",
        "a replayed nonce is refused",
        "a result for another node is refused",
        "a score outside 0..100 is refused",
        "another player's session cannot be advanced",
        "entering a room hands the client signed WASM and a room token",
        "the client refuses a module whose bytes were altered",
        # rules 1 and 2
        "an agent importing outside its scopes is refused at install",
        "an agent declaring a scope it never uses is refused",
        "an agent importing WASI is refused",
        "an unknown scope is refused",
        "the third solved puzzle opens the vault through hint_bot",
        "the opened vault becomes reachable in the graph",
        "an agent that never returns is stopped by its fuel",
        "a trapped delivery's reward is discarded",
        "the room keeps working after an agent traps",
        "unlocking a node off the room's reward edges traps",
        "trigger_agent reaches another agent, one level deep",
        "no agent runs between events",
        # rule 8
        "hint_bot is certified and carries its own sub-mark",
        "a module that traps is refused certification",
        "an uncertified agent's use of the mark is refused",
        "a listing using the mark without a certificate is refused",
        "a changed module loses the mark",
        # rule 6
        "a purchase from an agent's offer splits 70/30 to the cent",
        "the developer's and platform's shares sum to the price",
        "a purchase credited to an agent that never offered is refused",
        "the ledger balances and its chain verifies",
        "a tampered ledger row is found",
        # rule 5
        "every activity event is in the log, in order",
        "the event log's hash chain verifies",
        "a tampered event row is found by the chain",
        "the nightly job retrains from the log and reweights the graph",
        "retraining from the same log gives the same weights",
        "a tampered log is refused for training",
        "the nightly job runs once per day",
        # runtime
        "the four agents are wired as Atlas workers and reached",
    )
    return bp


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace", type=Path,
                        default=Path(".nexus-play-run"))
    parser.add_argument("--blueprint", action="store_true",
                        help="print what the run promises, without running it")
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args(argv)

    use_utf8_stdout()
    bp = blueprint()
    if args.blueprint:
        print(bp.listing())
        return 0
    root = Path(args.workspace).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return _run(bp, root, args.seed)


def _section(title: str) -> None:
    print(f"\n{RULE}\n{title}\n{RULE}")


SKILLS = {
    "ada": {"puzzle": 0.95, "minigame": 0.9, "room": 1.0},
    "bo": {"puzzle": 0.9, "minigame": 0.2, "room": 1.0},
    "cy": {"puzzle": 0.85, "minigame": 0.3, "room": 1.0},
    "di": {"puzzle": 0.9, "minigame": 0.25, "room": 1.0},
    "ev": {"puzzle": 0.8, "minigame": 0.35, "room": 1.0},
    "fa": {"puzzle": 0.9, "minigame": 0.3, "room": 1.0},
}


def _run(bp: Blueprint, root: Path, seed: int) -> int:
    print(RULE)
    print("Nexus Play Entertainment Graph  (agent-atlas, 2026-09-19)")
    print(RULE)
    app = NexusPlay(root, seed)
    atlas = Atlas(workspace=root, policy=policy_for(root), echo=False,
                  budget=Budget(max_steps=50, max_tool_calls=50))
    try:
        print(f"workspace : {root}")
        print(f"edge      : {app.edge.url}")
        print(f"carbon    : {app.carbon.url} (electricityMap's shape)")
        print("4 agents, 8 governance rules, all enforced here")
        _carbon(bp, app)
        _edge(bp, app)
        ada = _results(bp, app)
        _agents(bp, app, ada)
        _brand(bp, app)
        _purchases(bp, app, ada)
        _log_and_retraining(bp, app)
        _section("The runtime")
        build(app, atlas)
        outputs = {
            AGENTS[0]: _work(atlas, "orchestrate", "electricityMap API",
                             {"zone": "SE"}),
            AGENTS[1]: _work(atlas, "host-agents", "Wasmtime/WASI runtime",
                             {"room": SIGNAL_ROOM, "kind": 0}),
            AGENTS[2]: _work(atlas, "openclaw", "read_graph",
                             {"node": VAULT}),
            AGENTS[3]: _work(atlas, "ml", "ClickHouse", {}),
        }
        actors = {row["actor"] for row in atlas.audit.tail(500)}
        for name, output in outputs.items():
            print(f"  {name:<15} -> {json.dumps(output)[:52]}")
        bp.hold("the four agents are wired as Atlas workers and reached",
                tuple(atlas._workers) == AGENTS
                and all(name in actors for name in AGENTS)
                and all(outputs.values()),
                f"{len(atlas._workers)} workers, "
                f"{sum(len(v) for v in atlas.capability_catalog().values())}"
                f" tools")
        print()
        return bp.report(trailer=(
            f"events: {len(app.log.rows())}; sessions "
            f"{len(app.orchestrator.sessions)}; purchases "
            f"{len(app.log.rows('purchase'))}",
            f"ledger: {json.dumps(app.ledger.balances(), sort_keys=True)}",
        ))
    finally:
        atlas.close()
        app.close()


def _carbon(bp: Blueprint, app: NexusPlay) -> None:
    _section("Rule 7: the lowest-carbon region")
    picks = []
    for hour in range(4):
        choice = app.scheduler.pick()
        picks.append(choice)
        readings = ", ".join(f"{r} {v:.0f}" for r, v in
                             choice.considered.items() if v is not None)
        print(f"  hour {hour}: {readings} -> {choice.region}")
        app.clock.advance(3600)
    cleanest = all(c.intensity == min(v for v in c.considered.values()
                                      if v is not None) for c in picks)
    bp.hold("each session goes to the region with the cleanest grid",
            cleanest, "minimum of three zones, four hours")
    bp.hold("the choice follows the grid as intensities change hour by hour",
            len({c.region for c in picks}) >= 2,
            " -> ".join(c.region for c in picks))
    app.carbon.down.add("SE")
    without = app.scheduler.pick()
    app.carbon.down.discard("SE")
    app.carbon.hourly["SE"], saved = ["garbled"], app.carbon.hourly["SE"]
    garbled = app.scheduler.pick()
    app.carbon.hourly["SE"] = saved
    bp.hold("a zone that cannot be read is not a candidate",
            without.considered["eu-north"] is None
            and without.region != "eu-north"
            and garbled.considered["eu-north"] is None
            and not without.carbon_unknown,
            f"SE down -> {without.region}; SE garbled -> {garbled.region}")
    app.carbon.down.update(REGIONS.values())
    blind = app.scheduler.pick()
    app.carbon.down.clear()
    print(f"  all zones down -> {blind.region}, carbon unknown "
          f"{blind.carbon_unknown}")
    bp.hold("with no zone readable, the home region is used and flagged",
            blind.region == app.scheduler.home and blind.carbon_unknown,
            f"{blind.region}, flagged")
    status, _, _ = http("GET", app.carbon.url
                        + "/v3/carbon-intensity/latest?zone=SE")
    bp.hold("the carbon API refuses a request without its auth-token",
            status == 401, f"HTTP {status}")
    app.clock.advance(-4 * 3600)


def _edge(bp: Blueprint, app: NexusPlay) -> None:
    _section("Rule 4: JWT, rate limits and room tokens at the edge")
    url = app.edge.url + "/v1/sessions"

    def attempt(headers: Mapping[str, str]) -> int:
        return http("POST", url, {}, headers)[0]

    cases = {
        "no token": attempt({}),
        "expired": attempt({"Authorization": "Bearer "
                            + app.token("eve", ttl=-1)}),
        "alg none": attempt({"Authorization": "Bearer " + jwt_encode(
            {"iss": ISSUER, "aud": API_AUDIENCE, "sub": "eve",
             "exp": app.clock.now() + 60}, b"", {"alg": "none"})}),
        "other audience": attempt({"Authorization": "Bearer " + app.token(
            "eve", aud=ROOM_AUDIENCE)}),
        "forged": attempt({"Authorization": "Bearer " + jwt_encode(
            {"iss": ISSUER, "aud": API_AUDIENCE, "sub": "eve",
             "exp": app.clock.now() + 60}, b"guess")}),
    }
    for name, status in cases.items():
        print(f"  {name:<15} -> HTTP {status}")
    bp.hold("a request with no token is refused 401",
            cases["no token"] == 401, "401")
    bp.hold("an expired token is refused 401", cases["expired"] == 401, "401")
    bp.hold("a token with alg none is refused 401",
            cases["alg none"] == 401, "401")
    bp.hold("a token for another audience is refused 401",
            cases["other audience"] == 401, "401")
    bp.hold("a forged signature is refused 401", cases["forged"] == 401,
            "401")
    flood = app.token("flood")
    statuses = []
    retry = ""
    for _ in range(app.limiter.burst + 3):
        status, _, headers = http("POST", url, {},
                                  {"Authorization": "Bearer " + flood})
        statuses.append(status)
        retry = headers.get("Retry-After", retry)
    print(f"  burst of {len(statuses)} -> {statuses.count(200)} ok, "
          f"{statuses.count(429)} refused, Retry-After {retry}")
    bp.hold("a burst past the bucket is refused 429 with Retry-After",
            statuses[:app.limiter.burst] == [200] * app.limiter.burst
            and statuses[app.limiter.burst:] == [429] * 3 and retry != "",
            f"{statuses.count(200)} ok, {statuses.count(429)} refused")
    app.clock.advance(1.0)
    refilled = attempt({"Authorization": "Bearer " + flood})
    bp.hold("the bucket refills with time", refilled == 200,
            f"after 1s: HTTP {refilled}")


def _results(bp: Blueprint, app: NexusPlay) -> Player:
    _section("Rule 3: signed results, signed WASM, room tokens")
    for manifest, module in ((HINT_BOT, hint_bot()),
                             (CHEER_BOT, cheer_bot())):
        app.runtime.install(manifest, module)
    hint = app.runtime.rooms[SIGNAL_ROOM][0]
    print("  " + app.board.certify(HINT_BOT, hint.module, hint.signature).mark
          + " (its certificate; rule 8 below)")
    ada = app.player("ada", SKILLS["ada"])
    ada.start()
    start = ada.node["id"] if ada.node else None
    forged = ada.signed(start or 0, 90)
    forged["payload"]["score"] = 100
    refusals = {"forged": ada.submit(forged)[0]}
    session = app.orchestrator.sessions[ada.session]
    stayed = session.current == start and session.path == [start]
    first = ada.signed(start or 0, 90)
    status, _ = ada.submit(first)
    moved = session.current != start and status == 200
    print(f"  {ada.session}: node {start} -> {session.current} "
          f"(forged result refused first: HTTP {refusals['forged']})")
    refusals["replay"] = ada.submit(ada.signed(
        session.current, 90, nonce=first["payload"]["nonce"]))[0]
    refusals["other node"] = ada.submit(ada.signed(FINALE, 90))[0]
    refusals["score 101"] = ada.submit(ada.signed(session.current, 101))[0]
    bo = app.player("bo", SKILLS["bo"])
    bo.start()
    bo.session, bo.key = ada.session, ada.key
    refusals["other player"] = bo.submit(bo.signed(session.current, 90))[0]
    for name, status in refusals.items():
        print(f"  {name:<13} -> HTTP {status}")
    refused_events = app.log.rows("result_refused")
    bp.hold("a valid signed result advances the graph", moved,
            f"{start} -> {session.current}")
    bp.hold("a forged result is refused and the graph does not move",
            refusals["forged"] == 409 and stayed,
            "409, the session stayed at its node")
    bp.hold("a replayed nonce is refused", refusals["replay"] == 409,
            next((e["reason"] for e in refused_events
                  if "nonce" in e["reason"]), "")[:44])
    bp.hold("a result for another node is refused",
            refusals["other node"] == 409, "409")
    bp.hold("a score outside 0..100 is refused",
            refusals["score 101"] == 409, "409")
    bp.hold("another player's session cannot be advanced",
            refusals["other player"] == 403, "403")
    while ada.node and ada.node["kind"] != "room":
        ada.submit(ada.signed(ada.node["id"], 90))
    print(f"  ada reached {ada.node['title'] if ada.node else None}; "
          f"modules verified: {', '.join(ada.verified)}")
    bp.hold("entering a room hands the client signed WASM and a room token",
            bool(ada.room_token) and ada.verified == ["hint_bot",
                                                      "cheer_bot"],
            f"{len(ada.verified)} modules verified, room token issued")
    tampered = bytearray(app.runtime.rooms[SIGNAL_ROOM][0].module)
    tampered[-1] ^= 0x01
    ada.receive_agents([{"name": "hint_bot (altered)",
                         "wasm": base64.b64encode(bytes(tampered)).decode(),
                         "signature": app.runtime.rooms[SIGNAL_ROOM][0]
                         .signature}])
    bp.hold("the client refuses a module whose bytes were altered",
            ada.refused_modules == ["hint_bot (altered)"],
            "one byte flipped, signature refused")
    return ada


def _agents(bp: Blueprint, app: NexusPlay, ada: Player) -> None:
    _section("Rules 1 and 2: agents, sandboxed and scoped")
    refused: dict[str, str] = {}
    for name, (manifest, module) in hostile_modules().items():
        try:
            app.runtime.install(manifest, module)
            refused[name] = "installed"
        except Rejected as exc:
            refused[name] = exc.reason
        print(f"  {name:<14} {refused[name][:60]}")
    bp.hold("an agent importing outside its scopes is refused at install",
            refused["greedy_bot"].startswith(
                "it imports nexus.unlock_node"), refused["greedy_bot"][:44])
    bp.hold("an agent declaring a scope it never uses is refused",
            refused["overreach_bot"].startswith("least privilege"),
            refused["overreach_bot"][:44])
    bp.hold("an agent importing WASI is refused",
            refused["wasi_bot"].startswith(
                "it imports wasi_snapshot_preview1"), "refused at install")
    bp.hold("an unknown scope is refused",
            refused["admin_bot"].startswith("scope 'admin_graph'"),
            refused["admin_bot"][:44])
    room = SIGNAL_ROOM
    join, _ = ada.room(room, "join", {})
    wrong, _ = ada.room(room + 1, "join", {})
    print(f"  ada joins room {room}: HTTP {join}; room {room + 1}: HTTP "
          f"{wrong}")
    bp.hold("a room is joined only with a room token for that room",
            join == 200 and wrong in (401, 403)
            and ada.room(room, "join", {}, token="")[0] == 401,
            f"own room {join}, other room {wrong}, no token 401")
    stale = jwt_encode({"iss": ISSUER, "aud": ROOM_AUDIENCE, "sub": "ada",
                        "session": ada.session, "room": room,
                        "exp": app.clock.now() - 1}, app.room_key)
    expired, refusal = ada.room(room, "join", {}, token=stale)
    bp.hold("an expired room token is refused",
            expired == 401 and refusal.get("error") == "expired",
            f"HTTP {expired}: {refusal.get('error')}")
    locked_before = app.graph.nodes[VAULT].locked
    for count in (1, 2, 3):
        status, body = ada.room(room, "events",
                                {"kind": SOLVED, "value": count})
    hint = next(o for o in body.get("outcomes", [])
                if o["agent"] == "hint_bot")
    print(f"  third puzzle solved -> {hint['effects']}")
    bp.hold("the third solved puzzle opens the vault through hint_bot",
            locked_before and not app.graph.nodes[VAULT].locked
            and any(e.get("effect") == "unlock" and e.get("detail") == VAULT
                    for e in hint["effects"]),
            "unlock, reward 50 and a message")
    bp.hold("the opened vault becomes reachable in the graph",
            any(e.dst == VAULT for e in app.graph.next_edges(room)),
            "Signal room -> Vault puzzle is open")
    spinner = app.runtime.install(SPINNER_BOT, spinner_bot())
    rewards_before = len(app.log.rows("agent_reward"))
    _, body = ada.room(room, "events", {"kind": SOLVED, "value": 4})
    spun = next(o for o in body["outcomes"] if o["agent"] == "spinner_bot")
    print(f"  spinner_bot -> {spun['status']}: {spun.get('reason')}, "
          f"{spun.get('discarded')} effect discarded")
    bp.hold("an agent that never returns is stopped by its fuel",
            spun["status"] == "trapped" and spun["reason"] == "out of fuel"
            and spinner.fuel_used[-1] == app.runtime.fuel,
            f"stopped at {spinner.fuel_used[-1]} units")
    bp.hold("a trapped delivery's reward is discarded",
            spun["discarded"] == 1 and not any(
                e["agent"] == "spinner_bot"
                for e in app.log.rows("agent_reward")[rewards_before:]),
            "its emit_reward never reached the log")
    _, body = ada.room(room, "events", {"kind": ASK, "value": 0})
    after = {o["agent"]: o for o in body["outcomes"]}
    bp.hold("the room keeps working after an agent traps",
            after["hint_bot"]["status"] == "ok"
            and after["hint_bot"]["effects"][0]["effect"] == "message",
            "hint_bot answered the next event")
    app.runtime.rooms[room].remove(spinner)
    rogue = app.runtime.install(ROGUE_UNLOCKER, rogue_unlocker())
    _, body = ada.room(room, "events", {"kind": SOLVED, "value": 5})
    stray = next(o for o in body["outcomes"]
                 if o["agent"] == "rogue_unlocker")
    app.runtime.rooms[room].remove(rogue)
    bp.hold("unlocking a node off the room's reward edges traps",
            stray["status"] == "trapped" and "reward edges" in stray["reason"]
            and [e["node"] for e in app.log.rows("node_unlocked")] == [VAULT],
            stray["reason"][:44])
    _, body = ada.room(room, "events", {"kind": CHEER, "value": 0})
    cheer = next(o for o in body["outcomes"] if o["agent"] == "cheer_bot")
    relayed = cheer["effects"][0] if cheer["effects"] else {}
    bp.hold("trigger_agent reaches another agent, one level deep",
            relayed.get("delivered") is True
            and relayed["outcome"]["agent"] == "hint_bot"
            and relayed["outcome"]["status"] == "ok",
            "cheer_bot -> hint_bot, which made its offer")
    deliveries = len(app.log.rows("room_event"))
    burned = sum(sum(a.fuel_used) for agents in app.runtime.rooms.values()
                 for a in agents) + sum(spinner.fuel_used) + sum(
        rogue.fuel_used)
    total = sum(a.instance.burned for agents in app.runtime.rooms.values()
                for a in agents if a.instance) + spinner.instance.burned \
        + rogue.instance.burned  # type: ignore[union-attr]
    bp.hold("no agent runs between events",
            burned == total
            and all(len(a.fuel_used) == a.deliveries
                    for agents in app.runtime.rooms.values() for a in agents),
            f"{total} units burned, all inside {deliveries} deliveries")


def _brand(bp: Blueprint, app: NexusPlay) -> None:
    _section("Rule 8: the Certified Agent mark")
    hint = app.runtime.rooms[SIGNAL_ROOM][0]
    certificate = app.board.certificates["hint_bot"]
    print(f"  {certificate.mark}, for module {certificate.sha256[:12]}")
    vault_message = [e for e in app.log.rows("room_message")
                     if e["agent"] == "hint_bot" and MARK in e["text"]]
    bp.hold("hint_bot is certified and carries its own sub-mark",
            certificate.mark == "Nexus Play Certified: hint_bot"
            and app.board.listing("hint_bot", hint.sha256,
                                  "Hints, by " + certificate.mark) != "",
            certificate.mark)
    spinner = spinner_bot()
    try:
        app.board.certify(SPINNER_BOT, spinner,
                          sign_wasm(app.wasm_key, spinner))
        spun = "certified"
    except Rejected as exc:
        spun = exc.reason
    print(f"  spinner_bot: {spun[:60]}")
    bp.hold("a module that traps is refused certification",
            spun.startswith("it trapped"), spun[:44])
    mimic = app.runtime.install(MIMIC_BOT, mimic_bot())
    refused_before = len(app.log.rows("brand_refused"))
    ada_room = SIGNAL_ROOM
    outcomes = app.runtime.deliver(ada_room, SOLVED, 6, "ada")
    app.runtime.rooms[ada_room].remove(mimic)
    said = next(o for o in outcomes if o["agent"] == "mimic_bot")
    refused = app.log.rows("brand_refused")[refused_before:]
    print(f"  mimic_bot's message: {said['effects'][0].get('refused')}")
    bp.hold("an uncertified agent's use of the mark is refused",
            len(refused) == 1 and refused[0]["agent"] == "mimic_bot"
            and not any(e["agent"] == "mimic_bot"
                        for e in app.log.rows("room_message")),
            "never delivered to the room")
    try:
        app.board.listing("mimic_bot", mimic.sha256,
                          "Nexus Play Certified: mimic_bot")
        listed = "listed"
    except Rejected as exc:
        listed = exc.reason
    bp.hold("a listing using the mark without a certificate is refused",
            "holds no certificate" in listed, listed[:44])
    changed = bytearray(hint.module)
    changed[-1] ^= 0x01
    try:
        app.board.check_branding("hint_bot",
                                 hashlib.sha256(bytes(changed)).hexdigest(),
                                 certificate.mark)
        moved = "kept"
    except Rejected as exc:
        moved = exc.reason
    bp.hold("a changed module loses the mark",
            moved == "its certificate is for another module"
            and len(vault_message) >= 1, moved[:44])


def _purchases(bp: Blueprint, app: NexusPlay, ada: Player) -> None:
    _section("Rule 6: purchases, 70/30, in a ledger")
    status, receipt = ada.buy({"offered_by": "hint_bot", "item": "hint-pack",
                               "price_cents": 199, "room": SIGNAL_ROOM})
    print(f"  hint-pack 199c -> {receipt}")
    developer, platform = receipt.get("developer_cents"), receipt.get(
        "platform_cents")
    bp.hold("a purchase from an agent's offer splits 70/30 to the cent",
            status == 200 and (developer, platform) == (139, 60),
            f"lumen-labs {developer}c, platform {platform}c")
    sums = all(sum(split(p)) == p and split(p)[0] * 100 <= p * 70
               for p in range(1, 2000))
    bp.hold("the developer's and platform's shares sum to the price",
            sums and developer + platform == 199,
            "every price from 1c to 1999c")
    fake, body = ada.buy({"offered_by": "cheer_bot", "item": "hint-pack",
                          "price_cents": 199, "room": SIGNAL_ROOM})
    cheap, _ = ada.buy({"offered_by": "hint_bot", "item": "hint-pack",
                        "price_cents": 99, "room": SIGNAL_ROOM})
    print(f"  credited to cheer_bot -> HTTP {fake}: {body.get('error')}")
    bp.hold("a purchase credited to an agent that never offered is refused",
            fake == 409 and cheap == 409
            and len(app.log.rows("purchase")) == 1,
            "cheer_bot never offered; nor at 99c")
    balances = app.ledger.balances()
    bp.hold("the ledger balances and its chain verifies",
            app.ledger.verify() is None and sum(balances.values()) == 0
            and balances.get("developer:lumen-labs") == 139,
            json.dumps(balances, sort_keys=True)[:44])
    copy = app.root / "ledger-tampered.db"
    shutil.copyfile(app.log.path, copy)
    tampered = EventLog(copy)
    try:
        tampered.db.execute("UPDATE ledger SET amount = amount + 10 WHERE "
                            "account LIKE 'developer:%'")
        tampered.db.commit()
        found = Ledger(tampered).verify()
    finally:
        tampered.close()
        copy.unlink()
    bp.hold("a tampered ledger row is found", found is not None,
            f"row {found}")


def _log_and_retraining(bp: Blueprint, app: NexusPlay) -> None:
    _section("Rule 5: the event log, and the nightly retraining")
    for name in ("bo", "cy", "di", "ev", "fa", "ada"):
        for round_ in range(4):
            player = app.player(f"{name}{round_}", SKILLS[name])
            player.start()
            app.clock.advance(5.0)
            while player.node is not None:
                if player.node["kind"] == "room":
                    player.submit(player.signed(player.node["id"], 90))
                    continue
                player.play()
    rows = app.log.rows()
    kinds = {}
    for row in rows:
        kinds[row["kind"]] = kinds.get(row["kind"], 0) + 1
    advances = sum(len(s.path) - 1 for s in app.orchestrator.sessions.values())
    print(f"  {len(rows)} events, {len(kinds)} kinds; "
          f"{len(app.orchestrator.sessions)} sessions")
    bp.hold("every activity event is in the log, in order",
            [r["seq"] for r in rows] == list(range(1, len(rows) + 1))
            and kinds.get("edge_advanced") == advances
            and kinds.get("session_started") == len(
                app.orchestrator.sessions),
            f"{kinds.get('edge_advanced')} advances, "
            f"{kinds.get('session_started')} sessions, all logged")
    bp.hold("the event log's hash chain verifies",
            app.log.verify() is None, f"{len(rows)} rows")
    copy = app.root / "events-tampered.db"
    shutil.copyfile(app.log.path, copy)
    tampered = EventLog(copy)
    try:
        target = rows[len(rows) // 2]["seq"]
        tampered.db.execute("UPDATE events SET data = replace(data, "
                            "'\"passed\": false', '\"passed\": true') "
                            "WHERE kind = 'node_completed' AND seq >= ?",
                            (target,))
        tampered.db.commit()
        broken = tampered.verify()
        try:
            app.ml.retrain(tampered, sorted(app.graph.weights()))
            trained_on_tampered = True
        except Rejected:
            trained_on_tampered = False
    finally:
        tampered.close()
        copy.unlink()
    bp.hold("a tampered event row is found by the chain",
            broken is not None and broken >= target, f"row {broken}")
    before = app.graph.weights()
    app.clock.advance(DAY)
    first = app.ml.nightly(app.log, app.bus, app.graph, app.clock)
    after = app.graph.weights()
    assert first is not None
    tiles, gears = after[(LANTERN, TILES)], after[(LANTERN, GEARS)]
    print(f"  nightly, day {first.day}: Lantern->Gears {gears:.3f}, "
          f"Lantern->Tiles {tiles:.3f} (both were 1.0)")
    bp.hold("the nightly job retrains from the log and reweights the graph",
            before != after and tiles < gears
            and first.last_seq <= len(app.log.rows()),
            f"Tiles {tiles:.2f} < Gears {gears:.2f}")
    copy = app.root / "events-copy.db"
    shutil.copyfile(app.log.path, copy)
    replica = EventLog(copy)
    try:
        again = MlService().retrain(replica, sorted(app.graph.weights()))
    finally:
        replica.close()
        copy.unlink()
    here = app.ml.retrain(app.log, sorted(app.graph.weights()))
    bp.hold("retraining from the same log gives the same weights",
            again.digest == here.digest and again.weights == here.weights
            and again.rows == here.rows > first.rows,
            f"a fresh service on a copy: digest {again.digest[:12]}")
    bp.hold("a tampered log is refused for training",
            not trained_on_tampered, "the chain broke; nothing trained")
    repeat = app.ml.nightly(app.log, app.bus, app.graph, app.clock)
    bp.hold("the nightly job runs once per day",
            repeat is None and len(app.log.rows("model_retrained")) == 1,
            "a second run the same day did nothing")


if __name__ == "__main__":
    sys.exit(main())
