"""Personal Memory Exocortex Protocol: memory as a state that something new can
surprise, and not as a list of what happened.

The page has two halves. The first is a person's own memory, cut into weeks and
folded into one state that lets go of five parts in a hundred each week. That
half is a program of its own, ``recollect``, for the chats that people have had
with ChatGPT, Claude and DeepSeek. The second is a swarm of five agents that
runs the same model on what feeds say of a property market. This module is the
swarm, on a market that is made up, with ``recollect``'s store and state in it.

What the page names and this module substitutes:

* ``feeds``, a made-up morning of listings, county records, traffic, news,
  forum threads and rates, for Zillow, Google Maps, Reddit and the others.
* The share of each word in a week, for embeddings.
* ``paths`` for the language model as a simulator: 10,000 ways a price could
  go, made of the changes it has shown.
* ``Broker``, which writes an offer down, for one who sends it.

Definitions that are this module's, not the page's:

* **An opportunity** is an area whose price has a chance to rise by two parts
  in a hundred within 13 weeks.
* **Confidence** is that chance after ``Calibration``: what earlier odds of
  that size were worth. Without thirty earlier ones nothing is sure.
* **The risk budget** is what may be lost over all that a week proposed and
  that was not turned down, if the worst twentieth of the paths comes about and
  the trend was only luck. Paths that believe in the trend say that nothing can
  be lost, which is how such things are bought.
* **Principles** are sentences of the owner's with a test each. What goes
  against one is proposed all the same, and says so first.
* **Reviewed once daily**: there is one review for each day. What nobody
  answered on its day is void on the next, and is not done.
* **Raw memory text** is what the feeds said and what the owner wrote down.

Not built:

* **A model that reads the memory for its owner's biases.** The state says what
  is new and what is gone. What that means is for its owner to say.
* **Feeds and orders that are real.** Nobody should buy a flat on this.

Run it:

    python -m atlas.systems.personal_memory_exocortex_protocol --blueprint
    python -m atlas.systems.personal_memory_exocortex_protocol
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
import shutil
import statistics
import time
from collections import Counter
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
from . import agentgate_audit as audit
from .exocortex_market import (AHEAD, GAIN, Calibration, Market, chance,
                               earlier_odds, feeds, paths)
from .recollect_files import Chat, Turn
from .recollect_state import State
from .recollect_store import DAY, KEPT, WEEK, Store, words_of

SEED = 35
#: What an opportunity has to exceed, as the page has it.
SURE = 0.85
RUNS, TOP = 10_000, 3
#: A share of the price that an offer lies below what is asked.
BELOW = 0.02
#: What is less certain than this goes no further than the ingestor.
USABLE = 0.5
#: The page's cadence: all five are done within sixteen minutes.
WITHIN = 16 * 60
NAMES = {"Ingestor": "ingestor", "State Encoder": "state encoder",
         "Anomaly agents": "anomaly agents",
         "Simulation agents": "simulation agents", "Executor": "executor"}


class Broker:
    """Writes down the offers that it is given, and sends nothing."""

    def __init__(self) -> None:
        self.offers: list[dict[str, Any]] = []

    def offer(self, action: Mapping[str, Any]) -> None:
        self.offers.append(dict(action))


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()
                          ).hexdigest()


class Exocortex:
    """The five agents and what they share."""

    def __init__(self, folder: Path, market: Market, owner: str,
                 earlier: Sequence[tuple[float, bool]], budget: float,
                 now: float, runs: int = RUNS, seed: int = SEED):
        self.market, self.owner, self.budget = market, owner, budget
        self.now, self.runs, self.seed = now, runs, seed
        self.calibration = Calibration(earlier)
        self.log = audit.AuditLog(folder / "log.jsonl", Redactor(),
                                  lambda: self.now)
        self.store = Store(folder / "memory.db", lambda: self.now)
        self.state = State()
        self.broker = Broker()
        self.principles: list[tuple[str, Callable[[Mapping[str, Any]],
                                                  bool]]] = []
        self.alerts: list[dict[str, Any]] = []
        self.reviewed: set[int] = set()
        self.auto = False
        self.events: list[dict[str, Any]] = []
        self.candidates: list[dict[str, Any]] = []
        self.tried: list[dict[str, Any]] = []
        self.atlas: Atlas | None = None

    @property
    def today(self) -> int:
        return int(self.now // DAY)

    def note(self, agent: str, what: str, **more: Any) -> None:
        self.log.add(agent=agent, what=what, **more)

    # -- the agents' work -------------------------------------------------

    def ingest(self, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        """Take in a morning's rows: once each, with a time, and with what is
        wrong with them. Nothing is interpreted here."""
        usual = {a: p[-1] for a, p in self.market.prices.items()}
        self.events, seen = [], set()
        doubled = 0
        for row in rows:
            text = " ".join(str(row.get("text") or "").split())
            same = (re.sub(r"\W+", " ", text).lower().strip(),
                    row.get("price"))
            if same in seen:
                doubled += 1
                continue
            seen.add(same)
            flags = []
            at = row.get("at")
            if not isinstance(at, (int, float)):
                flags.append("no time")
                at = self.now
            elif at > self.now + 60:
                flags.append("from the future")
            elif self.now - at > WEEK:
                flags.append("a week old or more")
            area = str(row.get("area") or "")
            if area and area not in usual:
                flags.append("an area that is not known")
            price = row.get("price")
            if price is not None and area in usual and not \
                    .5 < price / usual[area] < 2:
                flags.append("a price that cannot be")
            if row.get("feed") == "forum":
                flags.append("hearsay")
            worth = {"no time": .7, "from the future": .4,
                     "a week old or more": .4, "hearsay": .6,
                     "an area that is not known": .3,
                     "a price that cannot be": .1}
            confidence = 1.0
            for flag in flags:
                confidence *= worth[flag]
            self.events.append({
                "id": str(row.get("id")), "feed": row.get("feed"),
                "area": area, "at": float(at), "text": text, "price": price,
                "flags": flags, "confidence": round(confidence, 2)})
        for event in self.events:
            self.store.add(Chat("other", f"{self.today}/{event['id']}",
                                event["feed"], [Turn(True, event["text"],
                                                     event["at"])],
                                event["flags"], True))
        self.note("ingestor", "took in", events=len(self.events),
                  doubled=doubled, flagged=sum(
                      1 for e in self.events if e["flags"]))
        return {"events": len(self.events), "doubled": doubled}

    def encode(self) -> dict[str, Any]:
        """Fold the day into the state, and say of each event how much it
        surprised."""
        counts: Counter[str] = Counter()
        most = ("", 0.0)
        for event in self.events:
            words = Counter(w for w in words_of(event["text"])
                            if not w.isdigit())
            event["surprise"] = round(self.state.surprise(words), 3)
            if event["confidence"] < USABLE:
                continue
            for word, count in words.items():
                counts[word] += count * event["confidence"]
            most = max(most, (event["text"], event["surprise"]),
                       key=lambda m: m[1])
            self.note("state encoder", "surprise", event=event["id"],
                      surprise=event["surprise"])
        self.state.fold(int(self.now // WEEK), counts)
        return {"most": most[0], "surprise": most[1],
                "words": len(self.state.shares())}

    def scan(self) -> dict[str, Any]:
        """The anomaly agents: which listings are cheap for their area, and
        which of the owner's principles they go against."""
        self.candidates = []
        for event in self.events:
            if event["price"] is None or event["confidence"] < USABLE:
                continue
            usual = self.market.prices[event["area"]][-1]
            self.candidates.append({
                "listing": event["id"], "area": event["area"],
                "price": event["price"], "below": 1 - event["price"] / usual,
                "confidence_of_source": event["confidence"]})
        self.candidates.sort(key=lambda c: (-c["below"], c["listing"]))
        for one in self.candidates:
            one["against"] = [text for text, holds in self.principles
                              if not holds(one)]
        self.note("anomaly agents", "candidates",
                  count=len(self.candidates), against=sum(
                      1 for c in self.candidates if c["against"]))
        return {"candidates": len(self.candidates)}

    def simulate(self) -> dict[str, Any]:
        """Ten thousand ways for each of the best three areas."""
        rng = random.Random(f"{self.seed}/{self.today}")
        odds = {}
        for area, prices in self.market.prices.items():
            # a quick look at all, to find the three that are worth a long one
            odds[area] = chance(paths(prices, 200, rng))
        best = sorted(self.candidates, key=lambda c: (
            -odds[c["area"]], c["listing"]))[:TOP]
        self.tried = []
        for one in best:
            ends = paths(self.market.prices[one["area"]], self.runs, rng)
            raw = chance(ends)
            bad = paths(self.market.prices[one["area"]], self.runs, rng,
                        trend=False)[self.runs // 20]
            self.tried.append({
                **one, "raw": round(raw, 4), "confidence": round(
                    self.calibration.worth(raw) * one["confidence_of_source"], 4),
                "risk": round((1 - bad) * one["price"], 2),
                "middle": round(ends[len(ends) // 2] - 1, 4)})
        self.note("simulation agents", "tried", runs=self.runs,
                  areas=[t["area"] for t in self.tried])
        return {"tried": len(self.tried), "runs": self.runs}

    def at_risk(self) -> float:
        """What this week's proposals could cost, but for those turned
        down."""
        week = int(self.now // WEEK)
        return sum(a["risk"] for a in self.alerts
                   if a["at"] // WEEK == week and a["answer"] not in (
                       "no", "void"))

    def execute(self) -> dict[str, Any]:
        """The executor: what is sure enough, and may still be risked, is
        proposed with the offer filled in. It does nothing itself."""
        made, passed = [], []
        for one in sorted(self.tried, key=lambda t: -t["confidence"]):
            if one["confidence"] <= SURE:
                passed.append((one["area"], "not sure enough"))
                continue
            if self.at_risk() + one["risk"] > self.budget:
                passed.append((one["area"], "over the risk budget"))
                continue
            action = {"do": "offer", "listing": one["listing"],
                      "area": one["area"],
                      "price": round(one["price"] * (1 - BELOW), -2)}
            alert = {
                "id": digest([self.today, action])[:12], "day": self.today,
                "at": self.now, "priority": len(made) + 1, "action": action,
                "confidence": one["confidence"], "risk": one["risk"],
                "against": one["against"], "answer": "",
                "words": self._words(one, action)}
            if any(a["id"] == alert["id"] for a in self.alerts):
                continue
            self.alerts.append(alert)
            made.append(alert)
        for area, why in passed:
            self.note("executor", "not proposed", area=area, why=why)
        for alert in made:
            self.note("executor", "proposed", alert=alert["id"],
                      confidence=alert["confidence"], risk=alert["risk"])
        return {"alerts": [a["id"] for a in made],
                "passed": [list(p) for p in passed]}

    @staticmethod
    def _words(one: Mapping[str, Any], action: Mapping[str, Any]) -> str:
        against = "".join(f"Against your principle: {p} "
                          for p in one["against"])
        return (f"{against}{one['area']}: offer {action['price']:,.0f} for "
                f"{one['listing']}. The chance to gain {GAIN:.0%} in 13 weeks "
                f"is {one['confidence']:.0%}, and {one['risk']:,.0f} could be "
                f"lost.")

    def act(self, alert: str) -> dict[str, Any]:
        """Do what an alert proposes. Atlas asks before this runs, and
        ``approved`` answers."""
        one = self._alert(alert)
        self.note("executor", "acts", alert=alert, by=one["answer"])
        self.broker.offer(one["action"])
        one["done"] = True
        return dict(one["action"])

    # -- the owner --------------------------------------------------------

    def _alert(self, ident: str) -> dict[str, Any]:
        found = next((a for a in self.alerts if a["id"] == ident), None)
        if found is None:
            raise Refusal(f"there is no alert {ident}")
        return found

    def approved(self, action: str, risk: Any, args: Mapping[str, Any],
                 ) -> bool:
        one = self._alert(str(args.get("alert")))
        return one["answer"] in ("yes", "auto") and not one.get("done") \
            and one["day"] == self.today

    def review(self, who: str, answers: Mapping[str, str],
               ) -> list[dict[str, Any]]:
        """The one look of the day. What it says yes to is done."""
        if who != self.owner:
            raise Refusal(f"{who} is not {self.owner}")
        if self.today in self.reviewed:
            raise Refusal("today's review has been made")
        waiting = {a["id"]: a for a in self.alerts
                   if a["day"] == self.today and not a["answer"]}
        if unknown := set(answers) - set(waiting):
            raise Refusal(f"{', '.join(sorted(unknown))}: that is not what "
                          f"waits today")
        if wrong := set(answers.values()) - {"yes", "no"}:
            raise Refusal(f"{', '.join(sorted(wrong))} is not an answer")
        self.reviewed.add(self.today)
        for ident, alert in waiting.items():
            alert["answer"] = answers.get(ident, "no")
        self.note("owner", "reviewed", answers=dict(answers))
        return [self._run(Step("executor", "act", {"alert": i}))[0]
                for i, a in waiting.items() if a["answer"] == "yes"]

    def switch(self, who: str, auto: bool) -> None:
        """Only the owner can have it act by itself, and it is off until
        then."""
        if who != self.owner:
            raise Refusal(f"{who} is not {self.owner}")
        self.auto = auto
        self.note("owner", "auto-execute", on=auto)

    # -- a day ------------------------------------------------------------

    def _run(self, *steps: Step) -> list[Any]:
        assert self.atlas is not None
        self.atlas.plan(list(steps))
        done = self.atlas.run("a round")
        if not done.ok:
            raise AtlasError("; ".join(
                str(r.error) for r in done.results if r.error)
                or "the round did not end")
        return [r.output for r in done.results]

    def round(self, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """From the feeds to the alerts, one agent after another."""
        for alert in self.alerts:
            if not alert["answer"] and alert["day"] < self.today:
                alert["answer"] = "void"
                self.note("executor", "void", alert=alert["id"])
        self.store.sweep()
        out = self._run(Step("ingestor", "ingest", {"rows": list(rows)}),
                        Step("state_encoder", "encode", {}),
                        Step("anomaly_agents", "scan", {}),
                        Step("simulation_agents", "simulate", {}),
                        Step("executor", "execute", {}))
        new = [self._alert(i) for i in out[-1]["alerts"]]
        if self.auto:
            for alert in new:
                if not alert["against"]:
                    alert["answer"] = "auto"
                    self._run(Step("executor", "act", {"alert": alert["id"]}))
        return new

    def close(self) -> None:
        self.store.close()


def policy_for(root: Path) -> Policy:
    return Policy(risk_ceiling=Risk.HIGH, approval_at=Risk.HIGH,
                  workspace=root)


def build(atlas: Atlas, exo: Exocortex) -> Atlas:
    """The five agents. One of their tools does something, and it does not
    run without the owner's yes."""
    for name, work, who, risk in (
            ("ingest", exo.ingest, "ingestor", Risk.LOW),
            ("encode", exo.encode, "state_encoder", Risk.LOW),
            ("scan", exo.scan, "anomaly_agents", Risk.LOW),
            ("simulate", exo.simulate, "simulation_agents", Risk.LOW),
            ("execute", exo.execute, "executor", Risk.LOW),
            ("act", exo.act, "executor", Risk.HIGH)):
        atlas.tool(name, work, risk=risk, capabilities=who,
                   needs_approval=risk is Risk.HIGH)
    for who in NAMES.values():
        atlas.worker(who, capability=who.replace(" ", "_"), max_retries=0)
    exo.atlas = atlas
    return atlas


def blueprint() -> Blueprint:
    bp = Blueprint("Personal Memory Exocortex outcomes", width=66)
    bp.declare(
        # rule 1
        "nothing is proposed that is not more than 85% sure",
        "85% sure is right at least 85 times in 100, in other markets",
        # rule 2
        "what would go over the week's risk budget is not proposed",
        # rule 3
        "nothing is done before the owner's one review of the day",
        "what nobody answered on its day is void",
        "it acts by itself only once the owner has switched that on",
        # rule 4
        "an alert says what to do, how sure it is and what it could cost",
        # rule 5
        "after 90 days the raw text is gone, but for what is #permanent",
        # rule 6
        "what the feeds got wrong is flagged, and goes no further",
        "the same thing from two feeds is taken in once",
        # the design
        "the state is a distribution, and a week takes a twentieth from it",
        "what is new surprises, and what is known does not",
        "what goes against a principle says so first",
        "ten thousand ways are tried for each of three, in time",
        "the page's five agents are the five that run",
    )
    return bp


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

def _section(title: str) -> None:
    print(f"\n{title}\n{'-' * len(title)}")


def _why(attempt: Callable[[], Any]) -> str:
    try:
        attempt()
    except AtlasError as exc:
        return str(exc)
    return ""


OWNER = "Ada"
MONDAY = 20_430 * DAY + 7 * 3600.0          # 8 December 2025, at seven
BUDGET = 100_000.0


class _World:
    def __init__(self, root: Path, seed: int):
        self.root = root / "demo"
        if self.root.exists():
            shutil.rmtree(self.root)
        self.root.mkdir()
        self.seed = seed
        self.earlier = earlier_odds(1000 * seed, 500)
        odds = {n: self._odds(Market(n))
                for n in range(seed * 1009, seed * 1009 + 200)}
        self.busy = max(odds, key=lambda n: odds[n][1])
        self.dull = min(odds, key=lambda n: odds[n][0])
        self.made: list[Exocortex] = []
        self.atlases: list[Atlas] = []

    @staticmethod
    def _odds(market: Market) -> list[float]:
        """How many deviations each price is from not gaining enough."""
        found = []
        for row in market.prices.values():
            steps = [math.log(b / a) for a, b in zip(row, row[1:])]
            found.append((statistics.fmean(steps) * AHEAD - math.log(1 + GAIN))
                         / (statistics.pstdev(steps) * AHEAD ** .5))
        return sorted(found, reverse=True)

    def new(self, name: str, budget: float = BUDGET, sure: bool = True,
            now: float = MONDAY) -> Exocortex:
        """One in whose market two things are as sure as they get, or none
        is."""
        market = Market(self.busy if sure else self.dull)
        folder = self.root / name
        exo = Exocortex(folder, market, OWNER, self.earlier, budget, now,
                        seed=self.seed)
        work = self.root / f"{name}-atlas"
        work.mkdir()
        atlas = Atlas(workspace=work, policy=policy_for(work), echo=False,
                      approver=exo.approved,
                      budget=Budget(max_steps=2000, max_tool_calls=2000,
                                    max_seconds=600))
        build(atlas, exo)
        self.made.append(exo)
        self.atlases.append(atlas)
        return exo

    def close(self) -> None:
        for exo in self.made:
            exo.close()
        for atlas in self.atlases:
            atlas.close()


def morning(exo: Exocortex, seed: int = 0) -> list[dict[str, Any]]:
    return exo.round(feeds(exo.market, exo.now, seed))


def _run(bp: Blueprint, root: Path, seed: int) -> int:
    print(RULE)
    print("Personal Memory Exocortex Protocol  (agent-atlas, 2026-06-01)")
    print(RULE)
    world = _World(root, seed)
    try:
        print(f"workspace : {world.root}")
        exo = _first_morning(bp, world)
        _decided(bp, world, exo)
        _by_itself(bp, world)
        _sure(bp, world)
        _memory(bp, world)
        print()
        return bp.report()
    finally:
        world.close()


def _first_morning(bp: Blueprint, world: _World) -> Exocortex:
    _section("A morning: from the feeds to the alerts")
    exo = world.new("ada")
    exo.principles = [("nothing at the harbour, it floods.",
                       lambda c: c["area"] != "Harbour")]
    rows = feeds(exo.market, exo.now, world.seed)
    before = time.monotonic()
    alerts = exo.round(rows)
    took = time.monotonic() - before
    if len(alerts) < 2:
        raise AtlasError("in this market too little is sure to show what "
                         "happens then: try another --seed")
    flagged = {e["id"]: (e["flags"], e["confidence"]) for e in exo.events
               if e["flags"]}
    for ident, (flags, confidence) in sorted(flagged.items()):
        print(f"  {ident}: {', '.join(flags)}; {confidence:.0%} sure")
    poor = {i for i, (_, c) in flagged.items() if c < USABLE}
    used = {c["listing"] for c in exo.candidates}
    bp.hold("what the feeds got wrong is flagged, and goes no further",
            {"X1", "X2", "X3", "X4"} <= set(flagged)
            and {"X1", "X2", "X4"} <= poor and not poor & used
            and "atlantis" not in exo.state.shares(),
            f"{len(flagged)} of {len(exo.events)} flagged")
    twins = [r["id"] for r in rows if r["id"].startswith("C")]
    texts = [re.sub(r"\W+", " ", e["text"]).lower() for e in exo.events]
    bp.hold("the same thing from two feeds is taken in once",
            len(twins) == 3 and len(exo.events) == len(rows) - 3
            and len(set(texts)) == len(texts), f"{len(rows)} rows, "
                                               f"{len(exo.events)} events")
    for alert in alerts:
        print(f"  {alert['priority']}. {alert['words']}")
    whole = all(
        {"do", "listing", "area", "price"} <= set(a["action"])
        and f"{a['confidence']:.0%}" in a["words"]
        and f"{a['risk']:,.0f}" in a["words"] and a["action"]["listing"]
        in a["words"] for a in alerts)
    order = [a["confidence"] for a in alerts]
    bp.hold("an alert says what to do, how sure it is and what it could cost",
            len(alerts) >= 1 and whole and order == sorted(
                order, reverse=True) and not exo.broker.offers,
            f"{len(alerts)} alerts, and nothing sent")
    bp.hold("ten thousand ways are tried for each of three, in time",
            len(exo.tried) == TOP and exo.runs == 10_000 and took < WITHIN
            and all(t["risk"] > 0 for t in exo.tried),
            f"{TOP * exo.runs:,} and more in {took:.2f} s")
    exo.principles = [("only what costs less than one.",
                       lambda c: c["price"] < 1)]
    exo.alerts = []
    exo.scan()
    exo.simulate()
    exo.execute()
    says = [a["words"] for a in exo.alerts]
    bp.hold("what goes against a principle says so first",
            bool(says) and all(s.startswith("Against your principle: only "
                                            "what costs") for s in says),
            says[0][:52] if says else "")
    exo.alerts = alerts
    return exo


def _decided(bp: Blueprint, world: _World, exo: Exocortex) -> None:
    _section("The owner's one look a day")
    first = exo.alerts[0]
    alone = _why(lambda: exo._run(Step("executor", "act",
                                       {"alert": first["id"]})))
    stranger = _why(lambda: exo.review("Zed", {first["id"]: "yes"}))
    before = len(exo.broker.offers)
    done = exo.review(OWNER, {first["id"]: "yes"})
    twice = _why(lambda: exo.review(OWNER, {}))
    again = _why(lambda: exo._run(Step("executor", "act",
                                       {"alert": first["id"]})))
    print(f"  the executor alone: {alone[:60]}\n  Zed: {stranger}; a second "
          f"look: {twice}")
    bp.hold("nothing is done before the owner's one review of the day",
            alone != "" and "is not Ada" in stranger and before == 0
            and done == [first["action"]] == exo.broker.offers
            and "has been made" in twice and again != "",
            f"{len(exo.broker.offers)} offer")
    other = world.new("late")
    waits = morning(other)
    other.now += DAY
    morning(other)
    late = _why(lambda: other.review(OWNER, {waits[0]["id"]: "yes"}))
    print(f"  a day later: {late}")
    bp.hold("what nobody answered on its day is void",
            waits[0]["answer"] == "void" and "not what waits today" in late
            and not other.broker.offers, late)

    poor = world.new("poor", budget=1.0)
    none = morning(poor)
    why = {w for _, w in poor.execute()["passed"]}
    some = world.new("some")
    morning(some)
    one = max(a["risk"] for a in some.alerts)
    tight = world.new("tight", budget=one + 1)
    morning(tight)
    risked = tight.at_risk()
    print(f"  with a budget of 1: {len(none)} alerts, "
          f"{', '.join(sorted(why))}; with {one + 1:,.0f}: "
          f"{len(tight.alerts)}, which risk {risked:,.0f}")
    bp.hold("what would go over the week's risk budget is not proposed",
            none == [] and "over the risk budget" in why
            and 0 < risked <= one + 1 and len(tight.alerts)
            < len(some.alerts), f"{len(some.alerts)} without, "
                                f"{len(tight.alerts)} with it")


def _by_itself(bp: Blueprint, world: _World) -> None:
    _section("By itself")
    exo = world.new("auto")
    off = (morning(exo), list(exo.broker.offers))
    other = _why(lambda: exo.switch("Zed", True))
    exo.switch(OWNER, True)
    exo.now += WEEK
    on = morning(exo)
    acted = len(exo.broker.offers)
    exo.principles = [("nothing at all this month.", lambda c: False)]
    exo.now += WEEK
    against = morning(exo)
    print(f"  off: {len(off[0])} alerts and {len(off[1])} offers; on: "
          f"{len(on)} and {acted}; against a principle: "
          f"{len(against)} and {len(exo.broker.offers) - acted}")
    bp.hold("it acts by itself only once the owner has switched that on",
            bool(off[0]) and not off[1] and "is not Ada" in other
            and acted == len(on) > 0 and bool(against)
            and len(exo.broker.offers) == acted, f"{acted} offers")


def _sure(bp: Blueprint, world: _World) -> None:
    _section("How much 85% is worth")
    worth = Calibration(world.earlier).worth
    later = earlier_odds(1000 * world.seed + 500, 400)
    raw = [(o, c) for o, c in later if o > SURE]
    mine = [(worth(o), c) for o, c in later if worth(o) > SURE]
    share = sum(c for _, c in mine) / max(1, len(mine))
    said = sum(o for o, _ in raw) / max(1, len(raw))
    was = sum(c for _, c in raw) / max(1, len(raw))
    print(f"  the paths alone said {said:.0%} on average and were right in "
          f"{was:.0%} of {len(raw)}\n  after calibration, more than 85% was "
          f"right in {share:.0%} of {len(mine)}")
    bp.hold("85% sure is right at least 85 times in 100, in other markets",
            len(mine) >= 40 and share >= SURE and said - was > .04,
            f"{share:.0%} of {len(mine)}")
    dull = world.new("dull", sure=False)
    nothing = morning(dull)
    edge = world.new("edge")
    morning(edge)
    edge.alerts = []
    edge.tried = [{**edge.tried[0], "confidence": c, "listing": f"E{n}"}
                  for n, c in enumerate((SURE, SURE + .0001, .5))]
    edge.execute()
    print(f"  a dull market: {len(nothing)} alerts; at just 85%: "
          f"{len([a for a in edge.alerts if a['confidence'] <= SURE])}")
    bp.hold("nothing is proposed that is not more than 85% sure",
            nothing == [] and [a["confidence"] for a in edge.alerts]
            == [SURE + .0001] and all(
                a["confidence"] > SURE for e in world.made for a in e.alerts),
            f"{sum(len(e.alerts) for e in world.made)} alerts in all")


def _memory(bp: Blueprint, world: _World) -> None:
    _section("The memory")
    exo = world.new("memory")
    morning(exo)
    exo.store.note("Bought the flat in Millbrook from Mrs Lindqvist "
                   "#permanent")
    known = Counter(words_of(exo.events[0]["text"]))
    strange = Counter(words_of("Volcanic eruption beneath the opera house"))
    low, high = exo.state.surprise(known), exo.state.surprise(strange)
    logged = [e for e in audit.read(exo.log.path) if e["what"] == "surprise"]
    print(f"  known: {low:.2f}, new: {high:.2f}; {len(logged)} events with a "
          f"score")
    bp.hold("what is new surprises, and what is known does not",
            high > .99 and low < .9 and len(logged) == len(
                [e for e in exo.events if e["confidence"] >= USABLE]),
            f"{low:.2f} and {high:.2f}")
    state = State()
    state.fold(0, {"old": 1})
    state.fold(10, {"new": 1})
    shares = state.shares()
    whole = sum(exo.state.shares().values())
    print(f"  ten weeks on, what is old has {shares['old']:.1%} and what is "
          f"new {shares['new']:.1%}")
    bp.hold("the state is a distribution, and a week takes a twentieth from "
            "it", abs(whole - 1) < 1e-9 and abs(
                shares["old"] / shares["new"] - .95 ** 10) < 1e-9,
            f"{len(exo.state.shares())} words")

    begin, texts = exo.now, [e["text"] for e in exo.events]
    exo.now = begin + KEPT - 60
    early = exo.store.sweep()
    exo.now = begin + KEPT
    ended = exo.store.sweep()
    raw = b"".join(p.read_bytes() for p in (world.root / "memory").iterdir())
    left = [t for t in texts if t.encode() in raw]
    kept = exo.store.find("Lindqvist")
    slices = exo.store.weeks()
    print(f"  after 90 days: {ended} texts gone, {len(left)} left in the "
          f"file; #permanent: {kept[0].turns[0][3][:40] if kept else '-'}")
    bp.hold("after 90 days the raw text is gone, but for what is #permanent",
            early == 0 and ended == len(texts) and not left
            and b"Lindqvist" in raw and len(kept) == 1
            and any("ferry" in w for w in slices.values()),
            f"{ended} of {ended + 1}")
    page = {a.name for a in catalog.get(
        "personal-memory-exocortex-protocol").agents}
    working = json.dumps(exo.atlas.summary()) if exo.atlas else ""
    bp.hold("the page's five agents are the five that run",
            page == set(NAMES) and all(n in working for n in NAMES.values())
            and {"ingestor", "state encoder", "anomaly agents",
                 "simulation agents", "executor"} <= {
                     e["agent"] for e in audit.read(exo.log.path)},
            ", ".join(NAMES.values()))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace", type=Path,
                        default=Path(".exocortex-run"))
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
