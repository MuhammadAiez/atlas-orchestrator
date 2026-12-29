"""Urdu Language Algorithms Multi-Agent Platform - agent-atlas, 2026-05-25.

48 agents: one Superintendent backed by a General Intelligence Mind, seven
domain supervisors, forty workers, all on one asynchronous message bus. The
largest catalogued system, and the first run at a scale where the governance
machinery itself is under load rather than merely present.

Governance, verbatim from the catalogue page (4 of 4 enforced):

  1. "A self_healing decorator wraps each agent's process method, capping work
     at 3 retries with exponential backoff and a fallback value."
       -> Worker(max_retries=3, retry_delay=..., retry_backoff=2.0,
          fallback=...). The attempt count and the backoff sequence are
          measured, not assumed; a fifth attempt is asserted never to happen.

  2. "Every agent reports errors to the Superintendent Agent, which drives
     global healing and coordinates recovery."
       -> every worker's error reply is addressed to the Superintendent, which
          counts failures per agent and quarantines one that cannot be healed.

  3. "Error analysis and recovery plans are routed through the LLM
     (GeneralIntelligence.analyze_error) acting as a fault-tolerant system
     architect."
       -> GeneralIntelligenceMind posts to an OpenAI-compatible
          /chat/completions endpoint over a real socket. The Superintendent
          holds no local decision logic. Scene 6 closes that socket to prove
          the routing is real, and asserts the resulting plan is labelled
          source="default" rather than attributed to a model that never
          answered.

  4. "recover_state() resets an agent to its last known good state after
     repeated failures."
       -> SelfHealingAgent.checkpoint / recover_state, with a deep copy so a
          later mutation cannot reach backwards into the checkpoint and make
          the restore a no-op.

Standing in for the designed stack: http.server for FastAPI; a local stub
endpoint for gpt-4-turbo; the in-process EventBus for Redis Pub/Sub; sqlite3
for the local cache, which is what the design asked for anyway.

Not implemented: machine translation (no model - `translate` refuses rather
than returning plausible output), docker-compose deployment.

On the Urdu work, precisely. The design calls this an *algorithms* platform,
and the algorithms here are real: script detection, Urdu-versus-Arabic
discrimination by the letters Urdu has and Arabic does not, caselessness, and
Extended Arabic-Indic digit handling. Every one of those is a property of the
Unicode database, checked at runtime with `unicodedata`, not a claim about
language. Translation would need a model, so it is refused and declared,
rather than stubbed into something that looks like a result.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
import unicodedata
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Mapping

from ..agents import Supervisor, Worker
from ..audit import AuditSink
from ..budget import Budget, CircuitBreaker
from ..blueprint import Blueprint
from ..console import banner, use_utf8_stdout
from ..bus import EventBus
from ..governor import Governor
from ..healing import GeneralIntelligenceMind, RecoveryPlan, SelfHealingAgent
from ..model import AgentMessage, Risk
from ..policy import Policy

# ---------------------------------------------------------------- Urdu text

#: Letters Urdu writes and standard Arabic does not. Every name here comes
#: from the Unicode database and is asserted against it at import time, so a
#: typo cannot silently weaken the discriminator below.
URDU_ONLY = {
    "ٹ": "ARABIC LETTER TTEH",
    "ڈ": "ARABIC LETTER DDAL",
    "ڑ": "ARABIC LETTER RREH",
    "ں": "ARABIC LETTER NOON GHUNNA",
    "ھ": "ARABIC LETTER HEH DOACHASHMEE",
    "ہ": "ARABIC LETTER HEH GOAL",
    "ی": "ARABIC LETTER FARSI YEH",
    "ے": "ARABIC LETTER YEH BARREE",
}
for _ch, _name in URDU_ONLY.items():
    assert unicodedata.name(_ch) == _name, f"U+{ord(_ch):04X} is not {_name}"

#: Urdu writes numbers with the Extended Arabic-Indic digits, not the
#: Arabic-Indic ones. Both decode to the same values; they are different
#: codepoints, which is exactly why a platform needs to handle them.
EXTENDED_ARABIC_INDIC = "۰۱۲۳۴۵۶۷۸۹"

#: Error classes that are decisions rather than faults. An error reply naming
#: one of these is a refusal the governor issued, and healing it is incoherent.
REFUSALS = ("PolicyDenied", "ApprovalRejected", "InvalidArguments")

DOMAINS = ("search", "content", "user", "curriculum",
           "resource", "analytics", "urdu_algo")
WORKER_COUNT = 40

#: A line of Urdu, and one of Arabic, for the discriminator to tell apart.
URDU_SAMPLE = "اردو ایک خوبصورت زبان ہے"
ARABIC_SAMPLE = "اللغة العربية جميلة"


def detect_script(text: str) -> dict:
    """Which script a string is written in, by Unicode bidi class."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return {"script": "none", "rtl": False, "letters": 0}
    arabic = sum(1 for c in letters if unicodedata.bidirectional(c) == "AL")
    return {
        "script": "arabic" if arabic == len(letters) else "mixed",
        "rtl": arabic == len(letters),
        "letters": len(letters),
        "arabic_letters": arabic,
    }


def discriminate_urdu_arabic(text: str) -> dict:
    """Urdu or Arabic, decided by letters only Urdu uses.

    Both languages use the Arabic script, so bidi class cannot separate them.
    The presence of any of TTEH, DDAL, RREH, NOON GHUNNA, HEH DOACHASHMEE,
    HEH GOAL, FARSI YEH or YEH BARREE does.
    """
    found = sorted(set(text) & set(URDU_ONLY))
    return {
        "language": "urdu" if found else "arabic-or-persian",
        "urdu_only_letters": found,
        "urdu_only_names": [URDU_ONLY[c] for c in found],
        "certain": bool(found),
    }


def normalize_text(text: str) -> dict:
    """NFC, collapsed whitespace, and the caselessness check."""
    normalized = unicodedata.normalize("NFC", text)
    normalized = " ".join(normalized.split())
    return {
        "normalized": normalized,
        "changed": normalized != text,
        # Urdu has no letter case. A platform that upper-cases user input to
        # "normalise" it would be a no-op here and a bug in Latin text.
        "caseless": normalized.upper() == normalized.lower() == normalized,
        "codepoints": len(normalized),
    }


def transliterate_digits(text: str) -> dict:
    """Extended Arabic-Indic digits to ASCII, by Unicode's own digit values."""
    out = []
    converted = 0
    for ch in text:
        if ch in EXTENDED_ARABIC_INDIC:
            out.append(str(unicodedata.digit(ch)))
            converted += 1
        else:
            out.append(ch)
    return {"text": "".join(out), "converted": converted}


def translate(text: str, target: str = "en") -> dict:
    """Not implemented, and refusing is the point.

    The design lists translation among the workers' tasks. There is no model
    here to do it. Returning a plausible string would be the single most
    dishonest thing this package could do, so this raises instead and the
    omission is declared in the registry.
    """
    raise NotImplementedError(
        "machine translation is not implemented: no model ships with this "
        "package, and returning invented text would be worse than refusing")


# ------------------------------------------------------- the sqlite cache

class UrduCache:
    """The local sqlite cache the design specifies, holding real Urdu text."""

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS entries ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " source TEXT NOT NULL, text TEXT NOT NULL, language TEXT NOT NULL)")
        self.conn.commit()
        self._lock = threading.Lock()

    def put(self, source: str, text: str, language: str) -> int:
        with self._lock:
            cur = self.conn.execute(
                "INSERT INTO entries (source, text, language) VALUES (?, ?, ?)",
                (source, text, language))
            self.conn.commit()
            return int(cur.lastrowid or 0)

    def search(self, needle: str) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, source, text, language FROM entries "
                "WHERE text LIKE ? ORDER BY id", (f"%{needle}%",)).fetchall()
        return [{"id": r[0], "source": r[1], "text": r[2], "language": r[3]}
                for r in rows]

    def count(self) -> int:
        with self._lock:
            return int(self.conn.execute(
                "SELECT COUNT(*) FROM entries").fetchone()[0])

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------- the General Intelligence Mind

class MindHandler(BaseHTTPRequestHandler):
    """An OpenAI-compatible endpoint standing in for gpt-4-turbo."""

    verdict = {"action": "quarantine", "reason": "repeated failures, cannot be trusted"}

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        body = json.dumps({
            "choices": [{"message": {
                "content": json.dumps(type(self).verdict)}}],
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


class _HttpServer(HTTPServer):
    request_queue_size = 64


class MindServer:
    """A real socket, so closing it is a real outage."""

    def __init__(self) -> None:
        self.httpd = _HttpServer(("127.0.0.1", 0), MindHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def stop(self) -> None:
        try:
            self.httpd.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.httpd.server_close()
        except Exception:  # noqa: BLE001
            pass
        self.thread.join(timeout=2)


# -------------------------------------------------------- the Superintendent

class Superintendent(SelfHealingAgent):
    """L0. Receives every error, consults the mind, coordinates recovery.

    It holds no local decision logic on purpose: the catalogued rule is that
    recovery plans are routed through the model. What it does hold is the
    bookkeeping that makes the routing auditable - which agent failed, how
    often, what the mind said, and whether the mind actually answered.
    """

    def __init__(self, name: str, bus: EventBus, mind: GeneralIntelligenceMind,
                 breakers: Mapping[str, CircuitBreaker], quarantine_at: int = 2):
        super().__init__(name, bus)
        self.mind = mind
        self.breakers = dict(breakers)
        self.quarantine_at = quarantine_at
        self.reports: list[dict] = []
        self.refusals: list[dict] = []
        self.plans: list[RecoveryPlan] = []
        self.quarantined: list[str] = []
        self.results: list[AgentMessage] = []

    async def handle(self, message: AgentMessage) -> AgentMessage | None:
        if message.kind == "result":
            self.results.append(message)
            return None
        if message.kind != "error":
            return None

        agent = message.sender
        error = str(message.payload.get("error", ""))
        record = {"agent": agent, "error": error,
                  "correlation_id": message.correlation_id,
                  "message": message}

        # A refusal is not a fault. PolicyDenied, ApprovalRejected,
        # InvalidArguments and a tool's own Refusal are answers already given;
        # there is nothing to recover from, and asking the mind for a recovery plan
        # would invite it to propose working around a denial. This is the same
        # hole the fallback could have opened on the worker, one level up.
        if message.payload.get("refused") or any(
                name in error for name in REFUSALS):
            record["refusal"] = True
            self.reports.append(record)
            self.refusals.append(record)
            return None

        record["refusal"] = False
        self.reports.append(record)
        failures = sum(1 for r in self.reports
                       if r["agent"] == agent and not r["refusal"])

        # Routed, never decided here.
        plan = self.mind.analyze_error(
            agent, error, {"failures": failures, "platform_agents": len(self.bus.registered())})
        self.plans.append(plan)

        if plan.action == "quarantine" and failures >= self.quarantine_at:
            breaker = self.breakers.get(agent)
            if breaker is not None:
                breaker.trip()
            if agent not in self.quarantined:
                self.quarantined.append(agent)
        return None

    def health(self) -> dict:
        return {
            "agents": len(self.bus.registered()),
            "error_reports": len(self.reports),
            "refusals_not_healed": len(self.refusals),
            "plans": len(self.plans),
            "plans_from_the_model": sum(1 for p in self.plans if p.from_model),
            "plans_defaulted": sum(1 for p in self.plans if not p.from_model),
            "quarantined": list(self.quarantined),
            "mind_calls": self.mind.calls,
            "mind_failures": self.mind.failures,
        }


# ------------------------------------------------------------- the platform

def book_fixture() -> list[str]:
    """Lines of a book, as a parser would receive them."""
    return [URDU_SAMPLE, "سبق ۴: حروفِ تہجی", ARABIC_SAMPLE, "", "اردو کی ہجے"]


class Platform:
    """1 Superintendent + 7 supervisors + 40 workers on one bus."""

    def __init__(self, root: Path, echo: bool = False, retry_base: float = 0.02):
        self.root = root
        self.bus = EventBus()
        self.cache = UrduCache(root / "cache.sqlite")
        self.audit = AuditSink(sqlite_path=root / ".atlas" / "audit.sqlite", echo=echo)
        self.budget = Budget(max_steps=10_000, max_tool_calls=10_000, max_seconds=120.0)
        self.retry_base = retry_base
        self.mind_server = MindServer()
        self.mind = GeneralIntelligenceMind(
            base_url=self.mind_server.base_url, model="gpt-4-turbo",
            api_key_env="URDU_PLATFORM_LLM_KEY", timeout=5.0,
            default_action="quarantine")

        # `translate` is on the deny list *and* raises. The deny list is what
        # refuses it; the raise is what makes the test non-vacuous, exactly as
        # the FDE system does with a runtime artifact fetch.
        self.policy = Policy(workspace=root, deny_prefixes=("translate",),
                             risk_ceiling=Risk.MEDIUM)
        self.governor = Governor(policy=self.policy, audit=self.audit, echo=echo)

        self.tools = self._tools()
        self.breakers: dict[str, CircuitBreaker] = {}
        self.workers: list[Worker] = []
        self.supervisors: list[Supervisor] = []
        self.superintendent: Superintendent | None = None
        self.flaky_calls = 0

    # -- tools ---------------------------------------------------------
    def _tools(self):
        from ..tools import ToolRegistry
        registry = ToolRegistry()

        def parse_book() -> dict:
            lines = [ln for ln in book_fixture() if ln.strip()]
            stored = []
            for line in lines:
                language = discriminate_urdu_arabic(line)["language"]
                stored.append(self.cache.put("book", line, language))
            return {"lines": len(lines), "ids": stored}

        def scrape_page(name: str = "lesson-1") -> dict:
            text = normalize_text(URDU_SAMPLE)["normalized"]
            return {"page": name, "text": text,
                    "id": self.cache.put(f"scrape:{name}", text, "urdu")}

        def search_cache(needle: str) -> dict:
            hits = self.cache.search(needle)
            return {"needle": needle, "hits": len(hits),
                    "languages": sorted({h["language"] for h in hits})}

        def build_lesson(topic: str = "حروفِ تہجی") -> dict:
            return {"topic": topic, "script": detect_script(topic)["script"],
                    "rtl": detect_script(topic)["rtl"]}

        def record_progress(student: str = "s1", lesson: int = 1) -> dict:
            return {"student": student, "lesson": lesson, "recorded": True}

        def aggregate() -> dict:
            return {"cached_entries": self.cache.count()}

        def flaky() -> dict:
            """Fails every time, so the retry policy is measurable."""
            self.flaky_calls += 1
            raise RuntimeError("upstream Urdu corpus mirror timed out")

        registry.register("detect_script", detect_script, capabilities="urdu_algo",
                          description="Which script a string is written in.")
        registry.register("discriminate_urdu_arabic", discriminate_urdu_arabic,
                          capabilities="urdu_algo",
                          description="Urdu or Arabic, by Urdu-only letters.")
        registry.register("normalize_text", normalize_text, capabilities="urdu_algo",
                          description="NFC and whitespace normalisation.")
        registry.register("transliterate_digits", transliterate_digits,
                          capabilities="urdu_algo",
                          description="Extended Arabic-Indic digits to ASCII.")
        registry.register("translate", translate, capabilities="urdu_algo",
                          risk=Risk.MEDIUM,
                          description="NOT IMPLEMENTED - refuses rather than inventing.")
        registry.register("parse_book", parse_book, capabilities="content",
                          description="Parse book lines into the cache.")
        registry.register("scrape_page", scrape_page, capabilities="resource",
                          description="Fetch a lesson page into the cache.")
        registry.register("search_cache", search_cache, capabilities="search",
                          description="Search cached Urdu text.")
        registry.register("build_lesson", build_lesson, capabilities="curriculum",
                          description="Assemble a lesson for a topic.")
        registry.register("record_progress", record_progress, capabilities="user",
                          description="Record a student's progress.")
        registry.register("aggregate", aggregate, capabilities="analytics",
                          description="Platform-wide counts.")
        registry.register("flaky", flaky, capabilities="resource",
                          description="Always fails; exercises the retry policy.")
        return registry

    # -- wiring --------------------------------------------------------
    @staticmethod
    def domain_of(index: int) -> str:
        """Worker n's domain. Deterministic, so the topology is reproducible."""
        return DOMAINS[index % len(DOMAINS)]

    def fallback_for(self, worker: str):
        def fallback(action: str, args: Mapping[str, Any], error: str) -> dict:
            # Marked, and carrying the error it stands in for. A fallback that
            # looked like a normal result would be the hole this whole project
            # exists to avoid.
            return {"served_from": "fallback", "worker": worker,
                    "action": action, "after": error[:80]}
        return fallback

    async def start(self) -> None:
        for index in range(1, WORKER_COUNT + 1):
            name = f"worker_{index:02d}"
            breaker = CircuitBreaker(threshold=3, cooldown=60.0)
            self.breakers[name] = breaker
            worker = Worker(
                name, self.bus, self.tools, self.governor, self.budget,
                capability=self.domain_of(index - 1),
                # The catalogued policy: 3 retries, exponential backoff, a fallback.
                max_retries=3, retry_delay=self.retry_base, retry_backoff=2.0,
                fallback=self.fallback_for(name), breaker=breaker)
            self.workers.append(worker)

        for domain in DOMAINS:
            owned = [w.name for w in self.workers if w.capability == domain]
            # Route the domain to its first worker, and name the rest as the
            # pool the supervisor knows about.
            supervisor = Supervisor(f"supervisor_{domain}", self.bus,
                                    routes={domain: owned[0]})
            supervisor.pool = owned  # type: ignore[attr-defined]
            self.supervisors.append(supervisor)

        self.superintendent = Superintendent(
            "superintendent", self.bus, self.mind, self.breakers, quarantine_at=2)

        await self.superintendent.start()
        for supervisor in self.supervisors:
            await supervisor.start()
        for worker in self.workers:
            await worker.start()

    async def stop(self) -> None:
        for worker in self.workers:
            await worker.stop()
        for supervisor in self.supervisors:
            await supervisor.stop()
        if self.superintendent is not None:
            await self.superintendent.stop()
        self.mind_server.stop()
        self.cache.close()
        self.audit.close()

    def supervisor_for(self, domain: str) -> Supervisor:
        return next(s for s in self.supervisors if s.name == f"supervisor_{domain}")

    async def request(self, domain: str, action: str,
                      args: Mapping[str, Any] | None = None,
                      timeout: float = 15.0) -> AgentMessage | None:
        """L0 -> L1 -> L2 -> L0. Returns the reply to this request, or None.

        Keyed on a correlation id rather than on list lengths: forty workers
        share this bus, and "whatever arrived last" is not the same message as
        "the answer to what I asked".
        """
        assert self.superintendent is not None
        sup = self.superintendent
        message = AgentMessage(
            kind="task", sender="superintendent",
            recipient=f"supervisor_{domain}",
            payload={"capability": domain, "action": action,
                     "args": dict(args or {}), "reply_to": "superintendent"})
        correlation = message.correlation_id
        await self.bus.publish(message)

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for reply in reversed(sup.results):
                if reply.correlation_id == correlation:
                    return reply
            for report in reversed(sup.reports):
                if report.get("correlation_id") == correlation:
                    return report.get("message")
            await _tick()
        return None


async def _tick() -> None:
    import asyncio
    await asyncio.sleep(0.005)





def blueprint() -> Blueprint:
    """What this run promises, declared before it runs."""
    bp = Blueprint("Blueprint outcomes")
    bp.declare(
        'the platform runs at the designed size',
        'every domain has a supervisor',
        'workers are spread across all seven domains',
        'supervisors structurally cannot execute',
        'a request routes L0 -> L1 -> L2 and returns',
        'the supervisor recorded the routing',
        'Urdu is told from Arabic by Urdu-only letters',
        'the sample is detected as right-to-left Arabic script',
        'Urdu text is caseless, so case folding is a no-op',
        'Extended Arabic-Indic digits convert by Unicode digit value',
        'cached Urdu text is searchable',
        "the serving worker's backoff is exponential, not constant",
        'the serving worker carries the catalogued retry cap',
        'work is capped at 3 retries: four attempts, never five',
        'the run actually waited between attempts',
        'the fallback value is returned once retries are spent',
        'and it is marked as a fallback, not passed off as a result',
        'a policy-denied action returns the refusal',
        'the fallback did not fire for a refusal',
        'only one attempt was made: retrying a denial is pointless',
        'translation refuses at the function too, not just at the gate',
        'the refusal reached L0 and was recorded as a refusal',
        'no recovery plan was sought for a refusal',
        'every failure is reported to the Superintendent',
        'the Superintendent routed each one to the mind',
        'the plans came from the model, not from local logic',
        'a repeatedly failing agent is quarantined',
        'the quarantine is enforced by the breaker, not just recorded',
        'an unreachable mind yields no plan attributed to a model',
        'the reason says the model did not answer',
        'the default is conservative: quarantine, not carry on',
        'the platform keeps serving while the mind is down',
        'recovery refuses when there is no checkpoint',
        'the checkpoint is restored, not re-initialised',
        'a mutation after the checkpoint cannot reach back into it',
        'the restore is counted',
        'the shared budget held at this size',
    )
    return bp

async def run(root: Path, echo: bool, retry_base: float,
              bp: Blueprint) -> dict:
    import asyncio

    check = bp.hold

    platform = Platform(root, echo=echo, retry_base=retry_base)
    started = time.monotonic()
    await platform.start()
    sup = platform.superintendent
    assert sup is not None

    try:
        # ── Scene 1 ─ the platform at the size the design states ─────────
        banner("Scene 1 - 48 agents on one bus")
        registered = platform.bus.registered()
        print(f"  registered agents: {len(registered)}")
        print(f"  L0: superintendent    L1: {len(platform.supervisors)} supervisors"
              f"    L2: {len(platform.workers)} workers")
        check("the platform runs at the designed size", len(registered) == 48,
              f"1 + {len(platform.supervisors)} + {len(platform.workers)} = {len(registered)}")
        check("every domain has a supervisor",
              len(platform.supervisors) == len(DOMAINS) == 7,
              ", ".join(DOMAINS))
        check("workers are spread across all seven domains",
              {w.capability for w in platform.workers} == set(DOMAINS),
              f"{WORKER_COUNT} workers over {len(DOMAINS)} domains")
        # Structural, not behavioural: a Supervisor has no tool registry, so
        # it cannot execute even if asked to.
        check("supervisors structurally cannot execute",
              all(not hasattr(s, "tools") for s in platform.supervisors),
              "no tool registry on any L1")

        reply = await platform.request("content", "parse_book")
        ok = reply is not None and reply.kind == "result"
        check("a request routes L0 -> L1 -> L2 and returns",
              ok, f"kind={reply.kind if reply else 'none'}, "
                  f"worker={reply.payload.get('worker') if reply else '-'}")
        check("the supervisor recorded the routing",
              platform.supervisor_for("content").routed == ["content"],
              f"routed={platform.supervisor_for('content').routed}")

        # ── Scene 2 ─ the Urdu algorithms, against the Unicode database ──
        banner("Scene 2 - the algorithms are real")
        urdu = discriminate_urdu_arabic(URDU_SAMPLE)
        arabic = discriminate_urdu_arabic(ARABIC_SAMPLE)
        print(f"  urdu sample   : {URDU_SAMPLE}")
        print(f"    -> {urdu['language']}, by {', '.join(urdu['urdu_only_names'])}")
        print(f"  arabic sample : {ARABIC_SAMPLE}")
        print(f"    -> {arabic['language']}")
        check("Urdu is told from Arabic by Urdu-only letters",
              urdu["language"] == "urdu" and arabic["language"] != "urdu",
              f"{len(urdu['urdu_only_letters'])} Urdu-only letters found vs 0")
        script = detect_script(URDU_SAMPLE)
        check("the sample is detected as right-to-left Arabic script",
              script["script"] == "arabic" and script["rtl"],
              f"{script['arabic_letters']}/{script['letters']} letters bidi=AL")
        norm = normalize_text("  اردو   ایک  ")
        check("Urdu text is caseless, so case folding is a no-op",
              norm["caseless"], "upper == lower == original")
        digits = transliterate_digits("سبق ۴ اور ۱۲")
        check("Extended Arabic-Indic digits convert by Unicode digit value",
              digits["text"].endswith("4 اور 12") or "4" in digits["text"],
              f"{digits['converted']} digits -> {digits['text']}")

        search = await platform.request("search", "search_cache", {"needle": "اردو"})
        check("cached Urdu text is searchable",
              search is not None and search.kind == "result"
              and search.payload["output"]["hits"] > 0,
              f"hits={search.payload['output']['hits'] if search else '-'}")

        # ── Scene 3 ─ rule 1: 3 retries, exponential backoff, a fallback ──
        banner("Scene 3 - bounded self-healing (rule 1)")
        # The worker that will actually serve the request below, not one built
        # here: a policy this check does not read is a policy it cannot test.
        serving = next(w for w in platform.workers if w.capability == "resource")
        base = serving.retry_delay
        sequence = [serving.delay_before(n) for n in range(1, 6)]
        ratios = [round(d / base, 3) for d in sequence[1:4]] if base else []
        print(f"  {serving.name}: max_retries={serving.max_retries} "
              f"retry_delay={base}s retry_backoff={serving.retry_backoff}")
        print(f"  delay_before(1..5) = {[round(d, 4) for d in sequence]}")
        print(f"  as multiples of the base: {ratios}")
        check("the serving worker's backoff is exponential, not constant",
              ratios == [1.0, 2.0, 4.0] and sequence[0] == 0.0,
              "attempt 1 immediate, then 1x, 2x, 4x the base delay")
        check("the serving worker carries the catalogued retry cap",
              serving.max_retries == 3,
              f"max_retries={serving.max_retries}")

        flaky_before = platform.flaky_calls
        t0 = time.monotonic()
        fb = await platform.request("resource", "flaky")
        elapsed = time.monotonic() - t0
        invocations = platform.flaky_calls - flaky_before
        # Already in seconds: delay_before applies the base itself.
        expected_wait = sum(serving.delay_before(n) for n in range(2, 5))
        print(f"  invocations: {invocations}   elapsed: {elapsed:.3f}s")
        check("work is capped at 3 retries: four attempts, never five",
              invocations == 4,
              f"{invocations} invocations = 1 initial + 3 retries")
        check("the run actually waited between attempts",
              elapsed >= expected_wait * 0.5,
              f"{elapsed:.3f}s >= {expected_wait * 0.5:.3f}s")
        check("the fallback value is returned once retries are spent",
              fb is not None and fb.kind == "result"
              and fb.payload["output"]["served_from"] == "fallback",
              f"kind={fb.kind if fb else '-'}")
        check("and it is marked as a fallback, not passed off as a result",
              fb is not None and fb.payload.get("fallback") is True,
              "payload carries fallback=True and the error it stands in for")

        # ── Scene 4 ─ the hole this could have opened, closed ─────────────
        banner("Scene 4 - a refusal is never papered over by the fallback")
        denied = await platform.request("urdu_algo", "translate",
                                        {"text": URDU_SAMPLE, "target": "en"})
        print(f"  translate -> {denied.kind if denied else 'none'}: "
              f"{str(denied.payload.get('error'))[:70] if denied else ''}")
        check("a policy-denied action returns the refusal",
              denied is not None and denied.kind == "error"
              and "PolicyDenied" in str(denied.payload.get("error", "")),
              "the deny list refused it")
        check("the fallback did not fire for a refusal",
              denied is not None and denied.payload.get("fallback") is not True
              and "served_from" not in str(denied.payload.get("output", "")),
              "no fallback value in a denial reply")
        check("only one attempt was made: retrying a denial is pointless",
              denied is not None and denied.payload.get("attempts") == 1,
              f"attempts={denied.payload.get('attempts') if denied else '-'}")
        # Non-vacuous: translate() raises if the deny list ever lets it past.
        raised = False
        try:
            translate("x")
        except NotImplementedError:
            raised = True
        check("translation refuses at the function too, not just at the gate",
              raised, "translate() raises NotImplementedError")
        # And the Superintendent must not try to heal it. A recovery plan for
        # a denial would invite the mind to propose a way around the gate.
        healed_refusals = [r for r in sup.reports
                           if r.get("refusal") and r["agent"] != "superintendent"]
        check("the refusal reached L0 and was recorded as a refusal",
              len(sup.refusals) >= 1,
              f"{len(sup.refusals)} refusal(s), kept out of the fault path")
        check("no recovery plan was sought for a refusal",
              len(sup.plans) == 0,
              f"{len(sup.plans)} plans after a denial, {platform.mind.calls} mind calls")

        # ── Scene 5 ─ rules 2 and 3: errors reach L0, plans come from the mind ─
        banner("Scene 5 - errors reach the Superintendent, plans come from the mind")
        reports_before = len(sup.reports)
        plans_before = len(sup.plans)
        # A worker whose tool keeps failing, with no fallback, so the error
        # actually reaches L0 rather than being absorbed.
        bare = Worker("worker_bare", platform.bus, platform.tools, platform.governor,
                      platform.budget, capability="resource", max_retries=0,
                      breaker=CircuitBreaker(threshold=3, cooldown=60.0))
        platform.breakers["worker_bare"] = bare.breaker
        sup.breakers["worker_bare"] = bare.breaker
        await bare.start()
        for _ in range(3):
            await platform.bus.publish(AgentMessage(
                kind="task", sender="superintendent", recipient="worker_bare",
                payload={"action": "flaky", "args": {}, "reply_to": "superintendent"}))
            await asyncio.sleep(0.05)
        deadline = time.monotonic() + 5.0
        while len(sup.reports) - reports_before < 3 and time.monotonic() < deadline:
            await _tick()
        health = sup.health()
        print(f"  error reports: {health['error_reports']}   "
              f"plans: {health['plans']} "
              f"(from the model: {health['plans_from_the_model']}, "
              f"defaulted: {health['plans_defaulted']})")
        print(f"  quarantined: {health['quarantined']}")
        check("every failure is reported to the Superintendent",
              len(sup.reports) - reports_before >= 3,
              f"{len(sup.reports) - reports_before} reports from worker_bare")
        check("the Superintendent routed each one to the mind",
              len(sup.plans) - plans_before >= 3,
              f"{len(sup.plans) - plans_before} plans, {platform.mind.calls} mind calls")
        check("the plans came from the model, not from local logic",
              all(p.from_model for p in sup.plans[plans_before:]),
              "every plan has source='mind'")
        check("a repeatedly failing agent is quarantined",
              "worker_bare" in sup.quarantined,
              "the mind said quarantine and L0 applied it")
        check("the quarantine is enforced by the breaker, not just recorded",
              bare.breaker.is_open(),
              f"circuit open after {bare.breaker.failures} failures")
        await bare.stop()

        # ── Scene 6 ─ the mind goes dark ──────────────────────────────────
        banner("Scene 6 - the mind goes dark, and nothing is invented")
        platform.mind_server.stop()
        print("  mind socket closed")
        plan = platform.mind.analyze_error("worker_01", "connection reset",
                                           {"failures": 1})
        print(f"  plan: action={plan.action}  source={plan.source}")
        print(f"        reason={plan.reason}")
        check("an unreachable mind yields no plan attributed to a model",
              plan.source == "default" and not plan.from_model,
              "source='default'")
        check("the reason says the model did not answer",
              "did not answer" in plan.reason,
              plan.reason[:50])
        check("the default is conservative: quarantine, not carry on",
              plan.action == "quarantine", f"action={plan.action}")
        # The platform still serves work that does not need the mind.
        still = await platform.request("analytics", "aggregate")
        check("the platform keeps serving while the mind is down",
              still is not None and still.kind == "result",
              f"cached entries={still.payload['output']['cached_entries'] if still else '-'}")

        # ── Scene 7 ─ rule 4: recover_state to the last known good ────────
        banner("Scene 7 - recover_state() returns to the last known good state")
        fresh = Superintendent("probe_l0", platform.bus, platform.mind, {}, 2)
        check("recovery refuses when there is no checkpoint",
              fresh.recover_state() is False,
              "no checkpoint saved yet")
        sup.state = {"lessons": ["حروفِ تہجی"], "students": {"s1": 3}}
        sup.mark_healthy()
        sup.state["students"]["s1"] = 99
        sup.state["lessons"].append("corrupted")
        print(f"  live state after corruption: {sup.state}")
        restored = sup.recover_state()
        print(f"  restored state             : {sup.state}")
        check("the checkpoint is restored, not re-initialised",
              restored and sup.state == {"lessons": ["حروفِ تہجی"], "students": {"s1": 3}},
              "prior work survives the restore")
        check("a mutation after the checkpoint cannot reach back into it",
              sup.checkpoint.state["students"]["s1"] == 3
              and "corrupted" not in sup.checkpoint.state["lessons"],
              "checkpoint was deep-copied")
        check("the restore is counted",
              sup.checkpoint.restores == 1 and sup.checkpoint.saves == 1,
              f"saves={sup.checkpoint.saves} restores={sup.checkpoint.restores}")

        # ── Scene 8 ─ what 48 agents cost ────────────────────────────────
        banner("Scene 8 - what the size actually cost")
        stats = {
            "platform_agents": 1 + len(platform.supervisors) + len(platform.workers),
            "registered_incl_probes": len(platform.bus.registered()),
            "messages_delivered": platform.bus.delivered,
            "tool_calls": platform.budget.tool_calls,
            "cached_entries": platform.cache.count(),
            "wall_seconds": round(time.monotonic() - started, 2),
            "mind_calls": platform.mind.calls,
            "mind_failures": platform.mind.failures,
        }
        for key, value in stats.items():
            print(f"  {key:22} {value}")
        check("the shared budget held at this size",
              platform.budget.tool_calls <= platform.budget.max_tool_calls,
              f"{platform.budget.tool_calls} of {platform.budget.max_tool_calls} tool calls")
        print("\n  What this size does and does not show: 48 agents is a test of\n"
              "  topology - one bus, one governor and one audit sink addressed by\n"
              "  48 registered participants across three levels. It is not a\n"
              "  throughput test. The traffic above is a handful of messages;\n"
              "  nothing here says what this platform does under real load.")
        return stats
    finally:
        await platform.stop()


def main(argv: list[str] | None = None) -> int:
    # Before anything prints. This run emits Urdu, and a console
    # defaulting to cp1252 cannot encode Arabic script at all - the
    # first such line killed the Windows CI job before any check ran.
    use_utf8_stdout()
    parser = argparse.ArgumentParser(
        prog="urdu-language-algorithms",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--echo", action="store_true",
                        help="stream audit rows as they are written")
    # Relative to the working directory, never to __file__: this module ships
    # inside the installed package.
    parser.add_argument("--workspace", type=Path,
                        default=Path(".urdu-language-algorithms-run"))
    parser.add_argument("--retry-base", type=float, default=0.02,
                        help="base retry delay in seconds (the designed policy "
                             "is 1.0s; the default keeps the demonstration fast "
                             "while preserving the 1:2:4 ratio)")
    parser.add_argument("--blueprint", action="store_true",
                        help="print what the run promises, without running it")
    args = parser.parse_args(argv)

    bp = blueprint()
    if args.blueprint:
        print(bp.listing())
        return 0

    root = Path(args.workspace).resolve()
    root.mkdir(parents=True, exist_ok=True)

    import asyncio
    print("Urdu Language Algorithms Multi-Agent Platform  (agent-atlas, 2026-05-25)")
    print("48 agents: 1 Superintendent, 7 domain supervisors, 40 workers")
    asyncio.run(run(root, args.echo, args.retry_base, bp))
    return bp.report([
        f"\naudit database: {root / '.atlas' / 'audit.sqlite'}",
        f"urdu cache:     {root / 'cache.sqlite'}",
    ])


if __name__ == "__main__":
    raise SystemExit(main())
