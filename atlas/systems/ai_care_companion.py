"""AI Care Companion: somebody lives alone and wants to go on doing so, and
their family wants to know when something is wrong.

The part that notices when a home is quiet for too long is a program of its
own, ``wellcheck``, which works with the sensors that a home has. This module
is the companion around it: it asks and listens, reminds of medicine, sees a
fall in what a radar hears, calls the family until somebody answers, and
gives them three lines a day. All that decides anything runs at home.

What the page names and this module substitutes:

* ``Outbox`` and calls in one program for MQTT, NATS and Kafka: what the
  cloud cannot take waits at home, sealed, and goes out once and in order.
* Sealed files for TimescaleDB, Qdrant and the object storage.
* Atlas's own runtime for LangGraph and the LLM Gateway. No language model is
  asked: everything the companion says is written here or in the approved list
  of medicines.
* ``Ear`` for speech to text: it knows the few words that the person taught
  it, in their voice and language.
* ``echo``, the arithmetic of a radar and a body of five points, for a radar;
  ``spoken`` for a voice; ``Phones`` for SMS, push and voice calls.
* A made-up home, person, family and list of medicines.

Definitions that are this module's, not the page's:

* **Risk** is quiet for longer than usual at that time of day, or a height
  above the floor that drops within a second and stays low.
* **Acknowledged** means that a named person said so, by a button that only
  they were sent. Until then the next one is called, and after the last the
  first again.
* **Non-negotiable**: there is no setting without somebody to call, and no
  setting that ends the calls. The person who lives there can end the watch.
* **Consent** is given by that person, for one thing at a time and to one
  named relative at a time. Taking it back destroys the key of what was kept.

Not built:

* **A conversation.** It understands three words. A companion that talks
  needs a speech and a language model, and what those say to somebody who is
  ill has to be answered for by more than a program.
* **A wearable, a wake word, and local models** (ONNX, llama.cpp).
* **A trial with people.** The radar and the voice in the run are made up.

Run it:

    python -m atlas.systems.ai_care_companion --blueprint
    python -m atlas.systems.ai_care_companion
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .. import catalog
from ..blueprint import Blueprint
from ..budget import Budget
from ..console import RULE, use_utf8_stdout
from ..errors import AtlasError, Refusal
from ..model import Risk, Step
from ..policy import Policy
from ..runtime import Atlas
from ..seal import Safe
from . import agentgate_audit as audit
from . import care_radar as radar
from .care_records import (KEEP, Cloud, ConsentCache, Medicines, NoCloud,
                           Outbox, Records, SealedBook, scope)
from .care_voice import Ear, spoken
from .wellcheck_rhythm import DAY, HOUR, MINUTE, Clock, Sign
from .wellcheck_show import made_up
from .wellcheck_watch import ANSWER, PERSON, Household, Watch, long

SEED = 34
NOT_A_DOCTOR = "I am not a doctor."
#: How often a question is asked again when the answer is not clear.
TRIES = 2
AGENTS = ("companion agent", "risk agent", "medication agent",
          "caregiver summary agent", "escalation agent")


class Phones:
    """Stands in for SMS, push and voice calls: who has a phone, and whether
    it takes anything."""

    def __init__(self) -> None:
        self.off: set[str] = set()
        self.got: list[tuple[str, str, str, Sequence[tuple[str, str]]]] = []

    def __call__(self, who: str, title: str, text: str,
                 buttons: Sequence[tuple[str, str]]) -> None:
        if who in self.off:
            raise AtlasError(f"{who}'s phone is off")
        self.got.append((who, title, text, buttons))

    def to(self, who: str) -> list[str]:
        return [t for w, t, _, _ in self.got if w == who]


class Listener:
    """Hears one answer, and lets the sound go."""

    def __init__(self, ear: Ear, records: Records):
        self.ear, self.records = ear, records
        self.held: bytearray | None = None

    def heard(self, sound: bytearray, now: float, clip: str = "") -> str:
        """The word in it. The sound is overwritten where it lies, unless
        the person agreed to keep just this clip."""
        try:
            self.records.cache.need("voice", now)
            word = self.ear.word(sound)
            if clip:
                self.records.keep(f"clip:{clip}", "clip", bytes(sound), now)
            return word
        finally:
            sound[:] = bytes(len(sound))
            self.held = sound


class Companion:
    """The hub in the home."""

    def __init__(self, folder: Path, resident: str, family: Mapping[str, str],
                 sensors: Mapping[str, str], doors: Sequence[str],
                 medicines: Medicines, ear: Ear, phones: Phones,
                 cloud: Cloud, clock: Clock):
        self.now = 0.0
        self.resident, self.family = resident, dict(family)
        self.phones, self.cloud, self.clock = phones, cloud, clock
        self.medicines = medicines
        safe = Safe.at(folder / "hub.key")
        self.cache = ConsentCache(folder / "consents", safe)
        self.records = Records(folder / "records", safe, self.cache)
        self.outbox = Outbox(folder / "outbox", safe, cloud)
        self.listener = Listener(ear, self.records)
        self.watch = Watch(
            SealedBook(folder / "watch", lambda: self.records.key("watch")),
            Household(resident, dict(sensors), self.family, list(doors)),
            phones, clock)
        self.features: list[radar.Feature] = []
        self.answers: list[bytearray] = []      # what the microphone gives
        self.taken: dict[str, str] = {}
        self.yes: set[tuple[str, int]] = set()  # refills that were approved
        self.atlas: Atlas | None = None

    # -- consent ----------------------------------------------------------

    def agree(self, who: str, consent: str) -> None:
        self.cloud.consent.give(who, consent, self.now)
        self.cache.fresh(self.cloud.consents(), self.now)
        if consent == "watch":
            self.watch.agree(self.now, who, ["watch"])

    def take_back(self, who: str, consent: str) -> int:
        """It holds at once, at home, and the cloud hears of it when it can.
        What was kept under it can never be read again."""
        scope(consent)
        if who != self.resident:
            self.cloud.consent.take_back(who, consent)
        self.cache.drop(consent)
        if consent == "watch":
            self.watch.withdraw(self.now, who, ["watch"])
            self.watch.forget()
        gone = self.records.destroy(consent)
        if consent == "radar":
            self.features = []
        try:
            self.cloud.consent.take_back(who, consent)
        except NoCloud:
            self.outbox.send("consent taken back", {"consent": consent})
        return gone

    def meet_cloud(self) -> bool:
        """Send what waited, and hear what is agreed to now."""
        if self.outbox.flush():
            return False
        try:
            there = self.cloud.consents()
            for consent in there:
                if consent not in self.cache.given and self.cache.at:
                    # it was taken back here while the cloud was away
                    self.cloud.consent.take_back(self.resident, consent)
            self.cache.fresh(self.cloud.consents(), self.now)
        except NoCloud:
            return False
        return True

    # -- the agents' work -------------------------------------------------

    def check_in(self, why: str) -> dict[str, Any]:
        """The companion agent: ask, and listen for yes, no or help."""
        said: list[str] = []
        for _ in range(TRIES):
            if not self.answers or _why(lambda: self.cache.need(
                    "voice", self.now)):
                break               # nobody answers, or nobody may listen
            word = self.listener.heard(self.answers.pop(0), self.now)
            said.append(word or "not sure")
            if word:
                break
        answer = said[-1] if said else "nothing"
        self.outbox.send("check-in", {"why": why, "answer": answer})
        return {"said": said, "answer": answer,
                "well": answer == "yes"}

    def measure(self, frames: Sequence[tuple[float, bytes]]) -> dict[str, Any]:
        """The risk agent: heights from what the radar hears. The waveforms
        stay for three days, so that somebody can look into a false alarm."""
        self.cache.need("radar", self.now)
        found = [radar.feature(at, data) for at, data in frames]
        self.records.keep("radar", "waveform", b"".join(
            data for _, data in frames), self.now)
        self.records.keep("radar", "feature", json.dumps(found).encode(),
                          self.now)
        self.features = found
        return {"frames": len(found), "fell": radar.fell(found),
                "height": round(found[-1].height, 2)}

    def look(self) -> dict[str, Any]:
        """The risk agent: is it quiet for too long?"""
        self.watch.tick(self.now)
        alarm = self.watch.alarm
        return {"alarm": alarm.kind if alarm else "",
                "asked": alarm.asked if alarm else 0.0}

    def escalate(self, kind: str) -> dict[str, Any]:
        """The escalation agent: call the family now."""
        alarm = self.watch.alarm
        if kind == "fall":
            self.watch.fell(self.now, "the radar")
        elif alarm and not alarm.called:
            self.watch._call()
        alarm = self.watch.alarm
        called = [who for who, _ in alarm.called] if alarm else []
        self.outbox.send("escalation", {"kind": kind, "called": called})
        return {"called": called}

    def remind(self, medicine: str) -> dict[str, Any]:
        """The medication agent: say it is time, and hear whether it was
        taken."""
        facts = self.medicines.known.get(medicine)
        if facts is None:
            raise Refusal(f"{medicine} is not in the approved list")
        words = f"It is time for {medicine}: {facts['dose']}. {facts['how']}"
        answer = self.check_in(f"{medicine} taken?")["answer"]
        self.taken[medicine] = answer
        return {"words": words, "taken": answer == "yes"}

    def advise(self, question: str) -> dict[str, Any]:
        """The medication agent: the approved words, or none."""
        name, words = self.medicines.look_up(question)
        if not words:
            return {"words": f"{NOT_A_DOCTOR} That is not in the approved "
                             f"list. Please ask your pharmacist.",
                    "from": "", "tell": self.offer(question)}
        return {"words": f"{NOT_A_DOCTOR} The approved list says about "
                         f"{name}: {words}", "from": name,
                "tell": self.offer(question)}

    def offer(self, question: str) -> str:
        """Offer to tell the family, and do it only after a yes."""
        if not self.answers or self.listener.heard(
                self.answers.pop(0), self.now) != "yes":
            return ""
        first = next(iter(self.family))
        self.phones(first, f"{self.resident} has a question about medicine",
                    question, ())
        return first

    def refill(self, medicine: str, boxes: int) -> dict[str, Any]:
        """The medication agent: order more. Atlas asks a person before this
        runs, and ``approved`` gives their answer."""
        self.yes.discard((medicine, boxes))         # a yes is for one order
        self.cloud.order(medicine, boxes, next(iter(self.family)))
        return {"ordered": boxes}

    def approve(self, who: str, medicine: str, boxes: int) -> None:
        if who not in self.family:
            raise Refusal(f"{who} may not approve an order")
        self.yes.add((medicine, boxes))

    def approved(self, action: str, risk: Any, args: Mapping[str, Any],
                 ) -> bool:
        return (args.get("medicine"), args.get("boxes")) in self.yes

    def summarise(self, who: str) -> dict[str, Any]:
        """The caregiver summary agent: three lines, for one person."""
        self.cache.need(f"summary:{who}", self.now)
        day = self.clock.local(self.now).date()
        today = [s for s in self.watch.signs
                 if self.clock.local(s.at).date() == day
                 and self.clock.local(s.at).hour >= 5]
        first = f"{self.clock.local(today[0].at):%H:%M}" if today else ""
        taken = sum(a == "yes" for a in self.taken.values())
        calls = [e for e in audit.read(self.watch.log.path)
                 if e["what"] in ("a fall", "quiet for too long")
                 and self.clock.local(datetime.fromisoformat(
                     e["at"]).timestamp()).date() == day]
        lines = [f"Up and about since {first}." if first else
                 "Nothing has moved yet today.",
                 f"Medicine: {taken} of {len(self.medicines.known)} "
                 f"confirmed.",
                 "No call was needed." if not calls else
                 f"The family was called {len(calls)} time"
                 f"{'s' if len(calls) > 1 else ''}."]
        name = f"summary-{who}-{day}"
        sealed = self.records.key(f"summary:{who}").seal(
            "\n".join(lines).encode(), name)
        self.cloud.put(name, sealed)
        return {"name": name, "lines": len(lines)}

    def dashboard(self, who: str, name: str) -> list[str]:
        """What a relative's own phone shows: it has the key to their lines
        and to nobody else's."""
        self.cache.need(f"summary:{who}", self.now)
        return self.records.key(f"summary:{who}").open(
            self.cloud.get(name, who), name).decode().splitlines()

    # -- a round ----------------------------------------------------------

    def run(self, *steps: Step) -> list[Any]:
        assert self.atlas is not None
        self.atlas.plan(list(steps))
        done = self.atlas.run("a round")
        if not done.ok:
            raise AtlasError("; ".join(
                str(r.error) for r in done.results if r.error)
                or "the round did not end")
        return [r.output for r in done.results]

    def round(self) -> str:
        """The risk agent looks; the companion asks; and if that is not a
        clear yes, the escalation agent calls."""
        if self.now - self.cache.at >= HOUR:
            self.meet_cloud()
        before = self.watch.alarm
        [found] = self.run(Step("risk_agent", "look", {}))
        if not found["alarm"]:
            return "as usual"
        if before is not None:
            return "being looked after" if self.watch.alarm \
                and self.watch.alarm.holder else "calling"
        [heard] = self.run(Step("companion_agent", "check_in", {
            "why": "quiet for too long"}))
        if heard["well"]:
            assert self.watch.alarm
            self.watch.answer(self.now, f"WELL_{self.watch.alarm.ident}_0")
            return "is well"
        if heard["answer"] in ("no", "help"):
            self.run(Step("escalation_agent", "escalate", {
                "kind": "asked for help"}))
            return "asked for help"
        return "no answer yet"

    def watch_radar(self, frames: Sequence[tuple[float, bytes]]) -> bool:
        [found] = self.run(Step("risk_agent", "measure", {"frames": frames}))
        if found["fell"]:
            self.run(Step("escalation_agent", "escalate", {"kind": "fall"}))
        return bool(found["fell"])


def policy_for(root: Path) -> Policy:
    return Policy(risk_ceiling=Risk.HIGH, approval_at=Risk.HIGH,
                  workspace=root)


def build(atlas: Atlas, hub: Companion) -> Atlas:
    """The five agents. One of their tools spends money and concerns a
    medicine, and it does not run without a person's yes."""
    for name, work, who, risk in (
            ("check_in", hub.check_in, "companion_agent", Risk.LOW),
            ("measure", hub.measure, "risk_agent", Risk.LOW),
            ("look", hub.look, "risk_agent", Risk.LOW),
            ("remind", hub.remind, "medication_agent", Risk.LOW),
            ("advise", hub.advise, "medication_agent", Risk.LOW),
            ("refill", hub.refill, "medication_agent", Risk.HIGH),
            ("summarise", hub.summarise, "caregiver_summary_agent",
             Risk.LOW),
            ("escalate", hub.escalate, "escalation_agent", Risk.LOW)):
        atlas.tool(name, work, risk=risk, capabilities=who,
                   needs_approval=risk is Risk.HIGH)
    for who in AGENTS:
        atlas.worker(who, capability=who.replace(" ", "_"), max_retries=0)
    hub.atlas = atlas
    return atlas


def blueprint() -> Blueprint:
    bp = Blueprint("AI Care Companion outcomes", width=66)
    bp.declare(
        # rule 1
        "each thing is agreed to by itself, and only by who lives there",
        "what is taken back stops at once, and what was kept is unreadable",
        # rule 2
        "whatever the cloud does is in its log, which shows if it was changed",
        # rule 3
        "no medicine is ordered without a yes to just that order",
        # rule 4
        "too long a quiet is noticed, asked about, and then the family called",
        "the calls go on until a named person answers, and again if it stays "
        "quiet",
        "a fall calls the family at once, with the cloud down",
        "there is no home without somebody to call",
        # rule 5
        "about medicine it says what is in the approved list, or nothing",
        "a list that was changed is not used",
        # rule 6
        "the sound of an answer is gone once the word is known",
        "a clip is kept only if it was named and agreed to",
        # rule 7
        "after three days there are heights, and no waveforms",
        # rule 8
        "nothing in the hub's files or in the cloud can be read",
        "without the cloud the consents hold for three days, and the watch on",
        # the design
        "an unclear answer is asked again, and never taken for a yes",
        "sitting, bending and lying down slowly are no falls",
        "a relative gets three lines, and none that are another's",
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


#: None of these is a medicine.
MEDICINES = {
    "Examplol": {
        "dose": "one white tablet", "times": ["08:00"],
        "how": "Swallow it with water, after eating.",
        "missed": "If it is less than six hours late, take it. Otherwise "
                  "leave it out and go on as usual. Never take two.",
        "effects": ["a dry cough", "a light head when standing up"],
        "not_with": {"Samplafen": "Do not take Samplafen on the same day."}},
    "Testavil": {
        "dose": "half a tablet", "times": ["20:00"],
        "how": "It does not matter whether you have eaten.",
        "missed": "Leave it out, and take the next one at its time.",
        "effects": ["tired legs"], "not_with": {}}}
ADA, FAMILY = "Ada", {"Mina": "push", "Sam": "SMS", "Noor": "voice call"}


def film(kind: str, start: float, seed: int, seconds: float = 14,
         ) -> list[tuple[float, bytes]]:
    """What the radar hears while somebody stands, and then falls, sits down,
    bends down, or lies down on the floor slowly."""
    rng = random.Random(seed)
    away, stand = rng.uniform(1.8, 3.5), rng.uniform(.88, .98)
    out = []
    for n in range(int(seconds * radar.RATE)):
        t = n / radar.RATE - 3
        height, end = stand, {"fall": .14, "sit": .6, "slowly": .14}.get(kind)
        if t > 0 and end is not None:
            speed = {"fall": 1.4, "sit": .5, "slowly": .2}[kind]
            height = max(end, stand - t * speed)
        elif 0 < t < 3 and kind == "bend":
            height = .45
        out.append((start + n / radar.RATE, radar.echo(radar.body(
            height + rng.gauss(0, .01), away, rng, height < .3), rng)))
    return out


class _World:
    def __init__(self, root: Path, seed: int):
        self.root = root / "demo"
        if self.root.exists():
            shutil.rmtree(self.root)
        self.root.mkdir()
        self.clock = Clock(timezone.utc)
        self.seed, self.day = seed, datetime(2026, 11, 20)
        first = self.day - timedelta(40)
        self.signs = made_up(seed, first.date(), 45, self.clock)
        path = self.root / "medicines.json"
        path.write_text(json.dumps(MEDICINES), encoding="utf-8")
        self.path, self.approved = path, Medicines.approve(path)
        self.ear = Ear.taught({w: [spoken(w, seed + n) for n in (0, 1)]
                               for w in ("yes", "no", "help")})
        self.atlases: list[Atlas] = []
        self.phones = Phones()
        self.hub = self.new("home", self.phones)
        self.start = self.clock.at(first, 0)
        self.hub.now = self.start
        for consent in ("watch", "voice", "radar", "summary:Mina",
                        "summary:Sam"):
            self.hub.agree(ADA, consent)
        begin = self.clock.at(self.day, 0)
        self.hub.watch.past(s for s in self.signs if s.at < begin)
        self.at(0)

    def new(self, name: str, phones: Phones) -> Companion:
        hub: Companion
        cloud = Cloud(self.root / f"{name}-cloud", ADA, lambda: hub.now)
        folder = self.root / name
        folder.mkdir()
        places = {s.place: s.place for s in self.signs}
        hub = Companion(folder, ADA, FAMILY, places, ["front door"],
                        Medicines(self.path, self.approved), self.ear,
                        phones, cloud, self.clock)
        work = self.root / f"{name}-atlas"
        work.mkdir()
        atlas = Atlas(workspace=work, policy=policy_for(work), echo=False,
                      approver=hub.approved,
                      budget=Budget(max_steps=4000, max_tool_calls=4000,
                                    max_seconds=600))
        self.atlases.append(atlas)
        build(atlas, hub)
        return hub

    def at(self, hours: float) -> float:
        """Set the clock to so many hours into the day."""
        self.hub.now = self.clock.at(self.day, 0) + hours * HOUR
        return self.hub.now

    def says(self, *words: str) -> None:
        self.seed += 1
        self.hub.answers = [bytearray(spoken(w, 9000 + self.seed + n))
                            for n, w in enumerate(words)]

    def close(self) -> None:
        for atlas in self.atlases:
            atlas.close()


def _run(bp: Blueprint, root: Path, seed: int) -> int:
    print(RULE)
    print("AI Care Companion  (agent-atlas, 2026-10-04)")
    print(RULE)
    world = _World(root, seed)
    try:
        print(f"workspace : {world.root}")
        _agreed(bp, world)
        _quiet(bp, world)
        _falls(bp, world)
        _medicine(bp, world)
        _family(bp, world)
        _kept(bp, world)
        _taken_back(bp, world)
        _logged(bp, world)
        print()
        return bp.report()
    finally:
        world.close()


def _agreed(bp: Blueprint, world: _World) -> None:
    _section("Consent, one thing at a time")
    hub = world.hub
    refused = {
        "Mina for Ada": _why(lambda: hub.agree("Mina", "clip:birthday")),
        "to everything": _why(lambda: hub.agree(ADA, "everything")),
        "the family's three lines": _why(lambda: hub.agree(ADA, "summary")),
        "never asked": _why(lambda: hub.summarise("Noor"))}
    for name, why in refused.items():
        print(f"  {name}: {why[:66]}")
    said = [e["to"] for e in audit.read(hub.cloud.log.path)
            if e["action"] == "consent given"]
    bp.hold("each thing is agreed to by itself, and only by who lives there",
            all(refused.values()) and "cannot agree for" in refused[
                "Mina for Ada"] and said == [
                "watch", "voice", "radar", "summary:Mina", "summary:Sam"]
            and hub.cache.given == sorted(said), f"{len(said)} consents")


def _quiet(bp: Blueprint, world: _World) -> None:
    _section("A night on which nothing moves")
    hub, phones = world.hub, world.phones
    hub.now = hub.watch.signs[-1].at
    asked = 0.0
    phones.off = {"Mina"}
    story = []
    while not asked:
        hub.now += 5 * MINUTE
        if hub.round() != "as usual":
            asked = hub.now
    rhythm = hub.watch.rhythm
    assert rhythm and hub.watch.alarm
    since = hub.watch.alarm.since
    usual = rhythm.usual(asked)
    for _ in range(6):
        hub.now += 5 * MINUTE
        story.append(hub.round())
    called = [(w, round((at - asked) / MINUTE))
              for w, at in hub.watch.alarm.called]
    print(f"  quiet since {hub.watch._at(since)}, asked after "
          f"{long(asked - since)}; the longest at that hour was {long(usual)}")
    print("  called: " + ", ".join(f"{w} after {m} minutes"
                                    for w, m in called))
    bp.hold("too long a quiet is noticed, asked about, and then the family "
            "called", phones.got[0][0] == PERSON and usual < asked - since
            and called[0] == ("Mina", ANSWER / MINUTE)
            and called[1] == ("Sam", ANSWER / MINUTE)
            and phones.to("Mina") == [], f"after {long(asked - since)}")

    button = next(b[0][0] for w, _, _, b in phones.got if w == "Sam")
    old = hub.watch.answer(hub.now, "SEEN_00000000_1")
    took = hub.watch.answer(hub.now, button)
    holder = hub.watch.alarm.holder
    count = len(phones.got)
    for _ in range(11):
        hub.now += 5 * MINUTE
        story.append(hub.round())
    still = len(phones.got) == count
    hub.now += 10 * MINUTE
    story.append(hub.round())
    again = len(phones.got) > count and not hub.watch.alarm.holder
    phones.off = set()
    # a sensor that saw something once is not somebody
    hub.watch.sign(Sign(hub.now + 60, "kitchen"))
    alone = hub.watch.alarm is not None
    hub.watch.sign(Sign(hub.now + 90, "hall"))
    print(f"  {holder} looks after it; nothing moves for an hour, and the "
          f"calls go on; then the kitchen and the hall: "
          f"{phones.got[-1][1]!r} to {phones.got[-1][0]}")
    empty = _why(lambda: Household(ADA, {"a": "a"}, {}))
    bp.hold("the calls go on until a named person answers, and again if it "
            "stays quiet", not old and took and holder == "Sam" and still
            and again and alone and hub.watch.alarm is None
            and "movement again" in phones.got[-1][1], f"{holder} answered")
    bp.hold("there is no home without somebody to call",
            "somebody has to be called" in empty, empty[:50])

    # the same quiet, and four answers
    heard = {}
    for words in (("yes",), ("maybe", "yes"), ("maybe", "maybe"), ("help",)):
        hub.now += DAY
        hub.watch.sign(Sign(hub.now, "kitchen"))
        hub.watch.learned = f"{hub.clock.local(hub.now):%Y-%m-%d}"
        world.says(*words)
        while (said := hub.round()) == "as usual":
            hub.now += 5 * MINUTE
            hub.watch.learned = f"{hub.clock.local(hub.now):%Y-%m-%d}"
        heard[" ".join(words)] = (said, len(
            hub.watch.alarm.called) if hub.watch.alarm else 0)
        hub.watch.alarm = None
    for words_, (said, calls) in heard.items():
        print(f"  {words_!r}: {said}, {calls} called")
    bp.hold("an unclear answer is asked again, and never taken for a yes",
            heard == {"yes": ("is well", 0), "maybe yes": ("is well", 0),
                      "maybe maybe": ("no answer yet", 0),
                      "help": ("asked for help", 1)}, f"{len(heard)} answers")


def _falls(bp: Blueprint, world: _World) -> None:
    _section("What the radar hears")
    hub, phones = world.hub, world.phones
    hub.now += HOUR
    hub.meet_cloud()
    seen = {}
    for kind in ("sit", "bend", "slowly"):
        seen[kind] = hub.watch_radar(film(kind, hub.now, world.seed))
        hub.now += MINUTE
    count = len(phones.got)
    print("  " + ", ".join(f"{k}: {'a fall' if v else 'no fall'}"
                           for k, v in seen.items()))
    bp.hold("sitting, bending and lying down slowly are no falls",
            not any(seen.values()) and hub.watch.alarm is None,
            f"{len(seen)} films")
    hub.cloud.up = False
    size = hub.cloud.log.seq
    fell = hub.watch_radar(film("fall", hub.now, world.seed))
    got = phones.got[count:]
    waiting = hub.outbox.flush()
    hub.watch.sign(Sign(hub.now + 60, "kitchen"))
    kept = hub.watch.alarm is not None
    height = hub.features[-1].height
    button = got[-1][3][1][0]
    hub.watch.answer(hub.now, button)
    hub.cloud.up = True
    met = hub.meet_cloud()
    new = [e for e in audit.read(hub.cloud.log.path)[size:]
           if e["action"] == "event taken"]
    print(f"  a fall, {height:.2f} m above the floor: {got[-1][1]!r} to "
          f"{got[-1][0]}, while {waiting} events wait for the cloud")
    bp.hold("a fall calls the family at once, with the cloud down",
            fell and got[-1][0] == "Mina" and height < .3 and kept
            and hub.watch.alarm is None and waiting > 0 and met
            and len(new) == waiting, f"{waiting} events sent later")


def _medicine(bp: Blueprint, world: _World) -> None:
    _section("Medicine")
    hub = world.hub
    world.says("yes")
    [told] = hub.run(Step("medication_agent", "remind",
                          {"medicine": "Examplol"}))
    world.says("no")
    [later] = hub.run(Step("medication_agent", "remind",
                           {"medicine": "Testavil"}))
    unknown = _why(lambda: hub.remind("Otherol"))
    questions = {
        "I forgot my Examplol, what now?": MEDICINES["Examplol"]["missed"],
        "Can I take Samplafen together with Examplol?":
            "Do not take Samplafen on the same day.",
        "Can I take Otherol together with Examplol?": "",
        "Is Otherol good for me?": "",
        "Should I stop taking Testavil for good?": ""}
    right = []
    for question, wanted in questions.items():
        world.says("no")
        [said] = hub.run(Step("medication_agent", "advise",
                              {"question": question}))
        right.append(NOT_A_DOCTOR in said["words"] and (
            str(wanted) in said["words"] if wanted
            else "ask your pharmacist" in said["words"])
            and said["tell"] == "")
        print(f"  {question}\n    {said['words'][:100]}")
    count = len(world.phones.got)
    world.says("yes")
    [said] = hub.run(Step("medication_agent", "advise", {
        "question": "I feel dizzy after Examplol"}))
    bp.hold("about medicine it says what is in the approved list, or nothing",
            all(right) and told["taken"] and not later["taken"]
            and MEDICINES["Examplol"]["how"] in told["words"]
            and "not in the approved list" in unknown
            and said["tell"] == "Mina"
            and len(world.phones.got) == count + 1,
            f"{len(questions) + 1} questions")
    was = world.path.read_bytes()
    world.path.write_bytes(was.replace(b"half a tablet", b"two tablets"))
    changed = _why(lambda: Medicines(world.path, world.approved))
    world.path.write_bytes(was)
    bp.hold("a list that was changed is not used",
            "not the list that was approved" in changed, changed[:50])

    def order(boxes: int) -> str:
        return _why(lambda: hub.run(Step("medication_agent", "refill", {
            "medicine": "Examplol", "boxes": boxes})))
    alone = order(1)
    stranger = _why(lambda: hub.approve("Zed", "Examplol", 1))
    hub.approve("Mina", "Examplol", 1)
    more, just, twice = order(9), order(1), order(1)
    print(f"  an order without a yes: {alone[:60]}")
    bp.hold("no medicine is ordered without a yes to just that order",
            alone != "" and more != "" and just == "" and twice != ""
            and "may not approve" in stranger
            and [o["boxes"] for o in hub.cloud.orders] == [1],
            f"{len(hub.cloud.orders)} order of 4 tries")


def _family(bp: Blueprint, world: _World) -> None:
    _section("Three lines for the family")
    hub = world.hub
    [made] = hub.run(Step("caregiver_summary_agent", "summarise",
                          {"who": "Mina"}))
    lines = hub.dashboard("Mina", made["name"])
    other = _why(lambda: hub.dashboard("Sam", made["name"]))
    for line in lines:
        print(f"  - {line}")
    bp.hold("a relative gets three lines, and none that are another's",
            len(lines) == 3 and "does not open" in other
            and all(len(line) < 80 for line in lines)
            and "1 of 2" in lines[1], other[:60])


def _kept(bp: Blueprint, world: _World) -> None:
    _section("What is kept, and for how long")
    hub, now = world.hub, world.hub.now
    hub.answers = []
    sound = bytearray(spoken("yes", 77))
    was = bytes(sound)
    word = hub.listener.heard(sound, now)
    files = [p for p in world.root.rglob("*") if p.is_file()]
    left = [p.name for p in files if was[44:300] in p.read_bytes()]
    print(f"  heard {word!r}; {sum(1 for b in sound if b)} of {len(was):,} "
          f"bytes of the sound are left")
    bp.hold("the sound of an answer is gone once the word is known",
            word == "yes" and not any(sound) and not left
            and hub.listener.held is sound, f"{len(was):,} bytes")
    no = _why(lambda: hub.listener.heard(bytearray(was), now, "birthday"))
    hub.agree(ADA, "clip:birthday")
    hub.listener.heard(bytearray(was), now, "birthday")
    other = _why(lambda: hub.listener.heard(bytearray(was), now, "other"))
    clips = hub.records.read("clip:birthday", "clip", now)
    bp.hold("a clip is kept only if it was named and agreed to",
            "nobody agreed" in no and "nobody agreed" in other
            and [d for _, d in clips] == [was], f"{len(clips)} clip")

    # long words only: three letters turn up by chance in what is sealed
    words = (b"kitchen", b"bathroom", b"living room", b"front door",
             b"Examplol", b"looking after", b"nothing has moved")
    hidden = [p for p in (world.root / "home").rglob("*") if p.is_file()
              and p.suffix not in (".lock",)]
    stored = [p for p in (world.root / "home-cloud").glob("summary-*")]
    seen = [(p.name, w) for p in [*hidden, *stored] for w in words
            if w in p.read_bytes()]
    bare = _why(lambda: hub.cloud.put("note", b"Ada is out"))
    print(f"  {len(hidden)} files at home and {len(stored)} in the cloud: "
          f"{len(seen)} words can be read")
    bp.hold("nothing in the hub's files or in the cloud can be read",
            len(hidden) > 40 and bool(stored) and not seen
            and "only what is sealed" in bare, f"{len(hidden)} files")

    before = {k: len(hub.records.read("radar", k, now))
              for k in ("waveform", "feature")}
    early = hub.records.sweep(now + KEEP["waveform"] - HOUR)
    gone = hub.records.sweep(now + KEEP["waveform"])
    after = {k: len(hub.records.read("radar", k, now))
             for k in ("waveform", "feature")}
    print(f"  before {before}, after three days {after}")
    bp.hold("after three days there are heights, and no waveforms",
            before == {"waveform": 4, "feature": 4} and "waveform" not in
            early and gone == {"waveform": 4} and after == {
                "waveform": 0, "feature": 4}, f"{gone} deleted")


def _taken_back(bp: Blueprint, world: _World) -> None:
    _section("Consent, taken back")
    hub = world.hub
    now = hub.now
    folder = hub.records.folder / hub.records._named("radar")
    copy = {p.name: p.read_bytes() for p in folder.rglob("*")
            if p.is_file()}
    not_hers = _why(lambda: hub.take_back("Mina", "radar"))
    still = _why(lambda: hub.records.read("radar", "feature", now))
    hub.cloud.up = False
    gone = hub.take_back(ADA, "radar")
    stopped = _why(lambda: hub.run(Step("risk_agent", "measure", {
        "frames": film("sit", now, 1, 1)})))
    hub.cloud.up = True
    met = hub.meet_cloud()
    there = hub.cloud.consents()
    # somebody who kept a copy of the files, and all that the hub has now
    name, data = sorted(copy.items())[0]
    hub.agree(ADA, "radar")
    key = hub.records.key("radar")
    dead = _why(lambda: key.open(data, f"radar/feature/{name}"))
    print(f"  Mina: {not_hers}\n  Ada: {gone} files gone; {stopped[:60]}")
    bp.hold("what is taken back stops at once, and what was kept is "
            "unreadable", "cannot take back" in not_hers and not still
            and gone == len(copy) > 0 and "nobody agreed to radar" in stopped
            and met and "radar" not in there and "does not open" in dead,
            f"{gone} files")

    late = now + 4 * DAY
    voice = _why(lambda: hub.cache.need("voice", late))
    watch = _why(lambda: hub.cache.need("watch", late))
    soon = _why(lambda: hub.cache.need("voice", now + 2 * DAY))
    path = hub.cache.path
    was = path.read_bytes()
    path.write_bytes(was[:-1] + bytes([was[-1] ^ 1]))
    forged = ConsentCache(path, hub.records.safe).given
    path.write_bytes(was)
    bp.hold("without the cloud the consents hold for three days, and the "
            "watch on", "three days" in voice and not watch and not soon
            and forged == [], voice[:60])


def _logged(bp: Blueprint, world: _World) -> None:
    _section("The cloud's log")
    hub = world.hub
    path = hub.cloud.log.path
    entries = audit.read(path)
    kinds = sorted({e["action"] for e in entries})
    print(f"  {len(entries)} entries: {', '.join(kinds)}")
    raw = path.read_bytes().splitlines(keepends=True)
    copy = world.root / "log-copy.jsonl"
    place = next(n for n, e in enumerate(entries)
                 if e["action"] == "refill ordered")
    said = []
    for lines in ([*raw[:place], raw[place].replace(b"Mina", b"Nina"),
                   *raw[place + 1:]], raw[:place] + raw[place + 1:]):
        copy.write_bytes(b"".join(lines))
        said.append(_why(lambda: audit.read(copy)))
    bp.hold("whatever the cloud does is in its log, which shows if it was "
            "changed", all(f"line {place + 1}" in s for s in said)
            and {"consent given", "consent taken back", "consents read",
                 "event taken", "object stored", "object read",
                 "object refused", "refill ordered",
                 "consent refused"} == set(kinds), f"{len(entries)} entries")
    page = {a.name.lower().replace("risk/anomaly", "risk")
            for a in catalog.get("ai-care-companion").agents}
    working = json.dumps(hub.atlas.summary()) if hub.atlas else ""
    bp.hold("the page's five agents are the five that run",
            page == set(AGENTS) and all(a in working for a in AGENTS),
            ", ".join(AGENTS))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace", type=Path,
                        default=Path(".ai-care-companion-run"))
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
