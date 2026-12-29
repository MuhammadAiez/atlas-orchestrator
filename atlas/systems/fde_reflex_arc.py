"""FDE Reflex Arc Infrastructure, running on Atlas.

    atlas systems run fde-reflex-arc

No API key, no network beyond loopback, no dependencies.

## What this is

The second of the 40 systems catalogued in github.com/MuhammadAiez/agent-atlas
- "FDE Reflex Arc Infrastructure", designed 2026-09-22 - executing on this
orchestrator. A hub-and-spoke Forward Deployment Engineering blueprint: edge
Spokes run a ReflexAgent that samples host state, evaluates it against
declarative invariants, and either autofixes locally or escalates to a central
Hub, where a Correlator turns repeated field violations into feedback for the
golden-path registry.

## The rule worth running it for

> "Spokes must not depend on the Hub for runtime operation; the Hub governs
> and evolves but does not execute, so sites degrade gracefully instead of
> failing if it goes dark."

That is falsifiable, so this script falsifies it. Scene 2 **stops the Hub**
and runs the same Spoke cycle again. Sampling, invariant evaluation and local
autofix all still succeed; the escalation finds nobody home and spools the
event to local disk instead of raising. The Spoke's run comes back ok, and
Scene 4 shows the spool draining once the Hub returns.

A system that merely *claimed* hub-independence would pass no test. This one
is measured with the Hub's socket closed.

## What this is not

The source specifies Python with asyncio, FastAPI + Pydantic, NATS JetStream,
Redis, httpx, psutil, Docker Compose, Telegraf/Prometheus, Fluent Bit, and
Rego (OPA) policy-as-code. None of that is reproduced: Atlas has no
dependencies and this example adds none. The standard library stands in -
`http.server` for the FastAPI ingester, `urllib` for httpx, `sqlite3` for
Redis, a JSON file for `invariants.yaml`, and synthetic telemetry for psutil.

Three things are **not implemented** and the script says so when it runs:

- **Rego / OPA.** Remediation policy is expressed as Atlas policy plus a
  declarative rule table, not as `policies/remediation.rego`. The *role* is
  the same - policy-as-code consulted locally before an autofix - but no Rego
  is parsed or evaluated.
- **NATS JetStream.** Events move over Atlas's own in-process bus and the
  loopback ingester. There is no durable stream, no replay, no at-least-once
  delivery across processes.
- **Image signing.** Scene 3 gates artifacts on provenance metadata and a
  checksum, which is a stand-in for signature verification. No cryptographic
  signature is produced or checked.

## The governance, which is theirs and not invented

The source stated eight rules. Six are enforced here as mechanisms; two are
declared unimplemented rather than quietly dropped.

| Rule | How it is enforced here |
|---|---|
| Spokes must not depend on the Hub for runtime operation | measured with the Hub stopped - Scene 2 |
| The Hub governs and evolves but does not execute | every `remediate_*` tool is scoped to the `reflex` capability; the Hub may only `dispatch_remote_action` |
| Autofix is gated on a local policy query | one risk-rated tool per remediation through the Atlas policy gate; `remediate_reimage_spoke` is HIGH and needs approval |
| Policy-as-code gates every artifact before distribution | `admit_artifact` refuses the cache write, and a scoped postcondition fails the run - see the note below |
| Each Spoke keeps a local artifact cache and does not fetch at runtime | `fetch_artifact_at_runtime` is on the policy deny list |
| Hub event storage is bounded per site (Redis ltrim, newest 1000) | enforced in the sqlite ingester, asserted in Scene 5 |
| Every Spoke runs pull-based GitOps reconciliation on its own schedule | **not implemented** - there is no scheduler here; drift is detected, not reconciled from git |
| Images are signed; logs retained 30 days hot / 1 year cold | **not implemented** - no signatures, no retention tiers |

**On the admission gate, precisely:** it is enforced twice, and the two
mechanisms do different jobs. `admit_artifact` refuses to write a bad
artifact into the cache, so the cache is protected whatever the caller does
with the result. The scoped postcondition fails the *run*, so a pipeline that
trusts `result.ok` cannot proceed over an artifact that was quietly refused.
Removing the postcondition does not poison the cache - it makes a refusal
look like a success, which is the subtler failure. Both are tested, and the
first version of that test asserted the wrong one.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from ..blueprint import Blueprint
from ..console import banner, use_utf8_stdout
from ..model import Risk, Step
from ..policy import Policy
from ..runtime import Atlas
from ..verify import has_keys

# --- the declarative invariants (stands in for invariants.yaml) -------------

INVARIANTS = {
    "cpu_percent": {"max": 85.0, "remediation": "drop_caches"},
    "memory_percent": {"max": 90.0, "remediation": "restart_agent"},
    "disk_free_percent": {"min": 10.0, "remediation": "prune_images"},
    "config_hash": {"equals": None, "remediation": "resync_config"},
    "heartbeat_age_s": {"max": 60.0, "remediation": "reimage_spoke"},
}

# Remediation risk (stands in for policies/remediation.rego). The *values*
# are the policy: a cache drop is cheap and local, a reimage destroys the
# site's state and must not happen without a human.
REMEDIATION_RISK = {
    "drop_caches": Risk.LOW,
    "prune_images": Risk.LOW,
    "resync_config": Risk.MEDIUM,
    "restart_agent": Risk.MEDIUM,
    "reimage_spoke": Risk.HIGH,
}

GOLDEN_CONFIG = '{"channel": "stable", "telemetry": true}'
GOLDEN_HASH = hashlib.sha256(GOLDEN_CONFIG.encode()).hexdigest()[:16]

CORRELATION_WINDOW_S = 300.0
CORRELATION_THRESHOLD = 3
EVENTS_PER_SITE = 1000

#: Artifact admission cases: the label, and whether the gate must admit it.
#: Hoisted out of the loop so the blueprint can declare them by name before
#: the run - an outcome the blueprint cannot see is an outcome that can go
#: missing without anyone noticing.
ADMISSION_CASES = (
    ("complete provenance", True),
    ("no source commit or dependency manifest", False),
    ("checksum mismatch", False),
)


# --- the Hub: a loopback ingester (stands in for FastAPI + Redis) -----------


class HubStore:
    """Per-site event lists, bounded to the newest ``EVENTS_PER_SITE``.

    Redis would do this with LPUSH + LTRIM. The bound is the governance rule,
    not an implementation detail, so it is enforced on every write rather
    than swept up later.
    """

    def __init__(self, path: Path):
        self.path = path
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS events ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " site TEXT NOT NULL, violation TEXT NOT NULL,"
            " at REAL NOT NULL, payload TEXT NOT NULL)")
        self.db.commit()
        self.lock = threading.Lock()

    def push(self, site: str, violation: str, at: float, payload: dict) -> int:
        with self.lock:
            self.db.execute(
                "INSERT INTO events (site, violation, at, payload)"
                " VALUES (?, ?, ?, ?)",
                (site, violation, at, json.dumps(payload)))
            # LTRIM: keep only the newest EVENTS_PER_SITE for this site.
            self.db.execute(
                "DELETE FROM events WHERE site = ? AND id NOT IN ("
                "  SELECT id FROM events WHERE site = ?"
                "  ORDER BY id DESC LIMIT ?)",
                (site, site, EVENTS_PER_SITE))
            self.db.commit()
            return self.count(site)

    def count(self, site: str) -> int:
        row = self.db.execute("SELECT COUNT(*) FROM events WHERE site = ?",
                              (site,)).fetchone()
        return int(row[0])

    def recent(self, violation: str, since: float) -> list[tuple[str, float]]:
        return [(r[0], r[1]) for r in self.db.execute(
            "SELECT site, at FROM events WHERE violation = ? AND at >= ?",
            (violation, since))]

    def oldest_id(self, site: str) -> int | None:
        row = self.db.execute(
            "SELECT MIN(id) FROM events WHERE site = ?", (site,)).fetchone()
        return row[0]

    def close(self) -> None:
        with self.lock:
            self.db.close()


class _HttpServer(HTTPServer):
    request_queue_size = 64


class HubController:
    """POST /events ingests; POST /remote-action is the Spoke's endpoint.

    Stands in for the FastAPI service. It is a real socket on loopback so
    that stopping it is a real outage rather than a mocked one.
    """

    def __init__(self, store: HubStore):
        self.store = store
        self.received: list[dict] = []
        store_ref, received_ref = store, self.received

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.path != "/events":
                    self.send_response(404)
                    self.end_headers()
                    return
                received_ref.append(body)
                total = store_ref.push(body["site"], body["violation"],
                                       body.get("at", time.time()), body)
                payload = json.dumps({"ingested": True, "site_events": total})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload.encode())

            def log_message(self, *args):  # silence
                return

        self.server = _HttpServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/events"
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        """Go dark. The socket closes; nothing is mocked."""
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


# --- the Spoke's tools ------------------------------------------------------


def sample_host(site: str, pressure: str = "none") -> dict:
    """Synthetic telemetry. psutil would supply this on a real host."""
    reading = {
        "site": site,
        "cpu_percent": 12.0,
        "memory_percent": 41.0,
        "disk_free_percent": 62.0,
        "config_hash": GOLDEN_HASH,
        "heartbeat_age_s": 2.0,
    }
    if pressure == "cpu":
        reading["cpu_percent"] = 97.5
    elif pressure == "disk":
        reading["disk_free_percent"] = 3.0
    elif pressure == "drift":
        reading["config_hash"] = hashlib.sha256(b"edited by hand").hexdigest()[:16]
    elif pressure == "dead":
        reading["heartbeat_age_s"] = 900.0
    return reading


def evaluate_invariants(reading: dict) -> dict:
    """Compare a reading against the invariants. No side effects."""
    violations = []
    for name, rule in INVARIANTS.items():
        value = reading.get(name)
        if "max" in rule and isinstance(value, (int, float)) \
                and value > rule["max"]:
            violations.append({"invariant": name, "value": value,
                               "limit": rule["max"], "kind": "above_max",
                               "remediation": rule["remediation"]})
        if "min" in rule and isinstance(value, (int, float)) \
                and value < rule["min"]:
            violations.append({"invariant": name, "value": value,
                               "limit": rule["min"], "kind": "below_min",
                               "remediation": rule["remediation"]})
        if "equals" in rule and name == "config_hash" and value != GOLDEN_HASH:
            violations.append({"invariant": name, "value": value,
                               "limit": GOLDEN_HASH, "kind": "drift",
                               "remediation": rule["remediation"]})
    return {"site": reading["site"], "violations": violations,
            "healthy": not violations}


def make_spoke(root: Path):
    """The Spoke's local state: artifact cache and the escalation spool."""
    cache = root / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    spool = root / "spool.jsonl"

    def remediation(kind: str):
        """One autofix, as its own tool, so the gate sees its real risk.

        Rego would answer "may this remediation run here?" per action. Atlas
        answers it with the policy gate, which needs the risk attached to the
        action - hence a tool per remediation rather than one that branches.
        """

        def apply(report: dict) -> dict:
            applied = [v["remediation"] for v in report["violations"]
                       if v["remediation"] == kind]
            if not applied:
                return {"site": report["site"], "applied": [], "fixed": False,
                        "local": True, "reason": f"no violation wants {kind}"}
            if kind == "resync_config":
                (cache / "config.json").write_text(GOLDEN_CONFIG,
                                                   encoding="utf-8")
            return {"site": report["site"], "applied": applied,
                    "fixed": True, "local": True, "remediation": kind}

        apply.__name__ = f"remediate_{kind}"
        apply.__doc__ = (f"Autofix {kind!r} on the Spoke. Reached only "
                         f"through the `reflex` capability.")
        return apply

    def escalate_event(report: dict, hub_url: str) -> dict:
        """Send to the Hub; spool locally if the Hub is dark.

        This is the hub-independence rule as code. A Spoke that raised here
        would take the site down with the Hub, which is precisely what the
        blueprint forbids.
        """
        if not report["violations"]:
            return {"site": report["site"], "escalated": False,
                    "spooled": False, "reason": "nothing to escalate"}
        body = json.dumps({
            "site": report["site"],
            "violation": report["violations"][0]["invariant"],
            "at": time.time(),
            "violations": report["violations"],
        }).encode()
        request = urllib.request.Request(
            hub_url, data=body, method="POST",
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=2) as response:
                answer = json.loads(response.read())
            return {"site": report["site"], "escalated": True,
                    "spooled": False, "hub": answer}
        except (urllib.error.URLError, OSError) as exc:
            with spool.open("a", encoding="utf-8") as handle:
                handle.write(body.decode() + "\n")
            return {"site": report["site"], "escalated": False,
                    "spooled": True, "reason": f"hub unreachable: {exc!s}"[:80]}

    def flush_spool(hub_url: str) -> dict:
        """Store-and-forward: deliver what was spooled while the Hub was dark."""
        if not spool.exists():
            return {"delivered": 0, "remaining": 0}
        lines = [l for l in spool.read_text(encoding="utf-8").splitlines() if l]
        delivered, left = 0, []
        for line in lines:
            request = urllib.request.Request(
                hub_url, data=line.encode(), method="POST",
                headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(request, timeout=2):
                    delivered += 1
            except (urllib.error.URLError, OSError):
                left.append(line)
        spool.write_text("\n".join(left) + ("\n" if left else ""),
                         encoding="utf-8")
        return {"delivered": delivered, "remaining": len(left)}

    def admit_artifact(artifact: dict) -> dict:
        """The admission gate: provenance and checksum, or it stays out.

        Stands in for signature verification plus static analysis. What it
        actually checks is that provenance is complete and the bytes match
        their declared digest.
        """
        required = ("name", "source_commit", "built_at", "dependencies",
                    "sha256", "body")
        missing = [field for field in required if not artifact.get(field)]
        digest = hashlib.sha256(
            str(artifact.get("body", "")).encode()).hexdigest()
        checksum_ok = digest == artifact.get("sha256")
        admitted = not missing and checksum_ok
        if admitted:
            (cache / f"{artifact['name']}.json").write_text(
                json.dumps(artifact), encoding="utf-8")
        return {"name": artifact.get("name", "?"), "admitted": admitted,
                "missing_provenance": missing, "checksum_ok": checksum_ok,
                "signature_verified": False}

    def serve_from_cache(name: str) -> dict:
        path = cache / f"{name}.json"
        return {"name": name, "served_from_cache": path.exists()}

    def fetch_artifact_at_runtime(name: str, url: str) -> dict:
        """Never runs: the policy deny list refuses it before execution."""
        raise AssertionError(
            "a runtime artifact fetch executed - the deny list did not hold")

    remediations = {kind: remediation(kind) for kind in REMEDIATION_RISK}
    return (remediations, escalate_event, flush_spool, admit_artifact,
            serve_from_cache, fetch_artifact_at_runtime, cache, spool)


# --- the Hub's tools --------------------------------------------------------


def make_hub_tools(store: HubStore, hub: HubController):
    def dispatch_remote_action(site: str, action: str) -> dict:
        """The Hub asks; it does not act. The Spoke performs the remediation."""
        return {"site": site, "dispatched": action, "executed_by": "spoke"}

    def correlate_violations(violation: str, now: float | None = None) -> dict:
        """Count the same violation across sites inside the window."""
        moment = time.time() if now is None else now
        rows = store.recent(violation, moment - CORRELATION_WINDOW_S)
        sites = sorted({site for site, _ in rows})
        return {"violation": violation, "events": len(rows),
                "sites": sites, "window_s": CORRELATION_WINDOW_S,
                "crosses_threshold": len(sites) >= CORRELATION_THRESHOLD}

    def compile_feedback(correlation: dict) -> dict:
        """Feed a crossed threshold back to the golden-path registry."""
        if not correlation["crosses_threshold"]:
            return {"filed": False,
                    "reason": f"{len(correlation['sites'])} site(s), "
                              f"threshold {CORRELATION_THRESHOLD}"}
        return {"filed": True, "violation": correlation["violation"],
                "sites": correlation["sites"],
                "note": "platform gap: same violation across sites in window"}

    return dispatch_remote_action, correlate_violations, compile_feedback


# --- wiring -----------------------------------------------------------------


def artifact(name: str, body: str, *, commit: str | None = "a1b2c3d",
             deps: str | None = "none", corrupt: bool = False) -> dict:
    return {
        "name": name,
        "source_commit": commit,
        "built_at": "2026-09-22T10:00:00Z",
        "dependencies": deps,
        "sha256": hashlib.sha256(
            (body + ("x" if corrupt else "")).encode()).hexdigest(),
        "body": body,
    }


def artifact_admitted(step: Step, output) -> tuple[bool, str]:
    """Policy-as-code gate: nothing enters the cache without provenance.

    This is the rule that is easy to fake. Asserting that the gate *ran* is
    worthless; what has to hold is that a refused artifact is not cached.
    """
    if not isinstance(output, dict):
        return False, f"expected a report, got {type(output).__name__}"
    if output["admitted"]:
        return True, "provenance complete and checksum matches"
    faults = []
    if output["missing_provenance"]:
        faults.append("missing provenance: "
                      + ", ".join(output["missing_provenance"]))
    if not output["checksum_ok"]:
        faults.append("checksum mismatch")
    return False, "artifact refused admission: " + "; ".join(faults)


def build(root: Path, approvals: list, echo: bool = False,
          decisions: dict | None = None):
    """Wire the Reflex Arc: five agents, four capabilities, one deny list."""
    store = HubStore(root / "hub-events.sqlite")
    hub = HubController(store)
    (remediations, escalate_event, flush_spool, admit_artifact,
     serve_from_cache, fetch_artifact_at_runtime, cache, spool) = make_spoke(root)
    dispatch_remote_action, correlate_violations, compile_feedback = \
        make_hub_tools(store, hub)

    verdict = {"approve": True} if decisions is None else decisions

    def approver(action: str, risk: Risk, args) -> bool:
        """The on-site operator. Scene 3 shows them saying no."""
        answer = bool(verdict.get("approve", True))
        approvals.append((action, risk.value, answer))
        return answer

    atlas = Atlas(
        workspace=root,
        echo=echo,
        approver=approver,
        policy=Policy(
            # "Each Spoke keeps a local artifact cache and does not fetch
            # images at runtime." A runtime fetch is not a question to be
            # approved; it is refused.
            deny_prefixes=("fetch_artifact_at_runtime",),
            risk_ceiling=Risk.HIGH,
            approval_at=Risk.HIGH,
        ),
    )

    # The Spoke. `apply_remediation` is scoped here and nowhere else: the Hub
    # governs and evolves, but it does not execute.
    atlas.tool("sample_host", sample_host, capabilities="reflex",
               returns=("site", "cpu_percent", "config_hash"),
               description="sample host telemetry (psutil stands in)")
    atlas.tool("evaluate_invariants", evaluate_invariants, capabilities="reflex",
               returns=("site", "violations", "healthy"),
               description="evaluate a reading against invariants.json")
    for kind, risk in REMEDIATION_RISK.items():
        atlas.tool(f"remediate_{kind}", remediations[kind],
                   capabilities="reflex", risk=risk,
                   needs_approval=(risk is Risk.HIGH),
                   returns=("site", "applied", "fixed"),
                   description=f"autofix {kind!r} locally on the Spoke")
    atlas.tool("escalate_event", escalate_event, capabilities="reflex",
               returns=("site", "escalated", "spooled"),
               description="POST to the Hub, or spool locally if it is dark")
    atlas.tool("flush_spool", flush_spool, capabilities="reflex",
               returns=("delivered", "remaining"),
               description="deliver events spooled during a Hub outage")

    # Artifact distribution, gated.
    atlas.tool("admit_artifact", admit_artifact, capabilities="admission",
               returns=("name", "admitted", "missing_provenance"),
               description="gate an artifact on provenance and checksum")
    atlas.tool("serve_from_cache", serve_from_cache, capabilities="admission",
               returns=("name", "served_from_cache"),
               description="serve an artifact from the Spoke's local cache")
    atlas.tool("fetch_artifact_at_runtime", fetch_artifact_at_runtime,
               capabilities="admission", risk=Risk.MEDIUM,
               description="forbidden: fetch an image at runtime")

    # The Hub.
    atlas.tool("dispatch_remote_action", dispatch_remote_action,
               capabilities="hub", returns=("site", "dispatched"),
               description="ask a Spoke to remediate; the Spoke executes")
    atlas.tool("correlate_violations", correlate_violations,
               capabilities="correlate",
               returns=("violation", "events", "sites", "crosses_threshold"),
               description="count a violation across sites in the window")
    atlas.tool("compile_feedback", compile_feedback, capabilities="correlate",
               returns=("filed",),
               description="file a platform gap against the golden path")

    atlas.worker("reflex_agent", capability="reflex")
    atlas.worker("hub_controller", capability="hub")
    atlas.worker("correlator", capability="correlate")
    atlas.worker("distribution", capability="admission")

    atlas.verifier.add(has_keys("violations", "healthy"),
                       action="evaluate_invariants")
    for kind in REMEDIATION_RISK:
        atlas.verifier.add(has_keys("applied", "fixed"),
                           action=f"remediate_{kind}")
    atlas.verifier.add(artifact_admitted, action="admit_artifact")

    atlas.hub = hub
    atlas.store = store
    atlas.cache = cache
    atlas.spool = spool
    return atlas


def spoke_cycle(site: str, pressure: str, hub_url: str,
                remediation: str) -> list[Step]:
    """One Reflex Arc pass: sample -> evaluate -> autofix -> escalate.

    ``remediation`` is the autofix the invariant table prescribes for the
    pressure being applied; it selects which risk-rated tool the plan calls.
    """
    return [
        Step("reflex", "sample_host", {"site": site, "pressure": pressure},
             label="reading"),
        Step("reflex", "evaluate_invariants", {"reading": "${reading}"},
             label="report"),
        Step("reflex", f"remediate_{remediation}", {"report": "${report}"},
             label="fix"),
        Step("reflex", "escalate_event",
             {"report": "${report}", "hub_url": hub_url}, label="escalated"),
    ]


# --- the scenes -------------------------------------------------------------


def show(atlas, result, note: str = "") -> None:
    print(f"\nok: {result.ok}   steps: {len(result.results)}   "
          f"{result.duration:.2f}s")
    if result.halted_reason:
        print(f"halted: {result.halted_reason}")
    if note:
        print(note)
    for item in result.results:
        mark = "ok " if item.ok else "REFUSED"
        value = item.output if item.ok else item.error
        print(f"  [{mark}] {item.step.capability}/{item.step.action}: "
              f"{str(value)[:88]}")


def blueprint() -> Blueprint:
    """What this run promises, declared before it runs.

    The admission cases and the storage bound come from ADMISSION_CASES and
    EVENTS_PER_SITE, so the declaration cannot drift from the loop and the
    check that answer them.
    """
    bp = Blueprint("Blueprint outcomes", width=52)
    bp.declare(
        "hub-up cycle completes",
        "event reached the Hub",
        "Spoke keeps running with the Hub dark",
        "autofix still applied locally",
        "event spooled rather than lost or raised",
        "no escalation while dark",
        "a HIGH-risk reimage is refused when the operator says no",
        "the same reimage proceeds once approved",
        "the reimage asked a human both times",
        "Hub may dispatch",
        "Hub may not execute remediation",
    )
    bp.declare_each(f"artifact admission: {label}"
                    for label, _ in ADMISSION_CASES)
    bp.declare(
        "served from the local cache",
        "runtime fetch denied",
        "spooled event delivered once the Hub returned",
        "repeated violation across sites files a platform gap",
        "a single site does not file a platform gap",
        f"site storage bounded at {EVENTS_PER_SITE}",
        "the oldest events are the ones dropped",
        "the run trail is retrievable by run id",
        "the capability refusal is audited",
        "the deny-list refusal is audited",
    )
    return bp


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default=".fde-reflex-arc-run")
    parser.add_argument("--echo", action="store_true",
                        help="stream audit rows as they happen")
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
    approvals: list = []
    decisions = {"approve": True}
    atlas = build(root, approvals, echo=args.echo, decisions=decisions)
    check = bp.hold

    banner("FDE Reflex Arc Infrastructure  (agent-atlas, 2026-09-22)")
    print("Stands in for: FastAPI->http.server, Redis->sqlite3, httpx->urllib,")
    print("psutil->synthetic telemetry, invariants.yaml->JSON.")
    print("NOT implemented: Rego/OPA, NATS JetStream, image signing,")
    print("GitOps reconciliation, log retention tiers.")
    print("\nhubs and capabilities:")
    for capability, actions in sorted(atlas.capability_catalog().items()):
        print(f"  {capability:<11} {', '.join(sorted(actions))}")

    try:
        atlas.hub.start()
        hub_url = atlas.hub.url
        print(f"\nhub ingester listening on {hub_url}")

        # -- 1 ------------------------------------------------------------
        banner("1. Spoke cycle with the Hub up")
        print("CPU pressure on site-alpha. The invariant table prescribes")
        print("drop_caches, which is LOW risk and needs no approval.")
        atlas.plan(spoke_cycle("site-alpha", "cpu", hub_url, "drop_caches"))
        up = atlas.run("reflex arc, hub up")
        show(atlas, up)
        escalated = up.results[-1].output if up.results[-1].ok else {}
        check("hub-up cycle completes", up.ok, f"ok={up.ok}")
        check("event reached the Hub", bool(escalated.get("escalated")),
              f"escalated={escalated.get('escalated')}")

        # -- 2 ------------------------------------------------------------
        banner("2. The Hub goes dark")
        print("Stopping the Hub's socket - a real outage, nothing mocked.")
        atlas.hub.stop()
        print("hub stopped.\n")
        print("Same cycle, same Spoke. Disk pressure this time.")
        atlas.plan(spoke_cycle("site-alpha", "disk", hub_url, "prune_images"))
        dark = atlas.run("reflex arc, hub dark")
        show(atlas, dark)
        dark_escalation = dark.results[-1].output if dark.results[-1].ok else {}
        fixed_locally = any(
            s.ok and isinstance(s.output, dict) and s.output.get("fixed")
            for s in dark.results)
        check("Spoke keeps running with the Hub dark", dark.ok,
              f"ok={dark.ok}")
        check("autofix still applied locally", fixed_locally,
              f"fixed={fixed_locally}")
        check("event spooled rather than lost or raised",
              bool(dark_escalation.get("spooled")),
              f"spooled={dark_escalation.get('spooled')}")
        check("no escalation while dark",
              dark_escalation.get("escalated") is False,
              f"escalated={dark_escalation.get('escalated')}")

        # -- 2b -----------------------------------------------------------
        banner("2b. A remediation that must not happen unasked")
        print("site-epsilon's heartbeat is 900s stale. The invariant table")
        print("prescribes reimage_spoke, which destroys the site's state:")
        print("HIGH risk, needs_approval. The gate is shown both ways.")

        decisions["approve"] = False
        atlas.plan(spoke_cycle("site-epsilon", "dead", hub_url,
                               "reimage_spoke"))
        refused = atlas.run("reimage, operator says no", halt_on_error=False)
        show(atlas, refused)
        rejected = any("ApprovalRejected" in str(r.error) or "rejected" in
                       str(r.error).lower() for r in refused.results
                       if not r.ok)
        check("a HIGH-risk reimage is refused when the operator says no",
              rejected, "approval rejected")

        decisions["approve"] = True
        atlas.plan(spoke_cycle("site-epsilon", "dead", hub_url,
                               "reimage_spoke"))
        allowed = atlas.run("reimage, operator says yes", halt_on_error=False)
        reimaged = any(r.ok and isinstance(r.output, dict)
                       and r.output.get("remediation") == "reimage_spoke"
                       for r in allowed.results)
        print(f"\n  with approval granted: reimage applied = {reimaged}")
        check("the same reimage proceeds once approved", reimaged,
              "approval granted")
        check("the reimage asked a human both times",
              sum(1 for a in approvals
                  if a[0] == "remediate_reimage_spoke") == 2,
              f"{sum(1 for a in approvals if a[0] == 'remediate_reimage_spoke')}"
              " approval requests")

        # -- 3 ------------------------------------------------------------
        banner("3. The Hub governs; it does not execute")
        print("The Hub asks the Spoke to remediate - allowed. Then it tries")
        print("to run the remediation itself, with a valid report.")
        atlas.plan([
            Step("hub", "dispatch_remote_action",
                 {"site": "site-alpha", "action": "drop_caches"},
                 label="dispatch"),
            Step("hub", "remediate_drop_caches",
                 {"report": {"site": "site-alpha",
                             "violations": [{"invariant": "cpu_percent",
                                             "remediation": "drop_caches"}]}},
                 label="hub_executes"),
        ])
        governs = atlas.run("hub tries to execute", halt_on_error=False)
        show(atlas, governs)
        denied = any("may not call" in str(s.error) for s in governs.results
                     if not s.ok)
        check("Hub may dispatch", governs.results[0].ok,
              f"ok={governs.results[0].ok}")
        check("Hub may not execute remediation", denied,
              "capability scoping refused it")

        # -- 4 ------------------------------------------------------------
        banner("4. Artifact admission, and the runtime-fetch ban")
        good = artifact("golden-path-agent", GOLDEN_CONFIG)
        no_provenance = artifact("mystery-build", "payload", commit=None,
                                 deps=None)
        tampered = artifact("tampered-agent", "payload", corrupt=True)
        candidates = {"complete provenance": good,
                      "no source commit or dependency manifest": no_provenance,
                      "checksum mismatch": tampered}
        for label, expected in ADMISSION_CASES:
            candidate = candidates[label]
            atlas.plan([Step("admission", "admit_artifact",
                             {"artifact": candidate}, label="admit")])
            outcome = atlas.run(f"admit {candidate['name']}")
            admitted = outcome.ok
            print(f"  {'[ok ]' if admitted == expected else '[BAD]'} "
                  f"{label:<44} admitted={admitted}")
            if not admitted and outcome.results:
                print(f"         {str(outcome.results[-1].error)[:84]}")
            check(f"artifact admission: {label}", admitted == expected,
                  f"admitted={admitted} expected={expected}")

        print("\nThe Spoke serves from its cache, and is refused a runtime fetch.")
        atlas.plan([
            Step("admission", "serve_from_cache",
                 {"name": "golden-path-agent"}, label="cached"),
            Step("admission", "fetch_artifact_at_runtime",
                 {"name": "golden-path-agent",
                  "url": "https://registry.example.com/golden"},
                 label="runtime_fetch"),
        ])
        cache_run = atlas.run("cache only", halt_on_error=False)
        show(atlas, cache_run)
        check("served from the local cache",
              bool(cache_run.results[0].ok
                   and cache_run.results[0].output.get("served_from_cache")),
              "cache hit")
        check("runtime fetch denied",
              any("deny list" in str(s.error) for s in cache_run.results
                  if not s.ok),
              "policy deny list refused it")

        # -- 5 ------------------------------------------------------------
        banner("5. The Hub returns: spool drains, correlator fires")
        atlas.hub = HubController(atlas.store)
        atlas.hub.start()
        print(f"new hub ingester on {atlas.hub.url}")
        atlas.plan([Step("reflex", "flush_spool",
                         {"hub_url": atlas.hub.url}, label="flushed")])
        flush = atlas.run("drain the spool")
        show(atlas, flush)
        delivered = flush.results[0].output if flush.results[0].ok else {}
        check("spooled event delivered once the Hub returned",
              delivered.get("delivered", 0) >= 1
              and delivered.get("remaining") == 0,
              f"delivered={delivered.get('delivered')} "
              f"remaining={delivered.get('remaining')}")

        print("\nThree more sites report the same violation inside the window.")
        now = time.time()
        for site in ("site-beta", "site-gamma", "site-delta"):
            atlas.store.push(site, "disk_free_percent", now,
                             {"site": site, "violation": "disk_free_percent"})
        atlas.plan([
            Step("correlate", "correlate_violations",
                 {"violation": "disk_free_percent", "now": now},
                 label="correlation"),
            Step("correlate", "compile_feedback",
                 {"correlation": "${correlation}"}, label="feedback"),
        ])
        correlated = atlas.run("correlate the field signal")
        show(atlas, correlated)
        filed = correlated.results[-1].output if correlated.results[-1].ok else {}
        check("repeated violation across sites files a platform gap",
              bool(filed.get("filed")), f"filed={filed.get('filed')}")

        print("\nA violation seen at one site only must NOT file a gap.")
        atlas.plan([
            Step("correlate", "correlate_violations",
                 {"violation": "cpu_percent", "now": now},
                 label="correlation"),
            Step("correlate", "compile_feedback",
                 {"correlation": "${correlation}"}, label="feedback"),
        ])
        lonely = atlas.run("one site only")
        single = lonely.results[-1].output if lonely.results[-1].ok else {}
        print(f"  filed={single.get('filed')}  "
              f"reason={single.get('reason')}")
        check("a single site does not file a platform gap",
              single.get("filed") is False, f"filed={single.get('filed')}")

        # -- the ltrim bound ----------------------------------------------
        banner("Hub event storage is bounded per site")
        print(f"Pushing {EVENTS_PER_SITE + 50} events for site-omega; the "
              f"blueprint caps each site at {EVENTS_PER_SITE}.")
        first_id = None
        for index in range(EVENTS_PER_SITE + 50):
            atlas.store.push("site-omega", "synthetic", now,
                             {"n": index})
            if index == 0:
                first_id = atlas.store.oldest_id("site-omega")
        held = atlas.store.count("site-omega")
        oldest = atlas.store.oldest_id("site-omega")
        print(f"  events held: {held}")
        print(f"  oldest row id: {first_id} -> {oldest} (the oldest were trimmed)")
        check(f"site storage bounded at {EVENTS_PER_SITE}",
              held == EVENTS_PER_SITE, f"held={held}")
        check("the oldest events are the ones dropped",
              oldest is not None and first_id is not None and oldest > first_id,
              f"{first_id} -> {oldest}")

        # -- the audit trail ----------------------------------------------
        banner("Audit")
        rows = atlas.audit.for_run(up.run_id)
        print(f"run {up.run_id[:12]}... has {len(rows)} audit rows")
        refusals = [r for r in atlas.audit.tail(400)
                    if r["outcome"] in ("refused", "blocked")]
        print(f"refusals recorded across the session: {len(refusals)}")
        for row in refusals[:6]:
            print(f"  {row['actor']:<14} {row['decision']:<16} "
                  f"{row['reason'][:54]}")
        check("the run trail is retrievable by run id", bool(rows),
              f"{len(rows)} rows")
        reasons = " | ".join(r["reason"] for r in refusals)
        check("the capability refusal is audited",
              "may not call 'remediate_drop_caches'" in reasons,
              "hub's execution attempt recorded")
        check("the deny-list refusal is audited",
              "fetch_artifact_at_runtime' is on the deny list" in reasons,
              "runtime fetch recorded")

        # -- verdict ------------------------------------------------------
        trailer = [f"\napprovals requested: {len(approvals)}"]
        trailer += [f"  {action} (risk {risk}) -> "
                    f"{'granted' if answer else 'REFUSED'}"
                    for action, risk, answer in approvals]
        trailer.append(f"\naudit database: {root / '.atlas' / 'audit.sqlite'}")
        trailer.append(f"spool: {atlas.spool}")
        return bp.report(trailer)
    finally:
        try:
            atlas.hub.stop()
        except Exception:
            pass
        atlas.store.close()
        atlas.close()


if __name__ == "__main__":
    raise SystemExit(main())
