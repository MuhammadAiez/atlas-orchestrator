"""Phone Orchestra Under Laptop Command: ten old phones, a laptop, and somebody
who can only speak.

The page's idea is one boss that is told by voice what to do, and phones that
share the work. The part for everybody is a program of its own, ``orchestra``,
with which any phone that has a browser can help. This module puts it under the
page's five rules, and shows each of them on work that is really done.

What the page names and this module substitutes:

* a page in the phone's browser for Termux, ADB, Celery and Redis, which need
  a cable, a developer's settings and an evening for each phone.
* ``Phone``, a program that talks to the hall as that page does, for a phone.
  Its answers are worked out here in Python, and it can be slow, silent, broken
  or a liar.
* ``Babbler``, a stand-in for llama.cpp's server: a model that has learned
  nothing, and that keeps to the grammar it is sent only if it is sent one.
* the phone's own dictation and its voice, for Whisper and pyttsx3.

Definitions that are this module's, not the page's:

* **One boss** is one function, ``Boss.hear``. Work begins nowhere else, and it
  takes orders from the laptop and from phones that have the owner's code.
* **Strict** is: JSON and nothing around it, in the one form, and only with
  folders, phones and programs that there are.
* **Trained on logs** is the time that each phone took for each piece, newer
  ones counting more.
* **An error** is an answer in the wrong form, a wrong answer, or none in time.

Not built:

* randomness from radioactivity, 59 agents on one phone and the "neural network
  integrated device", which the catalogue itself calls narrative.
* a language model that is split over the phones. The network between them is
  thousands of times slower than their memory, so ten are slower than one.
* scraping and text recognition: no engine for either is in a browser.

    python -m atlas.systems.phone_orchestra_under_laptop_command
"""

from __future__ import annotations

import argparse
import http.client
import json
import random
import shutil
import string
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

from .. import catalog
from ..blueprint import Blueprint
from ..budget import Budget, CircuitBreaker
from ..console import RULE, use_utf8_stdout
from ..errors import Refusal
from ..model import Risk, Step
from ..policy import Policy
from ..runtime import Atlas
from .orchestra import PROGRAM
from .orchestra_boss import GRAVE, Boss, House
from .orchestra_grammar import constrained
from .orchestra_hall import Hall, Job
from .orchestra_plan import FAILED, Known, Local, read_plan
from .orchestra_share import (Learned, Piece, Player, Turns, Way,
                              train_on_log)

#: The clock of the show runs so many times as fast.
FAST = 10
ROOMS = ("Kitchen", "Bedroom", "Hall", "Garage", "Attic", "Cellar", "Office",
         "Porch", "Studio", "Shed")
#: Seconds that each phone needs for one line, on the fast clock.
PACES = (.004, .005, .006, .008, .008, .01, .012, .012, .02, .036)


def prime(line: str) -> str:
    """What ``PROGRAM`` answers, worked out in Python."""
    n, d = int(line), 2
    while d * d <= n:
        if n % d == 0:
            return f"{line} = {d} x {n // d}"
        d += 1
    return f"{line} is prime"


# ---------------------------------------------------------------------------
# A phone, and a model that has learned nothing
# ---------------------------------------------------------------------------

class Phone:
    """Asks for work, does it and brings it back, as the page does."""

    def __init__(self, hall: Hall, name: str, pace: float = .005,
                 fault: str = "", owner: bool = False):
        self.port, self.name, self.pace = hall.port, name, pace
        self.fault = fault
        self.secret = hall.owner if owner else hall.secret
        self.key, self.spoken, self.failed = "", list[str](), list[str]()
        self.gone = threading.Event()
        self.join()
        self.hand = threading.Thread(target=self._play, daemon=True)
        self.hand.start()

    def call(self, path: str, body: Any = None) -> tuple[int, Any]:
        line = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            line.request("GET" if body is None else "POST", path, None
                         if body is None else json.dumps(body),
                         {"X-Key": self.key})
            answer = line.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            line.close()

    def join(self) -> None:
        status, said = self.call("/join", {"secret": self.secret,
                                           "name": self.name, "can": ["run"]})
        if status != 200:
            raise Refusal(said["error"])
        self.key, self.name = said["key"], said["name"]

    def order(self, text: str) -> str:
        status, said = self.call("/order", {"text": text})
        return str(said["answer"] if status == 200 else said["error"])

    def answers(self, lines: list[str]) -> Any:
        if self.fault == "broken":
            return {"oh": "no"}
        if self.fault == "liar":
            return [f"{line} is prime" for line in lines]
        return [prime(line) for line in lines]

    def _play(self) -> None:
        while not self.gone.is_set():
            try:
                status, task = self.call("/work")
                if status == 403:           # asleep for too long
                    self.join()
                elif "say" in task:
                    self.spoken.append(task["say"])
                elif "piece" in task:
                    at = f"/piece/{task['piece']}"
                    status, lines = self.call(at)
                    if self.fault == "silent":
                        self.gone.wait()    # its screen went dark
                    if status == 200:
                        self.gone.wait(self.pace * len(lines))
                        status, said = self.call(at, self.answers(lines))
                        if status != 200:
                            self.failed.append(said["error"])
            except (OSError, http.client.HTTPException, Refusal,
                    ValueError):
                self.gone.wait(.05)         # the hall is closed, or busy


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64


class Babbler:
    """A server that answers as llama.cpp's does. Its model takes any sign at
    all, so that whatever is right about an answer is the grammar's doing."""

    def __init__(self, known: Known, seed: int = 37):
        self.form, self.luck = known.form(1, none=True), random.Random(seed)
        self.signs = [*string.ascii_letters, *string.digits, *' ,:{}[]"', "",
                      "Sure! ", '{"do":"']
        self.asked = self.held = 0
        babbler = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802 - the base class's name
                size = int(self.headers["Content-Length"])
                body = babbler.answer(json.loads(self.rfile.read(size)))
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        self.httpd = _Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever,
                         kwargs={"poll_interval": .05}, daemon=True).start()

    def babble(self, text: str) -> Iterator[str]:
        while True:
            yield self.luck.choice(self.signs)

    def answer(self, asked: dict[str, Any]) -> bytes:
        self.asked += 1
        if asked.get("grammar") == self.form.gbnf():
            self.held += 1
            said = constrained(self.form, self.babble)
        else:
            said = "".join(self.luck.choice(self.signs) for _ in range(60))
        return json.dumps({"choices": [{"message": {"content": said}}]}
                          ).encode()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class Unheld(Local):
    """Asks the same model, and forgets to send the grammar."""

    def _post(self, path: str, body: Any) -> dict[str, Any]:
        return super()._post(path, {k: v for k, v in body.items()
                                    if k != "grammar"})


# ---------------------------------------------------------------------------
# Sharing, on a clock that is only counted
# ---------------------------------------------------------------------------

def played(way: Way, paces: Sequence[float], sizes: Sequence[float],
           seed: int, known: dict[str, dict[str, float]] | None = None,
           score: list[tuple[int, float, float]] | None = None,
           ) -> tuple[float, list[tuple[str, str, float, float]]]:
    """When the last piece is done, with a tenth of chance in each time, and
    the log of it. Nobody waits: the time is only added up. In ``score`` is
    written who was at work from when to when."""
    luck = random.Random(seed)
    players = [Player(f"p{n}", f"p{n}", pace=dict((known or {}).get(
        f"p{n}", {}))) for n in range(len(paces))]
    waiting = [Piece(f"{n:04}", "x", s) for n, s in enumerate(sizes)]
    running: list[Piece] = []
    ends: list[tuple[float, int, Piece, float]] = []
    log: list[tuple[str, str, float, float]] = []
    now = 0.0
    while waiting or running:
        for n, player in enumerate(players):
            if any(e[1] == n for e in ends):
                continue
            piece = way.pick(player, waiting, running, players, now)
            if piece is None:
                continue
            if piece in waiting:
                waiting.remove(piece)
                running.append(piece)
            piece.held[player.ident] = now
            took = paces[n] * piece.size * luck.uniform(.9, 1.1)
            ends.append((now + took, n, piece, took))
        ends.sort(key=lambda e: e[:2])
        if len(ends) < len(players) and ends[0][0] > now + 1:
            now += 1                        # who is idle looks again
            continue
        now, n, piece, took = ends.pop(0)
        if score is not None:
            score.append((n, now - took, now))
        players[n].learn("x", piece.size, took)
        log.append((f"p{n}", "x", piece.size, took))
        if piece in running:
            running.remove(piece)
    return now, log


# ---------------------------------------------------------------------------
# The orchestra under Atlas
# ---------------------------------------------------------------------------

class Orchestra:
    """The page's agents: a boss who listens, an orchestrator who has things
    done, and phones."""

    def __init__(self, folder: Path, work: Path,
                 model: Callable[[Known], Local] | None = None):
        begun = time.monotonic()
        self.now = lambda: (time.monotonic() - begun) * FAST
        self.hall = Hall(now=self.now)
        self.hall.tick = .1
        self.boss = Boss(self.hall, House(None, None, folder), now=self.now)
        if model:
            self.boss.model = model(self.boss.known())
        self.boss.do = self.through_the_gate
        self.phones: list[Phone] = []
        self.atlas = Atlas(workspace=work, policy=Policy(
            risk_ceiling=Risk.HIGH, approval_at=Risk.HIGH, workspace=work),
            echo=False, approver=self.approved, budget=Budget(
                max_steps=500, max_tool_calls=500, max_seconds=600))
        self.atlas.tool("perform", self.boss.act, risk=Risk.LOW,
                        capabilities="orchestrator")
        self.atlas.tool("perform_grave", self.boss.act, risk=Risk.HIGH,
                        capabilities="orchestrator", needs_approval=True)
        self.atlas.tool("hear", self.boss.hear, risk=Risk.LOW,
                        capabilities="boss")
        # Atlas has an "orchestrator" of its own, so this one has a surname
        for name, ability in (("boss", "boss"),
                              ("laptop orchestrator", "orchestrator")):
            self.atlas.worker(name, capability=ability, max_retries=0,
                              breaker=CircuitBreaker(threshold=1000))
        self.lock = threading.Lock()

    def approved(self, *args: Any, **more: Any) -> bool:
        """Atlas asks before anything grave: is there a yes for this?"""
        return self.doing in self.boss.yes

    def run(self, who: str, action: str, **args: Any) -> Any:
        with self.lock:
            self.atlas.plan([Step(who, action, args)])
            done = self.atlas.run(action)
        if not done.ok:
            raise Refusal("; ".join(str(r.error) for r in done.results
                                    if r.error) or "it was not done")
        return done.results[0].output

    def through_the_gate(self, step: dict[str, Any]) -> str:
        self.doing = step
        return str(self.run("orchestrator", "perform_grave" if step["do"]
                            in GRAVE else "perform", step=step))

    def seat(self, *phones: Phone) -> None:
        self.phones += phones

    def rest(self, seconds: float = 60.0) -> bool:
        """Wait until all that was ordered is done."""
        return _until(self.boss.idle, seconds)

    def close(self) -> None:
        for phone in self.phones:
            phone.gone.set()
        self.hall.stop_work()
        self.boss.close()
        self.hall.close()
        for phone in self.phones:
            phone.hand.join(timeout=5)
        self.atlas.close()


def _until(true: Callable[[], bool], seconds: float = 60.0) -> bool:
    end = time.monotonic() + seconds
    while not true():
        if time.monotonic() > end:
            return False
        time.sleep(.02)
    return True


def blueprint() -> Blueprint:
    bp = Blueprint("Phone Orchestra outcomes", width=66)
    bp.declare(
        # rule 1
        "a spoken order from the owner's phone is done, by the boss",
        "a phone that only helps can give no order",
        "nothing begins work but the boss",
        # rule 2
        "an answer that is not strictly the JSON is not carried out",
        "what cannot be parsed is answered with the page's sentence",
        # rule 3
        "held to the grammar, a model that knows nothing writes plans only",
        "without it, the same model writes none",
        # rule 4
        "sharing by pace is done far sooner than one after the other",
        "what was logged one evening helps from the first piece of the next",
        "a phone with a low battery rests, and one without the role is spared",
        # rule 5
        "ten phones, of which three fail, give the right answer to each line",
        "a phone that answers wrongly is found out and left out",
        "a piece that does not come back is given to another phone",
        # the design
        "code runs only after its plan was said back and a yes",
        "taking back deletes what was made, and nothing that was changed",
        "a reminder is spoken in its room, and a stop does not drop it",
        "the page's agents are the ones that run",
    )
    return bp


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

def _section(title: str) -> None:
    print(f"\n{title}\n{'-' * len(title)}")


def _house(root: Path, lines: int) -> list[str]:
    luck = random.Random(37)
    root.mkdir()
    (root / "primes.js").write_text(PROGRAM, encoding="utf-8")
    rows = [str(luck.randrange(10 ** 5, 10 ** 6) | 1) for _ in range(lines)]
    (root / "numbers.txt").write_text("\n".join(rows) + "\n",
                                      encoding="utf-8")
    return rows


def _run(bp: Blueprint, root: Path) -> int:
    print(RULE)
    print("Phone Orchestra Under Laptop Command  (agent-atlas, 2026-05-03)")
    print(RULE)
    demo = root / "demo"
    if demo.exists():
        shutil.rmtree(demo)
    demo.mkdir()
    (demo / "atlas").mkdir()
    rows = _house(demo / "programs", 240)
    print(f"workspace : {demo}")
    orchestra = Orchestra(demo / "programs", demo / "atlas")
    try:
        _orders(bp, orchestra, demo / "programs", rows)
        _back(bp, orchestra, demo / "programs")
        _words(bp, orchestra)
        _strict(bp, orchestra)
        _held(bp)
        _shared(bp)
        page = {a.name for a in catalog.get(
            "phone-orchestra-under-laptop-command").agents}
        working = json.dumps(orchestra.atlas.summary())
        bp.hold("the page's agents are the ones that run",
                page == {"boss", "orchestrator", "phone_1 to phone_10"}
                and all(n in working for n in ("boss", "laptop orchestrator"))
                and len(orchestra.phones) == 11, "a boss, an orchestrator "
                "and ten phones, and the owner's")
        print()
        return bp.report()
    finally:
        orchestra.close()


def _orders(bp: Blueprint, orchestra: Orchestra, programs: Path,
            rows: list[str]) -> None:
    _section("An evening with ten phones")
    hall, boss = orchestra.hall, orchestra.boss
    faults = {3: "liar", 5: "broken", 7: "silent"}
    owner = Phone(hall, "Sofa", .006, owner=True)
    orchestra.seat(owner)
    # the three that fail are first at the work, so that each gets a piece
    order = sorted(range(10), key=lambda n: n not in faults)
    for n in order:
        orchestra.seat(Phone(hall, ROOMS[n], PACES[n], faults.get(n, "")))
    helper = orchestra.phones[-1]
    refused = helper.order("run primes on numbers")
    odd = [helper.call(path, {})[0] for path in ("/start", "/run", "/do")]
    print(f"  {helper.name}: {refused}")
    bp.hold("a phone that only helps can give no order",
            "does not conduct" in refused and odd == [404] * 3
            and hall.job is None and not boss.log, refused)
    asked = owner.order("Run primes on numbers")
    early = hall.job is None and not boss.queue
    print(f"  owner: Run primes on numbers\n  boss:  {asked}")
    said = owner.order("yes")
    began = hall.job is None or _until(lambda: hall.job is not None, 1)
    print(f"  owner: yes\n  boss:  {said}")
    whole = orchestra.rest()
    out = programs / "primes-numbers.out"
    found = out.read_text(encoding="utf-8").splitlines() \
        if out.exists() else []
    _until(lambda: any("lines are done" in s for s in owner.spoken), 20)
    told = next((s for s in owner.spoken if "lines are done" in s), "")
    print(f"  boss:  {told}")
    job = hall.job
    assert job is not None
    bp.hold("a spoken order from the owner's phone is done, by the boss",
            began and whole and "240 of 240" in told
            and [w for w, *_ in boss.log] == ["Sofa", "Sofa"], told[:60])
    bp.hold("code runs only after its plan was said back and a yes",
            early and "run primes.js over numbers.txt" in asked
            and asked.endswith("Yes or no?"), "asked, and waited")
    bp.hold("ten phones, of which three fail, give the right answer to each "
            "line", found == [prime(r) for r in rows] and not job.lost,
            f"{len(found)} lines")
    names = {i: p.name for i, p in hall.players.items()}
    out_ = sorted(names.get(i, "?") for i in job.banned)
    print(f"  left out: {', '.join(out_)}")
    bp.hold("a phone that answers wrongly is found out and left out",
            {ROOMS[3]} <= set(out_) <= {ROOMS[3], ROOMS[5]},
            ", ".join(out_))
    dark = next(p for p in orchestra.phones if p.fault == "silent")
    did = {name for name, *_ in job.log}
    bp.hold("a piece that does not come back is given to another phone",
            dark.name not in did and len(did) >= 5
            and job.done == len(job.pieces), f"{dark.name} went dark")
    try:                                    # a way around the boss
        orchestra.through_the_gate({"do": "run", "program": "primes.js",
                                    "list": "numbers.txt"})
        around = "it ran"
    except Refusal as exc:
        around = str(exc)
    bp.hold("nothing begins work but the boss",
            hall.job is job and "not approved" in around,
            "it was refused without a yes")


def _back(bp: Blueprint, orchestra: Orchestra, programs: Path) -> None:
    _section("Taking it back")
    owner, out = orchestra.phones[0], programs / "primes-numbers.out"
    owner.order("undo that")
    no = owner.order("no")
    stays = out.exists()
    size, when = orchestra.boss.made.files[out]
    orchestra.boss.made.files[out] = size, when - 1  # as if edited since
    owner.order("undo that")
    owner.order("yes")
    orchestra.rest()
    kept = out.exists()
    orchestra.boss.made.add(out)
    asked = owner.order("undo that")
    owner.order("yes")
    orchestra.rest()
    print(f"  boss:  {asked}\n  boss:  {no}")
    bp.hold("taking back deletes what was made, and nothing that was changed",
            stays and kept and not out.exists()
            and (programs / "numbers.txt").exists(), "1 file")


def _words(bp: Blueprint, orchestra: Orchestra) -> None:
    _section("Words")
    owner = orchestra.phones[0]
    kitchen = next(p for p in orchestra.phones if p.name == "Kitchen")
    print("  boss:  " + owner.order(
        "In one minute tell the kitchen to take the pills"))
    stopped = owner.order("stop")
    print(f"  boss:  {stopped}")
    heard = _until(lambda: "Take the pills" in kitchen.spoken, 40)
    others = [p.name for p in orchestra.phones if p is not kitchen
              and "Take the pills" in p.spoken]
    print("  Kitchen says: Take the pills")
    bp.hold("a reminder is spoken in its room, and a stop does not drop it",
            heard and not others and "reminder stays" in stopped, "in the Kitchen")


def _strict(bp: Blueprint, orchestra: Orchestra) -> None:
    _section("Strictly JSON")
    known = Known(("Garden",), ("Kitchen",))
    good = '{"steps":[{"do":"photos","folder":"Garden","longest":1600,' \
           '"type":"jpeg"}]}'
    bad = (f"Sure! {good}", f"```json\n{good}\n```", good[:-1], good + good,
           good.replace("Garden", "../../etc"), good.replace("1600", "9"),
           good.replace('"photos"', '"delete"'),
           good.replace('"do"', '"please":1,"do"'), "[]", "null", "")
    passed = [b for b in bad if read_plan(b, known.form())]
    print(f"  {len(bad)} answers that are nearly right: {len(passed)} pass")
    bp.hold("an answer that is not strictly the JSON is not carried out",
            not passed and len(read_plan(good, known.form())) == 1,
            f"{len(bad)} refused")
    job = orchestra.hall.job
    babbler = Babbler(orchestra.boss.known())
    try:
        orchestra.boss.model = Unheld(babbler.url)
        said = orchestra.run("boss", "hear", text="Dance the tango with me")
    finally:
        orchestra.boss.model = None
        babbler.close()
    print(f"  owner: Dance the tango with me\n  boss:  {said}")
    bp.hold("what cannot be parsed is answered with the page's sentence",
            said == FAILED and babbler.asked == 1 and orchestra.hall.job
            is job and orchestra.boss.idle(), said)


def _held(bp: Blueprint) -> None:
    _section("A model that knows nothing")
    known = Known(("Garden", "Holiday 2024"), ("Kitchen", "Bedroom"))
    babbler = Babbler(known)
    try:
        held = [babbler.answer({"grammar": babbler.form.gbnf()})
                for _ in range(60)]
        said = [json.loads(h)["choices"][0]["message"]["content"]
                for h in held]
        plans = [s for s in said if babbler.form.accepts(s)
                 and isinstance(json.loads(s)["steps"], list)]
        steps = [s for s in plans if read_plan(s, babbler.form)]
        print(f"  held:  {min(steps, key=len, default='')}")
        asked = [Local(babbler.url).plan("tango", known) for _ in range(20)]
        free = [json.loads(babbler.answer({}))["choices"][0]["message"][
            "content"] for _ in range(60)]
        print(f"  free:  {free[0][:50]}")
        bp.hold("held to the grammar, a model that knows nothing writes "
                "plans only", len(plans) == 60 and babbler.held == 80
                and len(steps) > 9 and any(asked), f"{len(plans)} of 60")
        loose = [s for s in free if babbler.form.accepts(s)]
        bp.hold("without it, the same model writes none", not loose,
                f"{len(loose)} of 60")
    finally:
        babbler.close()


def _shared(bp: Blueprint) -> None:
    _section("Who gets what")
    paces = (1, 1.2, 1.5, 2, 2, 2.5, 3, 3, 5, 9)
    turns = learned = best = first = second = 0.0
    for seed in range(10):
        luck = random.Random(seed)
        sizes = [luck.uniform(1, 12) for _ in range(40)]
        turns += played(Turns(), paces, sizes, seed)[0]
        took, log = played(Learned(), paces, sizes, seed)
        learned += took
        best += max(sum(sizes) / sum(1 / p for p in paces), max(sizes))
        few = [luck.uniform(1, 12) for _ in range(12)]
        first += played(Learned(), paces, few, seed)[0]
        second += played(Learned(), paces, few, seed, train_on_log(log))[0]
    print(f"  40 pieces, one after the other: {turns / 10:4.0f} s\n"
          f"  40 pieces, by pace:             {learned / 10:4.0f} s, and "
          f"{best / 10:.0f} s would be perfect\n"
          f"  12 pieces, phones not known:    {first / 10:4.0f} s\n"
          f"  12 pieces, with last evening's log: {second / 10:.0f} s")
    bp.hold("sharing by pace is done far sooner than one after the other",
            learned * 3 < turns and learned < best * 1.6,
            f"{turns / learned:.1f} times")
    bp.hold("what was logged one evening helps from the first piece of the "
            "next", second * 1.5 < first, f"{first / second:.1f} times")
    hall = Hall()
    try:
        names = {}
        for name, can, battery in (("low", ["run"], .1), ("full", ["run"], .9),
                                   ("other", ["photos/jpeg"], .9)):
            player = hall.who(hall.join({"secret": hall.secret, "name": name,
                                         "can": can})["key"])
            hall.state(player, {"charger": False, "battery": battery})
            names[name] = player
        hall.start(Job("run", [Piece(f"r{n}", "run", 1) for n in range(3)],
                       lambda p: b"", lambda p, d, a: "", lambda p, d, b: None,
                       need="run"))
        got = {n: bool(hall.ask(p, 0)) for n, p in names.items()}
        hall.state(names["low"], {"charger": True, "battery": .1})
        plugged = bool(hall.ask(names["low"], 0))
    finally:
        hall.close()
    bp.hold("a phone with a low battery rests, and one without the role is "
            "spared", got == {"low": False, "full": True, "other": False}
            and plugged, "until it is on a charger")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace", type=Path,
                        default=Path(".phone-orchestra-run"))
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
    return _run(bp, root)


if __name__ == "__main__":
    raise SystemExit(main())
