"""Real-Time Agent Source Allocation Pipeline: leases, a policy repository, CI.

The catalogue page describes a GitLab CI pipeline that tests, builds and
rolls out fleets of autonomous agents onto Kubernetes. An Allocation
Controller hands each agent a 60-second lease on a shared source (an S3
bucket, a Redis shard, an API rate slot) at startup. Agents renew the lease
and never hardcode where they work. Its eight governance rules cover the
leases, ownership, capacity, health, discovery, the policy path through Git,
the CI test stage and the rollout gate.

All eight are enforced here, by code the run enters. Nothing is mocked at
the network: the controller and the sources are real HTTP servers on
localhost, and every agent reaches them over a socket.

What the page names and this module substitutes:

* a Python ``AllocationController`` behind ``ThreadingHTTPServer`` for the
  Go controller. It keeps the page's mutex-guarded store and its
  ``/allocate``, ``/renew`` and ``/resync`` endpoints.
* a ``SourceGateway`` HTTP server standing in for the S3 buckets, Redis
  shards and API rate slots. Each source answers a health probe and serves
  data only to a request carrying a live lease.
* ``PolicyRepo``, a content-addressed commit history, for Git. Every commit
  hash is recomputed from its tree and parent, so the history verifies the
  way a Git history does. It is not Git and cannot be pushed anywhere.
* Source manifests written as JSON, which is a subset of YAML, for the
  ``kubectl apply -f k8s/sources/`` YAML. The schema check is this module's
  reading of the Source CRD, since the page gives its fields only by example.
* threads for pods and a digest-keyed dictionary for the container registry.
  A pod is an agent class loaded from the built image and started in a
  thread. Rollout status waits on those threads, not on a kubelet.
* a clock the run controls, so a lease can lapse without anyone sleeping
  for sixty seconds.

Three definitions are this module's, not the page's:

* **Capacity is a rate budget.** Each lease reserves the requests per second
  its agent declares. A source refuses a lease that would take it past its
  declared capacity.
* **Lowering capacity drains.** After an operator lowers a source's
  capacity below what is leased, no new lease is issued there, and a renewal
  that would keep the source over capacity is refused. Existing leases run
  out within sixty seconds.
* **The CI test stage's three checks.** Unit tests are the repository's own
  test file, run with ``unittest``. Lint means syntax, line length, trailing
  whitespace, unused imports and bare ``except``. The security check reports
  an embedded credential (via ``atlas.secrets``), a hardcoded endpoint and a
  call to ``eval``, ``exec`` or a shell.

Not built:

* **Agent identity is not authenticated.** The controller trusts the name a
  caller sends, as the page's controller does. The ``not owner`` check
  stops one honest agent renewing another's lease. It does not stop an agent
  that lies about its name, which would take mTLS or signed tokens.
* **The HorizontalPodAutoscaler.** Each rollout starts the replica count its
  deployment manifest states, and nothing scales it.
* GitLab itself, Docker builds and a Kubernetes API server.

Run it:

    python -m atlas.systems.real_time_agent_source_allocation_pipeline --blueprint
    python -m atlas.systems.real_time_agent_source_allocation_pipeline
"""

from __future__ import annotations

import argparse
import ast
import difflib
import hashlib
import io
import itertools
import json
import re
import secrets
import threading
import types
import unittest
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .. import secrets as atlas_secrets
from ..blueprint import Blueprint
from ..budget import Budget
from ..console import RULE, use_utf8_stdout
from ..model import Risk, Step
from ..policy import Policy
from ..runtime import Atlas

#: The five agents the catalogue page names, in its order.
AGENTS = ("Allocation Controller", "Web scrapers", "API bots",
          "Data processors", "AI inference workers")

#: Each workload agent's capability, and the tool it works through.
WORKLOADS = (("Web scrapers", "scraper", "scrape"),
             ("API bots", "api-bot", "call api"),
             ("Data processors", "data-processor", "process data"),
             ("AI inference workers", "inference-worker", "run inference"))

#: The page's lease length.
LEASE_SECONDS = 60.0

#: The header a lease's token travels in. The controller sends it to the
#: agent with the endpoint; the agent's code never names it.
LEASE_HEADER = "X-Atlas-Lease"

SOURCE_TYPES = ("s3", "redis", "api")
SOURCES_DIR = "k8s/sources/"
AGENT_PATH = "agents/workload.py"
TEST_PATH = "tests/test_workload.py"
DEPLOYMENT_PATH = "k8s/agents.json"
MAX_LINE = 99


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------


class AllocationRefused(Exception):
    """A controller refusal, carrying the HTTP status it is answered with."""

    status = 409

    def __init__(self, error: str) -> None:
        self.error = error
        super().__init__(error)


class NotOwner(AllocationRefused):
    status = 403


class LeaseExpired(AllocationRefused):
    status = 410


class UnknownLease(AllocationRefused):
    status = 404


class BadRequest(AllocationRefused):
    status = 400


class ApplyRefused(Exception):
    """A revision's source manifests were not applied, none of them."""


class BuildRefused(Exception):
    """The build stage had no passing test report for this exact tree."""


class Clock:
    """Time the run controls, so a lease can lapse without a real minute."""

    def __init__(self, start: float = 0.0) -> None:
        self._now = start

    def now(self) -> float:
        return self._now

    def advance(self, seconds: float) -> float:
        self._now += seconds
        return self._now


# ---------------------------------------------------------------------------
# The policy repository (rule 6)
# ---------------------------------------------------------------------------


def _digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


@dataclass(frozen=True)
class Commit:
    id: str
    parent: str | None
    tree: Mapping[str, str]          # path -> blob id
    author: str
    message: str


class PolicyRepo:
    """A content-addressed history. A commit's id is a hash of its contents.

    Blobs are keyed by the hash of their text, a tree maps paths to blobs,
    and a commit's id covers its tree, its parent, its author and its
    message. Changing any byte of any of them changes every later id, so
    ``verify`` finds a tampered history by recomputing.
    """

    def __init__(self) -> None:
        self.blobs: dict[str, str] = {}
        self.commits: dict[str, Commit] = {}
        self.order: list[str] = []

    @property
    def head(self) -> str | None:
        return self.order[-1] if self.order else None

    @staticmethod
    def _commit_id(tree: Mapping[str, str], parent: str | None,
                   author: str, message: str) -> str:
        listing = "\n".join(f"{path} {blob}"
                            for path, blob in sorted(tree.items()))
        return _digest(listing, parent or "", author, message)

    def commit(self, changes: Mapping[str, str | None], author: str,
               message: str) -> str:
        """Record ``changes`` on top of the head. ``None`` deletes a path."""
        if not author or not message:
            raise ValueError("a commit needs an author and a message")
        tree = dict(self.commits[self.head].tree) if self.head else {}
        for path, text in changes.items():
            if text is None:
                tree.pop(path, None)
                continue
            blob = _digest(text)
            self.blobs[blob] = text
            tree[path] = blob
        commit_id = self._commit_id(tree, self.head, author, message)
        self.commits[commit_id] = Commit(commit_id, self.head, tree, author,
                                         message)
        self.order.append(commit_id)
        return commit_id

    def _commit(self, revision: str) -> Commit:
        try:
            return self.commits[revision]
        except KeyError:
            raise KeyError(f"no commit {revision[:12]} in this "
                           f"repository") from None

    def files(self, revision: str, prefix: str = "") -> dict[str, str]:
        return {path: self.blobs[blob]
                for path, blob in self._commit(revision).tree.items()
                if path.startswith(prefix)}

    def read(self, revision: str, path: str) -> str:
        return self.blobs[self._commit(revision).tree[path]]

    def tree_digest(self, revision: str, prefixes: Sequence[str]) -> str:
        tree = self._commit(revision).tree
        return _digest(*(f"{path} {tree[path]}" for path in sorted(tree)
                         if path.startswith(tuple(prefixes))))

    def diff(self, older: str, newer: str) -> list[str]:
        """The review: a unified diff of every path that differs."""
        before, after = self.files(older), self.files(newer)
        lines: list[str] = []
        for path in sorted(set(before) | set(after)):
            if before.get(path) == after.get(path):
                continue
            lines.extend(difflib.unified_diff(
                before.get(path, "").splitlines(),
                after.get(path, "").splitlines(),
                fromfile=f"a/{path}", tofile=f"b/{path}", lineterm=""))
        return lines

    def verify(self) -> list[str]:
        """Every way the stored history disagrees with its own hashes."""
        problems = []
        previous = None
        for commit_id in self.order:
            commit = self.commits[commit_id]
            for path, blob in commit.tree.items():
                if _digest(self.blobs.get(blob, "")) != blob:
                    problems.append(f"{commit_id[:12]}: {path} does not "
                                    f"match its blob id")
            if commit.parent != previous:
                problems.append(f"{commit_id[:12]}: parent is not the "
                                f"commit before it")
            if self._commit_id(commit.tree, commit.parent, commit.author,
                               commit.message) != commit_id:
                problems.append(f"{commit_id[:12]}: id does not match its "
                                f"contents")
            previous = commit_id
        return problems

    def copy(self) -> "PolicyRepo":
        twin = PolicyRepo()
        twin.blobs = dict(self.blobs)
        twin.commits = dict(self.commits)
        twin.order = list(self.order)
        return twin


def validate_source(path: str, text: str) -> dict[str, Any]:
    """One manifest against the Source CRD's schema, or ``ApplyRefused``."""
    try:
        manifest = json.loads(text)
    except ValueError as exc:
        raise ApplyRefused(f"{path}: not JSON ({exc})") from None
    name = Path(path).stem
    problems = []
    if manifest.get("apiVersion") != "atlas.dev/v1":
        problems.append("apiVersion must be atlas.dev/v1")
    if manifest.get("kind") != "Source":
        problems.append("kind must be Source")
    if (manifest.get("metadata") or {}).get("name") != name:
        problems.append(f"metadata.name must be {name!r}, the file's name")
    spec = manifest.get("spec") or {}
    if spec.get("type") not in SOURCE_TYPES:
        problems.append(f"spec.type must be one of {', '.join(SOURCE_TYPES)}")
    capacity = spec.get("capacity")
    if not isinstance(capacity, int) or isinstance(capacity, bool) \
            or capacity < 0:
        problems.append("spec.capacity must be a whole number of requests "
                        "per second, zero or more")
    for key in ("pool", "service"):
        if not isinstance(spec.get(key), str) or not spec.get(key):
            problems.append(f"spec.{key} must be a name")
    if not str(spec.get("path", "")).startswith("/"):
        problems.append("spec.path must start with /")
    if not isinstance(spec.get("priority", 0), int):
        problems.append("spec.priority must be a whole number")
    if problems:
        raise ApplyRefused(f"{path}: " + "; ".join(problems))
    return {"name": name, "type": spec["type"], "pool": spec["pool"],
            "capacity": capacity, "service": spec["service"],
            "path": spec["path"], "priority": spec.get("priority", 0)}


# ---------------------------------------------------------------------------
# The Allocation Controller (rules 1, 2, 3, 4, 5)
# ---------------------------------------------------------------------------


@dataclass
class Source:
    name: str
    type: str
    pool: str
    capacity: int
    service: str
    path: str
    priority: int
    revision: str
    available: bool = True


@dataclass
class Lease:
    lease: str
    agent: str
    source: str
    rate: int
    token: str
    issued: float
    expires: float


@dataclass(frozen=True)
class Event:
    seq: int
    kind: str
    source: str
    detail: Mapping[str, Any]


class AllocationController:
    """Hands out time-boxed leases on shared sources, under one mutex.

    ``services`` resolves a manifest's service name to a base URL, which is
    what cluster DNS does for the page's controller. Nothing else about a
    source's location is known to anyone but this object.
    """

    STRATEGIES = ("least-loaded", "priority", "round-robin")

    def __init__(self, clock: Clock, services: Mapping[str, str],
                 strategy: str = "least-loaded") -> None:
        if strategy not in self.STRATEGIES:
            raise ValueError(f"strategy must be one of {self.STRATEGIES}")
        self.clock = clock
        self.services = dict(services)
        self.strategy = strategy
        self.sources: dict[str, Source] = {}
        self.leases: dict[str, Lease] = {}
        self.lapsed: dict[str, Lease] = {}
        self.issued: dict[str, Lease] = {}
        self.events: list[Event] = []
        self.revision: str | None = None
        self._tokens: dict[str, str] = {}
        self._lock = threading.RLock()
        self._ids = itertools.count(1)
        self._seq = itertools.count(1)
        self._turn: dict[str, int] = {}

    def _log(self, kind: str, source: str, **detail: Any) -> None:
        self.events.append(Event(next(self._seq), kind, source, detail))

    # -- the policy path ----------------------------------------------------

    def apply(self, repo: PolicyRepo, revision: str) -> tuple[str, ...]:
        """Apply every manifest under ``k8s/sources/`` at ``revision``.

        The controller reads the repository itself, so the only way a source
        changes is a committed revision. A manifest outside the directory is
        not read, and one invalid manifest refuses the whole revision.
        """
        try:
            manifests = repo.files(revision, SOURCES_DIR)
        except KeyError as exc:
            raise ApplyRefused(str(exc.args[0])) from None
        specs = [validate_source(path, text)
                 for path, text in sorted(manifests.items())]
        with self._lock:
            for spec in specs:
                current = self.sources.get(spec["name"])
                self.sources[spec["name"]] = Source(
                    revision=revision,
                    available=current.available if current else True,
                    **spec)
                self._log("applied", spec["name"], revision=revision,
                          capacity=spec["capacity"])
            self.revision = revision
        return tuple(spec["name"] for spec in specs)

    # -- capacity and health ------------------------------------------------

    def load(self, source: str) -> int:
        """Requests per second leased on ``source`` right now."""
        with self._lock:
            return sum(lease.rate for lease in self.leases.values()
                       if lease.source == source)

    def endpoint(self, source: Source) -> str:
        return self.services[source.service] + source.path

    def check_health(self, source: Source) -> bool:
        """Probe ``source`` and mark it unavailable if the probe fails."""
        try:
            with urllib.request.urlopen(self.endpoint(source) + "/health",
                                        timeout=5) as response:
                healthy = response.status == 200
        except (urllib.error.URLError, OSError):
            healthy = False
        with self._lock:
            source.available = healthy
            self._log("probe", source.name, healthy=healthy)
        return healthy

    def _select(self, candidates: list[Source], pool: str) -> list[Source]:
        """The candidates in the order the strategy would try them."""
        if self.strategy == "priority":
            return sorted(candidates, key=lambda s: (-s.priority, s.name))
        if self.strategy == "round-robin":
            ordered = sorted(candidates, key=lambda s: s.name)
            start = self._turn.get(pool, 0) % len(ordered)
            self._turn[pool] = start + 1
            return ordered[start:] + ordered[:start]
        return sorted(candidates,
                      key=lambda s: (self.load(s.name) / max(s.capacity, 1),
                                     s.name))

    # -- leases ---------------------------------------------------------------

    def reap(self) -> list[str]:
        """Free every lease whose sixty seconds ran out without a renewal."""
        with self._lock:
            now = self.clock.now()
            gone = [lease for lease in self.leases.values()
                    if lease.expires <= now]
            for lease in gone:
                self._drop(lease)
                self.lapsed[lease.lease] = lease
                self._log("expired", lease.source, lease=lease.lease,
                          agent=lease.agent)
            return [lease.lease for lease in gone]

    def _drop(self, lease: Lease) -> None:
        self.leases.pop(lease.lease, None)
        self._tokens.pop(lease.token, None)

    def _issue(self, agent: str, source: Source, rate: int) -> Lease:
        now = self.clock.now()
        lease = Lease(f"L{next(self._ids):04d}", agent, source.name, rate,
                      secrets.token_urlsafe(24), now, now + LEASE_SECONDS)
        self.leases[lease.lease] = lease
        self.issued[lease.lease] = lease
        self._tokens[lease.token] = lease.lease
        self._log("issued", source.name, lease=lease.lease, agent=agent,
                  rate=rate, at=now, expires=lease.expires)
        return lease

    def allocate(self, agent: str, pool: str, rate: int) -> Lease:
        """A sixty-second lease on a healthy source in ``pool`` with room.

        Each candidate is probed immediately before it is assigned, and one
        that fails is marked unavailable and passed over.
        """
        if not agent or not isinstance(rate, int) or isinstance(rate, bool) \
                or rate <= 0:
            raise BadRequest("an agent name and a positive rate are needed")
        with self._lock:
            self.reap()
            candidates = [s for s in self.sources.values()
                          if s.pool == pool and s.available
                          and self.load(s.name) + rate <= s.capacity]
            for source in self._select(candidates, pool):
                if self.check_health(source):
                    return self._issue(agent, source, rate)
            raise AllocationRefused(f"no capacity in pool {pool!r} for "
                                    f"{rate} requests per second")

    def _check_owner(self, lease: Lease, agent: str) -> None:
        if lease.agent != agent:
            self._log("refused", lease.source, lease=lease.lease,
                      agent=agent, reason="not owner")
            raise NotOwner("not owner")

    def renew(self, agent: str, lease_id: str) -> Lease:
        """Extend the caller's own lease by sixty seconds from now."""
        with self._lock:
            self.reap()
            if lease_id in self.lapsed:
                raise LeaseExpired("lease expired")
            lease = self.leases.get(lease_id)
            if lease is None:
                raise UnknownLease("no such lease")
            self._check_owner(lease, agent)
            source = self.sources[lease.source]
            if not source.available:
                raise AllocationRefused("source unavailable")
            if self.load(source.name) > source.capacity:
                self._log("refused", source.name, lease=lease_id,
                          agent=agent, reason="over capacity")
                raise AllocationRefused("over capacity")
            lease.expires = self.clock.now() + LEASE_SECONDS
            self._log("renewed", source.name, lease=lease_id, agent=agent)
            return lease

    def authorize(self, source: str, token: str | None) -> tuple[bool, str]:
        """Whether ``token`` is a live lease on ``source``, and whose."""
        with self._lock:
            lease = self.leases.get(self._tokens.get(token or "", ""))
            if lease is None:
                return False, "no live lease carries this token"
            if lease.expires <= self.clock.now():
                return False, "lease expired"
            if lease.source != source:
                return False, "this lease is for another source"
            return True, lease.agent

    def describe(self, lease: Lease) -> dict[str, Any]:
        """What an agent is told: where to work, and with which headers."""
        return {"lease": lease.lease, "source": lease.source,
                "endpoint": self.endpoint(self.sources[lease.source]),
                "headers": {LEASE_HEADER: lease.token},
                "expires": lease.expires, "lease_seconds": LEASE_SECONDS}

    def resync(self, agent: str) -> list[dict[str, Any]]:
        with self._lock:
            self.reap()
            return [self.describe(lease) for lease in self.leases.values()
                    if lease.agent == agent]

    def reconcile(self) -> dict[str, Any]:
        """Reap lapsed leases, probe every source, move leases off failures."""
        with self._lock:
            expired = self.reap()
            for source in sorted(self.sources.values(), key=lambda s: s.name):
                self.check_health(source)
            moved, dropped = [], []
            for lease in sorted(self.leases.values(), key=lambda l: l.lease):
                if self.sources[lease.source].available:
                    continue
                self._drop(lease)
                pool = self.sources[lease.source].pool
                try:
                    replacement = self.allocate(lease.agent, pool, lease.rate)
                except AllocationRefused:
                    dropped.append(lease.lease)
                    continue
                self._log("relocated", lease.source, lease=lease.lease,
                          to=replacement.source, replacement=replacement.lease)
                moved.append((lease.lease, replacement.lease))
            unavailable = sorted(s.name for s in self.sources.values()
                                 if not s.available)
            return {"expired": expired, "moved": moved, "dropped": dropped,
                    "unavailable": unavailable}


class _ControllerHandler(BaseHTTPRequestHandler):
    """``/allocate``, ``/renew`` and ``/resync``, as the page names them."""

    server: "_Server"

    def do_POST(self) -> None:
        controller: AllocationController = self.server.owner
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.path == "/allocate":
                lease = controller.allocate(str(body["agent"]),
                                            str(body["pool"]), body["rate"])
                self._reply(200, controller.describe(lease))
            elif self.path == "/renew":
                lease = controller.renew(str(body["agent"]),
                                         str(body["lease"]))
                self._reply(200, {"lease": lease.lease,
                                  "expires": lease.expires})
            elif self.path == "/resync":
                self._reply(200, {"leases": controller.resync(
                    str(body["agent"]))})
            else:
                self._reply(404, {"error": "no such endpoint"})
        except AllocationRefused as refusal:
            self._reply(refusal.status, {"error": refusal.error})
        except (KeyError, TypeError, ValueError) as exc:
            self._reply(400, {"error": f"bad request: {exc}"})

    def _reply(self, status: int, payload: Mapping[str, Any]) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: Any) -> None:
        return


@dataclass
class Backend:
    type: str
    healthy: bool = True
    served: list[str] = field(default_factory=list)


class _GatewayHandler(_ControllerHandler):
    """The sources themselves: a health probe, and data behind a lease."""

    def do_GET(self) -> None:
        gateway: SourceGateway = self.server.owner
        parts = self.path.strip("/").split("/")
        if len(parts) != 3 or parts[0] != "sources" \
                or parts[1] not in gateway.backends:
            self._reply(404, {"error": "no such source"})
            return
        name, operation = parts[1], parts[2]
        backend = gateway.backends[name]
        if operation == "health":
            self._reply(200 if backend.healthy else 503,
                        {"source": name, "healthy": backend.healthy})
            return
        token = self.headers.get(LEASE_HEADER)
        if not token:
            gateway.refused.append((name, "no lease header"))
            self._reply(401, {"error": "a lease header is required"})
            return
        allowed, who = gateway.controller.authorize(name, token)
        if not allowed:
            gateway.refused.append((name, who))
            self._reply(403, {"error": who})
            return
        if not backend.healthy:
            self._reply(503, {"error": "source failed"})
            return
        backend.served.append(who)
        self._reply(200, {"source": name, "type": backend.type,
                          "served_to": who, "item": len(backend.served)})

    def do_POST(self) -> None:
        # read first: to hang up on a client that sends can lose the answer
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self._reply(405, {"error": "sources are read here"})


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # The capacity check sends twelve requests at once. The default backlog
    # of five drops some on Windows, which refuses rather than retrying.
    request_queue_size = 64

    def __init__(self, owner: Any, handler: type) -> None:
        self.owner = owner
        super().__init__(("127.0.0.1", 0), handler)


class _Serving:
    """A real HTTP server on localhost, in its own thread."""

    handler: type = _ControllerHandler

    def __init__(self, owner: Any) -> None:
        self.server = _Server(owner, self.handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class ControllerServer(_Serving):
    def __init__(self, controller: AllocationController) -> None:
        self.controller = controller
        super().__init__(controller)


class SourceGateway(_Serving):
    handler = _GatewayHandler

    def __init__(self, controller: AllocationController,
                 backends: Mapping[str, str]) -> None:
        self.controller = controller
        self.backends = {name: Backend(kind) for name, kind in backends.items()}
        self.refused: list[tuple[str, str]] = []
        super().__init__(self)

    def fail(self, name: str) -> None:
        self.backends[name].healthy = False

    def recover(self, name: str) -> None:
        self.backends[name].healthy = True


# ---------------------------------------------------------------------------
# The agents' code, as it sits in the repository
# ---------------------------------------------------------------------------

#: What ``agents/workload.py`` holds. It is text in the policy repository,
#: linted, scanned and tested by the CI stage, and loaded into pods from the
#: built image. It names no source, no endpoint and no header.
AGENT_SOURCE = '''\
"""A workload agent. It learns where to work from the controller, at startup."""
import json
import urllib.error
import urllib.request


class WorkloadAgent:
    """One pod's worth of work: allocate a source, use it, renew the lease."""

    def __init__(self, name, kind, pool, rate, controller):
        self.name = name
        self.kind = kind
        self.pool = pool
        self.rate = rate
        self.controller = controller
        self.lease = None

    @classmethod
    def from_env(cls, env):
        return cls(env["AGENT_NAME"], env["AGENT_KIND"], env["SOURCE_POOL"],
                   int(env["AGENT_RATE"]), env["CONTROLLER_URL"])

    def call(self, path, body):
        request = urllib.request.Request(
            self.controller + path, data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        return self.send(request)

    def send(self, request):
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")

    def start(self):
        status, body = self.call(
            "/allocate", {"agent": self.name, "pool": self.pool, "rate": self.rate})
        if status != 200:
            raise RuntimeError("no source allocated: " + body.get("error", ""))
        self.lease = body
        return body

    def renew(self):
        if self.lease is None:
            return 409, {"error": "no lease"}
        status, body = self.call(
            "/renew", {"agent": self.name, "lease": self.lease["lease"]})
        if status == 200:
            self.lease["expires"] = body["expires"]
        return status, body

    def resync(self):
        status, body = self.call("/resync", {"agent": self.name})
        leases = body.get("leases", []) if status == 200 else []
        self.lease = leases[0] if leases else None
        return self.lease

    def work(self):
        if self.lease is None:
            return 409, {"error": "no lease"}
        request = urllib.request.Request(
            self.lease["endpoint"] + "/data", headers=dict(self.lease["headers"]))
        return self.send(request)
'''

#: What ``tests/test_workload.py`` holds: the agent's unit tests.
TEST_SOURCE = '''\
import unittest


class Recorder:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, path, body):
        self.calls.append((path, body))
        return self.replies.pop(0)


def agent(replies):
    made = WorkloadAgent("pod-1", "scraper", "public-api", 10, "controller")
    made.call = Recorder(replies)
    return made


GRANTED = (200, {"lease": "L1", "endpoint": "e", "headers": {}, "expires": 60.0})


class StartingUp(unittest.TestCase):
    def test_start_asks_the_controller_and_keeps_the_lease(self):
        made = agent([GRANTED])
        made.start()
        self.assertEqual(made.lease["lease"], "L1")
        self.assertEqual(made.call.calls[0][0], "/allocate")

    def test_a_refused_allocation_stops_the_pod(self):
        made = agent([(409, {"error": "no capacity"})])
        with self.assertRaises(RuntimeError):
            made.start()
        self.assertIsNone(made.lease)


class Renewing(unittest.TestCase):
    def test_renew_moves_the_expiry(self):
        made = agent([GRANTED, (200, {"expires": 90.0})])
        made.start()
        made.renew()
        self.assertEqual(made.lease["expires"], 90.0)

    def test_renew_without_a_lease_does_not_call_out(self):
        made = agent([])
        self.assertEqual(made.renew()[0], 409)
        self.assertEqual(made.call.calls, [])

    def test_work_without_a_lease_is_refused_locally(self):
        self.assertEqual(agent([]).work()[0], 409)
'''


# ---------------------------------------------------------------------------
# CI: the test stage and the build stage (rule 7)
# ---------------------------------------------------------------------------

_SCHEME = re.compile(r"\b[a-z][a-z0-9+.-]*://")
_ADDRESS = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
_DANGEROUS = {"eval", "exec", "compile", "__import__"}


def lint(path: str, text: str) -> list[str]:
    """Syntax, line length, trailing space, unused imports, bare except."""
    try:
        tree = ast.parse(text, path)
    except SyntaxError as exc:
        return [f"{path}:{exc.lineno}: syntax error: {exc.msg}"]
    findings = []
    for number, line in enumerate(text.splitlines(), 1):
        if len(line) > MAX_LINE:
            findings.append(f"{path}:{number}: line too long "
                            f"({len(line)} > {MAX_LINE})")
        if line != line.rstrip():
            findings.append(f"{path}:{number}: trailing whitespace")
    imported: dict[str, int] = {}
    used: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported[(alias.asname or alias.name).split(".")[0]] = \
                    node.lineno
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                imported[alias.asname or alias.name] = node.lineno
        elif isinstance(node, ast.Name):
            used.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.type is None:
            findings.append(f"{path}:{node.lineno}: bare except")
    for name, number in sorted(imported.items(), key=lambda kv: kv[1]):
        if name not in used:
            findings.append(f"{path}:{number}: {name} imported and unused")
    return findings


def security_findings(path: str, text: str) -> list[str]:
    """Embedded credentials, hardcoded endpoints, eval, exec and shells."""
    findings = [f"{path}:{finding.line}: credential ({finding.kind}, "
                f"{finding.name})"
                for finding in atlas_secrets.scan_text(text, path)]
    try:
        tree = ast.parse(text, path)
    except SyntaxError:
        return findings + [f"{path}: unparseable, so unchecked"]
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _SCHEME.search(node.value) or _ADDRESS.search(node.value):
                findings.append(f"{path}:{node.lineno}: hardcoded endpoint")
        elif isinstance(node, ast.Call):
            called = node.func
            name = called.id if isinstance(called, ast.Name) else \
                called.attr if isinstance(called, ast.Attribute) else ""
            if name in _DANGEROUS or name == "system":
                findings.append(f"{path}:{node.lineno}: call to {name}")
            for keyword in node.keywords:
                if keyword.arg == "shell" and \
                        getattr(keyword.value, "value", False) is True:
                    findings.append(f"{path}:{node.lineno}: shell=True")
    return findings


def load_agent_class(source: str, origin: str) -> type:
    """The ``WorkloadAgent`` class defined by ``source``."""
    module = types.ModuleType("workload")
    exec(compile(source, origin, "exec"), module.__dict__)
    return module.WorkloadAgent


def run_unit_tests(agent_source: str,
                   test_source: str) -> tuple[int, list[str]]:
    """Run the repository's tests against its agent code: (ran, failures)."""
    try:
        agent_class = load_agent_class(agent_source, AGENT_PATH)
        module = types.ModuleType("test_workload")
        module.WorkloadAgent = agent_class
        exec(compile(test_source, TEST_PATH, "exec"), module.__dict__)
    except Exception as exc:  # the code under test may be broken anyhow
        return 0, [f"could not load: {type(exc).__name__}: {exc}"]
    suite = unittest.defaultTestLoader.loadTestsFromModule(module)
    result = unittest.TextTestRunner(stream=io.StringIO(),
                                     verbosity=0).run(suite)
    failures = [test.id().rsplit(".", 1)[-1]
                for test, _ in result.failures + result.errors]
    return result.testsRun, failures


@dataclass(frozen=True)
class TestReport:
    __test__ = False  # a CI report, not a unittest case

    revision: str
    digest: str
    lint: tuple[str, ...]
    security: tuple[str, ...]
    tests_run: int
    failures: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return (not self.lint and not self.security and self.tests_run > 0
                and not self.failures)

    def summary(self) -> str:
        if self.passed:
            return f"{self.tests_run} tests, lint and security clean"
        reasons = [*self.lint, *self.security,
                   *(f"test failed: {name}" for name in self.failures)]
        if not self.tests_run:
            reasons.append("no tests ran")
        return "; ".join(reasons)


CODE_PATHS = ("agents/", "tests/")


class TestStage:
    """The page's test stage: unit tests, lint and security checks."""

    __test__ = False

    def __init__(self) -> None:
        self.reports: list[TestReport] = []

    def run(self, repo: PolicyRepo, revision: str) -> TestReport:
        code = {path: text for path, text in repo.files(revision).items()
                if path.startswith(CODE_PATHS) and path.endswith(".py")}
        lint_findings = [finding for path in sorted(code)
                         for finding in lint(path, code[path])]
        security = [finding for path in sorted(code)
                    if path.startswith("agents/")
                    for finding in security_findings(path, code[path])]
        ran, failures = run_unit_tests(code.get(AGENT_PATH, ""),
                                       code.get(TEST_PATH, ""))
        report = TestReport(revision, repo.tree_digest(revision, CODE_PATHS),
                            tuple(lint_findings), tuple(security), ran,
                            tuple(failures))
        self.reports.append(report)
        return report


@dataclass(frozen=True)
class Image:
    digest: str
    revision: str
    source: str


class BuildStage:
    """Builds an image only from a tree that passed the test stage."""

    def __init__(self) -> None:
        self.registry: dict[str, Image] = {}
        self.refused: list[tuple[str, str]] = []

    def build(self, repo: PolicyRepo, revision: str,
              report: TestReport | None) -> Image:
        reason = None
        if report is None:
            reason = "no test report"
        elif report.digest != repo.tree_digest(revision, CODE_PATHS):
            reason = "the test report is for a different tree"
        elif not report.passed:
            reason = "the test stage failed: " + report.summary()
        if reason:
            self.refused.append((revision, reason))
            raise BuildRefused(reason)
        source = repo.read(revision, AGENT_PATH)
        image = Image(_digest("image", source), revision, source)
        self.registry.setdefault(image.digest, image)
        return image


# ---------------------------------------------------------------------------
# Pods, rollouts and the deploy stage (rule 8)
# ---------------------------------------------------------------------------


class Journal:
    """One ordered record shared by pods and the pipeline."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seq = itertools.count(1)
        self.entries: list[tuple[int, str, str]] = []

    def write(self, kind: str, subject: str) -> int:
        with self._lock:
            seq = next(self._seq)
            self.entries.append((seq, kind, subject))
            return seq


@dataclass
class Pod:
    name: str
    kind: str
    image: str
    env: Mapping[str, str]
    agent: Any = None
    state: str = "pending"
    reason: str = ""
    ready_seq: int = 0


@dataclass
class Rollout:
    image: Image
    pods: list[Pod]
    done: threading.Event
    status: str = "progressing"


class Cluster:
    """Pods as threads, rolled out with zero unavailable."""

    def __init__(self, clock: Clock, controller_url: str,
                 journal: Journal) -> None:
        self.clock = clock
        self.controller_url = controller_url
        self.journal = journal
        self.current: Rollout | None = None
        self.history: list[Rollout] = []
        self._lock = threading.Lock()
        self._names = itertools.count(1)

    def rollout(self, image: Image,
                deployment: Mapping[str, Any]) -> Rollout | None:
        """Start the new pods. ``None`` when the image is already running."""
        if self.current is not None and self.current.image.digest == \
                image.digest:
            return None
        agent_class = load_agent_class(image.source,
                                       f"image:{image.digest[:12]}")
        pods = []
        for kind, spec in deployment["workloads"].items():
            for _ in range(spec["replicas"]):
                name = f"{kind}-{next(self._names)}"
                pods.append(Pod(name, kind, image.digest, {
                    "AGENT_NAME": name, "AGENT_KIND": kind,
                    "SOURCE_POOL": spec["pool"],
                    "AGENT_RATE": str(spec["rate"]),
                    "CONTROLLER_URL": self.controller_url}))
        rollout = Rollout(image, pods, threading.Event())
        self.history.append(rollout)
        remaining = [len(pods)]

        def start(pod: Pod) -> None:
            try:
                agent = agent_class.from_env(dict(pod.env))
                agent.start()
                pod.agent, pod.state = agent, "ready"
                pod.ready_seq = self.journal.write("pod ready", pod.name)
            except Exception as exc:
                pod.state = "crashed"
                pod.reason = f"{type(exc).__name__}: {exc}"
                self.journal.write("pod crashed", pod.name)
            with self._lock:
                remaining[0] -= 1
                if not remaining[0]:
                    rollout.done.set()

        for pod in pods:
            threading.Thread(target=start, args=(pod,), daemon=True).start()
        if not pods:
            rollout.done.set()
        return rollout

    def promote(self, rollout: Rollout) -> None:
        """The new pods take over; the old ones stop and stop renewing."""
        if self.current is not None:
            for pod in self.current.pods:
                pod.state = "terminated"
        self.current = rollout

    def discard(self, rollout: Rollout) -> None:
        for pod in rollout.pods:
            if pod.state == "ready":
                pod.state = "terminated"

    def ready(self, kind: str | None = None) -> list[Pod]:
        if self.current is None:
            return []
        return [pod for pod in self.current.pods
                if pod.state == "ready" and kind in (None, pod.kind)]

    def tick(self, seconds: float) -> None:
        """Let time pass. Every running pod renews at least every thirty."""
        while seconds > 0:
            step = min(30.0, seconds)
            self.clock.advance(step)
            seconds -= step
            for pod in self.ready():
                pod.agent.renew()


class DeployStage:
    """``kubectl apply -f k8s/sources/``, then the rollout and its status."""

    def __init__(self, controller: AllocationController, cluster: Cluster,
                 journal: Journal) -> None:
        self.controller = controller
        self.cluster = cluster
        self.journal = journal

    def apply_sources(self, repo: PolicyRepo, revision: str) -> tuple[str, ...]:
        return self.controller.apply(repo, revision)

    def rollout_status(self, rollout: Rollout | None,
                       timeout: float = 10.0) -> str:
        """``kubectl rollout status``: block until every pod is ready."""
        if rollout is None:
            return "unchanged"
        if not rollout.done.wait(timeout):
            rollout.status = "timed out"
        elif any(pod.state == "crashed" for pod in rollout.pods):
            rollout.status = "failed"
        else:
            rollout.status = "complete"
        self.journal.write(f"rollout {rollout.status}",
                           rollout.image.digest[:12])
        return rollout.status


@dataclass
class PipelineRun:
    revision: str
    stages: dict[str, str] = field(default_factory=dict)
    detail: dict[str, str] = field(default_factory=dict)
    completed: bool = False
    completed_seq: int = 0
    rollout: Rollout | None = None


class Pipeline:
    """test, build, deploy, realtime-sync, in the page's order."""

    def __init__(self, repo: PolicyRepo, test: TestStage, build: BuildStage,
                 deploy: DeployStage, journal: Journal) -> None:
        self.repo = repo
        self.test = test
        self.build = build
        self.deploy = deploy
        self.journal = journal
        self.runs: list[PipelineRun] = []

    def run(self, revision: str) -> PipelineRun:
        run = PipelineRun(revision)
        self.runs.append(run)

        def stage(name: str, status: str, detail: str = "") -> None:
            run.stages[name] = status
            run.detail[name] = detail

        report = self.test.run(self.repo, revision)
        stage("test", "passed" if report.passed else "failed",
              report.summary())
        if not report.passed:
            return run
        try:
            image = self.build.build(self.repo, revision, report)
        except BuildRefused as refusal:
            stage("build", "failed", str(refusal))
            return run
        stage("build", "passed", image.digest[:12])
        try:
            applied = self.deploy.apply_sources(self.repo, revision)
        except ApplyRefused as refusal:
            stage("deploy", "failed", str(refusal))
            return run
        deployment = json.loads(self.repo.read(revision, DEPLOYMENT_PATH))
        rollout = self.deploy.cluster.rollout(image, deployment)
        run.rollout = rollout
        status = self.deploy.rollout_status(rollout)
        if status not in ("complete", "unchanged"):
            if rollout is not None:
                self.deploy.cluster.discard(rollout)
            stage("deploy", "failed", f"rollout {status}")
            return run
        if rollout is not None:
            self.deploy.cluster.promote(rollout)
        stage("deploy", "passed",
              f"{len(applied)} sources applied, rollout {status}")
        sync = self.deploy.controller.reconcile()
        stage("realtime-sync", "passed",
              f"{len(sync['moved'])} leases moved")
        run.completed = True
        run.completed_seq = self.journal.write("pipeline completed",
                                               revision[:12])
        return run


# ---------------------------------------------------------------------------
# The repository's starting contents
# ---------------------------------------------------------------------------

#: name -> (type, pool, capacity). "contended" is the page's example source:
#: one API rate slot of 100 requests per second.
SOURCES = {
    "archive-a": ("s3", "archive", 100),
    "archive-b": ("s3", "archive", 100),
    "cache-0": ("redis", "feature-cache", 100),
    "cache-1": ("redis", "feature-cache", 100),
    "api-slot-a": ("api", "public-api", 100),
    "contended": ("api", "contended", 100),
}

DEPLOYMENT = {"workloads": {
    "scraper": {"pool": "public-api", "rate": 10, "replicas": 2},
    "api-bot": {"pool": "public-api", "rate": 10, "replicas": 2},
    "data-processor": {"pool": "archive", "rate": 20, "replicas": 2},
    "inference-worker": {"pool": "feature-cache", "rate": 20, "replicas": 2},
}}


def manifest(name: str, type_: str, pool: str, capacity: int,
             priority: int = 0) -> str:
    return json.dumps({
        "apiVersion": "atlas.dev/v1", "kind": "Source",
        "metadata": {"name": name},
        "spec": {"type": type_, "pool": pool, "capacity": capacity,
                 "service": "source-gateway", "path": f"/sources/{name}",
                 "priority": priority}}, indent=2) + "\n"


def initial_tree() -> dict[str, str]:
    tree = {f"{SOURCES_DIR}{name}.json": manifest(name, *spec)
            for name, spec in SOURCES.items()}
    tree[AGENT_PATH] = AGENT_SOURCE
    tree[TEST_PATH] = TEST_SOURCE
    tree[DEPLOYMENT_PATH] = json.dumps(DEPLOYMENT, indent=2) + "\n"
    # A draft under review: outside k8s/sources/, so never applied.
    tree["k8s/drafts/archive-c.json"] = manifest("archive-c", "s3",
                                                 "archive", 100)
    return tree


def _fake_credential() -> str:
    """A credential-shaped value, made at run time so no file carries one."""
    return hashlib.sha256(b"not a real credential").hexdigest()[:20] + "Zq9"


def defects() -> dict[str, str]:
    """Agent code with one defect each, as a developer might commit it."""
    good = AGENT_SOURCE
    return {
        "lint": good.replace("import json\n", "import json\nimport os\n"),
        "credential": good.replace(
            "        self.lease = None\n",
            "        self.lease = None\n        self.fallback_token = "
            f"\"{_fake_credential()}\"\n", 1),
        "endpoint": good.replace(
            'int(env["AGENT_RATE"]), env["CONTROLLER_URL"])',
            'int(env["AGENT_RATE"]), "http://10.0.4.17:8080")'),
        "tests": good.replace("        self.lease = body\n", ""),
        "crash": good.replace('env["CONTROLLER_URL"]',
                              'env["CONTROLLER_ENDPOINT"]'),
    }


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------


@dataclass
class Fleet:
    clock: Clock
    controller: AllocationController
    controller_server: ControllerServer
    gateway: SourceGateway
    repo: PolicyRepo
    journal: Journal
    cluster: Cluster
    pipeline: Pipeline

    def close(self) -> None:
        self.controller_server.stop()
        self.gateway.stop()


def assemble() -> Fleet:
    clock = Clock()
    controller = AllocationController(clock, {})
    gateway = SourceGateway(controller, {name: spec[0]
                                         for name, spec in SOURCES.items()})
    controller.services["source-gateway"] = gateway.url
    server = ControllerServer(controller)
    journal = Journal()
    cluster = Cluster(clock, server.url, journal)
    repo = PolicyRepo()
    pipeline = Pipeline(repo, TestStage(), BuildStage(),
                        DeployStage(controller, cluster, journal), journal)
    return Fleet(clock, controller, server, gateway, repo, journal, cluster,
                 pipeline)


def policy_for(root: Path) -> Policy:
    return Policy(risk_ceiling=Risk.HIGH, approval_at=Risk.HIGH,
                  workspace=root)


def build(fleet: Fleet, atlas: Atlas) -> Atlas:
    """Wire the five catalogued agents onto the runtime as workers."""

    def reconcile() -> dict[str, Any]:
        return fleet.controller.reconcile()

    def workload(kind: str) -> Callable[[], dict[str, Any]]:
        def work() -> dict[str, Any]:
            served, resynced = [], 0
            for pod in fleet.cluster.ready(kind):
                status, body = pod.agent.work()
                if status in (401, 403, 503):
                    pod.agent.resync()
                    resynced += 1
                    status, body = pod.agent.work()
                served.append({"pod": pod.name, "status": status,
                               "source": body.get("source")})
            return {"kind": kind, "served": served, "resynced": resynced}
        return work

    atlas.tool("reconcile", reconcile, risk=Risk.LOW,
               capabilities="controller")
    for _, capability, tool in WORKLOADS:
        atlas.tool(tool, workload(capability), risk=Risk.LOW,
                   capabilities=capability)
    atlas.worker(AGENTS[0], capability="controller")
    for name, capability, _ in WORKLOADS:
        atlas.worker(name, capability=capability)
    return atlas


def _work(atlas: Atlas, capability: str, tool: str) -> dict[str, Any]:
    atlas.plan([Step(capability, tool, {})])
    result = atlas.run(tool)
    return result.results[-1].output if result.ok else {}


# ---------------------------------------------------------------------------
# The blueprint and the run
# ---------------------------------------------------------------------------


def blueprint() -> Blueprint:
    """Forty-two outcomes over the eight rules."""
    bp = Blueprint("Source Allocation Pipeline outcomes", width=66)
    bp.declare(
        # rule 7
        "a commit with a lint error never reaches build",
        "a commit embedding a credential never reaches build",
        "a commit hardcoding an endpoint never reaches build",
        "a commit whose unit tests fail never reaches build",
        "the clean commit passes all three checks and is built",
        "build refuses a passing report made for a different tree",
        "every image in the registry has a passing report for its tree",
        # rule 6
        "every source the controller holds names the commit it came from",
        "a draft manifest outside k8s/sources/ is never applied",
        "a revision that was never committed cannot be applied",
        "one invalid manifest refuses its whole revision",
        "the review diff names the changed file and line",
        "the history verifies, and a tampered copy does not",
        # rule 8
        "the pipeline completes only after every pod is ready",
        "an image that crashes at startup fails its rollout",
        "a failed rollout does not complete its pipeline",
        "a failed rollout leaves the previous pods serving",
        # rule 5
        "the deployed agent code carries no endpoint or credential",
        "each pod's environment names the controller and no source",
        "every pod works at the endpoint and headers it was issued",
        "a source refuses a request with no lease header",
        "a source refuses a guessed lease token",
        "every lease carries its own token",
        # rule 1
        "every lease is issued for sixty seconds",
        "a renewal extends the lease to sixty seconds from the renewal",
        "a held source is not reassigned before its lease ends",
        "an unrenewed lease expires and its source is reassigned",
        "a lapsed lease cannot be renewed",
        "the dead agent's headers no longer open the source",
        # rule 2
        "a renewal from an agent that is not the owner says 'not owner'",
        "the refused renewal leaves the owner's lease as it was",
        # rule 3
        "concurrent requests never lease past a source's capacity",
        "a request that would exceed capacity is refused, not queued",
        "an operator's committed capacity cut stops new assignments",
        "a renewal that would hold a source over capacity is refused",
        "after the drain, the lowered capacity is what is allocated",
        # rule 4
        "a failed source is probed and marked before anything is assigned",
        "no lease was ever issued without a passing probe just before it",
        "reconcile moves leases off a failed source",
        "moved agents learn their new source through /resync",
        "a recovered source is assigned again after a passing probe",
        # the architecture
        "all five catalogued agents are wired and reached",
    )
    return bp


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--echo", action="store_true",
                        help="stream audit rows as they are written")
    parser.add_argument("--workspace", type=Path,
                        default=Path(".source-allocation-run"))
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


def _section(title: str) -> None:
    print(f"\n{RULE}\n{title}\n{RULE}")


def _run(bp: Blueprint, root: Path, echo: bool) -> int:
    fleet = assemble()
    atlas = Atlas(workspace=root, policy=policy_for(root), echo=echo,
                  budget=Budget(max_steps=200, max_tool_calls=400))
    build(fleet, atlas)
    try:
        print(RULE)
        print("Real-Time Agent Source Allocation Pipeline  "
              "(agent-atlas, 2026-06-09)")
        print(RULE)
        print(f"workspace : {root}")
        print(f"controller: {fleet.controller_server.url}")
        print(f"sources   : {fleet.gateway.url}")
        print(f"{len(AGENTS)} agents, 8 governance rules, all enforced here")
        good = _ci(bp, fleet)
        _policy_path(bp, fleet, good)
        _rollout(bp, fleet)
        _discovery(bp, fleet, atlas)
        _leases(bp, fleet)
        _capacity(bp, fleet)
        _health(bp, fleet, atlas)
        _section("The five agents")
        for name, worker in atlas._workers.items():
            tools = atlas.capability_catalog().get(worker.capability, [])
            print(f"  {name:<22} {worker.capability:<17} {', '.join(tools)}")
        actors = {row["actor"] for row in atlas.audit.tail(2000)}
        bp.hold("all five catalogued agents are wired and reached",
                tuple(atlas._workers) == AGENTS and set(AGENTS) <= actors,
                f"{len(atlas._workers)} workers, "
                f"{len(set(AGENTS) & actors)} in the audit trail")
        print()
        controller = fleet.controller
        return bp.report(trailer=(
            f"commits: {len(fleet.repo.order)}; pipelines: "
            f"{len(fleet.pipeline.runs)} "
            f"({sum(r.completed for r in fleet.pipeline.runs)} completed); "
            f"images built: {len(fleet.pipeline.build.registry)}",
            f"leases issued: {len(controller.issued)}; lapsed: "
            f"{len(controller.lapsed)}; probes: "
            f"{sum(e.kind == 'probe' for e in controller.events)}",
            f"requests refused at the sources: {len(fleet.gateway.refused)}",
        ))
    finally:
        atlas.close()
        fleet.close()


def _ci(bp: Blueprint, fleet: Fleet) -> str:
    _section("7. The CI test stage: unit tests, lint, security, then build")
    repo, pipeline = fleet.repo, fleet.pipeline
    first = repo.commit(initial_tree(), "platform", "fleet, sources, agents")
    outcomes = {}
    for defect, source in defects().items():
        if defect == "crash":
            continue
        revision = repo.commit({AGENT_PATH: source}, "developer",
                               f"agent change ({defect})")
        run = pipeline.run(revision)
        outcomes[defect] = run
        print(f"  {defect:<10} test {run.stages.get('test'):<6} build "
              f"{run.stages.get('build', 'never ran'):<9} "
              f"{run.detail['test'][:60]}")
    restored = repo.commit({AGENT_PATH: AGENT_SOURCE}, "developer",
                           "revert the agent changes")
    clean = pipeline.run(restored)
    print(f"  clean      test {clean.stages.get('test'):<6} build "
          f"{clean.stages.get('build'):<9} {clean.detail['test']}")
    for defect, title, word in (
            ("lint", "a commit with a lint error never reaches build",
             "imported and unused"),
            ("credential", "a commit embedding a credential never reaches "
             "build", "credential"),
            ("endpoint", "a commit hardcoding an endpoint never reaches "
             "build", "hardcoded endpoint"),
            ("tests", "a commit whose unit tests fail never reaches build",
             "test failed")):
        run = outcomes[defect]
        bp.hold(title,
                run.stages.get("test") == "failed" and "build" not in
                run.stages and word in run.detail["test"]
                and run.revision not in
                {image.revision for image in
                 pipeline.build.registry.values()},
                run.detail["test"][:70])
    report = pipeline.test.reports[-1]
    bp.hold("the clean commit passes all three checks and is built",
            clean.stages.get("build") == "passed" and report.passed
            and report.tests_run == 5
            and any(image.revision == restored
                    for image in pipeline.build.registry.values()),
            f"{report.tests_run} tests, {len(report.lint)} lint, "
            f"{len(report.security)} security findings")
    stale = None
    try:
        pipeline.build.build(repo, outcomes["lint"].revision, report)
    except BuildRefused as refusal:
        stale = str(refusal)
    print(f"  a passing report offered for another tree: {stale}")
    bp.hold("build refuses a passing report made for a different tree",
            stale == "the test report is for a different tree",
            f"refused: {stale}")
    by_revision = {r.revision: r for r in pipeline.test.reports}
    bp.hold("every image in the registry has a passing report for its tree",
            all(by_revision[image.revision].passed
                and by_revision[image.revision].digest ==
                repo.tree_digest(image.revision, CODE_PATHS)
                for image in pipeline.build.registry.values())
            and len(pipeline.build.registry) == 1,
            f"{len(pipeline.build.registry)} image, "
            f"{len(pipeline.test.reports)} reports")
    return first


def _policy_path(bp: Blueprint, fleet: Fleet, good: str) -> None:
    _section("6. Source policy lives in the repository and is applied from it")
    repo, controller = fleet.repo, fleet.controller
    held = {name: (source.revision, source.capacity)
            for name, source in controller.sources.items()}
    print(f"  applied by the clean pipeline: {sorted(held)}")
    bp.hold("every source the controller holds names the commit it came from",
            set(held) == set(SOURCES) and all(
                validate_source(f"{SOURCES_DIR}{name}.json",
                                repo.read(revision, f"{SOURCES_DIR}{name}"
                                          f".json"))["capacity"] == capacity
                for name, (revision, capacity) in held.items()),
            f"{len(held)} sources, each read back at its revision")
    bp.hold("a draft manifest outside k8s/sources/ is never applied",
            "k8s/drafts/archive-c.json" in repo.files(good)
            and "archive-c" not in controller.sources,
            "archive-c is committed as a draft and not applied")

    refused_unknown = None
    try:
        controller.apply(repo, _digest("never committed"))
    except ApplyRefused as refusal:
        refused_unknown = str(refusal)
    print(f"  an uncommitted revision: {refused_unknown}")
    bp.hold("a revision that was never committed cannot be applied",
            refused_unknown is not None
            and refused_unknown.startswith("no commit"),
            f"refused: {refused_unknown}")

    before = {name: (s.capacity, s.priority, s.revision)
              for name, s in controller.sources.items()}
    bad = repo.commit({
        f"{SOURCES_DIR}archive-b.json": manifest("archive-b", "s3", "archive",
                                                 100, priority=5),
        f"{SOURCES_DIR}contended.json": manifest("contended", "api",
                                                 "contended", -5)},
        "operator", "raise archive-b priority, cut contended")
    run = fleet.pipeline.run(bad)
    after = {name: (s.capacity, s.priority, s.revision)
             for name, s in controller.sources.items()}
    print(f"  a revision with one invalid manifest: deploy "
          f"{run.stages.get('deploy')}, {run.detail.get('deploy', '')[:60]}")
    bp.hold("one invalid manifest refuses its whole revision",
            run.stages.get("deploy") == "failed" and not run.completed
            and "contended.json" in run.detail["deploy"]
            and after == before,
            "archive-b's valid change was not applied either")
    fixed = repo.commit({f"{SOURCES_DIR}contended.json":
                         manifest("contended", "api", "contended", 100),
                         f"{SOURCES_DIR}archive-b.json":
                         manifest("archive-b", "s3", "archive", 100)},
                        "operator", "undo")
    fleet.pipeline.run(fixed)

    review = repo.diff(bad, fixed)
    print("  review of the fix:")
    for line in review[:8]:
        print(f"    {line}")
    bp.hold("the review diff names the changed file and line",
            f"--- a/{SOURCES_DIR}contended.json" in review
            and '-    "capacity": -5,' in review
            and '+    "capacity": 100,' in review,
            f"{len(review)} diff lines over "
            f"{sum(line.startswith('--- ') for line in review)} files")
    twin = repo.copy()
    blob = twin.commits[good].tree[f"{SOURCES_DIR}contended.json"]
    twin.blobs[blob] = twin.blobs[blob].replace("100", "1000")
    tampered = twin.verify()
    print(f"  history: {len(repo.order)} commits verify; a copy with one "
          f"edited blob reports {len(tampered)} problems")
    bp.hold("the history verifies, and a tampered copy does not",
            repo.verify() == [] and len(tampered) >= 1,
            f"{len(repo.order)} commits; tampered: {tampered[:1]}")


def _rollout(bp: Blueprint, fleet: Fleet) -> None:
    _section("8. The deploy stage waits on rollout status")
    pipeline, journal = fleet.pipeline, fleet.journal
    first = next(run for run in pipeline.runs if run.completed)
    pods = first.rollout.pods if first.rollout else []
    print(f"  clean rollout: {len(pods)} pods, status "
          f"{first.rollout.status if first.rollout else None}")
    bp.hold("the pipeline completes only after every pod is ready",
            len(pods) == sum(w["replicas"] for w in
                             DEPLOYMENT["workloads"].values())
            and all(pod.state == "ready" for pod in pods)
            and first.completed_seq > max(pod.ready_seq for pod in pods),
            f"pipeline completed at #{first.completed_seq}, last pod ready "
            f"at #{max((pod.ready_seq for pod in pods), default=0)}")
    serving = fleet.cluster.current
    crash = fleet.repo.commit({AGENT_PATH: defects()["crash"]}, "developer",
                              "rename the controller variable")
    run = pipeline.run(crash)
    crashed = run.rollout.pods if run.rollout else []
    print(f"  crashing image: test {run.stages.get('test')}, build "
          f"{run.stages.get('build')}, deploy {run.stages.get('deploy')}")
    if crashed:
        print(f"    {crashed[0].name}: {crashed[0].reason}")
    bp.hold("an image that crashes at startup fails its rollout",
            run.stages.get("test") == "passed" and crashed
            and all(pod.state in ("crashed", "terminated") for pod in crashed)
            and run.rollout.status == "failed",
            f"CI passed it; {sum(p.state == 'crashed' for p in crashed)} of "
            f"{len(crashed)} pods crashed")
    bp.hold("a failed rollout does not complete its pipeline",
            not run.completed and run.stages.get("deploy") == "failed"
            and "realtime-sync" not in run.stages,
            f"deploy: {run.detail.get('deploy')}")
    still = fleet.cluster.ready()
    bp.hold("a failed rollout leaves the previous pods serving",
            fleet.cluster.current is serving and len(still) == len(pods)
            and all(pod.agent.work()[0] == 200 for pod in still),
            f"{len(still)} pods of the previous image answered")
    fleet.repo.commit({AGENT_PATH: AGENT_SOURCE}, "developer",
                      "revert the rename")
    fleet.pipeline.run(fleet.repo.head)


def _discovery(bp: Blueprint, fleet: Fleet, atlas: Atlas) -> None:
    _section("5. Agents learn sources and headers from the controller")
    deployed = fleet.cluster.current.image.source
    findings = security_findings(AGENT_PATH, deployed)
    print(f"  security findings in the deployed agent code: {findings}")
    bp.hold("the deployed agent code carries no endpoint or credential",
            findings == [] and LEASE_HEADER not in deployed
            and not any(name in deployed for name in SOURCES),
            "no URL, address, credential, source name or header name")
    pods = fleet.cluster.ready()
    leaked = [pod.name for pod in pods for value in pod.env.values()
              if value in SOURCES or fleet.gateway.url in value]
    bp.hold("each pod's environment names the controller and no source",
            pods and not leaked and all(
                set(pod.env) == {"AGENT_NAME", "AGENT_KIND", "SOURCE_POOL",
                                 "AGENT_RATE", "CONTROLLER_URL"}
                for pod in pods),
            f"{len(pods)} pods; environment keys "
            f"{sorted(pods[0].env) if pods else []}")
    results = {}
    for _, capability, tool in WORKLOADS:
        results[capability] = _work(atlas, capability, tool)
        served = results[capability].get("served", [])
        print(f"  {tool:<14}: {[(s['pod'], s['status'], s['source']) for s in served]}")
    issued = fleet.controller.issued
    matched = all(
        pod.agent.lease == fleet.controller.describe(issued[
            pod.agent.lease["lease"]]) | {"expires": pod.agent.lease[
                "expires"]}
        for pod in pods)
    bp.hold("every pod works at the endpoint and headers it was issued",
            matched and all(entry["status"] == 200
                            for result in results.values()
                            for entry in result.get("served", []))
            and sum(len(r.get("served", [])) for r in results.values())
            == len(pods),
            f"{len(pods)} pods served through their own leases")
    data_url = fleet.controller.endpoint(fleet.controller.sources[
        "archive-a"]) + "/data"
    bare = _get(data_url, {})
    guessed = _get(data_url, {LEASE_HEADER: secrets.token_urlsafe(24)})
    print(f"  no header: {bare}; guessed token: {guessed}")
    bp.hold("a source refuses a request with no lease header",
            bare == 401, f"status {bare}")
    bp.hold("a source refuses a guessed lease token",
            guessed == 403, f"status {guessed}")
    tokens = [lease.token for lease in issued.values()]
    bp.hold("every lease carries its own token",
            len(tokens) == len(set(tokens)) == len(issued),
            f"{len(tokens)} leases, {len(set(tokens))} distinct tokens")


def _get(url: str, headers: Mapping[str, str]) -> int:
    try:
        with urllib.request.urlopen(urllib.request.Request(
                url, headers=dict(headers)), timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def _agent(fleet: Fleet, name: str, pool: str, rate: int) -> Any:
    image = fleet.cluster.current.image
    agent_class = load_agent_class(image.source, f"image:{image.digest[:12]}")
    return agent_class(name, "api-bot", pool, rate,
                       fleet.controller_server.url)


def _start(agent: Any) -> int:
    try:
        agent.start()
        return 200
    except RuntimeError:
        return 409


def _leases(bp: Blueprint, fleet: Fleet) -> None:
    _section("1, 2. Sixty-second leases, renewed only by their owner")
    clock, controller = fleet.clock, fleet.controller
    holder = _agent(fleet, "holder", "contended", 100)
    waiter = _agent(fleet, "waiter", "contended", 10)
    holder.start()
    t0 = clock.now()
    issued = holder.lease["expires"] - t0
    terms = {e.detail["expires"] - e.detail["at"]
             for e in controller.events if e.kind == "issued"}
    bp.hold("every lease is issued for sixty seconds",
            issued == LEASE_SECONDS and terms == {LEASE_SECONDS},
            f"holder's lease {issued:g} seconds; every term issued so far: "
            f"{sorted(terms)}")
    first = _start(waiter)
    fleet.cluster.tick(30)
    status, body = holder.renew()
    renewed = body.get("expires")
    print(f"  t+30: holder renews -> expires t+{renewed - t0:g}")
    bp.hold("a renewal extends the lease to sixty seconds from the renewal",
            status == 200 and renewed == clock.now() + LEASE_SECONDS,
            f"renewed at t+{clock.now() - t0:g}, expires t+{renewed - t0:g}")
    fleet.cluster.tick(59)
    second = _start(waiter)
    print(f"  t+89: waiter asks -> {second} (holder's lease runs to t+90)")
    bp.hold("a held source is not reassigned before its lease ends",
            first == 409 and second == 409 and waiter.lease is None,
            f"waiter refused at t+0 and t+89")
    fleet.cluster.tick(2)
    third = _start(waiter)
    print(f"  t+91: holder stopped renewing; waiter asks -> {third}, "
          f"source {waiter.lease and waiter.lease['source']}")
    lapsed = holder.lease["lease"] in controller.lapsed
    bp.hold("an unrenewed lease expires and its source is reassigned",
            third == 200 and lapsed
            and waiter.lease["source"] == "contended",
            f"holder's lease lapsed; waiter holds contended")
    renew_status, renew_body = holder.renew()
    work_status, _ = holder.work()
    print(f"  the dead holder renews -> {renew_status} {renew_body}; "
          f"reads -> {work_status}")
    bp.hold("a lapsed lease cannot be renewed",
            renew_status == 410 and renew_body == {"error": "lease expired"},
            f"{renew_status} {renew_body}")
    bp.hold("the dead agent's headers no longer open the source",
            work_status == 403, f"status {work_status}")

    intruder = _agent(fleet, "intruder", "contended", 10)
    intruder.lease = dict(waiter.lease)
    before = controller.leases[waiter.lease["lease"]].expires
    clock.advance(5)
    status, body = intruder.renew()
    after = controller.leases[waiter.lease["lease"]]
    print(f"  intruder renews the waiter's lease -> {status} {body}")
    bp.hold("a renewal from an agent that is not the owner says 'not owner'",
            status == 403 and body == {"error": "not owner"},
            f"{status} {body}")
    bp.hold("the refused renewal leaves the owner's lease as it was",
            after.expires == before and after.agent == "waiter"
            and waiter.renew()[0] == 200,
            "expiry unchanged; the owner can still renew")
    fleet.cluster.tick(61)


def _capacity(bp: Blueprint, fleet: Fleet) -> None:
    _section("3. Allocation is bounded by each source's declared capacity")
    controller = fleet.controller
    capacity = controller.sources["contended"].capacity
    contenders = [_agent(fleet, f"burst-{n:02d}", "contended", 30)
                  for n in range(12)]
    gate = threading.Barrier(len(contenders))
    outcomes: dict[str, int] = {}

    def contend(agent: Any) -> None:
        gate.wait()
        outcomes[agent.name] = _start(agent)

    threads = [threading.Thread(target=contend, args=(agent,))
               for agent in contenders]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    granted = sorted(name for name, status in outcomes.items()
                     if status == 200)
    load = controller.load("contended")
    print(f"  12 agents at once, 30 rps each, capacity {capacity}: "
          f"{len(granted)} granted, load {load}")
    bp.hold("concurrent requests never lease past a source's capacity",
            len(outcomes) == 12 and len(granted) == capacity // 30
            and load == 30 * len(granted) <= capacity,
            f"{len(granted)} of 12 granted, {load} of {capacity} rps")
    refused = [a for a in contenders if a.name not in granted]
    bp.hold("a request that would exceed capacity is refused, not queued",
            refused and all(a.lease is None and outcomes[a.name] == 409
                            for a in refused)
            and not any(lease.agent.startswith("burst") and
                        lease.agent not in granted
                        for lease in controller.issued.values()),
            f"{len(refused)} refused at once with 409")

    cut = fleet.repo.commit({f"{SOURCES_DIR}contended.json":
                             manifest("contended", "api", "contended", 30)},
                            "operator", "lower contended to 30 rps")
    run = fleet.pipeline.run(cut)
    late = _agent(fleet, "late", "contended", 10)
    late_status = _start(late)
    winner = next(a for a in contenders if a.name in granted)
    renew_status, renew_body = winner.renew()
    print(f"  operator commits capacity 30; pipeline "
          f"{'completed' if run.completed else 'failed'}; a new request -> "
          f"{late_status}; a renewal -> {renew_status} {renew_body}")
    bp.hold("an operator's committed capacity cut stops new assignments",
            run.completed and controller.sources["contended"].capacity == 30
            and controller.sources["contended"].revision == cut
            and late_status == 409,
            f"applied at {cut[:12]}; new request refused")
    bp.hold("a renewal that would hold a source over capacity is refused",
            renew_status == 409 and renew_body == {"error": "over capacity"},
            f"{renew_status} {renew_body}")
    fleet.cluster.tick(61)
    refill = [_agent(fleet, f"refill-{n}", "contended", 15) for n in range(3)]
    refilled = [_start(agent) for agent in refill]
    print(f"  sixty seconds later the burst has drained; three 15 rps "
          f"requests -> {refilled}")
    bp.hold("after the drain, the lowered capacity is what is allocated",
            refilled == [200, 200, 409] and controller.load("contended") == 30,
            f"load {controller.load('contended')} of 30")


def _health(bp: Blueprint, fleet: Fleet, atlas: Atlas) -> None:
    _section("4. Health checks before assignment, and real-time rebalancing")
    controller, gateway = fleet.controller, fleet.gateway
    fleet.gateway.fail("cache-0")
    mark = len(controller.events)
    probe_agent = _agent(fleet, "probe-agent", "feature-cache", 5)
    status = _start(probe_agent)
    window = controller.events[mark:]
    kinds = [(e.kind, e.source, e.detail.get("healthy")) for e in window]
    print(f"  cache-0 fails; a request for feature-cache -> {status} on "
          f"{probe_agent.lease and probe_agent.lease['source']}")
    print(f"    {kinds}")
    bp.hold("a failed source is probed and marked before anything is "
            "assigned",
            status == 200 and probe_agent.lease["source"] == "cache-1"
            and ("probe", "cache-0", False) in kinds
            and kinds.index(("probe", "cache-0", False)) <
            kinds.index(("issued", "cache-1", None))
            and not controller.sources["cache-0"].available,
            "cache-0 probed and marked unavailable, then cache-1 issued")

    gateway.fail("archive-a")
    on_a = sorted(lease.agent for lease in controller.leases.values()
                  if lease.source == "archive-a")
    sync = _work(atlas, "controller", "reconcile")
    moved = sync.get("moved", [])
    print(f"  archive-a fails; reconcile moves {len(moved)} leases, "
          f"unavailable {sync.get('unavailable')}")
    bp.hold("reconcile moves leases off a failed source",
            on_a and len(moved) >= len(on_a) and not any(
                lease.source in ("archive-a", "cache-0")
                for lease in controller.leases.values()),
            f"{len(moved)} moved; agents that were on archive-a: {on_a}")
    processed = _work(atlas, "data-processor", "process data")
    inferred = _work(atlas, "inference-worker", "run inference")
    served = processed.get("served", []) + inferred.get("served", [])
    print(f"  data processors: {[(s['pod'], s['status'], s['source']) for s in processed.get('served', [])]}")
    bp.hold("moved agents learn their new source through /resync",
            served and all(s["status"] == 200 for s in served)
            and processed.get("resynced", 0) >= 1
            and {s["source"] for s in processed["served"]} == {"archive-b"},
            f"{processed.get('resynced')} data processors resynced to "
            f"archive-b")

    gateway.recover("archive-a")
    _work(atlas, "controller", "reconcile")
    newcomer = _agent(fleet, "newcomer", "archive", 20)
    back = _start(newcomer)
    print(f"  archive-a recovers; the next archive request -> {back} on "
          f"{newcomer.lease and newcomer.lease['source']}")
    bp.hold("a recovered source is assigned again after a passing probe",
            back == 200 and newcomer.lease["source"] == "archive-a"
            and controller.sources["archive-a"].available,
            "archive-a, now least loaded, was chosen")

    unprobed = []
    last: dict[str, bool] = {}
    previous_seq: dict[str, int] = {}
    for event in controller.events:
        if event.kind == "probe":
            last[event.source] = event.detail["healthy"]
            previous_seq[event.source] = event.seq
        elif event.kind == "issued":
            if not last.get(event.source) or \
                    previous_seq.get(event.source) != event.seq - 1:
                unprobed.append(event.detail["lease"])
    issued = sum(e.kind == "issued" for e in controller.events)
    bp.hold("no lease was ever issued without a passing probe just before it",
            issued == len(controller.issued) and not unprobed,
            f"{issued} leases, each preceded by its source's passing probe")


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
