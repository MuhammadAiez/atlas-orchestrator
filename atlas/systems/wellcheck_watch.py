"""What happens when it has been quiet for too long.

First the person is asked, at home. Anything that moves is an answer. If
nothing does, the family is called, one after another, until somebody says
that they are looking after it, and nobody can switch that off but a person.

``Watch`` holds no clock and no connection: it is told what happened and what
time it is, and it says whom to tell. So a day can be tried in a second.

Two things it does not leave unsaid:

* **That it cannot see.** A dead battery and a well person look the same from
  far away. When sensors or the connection are gone, that is said, and it is
  never taken for quiet.
* **That it is there.** Without the consent of the person who lives there it
  does nothing, and they can pause or end it.
"""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from ..errors import AtlasError, Refusal
from ..redact import Redactor
from .agentgate_audit import AuditLog
from .wellcheck_rhythm import (ANSWER, BACK, DAY, HOUR, MINUTE,
                               REMEMBERED, TRIED, Clock, Quiet, Rhythm,
                               Sign, TooFewDays, moving, quiets)

#: Who looks after it is asked again if nothing has moved for so long.
AGAIN = 60 * MINUTE
#: Without a connection for so long, nothing is seen any more.
BLIND = 15 * MINUTE
#: One sensor may be gone for so long before that is said.
GONE = 6 * HOUR
#: Until the home is known, so much quiet is too much.
UNKNOWN = 12 * HOUR
LONGEST_PAUSE = 14 * DAY

#: tell(to whom, title, text, buttons): raises if it does not arrive
Tell = Callable[[str, str, str, Sequence[tuple[str, str]]], None]
PERSON = "the person"


def long(seconds: float) -> str:
    """2h05, or 40 minutes."""
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{minutes} minutes" if minutes != 1 else "1 minute"
    return f"{minutes // 60}h{minutes % 60:02}"


@dataclass
class Household:
    """Whose home it is, what is listened to, and who is called."""

    name: str
    sensors: dict[str, str]             # entity and what people call it
    call: dict[str, str]                # who is called, and at what address
    doors: list[str] = field(default_factory=list)
    falls: list[str] = field(default_factory=list)
    daily: str = ""                     # a time such as 09:30
    a_month: float = 1.0

    def __post_init__(self) -> None:
        self.complete()

    def complete(self) -> None:
        """Refuse a home that could not be looked after."""
        if not self.call:
            raise AtlasError("somebody has to be called: without that, this "
                             "would only look on")
        if not self.sensors:
            raise AtlasError("there is no sensor to listen to")
        unknown = set(self.doors) - set(self.sensors)
        if unknown:
            raise AtlasError(f"{', '.join(sorted(unknown))}: a door out has "
                             f"to be one of the sensors")


@dataclass
class Alarm:
    kind: str                   # "quiet", "out" or "fall"
    since: float                # when it last moved
    asked: float
    ident: str = field(default_factory=lambda: secrets.token_hex(4))
    called: list[tuple[str, float]] = field(default_factory=list)
    holder: str = ""            # who looks after it
    held: float = 0.0


class Book:
    """Where the watch writes down what it has to remember."""

    def __init__(self, folder: Path):
        folder.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            folder.chmod(0o700)
        self.folder = folder
        self.path = folder / "signs.jsonl"

    def signs(self) -> list[Sign]:
        found = []
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                try:
                    at, place, door = json.loads(line)
                except ValueError:
                    continue            # the power went while it was written
                found.append(Sign(at, place, door))
        return sorted(found)

    def add(self, sign: Sign) -> None:
        with open(self.path, "a", encoding="utf-8", newline="\n",
                  opener=_mine) as handle:
            handle.write(as_line(sign))

    def replace(self, signs: Iterable[Sign]) -> None:
        written(self.path, "".join(map(as_line, signs)).encode())

    def forget(self) -> None:
        self.path.unlink(missing_ok=True)

    def state(self) -> dict[str, Any]:
        path = self.folder / "state.json"
        return json.loads(path.read_text(encoding="utf-8")) \
            if path.exists() else {}

    def keep(self, state: dict[str, Any]) -> None:
        written(self.folder / "state.json",
                json.dumps(state, indent=1).encode())

    def about(self, more: dict[str, Any]) -> dict[str, Any]:
        """What goes into the log beside what happened."""
        return more


class Watch:
    def __init__(self, folder: Path | Book, home: Household, tell: Tell,
                 clock: Clock | None = None):
        self.book = folder if isinstance(folder, Book) else Book(folder)
        self.folder, self.home, self.tell = self.book.folder, home, tell
        self.clock = clock or Clock()
        self.now = 0.0
        self.log = AuditLog(self.folder / "log.jsonl", Redactor(),
                            lambda: self.now)
        self.signs: list[Sign] = []
        self.rhythm: Rhythm | None = None
        self.why_not = "nothing has been learned yet"
        self.alarm: Alarm | None = None
        self.consent: list[str] = []
        self.paused_until = 0.0
        self.paused_by = ""
        self.lost_since = 0.0           # when the connection went
        self.gone: dict[str, float] = {}
        self.said: list[str] = []       # what it cannot see, once told
        self.learned = self.daily = ""  # the days on which it did
        self.unseen: list[tuple[float, float]] = []
        self.began = 0.0                # before that nothing was watched
        self._load()

    # -- what is kept -----------------------------------------------------

    KEPT = ("consent", "paused_until", "paused_by", "said", "daily",
            "unseen", "began")

    def _load(self) -> None:
        kept = self.book.state()
        if kept:
            for name in self.KEPT:
                setattr(self, name, kept[name])
            self.unseen = [(a, b) for a, b in self.unseen]
            if kept["alarm"]:
                self.alarm = Alarm(**{**kept["alarm"], "called": [
                    (w, at) for w, at in kept["alarm"]["called"]]})
        self.signs = self.book.signs()

    def _keep(self) -> None:
        kept = {name: getattr(self, name) for name in self.KEPT}
        kept["alarm"] = vars(self.alarm) if self.alarm else None
        self.book.keep(kept)

    def _note(self, what: str, **more: Any) -> None:
        self.log.add(what=what, **self.book.about(more))
        self._keep()

    # -- consent ----------------------------------------------------------

    def agree(self, now: float, name: str, to: Iterable[str]) -> None:
        """The person who lives there agrees, to each thing by its name."""
        wanted = list(to)
        if unknown := set(wanted) - {"watch", "daily"}:
            raise Refusal(f"nobody can agree to {', '.join(unknown)}")
        self.now = now
        if "watch" not in self.consent:
            self.began = now
        self.consent = sorted({*self.consent, *wanted})
        self._note("consent given", by=name, to=wanted)

    def withdraw(self, now: float, name: str, to: Iterable[str] = (),
                 ) -> None:
        self.now = now
        ended = list(to) or list(self.consent)
        self.consent = [c for c in self.consent if c not in ended]
        if "watch" in ended:
            self.alarm = None
        self._note("consent withdrawn", by=name, to=ended)

    def pause(self, now: float, name: str, seconds: float) -> None:
        """Nothing is written down and nobody is called for so long. The
        family is told that it is so, and by whom."""
        self.now = now
        if not 0 < seconds <= LONGEST_PAUSE:
            raise Refusal("a pause has an end, at most two weeks away")
        self.missed(now, now + seconds)
        self.paused_until, self.paused_by = now + seconds, name
        self.alarm = None
        self._note("paused", by=name, until=self._at(self.paused_until))
        self._all("Paused", f"{name} has paused the watch at "
                            f"{self.home.name}'s home until "
                            f"{self._at(self.paused_until)}. Nobody will be "
                            f"called before that.")

    def resume(self, now: float, name: str) -> None:
        self.now = now
        self._over()
        self._note("goes on", by=name)

    def _over(self) -> None:
        """The end of a pause. What it was like meanwhile is not known."""
        self.unseen = [(a, min(b, self.now)) for a, b in self.unseen]
        self.began, self.paused_until = self.now, 0.0

    def missed(self, begin: float, end: float) -> None:
        """Nobody saw what happened between the two."""
        self.unseen = [u for u in self.unseen if u[1] > begin - (
            REMEMBERED + TRIED) * DAY] + [(begin, end)]

    @property
    def watching(self) -> bool:
        return "watch" in self.consent and self.now >= self.paused_until

    # -- what is told -----------------------------------------------------

    def _at(self, at: float) -> str:
        when = self.clock.local(at)
        today = self.clock.local(self.now).date()
        text = f"{when:%H:%M}"
        if when.date() == today - timedelta(1):
            return f"{text} yesterday"
        return text if when.date() == today else f"{text} on {when:%d %B}"

    def _tell(self, who: str, title: str, text: str,
              buttons: Sequence[tuple[str, str]] = ()) -> bool:
        try:
            self.tell(who, title, text, buttons)
        except AtlasError as error:
            self._note("did not arrive", to=who, title=title,
                       why=str(error))
            return False
        self._note("told", to=who, title=title, text=text)
        return True

    def _all(self, title: str, text: str) -> bool:
        return any([self._tell(who, title, text)
                    for who in self.home.call])

    # -- what happens -----------------------------------------------------

    def connection(self, now: float, there: bool) -> None:
        self.now = now
        if there:
            if self.lost_since and now - self.lost_since >= BLIND:
                self.missed(self.lost_since, now)
            self.lost_since = 0.0
        else:
            self.lost_since = self.lost_since or now

    def sensor(self, now: float, entity: str, there: bool) -> None:
        if entity in self.home.sensors or entity in self.home.falls:
            if there:
                self.gone.pop(entity, None)
            else:
                self.gone.setdefault(entity, now)

    def sign(self, sign: Sign) -> None:
        """Something moved."""
        self.now = max(self.now, sign.at)
        if not self.watching or self.signs and sign <= self.signs[-1]:
            return
        self.signs.append(sign)
        self.book.add(sign)
        alarm = self.alarm
        if alarm is None or alarm.kind == "fall" or sign.at <= alarm.asked:
            return              # after a fall, only a person says it is well
        if alarm.called and not self._somebody(alarm):
            return
        self.alarm = None
        place = self.home.sensors.get(sign.place, sign.place)
        self._note("moved again", place=place)
        for who in dict.fromkeys(w for w, _ in alarm.called):
            self._tell(who, f"{self.home.name}: movement again",
                       f"{place}, at {self._at(sign.at)}. The call of "
                       f"{self._at(alarm.asked)} is over.")

    def past(self, signs: Iterable[Sign]) -> None:
        """What happened while this did not run, written down at once. The
        last of it is taken as if it came now, since it may end a call."""
        if not self.watching:
            return
        after = self.signs[-1] if self.signs else None
        new = sorted(s for s in signs if after is None or s > after)
        if len(new) > 50:
            self.signs += new[:-50]
            self.book.replace(self.signs)
        for sign in new[-50:]:
            self.sign(sign)

    def _somebody(self, alarm: Alarm) -> bool:
        """Once the family is called, one sensor that saw something once does
        not end it: that happens in empty homes too. It takes two places, or
        three minutes."""
        lately = [s for s in self.signs[-50:] if s.at > max(
            alarm.asked, self.now - BACK)]
        return len({s.place for s in lately}) > 1 or moving(lately, 3)

    def fell(self, now: float, entity: str) -> None:
        """A sensor that is made for it says that somebody fell. Nobody waits
        for an answer then."""
        self.now = now
        if not self.watching or self.alarm and self.alarm.kind == "fall":
            return
        self.alarm = Alarm("fall", now, now)
        self._note("a fall", by=entity)
        self._ask("It looks as if you fell. Your family is being called.")
        self._call()

    def _buttons(self, alarm: Alarm, who: str) -> list[tuple[str, str]]:
        """Each person has buttons of their own, which say who pressed."""
        if who == PERSON:
            return [(f"WELL_{alarm.ident}_0", "I am well")]
        n = list(self.home.call).index(who) + 1
        return [(f"SEEN_{alarm.ident}_{n}", "I am looking after it"),
                (f"WELL_{alarm.ident}_{n}", "All is well")]

    def answer(self, now: float, button: str) -> bool:
        """Somebody pressed a button. An old one does nothing."""
        self.now = now
        alarm = self.alarm
        if alarm is None:
            return False
        for who in (PERSON, *self.home.call):
            if button in (b for b, _ in self._buttons(alarm, who)):
                break
        else:
            return False
        well = button.startswith("WELL")
        if who == PERSON:
            who = self.home.name
        if well:
            self.alarm = None
            self._note("all is well", by=who)
            words = "says that all is well"
        else:
            alarm.holder, alarm.held = who, now
            self._note("looks after it", by=who)
            words = "is looking after it"
        for other in dict.fromkeys(w for w, _ in alarm.called):
            self._tell(other, f"{self.home.name}: {who} {words}",
                       "Nobody else is called for now.")
        return True

    def tick(self, now: float) -> None:
        """Time has passed. To be called every minute or so."""
        self.now = now
        if "watch" not in self.consent:
            return
        if self.paused_until:
            if now < self.paused_until:
                return
            self._note("the pause is over", by=self.paused_by)
            self._over()
        self._learn()
        self._sight()
        if self.alarm:
            self._go_on()
        elif not self.blind:
            self._look()
        self._word()

    # -- the parts of a tick ----------------------------------------------

    @property
    def blind(self) -> bool:
        """Is there nothing that could show movement?"""
        return bool(self.lost_since) or \
            all(e in self.gone for e in self.home.sensors)

    def forget(self) -> None:
        """What was seen in the home is deleted. The log of who agreed and
        who was called stays."""
        self.signs, self.unseen, self.alarm = [], [], None
        self.rhythm, self.learned = None, ""
        self.book.forget()
        self._note("what was recorded is deleted")

    def _learn(self) -> None:
        """Once a day, from the days that are over."""
        today = f"{self.clock.local(self.now):%Y-%m-%d}"
        if self.learned == today or not self.signs:
            return
        self.learned = today
        since = self.now - (REMEMBERED + TRIED) * DAY
        if self.signs[0].at < since:
            self.signs = [s for s in self.signs if s.at >= since]
            self.book.replace(self.signs)
        self.learn()

    def learn(self) -> None:
        try:
            self.rhythm = Rhythm(self.signs, self.now, self.clock,
                                 a_month=self.home.a_month,
                                 unseen=self.unseen)
        except TooFewDays as error:
            self.why_not = str(error)

    def _sight(self) -> None:
        """What it cannot see is said, once, and that it can again."""
        lost = []
        if self.lost_since and self.now - self.lost_since >= BLIND:
            lost.append("Home Assistant")
        else:
            lost = [self.home.sensors.get(e, e)
                    for e, since in sorted(self.gone.items())
                    if self.now - since >= (BLIND if self.blind else GONE)]
        if lost == self.said:
            return
        new = [name for name in lost if name not in self.said]
        back = [name for name in self.said if name not in lost]
        blind = self.blind and bool(lost)
        text = (f"Not heard from: {', '.join(new)}. " if new else "") + (
            f"Heard from again: {', '.join(back)}. " if back else "")
        text += (f"It cannot be seen whether {self.home.name} is well until "
                 f"that is put right." if blind else
                 "The watch goes on." if not lost else
                 "The watch goes on with the others.")
        if self._all(f"{self.home.name}: "
                     f"{'nothing can be seen' if blind else 'the sensors'}",
                     text):
            self.said = lost
            self._keep()

    def last(self) -> Quiet | None:
        """The quiet that goes on now."""
        if not self.signs:
            return None
        # Home Assistant's clock may be a little ahead of this one
        recent = quiets(self.signs[-50:], max(self.now, self.signs[-1].at))
        found = recent[-1]
        return found if found.begin >= self.began else Quiet(
            self.began, found.end, found.out)

    def limit(self, quiet: Quiet) -> float:
        if self.rhythm is None:
            return float(UNKNOWN if not quiet.out else 2 * UNKNOWN)
        return self.rhythm.limit(self.now, quiet.out)

    def _look(self) -> None:
        quiet = self.last()
        if quiet is None:
            return
        limit = self.limit(quiet)
        if self.now - quiet.begin <= limit:
            return
        self.alarm = Alarm("out" if quiet.out else "quiet", quiet.begin,
                           self.now)
        self._note("quiet for too long", since=self._at(quiet.begin),
                   limit=long(limit), out=quiet.out)
        self._ask("Nothing has moved for a while. Moving about is answer "
                  "enough.")

    def _ask(self, text: str) -> None:
        assert self.alarm
        self._tell(PERSON, "Are you all right?", text,
                   self._buttons(self.alarm, PERSON))

    def _go_on(self) -> None:
        alarm = self.alarm
        assert alarm
        if alarm.holder:
            if self.now - alarm.held < AGAIN:
                return
            self._note("still nothing", held_by=alarm.holder)
            alarm.holder = ""
            self._call()
        elif self.now - (alarm.called[-1][1] if alarm.called
                         else alarm.asked) >= ANSWER:
            self._call()

    def _call(self) -> None:
        """Call the next of the family, and at once the one after if it does
        not arrive. After the last it begins again."""
        alarm = self.alarm
        assert alarm
        title, text = self._words(alarm)
        people = list(self.home.call)
        for _ in people:
            who = people[len(alarm.called) % len(people)]
            alarm.called.append((who, self.now))
            if self._tell(who, title, text, self._buttons(alarm, who)):
                break

    def _words(self, alarm: Alarm) -> tuple[str, str]:
        name = self.home.name
        if alarm.kind == "fall":
            return (f"{name} may have fallen",
                    f"The sensor said so at {self._at(alarm.since)}. Ring "
                    f"now, and go there or send help if nobody answers.")
        for_ = long(self.now - alarm.since)
        usual = ""
        if self.rhythm:
            usual = " At this time of day it was never more than " + long(
                self.rhythm.usual(self.now, alarm.kind == "out")) + \
                " in the last weeks."
        if alarm.kind == "out":
            return (f"{name} is not back",
                    f"Out since {self._at(alarm.since)}, for {for_}.{usual} "
                    f"Please ring.")
        return (f"{name}: nothing has moved for {for_}",
                f"The last movement was at {self._at(alarm.since)}.{usual} "
                f"{name} was asked at {self._at(alarm.asked)} and nothing "
                f"moved. Please ring, and go there or send somebody if "
                f"nobody answers.")

    def _word(self) -> None:
        """If it was agreed to: one word a day, so that a day without it
        shows that this program has stopped."""
        when = self.clock.local(self.now)
        today = f"{when:%Y-%m-%d}"
        if not self.home.daily or "daily" not in self.consent \
                or self.daily == today or f"{when:%H:%M}" < self.home.daily \
                or self.alarm or self.blind:
            return
        self.daily = today
        self._all(f"{self.home.name}: as usual",
                  "If this word does not come one day, the watch has "
                  "stopped.")


def _mine(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)


def as_line(sign: Sign) -> str:
    return json.dumps([round(sign.at, 1), sign.place, sign.door]) + "\n"


def written(path: Path, data: bytes) -> None:
    """The whole of it or nothing, for its owner alone."""
    new = path.with_suffix(".new")
    with open(new, "wb", opener=_mine) as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(new, path)
