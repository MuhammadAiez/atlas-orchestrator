"""Project Nexus: "The Critical Path Agent", which reads a construction plan
every day, plays it out, and proposes how to win time back.

The page describes agents that read a schedule from Primavera or Microsoft
Project, follow the site, forecast how far the critical path slips, and work
out recovery plans that a project manager approves. The part that reads,
forecasts and suggests is a program of its own here, ``critpath``, which
anybody can use on a plan of theirs. This module is the office around it.

What the page names and this module substitutes:

* ``Office`` and Atlas's own runtime for LangGraph and FastAPI, and a page
  made by ``Desk`` for the React frontend.
* ``Network``, tasks and links in memory, for Neo4j.
* A report that the site writes for Procore, Fieldwire, the weather services
  and delivery tracking: the same facts, given by hand.
* ``IdentityStandIn``, a provider on this computer, for Okta or Auth0.
  ``SignIn`` speaks OpenID Connect, as both do. It has been tried with Node's
  certified ``oidc-provider``, and not with an account at either of them.
* A made-up building and three earlier ones, for a customer's.

Definitions that are this module's, not the page's:

* **Eight names, five agents.** The page tells the same work twice: four
  agents by what they do, and a Supervisor with a Reader, a Planner and an
  Actor. ``NAMES`` says which is which.
* **Schedule Confidence Index**: the share of runs that finish by the promised
  date.
* **Daily**: one round a day. A second on the same day gives the first one's
  proposal, and yesterday's cannot be approved.
* **Approve or override**: the manager approves, keeps the plan as it is, or
  takes another of the ways that were tested. Nothing else changes it.
* **A trade swap** is two areas in another order, for the crews of which the
  manager has said that the order is a matter of choice.
* **The A/B Simulator** plays the plan with and without the change, with what
  happened on earlier projects. What does not win in 8 of 10 runs is not
  proposed.
* **Encryption at rest** covers the plan, the reports, the proposals and what
  each decision rested on. Who decided, when and what for stays readable in
  the log, so that the log can be checked without the key.

Not built:

* **GDPR and SOC 2 compliance**, which the page claims as the system's scope.
  An auditor and a lawyer decide on those, and no program does.
* **A dashboard for several projects**, and sending the changes to the
  subcontractors.

Run it:

    python -m atlas.systems.project_nexus --blueprint
    python -m atlas.systems.project_nexus
"""

from __future__ import annotations

import argparse
import base64
import copy
import json
import os
import shutil
import socket
import statistics
import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .. import catalog
from ..blueprint import Blueprint
from ..budget import Budget
from ..console import RULE, use_utf8_stdout
from ..errors import AtlasError, Refusal
from ..model import Risk, Step
from ..policy import Policy
from ..redact import Redactor
from ..runtime import Atlas
from ..seal import Safe
from . import agentgate_audit as audit
from . import critpath, critpath_files
from .critpath_plan import (DAY, Link, Network, Plan, Task, as_json, day_of,
                            moment, working_days)
from .critpath_show import as_xml, made_up, played
from .nexus_desk import (Desk, IdentityStandIn, NotSignedIn, Person, RsaKey,
                         SignIn, allowed, fetch, new_key, server_tls,
                         write_certificate)

SEED = 802
#: Below this chance to keep the promise, ways to win time are looked for.
ENOUGH = 0.8
#: The page's eight names, and who does that work here.
NAMES = {"Ingestion Agent": "ingestion agent",
         "Observation Agent": "observation agent",
         "Risk Agent": "risk agent", "Action Agent": "action agent",
         "Supervisor": "supervisor",
         "Reader": "ingestion agent and observation agent",
         "Planner": "risk agent and action agent", "Actor": "action agent"}


class Archive:
    """Files that are sealed before they are written. The name is sealed with
    them, so that one cannot stand in for another."""

    def __init__(self, folder: Path, safe: Safe):
        self.folder, self.safe = folder, safe
        folder.mkdir(parents=True, exist_ok=True)

    def _path(self, name: str) -> Path:
        return self.folder / f"{name}.sealed"

    def keep(self, name: str, data: bytes) -> None:
        """The whole of it or nothing: a crash leaves the old one."""
        path = self._path(name)
        new = path.with_suffix(".new")
        with open(new, "wb") as handle:
            handle.write(self.safe.seal(data, name))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(new, path)

    def read(self, name: str) -> bytes:
        return self.safe.open(self._path(name).read_bytes(), name)

    def has(self, name: str) -> bool:
        return self._path(name).exists()


class Office:
    """The plan, the agents that work on it, and what people decided."""

    def __init__(self, folder: Path, safe: Safe, today: date,
                 any_order: Sequence[str] = (), runs: int = 400):
        self.archive = Archive(folder, safe)
        self.log = audit.AuditLog(folder / "decisions.jsonl", Redactor())
        self.today_is, self.any_order, self.runs = today, any_order, runs
        self.history: list[Plan] = []
        self.twin: Plan | None = None
        self.found: critpath.Forecast | None = None
        self.atlas: Atlas | None = None
        self.lock = threading.RLock()

    # -- what is kept ------------------------------------------------------

    def begin(self, data: bytes, history: Sequence[bytes]) -> None:
        """Take in the master schedule and earlier projects, once."""
        if self.archive.has("master"):
            raise Refusal("there is a master schedule already")
        critpath_files.loads(data)
        self.archive.keep("master", data)
        for number, old in enumerate(history):
            self.archive.keep(f"history-{number}", old)
        self.archive.keep("reports", b"[]")

    def master(self) -> critpath_files.PlanFile:
        return critpath_files.loads(self.archive.read("master"))

    def note(self, agent: str, decision: str, rested_on: Mapping[str, Any],
             ) -> None:
        """Write a decision down, before anything comes of it."""
        self.log.add(agent=agent, decision=decision,
                     day=self.today_is.isoformat(),
                     rested_on=base64.b64encode(self.archive.safe.seal(
                         json.dumps(rested_on).encode(), "decision",
                     )).decode())

    def explained(self, entry: Mapping[str, Any]) -> dict[str, Any]:
        """What a decision in the log rested on, for who has the key."""
        found: dict[str, Any] = json.loads(self.archive.safe.open(
            base64.b64decode(entry["rested_on"]), "decision"))
        return found

    def _proposal(self) -> dict[str, Any]:
        """Today's, or an empty one."""
        name = f"proposal-{self.today_is}"
        return json.loads(self.archive.read(name)) \
            if self.archive.has(name) else {}

    # -- the agents' work --------------------------------------------------

    def dispatch(self) -> dict[str, Any]:
        """The supervisor: who is called today, and why."""
        done = bool(self._proposal())
        calls = [] if done else ["ingest", "observe", "assess", "propose"]
        why = "today's round has been made" if done else "a new day"
        self.note("supervisor", f"calls {len(calls)} agents: {why}",
                  {"calls": calls})
        return {"calls": calls, "why": why}

    def ingest(self) -> dict[str, Any]:
        source = self.master()
        self.twin = source.plan
        numbers = 0
        self.history = []
        while self.archive.has(f"history-{numbers}"):
            self.history.append(critpath_files.loads(
                self.archive.read(f"history-{numbers}")).plan)
            numbers += 1
        said = {"tasks": len(source.plan.tasks), "earlier": numbers,
                "read_as": source.kind}
        self.note("ingestion agent", "read the master schedule", {
            **said, "plan": critpath.digest(as_json(source.plan))})
        return said

    def observe(self) -> dict[str, Any]:
        assert self.twin is not None
        said: list[str] = []
        for report in json.loads(self.archive.read("reports")):
            self.twin, more = critpath.observed(self.twin, report["site"])
            said += more
        self.note("observation agent", f"took in {len(said)} facts from the "
                                       f"site", {"facts": said})
        return {"facts": said}

    def assess(self) -> dict[str, Any]:
        assert self.twin is not None
        habits = critpath.Habits([self.twin, *self.history])
        found = self.found = critpath.forecast(self.twin, habits, self.runs)
        target = self.twin.target or found.planned
        said = critpath.told(found, target)
        self.note("risk agent", "worked out the confidence index", said)
        return said

    def propose(self) -> dict[str, Any]:
        """The action agent's proposal for today: ways that were tested, or
        that there is nothing to do."""
        assert self.twin is not None and self.found is not None
        chance = self.found.chance(self.twin.target or self.found.planned)
        ways: list[dict[str, Any]] = []
        words = (f"The chance to keep the promise is {critpath.odds(chance)}")
        if chance >= ENOUGH:
            words += ", which is enough. The plan can stay as it is."
        else:
            master = self.master().plan
            habits = critpath.Habits([self.twin, *self.history])
            try:
                found = critpath.suggest(self.twin, habits, self.any_order,
                                         runs=self.runs)
            except Refusal as exc:
                found, words = [], f"{words}, and {exc}"
            for one in found:
                links = {i: links for m in one.moves for i, links in m.links}
                ways.append(critpath.proposal(master, critpath.Suggestion(
                    one.moves, critpath._with(master, links), one.trial)))
            words += "." if not ways else (
                f". This would win {ways[0]['tested']['days_saved']:g} days, "
                f"and did in {ways[0]['tested']['wins']:.0%} of "
                f"{ways[0]['tested']['runs']} runs with what happened on "
                f"earlier projects.")
        made = {"day": self.today_is.isoformat(), "words": words,
                "ways": ways, "answer": ""}
        self.note("action agent", f"proposes {len(ways)} ways" if ways else
                  "proposes nothing", made)
        self.archive.keep(f"proposal-{self.today_is}", json.dumps(
            made).encode())
        return made

    def update(self, sha256: str) -> dict[str, Any]:
        """Put an approved way into the master schedule. Atlas asks before
        this runs, and ``approved`` answers."""
        way = next(w for w in self._proposal()["ways"]
                   if w["sha256"] == sha256)
        data = critpath.changed(self.master(), way)
        self.note("action agent", "changes the master schedule",
                  {"way": way["moves"], "sha256": sha256})
        self.archive.keep("master", data)
        return {"changed": len(way["links"]), "finish": way[
            "finish_as_planned"][1]}

    def approved(self, action: str, risk: Any, args: Mapping[str, Any],
                 ) -> bool:
        """Whether a person has said yes to just this, today."""
        made = self._proposal()
        return bool(made) and made["answer"] in ("approve", "override") \
            and made.get("way") == args.get("sha256") \
            and not made.get("done")

    # -- a day, and what people do -----------------------------------------

    def _run(self, *steps: Step) -> list[Any]:
        assert self.atlas is not None
        self.atlas.plan(list(steps))
        done = self.atlas.run("a round")
        if not done.ok:
            raise AtlasError("; ".join(
                str(r.error) for r in done.results if r.error)
                or "the round did not end")
        return [r.output for r in done.results]

    def round(self) -> dict[str, Any]:
        """One day's round. The supervisor says who is called."""
        with self.lock:
            [said] = self._run(Step("supervisor", "dispatch", {}))
            workers = {"ingest": "ingestion_agent",
                       "observe": "observation_agent",
                       "assess": "risk_agent", "propose": "action_agent"}
            if said["calls"]:
                self._run(*(Step(workers[c], c, {}) for c in said["calls"]))
            return self._proposal()

    def report(self, person: Person, site: Mapping[str, Any]) -> list[str]:
        """What somebody on the site has seen, for the next round."""
        allowed(person, "report")
        with self.lock:
            kept = json.loads(self.archive.read("reports"))
            plan = self.master().plan
            for one in kept:
                plan, _ = critpath.observed(plan, one["site"])
            _, said = critpath.observed(plan, site)
            self.note(person.role, "reports from the site",
                      {"who": person.ident, "site": site})
            self.archive.keep("reports", json.dumps(
                [*kept, {"who": person.ident, "site": site}]).encode())
            return said

    def try_out(self, person: Person, trades: Sequence[str],
                ) -> list[critpath.Suggestion]:
        """What if these crews could go in any order? Nothing is kept."""
        allowed(person, "try")
        if self.twin is None:
            raise Refusal("there has been no round yet")
        return critpath.suggest(self.twin, critpath.Habits(
            [self.twin, *self.history]), trades, runs=self.runs)

    def today(self, person: Person) -> dict[str, Any]:
        """What the desk shows."""
        allowed(person, "read")
        with self.lock:
            made = self._proposal()
            plan = self.master().plan
        ways = made.get("ways") or []
        open_ = bool(ways) and not made["answer"]
        answers = {"approve": " It was approved.", "keep": " The plan was "
                   "kept as it is.", "override": " Another way was taken."}
        return {"project": plan.name,
                "words": made.get("words", "Today's round is still to come.")
                + answers.get(made.get("answer", ""), ""),
                "changes": ways[0]["moves"] if ways else [],
                "sha256": ways[0]["sha256"] if open_ else ""}

    def decide(self, person: Person, sha256: str, answer: str,
               why: str = "") -> dict[str, Any]:
        """Approve what is proposed, keep the plan, or override it with
        another of the ways that were tested."""
        allowed(person, "decide")
        with self.lock:
            made = self._proposal()
            ways = [w["sha256"] for w in made.get("ways", ())]
            if sha256 not in ways:
                raise Refusal("that is not what is proposed today")
            if made["answer"]:
                raise Refusal("today's proposal has been decided on")
            if answer not in ("approve", "keep"):
                raise Refusal("the answer is to approve or to keep the plan")
            if answer == "approve" and sha256 != ways[0]:
                answer = "override"
            source = self.master()
            way = made["ways"][ways.index(sha256)]
            if way["plan"] != critpath.digest(as_json(source.plan)):
                raise Refusal("the plan has changed since this was proposed")
            made |= {"answer": answer, "way": sha256, "by": person.ident}
            self.note(person.role, f"decides: {answer}", {
                "who": person.ident, "sha256": sha256, "why": why})
            name = f"proposal-{self.today_is}"
            self.archive.keep(name, json.dumps(made).encode())
            if answer == "keep":
                return {"changed": 0}
            [done] = self._run(Step("action_agent", "update",
                                    {"sha256": sha256}))
            self.archive.keep(name, json.dumps(
                {**made, "done": True}).encode())
            return done


def policy_for(root: Path) -> Policy:
    return Policy(risk_ceiling=Risk.HIGH, approval_at=Risk.HIGH,
                  workspace=root)


def build(atlas: Atlas, office: Office) -> Atlas:
    """The five agents. Only one of their tools changes anything, and it does
    not run without a person's yes."""
    for name, work, who, risk in (
            ("dispatch", office.dispatch, "supervisor", Risk.LOW),
            ("ingest", office.ingest, "ingestion_agent", Risk.LOW),
            ("observe", office.observe, "observation_agent", Risk.LOW),
            ("assess", office.assess, "risk_agent", Risk.LOW),
            ("propose", office.propose, "action_agent", Risk.LOW),
            ("update", office.update, "action_agent", Risk.HIGH)):
        atlas.tool(name, work, risk=risk, capabilities=who,
                   needs_approval=risk is Risk.HIGH)
    for who in ("supervisor", "ingestion_agent", "observation_agent",
                "risk_agent", "action_agent"):
        atlas.worker(who.replace("_", " "), capability=who, max_retries=0)
    office.atlas = atlas
    return atlas


def blueprint() -> Blueprint:
    bp = Blueprint("Project Nexus outcomes", width=66)
    bp.declare(
        # rule 1
        "a proposal is made once a day, and changes nothing by itself",
        "the master schedule changes when it is approved, and just so",
        "a manager can keep the plan, or take another way that was tested",
        "yesterday's proposal, and one for a plan that changed, are refused",
        # rule 2
        "every decision is in the log, with what it rested on",
        "a log that was changed or cut shows it",
        # rule 3
        "nobody is let in without a second factor",
        "a token that is forged, old or for another place lets nobody in",
        "a sign-in begun in one browser ends in no other",
        # rule 4
        "each role does what it may, and nothing else",
        "somebody without a role sees nothing of the plan",
        # rule 5
        "nothing of the plan can be read in the files that are kept",
        "a file that is changed or put in another's place does not open",
        "nothing can be read on the way, and a false desk is noticed",
        # rule 7
        "a change is proposed only if it wins against earlier projects",
        "without enough finished work, nothing is proposed",
        "what the simulator promised is what then happens",
        # the design
        "the forecast follows what the site reports",
        "the odds hold: a date with 8 chances in 10 is met about as often",
        "the critical path is the one that is worked out by hand",
        "the page's eight names are all among the five agents that run",
    )
    return bp


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

class Tap:
    """Somebody on the line between a browser and the desk, who writes down
    all that goes by."""

    def __init__(self, to: tuple[str, int]):
        self.to, self.heard = to, b""
        self.line = socket.create_server(("127.0.0.1", 0))
        self.port = self.line.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                one, _ = self.line.accept()
                two = socket.create_connection(self.to, timeout=30)
            except OSError:
                return
            for a, b in ((one, two), (two, one)):
                threading.Thread(target=self._pass, args=(a, b),
                                 daemon=True).start()

    def _pass(self, a: socket.socket, b: socket.socket) -> None:
        try:
            while data := a.recv(65536):
                self.heard += data
                b.sendall(data)
            b.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    def stop(self) -> None:
        self.line.close()


class Browser:
    """Goes where it is sent, and keeps its cookies."""

    def __init__(self, trust: Path):
        self.trust, self.jar = trust, dict[str, str]()

    def ask(self, url: str, form: Mapping[str, str] | None = None,
            ) -> tuple[int, str, str]:
        from urllib.parse import urlencode
        status, headers, body = fetch(
            url, self.trust, urlencode(form).encode() if form else None,
            {"Cookie": "; ".join(f"{k}={v}" for k, v in self.jar.items())})
        found = headers.get("Set-Cookie", "")
        if found:
            name, _, value = found.partition(";")[0].partition("=")
            self.jar[name] = value
        return status, headers.get("Location", ""), body.decode()

    def sign_in(self, desk: str) -> tuple[int, str]:
        status, where, body = self.ask(desk + "/")
        for _ in range(4):
            if not where:
                break
            status, where, body = self.ask(
                where if "//" in where else desk + where)
        return status, body


def _section(title: str) -> None:
    print(f"\n{title}\n{'-' * len(title)}")


def _why(attempt: Callable[[], Any]) -> str:
    try:
        attempt()
    except (AtlasError, NotSignedIn) as exc:
        return str(exc)
    return ""


PM = Person("u1", "Ada Park", "PM")
PE = Person("u2", "Bo Lind", "PE")
BOSS = Person("u3", "Cy Dean", "Superintendent")
FREE = ("Electrical", "Plumbing", "Drywall", "Painting")


class _World:
    def __init__(self, root: Path, seed: int):
        self.root = root / "demo"
        if self.root.exists():
            shutil.rmtree(self.root)
        self.root.mkdir()
        self.seed, self.day = seed, date(2026, 9, 28)
        self.plan = played(made_up(seed, "Riverside School", date(
            2026, 9, 7), late=2), seed, day_of(self.day) * DAY + 8 * 60)
        self.old = [as_xml(played(made_up(
            seed + 100 + n, f"Earlier {n}", date(2024, 3, 4), 6),
            seed + 100 + n)) for n in range(3)]
        self.safe = Safe.at(self.root / "office.key")
        self.offices: list[Atlas] = []
        self.office = self.new_office("office", self.old)
        self.key: RsaKey = new_key()
        self.cert, secret = write_certificate(self.root, self.key)
        self.tls = server_tls(self.cert, secret)
        self.identity = IdentityStandIn(self.key, self.tls)
        self.identity.people = {
            p.ident: {"name": p.name, "groups": [f"nexus-{p.role}"]}
            for p in (PM, PE, BOSS)}
        self.identity.people["u9"] = {"name": "Zed", "groups": ["other"]}
        self.desk = Desk(None, self.office, self.tls)
        self.desk.sign_in = SignIn(
            self.identity.url, self.identity.client,
            self.desk.url + "/callback", trust=self.cert,
            roles={f"nexus-{p.role}": p.role for p in (PM, PE, BOSS)})

    def new_office(self, name: str, history: Sequence[bytes],
                   plan: Plan | None = None) -> Office:
        office = Office(self.root / name, self.safe, self.day, FREE, 100)
        office.begin(as_xml(plan or self.plan), history)
        folder = self.root / f"{name}-atlas"
        folder.mkdir()
        atlas = Atlas(workspace=folder, policy=policy_for(folder), echo=False,
                      approver=office.approved,
                      budget=Budget(max_steps=200, max_tool_calls=200,
                                    max_seconds=600))
        self.offices.append(atlas)
        build(atlas, office)
        return office

    def close(self) -> None:
        self.desk.stop()
        self.identity.stop()
        for atlas in self.offices:
            atlas.close()


def _run(bp: Blueprint, root: Path, seed: int) -> int:
    print(RULE)
    print("Project Nexus  (agent-atlas, 2026-08-02)")
    print(RULE)
    world = _World(root, seed)
    try:
        print(f"workspace : {world.root}")
        _rounds(bp, world)
        _signing_in(bp, world)
        _sealed(bp, world)
        _decisions(bp, world)
        _simulated(bp, world)
        _worked_out(bp, world)
        _logged(bp, world)
        print()
        return bp.report()
    finally:
        world.close()


def _rounds(bp: Blueprint, world: _World) -> None:
    _section("A day: the plan, the site, the odds and a proposal")
    office = world.office
    before = office.archive.read("master")
    first = office.round()
    assert office.found is not None
    then = office.found.by(.5)
    print(f"  {first['words']}")
    for way in first["ways"]:
        print(f"    {way['tested']['days_saved']:g} days: "
              + "; ".join(way["moves"])[:100])
    size = office.log.seq
    again = office.round()
    past = _why(lambda: office._run(Step("action_agent", "update", {
        "sha256": first["ways"][0]["sha256"]})))
    print(f"  the action agent without a yes: {past[:70]}")
    bp.hold("a proposal is made once a day, and changes nothing by itself",
            bool(first["ways"]) and again == first
            and office.log.seq == size + 1 and past != ""
            and office.archive.read("master") == before, past[:60])

    # the site speaks: the steel comes three weeks later still
    said = office.report(BOSS, {
        "date": "2026-09-29", "deliveries": [{
            "task": "Raise the frame, East wing", "arrives": "2026-11-02",
            "what": "the steel"}],
        "weather": [{"days": ["2026-10-01"], "stops": ["Steel"]}]})
    office.today_is = world.day + timedelta(1)
    second = office.round()
    slipped = (office.found.by(.5) - then) / DAY
    print(f"  the site: {'; '.join(said)}\n  even odds move by "
          f"{slipped:.0f} days; {second['words']}")
    bp.hold("the forecast follows what the site reports",
            len(said) == 2 and slipped > 5 and bool(second["ways"]),
            f"{slipped:.0f} days later")


def _signing_in(bp: Blueprint, world: _World) -> None:
    _section("The desk: who is let in")
    identity, desk = world.identity, world.desk

    def visit(who: str) -> tuple[int, str]:
        identity.next = who
        return Browser(world.cert).sign_in(desk.url)
    status, body = visit("u1")
    seen = (status, "Approve" in body, "Riverside School" in body)
    refused = {}
    for ways in (["pwd"], [], ["otp"]):
        identity.ways = ways
        refused["+".join(ways)] = visit("u1")
    identity.ways = ["pwd", "hwk"]
    key, _ = visit("u1")
    identity.ways = ["pwd", "otp", "mfa"]
    print(f"  with a second factor: {status}; without: "
          f"{[s for s, _ in refused.values()]}")
    bp.hold("nobody is let in without a second factor",
            seen == (200, True, True) and key == 200 and all(
                s == 403 and "second factor" in b and "Riverside" not in b
                for s, b in refused.values()), "a password alone is refused")

    def spoilt(**change: Any) -> None:
        identity.spoil = lambda body: body.update(change)
    said = {}
    for name, change in (
            ("another provider", {"iss": "https://evil.example"}),
            ("another application", {"aud": "other"}),
            ("too old", {"exp": 1_000_000_000}),
            ("another sign-in", {"nonce": "x"})):
        spoilt(**change)
        said[name] = visit("u1")
    identity.spoil = lambda body: None
    other = new_key()

    def forged(token: str) -> str:
        parts = token.rpartition(".")[0]
        sign = other.sign(parts.encode())
        return parts + "." + base64.urlsafe_b64encode(sign).decode().rstrip(
            "=")

    def unsigned(token: str) -> str:
        head = base64.urlsafe_b64encode(b'{"alg":"none"}').decode()
        return head.rstrip("=") + "." + token.split(".")[1] + "."
    for name, after in (("signature", forged), ("RS256", unsigned)):
        identity.after = after
        said[name] = visit("u1")
    identity.after = lambda token: token
    print("  refused: " + ", ".join(said))
    bp.hold("a token that is forged, old or for another place lets nobody in",
            all(s == 403 and name in b for name, (s, b) in said.items())
            and visit("u1")[0] == 200, f"{len(said)} kinds")

    # somebody begins a sign-in, and has another person finish it
    theirs, mine = Browser(world.cert), Browser(world.cert)
    _, go, _ = theirs.ask(desk.url + "/")
    _, back, _ = theirs.ask(go)
    led, _, body = mine.ask(back)
    bp.hold("a sign-in begun in one browser ends in no other",
            led == 403 and "did not begin" in body and not mine.jar,
            "the state is tied to a cookie")

    status, body = visit("u9")
    plain, away, _ = Browser(world.cert).ask(desk.url + "/")
    bp.hold("somebody without a role sees nothing of the plan",
            status == 403 and "nobody here" in body
            and "Riverside" not in body and plain == 303
            and away.startswith(identity.url), "signed in, and turned away")


def _sealed(bp: Blueprint, world: _World) -> None:
    _section("Encryption: in the files, and on the way")
    folder = world.root / "office"
    words = (b"Riverside", b"Pull cables", b"Electrical", b"East wing",
             b"the steel", b"Ada Park")
    files = {p.name: p.read_bytes() for p in folder.rglob("*")
             if p.is_file()}
    open_ = [(n, w) for n, d in files.items() for w in words if w in d]
    print(f"  {len(files)} files, {sum(map(len, files.values())):,} bytes, "
          f"{len(open_)} words that can be read")
    bp.hold("nothing of the plan can be read in the files that are kept",
            len(files) > 6 and not open_ and b"Riverside"
            in world.office.archive.read("master"), f"{len(files)} files")
    archive = Archive(world.root / "copy", world.safe)
    archive.keep("master", b"the plan")
    archive.keep("reports", b"[]")
    one, two = archive._path("master"), archive._path("reports")
    was = one.read_bytes()
    one.write_bytes(was[:-20] + bytes([was[-20] ^ 1]) + was[-19:])
    changed = _why(lambda: archive.read("master"))
    one.write_bytes(two.read_bytes())
    swapped = _why(lambda: archive.read("master"))
    one.write_bytes(was)
    stranger = _why(lambda: Archive(world.root / "copy", Safe(
        Safe.new_key())).read("master"))
    bp.hold("a file that is changed or put in another's place does not open",
            all("does not open" in w for w in (changed, swapped, stranger))
            and archive.read("master") == b"the plan", changed)

    desk = world.desk
    tap = Tap(("127.0.0.1", int(desk.url.rpartition(":")[2])))
    world.identity.next = "u1"
    browser = Browser(world.cert)
    browser.sign_in(desk.url)
    status, _, body = browser.ask(f"https://127.0.0.1:{tap.port}/")
    heard = tap.heard
    tap.stop()
    false = _why(lambda: fetch(desk.url + "/"))
    bare = _why(lambda: Desk(None, None, None, "0.0.0.0"))
    clear = _why(lambda: fetch("http://nexus.example/"))
    print(f"  on the line: {len(heard):,} bytes; {bare}")
    bp.hold("nothing can be read on the way, and a false desk is noticed",
            status == 200 and "Riverside" in body and len(heard) > 1000
            and not any(w in heard for w in words)
            and browser.jar["desk"].encode() not in heard
            and "cannot be reached safely" in false
            and "needs a certificate" in bare and "not encrypted" in clear,
            f"{len(heard):,} bytes heard")


def _decisions(bp: Blueprint, world: _World) -> None:
    _section("People decide")
    office, desk = world.office, world.desk
    tries = {
        "decide": lambda p: office.decide(p, "0" * 64, "approve"),
        "try": lambda p: office.try_out(p, FREE),
        "report": lambda p: office.report(p, {"date": "2026-09-29"}),
        "read": office.today}
    table = {p.role or "none": [
        act for act, attempt in tries.items()
        if "may not" not in _why(lambda a=attempt, q=p: a(q))]
        for p in (PM, PE, BOSS, Person("u9", "Zed", ""))}
    print("  " + "; ".join(f"{r}: {', '.join(a) or 'nothing'}"
                           for r, a in table.items()))
    # and at the desk: the page offers no button, and the request is refused
    world.identity.next = "u3"
    browser = Browser(world.cert)
    _, page = browser.sign_in(desk.url)
    found = desk.session(f"desk={browser.jar['desk']}")
    assert found is not None
    sha256 = office.today(PM)["sha256"]
    code, _, told = browser.ask(desk.url + "/decide", {
        "form": found.form, "sha256": sha256, "answer": "approve"})
    bp.hold("each role does what it may, and nothing else",
            table == {"PM": ["decide", "try", "report", "read"],
                      "PE": ["try", "report", "read"],
                      "Superintendent": ["report", "read"], "none": []}
            and "Approve" not in page and code == 403
            and "may not decide" in told, "in the office and at the desk")

    before = office.master().plan
    way = office._proposal()["ways"][0]
    world.identity.next = "u1"
    browser = Browser(world.cert)
    _, page = browser.sign_in(desk.url)
    bare, _, _ = browser.ask(desk.url + "/decide", {
        "form": "guessed", "sha256": sha256, "answer": "approve"})
    form = page.partition('name="form" value="')[2].partition('"')[0]
    yes, _, _ = browser.ask(desk.url + "/decide", {
        "form": form, "sha256": sha256, "answer": "approve"})
    after = office.master().plan
    wanted = critpath._with(before, {
        i: [Link(*k) for k in row] for i, row in way["links"].items()})
    same = {i: (t.name, t.work, t.began, t.trades, sorted(map(repr, t.links)))
            for i, t in wanted.tasks.items()} == {
        i: (t.name, t.work, t.began, t.trades, sorted(map(repr, t.links)))
        for i, t in after.tasks.items()}
    twice = _why(lambda: office.decide(PM, sha256, "approve"))
    print(f"  approved: {'; '.join(way['moves'])[:90]}")
    bp.hold("the master schedule changes when it is approved, and just so",
            (bare, yes) == (403, 303) and same and "decided on" in twice
            and after.tasks != before.tasks and "approved" in office.today(
                PM)["words"], f"{len(way['links'])} tasks have other links")

    other = world.new_office("office-2", world.old)
    made = other.round()
    hashes = [w["sha256"] for w in made["ways"]]
    file = other.archive.read("master")
    other.today_is = world.day + timedelta(1)
    stale = _why(lambda: other.decide(PM, hashes[0], "approve"))
    other.round()
    kept = other.decide(PM, hashes[0], "keep", "the client said no")
    untouched = other.archive.read("master") == file
    other.today_is = world.day + timedelta(2)
    other.round()
    took = other.decide(PM, hashes[-1], "approve", "we have two crews")
    answer = other._proposal()["answer"]
    bp.hold("a manager can keep the plan, or take another way that was "
            "tested", len(hashes) == 2 and kept == {"changed": 0}
            and untouched and answer == "override" and took["changed"] > 0
            and other.archive.read("master") != file,
            f"{took['changed']} tasks changed by the other way")
    third = world.new_office("office-3", world.old)
    made = third.round()
    moved = copy.deepcopy(world.plan)
    next(iter(moved.waiting)).name = "Something else"
    third.archive.keep("master", as_xml(moved))
    late = _why(lambda: third.decide(PM, made["ways"][0]["sha256"],
                                     "approve"))
    print(f"  {stale}; {late}")
    bp.hold("yesterday's proposal, and one for a plan that changed, are "
            "refused", "not what is proposed today" in stale
            and "has changed since" in late, late)


def _simulated(bp: Blueprint, world: _World) -> None:
    _section("The A/B simulator, and what then happens")
    habits = critpath.Habits([world.plan, *(
        critpath_files.loads(d).plan for d in world.old)])
    tests = critpath.Simulator(habits, 100)
    found = critpath.suggest(world.plan, habits, FREE, runs=200)
    best = found[0]
    back = tests.trial(best.plan, world.plan)   # the way it was
    print(f"  proposed: {best.trial.saved:.1f} days, wins "
          f"{best.trial.wins:.0%}; turned down: {back.saved:.1f} days, wins "
          f"{back.wins:.0%}")
    bp.hold("a change is proposed only if it wins against earlier projects",
            all(s.trial.passed and s.trial.wins >= critpath.WINS
                for s in found) and not back.passed,
            f"{best.trial.runs} runs, {best.trial.projects} projects")
    alone = world.new_office("office-4", [])
    made = alone.round()
    few = _why(lambda: critpath.Simulator(critpath.Habits([world.plan])))
    bp.hold("without enough finished work, nothing is proposed",
            made["ways"] == [] and "--history" in few
            and "--history" in made["words"], few[:60])

    # the futures that this simulator has not seen
    gained = []
    runs = 24
    for n in range(runs):
        ends = [max(t.ended or 0 for t in played(
            copy.deepcopy(p), world.seed + 5000 + n).tasks.values())
            for p in (world.plan, best.plan)]
        gained.append(working_days(world.plan, 480 * (
            ends[0] - ends[1]) / DAY * 5 / 7))
    middle = statistics.median(gained)
    print(f"  in {runs} futures: {middle:.1f} days won in the middle")
    bp.hold("what the simulator promised is what then happens",
            abs(middle - best.trial.saved) < 3 and middle > 0,
            f"{best.trial.saved:.1f} promised, {middle:.1f} won")
    # and other buildings, each with an earlier one to learn from
    even = often = 0
    for n in range(30):
        seed = world.seed + 7000 + 2 * n
        before = critpath.Habits([played(made_up(seed, "before", date(
            2025, 1, 6), 6), seed)])
        plan = made_up(seed + 1, "after", date(2026, 9, 7), 3)
        odds = critpath.forecast(plan, before, 100)
        end = max(t.ended or 0 for t in played(
            copy.deepcopy(plan), seed + 1).tasks.values())
        even += end <= odds.by(.5)
        often += end <= odds.by(.8)
    print(f"  of 30 other buildings, {even} met the date with even odds and "
          f"{often} the one with 8 in 10")
    bp.hold("the odds hold: a date with 8 chances in 10 is met about as often",
            6 <= even <= 25 and often >= 18 and often > even,
            f"in {often} of 30")


def _worked_out(bp: Blueprint, world: _World) -> None:
    _section("The arithmetic, and the names")
    day = 480
    start = day_of(date(2026, 9, 7)) * DAY + 480    # a Monday at eight
    tasks = {i: Task(i, i, w * day, links=[Link(b, k, lag * day)
                                           for b, k, lag in links])
             for i, w, links in (
                 ("dig", 3, []), ("pour", 2, [("dig", "FS", 0)]),
                 ("order", 1, []), ("steel", 4, [("order", "FS", 5)]),
                 ("roof", 2, [("pour", "FS", 0), ("steel", "SS", 1)]))}
    net = Network(Plan("by hand", start, tasks))
    starts, ends, drivers = net.forward()
    path = [net.order[n].ident for n in reversed(net.path(ends, drivers))]
    slack = {i: s / day for i, s in net.slack().items()}
    # order Mon; five days; steel Tue 15 to Fri 18; roof from Wed 16 would
    # be over on Thu 17, so the steel ends the project
    finish = moment(max(ends))
    print(f"  {' > '.join(path)}, over on {finish:%A %d %B at %H:%M}")
    bp.hold("the critical path is the one that is worked out by hand",
            path == ["order", "steel"] and finish == moment(
                start) + timedelta(days=11, hours=9)
            and slack == {"dig": 3.0, "pour": 3.0, "order": 0.0,
                          "steel": 0.0, "roof": 1.0}, " > ".join(path))
    page = {a.name for a in catalog.get("project-nexus").agents}
    working = set(json.dumps(world.office.atlas.summary()).split('"')
                  if world.office.atlas else ())
    bp.hold("the page's eight names are all among the five agents that run",
            set(NAMES) == page and all(
                who in working for names in NAMES.values()
                for who in names.split(" and ")),
            f"{len(NAMES)} names, "
            f"{len({w for n in NAMES.values() for w in n.split(' and ')})} "
            f"agents")


def _logged(bp: Blueprint, world: _World) -> None:
    _section("The log, for a dispute")
    office = world.office
    path = office.log.path
    entries = audit.read(path)
    who = [e["agent"] for e in entries]
    decided = next(e for e in entries if e["decision"] == "decides: approve")
    odds = next(e for e in entries if e["agent"] == "risk agent")
    rested = office.explained(decided), office.explained(odds)
    for entry in entries[-4:]:
        print(f"  {entry['day']} {entry['agent']:<17}{entry['decision']}")
    changes = [n for n, e in enumerate(entries)
               if e["decision"] == "changes the master schedule"]
    bp.hold("every decision is in the log, with what it rested on",
            {w for n in NAMES.values() for w in n.split(" and ")} | {
                "PM", "PE", "Superintendent"} == set(who)
            and rested[0]["who"] == PM.ident and "even_odds" in rested[1]
            and changes == [entries.index(decided) + 1],
            f"{len(entries)} entries")
    raw = path.read_bytes().splitlines(keepends=True)
    copy_ = world.root / "log-copy.jsonl"
    place = entries.index(decided)
    said = []
    for lines in (
            [*raw[:place], raw[place].replace(b"approve", b"keep"),
             *raw[place + 1:]], raw[:place] + raw[place + 1:]):
        copy_.write_bytes(b"".join(lines))
        said.append(_why(lambda: audit.read(copy_)))
    print(f"  {said[0]}; {said[1]}")
    bp.hold("a log that was changed or cut shows it",
            all(said) and f"line {place + 1}" in said[0], said[0])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace", type=Path,
                        default=Path(".project-nexus-run"))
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


if __name__ == "__main__":
    raise SystemExit(main())
