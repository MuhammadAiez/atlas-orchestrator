"""What somebody's words have lately been about, as one distribution.

Each week is a slice: how often each word was used in it. They are folded into
a state that gives every word a share, and each week that goes by takes five
parts in a hundred from what was there. So the state follows what is said now
and lets go of what was said a year ago, without a list of what happened.

``surprise`` is how far something new lies from that state: 0 is more of the
same, 1 has nothing in common with it.
"""

from __future__ import annotations

import math
from typing import Mapping

#: What is left of a slice after each week.
DECAY = 0.95


class State:
    def __init__(self, decay: float = DECAY):
        if not 0 < decay <= 1:
            raise ValueError("the decay lies between 0 and 1")
        self.decay = decay
        self.week = 0
        self._mass: dict[str, float] = {}
        self._weeks: dict[str, int] = {}    # in how many slices a word is
        self.slices = 0

    def fold(self, week: int, counts: Mapping[str, float]) -> None:
        """Add a slice. They have to come in the order of their weeks."""
        if self.slices and week < self.week:
            raise ValueError(f"week {week} comes after week {self.week}")
        self._age(week)
        total = sum(counts.values())
        if not total:
            return
        self.slices += 1
        for word, count in counts.items():
            self._mass[word] = self._mass.get(word, 0.0) + count / total
            self._weeks[word] = self._weeks.get(word, 0) + 1

    def _age(self, week: int) -> None:
        if self.slices:
            left = self.decay ** (week - self.week)
            self._mass = {w: m * left for w, m in self._mass.items()}
        self.week = week

    def shares(self) -> dict[str, float]:
        """Every word's share. Together they are 1."""
        total = sum(self._mass.values())
        return {w: m / total for w, m in self._mass.items()} if total else {}

    def _weight(self, word: str) -> float:
        """A word that is in every week says little about any of them."""
        return math.log((2 + self.slices) / (1 + self._weeks.get(word, 0)))

    def about(self, most: int = 10) -> list[tuple[str, float]]:
        """The words that set this state apart, and their shares."""
        shares = self.shares()
        return sorted(((w, s) for w, s in shares.items()),
                      key=lambda p: (-p[1] * self._weight(p[0]), p[0]))[:most]

    def surprise(self, counts: Mapping[str, float]) -> float:
        """How little these words have in common with the state."""
        new = {w: c * self._weight(w) for w, c in counts.items() if c}
        old = {w: m * self._weight(w) for w, m in self._mass.items()}
        size = math.sqrt(sum(v * v for v in new.values())) * math.sqrt(
            sum(v * v for v in old.values()))
        if not size:
            return 1.0
        return max(0.0, 1 - sum(v * old.get(w, 0.0)
                                for w, v in new.items()) / size)


def folded(weeks: Mapping[int, Mapping[str, float]], until: int | None = None,
           decay: float = DECAY) -> State:
    """The state after all of these weeks, as it stands in week ``until``."""
    state = State(decay)
    for week in sorted(weeks):
        if until is None or week <= until:
            state.fold(week, weeks[week])
    if until is not None and state.slices:
        state._age(until)
    return state
