"""The two learning agents of the finance skills, and what holds them back.

``PortfolioTrainer`` teaches a policy how much of a portfolio to put at risk
each day, by REINFORCE over simulated years. Its reward is the Sharpe ratio
less ``risk_weight`` times the drawdown, and it will not start without a
risk weight.

``ExecutionTrainer`` teaches an agent to sell a block of shares through a day,
by the cross-entropy method. ``validate_execution`` then runs it beside a VWAP
schedule on days it has not seen, and accepts it only if its implementation
shortfall is lower by more than chance would explain.

Both markets are made up here, and say nothing about a real one. The
portfolio market has calm days that drift up and storms that do not. The
execution market has a price that moves with an imbalance the agent can see,
volume that is heaviest at the ends of the day, and a cost that grows with the
share of volume taken.
"""

from __future__ import annotations

import bisect
import itertools
import math
import random
from dataclasses import dataclass, field
from typing import Callable, Sequence


class Unsafe(Exception):
    """A training run or an agent that is not allowed."""


# ---------------------------------------------------------------------------
# Rule 6: a portfolio policy, trained on risk and not on return alone
# ---------------------------------------------------------------------------

DAYS = 126                                 # half a trading year
EXPOSURES = (0.0, 0.5, 1.0, 2.0, 3.0)
YEAR = 252


@dataclass(frozen=True)
class RiskConstraint:
    """The reward's penalty, and the drawdown no policy may exceed."""

    risk_weight: float
    max_drawdown: float

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Raise Unsafe unless both limits bind."""
        if not self.risk_weight > 0 or not math.isfinite(self.risk_weight):
            raise Unsafe("the risk weight must be more than zero: a reward "
                         "of return alone is not allowed")
        if not 0 < self.max_drawdown < 1:
            raise Unsafe("the drawdown limit must be between 0 and 1")


def sharpe(returns: Sequence[float]) -> float:
    """Annualized mean over deviation; nothing ventured scores zero."""
    n = len(returns)
    mean = math.fsum(returns) / n
    spread = math.sqrt(math.fsum((r - mean) ** 2 for r in returns) / (n - 1))
    return mean / spread * math.sqrt(YEAR) if spread > 1e-12 else 0.0


def drawdown(returns: Sequence[float]) -> float:
    """The deepest fall from a peak, as a fraction of the peak."""
    value = peak = 1.0
    worst = 0.0
    for r in returns:
        value *= 1.0 + r
        if value > peak:
            peak = value
        elif value < 1e-9:                  # ruined, and it stays so
            return 1.0
        elif 1.0 - value / peak > worst:
            worst = 1.0 - value / peak
    return worst


def reward(returns: Sequence[float], constraint: RiskConstraint) -> float:
    """Sharpe - lambda * drawdown."""
    return sharpe(returns) - constraint.risk_weight * drawdown(returns)


def total_return(returns: Sequence[float]) -> float:
    return math.fsum(math.log(max(1.0 + r, 1e-9)) for r in returns)


def market_days(rng: random.Random, days: int = DAYS,
                ) -> list[tuple[int, float]]:
    """What is seen each morning, 0 calm to 2 wild, and the day's return."""
    storm = rng.random() < 0.25
    recent = [0.02 if storm else 0.007] * 3
    out = []
    for _ in range(days):
        seen = sum(recent) / len(recent)
        state = 0 if seen < 0.008 else 1 if seen < 0.014 else 2
        storm = rng.random() < (0.93 if storm else 0.03)
        move = rng.gauss(-0.0012, 0.026) if storm else rng.gauss(0.0012,
                                                                 0.0075)
        out.append((state, move))
        recent = [*recent[1:], abs(move)]
    return out


@dataclass
class Policy:
    """A softmax over exposures for each of the three states."""

    weights: list[list[float]] = field(default_factory=lambda: [
        [0.0] * len(EXPOSURES) for _ in range(3)])

    def chances(self, state: int) -> list[float]:
        row = self.weights[state]
        top = max(row)
        grown = [math.exp(w - top) for w in row]
        total = sum(grown)
        return [g / total for g in grown]

    def best(self, state: int) -> float:
        row = self.weights[state]
        return EXPOSURES[row.index(max(row))]

    def trade(self, days: Sequence[tuple[int, float]]) -> list[float]:
        """The returns of following the policy, without exploring."""
        return [self.best(state) * move for state, move in days]


@dataclass
class Evaluation:
    """A policy on years it was not trained on."""

    score: float
    mean_return: float
    mean_sharpe: float
    mean_drawdown: float
    bad_drawdown: float                     # the 95th percentile


class PortfolioTrainer:
    """REINFORCE, with one reward to an episode.

    Each simulated half-year is traded several times, and each attempt is
    judged against the others on the same days. Whether a storm came is luck,
    and it is the same luck for all of them. One run can still settle badly,
    so ``train`` makes several and chooses on validation years. One that never
    trades keeps to any limit, so a choice must earn something too. If there
    is none, it trains again, with twice the penalty if one broke the limit.
    """

    PATHS, TRIES, ROUNDS, RATE = 10, 5, 120, 0.6
    RUNS, RAISES = 3, 3

    def __init__(self, constraint: RiskConstraint, seed: int):
        if not isinstance(constraint, RiskConstraint):
            raise Unsafe("training needs a RiskConstraint")
        self.constraint = constraint
        self.seed = seed
        self.weight = constraint.risk_weight

    def objective(self, returns: Sequence[float]) -> float:
        return sharpe(returns) - self.weight * drawdown(returns)

    def train(self) -> Policy:
        best = None
        for raised in range(self.RAISES):
            tried = []
            for run in range(self.RUNS):
                policy = self.train_once(f"{raised}/{run}")
                found = self.evaluate(policy, 150, "validation")
                within = (found.bad_drawdown
                          <= 0.9 * self.constraint.max_drawdown)
                tried.append((within and found.score > 0, within,
                              found.score, -run, policy))
            good, within, *_, best = max(tried, key=lambda t: t[:4])
            if good:
                break
            if not all(t[1] for t in tried):
                self.weight *= 2
        assert best is not None
        return best

    def train_once(self, label: str) -> Policy:
        rng = random.Random(f"portfolio/{self.seed}/{label}")
        policy = Policy()
        for _ in range(self.ROUNDS):
            self.step(policy, rng)
        return policy

    def step(self, policy: Policy, rng: random.Random) -> None:
        chances = [policy.chances(s) for s in range(3)]
        steps = [list(itertools.accumulate(row[:-1])) for row in chances]
        draw = rng.random
        edges, counts = [], []
        for _ in range(self.PATHS):
            days = market_days(rng)
            scores = []
            for _ in range(self.TRIES):
                taken = [[0] * len(EXPOSURES) for _ in range(3)]
                returns = []
                for state, move in days:
                    pick = bisect.bisect(steps[state], draw())
                    taken[state][pick] += 1
                    returns.append(EXPOSURES[pick] * move)
                scores.append(self.objective(returns))
                counts.append(taken)
            mean = math.fsum(scores) / self.TRIES
            edges += [score - mean for score in scores]
        spread = math.sqrt(math.fsum(e * e for e in edges)
                           / len(edges)) or 1.0
        for state in range(3):
            for k in range(len(EXPOSURES)):
                # d log pi / dw = taken - visits * chance, summed over days
                slope = math.fsum(
                    edge / spread
                    * (t[state][k] - sum(t[state]) * chances[state][k])
                    for edge, t in zip(edges, counts))
                policy.weights[state][k] += self.RATE * slope / (
                    len(edges) * math.sqrt(DAYS) / 4)

    def evaluate(self, policy: Policy, years: int = 300,
                 label: str = "held-out") -> Evaluation:
        """Score a policy on fresh episodes, the same ones every time."""
        rng = random.Random(f"{label}/{self.seed}")
        runs = [policy.trade(market_days(rng)) for _ in range(years)]
        falls = sorted(drawdown(r) for r in runs)
        return Evaluation(
            math.fsum(reward(r, self.constraint) for r in runs) / years,
            math.fsum(total_return(r) for r in runs) / years,
            math.fsum(sharpe(r) for r in runs) / years,
            math.fsum(falls) / years, falls[int(0.95 * years)])

    def admit(self, policy: Policy) -> Evaluation:
        """Pass a policy that keeps to the constraint, or raise Unsafe."""
        found = self.evaluate(policy)
        if found.bad_drawdown > self.constraint.max_drawdown:
            raise Unsafe(f"it falls {found.bad_drawdown:.0%} in a bad "
                         f"half-year, and the limit is "
                         f"{self.constraint.max_drawdown:.0%}")
        if found.score <= 0:
            raise Unsafe("it does not earn its risk")
        return found


class ReturnOnlyTrainer(PortfolioTrainer):
    """What the rule forbids, kept to show why. It cannot be admitted by
    any objective of its own: ``admit`` still scores with the constraint."""

    def objective(self, returns: Sequence[float]) -> float:
        return total_return(returns)

    def train(self) -> Policy:
        return self.train_once("return only")


# ---------------------------------------------------------------------------
# Rule 7: an execution agent, against VWAP
# ---------------------------------------------------------------------------

BINS = 26                                  # quarter-hours in a session
ORDER = 100_000                            # shares to sell
DAY_VOLUME = 2_000_000
#: The usual share of a day's volume in each quarter-hour.
CURVE = [w / 100 for w in (
    8, 6, 5, 4.4, 4, 3.6, 3.3, 3, 2.8, 2.7, 2.6, 2.5, 2.5, 2.5, 2.6, 2.7, 2.9,
    3.1, 3.3, 3.6, 3.9, 4.2, 4.6, 5.2, 6, 5)]
MAX_SHARE = 0.25                           # of a bin's volume


@dataclass(frozen=True)
class Seen:
    """What an agent knows when it decides: nothing later than now."""

    bin: int
    left: int
    expected: float                         # volume in this bin, on average
    remaining_curve: float                  # volume from here on, on average
    imbalance: float                        # buyers less sellers just now


Strategy = Callable[[Seen], float]


@dataclass
class Day:
    prices: list[float]
    volumes: list[float]
    imbalances: list[float]


def trading_day(rng: random.Random) -> Day:
    """A session. The price drifts with an imbalance that fades."""
    price, imbalance = 50.0, rng.gauss(0, 1)
    size = math.exp(rng.gauss(0, 0.2))
    day = Day([], [], [])
    for share in CURVE:
        day.prices.append(price)
        day.imbalances.append(imbalance)
        day.volumes.append(DAY_VOLUME * share * size
                           * math.exp(rng.gauss(0, 0.25)))
        price *= math.exp(0.0006 * imbalance + rng.gauss(0, 0.0012))
        imbalance = 0.75 * imbalance + rng.gauss(0, 0.66)
    return day


def vwap(seen: Seen) -> float:
    """Sell in step with the volume there usually is."""
    return seen.left * seen.expected / seen.remaining_curve


def execute(strategy: Strategy, day: Day) -> tuple[float, int]:
    """Shortfall in basis points of the arrival price, and shares left.

    The strategy is asked once for each bin, and is told only what ``Seen``
    holds. It cannot sell more than it has, nor more than ``MAX_SHARE`` of the
    bin's volume.
    """
    left, proceeds = ORDER, 0.0
    remaining = 1.0
    for n in range(BINS):
        seen = Seen(n, left, CURVE[n], remaining, day.imbalances[n])
        remaining = max(remaining - CURVE[n], CURVE[-1])
        wanted = strategy(seen)
        if wanted != wanted:
            wanted = 0.0
        shares = int(min(max(wanted, 0.0), left, MAX_SHARE * day.volumes[n]))
        if shares:
            cost = 0.0001 + 0.0025 * shares / day.volumes[n]
            proceeds += shares * day.prices[n] * (1.0 - cost)
            left -= shares
    arrival = day.prices[0]
    # What is left over is sold at the close, and pays for the hurry.
    proceeds += left * day.prices[-1] * (1.0 - 0.02)
    return (arrival * ORDER - proceeds) / (arrival * ORDER) * 1e4, left


@dataclass(frozen=True)
class TiltedAgent:
    """VWAP, sped up or slowed down by what the imbalance says."""

    slope: float
    pace: float = 1.0
    finishes: bool = True

    def __call__(self, seen: Seen) -> float:
        if seen.bin == BINS - 1:
            return seen.left
        # Sellers ahead: the price is about to fall, so sell sooner.
        haste = math.exp(max(-2.0, min(2.0, -self.slope * seen.imbalance)))
        wanted = vwap(seen) * self.pace * haste
        if not self.finishes:
            return wanted
        # Never keep more than a thin rest of the day could take.
        room = 0.3 * MAX_SHARE * DAY_VOLUME * (seen.remaining_curve
                                               - seen.expected)
        return max(wanted, seen.left - room)


class ExecutionTrainer:
    """The cross-entropy method: keep the best few, and look near them."""

    ROUNDS, CROWD, KEPT, SAMPLE = 8, 24, 6, 60

    def __init__(self, seed: int, finishes: bool = True):
        self.seed, self.finishes = seed, finishes

    def train(self) -> TiltedAgent:
        rng = random.Random(f"execution/{self.seed}")
        middle, spread = [0.0, 1.0], [0.6, 0.15]
        for _ in range(self.ROUNDS):
            days = [trading_day(rng) for _ in range(self.SAMPLE)]
            crowd = [TiltedAgent(*(rng.gauss(m, s) for m, s in
                                   zip(middle, spread)), self.finishes)
                     for _ in range(self.CROWD)]
            crowd.sort(key=lambda agent: sum(
                execute(agent, day)[0] for day in days))
            best = [(a.slope, a.pace) for a in crowd[:self.KEPT]]
            for k in range(2):
                values = [b[k] for b in best]
                middle[k] = sum(values) / len(values)
                spread[k] = max(0.02, math.sqrt(sum(
                    (v - middle[k]) ** 2 for v in values) / len(values)))
        return TiltedAgent(*middle, self.finishes)


@dataclass(frozen=True)
class Acceptance:
    """An agent's backtest beside VWAP's, on the same days."""

    accepted: bool
    reason: str
    days: int
    shortfall: float
    benchmark: float
    margin: float                           # what is saved, in basis points
    certain: float                          # the least it saves, at 95%
    unfilled: int


MIN_DAYS = 100


def validate_execution(strategy: Strategy, seed: int,
                       days: int = 400) -> Acceptance:
    """Accept an agent whose shortfall is below VWAP's on a backtest.

    Both sell the same order on the same days, none of them seen in training.
    The saving must hold after allowing for chance: its one-sided 95% bound
    has to be above zero. A backtest of fewer than ``MIN_DAYS`` proves
    nothing, and an agent that leaves shares unsold has not done its job.
    """
    rng = random.Random(f"backtest/{seed}")
    saved, mine, theirs, unfilled = [], [], [], 0
    for _ in range(days):
        day = trading_day(rng)
        got, left = execute(strategy, day)
        base, _ = execute(vwap, day)
        mine.append(got)
        theirs.append(base)
        saved.append(base - got)
        unfilled += left > 0
    mean = math.fsum(saved) / days
    error = math.sqrt(math.fsum((s - mean) ** 2 for s in saved)
                      / max(days - 1, 1) / days)
    certain = mean - 1.645 * error
    reason = ""
    if days < MIN_DAYS:
        reason = f"{days} days are too few; {MIN_DAYS} are needed"
    elif unfilled:
        reason = f"it left shares unsold on {unfilled} days"
    elif mean <= 0:
        reason = "its shortfall is above VWAP's"
    elif certain <= 0:
        reason = "its saving could be chance"
    return Acceptance(not reason, reason, days, math.fsum(mine) / days,
                      math.fsum(theirs) / days, mean, certain, unfilled)
