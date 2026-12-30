"""Who gets which piece of work, and what happens if it does not come back.

Two ways. ``Turns`` gives each phone the next piece, one after the other, as is
usual: the slowest phone then decides when all is done. ``Learned`` keeps for
each phone how long a piece of a certain size took it, gives the large pieces to
the fast ones, and near the end gives a slow phone nothing more that a fast one
would finish earlier. Who has nothing left to do then begins what a slow phone
still has, if it will be done with it sooner. A phone that is not on a charger rests when its battery is
low, and one that falls silent loses its piece to another.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Protocol

#: Below this a phone that is not on its charger gets nothing.
LOW = 0.3
#: A piece is given to a second phone after so many times what it should take,
#: but not before so many seconds.
LATE, PATIENCE = 3.0, 6.0
#: Or at once, if the second needs less than this part of what is left of it.
SOONER = 0.7
#: A phone that has not been heard of for so long is gone.
SILENT = 20.0
#: How much a new time counts against those before it.
FRESH = 0.35


@dataclass
class Piece:
    """One piece of work."""

    ident: str
    kind: str
    size: float                             # in any unit, the same for a kind
    item: Any = None
    tries: int = 0
    held: dict[str, float] = field(default_factory=dict)  # by whom, since when
    refused: set[str] = field(default_factory=set)
    #: A second opinion. If nobody can give it, the work ends without it.
    extra: bool = False


@dataclass
class Player:
    """What is known of one phone."""

    ident: str
    name: str
    charger: bool = True
    battery: float | None = None            # from 0 to 1, if it says so
    seen: float = 0.0
    can: frozenset[str] = frozenset()       # its roles; none said is all
    pace: dict[str, float] = field(default_factory=dict)  # seconds for size 1
    trial: dict[str, float] = field(default_factory=dict)  # as it guessed
    done: int = 0
    failed: int = 0
    #: What it was given last: the piece, its kind and size, and when.
    last: tuple[str, str, float, float] = ("", "", 0.0, 0.0)

    def rests(self) -> bool:
        return not self.charger and self.battery is not None \
            and self.battery < LOW

    def may(self, need: str) -> bool:
        return not self.can or need in self.can

    def learn(self, kind: str, size: float, seconds: float) -> None:
        new = max(seconds, 1e-4) / max(size, 1e-9)
        old = self.pace.get(kind)
        self.pace[kind] = new if old is None else \
            old + FRESH * (new - old)

    def takes(self, piece: Piece, usual: "Usual") -> float:
        return piece.size * (self.pace.get(piece.kind)
                             or self.trial.get(piece.kind, 0.0) * usual.scale
                             or usual.pace)


@dataclass(frozen=True)
class Usual:
    """What is known of a kind of work over all phones: the pace in the middle,
    and how much longer real work takes than the trial did."""

    pace: float = 1.0
    scale: float = 1.0

    @classmethod
    def of(cls, kind: str, players: Iterable[Player]) -> "Usual":
        paces = sorted(p.pace[kind] for p in players if kind in p.pace)
        scales = sorted(p.pace[kind] / p.trial[kind] for p in players
                        if kind in p.pace and p.trial.get(kind))
        return cls(paces[len(paces) // 2] if paces else 1.0,
                   scales[len(scales) // 2] if scales else 1.0)


class Way(Protocol):
    def pick(self, player: Player, waiting: list[Piece],
             running: list[Piece], players: Iterable[Player], now: float,
             ) -> Piece | None: ...


class Turns:
    """One after the other, whoever they are."""

    def __init__(self) -> None:
        self.owner: dict[str, str] = {}
        self.next = 0

    def pick(self, player: Player, waiting: list[Piece],
             running: list[Piece], players: Iterable[Player], now: float,
             ) -> Piece | None:
        row = sorted(p.ident for p in players)
        for piece in waiting:
            if self.owner.get(piece.ident) not in row:
                self.owner[piece.ident] = row[self.next % len(row)]
                self.next += 1
        return next((p for p in waiting
                     if self.owner[p.ident] == player.ident), None)


class Learned:
    """By pace, charger and what is still to do."""

    def pick(self, player: Player, waiting: list[Piece],
             running: list[Piece], players: Iterable[Player], now: float,
             ) -> Piece | None:
        if player.rests():
            return None
        awake = [p for p in players if not p.rests()]
        mine = [p for p in waiting if player.ident not in p.refused]
        if mine:
            return self._new(player, mine, running, awake, now)
        return self._late(player, running, awake, now)

    def _new(self, player: Player, waiting: list[Piece],
             running: list[Piece], players: list[Player], now: float,
             ) -> Piece | None:
        kind = waiting[0].kind
        row = sorted((p for p in waiting if p.kind == kind),
                     key=lambda p: (-p.size, p.ident))
        if kind not in player.pace and kind not in player.trial:
            return row[-1]                  # try it on something small
        usual = Usual.of(kind, players)
        if len(row) > 8 * len(players):     # the end is far away
            paces = sorted(p.takes(row[0], usual) for p in players)
            place = paces.index(player.takes(row[0], usual)) / max(
                1, len(paces) - 1)
            return row[round((len(row) - 1) * place)]
        # Hand out all that is left on paper, the largest first, each to who
        # would be done with it first. What falls to this phone, it gets now.
        free = {p.ident: now for p in players}
        for piece in running:
            for who, since in piece.held.items():
                if who in free:
                    other = next(p for p in players if p.ident == who)
                    free[who] = max(free[who],
                                    since + other.takes(piece, usual))
        for piece in row:
            who = min((p for p in players if p.ident not in piece.refused),
                      key=lambda p: (free[p.ident] + p.takes(
                          piece, usual), p.ident))
            if who is player:
                return piece
            free[who.ident] += who.takes(piece, usual)
        return None

    def _late(self, player: Player, running: list[Piece],
              players: list[Player], now: float) -> Piece | None:
        """A piece that somebody else has had for too long, or will have for
        longer than this phone needs for it from the beginning."""
        by = {p.ident: p for p in players}
        for piece in sorted(running, key=lambda p: min(p.held.values())):
            if player.ident in piece.held or player.ident in piece.refused \
                    or len(piece.held) > 1:
                continue
            (who, since), = piece.held.items()
            usual = Usual.of(piece.kind, players)
            should = by[who].takes(piece, usual) if who in by else 0.0
            if now - since > max(PATIENCE, LATE * should):
                return piece
            # What took longer than it should will take as long again.
            spent = now - since
            left = should - spent if should > spent else spent
            if piece.kind in player.pace \
                    and player.takes(piece, usual) < SOONER * left:
                return piece
        return None


def train_on_log(log: Iterable[tuple[str, str, float, float]],
          ) -> dict[str, dict[str, float]]:
    """How fast each phone is at each kind of work, from what was written down
    of earlier evenings: its name, the kind, the size and the seconds."""
    known: dict[str, Player] = {}
    for name, kind, size, seconds in log:
        known.setdefault(name, Player(name, name)).learn(kind, size, seconds)
    return {name: player.pace for name, player in known.items()}
