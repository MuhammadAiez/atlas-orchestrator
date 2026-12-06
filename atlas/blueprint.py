"""Outcomes declared before a run, and held or not by it.

Every runnable system ends by printing how many of its declared outcomes
held. That number was the weakest thing in the project, because it was
whatever happened to run:

    $ # with one scene's seven checks silenced
    all 22 blueprint checks held
    $ echo $?
    0

Twenty-nine outcomes became twenty-two, one of the four governance rules went
undemonstrated, and the run still exited 0 and called itself green. The
catalogue would go on reporting 4 of 4 rules enforced. That is the exact
failure this project exists to catch, in its own harness.

So the blueprint is declared first and checked against afterwards:

    bp = Blueprint("Blueprint outcomes")
    bp.declare("the gate refuses an unapproved write")
    ...
    bp.hold("the gate refuses an unapproved write", refused, "PolicyDenied")
    return bp.report()

Three things are then mechanisms rather than conventions:

* An outcome held but never declared raises. A check appended after seeing
  the result is not an expectation, it is a description.
* An outcome held twice raises - the second would overwrite the first, and a
  loop that reuses a name hides every iteration but one.
* An outcome declared and never reached **fails the run**. A check that did
  not run is not a check that passed, and this is the one the old code got
  wrong.

``CONTRIBUTING.md`` asked implementations to declare outcomes up front and
exit non-zero on a mismatch. It was a request. This makes it a type.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from .console import RULE
from .errors import BlueprintBroken

__all__ = ["Blueprint", "Outcome"]

#: What a declared-but-unreached outcome is reported as. Not "FAIL", because
#: the system did not fail the check - the run never put the question.
NOT_REACHED = "gone"


@dataclass(frozen=True)
class Outcome:
    """One declared outcome, once the run has answered it."""

    name: str
    held: bool
    detail: str = ""


class Blueprint:
    """The outcomes a run promises, and the verdict on each.

    ``width`` only pads the printed name column; it has no effect on the
    verdict, so a system with long outcome names cannot widen its way to a
    pass.
    """

    def __init__(self, title: str = "Blueprint outcomes", *, width: int = 58):
        self.title = title
        self.width = width
        self._declared: list[str] = []
        self._answers: dict[str, Outcome] = {}

    # -- before the run ------------------------------------------------
    def declare(self, *names: str) -> None:
        """Promise one or more outcomes. Order is the printing order."""
        for name in names:
            if not isinstance(name, str) or not name.strip():
                raise BlueprintBroken(
                    f"an outcome needs a non-empty name, got {name!r}. The "
                    f"name is how hold() answers it later and how the report "
                    f"labels it; pass a short phrase for what must be true.")
            if name in self._declared:
                raise BlueprintBroken(
                    f"outcome {name!r} is declared twice; two outcomes that "
                    f"share a name cannot both be reported. Give each the "
                    f"claim it makes as its name, so the report says which "
                    f"of them failed.")
            self._declared.append(name)

    def declare_each(self, names: Iterable[str]) -> None:
        """``declare`` for names computed in a loop, e.g. one per fixture."""
        self.declare(*names)

    # -- during the run ------------------------------------------------
    def hold(self, name: str, condition: object, detail: str = "") -> bool:
        """Answer a declared outcome. Returns the condition, as a bool."""
        if name not in self._declared:
            raise BlueprintBroken(
                f"outcome {name!r} was never declared. An outcome recorded "
                f"after its result is known is a description, not an "
                f"expectation; declare it before the run.")
        if name in self._answers:
            raise BlueprintBroken(
                f"outcome {name!r} was already answered "
                f"({'held' if self._answers[name].held else 'failed'}); a "
                f"second answer would hide the first. If this is a separate "
                f"claim, declare it as its own outcome; if it is the same "
                f"one checked twice, answer it once at the end.")
        held = bool(condition)
        self._answers[name] = Outcome(name, held, detail)
        return held

    # -- after the run -------------------------------------------------
    @property
    def declared(self) -> tuple[str, ...]:
        return tuple(self._declared)

    @property
    def outcomes(self) -> tuple[Outcome, ...]:
        """Every declared outcome, in declaration order, answered or not."""
        return tuple(
            self._answers.get(name, Outcome(name, False, NOT_REACHED))
            for name in self._declared)

    @property
    def failed(self) -> tuple[Outcome, ...]:
        return tuple(o for o in self.outcomes if not o.held)

    @property
    def unreached(self) -> tuple[str, ...]:
        """Declared, never answered. The run did not get there."""
        return tuple(n for n in self._declared if n not in self._answers)

    @property
    def ok(self) -> bool:
        return not self.failed

    def listing(self) -> str:
        """What the run promises, without running it."""
        lines = [f"{self.title}: {len(self._declared)} declared outcomes", ""]
        lines += [f"  {name}" for name in self._declared]
        return "\n".join(lines)

    def report(self, trailer: Sequence[str] = ()) -> int:
        """Print every outcome and return the exit code the run should use."""
        print(f"\n{RULE}\n{self.title}\n{RULE}")
        for outcome in self.outcomes:
            mark = "ok  " if outcome.held else (
                "GONE" if outcome.detail == NOT_REACHED else "FAIL")
            print(f"  [{mark}] {outcome.name:<{self.width}} {outcome.detail}")

        for line in trailer:
            print(line)

        unreached = self.unreached
        if unreached:
            print(f"\n{len(unreached)} DECLARED BUT NEVER REACHED: "
                  + "; ".join(unreached))
            print("A check that did not run is not a check that passed.")
        broken = [o.name for o in self.failed if o.detail != NOT_REACHED]
        if broken:
            print(f"\n{len(broken)} MISMATCH: " + "; ".join(broken))
        if not self.ok:
            return 1
        print(f"\nall {len(self._declared)} blueprint outcomes held")
        return 0
