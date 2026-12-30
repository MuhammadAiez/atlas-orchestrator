"""Has it been quiet for too long? ``wellcheck`` learns the daily rhythm of
somebody who lives alone from the motion sensors and door contacts in their
home, and calls the family when it has been quiet for much longer than usual.

There is no camera, no microphone and nothing to wear. It works with the
sensors that Home Assistant already knows, on a computer in that home, and
nothing is sent anywhere but the call itself. What is kept is that something
moved, where, and when.

Before you rely on it, it goes through the days that are over and says how
often it would have called for nothing, and how long it would have taken to
notice.

    wellcheck sample                        a made-up home to try it on
    wellcheck check history.csv --door front_door
    wellcheck check home-assistant_v2.db --html report.html
    wellcheck setup                         choose sensors, and who is called
    wellcheck run                           watch, from now on
    wellcheck status | pause 3 | resume | stop

It is not a medical device and not an alarm button. It notices after hours
what a button says at once. Who may fall needs a button too.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import textwrap
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .. import yaml
from ..console import GONE, done, reader_left, use_utf8_stdout
from ..errors import AtlasError, Refusal
from . import wellcheck_home as at_home
from .agentgate_audit import _locked
from .wellcheck_home import Live, NoHome, Sensor, State
from .wellcheck_rhythm import DAY, HOUR, Clock, Rhythm, Sign
from .wellcheck_show import as_page, made_up
from .wellcheck_watch import PERSON, Household, Watch, long

FOLDER = Path.home() / ".wellcheck"


def _wrapped(text: str, first: str = "  - ") -> str:
    return textwrap.fill(text, 79, initial_indent=first,
                         subsequent_indent=" " * len(first))


def ask_person(question: str) -> str:
    """An answer typed by somebody. A program that runs this gets none."""
    if not sys.stdin.isatty():
        raise Refusal("a person has to answer this, at a terminal")
    return input(question)


# -- a look at what was recorded ----------------------------------------------

def chosen(names: Sequence[str], known: Mapping[str, Sensor]) -> list[str]:
    """Sensors by their names, or by a part that only one of them has."""
    found = []
    for name in names:
        fits = [e for e in known if e == name] or [
            e for e, s in known.items() if name.lower() in e.lower()
            or name.lower() in s.name.lower()]
        if len(fits) != 1:
            raise AtlasError(
                f"{name!r} is " + (f"{len(fits)} of the sensors: "
                                   f"{', '.join(fits)}" if fits else
                                   f"none of the sensors: "
                                   f"{', '.join(known) or 'there are none'}"))
        found.append(fits[0])
    return found


def recorded(path: Path, only: Sequence[str], doors: Sequence[str],
             ) -> tuple[list[Sign], dict[str, Sensor], list[str]]:
    """What a file of Home Assistant's says about a home."""
    if not path.is_file():
        raise AtlasError(f"there is no file {path}")
    with open(path, "rb") as handle:
        base = handle.read(15) == b"SQLite format 3"
    states, known = (at_home.from_database if base
                     else at_home.from_csv)(path)
    out = chosen(doors, known)
    if only:
        known = {e: known[e] for e in {*chosen(only, known), *out}}
    if not known:
        raise AtlasError(f"{path.name} has no motion sensor and no door "
                         f"contact that is known by its kind or its name")
    kinds = {e: s.kind for e, s in known.items()}
    return sorted(at_home.signs(states, kinds, out)), known, out


def told(rhythm: Rhythm) -> dict[str, Any]:
    """The figures that a family needs."""
    best = next((r for r in rhythm.results if r.margin == rhythm.margin),
                None)
    found: dict[str, Any] = {"days": rhythm.days, "margin": rhythm.margin}
    if best is not None:
        plain = rhythm.plain(best.calls)
        found.update(
            tried_on_days=best.days, asked=best.asks,
            false_calls=best.calls,
            noticed_by_day=round(best.within_by_day(.5)),
            noticed_half=round(best.within(.5)),
            noticed_nine_in_ten=round(best.within(.9)),
            noticed_longest=round(best.delays[-1]),
            fixed_limit=round(plain.margin),
            fixed_by_day=round(plain.within_by_day(.5)),
            fixed_half=round(plain.within(.5)),
            fixed_nine_in_ten=round(plain.within(.9)))
    return found


def _check(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    signs, known, out = recorded(args.file, args.sensor, args.door)
    if not signs:
        raise AtlasError("nothing ever moved in what was recorded")
    rhythm = Rhythm(signs, signs[-1].at, Clock(), a_month=args.false_calls)
    found = told(rhythm)
    if args.html:
        args.html.write_text(as_page(rhythm, found, args.file.name),
                             encoding="utf-8")
    if args.json:
        print(json.dumps(found, indent=2))
        return 0
    print(f"{args.file.name}: {rhythm.days} whole days, {len(known)} sensors,"
          f" {len(signs):,} signs of life\n")
    print("  At       longest quiet so far   asked after")
    day = rhythm.clock.local(signs[-1].at)
    for hour in range(0, 24, 3):
        at = rhythm.clock.at(day, 0) + hour * HOUR
        print(f"  {hour:02}:00    {long(rhythm.usual(at)):<22}"
              f" {long(rhythm.limit(at))}")
    print()
    if "tried_on_days" not in found:
        print(_wrapped("There are too few days to try it on. With three "
                       "weeks, this says how well it would have done.", ""))
        return 0
    for line in _results(found):
        print(_wrapped(line))
    if not out:
        print(_wrapped("No door leads out: say which one does with --door, or "
                       "every time out looks like a long quiet."))
    if args.html:
        print(f"\nThe page is {args.html}")
    return 0


def _times(count: int) -> str:
    return {1: "once", 2: "twice"}.get(count, f"{count} times")


def _results(found: Mapping[str, Any]) -> list[str]:
    calls = found["false_calls"]
    return [
        f"Tried on {found['tried_on_days']} days, each time knowing only the "
        f"days before. The person would have been asked "
        f"{_times(found['asked'])}, and the family called for nothing "
        f"{_times(calls) if calls else 'not once'}, if nobody had answered "
        f"the question.",
        f"If somebody at home had stopped moving between 8 and 20 o'clock, "
        f"half of the time the family would have been called within "
        f"{long(found['noticed_by_day'])}. At any time of day or night: half "
        f"within {long(found['noticed_half'])}, 9 in 10 within "
        f"{long(found['noticed_nine_in_ten'])}, and all within "
        f"{long(found['noticed_longest'])}.",
        f"One fixed limit for the whole day, with as few calls for nothing, "
        f"would be {long(found['fixed_limit'])}, and would have "
        f"called within {long(found['fixed_by_day'])} by day, and within "
        f"{long(found['fixed_half'])} and {long(found['fixed_nine_in_ten'])} "
        f"at any time."]


def _sample(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    """A made-up home, in the form that Home Assistant's History saves."""
    if args.file.exists():
        raise AtlasError(f"{args.file} is there already")
    today = date.today()
    with open(args.file, "w", newline="", encoding="utf-8") as handle:
        write_csv(handle, made_up(3, today - timedelta(60), 60))
    print(f"A made-up home is in {args.file}. Try:\n\n"
          f"    wellcheck check {args.file} --door front_door")
    return 0


def write_csv(handle: Any, signs: Sequence[Sign]) -> None:
    rows = csv.writer(handle)
    rows.writerow(["entity_id", "state", "last_changed"])
    found = []
    for name in sorted({s.place for s in signs}):
        entity = "binary_sensor." + name.replace(" ", "_") + (
            "" if "door" in name else "_motion")
        found.append((signs[0].at - 1, entity, "off"))
        free = 0.0
        for sign in signs:
            if sign.place == name and sign.at > free:
                free = sign.at + 30
                found += [(sign.at, entity, "on"), (free, entity, "off")]
    for at, entity, state in sorted(found):
        when = datetime.fromtimestamp(at, timezone.utc)
        rows.writerow([entity, state, when.isoformat(
            timespec="milliseconds").replace("+00:00", "Z")])


# -- the settings -------------------------------------------------------------

def settings(folder: Path) -> dict[str, Any]:
    path = folder / "wellcheck.yaml"
    if not path.exists():
        raise AtlasError("nothing is set up yet: wellcheck setup")
    found = yaml.load(path.read_text(encoding="utf-8"))
    wanted = {"home": str, "address": str, "sensors": dict, "call": dict}
    may = {"doors": list, "falls": list, "ask": str, "daily": str,
           "pause": str, "false_calls_a_month": (int, float)}
    if not isinstance(found, dict):
        raise AtlasError(f"{path} does not hold settings")
    for name, kind in wanted.items():
        if not isinstance(found.get(name), kind) or not found[name]:
            raise AtlasError(f"{path}: {name} is missing, or not what it "
                             f"should be")
    for name, value in found.items():
        if name not in wanted and not isinstance(value, may.get(name, ())):
            raise AtlasError(f"{path}: {name} is not a setting, or not what "
                             f"it should be")
    return found


def household(found: Mapping[str, Any]) -> Household:
    return Household(found["home"], dict(found["sensors"]), found["call"],
                     found.get("doors", []), found.get("falls", []),
                     found.get("daily", ""),
                     float(found.get("false_calls_a_month", 1)))


def _setup(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    folder: Path = args.folder
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "wellcheck.yaml"
    if path.exists():
        raise AtlasError(f"{path} is there already. Change it with an "
                         f"editor, or take it away to begin again")
    address = ask("Address of Home Assistant "
                  "[http://homeassistant.local:8123]: ").strip() \
        or "http://homeassistant.local:8123"
    line = Live(address, at_home.token_from(folder))
    try:
        known = line.sensors()
        services = line.ask("get_services").get("notify", {})
        old = line.history(known, time.time() - 10 * DAY)
    finally:
        line.close()
    if not known:
        raise AtlasError("Home Assistant knows no motion sensor and no door "
                         "contact")
    moved: dict[str, int] = {}
    for state in old:
        moved[state.entity] = moved.get(state.entity, 0) + (
            state.state == "on")
    print("\nThese sensors show that somebody is there:")
    names = list(known)
    for n, entity in enumerate(names, 1):
        print(f"  {n:>2}  {known[entity].name[:34]:<35}"
              f"{known[entity].kind:<11}{moved.get(entity, 0)} times in ten "
              f"days")

    def several(question: str, all_: Sequence[str]) -> list[str]:
        text = ask(question).replace(",", " ").split()
        try:
            return [all_[int(t) - 1] for t in text if int(t) > 0]
        except (ValueError, IndexError):
            raise AtlasError(f"{' '.join(text)} is not a list of numbers "
                             f"from above") from None
    sensors = several("Which ones? Numbers, or Enter for all: ", names) \
        or names
    doors = several("Which of them are doors that lead out? ", names)
    phones = sorted(f"notify.{n}" for n in services if n not in (
        "send_message", "persistent_notification", "notify"))
    print("\nWho can be told:")
    for n, phone in enumerate(phones, 1):
        print(f"  {n:>2}  {phone}")
    call = {}
    for phone in several("Who is called, in this order? ", phones):
        plain = phone.partition(".")[2].removeprefix("mobile_app_").replace(
            "_", " ")
        call[ask(f"Whose is {phone}? [{plain}]: ").strip() or plain] = phone
    mine = several("Which is the phone of the person who lives there, if "
                   "they have one? ", phones)
    name = ask("What do you call that person? ").strip()
    made = {"home": name, "address": address,
            "sensors": {e: known[e].name for e in dict.fromkeys(
                [*sensors, *doors])},
            "doors": doors, "call": call, "ask": mine[0] if mine else "",
            "false_calls_a_month": 1}
    home = household(made)
    text = "".join(f"{key}: {json.dumps(value)}\n"
                   for key, value in made.items())
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    print(f"\nThis is for {name} to read and to answer, and for nobody "
          f"else.\n")
    print(_wrapped(CONSENT.format(call=", ".join(home.call)), ""))
    answer = ask(f"\n{name}, do you want this? Type yes: ").strip().lower()
    if answer != "yes":
        path.unlink()
        print("Then nothing is watched. The settings are gone again.")
        return 1
    agreed = ["watch"]
    when = ask(f"{name}, may your family get one word a day, that all is as "
               f"usual? They then notice if this program stops. A time such "
               f"as 09:30, or Enter for no: ").strip()
    if when:
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", when):
            path.unlink()
            raise AtlasError(f"{when!r} is not a time such as 09:30. Nothing "
                             f"is set up")
        agreed.append("daily")
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"daily: {json.dumps(when)}\n")
    watch = Watch(folder, home, lambda *_: None)
    watch.agree(time.time(), name, agreed)
    print(f"\nThe settings are in {path}. Now: wellcheck run")
    return 0


CONSENT = (
    "A program on this computer will notice when one of these sensors sees "
    "movement. It keeps where and when, for 120 days, on this computer, and "
    "begins with the ten days that Home Assistant remembers. When "
    "it has been quiet for much longer than usual, it asks you first, and "
    "then tells {call}. They are told since when it has been quiet and "
    "nothing else. You can pause it with \"wellcheck pause\" and end it with "
    "\"wellcheck stop\" at any time, and need no reason.")


# -- the watch ----------------------------------------------------------------

class Runner:
    """Holds the connection to Home Assistant, and feeds the watch."""

    def __init__(self, folder: Path, found: Mapping[str, Any], token: str,
                 clock: Clock | None = None,
                 now: Callable[[], float] = time.time):
        self.found, self.token, self.now = found, token, now
        self.home = household(found)
        self.line: Live | None = None
        self.last: dict[str, str] = {}
        self.kinds: dict[str, str] = {}
        self.switch = found.get("pause", "")
        self.names: dict[str, str] = {}
        self.watch = Watch(folder, self.home, self.tell, clock)

    def tell(self, who: str, title: str, text: str,
             buttons: Sequence[tuple[str, str]]) -> None:
        if who == PERSON:
            who = self.found.get("ask", "")
            if not who:
                raise AtlasError("nobody said how to ask the person")
        else:
            who = self.home.call[who]
        if who.startswith("https://") or who.startswith("http://"):
            at_home.post(who, title, text)
            return
        if self.line is None:
            raise NoHome("Home Assistant cannot be reached")
        self.line.call(who, {"title": title, "message": text, "data": {
            "actions": [{"action": f"WELLCHECK_{a}", "title": t}
                        for a, t in buttons],
            "ttl": 0, "priority": "high",
            "push": {"interruption-level": "time-sensitive"}}})

    def connect(self) -> None:
        line = Live(self.found["address"], self.token)
        try:
            self._begin(line)
        except AtlasError:
            line.close()
            self.line = None
            raise

    def _begin(self, line: Live) -> None:
        """Learn what happened meanwhile, and how it stands now."""
        known = line.sensors()
        self.kinds = {e: known[e].kind if e in known else "motion"
                      for e in self.home.sensors}
        line.listen()
        signs = self.watch.signs
        since = max(self.now() - 10 * DAY, signs[-1].at if signs else 0.0)
        self.watch.past(s for s in at_home.signs(
            line.history(self.home.sensors, since), self.kinds,
            self.home.doors) if s.at > since)
        self.line = line
        self.watch.connection(self.now(), True)
        there = set()
        for state in line.now([*self.home.sensors, *self.home.falls,
                               self.switch]):
            there.add(state.entity)
            self.last[state.entity] = state.state
            self.watch.sensor(self.now(), state.entity,
                              state.state not in at_home.BLIND)
        for entity in {*self.home.sensors, *self.home.falls} - there:
            self.watch.sensor(self.now(), entity, False)

    def _heard(self, state: State) -> None:
        before = self.last.get(state.entity)
        self.last[state.entity] = state.state
        if state.entity == self.switch and before != state.state:
            if state.state == "on":
                self.watch.pause(self.now(), self.home.name, DAY)
            elif state.state == "off" and self.watch.paused_until:
                self.watch.resume(self.now(), self.home.name)
            return
        self.watch.sensor(self.now(), state.entity,
                          state.state not in at_home.BLIND)
        if state.entity in self.home.falls:
            if state.state == "on" and before == "off":
                self.watch.fell(state.at, state.entity)
            return
        for sign in at_home.signs(
                [State(state.at, state.entity, before or ""), state],
                self.kinds, self.home.doors):
            self.watch.sign(sign)

    def step(self, wait: float = 5.0) -> None:
        """Listen for so long, and then look at the time."""
        try:
            if self.line is None:
                self.connect()
            assert self.line
            for kind, data in self.line.events(wait):
                if kind == "state_changed":
                    state = at_home.state_of(data)
                    if state is not None:
                        self._heard(state)
                elif kind == "mobile_app_notification_action":
                    self._pressed(data)
            # a line that is dead may look like one on which nobody speaks
            if time.monotonic() - self.line.heard > 60:
                self.line.alive()
        except NoHome as error:
            self._dropped(str(error))
        self.watch.tick(self.now())

    def asked(self) -> None:
        """What somebody typed at another terminal meanwhile."""
        path = self.watch.folder / "asked.json"
        if path.exists():
            found = json.loads(path.read_text(encoding="utf-8"))
            path.unlink()
            _do(self.watch, self.now(), found["verb"], found["hours"])

    def _pressed(self, data: Mapping[str, Any]) -> None:
        name, _, button = str(data.get("action", "")).partition("_")
        if name == "WELLCHECK":
            self.watch.answer(self.now(), button)

    def _dropped(self, why: str) -> None:
        if self.line is not None:
            self.line.close()
            print(f"{why}. Trying again.", flush=True)
        self.line = None
        self.watch.connection(self.now(), False)


def _run(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    found = settings(args.folder)
    token = at_home.token_from(args.folder)
    try:
        with _locked(args.folder / "running", 0):
            return _watching(Runner(args.folder, found, token), found)
    except AtlasError as error:
        if "held by another" in str(error):
            raise Refusal("it is running already") from None
        raise


def _watching(runner: Runner, found: Mapping[str, Any]) -> int:
    runner.watch.now = time.time()
    if "watch" not in runner.watch.consent:
        raise Refusal(f"{found['home']} has not agreed to this, or no longer "
                      f"does: wellcheck setup")
    print(f"Watching over {found['home']}. Ctrl+C ends it.", flush=True)
    try:
        while "watch" in runner.watch.consent:
            runner.step()
            runner.asked()
            if runner.line is None:
                time.sleep(10)
    finally:
        if runner.line is not None:
            runner.line.close()
    print("The consent was withdrawn. This ends here.")
    return 0


def _status(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    watch = Watch(args.folder, household(settings(args.folder)),
                  lambda *_: None)
    watch.now = now = time.time()
    name = watch.home.name
    if "watch" not in watch.consent:
        print(f"{name} has not agreed. Nothing is watched.")
        return 1
    watch.learn()
    last = watch.last()
    if watch.paused_until > now:
        print(f"Paused by {watch.paused_by} until "
              f"{watch._at(watch.paused_until)}.")
    if last is not None:
        print(f"Quiet since {watch._at(last.begin)}, for "
              f"{long(now - last.begin)}. A call would come after "
              f"{long(watch.limit(last))}.")
    print(f"{watch.rhythm.days} days are known." if watch.rhythm else
          f"Not known yet what is usual: {watch.why_not}. Until then a call "
          f"comes after 12 hours.")
    if watch.alarm:
        print(f"Called: {', '.join(w for w, _ in watch.alarm.called)}. "
              + (f"{watch.alarm.holder} looks after it."
                 if watch.alarm.holder else "Nobody has answered."))
    return 0


def _do(watch: Watch, now: float, verb: str, hours: float) -> None:
    if verb == "pause":
        watch.pause(now, watch.home.name, hours * HOUR)
    elif verb == "resume":
        watch.resume(now, watch.home.name)
    else:
        watch.withdraw(now, watch.home.name)
        watch.forget()


def _command(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    """Pause, resume or stop, whether it is running or not."""
    found = settings(args.folder)
    hours = float(getattr(args, "hours", 0) or 0)
    if args.verb == "pause" and not 0 < hours <= 14 * 24:
        raise Refusal("a pause has an end, at most 336 hours away")
    try:
        with _locked(args.folder / "running", 0):
            # it is not running, so nobody else has these files open
            runner = Runner(args.folder, found, "")
            _do(runner.watch, time.time(), args.verb, hours)
    except AtlasError as error:
        if "held by another" not in str(error):
            raise
        path = args.folder / "asked.json"
        new = path.with_suffix(".new")
        new.write_text(json.dumps({"verb": args.verb, "hours": hours}),
                       encoding="utf-8")
        new.replace(path)
        end = time.monotonic() + 60
        while path.exists():
            if time.monotonic() > end:
                raise AtlasError("the program that watches did not take it "
                                 "up. End it with Ctrl+C") from None
            time.sleep(.2)
    print({"pause": f"Paused for {hours:g} hours.",
           "resume": "The watch goes on.",
           "stop": "Nothing is watched any more, and what was recorded is "
                   "deleted."}[args.verb])
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wellcheck", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--folder", type=Path, default=FOLDER,
                        help="where settings and records are kept")
    verbs = parser.add_subparsers(dest="verb", required=True)

    def verb(name: str, words: str) -> argparse.ArgumentParser:
        return verbs.add_parser(name, help=words, description=words)
    one = verb("sample", "Write a made-up home to try this on.")
    one.add_argument("file", type=Path, nargs="?",
                     default=Path("history.csv"))
    two = verb("check", "Say how well this would have done on days that are "
                        "over.")
    two.add_argument("file", type=Path, help="home-assistant_v2.db, or a "
                     "file from Home Assistant's History page")
    two.add_argument("--door", action="append", default=[], metavar="SENSOR",
                     help="a door that leads out; a part of its name is "
                     "enough")
    two.add_argument("--sensor", action="append", default=[],
                     help="use only these")
    two.add_argument("--false-calls", type=float, default=1.0,
                     metavar="NUMBER", help="how many a month are bearable")
    two.add_argument("--html", type=Path, metavar="FILE")
    two.add_argument("--json", action="store_true")
    verb("setup", "Choose the sensors and who is called.")
    verb("run", "Watch, until it is stopped.")
    verb("status", "Say what is known now.")
    three = verb("pause", "Watch nothing and call nobody for some hours.")
    three.add_argument("hours", type=float)
    verb("resume", "End a pause.")
    verb("stop", "Withdraw the consent, and delete what was recorded.")
    return parser


def main(argv: list[str] | None = None,
         ask: Callable[[str], str] = ask_person) -> int:
    use_utf8_stdout()
    args = _parser().parse_args(argv)
    try:
        found: int = {"sample": _sample, "check": _check, "setup": _setup,
                      "run": _run, "status": _status}.get(
            args.verb, _command)(args, ask)
        return done(found)
    except KeyboardInterrupt:
        return 130
    except (AtlasError, OSError) as error:
        if reader_left(error):
            return GONE
        print(f"wellcheck: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
