"""Digital Housing Enterprise Agent System: a housing society, built by agents.

The catalogue page describes an enterprise that designs, engineers, sells and
secures a housing society through a hierarchy of agents. An L0 orchestrator
gives orders to L1 domain supervisors, their L2 workers do the work, and L3
side-cars heal what stalls. Every agent is a microservice in its own
container, and they talk only over a message bus.

The 20 agents the page names run here, each as its own operating-system
process. One brief lays out a society, models every house as glTF, checks
the models and their steel frames, draws the society, matches buyers to
homes, takes deposits, and closes the gaps in the society's network. The
picture and the 3D model are left in the workspace, as ``society.png`` and
``society.glb``.

The agents' own code is in ``digital_housing_services``, and what confines it
is ``atlas.confine``. Both files import only the standard library. This module is what they run on: the bus,
the permanent log, the ephemeral state, the object store, the society's
network and the control plane.

What the page names and this module substitutes:

* A confined process for a Docker container. Each agent runs ``python -I -S
  -B`` on its own image, a folder whose digest the control plane checks. It gets
  an empty environment, its own workspace, and an audit hook that refuses
  files outside the container, connections outside its network, child
  processes and native code. It shares the host's kernel and user, has no
  namespaces or cgroups, and Python's own documentation says an audit hook is
  not a sandbox for hostile native code.
* ``Bus`` for NATS/JetStream. It speaks the core NATS client protocol over
  TCP, with a password and subject permissions for each container. There is no
  JetStream: a task lost with its container is resent by the side-car.
* ``PermanentLog``, a SQLite table whose triggers refuse updates and deletes,
  for PostgreSQL.
* ``RedisNode``, three of them, for the Redis cluster. They speak RESP2 and
  share the 16,384 hash slots, with ``MOVED`` for a key on another node.
* ``ObjectStore``, HTTP on loopback, for MinIO, and the standard library's
  own mesh, glTF and frame code for trimesh, cadquery and OpenSeesPy.
* ``SocietyNetwork`` for the society's hosts. It answers connection attempts
  through each host's iptables rules, which are read and matched in order.
* Messages on the bus for the gRPC endpoints and NestJS.

Six definitions are this module's, not the page's:

* **Critical changes** are a patch to the society's network and the release
  of a house for construction. Neither can be applied without the
  orchestrator's signed approval of that exact change, used once.
* **Its assigned supervisor's subject** is ``<domain>.supervisor.>``. A
  worker may subscribe to its own task subject and publish its own results
  and progress there, and the bus refuses it everything else.
* **Permanent** means that no row of the log can be changed or deleted
  through the database, and that every message is logged before it changes
  the ephemeral state or is delivered. Wiping the Redis cluster loses
  nothing that the log cannot restore.
* **Stalled** means the task has reported no progress for ``STALL_AFTER``
  seconds, whether its worker is dead or alive and stuck.
* **Closing the loop** means a gap is closed only by a re-scan made after the
  patch was applied, from outside and from every host that needs the port. A
  patch that did not work sends the gap round again.
* **Isolated** means what ``confine`` refuses, listed above.

Not built:

* **Kubernetes, Docker and gRPC**, and the React and Three.js frontend with
  its Express, Apollo and Envoy gateway.
* **The Content and Operations supervisors.** The architecture counts seven
  domains, and the agent table names supervisors for five.
* **The other 39 of the 59 agents** the source counts and does not name.
* **The GTA 6 and battleground prompts** that the page mentions.
* **A structural design anyone should build.** The frame analysis is linear
  and plane, with assumed loads, for one steel frame per house.

Run it:

    python -m atlas.systems.digital_housing_enterprise_agent_system --blueprint
    python -m atlas.systems.digital_housing_enterprise_agent_system
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import shutil
import socket
import socketserver
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .. import confine as confinement
from ..blueprint import Blueprint
from ..budget import Budget
from ..console import RULE, use_utf8_stdout
from ..model import Risk, Step
from ..policy import Policy
from ..runtime import Atlas
from . import digital_housing_services as services

SEED = 506
STALL_AFTER = 2.0
RUN_LIMIT = 180.0
PLOTS = 6

SUPERVISORS = {"design": "DesignSupervisor (L1)",
               "engineering": "EngineeringSupervisor (L1)",
               "marketing": "MarketingSupervisor (L1)",
               "finance": "FinanceSupervisor (L1)",
               "security": "SecuritySupervisor (L1)"}
#: Each L2 agent's domain, and how many replicas of it run.
WORKERS = {"3DDesigner": ("design", 3), "LayoutGenerator": ("design", 1),
           "EngineeringValidator": ("engineering", 1),
           "RenderOptimiser": ("design", 1),
           "StressAnalyzer": ("engineering", 2),
           "MaterialOptimizer": ("engineering", 1),
           "LeadGen Agent": ("marketing", 1), "Payment Rail": ("finance", 1),
           "AnomalyDetect": ("security", 1),
           "VulnerabilityScanner": ("security", 1),
           "PatchRecommenderAgent": ("security", 1),
           "AnsibleAgent": ("security", 1), "VerifierAgent": ("security", 1)}
ORCHESTRATOR = "Orchestrator (L0)"
SIDECAR = "Self-Healing Agents (L3)"
AGENTS = (ORCHESTRATOR, *SUPERVISORS.values(), *WORKERS, SIDECAR)

#: What each host runs, who needs it, and what the public may reach.
DIAGRAM: dict[str, Any] = {
    "outside": "203.0.113.9",
    "scan_ports": [22, 23, 80, 443, 502, 554, 5432],
    "hosts": {
        "security-desk": {"ip": "10.20.0.5", "services": {}},
        "operations": {"ip": "10.20.0.6", "services": {}},
        "gate-camera": {"ip": "10.20.0.11", "services": {
            "23": {"public": False, "used_by": []},
            "554": {"public": False, "used_by": ["security-desk"]}}},
        "resident-portal": {"ip": "10.20.0.20", "services": {
            "443": {"public": True, "used_by": []}}},
        "payment-api": {"ip": "10.20.0.21", "services": {}},
        "ledger-db": {"ip": "10.20.0.30", "services": {
            "5432": {"public": False, "used_by": ["payment-api"]}}},
        "street-lights": {"ip": "10.20.0.50", "services": {
            "502": {"public": False, "used_by": ["operations"]}}}}}
#: The rules on the hosts when the run starts. The ledger's is a leftover the
#: diagram does not show, and it comes first.
STARTING_RULES = {
    "gate-camera": ["-A INPUT -p tcp ! -s 10.20.0.5 --dport 554 -j DROP"],
    "ledger-db": ["-A INPUT -p tcp --dport 5432 -j ACCEPT"]}


class HousingError(Exception):
    """Base for this system's refusals."""


class Refused(HousingError):
    """A change or a container that is not allowed."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(f"refused: {reason}")


# ---------------------------------------------------------------------------
# Rule 3: the permanent log, and the ephemeral state beside it
# ---------------------------------------------------------------------------

class PermanentLog:
    """Everything that happened, in a table that only takes new rows."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.executescript(
            "PRAGMA synchronous = OFF;"
            "CREATE TABLE records (seq INTEGER PRIMARY KEY, at REAL NOT NULL,"
            " kind TEXT NOT NULL, who TEXT NOT NULL, subject TEXT NOT NULL,"
            " body TEXT NOT NULL);"
            "CREATE TRIGGER no_update BEFORE UPDATE ON records BEGIN "
            "SELECT RAISE(ABORT, 'the log is permanent'); END;"
            "CREATE TRIGGER no_delete BEFORE DELETE ON records BEGIN "
            "SELECT RAISE(ABORT, 'the log is permanent'); END;")

    def record(self, kind: str, who: str, subject: str, body: str) -> float:
        now = time.time()
        with self.lock:
            self.db.execute("INSERT INTO records (at, kind, who, subject, "
                            "body) VALUES (?, ?, ?, ?, ?)",
                            (now, kind, who, subject, body))
            self.db.commit()
        return now

    def rows(self, kind: str | None = None) -> list[dict[str, Any]]:
        with self.lock:
            found = self.db.execute("SELECT seq, at, kind, who, subject, body "
                                    "FROM records ORDER BY seq").fetchall()
        names = ("seq", "at", "kind", "who", "subject", "body")
        return [dict(zip(names, row)) for row in found
                if kind is None or row[2] == kind]

    def close(self) -> None:
        # closed under a thread that writes, SQLite ends the whole program
        with self.lock:
            self.db.close()


class _TcpServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    # Twenty-seven processes call at once as they start. In a queue of five,
    # which is the default, some are never answered.
    request_queue_size = 64
    allow_reuse_address = False

    def __init__(self, owner: Any, handler: type) -> None:
        self.owner = owner
        self.links: set[socket.socket] = set()
        self.errors: list[str] = []
        super().__init__(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(
            target=self.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)
        self.thread.start()

    @property
    def address(self) -> tuple[str, int]:
        return self.server_address[0], self.server_address[1]

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A container that dies mid-message is not this server's error.
        Anything else is, and is kept for the run to fail on."""
        error = sys.exc_info()[1]
        if not isinstance(error, OSError):
            self.errors.append(f"{type(error).__name__}: {error}")

    def stop(self) -> None:
        self.shutdown()
        for link in list(self.links):
            try:
                link.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.server_close()
        self.thread.join(timeout=2)


class _Line(socketserver.StreamRequestHandler):
    disable_nagle_algorithm = True

    def setup(self) -> None:
        super().setup()
        self.server.links.add(self.connection)

    def finish(self) -> None:
        self.server.links.discard(self.connection)
        try:
            super().finish()
        except OSError:
            pass


class _RedisHandler(_Line):
    def handle(self) -> None:
        node: RedisNode = self.server.owner
        while True:
            line = self.rfile.readline()
            if not line.startswith(b"*"):
                return
            args = []
            for _ in range(int(line[1:])):
                size = int(self.rfile.readline()[1:])
                args.append(self.rfile.read(size + 2)[:-2].decode())
            self.wfile.write(self.encode(node.execute(args)))

    def encode(self, value: Any) -> bytes:
        if isinstance(value, services.RedisError):
            return b"-%s\r\n" % str(value).encode()
        if value is None:
            return b"$-1\r\n"
        if isinstance(value, int):
            return b":%d\r\n" % value
        if isinstance(value, list):
            return b"*%d\r\n" % len(value) + b"".join(
                self.encode(item) for item in value)
        if value in ("OK", "PONG"):
            return b"+%s\r\n" % value.encode()
        raw = value.encode()
        return b"$%d\r\n%s\r\n" % (len(raw), raw)


class RedisNode:
    """One node of the cluster: hashes in memory, for its share of slots."""

    def __init__(self, index: int, total: int):
        self.index, self.total = index, total
        self.peers: list[RedisNode] = []
        self.data: dict[str, dict[str, str]] = {}
        self.lock = threading.Lock()
        self.server = _TcpServer(self, _RedisHandler)

    def owner_of(self, key: str) -> tuple[int, RedisNode]:
        number = services.slot(key)
        return number, self.peers[number * self.total // 16384]

    def execute(self, args: list[str]) -> Any:
        name, rest = args[0].upper(), args[1:]
        with self.lock:
            if name == "PING":
                return "PONG"
            if name == "FLUSHALL":
                self.data.clear()
                return "OK"
            if name == "DBSIZE":
                return len(self.data)
            if name not in ("HSET", "HGETALL", "HDEL", "HLEN") or not rest:
                return services.RedisError(f"ERR unknown command '{args[0]}'")
            key = rest[0]
            number, owner = self.owner_of(key)
            if owner is not self:
                host, port = owner.server.address
                return services.RedisError(f"MOVED {number} {host}:{port}")
            if name == "HSET":
                table = self.data.setdefault(key, {})
                fresh = sum(f not in table for f in rest[1::2])
                table.update(zip(rest[1::2], rest[2::2]))
                return fresh
            if name == "HDEL":
                table = self.data.get(key, {})
                gone = sum(table.pop(f, None) is not None for f in rest[1:])
                if not table:
                    self.data.pop(key, None)
                return gone
            table = self.data.get(key, {})
            if name == "HLEN":
                return len(table)
            return [part for pair in table.items() for part in pair]


class RedisCluster:
    def __init__(self, size: int = 3):
        self.nodes = [RedisNode(n, size) for n in range(size)]
        for node in self.nodes:
            node.peers = self.nodes

    @property
    def addresses(self) -> list[tuple[str, int]]:
        return [node.server.address for node in self.nodes]

    def stop(self) -> None:
        for node in self.nodes:
            node.server.stop()


class StateKeeper:
    """Keeps the tasks in flight in Redis, as the log says they stand.

    ``fold`` is the one place that turns a message into state. ``on_message``
    calls it after the message is logged, and ``recover`` calls it over the
    log, so what is recovered cannot be computed another way.
    """

    def __init__(self, log: PermanentLog, cluster: RedisCluster):
        self.log = log
        self.client = services.RedisClient(cluster.addresses)
        self.drill: dict[str, Any] = {}

    @staticmethod
    def key(domain: str) -> str:
        return f"inflight:{{{domain}}}"

    @staticmethod
    def fold(state: dict[str, dict[str, Any]], subject: str,
             body: Mapping[str, Any], at: float) -> str | None:
        """Apply one message; the id of the task it changed, or None."""
        parts = subject.split(".")
        if len(parts) != 4 or parts[1] != "supervisor":
            return None
        kind, name, ident = parts[2], parts[3], body.get("id")
        if kind == "task":
            state[ident] = {"worker": name, "agent": body["agent"],
                            "attempt": body["attempt"], "progress": 0,
                            "changed": at, "params": body["params"]}
            return ident
        if kind == "abandoned":
            return ident if state.pop(ident, None) else None
        task = state.get(ident) if ident else None
        if task is None or task["attempt"] != body.get("attempt") \
                or task["worker"] != name:
            return None
        if kind == "beat" and body["progress"] > task["progress"]:
            task["progress"], task["changed"] = body["progress"], at
            return ident
        if kind == "result":
            del state[ident]
            return ident
        return None

    def snapshot(self, domain: str) -> dict[str, dict[str, Any]]:
        return {ident: json.loads(text) for ident, text in
                self.client.hgetall(self.key(domain)).items()}

    def _store(self, domain: str, state: Mapping[str, Any],
               ident: str) -> None:
        if ident in state:
            self.client.command("HSET", self.key(domain), ident,
                                json.dumps(state[ident]))
        else:
            self.client.command("HDEL", self.key(domain), ident)

    def on_message(self, subject: str, body: dict[str, Any],
                   at: float) -> None:
        """Called by the bus for each message, once it is in the log."""
        domain, _, kind = (subject + "..").split(".")[:3]
        if kind not in ("task", "beat", "result", "abandoned"):
            return
        state = self.snapshot(domain)
        ident = self.fold(state, subject, body, at)
        if ident is not None:
            self._store(domain, state, ident)
        if not self.drill and kind == "task" and len(state) >= 3:
            self.run_drill(domain)

    def recover(self) -> None:
        """Rebuild the ephemeral state from the permanent log alone."""
        states: dict[str, dict[str, dict[str, Any]]] = {}
        for row in self.log.rows("message"):
            domain = row["subject"].split(".")[0]
            self.fold(states.setdefault(domain, {}), row["subject"],
                      json.loads(row["body"]), row["at"])
        for domain, state in states.items():
            for ident in state:
                self._store(domain, state, ident)

    def run_drill(self, domain: str) -> None:
        """Lose the whole cluster with work in flight, and bring it back."""
        before = self.snapshot(domain)
        for node in self.client.nodes:
            self.client.send(node, "FLUSHALL")
        lost = self.snapshot(domain)
        self.recover()
        self.drill = {"domain": domain, "before": before, "lost": lost,
                      "after": self.snapshot(domain)}


# ---------------------------------------------------------------------------
# Rule 2: the bus, and who may say what on it
# ---------------------------------------------------------------------------

def covers(pattern: str, subject: str) -> bool:
    """Whether a NATS pattern allows a subject, or a narrower pattern."""
    allowed, asked = pattern.split("."), subject.split(".")
    for n, token in enumerate(allowed):
        if token == ">":
            return len(asked) > n
        if n >= len(asked):
            return False
        if token == "*":
            if asked[n] == ">":
                return False
        elif token != asked[n]:
            return False
    return len(allowed) == len(asked)


@dataclass
class BusUser:
    password: str
    publish: tuple[str, ...]
    subscribe: tuple[str, ...]


class _BusHandler(_Line):
    """One client connection, speaking the NATS client protocol."""

    def setup(self) -> None:
        super().setup()
        self.user = ""
        self.subscribed: dict[str, str] = {}
        self.write_lock = threading.Lock()

    def send(self, data: bytes) -> None:
        with self.write_lock:
            try:
                self.connection.sendall(data)
            except OSError:
                pass

    def dismiss(self, error: str) -> None:
        """Send a last error, and let the client read it before hanging up.

        Closing a socket with input still unread resets the connection, and
        the client can lose the error. So this side stops sending, and reads
        whatever was on its way until the client closes, for a second.
        """
        self.send(f"-ERR '{error}'\r\n".encode())
        try:
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(1.0)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and self.connection.recv(4096):
                pass
        except OSError:
            pass

    def handle(self) -> None:
        bus: Bus = self.server.owner
        self.send(b"INFO " + json.dumps({
            "server_id": "atlas", "version": "2.10.0", "proto": 1,
            "max_payload": 1 << 20, "auth_required": True}).encode()
            + b"\r\n")
        try:
            while True:
                line = self.rfile.readline()
                if not line:
                    return
                verb, _, rest = line.strip().decode().partition(" ")
                verb = verb.upper()
                if verb == "CONNECT":
                    if not bus.authenticate(self, json.loads(rest)):
                        self.dismiss("Authorization Violation")
                        return
                elif verb == "PING":
                    self.send(b"PONG\r\n")
                    bus.settled(self)
                elif verb == "PONG" or not verb:
                    continue
                elif not self.user:
                    self.dismiss("Authorization Violation")
                    return
                elif verb == "SUB":
                    bus.on_subscribe(self, rest.split())
                elif verb == "UNSUB":
                    self.subscribed.pop(rest.split()[0], None)
                elif verb == "PUB":
                    parts = rest.split()
                    size = int(parts[-1])
                    payload = self.rfile.read(size + 2)[:size]
                    bus.on_publish(self, parts[0], payload)
                else:
                    self.dismiss("Unknown Protocol Operation")
                    return
        except OSError:
            return
        finally:
            bus.leave(self)


class Bus:
    """Routes messages by subject, for users with permission.

    Every message is logged, and folded into the ephemeral state, before any
    subscriber sees it. A refused one is logged too.
    """

    def __init__(self, log: PermanentLog, keeper: StateKeeper):
        self.log = log
        self.keeper = keeper
        self.users: dict[str, BusUser] = {}
        self.clients: list[_BusHandler] = []
        self.ready: dict[str, float] = {}
        self.taps: list[Callable[[str, dict[str, Any]], None]] = []
        self.lock = threading.RLock()
        self.server = _TcpServer(self, _BusHandler)

    def add_user(self, name: str, publish: Iterable[str],
                 subscribe: Iterable[str]) -> str:
        password = secrets.token_hex(16)
        with self.lock:
            self.users[name] = BusUser(password, tuple(publish),
                                       tuple(subscribe))
            self.ready.pop(name, None)
        return password

    def authenticate(self, client: _BusHandler,
                     hello: Mapping[str, Any]) -> bool:
        user = self.users.get(str(hello.get("user")))
        if user is None or not hmac.compare_digest(
                user.password, str(hello.get("pass"))):
            return False
        client.user = str(hello["user"])
        with self.lock:
            self.clients.append(client)
        return True

    def settled(self, client: _BusHandler) -> None:
        """A client that has subscribed and pinged is ready for work."""
        if client.user and (client.subscribed
                            or not self.users[client.user].subscribe):
            self.ready.setdefault(client.user, time.time())

    def leave(self, client: _BusHandler) -> None:
        with self.lock:
            if client in self.clients:
                self.clients.remove(client)

    def on_subscribe(self, client: _BusHandler, parts: list[str]) -> None:
        subject, sid = parts[0], parts[-1]
        if not any(covers(p, subject)
                   for p in self.users[client.user].subscribe):
            self.refuse(client, "Subscription", subject)
            return
        client.subscribed[sid] = subject

    def refuse(self, client: _BusHandler, act: str, subject: str) -> None:
        self.log.record("refused", client.user, subject, act)
        client.send(f"-ERR 'Permissions Violation for {act} "
                    f"to \"{subject}\"'\r\n".encode())

    def on_publish(self, client: _BusHandler, subject: str,
                   payload: bytes) -> None:
        if not any(covers(p, subject)
                   for p in self.users[client.user].publish):
            self.refuse(client, "Publish", subject)
            return
        body = json.loads(payload)
        with self.lock:
            at = self.log.record("message", client.user, subject,
                                 payload.decode())
            self.keeper.on_message(subject, body, at)
            for other in self.clients:
                for sid, pattern in list(other.subscribed.items()):
                    if covers(pattern, subject):
                        other.send(f"MSG {subject} {sid} {len(payload)}\r\n"
                                   .encode() + payload + b"\r\n")
            for tap in self.taps:
                tap(subject, body)


# ---------------------------------------------------------------------------
# Rule 1: critical changes, and the two places that apply them
# ---------------------------------------------------------------------------

class Approvals:
    """Checks the orchestrator's signature on a change, once."""

    def __init__(self, key: bytes, log: PermanentLog):
        self.key = key
        self.log = log
        self.used: set[str] = set()
        self.lock = threading.Lock()

    def spend(self, kind: str, change: Mapping[str, Any],
              approval: Any) -> None:
        """Use up an approval of exactly this change, or raise Refused."""
        try:
            if not isinstance(approval, dict):
                raise Refused("no approval from the orchestrator")
            ident = str(approval.get("id"))
            wanted = services.approval_signature(
                self.key, ident, str(approval.get("kind")),
                str(approval.get("digest")))
            if not hmac.compare_digest(wanted,
                                       str(approval.get("signature"))):
                raise Refused("the approval is not the orchestrator's")
            if approval.get("kind") != kind \
                    or approval.get("digest") != services.digest(change):
                raise Refused("the approval is for another change")
            with self.lock:
                if ident in self.used:
                    raise Refused("the approval has been used")
                self.used.add(ident)
        except Refused as exc:
            self.log.record("change-refused", kind, exc.reason,
                            json.dumps(change))
            raise
        self.log.record("change-applied", kind, ident, json.dumps(change))


class _SocietyHandler(_Line):
    def handle(self) -> None:
        society: SocietyNetwork = self.server.owner
        line = self.rfile.readline()
        if not line:
            return
        request = json.loads(line)
        try:
            if request["op"] == "connect":
                reply = society.connect(request["source"], request["host"],
                                        request["port"])
            elif request["op"] == "apply":
                reply = society.apply(request["patch"],
                                      request.get("approval"))
            else:
                raise Refused("no such operation")
        except Refused as exc:
            reply = {"error": exc.reason}
        self.wfile.write(json.dumps(reply).encode() + b"\n")


class SocietyNetwork:
    """The society's hosts, each behind its own iptables rules."""

    def __init__(self, diagram: Mapping[str, Any],
                 rules: Mapping[str, list[str]], approvals: Approvals):
        self.hosts = diagram["hosts"]
        self.rules = {name: list(rules.get(name, [])) for name in self.hosts}
        self.approvals = approvals
        self.revision = 0
        self.lock = threading.Lock()
        self.server = _TcpServer(self, _SocietyHandler)

    def connect(self, source: str, host: str, port: int) -> dict[str, Any]:
        with self.lock:
            entry = self.hosts.get(host)
            if entry is None:
                raise Refused(f"no host {host}")
            if services.verdict(self.rules[host], source, port) == "DROP":
                state = "filtered"
            else:
                state = "open" if str(port) in entry["services"] else "closed"
            return {"state": state, "revision": self.revision}

    def apply(self, patch: Mapping[str, Any], approval: Any,
              ) -> dict[str, Any]:
        """Change a host's rules, on the orchestrator's approval only."""
        self.approvals.spend("patch", patch, approval)
        with self.lock:
            host = patch["host"]
            try:
                self.rules[host] = services.amend(self.rules[host],
                                                  patch["rule"])
            except (KeyError, ValueError) as exc:
                raise Refused(str(exc)) from exc
            self.revision += 1
            return {"revision": self.revision}


class _HttpServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64


class _ObjectHandler(BaseHTTPRequestHandler):
    def reply(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        store: ObjectStore = self.server.owner  # type: ignore[attr-defined]
        found = store.items.get(self.path[1:])
        if found is None:
            self.reply(404, json.dumps({"error": "no such object"}).encode())
        else:
            self.reply(200, found)

    def do_PUT(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        store: ObjectStore = self.server.owner  # type: ignore[attr-defined]
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            store.put(self.path[1:], body,
                      json.loads(self.headers.get("X-Approval") or "null"))
        except (Refused, ValueError) as exc:
            reason = exc.reason if isinstance(exc, Refused) else str(exc)
            self.reply(403, json.dumps({"error": reason}).encode())
        else:
            self.reply(200, b"{}")

    def log_message(self, *args: Any) -> None:
        pass


class ObjectStore:
    """Objects by path. ``construction/`` takes only approved releases."""

    def __init__(self, approvals: Approvals):
        self.items: dict[str, bytes] = {}
        self.approvals = approvals
        self.httpd = _HttpServer(("127.0.0.1", 0), _ObjectHandler)
        self.httpd.owner = self  # type: ignore[attr-defined]
        self.address = ("127.0.0.1", self.httpd.server_address[1])
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)
        self.thread.start()

    def put(self, path: str, body: bytes, approval: Any) -> None:
        if not re.fullmatch(r"(designs|gallery|construction)/[\w.-]+", path):
            raise Refused(f"no such bucket for {path}")
        if path.startswith("construction/"):
            release = json.loads(body)
            if path != f"construction/{release.get('house')}.json":
                raise Refused("the release names another house")
            self.approvals.spend("construction", release, approval)
        self.items[path] = body

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


# ---------------------------------------------------------------------------
# Rule 6: images, containers and the control plane
# ---------------------------------------------------------------------------

@dataclass
class Container:
    """One running agent, and what it was started with."""

    name: str
    agent: str
    domain: str | None
    config: dict[str, Any]
    process: subprocess.Popen | None = None
    log_file: Any = None
    starts: int = 0
    pids: list[int] = field(default_factory=list)


def slug(agent: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", agent.lower()).strip("-")


class ControlPlane:
    """Builds images, starts containers from them, and keeps them running."""

    def __init__(self, root: Path, bus: Bus, log: PermanentLog,
                 endpoints: Mapping[str, Any]):
        self.root = root
        self.bus = bus
        self.log = log
        self.endpoints = dict(endpoints)
        self.digests: dict[str, str] = {}
        self.containers: dict[str, Container] = {}
        self.stopping = False
        self.lock = threading.RLock()
        self.replacements: list[str] = []
        self.restarts: list[str] = []
        self.watcher = threading.Thread(target=self._watch, daemon=True)
        bus.taps.append(self.on_message)

    # -- images -----------------------------------------------------------

    def image_path(self, agent: str) -> Path:
        return self.root / "images" / slug(agent)

    @staticmethod
    def image_digest(folder: Path) -> str:
        total = hashlib.sha256()
        for path in sorted(folder.iterdir()):
            total.update(path.name.encode() + b"\0"
                         + hashlib.sha256(path.read_bytes()).digest())
        return total.hexdigest()

    def build_image(self, agent: str) -> str:
        """The service file, what confines it, and the one agent it runs."""
        folder = self.image_path(agent)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "service.py").write_bytes(
            Path(services.__file__).read_bytes())
        (folder / "confine.py").write_bytes(
            Path(confinement.__file__).read_bytes())
        (folder / "image.json").write_text(json.dumps({"agent": agent}),
                                           encoding="utf-8")
        self.digests[agent] = self.image_digest(folder)
        self.log.record("image", agent, slug(agent), self.digests[agent])
        return self.digests[agent]

    # -- containers -------------------------------------------------------

    def permissions(self, name: str, agent: str, domain: str | None,
                    ) -> tuple[list[str], list[str]]:
        """What a container may publish and subscribe to, by its level."""
        if agent == ORCHESTRATOR:
            return (["*.supervisor.order", "*.supervisor.decision",
                     "orchestrator.done"],
                    ["orchestrator.brief", "orchestrator.report.*",
                     "orchestrator.request.*"])
        mine = f"{domain}.supervisor"
        if agent in SUPERVISORS.values():
            return ([f"{mine}.task.*", f"{mine}.gap",
                     f"orchestrator.report.{domain}",
                     f"orchestrator.request.{domain}"], [f"{mine}.>"])
        if agent == SIDECAR:
            return ([f"{mine}.task.*", f"{mine}.reassigned.{name}",
                     f"{mine}.replace.{name}", f"{mine}.confirmed.{name}",
                     f"{mine}.abandoned.{name}"],
                    [f"{mine}.gap"] if domain == "security" else [])
        return ([f"{mine}.result.{name}", f"{mine}.beat.{name}"],
                [f"{mine}.task.{name}"])

    def launch(self, name: str, agent: str, domain: str | None = None,
               networks: Iterable[str] = (), **config: Any) -> Container:
        """Start a container that may connect to the bus and ``networks``."""
        config.update(name=name, agent=agent, domain=domain,
                      bus=self.bus.server.address)
        allowed = [self.bus.server.address]
        for network in networks:
            config[network] = self.endpoints[network]
            allowed += (self.endpoints[network] if network == "redis"
                        else [self.endpoints[network]])
        config["allowed"] = allowed
        container = Container(name, agent, domain, config)
        with self.lock:
            self.containers[name] = container
            self._start(container)
        return container

    def _start(self, container: Container) -> None:
        folder = self.image_path(container.agent)
        if self.image_digest(folder) != self.digests.get(container.agent):
            raise Refused(f"the {container.agent} image is not the one that "
                          f"was built")
        workspace = self.root / "containers" / container.name
        workspace.mkdir(parents=True, exist_ok=True)
        publish, subscribe = self.permissions(
            container.name, container.agent, container.domain)
        password = self.bus.add_user(container.name, publish, subscribe)
        if container.log_file is None:
            container.log_file = open(workspace.with_suffix(".log"), "ab")
        #: Windows needs these two to open a socket. Nothing else is passed.
        environment = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR")
                       if k in os.environ}
        process = subprocess.Popen(
            # -B, or importing confine.py would write a cache into the image.
            [sys.executable, "-I", "-S", "-B", str(folder / "service.py")],
            stdin=subprocess.PIPE, stdout=container.log_file,
            stderr=container.log_file, cwd=str(workspace), env=environment)
        assert process.stdin is not None
        try:
            process.stdin.write(json.dumps(
                {**container.config, "password": password}).encode() + b"\n")
            process.stdin.close()
        except OSError:                    # it died at once; the watcher sees
            pass
        container.process = process
        container.starts += 1
        container.pids.append(process.pid)
        self.log.record("started", container.name, container.agent,
                        str(process.pid))

    def wait_ready(self, names: Iterable[str], timeout: float = 60.0) -> None:
        deadline = time.monotonic() + timeout
        waiting = set(names)
        while waiting:
            waiting -= set(self.bus.ready)
            for name in waiting:
                container = self.containers[name]
                code = (container.process.poll() if container.process
                        else None)
                if code is not None and not self.watcher.is_alive():
                    raise HousingError(f"{name} exited with code {code} as it "
                                       f"started: {self.last_words(name)}")
            if waiting and time.monotonic() > deadline:
                raise HousingError(f"never became ready: "
                                   f"{', '.join(sorted(waiting))}")
            time.sleep(0.01)

    def last_words(self, name: str) -> str:
        """The last line a container wrote to its log."""
        path = self.root / "containers" / f"{name}.log"
        lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
        return next((line for line in reversed(lines) if line.strip()), "")

    def _kill(self, container: Container) -> None:
        if container.process is not None:
            container.process.kill()
            container.process.wait(timeout=20)

    def on_message(self, subject: str, body: Mapping[str, Any]) -> None:
        """A side-car asked for a stalled container to be replaced."""
        if ".supervisor.replace." in subject:
            threading.Thread(target=self.replace, daemon=True,
                             args=(body["container"], body["since"])).start()

    def replace(self, name: str, since: float) -> None:
        with self.lock:
            container = self.containers[name]
            if self.stopping or self.bus.ready.get(name, 0.0) > since:
                return                     # already a new one
            self._kill(container)
            container.config.pop("fault", None)
            self.log.record("replaced", name, container.agent, "")
            self.replacements.append(name)
            self._start(container)

    def _watch(self) -> None:
        """Restart any container whose process ends by itself."""
        while not self.stopping:
            with self.lock:
                for container in list(self.containers.values()):
                    code = (container.process.poll()
                            if container.process else None)
                    if code is None or self.stopping:
                        continue
                    self.log.record("exited", container.name,
                                    container.agent, str(code))
                    container.config.pop("fault", None)
                    self.restarts.append(container.name)
                    self._start(container)
            time.sleep(0.05)

    def stop(self) -> None:
        self.stopping = True
        with self.lock:
            for container in self.containers.values():
                if container.process is not None:
                    container.process.kill()
            for container in self.containers.values():
                if container.process is not None:
                    container.process.wait(timeout=20)
                if container.log_file is not None:
                    container.log_file.close()
        if self.watcher.is_alive():
            self.watcher.join(timeout=5)


# ---------------------------------------------------------------------------
# The enterprise, assembled
# ---------------------------------------------------------------------------

class Enterprise:
    """Everything the containers run on, and the containers."""

    def __init__(self, root: Path, seed: int = SEED,
                 stall_after: float = STALL_AFTER):
        self.root = root
        self.seed = seed
        self.stall_after = stall_after
        self.key = secrets.token_bytes(32)
        database = root / "log.db"
        if database.exists():
            database.unlink()
        self.log = PermanentLog(database)
        self.cluster = RedisCluster()
        self.keeper = StateKeeper(self.log, self.cluster)
        self.bus = Bus(self.log, self.keeper)
        self.approvals = Approvals(self.key, self.log)
        self.society = SocietyNetwork(DIAGRAM, STARTING_RULES, self.approvals)
        self.objects = ObjectStore(self.approvals)
        self.control = ControlPlane(root, self.bus, self.log, {
            "redis": self.cluster.addresses, "objects": self.objects.address,
            "society": self.society.server.address})
        self.outcome: dict[str, Any] | None = None
        self.finished = threading.Event()
        self.bus.taps.append(self.on_message)

    def on_message(self, subject: str, body: dict[str, Any]) -> None:
        if subject == "orchestrator.done":
            self.outcome = body
            self.finished.set()

    @staticmethod
    def names(agent: str) -> list[str]:
        """The containers that run an agent."""
        if agent == ORCHESTRATOR:
            return ["orchestrator"]
        if agent == SIDECAR:
            return [f"{domain}-sidecar" for domain in SUPERVISORS]
        if agent in WORKERS:
            return [f"{slug(agent)}-{n + 1}"
                    for n in range(WORKERS[agent][1])]
        domain = next(d for d, a in SUPERVISORS.items() if a == agent)
        return [f"{domain}-supervisor"]

    def workers_of(self, domain: str) -> dict[str, list[str]]:
        return {agent: self.names(agent) for agent, (home, _)
                in WORKERS.items() if home == domain}

    def start(self, faults: Mapping[str, Mapping[str, int]] | None = None,
              ) -> None:
        """Conductors first, so that no worker reports to an empty room."""
        faults = dict(faults or {})
        for agent in AGENTS:
            self.control.build_image(agent)
        launch = self.control.launch
        launch("orchestrator", ORCHESTRATOR, approval_key=self.key.hex(),
               diagram=DIAGRAM)
        for domain, agent in SUPERVISORS.items():
            launch(f"{domain}-supervisor", agent, domain,
                   workers=self.workers_of(domain))
        self.control.wait_ready(["orchestrator"] + [
            f"{domain}-supervisor" for domain in SUPERVISORS])
        for domain in SUPERVISORS:
            networks = ["redis"] + (["society"] if domain == "security"
                                    else [])
            launch(f"{domain}-sidecar", SIDECAR, domain, networks,
                   workers=self.workers_of(domain), diagram=DIAGRAM,
                   stall_after=self.stall_after)
        needs = {"3DDesigner": ["objects"],
                 "EngineeringValidator": ["objects"],
                 "RenderOptimiser": ["objects"],
                 "MaterialOptimizer": ["objects"],
                 "VulnerabilityScanner": ["society"],
                 "AnsibleAgent": ["society"], "VerifierAgent": ["society"]}
        for agent, (domain, _) in WORKERS.items():
            extra = {"diagram": DIAGRAM} if domain == "security" else {}
            for name in self.names(agent):
                launch(name, agent, domain, needs.get(agent, []),
                       fault=faults.get(name), **extra)
        self.control.wait_ready(self.control.containers)
        self.control.watcher.start()

    def client(self, name: str, publish: Iterable[str],
               subscribe: Iterable[str] = ()) -> services.NatsClient:
        """A bus connection for the people outside the containers."""
        password = self.bus.add_user(name, publish, subscribe)
        return services.NatsClient(self.bus.server.address, name, password)

    def commission(self, brief: Mapping[str, Any],
                   limit: float = RUN_LIMIT) -> dict[str, Any]:
        """Hand the orchestrator a brief and wait for the society."""
        owner = self.client("owner", ["orchestrator.brief"])
        try:
            owner.publish("orchestrator.brief", dict(brief))
            owner.flush()
            if not self.finished.wait(limit):
                raise HousingError("the brief was not finished in time")
        finally:
            owner.close()
        assert self.outcome is not None
        if self.outcome["error"]:
            raise HousingError(self.outcome["error"])
        return self.outcome["output"]

    def stop(self) -> None:
        self.control.stop()
        self.bus.server.stop()
        self.society.server.stop()
        self.objects.stop()
        self.keeper.client.close()
        self.cluster.stop()
        self.log.close()


def brief_for(seed: int, plots: int = PLOTS) -> dict[str, Any]:
    """The society to build, who has asked about it, and its history."""
    rng = random.Random(f"brief/{seed}")
    leads = [{"id": f"L{n + 1:02d}", "budget": rng.randrange(14, 70) * 10 ** 6,
              "bedrooms": rng.choice([2, 2, 4, 4, 6]),
              "months": rng.randrange(0, 13), "visited": rng.random() < 0.4,
              "referral": rng.random() < 0.3} for n in range(24)]
    events = [{"id": f"pay-{n:02d}", "kind": "payment",
               "value": round(rng.gauss(90_000, 9_000))} for n in range(40)]
    events += [{"id": f"gate-{n:02d}", "kind": "gate entries",
                "value": round(rng.gauss(55, 6))} for n in range(48)]
    events[17]["value"] = 3_400_000
    events[40 + 31]["value"] = 412
    return {"plots": plots, "seed": seed, "leads": leads, "events": events,
            "render_down": ["render-3"]}


PLANTED = ["gate-31", "pay-17"]
#: Two containers go wrong on purpose: one hangs, and one dies.
FAULTS = {"3ddesigner-2": {"hang_on": 1}, "stressanalyzer-1": {"exit_on": 2}}


def policy_for(root: Path) -> Policy:
    return Policy(risk_ceiling=Risk.HIGH, approval_at=Risk.HIGH,
                  workspace=root)


def build(app: Enterprise, atlas: Atlas) -> Atlas:
    """The 20 catalogued agents as workers. Each one's tool reports what its
    containers did, read from the permanent log."""

    def reporter(agent: str) -> Callable[[], dict[str, Any]]:
        def report() -> dict[str, Any]:
            names = set(app.names(agent))
            sent = [row for row in app.log.rows("message")
                    if row["who"] in names]
            return {"containers": len(names), "messages": len(sent)}
        return report

    for agent in AGENTS:
        capability = slug(agent)
        atlas.tool(f"report-{capability}", reporter(agent), risk=Risk.LOW,
                   capabilities=capability)
        atlas.worker(agent, capability=capability, max_retries=0)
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
    bp = Blueprint("Digital Housing Enterprise outcomes", width=66)
    bp.declare(
        # the society
        "every house is modelled, checked and released for construction",
        "the society is drawn, and its model is a valid glTF file",
        "every shard is drawn although one render node is down",
        "buyers get homes they can afford, one each",
        "each deposit is posted once and the ledger sums to zero",
        "the two planted anomalies are flagged and nothing else is",
        # rule 6
        "every agent runs in a process of its own",
        "each container starts from the image that was built for it",
        "an altered image is refused",
        "a container cannot read or write outside itself",
        "a container cannot connect outside its network",
        "a container cannot start a process or load native code",
        "a container does not see the host's environment",
        # rule 2
        "every message on the bus kept to its sender's subjects",
        "a worker cannot give work to another domain",
        "a worker cannot listen to another domain or the orchestrator",
        "a worker cannot report in another worker's name",
        "a wrong password is refused",
        # rule 1
        "the orchestrator refuses a patch that cuts off the ledger",
        "the orchestrator refuses steel the wind would overload",
        "every critical change applied was approved first",
        "a patch with no approval is refused",
        "an approval for one patch does not cover another",
        "an approval works once",
        "construction refuses a release nobody approved",
        # rule 5
        "every gap is closed by a re-scan made after its patch",
        "a patch that did not work is caught and sent round again",
        "the hosts that need a port keep it",
        # rule 4
        "a designer that hangs has its task moved to a replica",
        "an analyser that dies has its task finished by another",
        "the stalled containers are replaced",
        "every task is counted once, however often it was tried",
        # rule 3
        "the log holds every message, and refuses change and deletion",
        "Redis is wiped with work in flight, and the log restores it",
        "the ephemeral state is empty once the work is done",
        # runtime
        "no message broke the bus, the cluster or the network",
        "the 20 agents are wired as Atlas workers and reached",
    )
    return bp


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace", type=Path,
                        default=Path(".digital-housing-run"))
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


def _run(bp: Blueprint, root: Path, seed: int) -> int:
    print(RULE)
    print("Digital Housing Enterprise  (agent-atlas, 2026-05-06)")
    print(RULE)
    for name in ("images", "containers"):
        shutil.rmtree(root / name, ignore_errors=True)
    app = Enterprise(root, seed)
    atlas = Atlas(workspace=root, policy=policy_for(root), echo=False,
                  budget=Budget(max_steps=60, max_tool_calls=60))
    try:
        brief = brief_for(seed)
        app.start(FAULTS)
        print(f"workspace : {root}")
        print(f"containers: {len(app.control.containers)} processes for "
              f"{len(AGENTS)} agents")
        print("6 governance rules, all enforced here")
        society = app.commission(brief)
        _society(bp, app, brief, society)
        _containers(bp, app)
        _changes(bp, app, society)
        _healing(bp, app, society)
        _state(bp, app)
        _section("The runtime")
        servers = [app.bus.server, app.society.server,
                   *(node.server for node in app.cluster.nodes)]
        broken = [error for server in servers for error in server.errors]
        bp.hold("no message broke the bus, the cluster or the network",
                not broken and len(servers) == 5,
                broken[0] if broken else f"{len(servers)} servers")
        build(app, atlas)
        outputs = {agent: _work(atlas, slug(agent), f"report-{slug(agent)}",
                                {}) for agent in AGENTS}
        actors = {row["actor"] for row in atlas.audit.tail(1000)}
        for agent, output in outputs.items():
            print(f"  {agent:<27} {json.dumps(output)}")
        bp.hold("the 20 agents are wired as Atlas workers and reached",
                tuple(atlas._workers) == AGENTS
                and all(agent in actors for agent in AGENTS)
                and all(o.get("messages") for o in outputs.values()),
                f"{len(outputs)} agents, every one of them spoke")
        print()
        return bp.report(trailer=(
            f"the society : {root / 'society.png'}",
            f"its 3D model: {root / 'society.glb'}",
        ))
    finally:
        atlas.close()
        app.stop()


def _society(bp: Blueprint, app: Enterprise, brief: Mapping[str, Any],
             society: Mapping[str, Any]) -> None:
    _section("The society")
    houses = society["houses"]
    certified = {c["house"]: c for c in society["certified"]}
    for house in houses:
        done = certified[house["id"]]
        _, _, w, d = house["footprint"]
        print(f"  {house['id']}  {w:4.1f} x {d:4.1f} m, {house['floors']} "
              f"floor(s), {done['section']}  sway "
              f"{done['stress']['drift']:.0%} of limit, "
              f"Rs {services.price_of(house):,}")
    released = [p for p in app.objects.items if p.startswith("construction/")]
    bp.hold("every house is modelled, checked and released for construction",
            len(houses) == brief["plots"] == len(released)
            and all(certified[h["id"]]["stress"]["strength"] <= 1
                    and certified[h["id"]]["stress"]["drift"] <= 1
                    for h in houses),
            f"{len(released)} releases")
    picture = society["picture"]
    image = app.objects.items[picture["picture"]]
    model = app.objects.items[picture["model"]]
    (app.root / "society.png").write_bytes(image)
    (app.root / "society.glb").write_bytes(model)
    parts = services.from_glb(model)
    bp.hold("the society is drawn, and its model is a valid glTF file",
            hashlib.sha256(image).hexdigest() == picture["sha"]
            and image[:4] == b"\x89PNG" and len(parts) > 100
            and all(services.watertight(p) for p in parts),
            f"{len(image) // 1024} KB picture, {len(parts)} closed solids")
    shards = sorted(n for band in picture["placed"].values() for n in band)
    bp.hold("every shard is drawn although one render node is down",
            shards == list(range(services.SHARDS))
            and brief["render_down"][0] not in picture["placed"],
            f"{len(shards)} shards on {len(picture['placed'])} nodes")
    skipped = 1 - picture["drawn"] / picture["whole"]
    print(f"  drawn with {skipped:.0%} of the triangle tests skipped")
    sold = society["sold"]
    leads = {lead["id"]: lead for lead in brief["leads"]}
    print(f"  sold: {', '.join(s['house'] + ' to ' + s['lead'] for s in sold)}")
    bp.hold("buyers get homes they can afford, one each",
            len(sold) > 0 and all(s["price"] <= leads[s["lead"]]["budget"]
                                  for s in sold)
            and len({s["house"] for s in sold}) == len(sold)
            == len({s["lead"] for s in sold}),
            f"{len(sold)} of {len(houses)} homes reserved")
    paid = society["payments"]
    states = [o["status"] for o in paid["outcomes"]]
    bp.hold("each deposit is posted once and the ledger sums to zero",
            states.count("posted") == len(sold)
            and states.count("repeat") == 1 and states.count("refused") == 1
            and sum(e["amount"] for e in paid["ledger"]) == 0
            and len(paid["ledger"]) == 2 * len(sold),
            f"{states.count('posted')} posted, 1 repeat, 1 altered")
    bp.hold("the two planted anomalies are flagged and nothing else is",
            sorted(society["flagged"]) == PLANTED,
            ", ".join(society["flagged"]))


def _containers(bp: Blueprint, app: Enterprise) -> None:
    _section("Rules 2 and 6: isolated containers, and their subjects")
    control = app.control
    pids = {c.process.pid for c in control.containers.values() if c.process}
    agents = {c.agent for c in control.containers.values()}
    bp.hold("every agent runs in a process of its own",
            len(pids) == len(control.containers) and os.getpid() not in pids
            and agents == set(AGENTS),
            f"{len(pids)} processes, {len(agents)} agents")
    built = {row["who"]: row["body"] for row in app.log.rows("image")}
    bp.hold("each container starts from the image that was built for it",
            all(control.image_digest(control.image_path(agent)) == built[agent]
                for agent in agents),
            f"{len(built)} images, digests unchanged")

    host = app.root / "host-secret.txt"
    host.write_text("only the host reads this", encoding="utf-8")
    outsider = socket.create_server(("127.0.0.1", 0))
    os.environ["ATLAS_HOST_MARK"] = "set"
    try:
        control.build_image("Probe")
        control.launch(
            "marketing-probe", "Probe", "marketing", ["objects"])
        control.wait_ready(["marketing-probe"])
        owner = app.client("inspector", ["marketing.supervisor.task.*"])
        attempts = [
            ["own write", "write", "notes.txt"],
            ["host read", "read", str(host)],
            ["host write", "write", str(app.root / "planted.txt")],
            ["other container", "read",
             str(control.image_path(ORCHESTRATOR) / "image.json")],
            ["own network", "connect", list(app.objects.address)],
            ["other network", "connect", list(outsider.getsockname())],
            ["redis", "connect", list(app.cluster.addresses[0])],
            ["process", "spawn", None], ["shell", "shell", None],
            ["native", "native", None],
            ["environment", "environment", "ATLAS_HOST_MARK"],
            ["finance task", "publish",
             "finance.supervisor.task.payment-rail-1"],
            ["other worker", "publish",
             "marketing.supervisor.result.leadgen-agent-1"],
            ["finance ear", "subscribe", "finance.supervisor.>"],
            ["root ear", "subscribe", "orchestrator.>"]]
        found: dict[str, Any] = {}
        answered = threading.Event()

        def listen(subject: str, body: dict[str, Any]) -> None:
            if subject == "marketing.supervisor.result.marketing-probe":
                found.update(body.get("output") or {"error": body})
                answered.set()

        app.bus.taps.append(listen)
        owner.publish("marketing.supervisor.task.marketing-probe",
                      {"id": "probe-1", "agent": "Probe", "attempt": 1,
                       "params": {"attempts": attempts}})
        owner.flush()
        answered.wait(30)
        owner.close()
    finally:
        del os.environ["ATLAS_HOST_MARK"]
        outsider.close()
    for name, outcome in found.items():
        print(f"  {name:<16} "
              f"{outcome.replace('PermissionError: container: ', '')[:54]}")

    def refused(name: str, word: str) -> bool:
        return word in found.get(name, "")

    bp.hold("a container cannot read or write outside itself",
            found.get("own write") == "wrote"
            and refused("host read", "read outside")
            and refused("host write", "write outside")
            and refused("other container", "read outside")
            and not (app.root / "planted.txt").exists(),
            "its own workspace only")
    bp.hold("a container cannot connect outside its network",
            found.get("own network") == "connected"
            and refused("other network", "outside its network")
            and refused("redis", "outside its network"),
            "the bus and the object store, nothing else")
    bp.hold("a container cannot start a process or load native code",
            refused("process", "refused") and refused("native", "refused")
            and refused("shell", "os.system refused"),
            "a child, a shell and ctypes, all refused")
    bp.hold("a container does not see the host's environment",
            found.get("environment") == "not there", "the mark is not there")
    bp.hold("a worker cannot give work to another domain",
            refused("finance task", "Permissions Violation for Publish"),
            found.get("finance task", "")[:44])
    bp.hold("a worker cannot listen to another domain or the orchestrator",
            refused("finance ear", "Permissions Violation for Subscription")
            and refused("root ear", "Permissions Violation for Subscription"),
            "both refused")
    bp.hold("a worker cannot report in another worker's name",
            refused("other worker", "Permissions Violation for Publish"),
            "its own name only")
    strays = [row for row in app.log.rows("message")
              if row["who"] in control.containers
              and not any(covers(p, row["subject"]) for p in
                          control.permissions(
                              row["who"], control.containers[row["who"]].agent,
                              control.containers[row["who"]].domain)[0])]
    spoken = {row["who"] for row in app.log.rows("message")}
    bp.hold("every message on the bus kept to its sender's subjects",
            not strays and len(spoken) >= len(control.containers),
            f"{len(app.log.rows('message'))} messages, "
            f"{len(app.log.rows('refused'))} refused")
    try:
        services.NatsClient(app.bus.server.address, "orchestrator", "guess")
        entered = "connected"
    except services.BusClosed as exc:
        entered = str(exc)
    bp.hold("a wrong password is refused", entered == "Authorization Violation",
            entered)
    image = control.image_path("Probe") / "service.py"
    image.write_bytes(image.read_bytes() + b"\n# altered\n")
    try:
        control.launch("altered-probe", "Probe", "marketing")
        started = "started"
    except Refused as exc:
        started = exc.reason
        control.containers.pop("altered-probe", None)
    bp.hold("an altered image is refused", "not the one" in started,
            started[:44])


def _changes(bp: Blueprint, app: Enterprise,
             society: Mapping[str, Any]) -> None:
    _section("Rules 1 and 5: approval first, and a re-scan after")
    gaps = society["gaps"]
    for gap in gaps:
        print(f"  {gap['host']}:{gap['port']} - {gap['state']}")
        for step in gap["history"]:
            state = ("refused" if step["refused"] else
                     "closed" if step["closed"] else "not fixed")
            print(f"    {step['rule']:<58} {state}"
                  + (f": {step['reason']}" if step["reason"] else ""))
    history = [step for gap in gaps for step in gap["history"]]
    bp.hold("the orchestrator refuses a patch that cuts off the ledger",
            any(step["refused"] and "payment-api" in step["reason"]
                for step in history),
            next((s["reason"] for s in history if s["refused"]), ""))
    stiffened = [c for c in society["certified"] if c["refused"]]
    for house in stiffened:
        print(f"  {house['house']}: {' -> '.join(house['tried'])}: "
              f"{house['refused'][0]}")
    bp.hold("the orchestrator refuses steel the wind would overload",
            len(stiffened) > 0
            and all(len(c["tried"]) > len(c["refused"]) > 0
                    and any(word in c["refused"][0]
                            for word in ("stressed", "sways"))
                    for c in stiffened),
            f"{len(stiffened)} of {len(society['certified'])} houses given "
            f"heavier steel")
    signed: dict[str, int] = {}
    for row in app.log.rows("message"):
        if row["subject"].endswith(".supervisor.decision"):
            body = json.loads(row["body"])
            if body["approved"]:
                signed[body["approval"]["id"]] = row["seq"]
    applied = app.log.rows("change-applied")
    bp.hold("every critical change applied was approved first",
            len(applied) > 0
            and all(signed.get(row["subject"], row["seq"]) < row["seq"]
                    for row in applied)
            and len(applied) == app.society.revision
            + len(society["certified"]),
            f"{len(applied)} changes, {len(signed)} approvals")

    link = services.SocietyLink(app.society.server.address)
    before = app.society.revision
    patch = {"host": "resident-portal",
             "rule": "-I INPUT -p tcp --dport 443 -j DROP"}
    bare = link.ask(op="apply", patch=patch)
    spent = next(json.loads(row["body"]) for row in app.log.rows("message")
                 if row["subject"] == "security.supervisor.decision"
                 and json.loads(row["body"])["approved"])
    swapped = link.ask(op="apply", patch=patch, approval=spent["approval"])
    original = next(json.loads(row["body"]) for row in applied
                    if row["subject"] == spent["approval"]["id"])
    again = link.ask(op="apply", patch=original, approval=spent["approval"])
    for name, reply in (("no approval", bare), ("another patch", swapped),
                        ("used again", again)):
        print(f"  {name:<14} {reply.get('error')}")
    unmoved = app.society.revision == before
    bp.hold("a patch with no approval is refused",
            bare.get("error") == "no approval from the orchestrator"
            and unmoved, "the portal stays open")
    bp.hold("an approval for one patch does not cover another",
            swapped.get("error") == "the approval is for another change"
            and unmoved, str(swapped.get("error")))
    bp.hold("an approval works once",
            again.get("error") == "the approval has been used" and unmoved,
            str(again.get("error")))
    store = services.Objects(app.objects.address)
    try:
        store.put("construction/H99.json", b'{"house": "H99"}')
        built = "released"
    except ValueError as exc:
        built = str(exc)
    bp.hold("construction refuses a release nobody approved",
            built == "no approval from the orchestrator"
            and "construction/H99.json" not in app.objects.items, built)

    last = [gap["history"][-1] for gap in gaps if gap["history"]]
    outside = [link.probe(DIAGRAM["outside"], g["host"], g["port"])["state"]
               for g in gaps]
    bp.hold("every gap is closed by a re-scan made after its patch",
            len(last) == len(gaps) == 3
            and all(g["state"] == "closed" for g in gaps)
            and all(s["scanned"] >= s["applied"] for s in last)
            and outside == ["filtered"] * len(gaps),
            f"{len(gaps)} gaps, all filtered from outside")
    missed = [step for step in history
              if not step["refused"] and not step["closed"]]
    bp.hold("a patch that did not work is caught and sent round again",
            len(missed) == 1 and missed[0]["reason"]
            == "still open from outside",
            "an older ACCEPT came first; -I fixed it")
    needed = [(name, host, int(port))
              for host, entry in DIAGRAM["hosts"].items()
              for port, service in entry["services"].items()
              for name in service["used_by"]]
    states = [link.probe(DIAGRAM["hosts"][name]["ip"], host, port)["state"]
              for name, host, port in needed]
    bp.hold("the hosts that need a port keep it",
            len(states) == 3 and states == ["open"] * 3,
            ", ".join(f"{name} to {host}" for name, host, _ in needed)[:44])


def _healing(bp: Blueprint, app: Enterprise,
             society: Mapping[str, Any]) -> None:
    _section("Rule 4: stalled tasks move to a replica")
    control = app.control
    moved = [json.loads(row["body"]) for row in app.log.rows("message")
             if ".supervisor.reassigned." in row["subject"]]
    results = [(row["who"], json.loads(row["body"]))
               for row in app.log.rows("message")
               if ".supervisor.result." in row["subject"]]
    for move in moved:
        print(f"  {move['id']}: {move['from']} -> {move['to']}, attempt "
              f"{move['attempt']}")

    def finished_elsewhere(name: str) -> bool:
        """The faulty container's task was done, and not by it."""
        return any(move["from"] == name and any(
            who == move["to"] and body["id"] == move["id"]
            and body["attempt"] == move["attempt"] and not body.get("error")
            for who, body in results) for move in moved)

    hung, dead = FAULTS
    bp.hold("a designer that hangs has its task moved to a replica",
            finished_elsewhere(hung), f"{hung} was alive, and stuck")
    exits = [row for row in app.log.rows("exited") if row["who"] == dead]
    bp.hold("an analyser that dies has its task finished by another",
            finished_elsewhere(dead) and exits[0]["body"] == "3",
            f"{dead} exited with code 3")
    bp.hold("the stalled containers are replaced",
            hung in control.replacements and dead in control.restarts
            and len(set(control.containers[hung].pids)) >= 2
            and len(set(control.containers[dead].pids)) >= 2,
            "both run again as new processes")
    #: The worker and attempt each task ended with. Only that result counts.
    last: dict[str, tuple[str, int]] = {}
    for row in app.log.rows("message"):
        if ".supervisor.task." in row["subject"] \
                and row["who"] != "inspector":
            body = json.loads(row["body"])
            last[body["id"]] = (row["subject"].split(".")[-1],
                                body["attempt"])
    counted = sorted(body["id"] for who, body in results
                     if last.get(body["id"]) == (who, body["attempt"]))
    bp.hold("every task is counted once, however often it was tried",
            counted == sorted(last) and len(last) > 0
            and len(society["certified"]) == PLOTS,
            f"{len(last)} tasks, {len(moved)} moved")


def _state(bp: Blueprint, app: Enterprise) -> None:
    _section("Rule 3: the permanent log and the Redis cluster")
    rows = app.log.rows()
    refusals = []
    for statement in ("UPDATE records SET body = '{}' WHERE seq = 1",
                      "DELETE FROM records WHERE seq = 1"):
        try:
            app.log.db.execute(statement)
            refusals.append("allowed")
        except sqlite3.IntegrityError as exc:
            refusals.append(str(exc))
    print(f"  {len(rows)} records; UPDATE and DELETE: {refusals[0]}")
    bp.hold("the log holds every message, and refuses change and deletion",
            refusals == ["the log is permanent"] * 2
            and [r["seq"] for r in rows] == list(range(1, len(rows) + 1))
            and len(app.log.rows()) >= len(rows) > 100,
            f"{len(rows)} records")
    drill = app.keeper.drill
    print(f"  wiped with {len(drill.get('before', {}))} {drill.get('domain')}"
          f" tasks in flight; {len(drill.get('lost', {}))} left; "
          f"{len(drill.get('after', {}))} restored")
    bp.hold("Redis is wiped with work in flight, and the log restores it",
            len(drill.get("before", {})) >= 3 and drill["lost"] == {}
            and drill["after"] == drill["before"],
            f"{len(drill.get('after', {}))} tasks, field for field")
    left = {domain: app.keeper.snapshot(domain) for domain in SUPERVISORS}
    bp.hold("the ephemeral state is empty once the work is done",
            not any(left.values()), "no task is in flight")


if __name__ == "__main__":
    sys.exit(main())
