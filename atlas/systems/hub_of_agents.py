"""The Hub of Agents Data Integrity Layer, running on Atlas.

    atlas systems run hub-of-agents

No API key, no network, no dependencies. Everything runs against a fixture
HTTP server on loopback.

## What this is

One of the 40 systems catalogued in github.com/MuhammadAiez/agent-atlas -
"Hub of Agents Data Integrity Layer", designed 2026-05-31 - executing on this
orchestrator. A root Hub of Agents coordinates a Swarm Hub that crawls pages
for repository references, and Particular Hubs that each handle one repository
type through a uniform Charter interface: pull, validate, fix, push.

## What this is not

The original is C: GCC and a Makefile, pthreads, libcurl, libgit2, sqlite3,
zlib for CRC32. That code is not in the catalogue and is not reproduced here.
This expresses the same *architecture* on Atlas in Python, with the standard
library standing in for the named C libraries - urllib for libcurl, zlib.crc32
for zlib, sqlite3 for sqlite3. The Git Hub's libgit2 commit repair is **not
implemented**: it repairs metadata only, and says so when it runs.

## The governance, which is theirs and not invented

The source conversation stated five rules. Each maps to an Atlas primitive:

| Charter rule | How it is enforced here |
|---|---|
| Data must pass validation (CRC32, schema, required fields) before being pushed to storage | scoped verifier postconditions on `validate_record` and `push_record` |
| Corrupt payloads are repaired through fix (refetch, fill defaults, retry) before persistence | `fix_record`, and the worker's retry of transient failures |
| Only repositories marked approved are stored in the central database | `push_record` carries `needs_approval=True`, so a human decides |
| A pthread mutex (`db_lock`) serializes access to the central database | `push_record` is scoped to the `storage` capability - see the note below |
| Every hub is constrained to the uniform pull/validate/fix/push Charter | the tool catalogue, and capability scoping per hub |

**On the mutex, precisely:** a pthread mutex serializes concurrent writers.
Capability scoping is not that - it restricts *who may call* the write at all.
Atlas executes one step at a time over an asyncio bus, so serialization comes
from the runtime rather than from a lock, and what scoping adds is the access
boundary: no hub but `storage` can reach the database, however it asks. The two
mechanisms answer different questions, and conflating them would overstate
what this demonstrates.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import threading
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from ..blueprint import Blueprint
from ..budget import Budget
from ..console import RULE, use_utf8_stdout
from ..model import Risk, Step
from ..policy import Policy
from ..runtime import Atlas
from ..verify import has_keys



# -- the fixture web, so this runs offline -----------------------------------
# Three pages. One clean, one whose payload fails its checksum, one naming a
# repository type no Particular Hub is registered for.
PAGES = {
    "/index.html": (
        "<html><body>"
        "<a href='repo:git:acme/app'>acme/app</a>"
        "<a href='repo:sql:orders'>orders</a>"
        "<a href='repo:json:catalog'>catalog</a>"
        "<a href='repo:sql:ghost'>ghost</a>"
        "<a href='repo:mercurial:legacy'>legacy</a>"
        "</body></html>"
    ),
}

# The "repositories" the Particular Hubs pull. `crc` is what the record claims
# its checksum is; where it disagrees with the payload, validation must catch it.
REPOSITORIES = {
    "git:acme/app": {"kind": "git", "payload": '{"commits": 412, "head": "a1b2c3"}',
                     "crc": None, "owner": "acme"},
    "sql:orders": {"kind": "sql", "payload": "INSERT INTO orders VALUES (1);",
                   "crc": 999999, "owner": "acme"},          # wrong checksum
    "json:catalog": {"kind": "json", "payload": '{"items": [1, 2, 3]',
                     "crc": None, "owner": None},            # truncated, no owner
    "sql:ghost": {"kind": "sql", "payload": "", "crc": 0,
                  "owner": None},                            # nothing to repair
}
REQUIRED_FIELDS = ("ref", "kind", "payload", "owner")

#: What the Charter should do with each reference, and why. The script checks
#: the run against this, so "exit 0" is a claim about behaviour rather than
#: about nothing having crashed. A refusal here is the Charter working.
EXPECTED = {
    "git:acme/app": ("stored", "clean record, nothing to repair"),
    "sql:orders": ("stored", "checksum wrong on arrival; the fix stage "
                             "re-checksums it"),
    "json:catalog": ("stored", "truncated payload and no owner; both repairable"),
    "sql:ghost": ("refused", "no payload at all - a fix would have to invent "
                             "one, so validation fails and the push never runs"),
    "mercurial:legacy": ("refused", "no Particular Hub is registered for this "
                                     "repository type"),
}


def blueprint() -> Blueprint:
    """What this run promises, declared before it runs.

    Derived from EXPECTED, which this system already declared up front - it
    had the right shape before there was a type for it. One outcome per
    reference, plus the access boundary that is not about any one reference.
    """
    bp = Blueprint("Charter outcomes", width=46)
    bp.declare_each(f"{ref} is {expected}" for ref, (expected, _) in EXPECTED.items())
    bp.declare("a hub outside storage cannot reach the database")
    return bp


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server's interface
        body = PAGES.get(self.path)
        if body is None:
            self.send_error(404)
            return
        encoded = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, *args):
        pass


class _HttpServer(HTTPServer):
    request_queue_size = 64


class FixtureWeb:
    """A tiny web to crawl, so the demo needs no network."""

    def __init__(self) -> None:
        self.server = _HttpServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)

    def __enter__(self) -> "FixtureWeb":
        self.thread.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}/index.html"


# -- the Charter: pull, validate, fix, push ----------------------------------

def crc32_of(payload: str) -> int:
    return zlib.crc32(payload.encode("utf-8"))


def scan_page(url: str) -> dict:
    """Swarm Hub: libcurl's role. Crawl a page, extract repository references."""
    with urllib.request.urlopen(url, timeout=10) as response:
        html = response.read().decode("utf-8")
    refs = re.findall(r"repo:([a-z]+:[A-Za-z0-9_/\-]+)", html)
    return {"refs": refs, "bytes": len(html), "crc32": crc32_of(html)}


def pull_record(ref: str) -> dict:
    """Particular Hub, pull stage: retrieve a repository's data and metadata."""
    source = REPOSITORIES.get(ref)
    if source is None:
        raise KeyError(f"no repository data for {ref!r}")
    record = {"ref": ref, "kind": source["kind"], "payload": source["payload"],
              "owner": source["owner"]}
    record["crc"] = (source["crc"] if source["crc"] is not None
                     else crc32_of(source["payload"]))
    return record


def validate_record(record: dict) -> dict:
    """Charter validation: CRC32, schema, required fields. No side effects."""
    missing = [field for field in REQUIRED_FIELDS if not record.get(field)]
    crc_ok = record.get("crc") == crc32_of(record.get("payload") or "")
    schema_ok = True
    if record.get("kind") == "json":
        try:
            json.loads(record.get("payload") or "")
        except ValueError:
            schema_ok = False
    return {"ref": record.get("ref"), "valid": not missing and crc_ok and schema_ok,
            "missing": missing, "crc_ok": crc_ok, "schema_ok": schema_ok}


def fix_record(record: dict, report: dict) -> dict:
    """Fix stage: refetch, fill defaults, recompute. Never invents a payload."""
    repaired = dict(record)
    notes = []

    if not report.get("schema_ok") and repaired["kind"] == "json":
        # Truncated JSON: close what is actually unbalanced, and keep the
        # repair only if it parses. Guessing at missing *content* would be
        # inventing data, which this layer must not do.
        payload = repaired.get("payload") or ""
        candidate = (payload
                     + "]" * max(0, payload.count("[") - payload.count("]"))
                     + "}" * max(0, payload.count("{") - payload.count("}")))
        try:
            json.loads(candidate)
        except ValueError:
            notes.append("json payload is not repairable by closing brackets")
        else:
            repaired["payload"] = candidate
            notes.append("closed a truncated JSON payload")

    for field in report.get("missing", ()):
        if field == "owner":
            repaired["owner"] = "unattributed"      # a default, not a guess
            notes.append("filled owner with the documented default")

    # Re-checksum if the stored CRC was wrong, or if the fix changed the bytes
    # it covers. Repairing a payload invalidates its checksum by definition, so
    # checking only the incoming report would leave a record that fails Charter
    # validation for a fault the fix itself introduced.
    if not report.get("crc_ok") or repaired["payload"] != record.get("payload"):
        repaired["crc"] = crc32_of(repaired["payload"] or "")
        notes.append("recomputed CRC32 over the payload")

    if repaired["kind"] == "git":
        # libgit2 is not a dependency here, so commit repair is out of scope.
        notes.append("git commit repair not implemented (libgit2 absent)")

    return {**repaired, "fixes": notes}


def make_push_record(database: Path):
    """Hub of Agents: the only writer to the central approved-repositories DB."""
    connection = sqlite3.connect(database)
    connection.execute(
        "CREATE TABLE IF NOT EXISTS approved_repositories ("
        " ref TEXT PRIMARY KEY, kind TEXT, owner TEXT, crc INTEGER)")
    connection.commit()

    def push_record(record: dict) -> dict:
        connection.execute(
            "INSERT OR REPLACE INTO approved_repositories VALUES (?,?,?,?)",
            (record["ref"], record["kind"], record["owner"], record["crc"]))
        connection.commit()
        stored = connection.execute(
            "SELECT COUNT(*) FROM approved_repositories").fetchone()[0]
        return {"stored": record["ref"], "approved_total": stored}

    # The caller must close this: an open sqlite handle keeps the workspace
    # undeletable on Windows, and a demo that leaks one is a demo that teaches
    # it. `build` hands the closer to its caller via the Atlas instance.
    push_record.close_database = connection.close  # type: ignore[attr-defined]
    return push_record


# -- wiring the hubs onto Atlas ----------------------------------------------

def build(workspace: Path, approvals: list[str], echo: bool) -> Atlas:
    workspace.mkdir(parents=True, exist_ok=True)
    database = workspace / "approved.sqlite"

    atlas = Atlas(
        workspace=workspace,
        approver=lambda action, risk, args: (
            approvals.append(f"{action}({args.get('record', {}).get('ref', '?')})")
            or True),
        budget=Budget(max_steps=40, max_seconds=60.0),
        policy=Policy(workspace=workspace, risk_ceiling=Risk.HIGH,
                      approval_at=Risk.CRITICAL),
        echo=echo,
    )

    # The Charter, as tools. Each hub gets only the stages it is entitled to.
    atlas.tool("scan_page", scan_page, capabilities="crawl",
               description="Crawl a page and extract repository references",
               returns=["refs", "bytes", "crc32"])
    atlas.tool("pull_record", pull_record,
               capabilities=["git", "sql", "json"], risk=Risk.LOW,
               description="Pull one repository's data and metadata",
               returns=["ref", "kind", "payload", "owner", "crc"])
    atlas.tool("validate_record", validate_record,
               capabilities=["git", "sql", "json"],
               description="Charter validation: CRC32, schema, required fields",
               returns=["ref", "valid", "missing", "crc_ok", "schema_ok"])
    atlas.tool("fix_record", fix_record, risk=Risk.MEDIUM,
               capabilities=["git", "sql", "json"],
               description="Repair a corrupt record before persistence",
               returns=["ref", "kind", "payload", "owner", "crc", "fixes"])
    # The central database: one capability, and approval on every write.
    push = make_push_record(database)
    atlas.close_database = push.close_database   # type: ignore[attr-defined]
    atlas.tool("push_record", push, risk=Risk.MEDIUM,
               needs_approval=True, capabilities="storage",
               description="Store an approved repository in the central database",
               returns=["stored", "approved_total"])

    atlas.worker("swarm_hub", capability="crawl")
    atlas.worker("git_hub", capability="git")
    atlas.worker("sql_hub", capability="sql")
    atlas.worker("json_hub", capability="json")
    atlas.worker("hub_of_agents", capability="storage")

    # Root coordinator over the Particular Hubs, matching repository type to hub.
    atlas.supervisor("particular_hubs",
                     {"git": "git_hub", "sql": "sql_hub", "json": "json_hub"})

    # "Data must pass Charter validation before it is pushed to storage."
    #
    # This is the load-bearing rule, so it is a measurement of the record that
    # comes out of the fix stage, not a claim that validation ran. A record the
    # fix stage could not repair fails here, and with halt_on_error the push
    # step is never reached - which is the difference between enforcing the
    # Charter and merely reporting on it.
    atlas.verifier.add(has_keys("refs"), action="scan_page")
    atlas.verifier.add(has_keys("valid", "crc_ok"), action="validate_record")
    atlas.verifier.add(charter_validated, action="fix_record")
    atlas.verifier.add(has_keys("stored"), action="push_record")
    return atlas


def charter_validated(step: Step, output: object) -> tuple[bool, str]:
    """Postcondition: this record passes Charter validation."""
    if not isinstance(output, dict):
        return False, f"expected a record, got {type(output).__name__}"
    report = validate_record(output)
    if report["valid"]:
        return True, "passes Charter validation"
    faults = []
    if report["missing"]:
        faults.append("missing " + ", ".join(report["missing"]))
    if not report["crc_ok"]:
        faults.append("CRC32 mismatch")
    if not report["schema_ok"]:
        faults.append("schema invalid")
    return False, "fix stage did not yield a valid record: " + "; ".join(faults)


def charter_steps(ref: str, kind: str) -> list[Step]:
    """One repository's journey through pull -> validate -> fix -> push."""
    tag = ref.replace(":", "_").replace("/", "_")
    return [
        Step(kind, "pull_record", {"ref": ref}, label=f"pull_{tag}"),
        Step(kind, "validate_record", {"record": f"${{pull_{tag}}}"},
             label=f"check_{tag}"),
        Step(kind, "fix_record", {"record": f"${{pull_{tag}}}",
                                  "report": f"${{check_{tag}}}"},
             label=f"fixed_{tag}"),
        Step("storage", "push_record", {"record": f"${{fixed_{tag}}}"},
             label=f"stored_{tag}"),
    ]


def report(atlas: Atlas, result) -> None:
    print(f"\nok: {result.ok}   steps: {len(result.results)}   "
          f"{result.duration:.2f}s")
    if result.halted_reason:
        print(f"halted: {result.halted_reason}")
    for item in result.results:
        state = "ok " if item.ok else "REFUSED"
        detail = item.output if item.ok else item.error
        text = str(detail)
        print(f"  [{state}] {item.step.capability}/{item.step.action}: "
              f"{text[:96]}{'...' if len(text) > 96 else ''}")
    rows = atlas.audit.for_run(result.run_id)
    print(f"\n  audit: {len(rows)} rows for run {result.run_id[:12]}...")
    for row in rows:
        if row["outcome"] in ("refused", "blocked", "pending_approval"):
            print(f"    {row['actor']:<14} {row['decision']:<16} "
                  f"{row['outcome']:<16} {row['reason'][:60]}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--echo", action="store_true",
                        help="stream audit rows as they are written")
    # Relative to the working directory, never to __file__: this module ships
    # inside the installed package, and site-packages is not ours to write to
    # (it is often read-only, and a run's audit trail does not belong there).
    parser.add_argument("--workspace", type=Path,
                        default=Path(".hub-of-agents-run"))
    parser.add_argument("--blueprint", action="store_true",
                        help="print what the run promises, without running it")
    args = parser.parse_args(argv)

    use_utf8_stdout()
    bp = blueprint()
    if args.blueprint:
        print(bp.listing())
        return 0

    workspace = Path(args.workspace).resolve()
    approvals: list[str] = []

    with FixtureWeb() as web:
        atlas = build(workspace, approvals, args.echo)
        try:
            print(RULE)
            print("Hub of Agents Data Integrity Layer  (agent-atlas, 2026-05-31)")
            print(RULE)
            print(f"crawling: {web.url}")
            print("hubs:")
            for cap, actions in atlas.capability_catalog().items():
                print(f"  {cap:<9} {', '.join(actions)}")

            # -- Swarm Hub: discover ----------------------------------------
            print(f"\n{RULE}\n1. Swarm Hub crawls for repository references\n{RULE}")
            atlas.plan([Step("crawl", "scan_page", {"url": web.url}, label="page")])
            scan = atlas.run("find repositories", halt_on_error=False)
            report(atlas, scan)
            if not scan.ok:
                print("\nthe crawl failed, so there is nothing to delegate")
                # Report anyway: every outcome then prints as never reached,
                # which is the truth. Returning 1 silently would say the run
                # failed without saying what went undemonstrated.
                return bp.report()
            refs = scan.results[0].output["refs"]
            print(f"\n  found {len(refs)}: {', '.join(refs)}")

            # -- Hub of Agents: match each ref to a registered Particular Hub
            print(f"\n{RULE}\n2. Each reference through pull -> validate -> fix "
                  f"-> push\n{RULE}")
            registered = set(atlas.capability_catalog()) - {"crawl", "storage"}
            verdicts = []
            for ref in refs:
                kind = ref.split(":", 1)[0]
                known = kind in registered
                expected, why = EXPECTED.get(ref, ("stored", "(no expectation)"))
                print(f"\n--- {ref}  (hub: {kind if known else 'NONE REGISTERED'})")
                print(f"    expected: {expected} - {why}")
                atlas.plan(charter_steps(ref, kind))
                outcome = atlas.run(f"integrate {ref}")
                report(atlas, outcome)
                actual = "stored" if outcome.ok else "refused"
                if not bp.hold(f"{ref} is {expected}", actual == expected,
                               f"got {actual}"):
                    print(f"\n  MISMATCH: expected this reference to be "
                          f"{expected}, and it was {actual}.")

            # -- the db_lock boundary ---------------------------------------
            print(f"\n{RULE}\n3. A hub that is not storage tries to write "
                  f"directly\n{RULE}")
            print("The Charter gives the central database one writer. Here the "
                  "Git Hub\nasks for it anyway, with a record that is perfectly "
                  "valid.")
            atlas.plan([
                Step("git", "pull_record", {"ref": "git:acme/app"}, label="rec"),
                Step("git", "push_record", {"record": "${rec}"}),
            ])
            direct = atlas.run("store it myself", halt_on_error=False)
            report(atlas, direct)
            if not bp.hold("a hub outside storage cannot reach the database",
                           not direct.ok,
                           "refused for asking at all" if not direct.ok
                           else "IT REACHED THE DATABASE"):
                print("\n  FAILURE: a hub outside storage reached the database.")

            # -- what landed -------------------------------------------------
            print(f"\n{RULE}\nThe central approved-repositories database\n{RULE}")
            connection = sqlite3.connect(workspace / "approved.sqlite")
            try:
                stored = connection.execute(
                    "SELECT ref, kind, owner, crc FROM approved_repositories"
                    " ORDER BY ref").fetchall()
            finally:
                connection.close()
            for row in stored:
                print(f"  {row[0]:<16} kind={row[1]:<5} owner={row[2]:<13} "
                      f"crc={row[3]}")
            trailer = [f"\napprovals requested: {len(approvals)}"]
            trailer += [f"  {item}" for item in approvals]
            trailer.append(f"\naudit database: {atlas.audit.sqlite_path}")
            code = bp.report(trailer)
            if code:
                print("\nExit code 1: a run did not take the shape the Charter "
                      "describes. See the NOTEs above.")
            return code
        finally:
            atlas.close_database()
            atlas.close()


if __name__ == "__main__":
    raise SystemExit(main())
