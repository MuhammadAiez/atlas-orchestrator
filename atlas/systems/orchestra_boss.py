"""The boss: the one place that takes orders and has them done.

Whatever is said, typed in the terminal, or sent from a phone comes in through
``Boss.hear``, and nothing else starts work. It answers in one sentence that can
be read aloud. It says back what it understood before it does something that
cannot simply be taken back, and always if a model did the understanding.
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..errors import AtlasError, Refusal
from .orchestra_hall import Hall, Job
from .orchestra_plan import (FAILED, Known, Local, Step, Unclear, read_plan,
                             understand)
from .orchestra_work import LARGEST, Lines, photos, pictures

#: How long a "yes" may take.
MOMENT = 120.0
MOST_FOLDERS = 200
#: What is never done without a yes, however clear the sentence was.
GRAVE = ("undo", "run")


def _s(count: int, word: str) -> str:
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def words(steps: list[Step], made: int) -> str:
    """The plan as it is said back. ``made`` is how many files could be taken
    back."""
    said = []
    for step in steps:
        do, to = step["do"], step.get("to") or "every phone"
        if do == "photos":
            said.append(f"make the photos in {step['folder']} smaller, "
                        f"{step['longest']:,} pixels at most, as copies")
        elif do == "say":
            said.append(f"say on {to}: {step['text']}")
        elif do == "remind":
            said.append(f"in {_s(step['minutes'], 'minute')} say on {to}: "
                        f"{step['text']}")
        elif do == "run":
            said.append(f"run {step['program']} over {step['list']}")
        else:
            said.append({"status": "tell how far it is",
                         "stop": "stop the work"}.get(do) or
                        f"delete the {_s(made, 'file')} that the last work "
                        "made")
    return "; then ".join(said)


@dataclass
class House:
    """What there is on this computer to work on."""

    root: Path | None = None
    out: Path | None = None
    programs: Path | None = None

    def folders(self) -> dict[str, Path]:
        """Each folder that has photos in it, by the name to say."""
        if self.root is None:
            return {}
        found = {}
        for path in pictures(self.root):
            folder = path.parent
            name = folder.relative_to(self.root).as_posix() \
                if folder != self.root else self.root.resolve().name
            if name and name.isprintable():
                found.setdefault(name, folder)
            if len(found) >= MOST_FOLDERS:
                break
        return found

    def files(self, end: str) -> dict[str, Path]:
        return {p.name: p for p in sorted(self.programs.glob(f"*{end}"))
                if p.is_file() and p.name.isprintable()} \
            if self.programs else {}

    def small(self, folder: Path) -> Path:
        """Where the small photos go: next to the originals, never among them.
        """
        assert self.root is not None
        root = self.root.resolve()
        out = self.out or root.with_name(f"{root.name} (small)")
        return out / folder.resolve().relative_to(root)


@dataclass
class Made:
    """What the last work made, to be able to take it back."""

    files: dict[Path, tuple[int, int]] = field(default_factory=dict)

    def add(self, path: Path) -> None:
        was = path.stat()
        self.files[path] = was.st_size, was.st_mtime_ns

    def undo(self) -> tuple[int, int]:
        """Delete it, except what somebody has changed since."""
        gone = kept = 0
        for path, (size, when) in self.files.items():
            try:
                was = path.stat()
                if (was.st_size, was.st_mtime_ns) != (size, when):
                    kept += 1
                    continue
                path.unlink()
                gone += 1
            except FileNotFoundError:
                pass
        self.files.clear()
        return gone, kept


@dataclass
class Later:
    when: float
    to: str
    text: str


class Boss:
    """Takes the orders, one after the other."""

    def __init__(self, hall: Hall, house: House, model: Local | None = None,
                 now: Callable[[], float] = time.monotonic,
                 print_: Callable[[str], None] = lambda text: None):
        self.hall, self.house, self.model = hall, house, model
        self.now, self.print = now, print_
        self.asked: tuple[list[Step], str, float] | None = None
        self.queue: list[Step] = []
        self.later: list[Later] = []
        self.made = Made()
        #: What the owner said yes to, until it is done.
        self.yes: list[Step] = []
        self.do: Callable[[Step], str] = self.act
        self.log: list[tuple[str, str, str]] = []   # who, said, answered
        self.busy = False
        self.warned = False                 # that a next stop drops reminders
        self.lock = threading.RLock()
        self.wake = threading.Condition(self.lock)
        self.closed = False
        hall.hear = self.hear
        self.hand = threading.Thread(target=self._work, daemon=True)
        self.hand.start()

    def known(self) -> Known:
        with self.hall.lock:
            phones = tuple(sorted(p.name for p in self.hall.players.values()))
        return Known(tuple(self.house.folders()), phones,
                     tuple(self.house.files(".js")),
                     tuple(self.house.files(".txt")))

    # -- the one way in ---------------------------------------------------

    def hear(self, text: str, who: str = "the laptop") -> str:
        """Take an order, and answer it in words to be spoken."""
        with self.lock:
            try:
                answer = self._hear(text, who)
            except (AtlasError, OSError) as exc:
                answer = str(exc)
            self.log.append((who, text, answer))
            del self.log[:-1000]
        return answer

    def _hear(self, text: str, who: str) -> str:
        said = " ".join(re.sub(r"[^\w' ]+", " ", text.lower()).split())
        if self.asked:
            steps, by, until = self.asked
            if self.now() > until:
                self.asked = None
            elif re.fullmatch(r"(?:yes|yeah|yep|ok|okay|do it|go|go ahead|"
                              r"correct|right|sure)(?: please)?", said):
                if by != who:
                    return f"{by} was asked, and has to answer."
                self.asked = None
                self.yes += [s for s in steps if s["do"] in GRAVE]
                return self._begin(steps)
            elif re.fullmatch(r"(?:no|nope|don't|do not|wrong|never mind)"
                              r"(?: .{0,40})?", said):
                self.asked = None
                return "Good, nothing was done."
        # any other sentence takes the place of the one that was asked about
        self.asked = None
        known = self.known()
        try:
            steps = understand(text, known)
            sure = bool(steps)
            if not steps and self.model:
                steps = understand(text, known, self.model)
        except Unclear as exc:
            return str(exc)
        if [s["do"] for s in steps] != ["stop"]:
            self.warned = False
        # Whoever made it, it is written down as JSON and read again strictly.
        steps = read_plan(json.dumps({"steps": steps}), known.form())
        if not steps:
            return FAILED
        if not sure or any(s["do"] in GRAVE for s in steps):
            self.asked = steps, who, self.now() + MOMENT
            return f"I understood: {self.words(steps)}. Yes or no?"
        return self._begin(steps)

    def words(self, steps: list[Step]) -> str:
        return words(steps, len(self.made.files))

    # -- doing it ---------------------------------------------------------

    def _begin(self, steps: list[Step]) -> str:
        answers = []
        for n, step in enumerate(steps):
            if step["do"] in ("stop", "status"):    # these never wait
                answers.append(self.stop() if step["do"] == "stop"
                               else self.status())
            else:
                answers.append(self._promise(step))
                if step["do"] == "remind":  # its minutes begin now
                    self.later.append(Later(self.now() + 60 * step["minutes"],
                                            step["to"], step["text"]))
                else:
                    self.queue.append(step)
                self.wake.notify_all()
        return " ".join(answers)

    def _promise(self, step: Step) -> str:
        if step["do"] == "photos":
            few = "" if self.hall.players else \
                " No phone is here yet. Scan the code with one."
            return f"The photos in {step['folder']} are on their way.{few}"
        if step["do"] == "remind":
            return f"I will say it in {_s(step['minutes'], 'minute')}."
        return {"say": "I will say it.", "run": "It is running.",
                "undo": "I am taking it back."}[step["do"]]

    def stop(self) -> str:
        """End the work. Reminders are not work: they go only with a second
        "stop" right after the first, since somebody may count on one."""
        with self.lock:
            waiting, left = len(self.queue), len(self.later)
            self.queue.clear()
            self.yes.clear()
            busy = self.hall.stop_work() or waiting
            if self.warned and not busy:
                self.later.clear()
                self.warned = False
                return f"{_s(left, 'reminder')} dropped."
            self.warned = left > 0
        said = "Stopped." if busy else "Nothing was running."
        if waiting:
            said += f" {_s(waiting, 'order')} that waited " \
                    f"{'is' if waiting == 1 else 'are'} dropped, too."
        if left:
            said += f" {_s(left, 'reminder')} " \
                    f"{'stays' if left == 1 else 'stay'}. Say stop again to " \
                    "drop that, too."
        return said

    def status(self) -> str:
        with self.hall.lock:
            job, here = self.hall.job, len(self.hall.players)
            said = f"{_s(here, 'phone')} {'is' if here == 1 else 'are'} here."
            if job is None or job.over.is_set():
                return f"{said} No work is running."
            able = [p for p in self.hall.players.values()
                    if p.may(job.need) and p.ident not in job.banned]
            rests = [p.name for p in able if p.rests()]
            return (f"{said} {job.done:,} of {len(job.pieces):,} pieces are "
                    "done." + (" None of the phones can do this work."
                               if here and not able else "")
                    + (f" {' and '.join(rests)} "
                       f"{'rests' if len(rests) == 1 else 'rest'}, with a low "
                       "battery." if rests else ""))

    def _work(self) -> None:
        """One order after the other, and the reminders between them."""
        while True:
            with self.lock:
                if self.closed:
                    return
                now = self.now()
                due = [r for r in self.later if r.when <= now]
                step = self.queue.pop(0) if self.queue and not due else None
                if not due and step is None:
                    self.busy = False
                    self.wake.wait(min([.5] + [r.when - now
                                               for r in self.later]))
                    continue
                self.busy = True
            for one in due:
                self._speak(one)
            if step:
                try:
                    said = self.do(step)
                except (AtlasError, OSError) as exc:
                    said = str(exc)
                if said:
                    self.print(said)
                    self.hall.tell(said)

    def _speak(self, one: Later) -> None:
        """Say it. If that phone is gone, all the others do."""
        try:
            heard = self.hall.say(one.text, one.to)
        except Refusal:
            heard = self.hall.say(f"For {one.to}: {one.text}")
        with self.lock:
            if heard:
                self.later = [r for r in self.later if r is not one]
                self.print(f"Said on {', '.join(heard)}: {one.text}")
            elif one in self.later:         # nobody is here to say it
                one.when = self.now() + 2.0

    def agreed(self, step: Step) -> bool:
        """Whether the owner said yes to this. Each yes is for one time."""
        if step in self.yes:
            self.yes.remove(step)
            return True
        return False

    def act(self, step: Step) -> str:
        """Do one step, and say how it went."""
        do = step["do"]
        if do in GRAVE and not self.agreed(step):
            raise Refusal(f"nobody said yes to {self.words([step])}")
        if do == "say":
            with self.lock:
                self.later.append(Later(self.now(), step["to"], step["text"]))
            return ""
        if do == "undo":
            gone, kept = self.made.undo()
            if not gone and not kept:
                return "There is nothing to take back."
            return f"{_s(gone, 'file')} deleted." + (
                f" {_s(kept, 'file')} stayed, changed since." if kept else "")
        if do == "photos":
            return self.shrink(step)
        return self.run(step)

    def shrink(self, step: Step, folder: Path | None = None,
               out: Path | None = None) -> str:
        folder = folder or self.house.folders()[step["folder"]]
        job = photos(folder, out or self.house.small(folder), step["longest"],
                     step["type"])
        before = sum(p.item[0].stat().st_size for p in job.pieces)
        self.go(job, lambda piece: piece.item[1])
        after = sum(size for size, _ in self.made.files.values())
        skipped = job.about["skipped"]
        if not job.pieces and not skipped:
            return f"There are no photos in {folder.name}."
        said = [f"{_s(job.done, 'photo')} {'is' if job.done == 1 else 'are'} "
                "done" + (f", {_mb(before)} became {_mb(after)}."
                          if job.done else ".")]
        if skipped:
            said.append(f"{_s(len(skipped), 'photo')} "
                        f"{'was' if len(skipped) == 1 else 'were'} there "
                        f"already, or over {LARGEST >> 20} MB.")
        if job.lost:
            names = {p.ident: p.item[0].name for p in job.pieces}
            lost = [names[i] for i in list(job.lost)[:3]]
            said.append(f"{_s(len(job.lost), 'photo')} could not be done: "
                        f"{', '.join(lost)}"
                        + (" and others." if len(job.lost) > 3 else "."))
        return " ".join(said)

    def run(self, step: Step, program: Path | None = None,
            data: Path | None = None, out: Path | None = None) -> str:
        program = program or self.house.files(".js")[step["program"]]
        data = data or self.house.files(".txt")[step["list"]]
        lines = Lines(program.read_text(encoding="utf-8"),
                      data.read_text(encoding="utf-8").splitlines())
        out = out or data.with_name(f"{program.stem}-{data.stem}.out")
        self.go(lines.job, None)
        found = lines.answers()
        there = [a for a in found if a is not None]
        if there:
            out.write_text("".join(f"{'' if a is None else _line(a)}\n"
                                   for a in found), encoding="utf-8")
            self.made.add(out)
        said = f"{len(there):,} of {_s(len(found), 'line')} are done" + (
            f", in {out.name}." if there else ".")
        if len(there) < len(found) and lines.unlike:
            said += " Phones did not agree on the others."
        elif lines.job.lost:
            said += f" It said: {next(iter(lines.job.lost.values()))}."
        if lines.wrong:
            said += (f" {_s(len(lines.wrong), 'phone')} gave wrong answers and "
                     f"{'was' if len(lines.wrong) == 1 else 'were'} left out.")
        return said

    def go(self, job: Job, made: Callable[[Any], Path] | None) -> None:
        """Have the phones do it, and remember what came of it."""
        self.made = mine = Made()
        keep = job.keep

        def kept(piece: Any, data: bytes, by: str) -> Any:
            more = keep(piece, data, by)
            if made:
                mine.add(made(piece))
            return more
        job.keep = kept
        self.hall.start(job)
        while not job.over.wait(.2):
            if self.closed:
                self.hall.stop_work()
            with self.lock:                 # a reminder does not wait for it
                due = [r for r in self.later if r.when <= self.now()]
            for one in due:
                self._speak(one)

    def idle(self) -> bool:
        with self.lock:
            return not self.queue and not self.busy

    def close(self) -> None:
        with self.lock:
            self.closed = True
            self.wake.notify_all()
        self.hand.join(timeout=5)


def _line(answer: str) -> str:
    """One answer is one line, or the lines would no longer match."""
    return " ".join(answer.splitlines())


def _mb(size: int) -> str:
    return f"{size / 1e6:,.1f} MB" if size < 1e8 else f"{size / 1e6:,.0f} MB"


__all__ = ["Boss", "House", "Later", "Made", "words"]
