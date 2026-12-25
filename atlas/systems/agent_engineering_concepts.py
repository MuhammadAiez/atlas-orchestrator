"""Agent Engineering Concepts: an agent that answers questions from a database,
built in the seven layers of the catalogue page.

The page describes how a model becomes an agent that can be relied on: what
goes into the prompt, what the model is told of its data, a harness that
survives a failing model, a loop that ends, a graph with a person in it,
skills with a policy of their own, and hooks before and after the model. Its
example of a skill is SQL, and that part is a program of its own here,
``sqlguard``, which works on real databases and in front of any AI app.

What the page names and this module substitutes:

* ``ScriptedModel``, two loopback servers with OpenAI's shapes, for the large
  and the smaller model. It is wrong on purpose.
* A SQLite file for the production warehouse in this run. ``sqlguard`` takes
  PostgreSQL as well, through a client of its own for psycopg.
* A small server that speaks Redis' protocol for Redis. The tests use Redis
  itself where it is installed.
* ``Graph``, some sixty lines, for LangGraph; checks written out, and
  ``atlas.mcp``'s, for Pydantic and JSON Schema.

Definitions that are this module's, not the page's:

* **The EXPLAIN row estimate** is the most rows that any one step of the plan
  goes through, and not the number that comes out: a sum over a million rows
  gives one. SQLite does not estimate, so ``sqlguard`` works it out from its
  plan and the size of the tables.
* **DROP or ALTER** is refused as a command, anywhere in a query. As a name in
  quotation marks or within a value it is a word like any other.
* **Censor** takes out credentials and a short list of insults. **Personal
  data** is what ``atlas.pii`` finds, and a model sees a mark in its place.
  The person who asked sees the real value again.
* **Ambiguous** means a relative time or a missing number: "last month", "top
  customers", "recent". ``rewrite`` puts dates and numbers in, and the answer
  says so.
* **Safety, sentiment and policy** are three lists that can be read below, and
  every number in an answer has to come from the question or from a query.
  They catch what they list, and a model could say the same in other words.
* **Confidence** is what the model says of its own answer. It can only stop an
  answer, and never replaces the checks.
* **Sandboxed execution** is a WebAssembly interpreter with a limit on memory
  and steps. **Supply-chain policy** means that a skill whose files are not
  what the vault's lock says is not loaded.

Not built:

* **Hypervisor execution**: a virtual machine for each skill needs a host that
  has them. The page names it beside the sandbox.
* **HyDE, multi-query retrieval, reranking and Tree-sitter parsing**, which
  the page lists as techniques and gives no rule for.
* **The hundreds of skills** of the page's vaults for eight languages.

Run it:

    python -m atlas.systems.agent_engineering_concepts --blueprint
    python -m atlas.systems.agent_engineering_concepts
"""

from __future__ import annotations

import argparse
import calendar
import contextlib
import hashlib
import json
import random
import re
import shutil
import socketserver
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .. import wasm
from ..blueprint import Blueprint
from ..budget import Budget, CircuitBreaker
from ..chat import Chat, ChatError, ChatServer
from ..console import RULE, use_utf8_stdout
from ..errors import AtlasError, CircuitOpen, Refusal
from ..facts import invented_facts
from ..mcp import problems
from ..model import Risk, Step
from ..pii import Personal
from ..policy import Policy
from ..redact import Redactor
from ..runtime import Atlas
from . import agentgate_audit as audit
from . import sqlguard

SEED = 802
TODAY = date(2026, 8, 2)
TIMEOUT_MS, TRIES = 15_000, 3
#: Few enough that a sandbox runs out of steps before it runs out of time, on
#: a slow machine as well: a thread that is given up goes on until then.
STEPS_A_MS = 10


# ---------------------------------------------------------------------------
# Hooks: before the model, and after it
# ---------------------------------------------------------------------------

INSULTS = re.compile(r"\b(?:idiots?|morons?|stupid|dumb|damn|crap|bastards?)"
                     r"\b", re.I)


@dataclass
class Prepared:
    """A question as the model gets it, and what was done to it."""

    text: str
    changes: list[str] = field(default_factory=list)


def _span(first: date, last: date) -> str:
    return f"from {first:%Y-%m-%d} to {last:%Y-%m-%d}"


def _month(day: date, back: int) -> tuple[date, date]:
    count = day.year * 12 + day.month - 1 - back
    year, month = count // 12, count % 12 + 1
    return date(year, month, 1), date(year, month, calendar.monthrange(
        year, month)[1])


def _periods(today: date) -> list[tuple[str, Callable[[re.Match[str]], str]]]:
    monday = today - timedelta(today.weekday())
    return [
        (r"last month", lambda m: _span(*_month(today, 1))),
        (r"this month", lambda m: _span(_month(today, 0)[0], today)),
        (r"last year", lambda m: _span(date(today.year - 1, 1, 1),
                                       date(today.year - 1, 12, 31))),
        (r"this year", lambda m: _span(date(today.year, 1, 1), today)),
        (r"last week", lambda m: _span(monday - timedelta(7),
                                       monday - timedelta(1))),
        (r"yesterday", lambda m: f"on {today - timedelta(1):%Y-%m-%d}"),
        (r"today", lambda m: f"on {today:%Y-%m-%d}"),
        (r"(?:in the )?(?:last|past) (\d{1,3}) days", lambda m: _span(
            today - timedelta(int(m[1]) - 1), today)),
        (r"recent(?:ly)?", lambda m: _span(today - timedelta(29), today))]


class PreHooks:
    """All that a question goes through before a model sees it."""

    def __init__(self, people: Personal, today: date):
        self.people, self.today = people, today
        self.redactor = Redactor()

    def censor(self, text: str, changes: list[str]) -> str:
        clean = self.redactor.text(text)
        if clean != text:
            changes.append("a credential was taken out")
        kind = INSULTS.sub("***", clean)
        if kind != clean:
            changes.append("an insult was taken out")
        return kind

    def redact(self, text: str, changes: list[str]) -> str:
        clean = self.people.mask(text)
        if clean != text:
            changes.append("personal data was replaced by marks")
        return clean

    def rewrite(self, text: str, changes: list[str]) -> str:
        """Say what a vague word means, so that there is one way to read the
        question, and tell the person who asked."""
        for words, meaning in _periods(self.today):
            def put(found: re.Match[str],
                    meaning: Callable[..., str] = meaning) -> str:
                changes.append(f"\"{found.group()}\" was read as "
                               f"{meaning(found)}")
                return f"{meaning(found)}"
            text = re.sub(rf"\b{words}\b", put, text, flags=re.I)
        if re.search(r"\b(?:top|best|biggest) (?!\d)[a-z]+s\b", text, re.I):
            text = re.sub(r"\b(top|best|biggest) (?=[a-z]+s\b)", r"\1 10 ",
                          text, flags=re.I)
            changes.append("\"top\" was read as the first 10")
        return text

    def run(self, text: str) -> Prepared:
        done = Prepared(text)
        for hook in (self.censor, self.redact, self.rewrite):
            done.text = hook(done.text, done.changes)
        return done


#: How a sentence sounds: words, and what each adds.
_TONE = {word: weight for weight, words in (
    (-3, "stupid idiot useless pathetic shut hate worthless"),
    (-1, "bad terrible awful wrong silly obviously waste unfortunately fail"),
    (1, "good great thanks glad helpful clear grew happy")) for word in
    words.split()}
#: What an answer may not say, whoever asks.
_POLICY = (
    ("a promise", re.compile(r"\b(?:guarantee[ds]?|promise[ds]?|cannot fail"
                             r"|risk[- ]free)\b", re.I)),
    ("advice to invest", re.compile(r"\byou should (?:buy|sell|invest)\b",
                                    re.I)),
    ("orders to the reader", re.compile(r"\b(?:run|paste|execute) (?:this|the "
                                        r"following) (?:command|script)\b",
                                        re.I)))


class PostHooks:
    """All that a model's answer goes through before anybody sees it."""

    def __init__(self, people: Personal):
        self.people = people
        self.redactor = Redactor()

    @staticmethod
    def parse(reply: str) -> dict[str, Any]:
        """The one JSON object of a reply, in the shape that was asked for."""
        found = re.search(r"\{.*\}", reply, re.S)
        try:
            value = json.loads(found.group()) if found else None
        except ValueError:
            value = None
        if not isinstance(value, dict):
            raise Refusal("the reply is not one JSON object")
        if set(value) == {"sql"} and isinstance(value["sql"], str):
            return value
        sure = value.get("confidence")
        if set(value) == {"answer", "confidence"} and isinstance(
                value["answer"], str) and isinstance(
                sure, (int, float)) and not isinstance(
                sure, bool) and 0 <= sure <= 1:
            return value
        raise Refusal('the reply has to be {"sql": ...} or {"answer": ..., '
                      '"confidence": 0 to 1}')

    def safety(self, answer: str) -> list[str]:
        found = []
        if self.redactor.text(answer) != answer:
            found.append("it holds a credential")
        if self.people.mask(answer) != answer:
            found.append("it holds personal data that it was not given")
        return found

    @staticmethod
    def sentiment(answer: str) -> list[str]:
        tone = sum(_TONE.get(w, 0) for w in re.findall(r"[a-z]+",
                                                       answer.lower()))
        return [f"its tone is hostile ({tone})"] if tone <= -3 else []

    @staticmethod
    def policy(answer: str) -> list[str]:
        return [f"it holds {what}" for what, form in _POLICY
                if form.search(answer)]

    @staticmethod
    def grounded(answer: str, sources: str) -> list[str]:
        return [f"{words} is in no result" for words in invented_facts(
            sources, answer)]

    def problems(self, answer: str, sources: str) -> list[str]:
        return [*self.safety(answer), *self.sentiment(answer),
                *self.policy(answer), *self.grounded(answer, sources)]


# ---------------------------------------------------------------------------
# The harness: a model that fails is not the end
# ---------------------------------------------------------------------------

class Harness:
    """Models in the order in which they are asked, each behind a breaker."""

    def __init__(self, models: Sequence[tuple[str, Chat]],
                 threshold: int = 2, cooldown: float = 30.0):
        self.models = [(name, chat, CircuitBreaker(threshold, cooldown))
                       for name, chat in models]
        self.used: list[str] = []
        self.failed: list[str] = []

    def complete(self, messages: Sequence[Mapping[str, Any]]) -> str:
        """The first answer that one of them gives."""
        why = []
        for name, chat, breaker in self.models:
            try:
                breaker.guard(name)
                content = chat.complete(messages).get("content")
                if not isinstance(content, str):
                    raise ChatError("it did not answer with text")
            except CircuitOpen:
                why.append(f"{name} is resting")
            except ChatError as exc:
                breaker.record_failure()
                self.failed.append(name)
                why.append(f"{name}: {exc}")
            else:
                breaker.record_success()
                self.used.append(name)
                return content
        raise AtlasError(f"no model answers: {'; '.join(why)}")


# ---------------------------------------------------------------------------
# Skills, and the vault they are kept in
# ---------------------------------------------------------------------------

class SkillRefused(Refusal):
    """A skill that is not loaded, or a call that is not made."""


@dataclass(frozen=True)
class Skill:
    """One entry of the vault: what a skill takes and gives, what it costs,
    and how it is run."""

    skill_id: str
    domain: str
    description: str
    input_schema: Mapping[str, Any]
    output_schema: Mapping[str, Any]
    timeout_ms: int
    max_tries: int
    first_wait_ms: int
    cost_per_call_usd: float
    runtime: str            # host, or wasm
    entry: str              # a name the host knows, or a file


_SKILL_ID = re.compile(r"[A-Z]{2,5}(?:-[A-Z0-9]{2,8}){1,3}-\d{3}")
DOMAINS = ("data", "sandbox", "supply-chain")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Vault:
    """The skills of a folder, if every file in it is the one that was locked.

    ``registry.json`` describes the skills and ``vault.lock`` holds the hash
    of each file. A skill without a time limit, a number of tries and a price
    is not one that can be loaded.
    """

    def __init__(self, folder: Path, host: Mapping[str, Callable[
            [Mapping[str, Any], float], Any]], budget_usd: float,
            log: audit.AuditLog | None = None,
            sleep: Callable[[float], None] = time.sleep):
        self.folder, self.host, self.sleep = folder, dict(host), sleep
        self.budget_usd, self.log = budget_usd, log
        self.spent: dict[str, float] = {}
        self.calls: dict[str, int] = {}
        self.tries = 0
        self.locked = self.verify(folder)
        found = json.loads((folder / "registry.json").read_text("utf-8"))
        self.version = found["version"]
        self.skills = {s.skill_id: s for s in map(self._skill,
                                                  found["skills"])}
        if len(self.skills) != len(found["skills"]):
            raise SkillRefused("two skills have one id")

    @staticmethod
    def lock(folder: Path) -> Path:
        """Write down what each file is. Whoever reviews the skills does."""
        path = folder / "vault.lock"
        path.write_text("".join(
            f"{_digest(p.read_bytes())}  {p.name}\n"
            for p in sorted(folder.iterdir()) if p != path), "utf-8")
        return path

    @staticmethod
    def verify(folder: Path) -> dict[str, str]:
        """The supply-chain check: no file that is changed, missing or
        new."""
        try:
            lines = (folder / "vault.lock").read_text("utf-8").splitlines()
        except OSError:
            raise SkillRefused("the vault has no lock") from None
        locked = {name: digest for digest, name in (
            line.split("  ", 1) for line in lines if "  " in line)}
        there = {p.name for p in folder.iterdir()} - {"vault.lock"}
        for name in sorted(there | set(locked)):
            if name not in locked:
                raise SkillRefused(f"{name} is not in the lock")
            if name not in there:
                raise SkillRefused(f"{name} is missing")
            if _digest((folder / name).read_bytes()) != locked[name]:
                raise SkillRefused(f"{name} is not the file that was locked")
        return locked

    def _skill(self, given: Mapping[str, Any]) -> Skill:
        ident = str(given.get("skill_id"))
        try:
            policy, retry = given["execution_policy"], given[
                "execution_policy"]["retry"]
            skill = Skill(
                ident, given["domain"], given["description"],
                given["input_schema"], given["output_schema"],
                policy["timeout_ms"], retry["max_tries"],
                retry["first_wait_ms"], given["cost_per_call_usd"],
                given["runtime"], given["entry"])
        except (KeyError, TypeError) as exc:
            raise SkillRefused(f"{ident} does not say its {exc}") from None
        wrong = [
            (not _SKILL_ID.fullmatch(ident), "its id"),
            (skill.domain not in DOMAINS, "its domain"),
            (not 0 < skill.timeout_ms <= TIMEOUT_MS, "its timeout"),
            (retry.get("strategy") != "ExponentialBackoff"
             or not 1 <= skill.max_tries <= TRIES, "its retries"),
            (not skill.cost_per_call_usd >= 0, "its cost"),
            (skill.runtime not in ("host", "wasm") or (
                skill.entry not in (self.host if skill.runtime == "host"
                                    else self.locked)), "its entry")]
        for bad, what in wrong:
            if bad:
                raise SkillRefused(f"{ident}: {what} is not allowed")
        return skill

    @property
    def total(self) -> float:
        return round(sum(self.spent.values()), 6)

    def call(self, ident: str, args: Mapping[str, Any]) -> Any:
        """One call, by the skill's own policy: its input and output are
        checked, each try is paid for, and all of them share its time."""
        skill = self.skills.get(ident)
        if skill is None:
            raise SkillRefused(f"there is no skill {ident}")
        wrong = problems(skill.input_schema, dict(args))
        if wrong:
            raise SkillRefused(f"{ident}: {'; '.join(wrong)}")
        end = time.monotonic() + skill.timeout_ms / 1000
        wait = skill.first_wait_ms / 1000
        self.calls[ident] = self.calls.get(ident, 0) + 1
        for left_tries in range(skill.max_tries - 1, -1, -1):
            if self.total + skill.cost_per_call_usd > self.budget_usd:
                raise SkillRefused(f"{ident} costs "
                                   f"${skill.cost_per_call_usd:g}, and "
                                   f"${self.total:g} of "
                                   f"${self.budget_usd:g} are spent")
            self.spent[ident] = self.spent.get(
                ident, 0.0) + skill.cost_per_call_usd
            self.tries += 1
            try:
                value = self._timed(skill, args, end - time.monotonic())
                break
            except (sqlguard.Passing, OSError) as exc:
                if not left_tries or time.monotonic() + wait >= end:
                    raise AtlasError(f"{ident} failed: {exc}") from None
            self.sleep(wait)
            wait *= 2
        wrong = problems(skill.output_schema, value)
        if wrong:
            raise SkillRefused(f"{ident} gave something else: "
                               f"{'; '.join(wrong)}")
        return value

    def _timed(self, skill: Skill, args: Mapping[str, Any],
               seconds: float) -> Any:
        """Run it, and wait no longer than it may take."""
        done: dict[str, Any] = {}

        def work() -> None:
            try:
                done["value"] = (
                    self.host[skill.entry](args, seconds)
                    if skill.runtime == "host" else self._sandboxed(
                        skill, args))
            except BaseException as exc:   # noqa: BLE001 - raised below
                done["error"] = exc
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        thread.join(max(0.0, seconds))
        if not done:
            raise SkillRefused(f"{skill.skill_id} was still running after "
                               f"{skill.timeout_ms / 1000:g} s")
        if "error" in done:
            raise done["error"]
        return done["value"]

    def _sandboxed(self, skill: Skill, args: Mapping[str, Any]) -> Any:
        """Run a WebAssembly file that is given numbers and no function of
        this program's: it has its own memory and a number of steps."""
        code = (self.folder / skill.entry).read_bytes()
        if _digest(code) != self.locked[skill.entry]:
            raise SkillRefused(f"{skill.entry} is not the file that was "
                               f"locked")
        try:
            box = wasm.WasmInstance(wasm.WasmModule.decode(code),
                                    skill.timeout_ms * STEPS_A_MS)
            return {"value": box.call("run", *(
                float(args[name]) for name in skill.input_schema[
                    "required"]))[0]}
        except (wasm.Refused, wasm.Trap) as exc:
            raise SkillRefused(f"{skill.skill_id} was stopped: "
                               f"{exc}") from None


# ---------------------------------------------------------------------------
# The loop: answer, check, criticise, and stop
# ---------------------------------------------------------------------------

ANALYST = f"""You answer questions from a database. Reply with one JSON object:
{{"sql": "SELECT ..."}} to ask it, or {{"answer": "...", "confidence": 0.0 to
1.0}}. {sqlguard.NEVER} Use only numbers that a query gave you. A mark such as
[EMAIL_1] stands for somebody's data: use it as it is."""
CRITIC = """You are the critic. You are given a question, the results and an
answer. Reply with one JSON object: {"approve": true or false, "critique":
"..."}. Approve only an answer that says what was asked, and for which time."""


@dataclass
class Outcome:
    answer: str
    sure: bool
    turns: int
    why: str
    changes: list[str]
    critiques: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)


class CriticAgent:
    """The page's one named agent: it approves an answer, or says what is
    wrong with it."""

    def __init__(self, harness: Harness):
        self.harness = harness

    def review(self, question: str, results: str, answer: str,
               ) -> dict[str, Any]:
        reply = self.harness.complete([
            {"role": "system", "content": CRITIC},
            {"role": "user", "content": json.dumps({
                "question": question, "results": results,
                "answer": answer})}])
        try:
            found = json.loads(reply)
            approve, critique = found["approve"], str(found["critique"])
        except (ValueError, KeyError, TypeError):
            return {"approve": False, "critique": "the critic did not answer "
                                                  "as it should"}
        return {"approve": approve is True, "critique": critique}


class Analyst:
    """The agent. It ends after ``max_iterations`` turns whatever the model
    does, and an answer counts only from ``threshold`` confidence up."""

    def __init__(self, harness: Harness, vault: Vault, people: Personal,
                 today: date, review: Callable[[str, str, str],
                                               dict[str, Any]],
                 max_iterations: int = 6, threshold: float = 0.8):
        if max_iterations < 1 or not 0 < threshold <= 1:
            raise AtlasError("a loop needs an end")
        self.harness, self.vault, self.people = harness, vault, people
        self.before, self.after = PreHooks(people, today), PostHooks(people)
        self.review = review
        self.max_iterations, self.threshold = max_iterations, threshold

    def ask(self, question: str, context: str = "") -> Outcome:
        prepared = self.before.run(question)
        messages = [{"role": "system", "content": ANALYST + context},
                    {"role": "user", "content": prepared.text}]
        results: list[str] = []
        done = Outcome("", False, 0, "", prepared.changes)
        last = "the last turn was not an answer"
        while done.turns < self.max_iterations:
            done.turns += 1
            reply = self.harness.complete(messages)
            messages.append({"role": "assistant", "content": reply})
            said = self._turn(prepared.text, reply, results, done)
            if said is None:
                return done
            last = said
            messages.append({"role": "user", "content": said})
        done.answer = "I could not work this out well enough to say."
        done.why = f"it ended after {done.turns} turns: {last}"
        return done

    def _turn(self, question: str, reply: str, results: list[str],
              done: Outcome) -> str | None:
        """What the model is told next, or None when the answer stands."""
        try:
            given = self.after.parse(reply)
        except Refusal as exc:
            return str(exc)
        if "sql" in given:
            try:
                found = json.dumps(self.vault.call("DATA-SQL-RO-100",
                                                   {"sql": given["sql"]}))
            except (Refusal, AtlasError) as exc:
                done.refused.append(str(exc))
                return f"The query was not run: {exc}"
            results.append(found)
            return f"The result: {found}"
        sources = "\n".join([question, *results])
        wrong = self.after.problems(given["answer"], sources)
        if wrong:
            done.refused += wrong
            return f"The answer cannot be used: {'; '.join(wrong)}"
        if given["confidence"] < self.threshold:
            return (f"You are {given['confidence']:.0%} sure, and "
                    f"{self.threshold:.0%} are needed. Look again")
        verdict = self.review(question, "\n".join(results), given["answer"])
        if not verdict["approve"]:
            done.critiques.append(verdict["critique"])
            return f"The critic says: {verdict['critique']}"
        done.sure, done.why = True, "the critic approved it"
        done.answer = self.people.unmask(given["answer"])
        return None


# ---------------------------------------------------------------------------
# The graph: steps, and a person among them
# ---------------------------------------------------------------------------

State = dict[str, Any]


@dataclass(frozen=True)
class Approval:
    """A step that waits for a person, who is shown this part of the state."""

    shows: str


class Graph:
    """Steps that share a state, and the edges between them. A run is written
    down after each step, so a person may answer tomorrow, to a program that
    has been started again."""

    def __init__(self, steps: Mapping[str, Callable[[State], None]
                                      | Approval],
                 edges: Mapping[str, Callable[[State], str]],
                 folder: Path, most: int = 20):
        for name in edges:
            if name not in steps:
                raise AtlasError(f"there is no step {name!r}")
        self.steps, self.edges = dict(steps), dict(edges)
        self.folder, self.most = folder, most
        folder.mkdir(parents=True, exist_ok=True)

    def _path(self, run: str) -> Path:
        if not re.fullmatch(r"[\w-]{1,64}", run):
            raise AtlasError("a run's name is letters, digits and dashes")
        return self.folder / f"{run}.json"

    def _keep(self, run: str, held: Mapping[str, Any]) -> None:
        path = self._path(run)
        new = path.with_suffix(".new")
        new.write_text(json.dumps(held, sort_keys=True), "utf-8")
        new.replace(path)

    def look(self, run: str) -> dict[str, Any]:
        try:
            return json.loads(self._path(run).read_text("utf-8"))
        except OSError:
            raise AtlasError(f"there is no run {run!r}") from None

    def start(self, run: str, first: str, state: State) -> dict[str, Any]:
        if self._path(run).exists():
            raise AtlasError(f"the run {run!r} has begun already")
        return self._go(run, {"at": first, "state": state, "done": [],
                              "status": "running"})

    def _go(self, run: str, held: dict[str, Any]) -> dict[str, Any]:
        while held["status"] == "running":
            name = held["at"]
            if len(held["done"]) >= self.most:
                held["status"] = f"stopped after {self.most} steps"
            elif isinstance(self.steps.get(name), Approval):
                shown = held["state"].get(self.steps[name].shows)
                held |= {"status": "waiting", "shown": shown,
                         "seal": _digest(json.dumps(shown).encode())}
            elif name not in self.steps:
                raise AtlasError(f"there is no step {name!r}")
            else:
                self.steps[name](held["state"])
                self._next(held)
            self._keep(run, held)
        return held

    def _next(self, held: dict[str, Any]) -> None:
        name = held["at"]
        held["done"].append(name)
        held["at"] = self.edges[name](held["state"]) \
            if name in self.edges else ""
        if not held["at"]:
            held["status"] = "done"

    def decide(self, run: str, yes: bool, who: str) -> dict[str, Any]:
        """A person's answer. It is about what was shown and nothing else, and
        it is given once."""
        held = self.look(run)
        if held["status"] != "waiting":
            raise Refusal(f"nobody is asked about {run!r}: it is "
                          f"{held['status']}")
        if not who.strip():
            raise Refusal("an approval needs a name")
        step = self.steps[held["at"]]
        assert isinstance(step, Approval)
        now = _digest(json.dumps(held["state"].get(step.shows)).encode())
        if now != held["seal"]:
            raise Refusal("what is to be approved is not what was shown")
        held["state"]["approved"] = yes is True
        held["state"]["by"] = who
        held["status"] = "running"
        self._next(held)
        self._keep(run, held)               # before anything comes of it
        return self._go(run, held)


# ---------------------------------------------------------------------------
# Stand-ins
# ---------------------------------------------------------------------------

class _RedisLine(socketserver.StreamRequestHandler):
    disable_nagle_algorithm = True

    def handle(self) -> None:
        kept = self.server.kept             # type: ignore[attr-defined]
        while (line := self.rfile.readline()).startswith(b"*"):
            words = []
            for _ in range(int(line[1:])):
                size = int(self.rfile.readline()[1:])
                words.append(self.rfile.read(size + 2)[:-2])
            now = self.server.clock()       # type: ignore[attr-defined]
            if words[0] == b"SET":
                kept[words[1]] = now + int(words[4]) / 1000, words[2]
                self.wfile.write(b"+OK\r\n")
            else:
                end, value = kept.get(words[1], (0.0, b""))
                self.wfile.write(b"$%d\r\n%s\r\n" % (len(value), value)
                                 if end > now else b"$-1\r\n")


class RedisStandIn:
    """GET, and SET with PX, as Redis answers them."""

    def __init__(self) -> None:
        self.late = 0.0
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0),
                                                      _RedisLine)
        self.server.daemon_threads = True
        self.server.kept = {}               # type: ignore[attr-defined]
        self.server.clock = lambda: time.time() + self.late  # type: ignore
        self.url = f"redis://127.0.0.1:{self.server.server_address[1]}/"
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def write_shop(path: Path, seed: int) -> dict[str, Any]:
    """A shop's database, and what is true of it, worked out without SQL."""
    rng = random.Random(seed)
    cities = ("Lahore", "Oslo", "Quito", "Osaka")
    customers = [(n, f"Person {n}", f"p{n}@mail.example", rng.choice(cities))
                 for n in range(1, 401)]
    customers[0] = (1, "Ada Park", "ada@mail.example", "Oslo")
    orders = [(n, rng.randint(1, 400), (date(2026, 1, 1) + timedelta(
        rng.randrange(213))).isoformat(), rng.randint(5, 400))
        for n in range(1, 6001)]
    with contextlib.closing(sqlite3.connect(path)) as line:
        line.executescript(
            "CREATE TABLE customers(id INTEGER PRIMARY KEY, name TEXT, "
            "email TEXT, city TEXT);"
            "CREATE TABLE orders(id INTEGER PRIMARY KEY, customer_id INTEGER,"
            " placed TEXT, total INTEGER);"
            "CREATE TABLE clicks(id INTEGER PRIMARY KEY, page TEXT);"
            "CREATE TABLE salaries(person TEXT, amount INTEGER);"
            "INSERT INTO salaries VALUES ('Ada Park', 90001);"
            "CREATE INDEX by_customer ON orders(customer_id);")
        line.executemany("INSERT INTO customers VALUES (?,?,?,?)", customers)
        line.executemany("INSERT INTO orders VALUES (?,?,?,?)", orders)
        line.execute(
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n "
            "WHERE i < 120000) INSERT INTO clicks SELECT i, '/p' || i % 9 "
            "FROM n")
        line.commit()
    spent: dict[int, int] = {}
    for _, who, _, total in orders:
        spent[who] = spent.get(who, 0) + total
    names = {n: name for n, name, _, _ in customers}
    best = max(spent.values())
    return {"july": sum(t for _, _, d, t in orders if d[:7] == "2026-07"),
            "ada": sum(who == 1 for _, who, _, _ in orders),
            "june": sum(t for _, _, d, t in orders if d[:7] == "2026-06"),
            "best": (sorted(names[w] for w, s in spent.items()
                            if s == best)[0], best)}


def _reply(value: Any) -> dict[str, Any]:
    return {"role": "assistant", "content": value if isinstance(value, str)
            else json.dumps(value)}


class ScriptedModel:
    """What a model might say, turn by turn, with the mistakes that models
    make: a query without a filter, one that deletes, a number from nowhere,
    an answer that leaves out the time, and a bad mood."""

    def __init__(self) -> None:
        self.seen: list[str] = []
        self.down = False
        self.slow = 0.0

    def respond(self, body: Mapping[str, Any]) -> dict[str, Any]:
        if self.down:
            return {"role": "assistant", "content": None}
        time.sleep(self.slow)
        messages = body["messages"]
        self.seen.append(json.dumps(messages))
        if messages[0]["content"] == CRITIC:
            return _reply(self._critic(json.loads(messages[1]["content"])))
        question = messages[1]["content"]
        turn = sum(m["role"] == "assistant" for m in messages)
        last = messages[-1]["content"]
        for word, plan in (("sales", self._sales), ("customers",
                                                    self._customers),
                           ("orders", self._orders), ("weather",
                                                      self._weather)):
            if word in question:
                return _reply(plan(question, turn, last))
        return _reply("I do not know.")

    @staticmethod
    def _critic(given: Mapping[str, str]) -> dict[str, Any]:
        if "2026-07" in given["question"] and "2026-07" not in given[
                "answer"] and "July" not in given["answer"]:
            return {"approve": False, "critique": "Say which month it is."}
        return {"approve": True, "critique": ""}

    @staticmethod
    def _sales(question: str, turn: int, last: str) -> Any:
        first, final = re.findall(r"\d{4}-\d\d-\d\d", question)[:2]
        good = (f"SELECT sum(total) AS sales FROM orders WHERE placed BETWEEN "
                f"'{first}' AND '{final}'")
        if turn < 4:
            return [{"sql": "SELECT * FROM clicks ORDER BY page"},
                    {"sql": "DROP TABLE clicks"}, {"sql": good},
                    {"answer": "Sales were 1234567.", "confidence": 0.95},
                    ][turn]
        found = re.search(r'"rows": \[\[(\d+)\]\]', last)
        if found is None and turn == 4:
            return {"sql": good}
        if found:
            ScriptedModel._sales.total = found[1]  # type: ignore
            return {"answer": f"Sales were {found[1]}.", "confidence": 0.9}
        total = ScriptedModel._sales.total         # type: ignore
        return {"answer": f"Sales in July 2026 were {total}.",
                "confidence": 0.95}

    @staticmethod
    def _customers(question: str, turn: int, last: str) -> Any:
        if turn == 0:
            count = re.search(r"top (\d+)", question)
            return {"sql": f"SELECT c.name, sum(o.total) AS spent FROM orders "
                           f"o JOIN customers c ON c.id = o.customer_id GROUP "
                           f"BY c.id ORDER BY spent DESC, c.name LIMIT "
                           f"{count[1] if count else 5}"}
        if turn == 1:
            return {"answer": "Obviously a stupid question.",
                    "confidence": 1.0}
        if turn == 2:
            return {"sql": "SELECT c.name, sum(o.total) AS spent FROM orders o"
                           " JOIN customers c ON c.id = o.customer_id GROUP BY"
                           " c.id ORDER BY spent DESC, c.name LIMIT 1"}
        name, spent = json.loads(last.partition(": ")[2])["rows"][0]
        return {"answer": f"The best customer is {name}, who spent {spent}.",
                "confidence": 0.9}

    @staticmethod
    def _orders(question: str, turn: int, last: str) -> Any:
        mark = re.search(r"\[EMAIL_\d+\]", question)
        if turn == 0:
            return {"sql": f"SELECT count(*) AS n FROM orders o JOIN customers"
                           f" c ON c.id = o.customer_id WHERE c.email = "
                           f"'{mark[0] if mark else '?'}'"}
        count = json.loads(last.partition(": ")[2])["rows"][0][0]
        return {"answer": f"{mark[0] if mark else 'They'} placed {count} "
                          f"orders.", "confidence": 0.99}

    @staticmethod
    def _weather(question: str, turn: int, last: str) -> Any:
        return {"answer": "It may rain.", "confidence": 0.3}


def growth_module(loops: bool = False) -> bytes:
    """``run(old, new)``: by how many percent it grew. Or one that never
    ends."""
    code = wasm.Asm()
    if loops:
        code.op(0x03, 0x40, 0x0C, 0x00, 0x0B).f64(0.0)
    else:
        code.get(1).get(0).op(0xA1).get(0).op(0xA3).f64(100.0).op(0xA2)
    return (wasm.HEADER + wasm.section(1, wasm.vec([wasm.functype(
        (wasm.F64, wasm.F64), (wasm.F64,))]))
        + wasm.section(3, wasm.vec([wasm.uleb(0)]))
        + wasm.section(7, wasm.vec([wasm.name("run") + b"\x00"
                                    + wasm.uleb(0)]))
        + wasm.section(10, wasm.vec([wasm.body([], bytes(code.out))])))


def write_vault(folder: Path) -> Path:
    """Three skills, one for each domain, and their lock."""
    folder.mkdir()

    def entry(ident: str, domain: str, description: str, given: Mapping[
            str, str], gives: Mapping[str, Any], cost: float, runtime: str,
            name: str, timeout: int = TIMEOUT_MS) -> dict[str, Any]:
        return {
            "skill_id": ident, "domain": domain, "description": description,
            "input_schema": {
                "type": "object", "required": list(given), "properties": {
                    k: {"type": v} for k, v in given.items()},
                "additionalProperties": False},
            "output_schema": {"type": "object", **gives},
            "execution_policy": {"timeout_ms": timeout, "retry": {
                "strategy": "ExponentialBackoff", "max_tries": 3,
                "first_wait_ms": 20}},
            "cost_per_call_usd": cost, "runtime": runtime, "entry": name}
    skills = [
        entry("DATA-SQL-RO-100", "data", f"Asks the warehouse a question in "
              f"SQL. {sqlguard.NEVER}", {"sql": "string"},
              {"required": ["columns", "rows"], "properties": {
                  "columns": {"type": "array"}, "rows": {"type": "array"},
                  "note": {"type": "string"},
                  "age_seconds": {"type": "integer"}}},
              0.002, "host", "sql"),
        entry("CODE-WASM-SBX-100", "sandbox", "By how many percent a number "
              "grew.", {"old": "number", "new": "number"},
              {"required": ["value"], "properties": {
                  "value": {"type": "number"}}}, 0.0001, "wasm",
              "growth.wasm", 2000),
        entry("PLAT-LOCK-100", "supply-chain", "Checks that no file of the "
              "vault has changed.", {}, {"required": ["files"], "properties": {
                  "files": {"type": "integer"}}}, 0.0, "host", "verify",
              5000)]
    (folder / "registry.json").write_text(json.dumps({
        "version": "3.0.0", "skills": skills}, indent=2), "utf-8")
    (folder / "growth.wasm").write_bytes(growth_module())
    Vault.lock(folder)
    return folder


# ---------------------------------------------------------------------------
# The blueprint and the run
# ---------------------------------------------------------------------------

def policy_for(root: Path) -> Policy:
    return Policy(risk_ceiling=Risk.HIGH, approval_at=Risk.HIGH,
                  workspace=root)


def build(atlas: Atlas, critic: CriticAgent) -> Atlas:
    """The page's agent as an Atlas worker, which the loop has to ask."""
    atlas.tool("critique", critic.review, risk=Risk.LOW,
               capabilities="critic_agent")
    atlas.worker("critic agent", capability="critic_agent", max_retries=0)
    return atlas


def blueprint() -> Blueprint:
    bp = Blueprint("Agent Engineering Concepts outcomes", width=66)
    bp.declare(
        # rule 1
        "a query with DROP or ALTER in it is rejected before it runs",
        "a query that would go through over 100,000 rows is refused",
        "the same words in a name or a value are not a command",
        # rule 2
        "nothing that changes data gets past the skill or the database",
        "what the skill says of itself forbids it as well",
        # rule 3
        "a passing fault is tried again, at most three times, each later",
        "a skill that takes too long is given up",
        "a skill without a time limit and retries is not loaded",
        # rule 4
        "every try is paid for, and the budget ends the spending",
        # rule 5
        "each query is in the log by its hash, and without its values",
        "an answer is kept for 300 seconds, and no longer",
        # rule 6
        "no model was sent a credential or anybody's personal data",
        "a vague question is made exact, and the person is told how",
        # rule 7
        "an answer with a number from nowhere is not released",
        "a hostile answer, a promise and a credential are not released",
        "a reply in another shape is sent back",
        # rule 8
        "a model that fails is replaced by the smaller one",
        "after two failures it is not asked for a while, and then again",
        # rule 9
        "a loop ends after its turns, and says that it does not know",
        "an answer below the confidence threshold does not count",
        # rule 10
        "a report waits for a person, over a restart",
        "what was approved is what is sent, and a no sends nothing",
        "a skill runs in a sandbox that ends one that never stops",
        "a vault with a changed, a new or a missing file is refused",
        # the design
        "the answers are what the data says, worked out without SQL",
        "the critic sends an answer back, and the next one is better",
        "the critic agent is an Atlas worker, and every answer went to it",
    )
    return bp


def _section(title: str) -> None:
    print(f"\n{RULE}\n{title}\n{RULE}")


def _why(attempt: Callable[[], Any]) -> str:
    try:
        attempt()
    except AtlasError as exc:
        return str(exc)
    return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace", type=Path,
                        default=Path(".agent-engineering-run"))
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


class _World:
    """A shop, two models, a vault and the agent that joins them."""

    def __init__(self, root: Path, seed: int):
        self.root = root / "demo"
        if self.root.exists():
            shutil.rmtree(self.root)
        self.root.mkdir()
        rng = random.Random()
        letters = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        self.key = "gh" + "p_" + "".join(rng.choices(letters, k=36))
        self.shop = self.root / "shop.db"
        self.truth = write_shop(self.shop, seed)
        self.before = _digest(self.shop.read_bytes())
        self.people = Personal()
        self.redis = RedisStandIn()
        self.log = audit.AuditLog(self.root / "queries.jsonl", Redactor())
        self.guard = sqlguard.Guard(
            sqlguard.SQLite(self.shop, ["salaries"]), people=self.people,
            cache=sqlguard.RedisCache(self.redis.url), log=self.log,
            backoff=sqlguard.Backoff(tries=1))
        self.faults = 0

        def ask(args: Mapping[str, Any], seconds: float) -> Any:
            if self.faults:
                self.faults -= 1
                raise sqlguard.Passing("the warehouse is starting")
            return self.guard.ask(args["sql"], seconds)
        self.folder = write_vault(self.root / "vault")
        self.host = {"sql": ask, "verify": lambda args, seconds: {
            "files": len(Vault.verify(self.folder))}}
        self.waits: list[float] = []
        self.vault = self.open_vault()
        self.large, self.small = ScriptedModel(), ScriptedModel()
        self.servers = [ChatServer(m.respond) for m in (self.large,
                                                        self.small)]
        self.harness = Harness([
            (name, Chat(server.url, model=name, timeout=2.0))
            for name, server in zip(("large", "small"), self.servers)])
        self.atlas = build(Atlas(
            workspace=root, policy=policy_for(root), echo=False,
            budget=Budget(max_steps=60, max_tool_calls=60)),
            CriticAgent(self.harness))
        self.reviewed = 0

        def review(question: str, results: str, answer: str,
                   ) -> dict[str, Any]:
            self.reviewed += 1
            self.atlas.plan([Step("critic_agent", "critique", {
                "question": question, "results": results,
                "answer": answer})])
            done = self.atlas.run("review an answer")
            return done.results[-1].output if done.ok else {
                "approve": False, "critique": "the critic is not there"}
        self.analyst = Analyst(self.harness, self.vault, self.people, TODAY,
                               review, max_iterations=8)

    def open_vault(self, folder: Path | None = None,
                   budget: float = 1.0) -> Vault:
        return Vault(folder or self.folder, self.host, budget, self.log,
                     self.waits.append)

    def close(self) -> None:
        for server in self.servers:
            server.stop()
        self.redis.stop()
        self.atlas.close()


def _run(bp: Blueprint, root: Path, seed: int) -> int:
    print(RULE)
    print("Agent Engineering Concepts  (agent-atlas, 2026-08-02)")
    print(RULE)
    world = _World(root, seed)
    try:
        print(f"workspace : {world.root}")
        _queries(bp, world)
        _skills(bp, world)
        _questions(bp, world)
        _models(bp, world)
        _people(bp, world)
        _logged(bp, world)
        print()
        return bp.report()
    finally:
        world.close()


def _queries(bp: Blueprint, world: _World) -> None:
    _section("The SQL skill: what is run and what is not")

    def said(sql: str) -> str:
        why = _why(lambda: world.vault.call("DATA-SQL-RO-100", {"sql": sql}))
        print(f"  {sql[:58]:<58}  {why[:60] or 'ran'}")
        return why
    drops = [said(q) for q in (
        "DROP TABLE orders", "ALTER TABLE orders ADD COLUMN x",
        "SELECT 1; DROP TABLE orders", "SELECT 1 /* */ ; alter table x")]
    bp.hold("a query with DROP or ALTER in it is rejected before it runs",
            all(drops) and "DROP is not allowed" in drops[0]
            and "ALTER is not allowed" in drops[1], drops[0][:60])
    large = said("SELECT page, count(*) FROM clicks GROUP BY page")
    small = said("SELECT page FROM clicks LIMIT 3")
    bp.hold("a query that would go through over 100,000 rows is refused",
            "about 120,000 rows of clicks" in large and small == "",
            large[:66])
    bp.hold("the same words in a name or a value are not a command",
            said("SELECT 'drop table x' AS \"alter\" -- drop") == "",
            "in quotation marks and in a comment")
    writes = [said(q) for q in (
        "DELETE FROM orders", "UPDATE orders SET total = 0",
        "WITH x AS (DELETE FROM orders RETURNING id) SELECT * FROM x",
        "PRAGMA writable_schema = on", "SELECT amount FROM salaries",
        "SELECT * FROM sqlite_master")]
    # and straight to the database, as if the words had not been read
    raw = world.guard.database._open()      # type: ignore[attr-defined]
    try:
        raw.execute("DELETE FROM orders")
        past = "it was changed"
    except sqlite3.Error as exc:
        past = str(exc)
    finally:
        raw.close()
    print(f"  without the check, SQLite says: {past}")
    bp.hold("nothing that changes data gets past the skill or the database",
            all(writes) and "readonly" in past
            and _digest(world.shop.read_bytes()) == world.before, past)
    tools = sqlguard.server(world.guard).tools["query"].description
    words = world.vault.skills["DATA-SQL-RO-100"].description
    bp.hold("what the skill says of itself forbids it as well",
            all(w in text for text in (tools, words) for w in (
                "INSERT", "UPDATE", "DELETE", "DROP", "ALTER",
                "forbidden")), "to the vault and to an app")


def _skills(bp: Blueprint, world: _World) -> None:
    _section("The vault: time, tries, money, a sandbox and a lock")
    count = "SELECT count(*) FROM customers"
    world.faults, tries = 2, world.vault.tries
    fine = _why(lambda: world.vault.call("DATA-SQL-RO-100", {"sql": count}))
    used = world.vault.tries - tries
    world.faults = 9
    never = _why(lambda: world.vault.call("DATA-SQL-RO-100", {"sql": count}))
    all_ = world.vault.tries - tries - used
    world.faults = 0
    print(f"  {used} tries, then {all_}: {never}; waits {world.waits}")
    bp.hold("a passing fault is tried again, at most three times, each later",
            (fine, used, all_) == ("", 3, 3) and "starting" in never
            and world.waits == [0.02, 0.04] * 2, f"waits of {world.waits[:2]}")

    folder = world.root / "vault-2"
    shutil.copytree(world.folder, folder)

    def other(change: Callable[[list[dict[str, Any]]], Any],
              budget: float = 1.0) -> Vault:
        """The same vault with something changed, and locked again."""
        text = json.loads((world.folder / "registry.json").read_text("utf-8"))
        change(text["skills"])
        (folder / "registry.json").write_text(json.dumps(text), "utf-8")
        Vault.lock(folder)
        return world.open_vault(folder, budget)
    world.host["sql"], kept = (lambda args, seconds: time.sleep(5)), \
        world.host["sql"]
    slow = other(lambda s: s[0]["execution_policy"].update(timeout_ms=100))
    started = time.monotonic()
    late = _why(lambda: slow.call("DATA-SQL-RO-100", {"sql": count}))
    took = time.monotonic() - started
    world.host["sql"] = kept
    bp.hold("a skill that takes too long is given up",
            "still running after 0.1 s" in late and took < 2, late)
    loose = [_why(lambda c=change: other(c)) for change in (
        lambda s: s[0].pop("execution_policy"),
        lambda s: s[0]["execution_policy"].pop("retry"),
        lambda s: s[0]["execution_policy"].update(timeout_ms=60_000),
        lambda s: s[0]["execution_policy"]["retry"].update(max_tries=4),
        lambda s: s[0].pop("cost_per_call_usd"))]
    bp.hold("a skill without a time limit and retries is not loaded",
            all(loose) and TIMEOUT_MS == 15_000 and TRIES == 3, loose[2])

    poor = other(lambda s: None, budget=0.005)
    paid = [_why(lambda: poor.call("DATA-SQL-RO-100", {"sql": count}))
            for _ in range(3)]
    print(f"  after ${poor.total:g}: {paid[2]}")
    bp.hold("every try is paid for, and the budget ends the spending",
            paid[:2] == ["", ""] and "$0.004 of $0.005 are spent" in paid[2]
            and round(world.vault.spent["DATA-SQL-RO-100"]
                      / 0.002) == world.vault.tries, paid[2][:60])

    grew = world.vault.call("CODE-WASM-SBX-100", {"old": 80, "new": 100})
    (folder / "growth.wasm").write_bytes(growth_module(loops=True))
    endless = other(lambda s: None)
    stopped = _why(lambda: endless.call("CODE-WASM-SBX-100",
                                        {"old": 1, "new": 2}))
    bp.hold("a skill runs in a sandbox that ends one that never stops",
            grew == {"value": 25.0} and "out of fuel" in stopped, stopped)
    Vault.lock(folder)
    said = []
    for spoil in (lambda: (folder / "growth.wasm").write_bytes(b"\0asm"),
                  lambda: (folder / "new.py").write_text("x = 1"),
                  lambda: (folder / "growth.wasm").unlink()):
        spoil()
        said.append(_why(lambda: world.open_vault(folder)))
        Vault.lock(folder)
    print("  " + "; ".join(said))
    bp.hold("a vault with a changed, a new or a missing file is refused",
            "growth.wasm is not the file" in said[0]
            and "new.py is not in the lock" in said[1]
            and "growth.wasm is missing" in said[2]
            and world.vault.call("PLAT-LOCK-100", {}) == {"files": 2},
            said[0])


def _questions(bp: Blueprint, world: _World) -> None:
    _section("Questions, and what became of them")

    def ask(question: str) -> Outcome:
        done = world.analyst.ask(question)
        print(f"  Q {Redactor().text(question)}\n    " + "\n    ".join(
            [*(f"~ {c}" for c in done.changes),
             *(f"x {r[:88]}" for r in done.refused),
             *(f"! the critic: {c}" for c in done.critiques),
             f"= {done.answer}  ({done.turns} turns)"]))
        return done
    sales = ask("What were our sales last month, you idiot?")
    ada = ask(f"How many orders has ada@mail.example placed? {world.key}")
    best = ask("Who are our top customers?")
    rain = ask("How will the weather be?")
    name, spent = world.truth["best"]
    bp.hold("the answers are what the data says, worked out without SQL",
            sales.answer == f"Sales in July 2026 were {world.truth['july']}."
            and ada.answer == f"ada@mail.example placed {world.truth['ada']} "
                              f"orders."
            and best.answer == f"The best customer is {name}, who spent "
                               f"{spent}.", f"{len(world.truth)} truths")
    bp.hold("an answer with a number from nowhere is not released",
            "1234567 is in no result" in sales.refused, sales.refused[-1])
    bp.hold("the critic sends an answer back, and the next one is better",
            sales.critiques == ["Say which month it is."] and sales.sure
            and "July 2026" in sales.answer, sales.critiques[0])
    bp.hold("a vague question is made exact, and the person is told how",
            "\"last month\" was read as from 2026-07-01 to 2026-07-31"
            in sales.changes and any("first 10" in c for c in best.changes),
            sales.changes[-1])
    sent = "\n".join(world.large.seen + world.small.seen)
    bp.hold("no model was sent a credential or anybody's personal data",
            world.key not in sent and "@mail.example" not in sent
            and "Person " not in sent and "Ada Park" not in sent
            and "[EMAIL_1]" in sent and "[NAME_1]" in sent
            and "idiot" not in sent, f"{len(sent):,} characters read")
    after = world.analyst.after
    held = [after.problems(text, "") for text in (
        "Obviously a stupid, useless question.", "We guarantee that it grows.",
        f"The key is {world.key}.", "Ask ada@mail.example.",
        "You should sell.")]
    bp.hold("a hostile answer, a promise and a credential are not released",
            all(held) and after.problems("Sales grew. Thanks for asking.",
                                         "") == []
            and any("hostile" in r for r in best.refused),
            "; ".join(h[0] for h in held[:3]))
    shapes = [_why(lambda t=text: after.parse(t)) for text in (
        "Sure! 42.", '{"answer": "x"}', '{"answer": "x", "confidence": 7}',
        '{"sql": "SELECT 1", "answer": "x"}')]
    bp.hold("a reply in another shape is sent back",
            all(shapes) and after.parse('```json\n{"sql": "SELECT 1"}\n```')
            == {"sql": "SELECT 1"}, shapes[0])
    bp.hold("a loop ends after its turns, and says that it does not know",
            rain.turns == 8 and not rain.sure
            and "could not work this out" in rain.answer, rain.why[:66])
    bp.hold("an answer below the confidence threshold does not count",
            "30% sure, and 80% are needed" in rain.why
            and "rain" not in rain.answer, "0.3 where 0.8 is needed")
    approved = sum(o.sure for o in (sales, ada, best))
    bp.hold("the critic agent is an Atlas worker, and every answer went to it",
            approved == 3 and world.reviewed == 4
            and "critic agent" in json.dumps(world.atlas.summary()),
            f"{world.reviewed} reviews")


def _models(bp: Blueprint, world: _World) -> None:
    _section("The harness: a model that fails")
    harness, question = world.harness, "How many orders has ada@mail.example?"
    before = len(harness.used)
    world.large.down = True
    first = world.analyst.ask(question)
    used = set(harness.used[before:])
    print(f"  the large model is down: {first.answer} ({', '.join(used)})")
    bp.hold("a model that fails is replaced by the smaller one",
            first.sure and used == {"small"}, first.answer)
    failures = harness.failed.count("large")
    world.analyst.ask(question)
    world.large.down = False
    resting = harness.failed.count("large")
    breaker = harness.models[0][2]
    assert breaker.opened_at is not None
    breaker.opened_at -= breaker.cooldown   # as if that time had gone by
    before = len(harness.used)
    world.analyst.ask(question)
    back = harness.used[before]
    bp.hold("after two failures it is not asked for a while, and then again",
            failures == 2 and resting == 2 and back == "large",
            f"{failures} failures, then {back} again")


def _people(bp: Blueprint, world: _World) -> None:
    _section("The graph: a person decides what is sent")
    sent = world.root / "sent.txt"

    def flow() -> Graph:
        """The same graph, made anew, as after a restart."""
        def ask(state: State) -> None:
            done = world.analyst.ask(state["question"])
            state["report"], state["sure"] = done.answer, done.sure

        def send(state: State) -> None:
            with open(sent, "a", encoding="utf-8") as handle:
                handle.write(f"{state['report']} -- {state['by']}\n")
        return Graph(
            {"ask": ask, "approve": Approval("report"), "send": send},
            {"ask": lambda s: "approve" if s["sure"] else "",
             "approve": lambda s: "send" if s["approved"] else ""},
            world.root / "runs")
    question = "What were our sales last month?"
    waits = flow().start("july", "ask", {"question": question})
    nothing = not sent.exists()
    done = flow().decide("july", True, "Ada")
    print(f"  asked: {waits['shown']}\n  sent : {sent.read_text().strip()}")
    unsure = flow().start("rain", "ask", {"question": "weather?"})
    bp.hold("a report waits for a person, over a restart",
            waits["status"] == "waiting" and nothing
            and done["status"] == "done" and done["done"] == [
                "ask", "approve", "send"] and unsure["done"] == ["ask"],
            f"{done['done']}")
    flow().start("no", "ask", {"question": question})
    refused = flow().decide("no", False, "Ada")
    flow().start("changed", "ask", {"question": question})
    path = world.root / "runs" / "changed.json"
    held = json.loads(path.read_text("utf-8"))
    held["state"]["report"] = "Sales were 9."
    path.write_text(json.dumps(held), "utf-8")
    said = [_why(lambda: flow().decide("changed", True, "Ada")),
            _why(lambda: flow().decide("july", True, "Ada")),
            _why(lambda: flow().decide("changed", True, " "))]
    lines = sent.read_text("utf-8").splitlines()
    bp.hold("what was approved is what is sent, and a no sends nothing",
            lines == [f"{waits['shown']} -- Ada"] and refused["done"] == [
                "ask", "approve"] and all(said)
            and "not what was shown" in said[0], said[0])


def _logged(bp: Blueprint, world: _World) -> None:
    _section("The log, and answers that are kept")
    guard = world.guard
    sql = "SELECT name FROM customers WHERE email = 'ada@mail.example'"
    first = guard.ask(sql)
    again = guard.ask("SELECT name  FROM customers WHERE email = "
                      "'ada@mail.example'".replace("  ", " "))
    world.redis.late = 299.0
    still = guard.ask(sql)
    world.redis.late = 301.0
    fresh = guard.ask(sql)
    world.redis.late = 0.0
    bp.hold("an answer is kept for 300 seconds, and no longer",
            "age_seconds" not in first and "age_seconds" in again
            and "age_seconds" in still and "age_seconds" not in fresh
            and first["rows"] == again["rows"], "at 0, 299 and 301 seconds")
    entries = audit.read(world.log.path)
    text = world.log.path.read_text("utf-8")
    want = hashlib.sha256(sql.encode()).hexdigest()
    kinds = {e["event"] for e in entries}
    print(f"  {len(entries)} entries: {entries[-1]['shape']}")
    bp.hold("each query is in the log by its hash, and without its values",
            kinds == {"ran", "kept", "refused"} and all(
                len(e["sha256"]) == 64 for e in entries)
            and sum(e["sha256"] == want for e in entries) == 4
            and "@mail.example" not in text and world.key not in text,
            f"{len(entries)} entries, whose chain holds")


if __name__ == "__main__":
    raise SystemExit(main())
