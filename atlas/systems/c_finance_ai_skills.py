"""C++ Finance AI Skills: agents that change C++, and what they must pass.

The catalogue page describes a library of 150 skills in which AI agents write,
modernize and operate C++ for pricing and trading. Three agents are named. One
modernizes a file by rule, and two pair-programming agents, ByteAsk and
Copilot, draft changes and work on them until they build and pass.

What governs them is a pipeline, and here it is real. Every change is compiled,
tested, checked against recorded values and against the laws that prices obey,
compared with the library's exported symbols, and measured, before anyone is
asked to approve it. A parser of market data is fuzzed. The two pair
programmers' drafts are scripted, and most are wrong on purpose. The
modernization agent is not scripted: it finds and rewrites the patterns itself.

The compiler is ``c_finance_compiler``, for a subset of C++20, and the programs
run in ``atlas.wasm``. The trading agents are in ``c_finance_trading``, and the
monitoring is ``atlas.telemetry``. With ``--native`` the finished libraries are
built and tested again with the ``clang++`` or ``g++`` found on this machine.

What the page names and this module substitutes:

* ``c_finance_compiler`` for the C++ toolchain. It is as strict as ``-Wall
  -Wextra -Wconversion -Wno-sign-conversion -Werror``, and gives ``clang``'s
  results.
* ``TEST`` and ``EXPECT_`` read by that compiler, for Google Test and Catch2.
* ``PropertyChecker`` for QuickCheck-style libraries, and ``Fuzzer``, guided
  by coverage, for libFuzzer. It runs libFuzzer's own kind of harness, on a
  build with the checks of AddressSanitizer and UBSan.
* Instructions executed for wall-clock benchmarks. The count is the same on
  every machine and every run, so a change of 1% means something. A call into
  the maths library is charged as twenty.
* ``atlas.telemetry`` for Prometheus, Grafana and OpenTelemetry, in their own
  formats.
* Scripted drafts for ByteAsk and Copilot, and made-up markets for the trading
  agents.

Six definitions are this module's, not the page's:

* **Baseline** is the version last accepted. Golden values are what it
  returned, to nine digits, or to the last bit for a change that only
  modernizes.
* **Externally consumed** is said of a library when it is registered. Its ABI
  is the set of symbols it exports, by the Itanium mangling, with their return
  types. A symbol may be added, and none may go or change. There are no
  classes in the subset, so no layouts to compare.
* **Reported before approval** means the approver is handed the measurements
  with the change, and cannot be asked without them. The approver here refuses
  a change that is slower by more than the library allows: 5%, or 25% for the
  parser, where a check on every digit is worth its cost.
* **Explicit risk constraints** are a penalty above zero and a drawdown limit.
  A trainer does not start without them, and a policy is admitted only if it
  keeps to them on years it has not seen.
* **Below VWAP** means that the saving over a VWAP schedule, on the same days,
  is above zero at 95% confidence, over at least 100 days, with every share
  sold.
* **Production skills** are those that serve requests. One is deployed only
  after a trial request has shown up in its metrics, in a trace and in a log
  that names that trace, with alerts loaded for latency, throughput and PnL.

Not built:

* **The other 142 skills**, which the page counts and does not list. The
  eight that run here are written out as ``skill.md`` blocks in its schema.
* **Concurrency work**, such as hazard pointers, thread sanitizing and CPU
  pinning. The subset has no threads.
* **Trading on a real market**, or any claim about one.

Run it:

    python -m atlas.systems.c_finance_ai_skills --blueprint
    python -m atlas.systems.c_finance_ai_skills
    python -m atlas.systems.c_finance_ai_skills --native
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from .. import telemetry
from ..blueprint import Blueprint
from ..budget import Budget
from ..console import RULE, use_utf8_stdout
from ..model import Risk, Step
from ..policy import Policy as AtlasPolicy
from ..runtime import Atlas
from ..wasm import Trap
from . import c_finance_trading as trading
from .c_finance_compiler import (MATH, NUMBERS, CompileError, Node, Out, Parser,
                                 Program, Running, compile_cpp)

SEED = 910
AGENTS = ("C++ modernization agent", "ByteAsk", "Copilot")


class SkillError(Exception):
    """Base for this system's refusals."""


# ---------------------------------------------------------------------------
# The C++: a pricing library as it was found, and a parser with two faults
# ---------------------------------------------------------------------------

PRICING = r"""#include <algorithm>
#include <cmath>

#define SQRT_TWO 1.41421356237309504880
typedef double real;

real norm_cdf(real x) {
    return 0.5 * erfc(-x / SQRT_TWO);
}

real call_price(real spot, real strike, real rate, real vol, real years) {
    real d1 = (log(spot / strike) + (rate + 0.5 * vol * vol) * years)
              / (vol * sqrt(years));
    real d2 = d1 - vol * sqrt(years);
    return spot * norm_cdf(d1) - strike * exp(-rate * years) * norm_cdf(d2);
}

real put_price(real spot, real strike, real rate, real vol, real years) {
    real d1 = (log(spot / strike) + (rate + 0.5 * vol * vol) * years)
              / (vol * sqrt(years));
    real d2 = d1 - vol * sqrt(years);
    return strike * exp(-rate * years) * norm_cdf(-d2) - spot * norm_cdf(-d1);
}

// An American put on a binomial tree of up to 256 steps.
real american_put(real spot, real strike, real rate, real vol, real years,
                  int steps) {
    real values[257];
    real dt = years / (real)steps;
    real up = exp(vol * sqrt(dt));
    real chance = (exp(rate * dt) - 1.0 / up) / (up - 1.0 / up);
    for (int i = 0; i <= steps; i++) {
        values[i] = std::max(strike - spot * pow(up, (real)(2 * i - steps)),
                             0.0);
    }
    for (int step = steps - 1; step >= 0; step--) {
        for (int i = 0; i <= step; i++) {
            real hold = exp(-rate * dt)
                * (chance * values[i + 1] + (1.0 - chance) * values[i]);
            real now = strike - spot * pow(up, (real)(2 * i - step));
            values[i] = std::max(hold, now);
        }
    }
    return values[0];
}
"""

PRICING_TESTS = r"""
// Hull, Options, Futures and Other Derivatives: 4.76 and 0.81.
TEST(BlackScholes, HullExample) {
    EXPECT_NEAR(call_price(42.0, 40.0, 0.1, 0.2, 0.5), 4.7594, 1e-4);
    EXPECT_NEAR(put_price(42.0, 40.0, 0.1, 0.2, 0.5), 0.8086, 1e-4);
}

TEST(BlackScholes, NormalTails) {
    EXPECT_NEAR(norm_cdf(0.0), 0.5, 1e-15);
    EXPECT_NEAR(norm_cdf(1.959963984540054), 0.975, 1e-12);
    EXPECT_LT(norm_cdf(-8.0), 1e-14);
}

// Longstaff and Schwartz (2001), table 1: 4.478 by finite differences.
TEST(American, LongstaffSchwartz) {
    EXPECT_NEAR(american_put(36.0, 40.0, 0.06, 0.2, 1.0, 64), 4.478, 0.02);
    EXPECT_NEAR(american_put(20.0, 40.0, 0.06, 0.2, 1.0, 32), 20.0, 1e-9);
}
"""

FEED = r"""#include <array>
#include <cstddef>
#include <cstdint>
#include <cstdlib>

// One line of a feed, SYMBOL,PRICE,QUANTITY. Returns 1 if it is good.
[[nodiscard]] int parse_tick(const char* line, int size, double* price,
                             int* quantity) {
    int at = 0;
    while (line[at] != ',') {
        ++at;
    }
    if (at == 0) {
        return 0;
    }
    ++at;
    double value = 0.0;
    while (at < size && line[at] >= '0' && line[at] <= '9') {
        value = value * 10.0 + (line[at] - '0');
        ++at;
    }
    if (at < size && line[at] == '.') {
        ++at;
        double unit = 0.1;
        while (at < size && line[at] >= '0' && line[at] <= '9') {
            value += unit * (line[at] - '0');
            unit /= 10.0;
            ++at;
        }
    }
    if (at >= size || line[at] != ',') {
        return 0;
    }
    ++at;
    const int first = at;
    int count = 0;
    while (at < size && line[at] >= '0' && line[at] <= '9') {
        count = count * 10 + (line[at] - '0');
        ++at;
    }
    if (at == first || at != size) {
        return 0;
    }
    price[0] = value;
    quantity[0] = count;
    return 1;
}
"""

FEED_HARNESS = r"""
extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data,
                                      std::size_t size) {
    std::array<double, 1> price{};
    std::array<int, 1> quantity{};
    const int good = parse_tick(reinterpret_cast<const char*>(data),
                                static_cast<int>(size), price.data(),
                                quantity.data());
    if (good == 1 && (quantity[0] < 0 || price[0] < 0.0)) {
        std::abort();
    }
    return 0;
}
"""


# ---------------------------------------------------------------------------
# Rule 3: properties, and a fuzzer
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Property:
    """A law, over inputs drawn at random. ``holds`` gives True or why not."""

    name: str
    needs: str                              # a function it calls
    holds: Callable[[Running, Mapping[str, float]], bool]


#: What an option's inputs range over, and the plainest value of each.
RANGES = {"spot": (20.0, 200.0, 100.0), "strike": (20.0, 200.0, 100.0),
          "rate": (0.0, 0.1, 0.0), "vol": (0.05, 0.8, 0.2),
          "years": (0.05, 3.0, 1.0)}


def _price(running: Running, name: str, x: Mapping[str, float],
           *more: Any, **changed: float) -> float:
    at = {**x, **changed}
    return running.call(name, at["spot"], at["strike"], at["rate"],
                        at["vol"], at["years"], *more)


def _parity(run: Running, x: Mapping[str, float]) -> bool:
    gap = (_price(run, "call_price", x) - _price(run, "put_price", x)
           - x["spot"] + x["strike"] * math.exp(-x["rate"] * x["years"]))
    return abs(gap) < 1e-9 * (x["spot"] + x["strike"])


def _in_spot(run: Running, x: Mapping[str, float]) -> bool:
    up = 1.01 * x["spot"]
    slack = 1e-9 * x["spot"]
    return (_price(run, "call_price", x, spot=up)
            >= _price(run, "call_price", x) - slack
            and _price(run, "put_price", x, spot=up)
            <= _price(run, "put_price", x) + slack)


def _in_vol(run: Running, x: Mapping[str, float]) -> bool:
    more = x["vol"] + 0.02
    return all(_price(run, name, x, vol=more)
               >= _price(run, name, x) - 1e-9 * x["spot"]
               for name in ("call_price", "put_price"))


def _bounds(run: Running, x: Mapping[str, float]) -> bool:
    call = _price(run, "call_price", x)
    floor = x["spot"] - x["strike"] * math.exp(-x["rate"] * x["years"])
    return max(floor, 0.0) - 1e-9 * x["spot"] <= call <= x["spot"]


def _early(run: Running, x: Mapping[str, float]) -> bool:
    american = _price(run, "american_put", x, 24)
    return american >= x["strike"] - x["spot"] - 1e-9 * x["strike"] \
        and american >= _price(run, "put_price", x) - 0.02 * x["strike"]


def _round_trip(run: Running, x: Mapping[str, float]) -> bool:
    price = _price(run, "call_price", x)
    floor = x["spot"] - x["strike"] * math.exp(-x["rate"] * x["years"])
    if price - max(floor, 0.0) < 1e-4 * x["spot"]:
        return True                         # the price holds no volatility
    vol = run.call("implied_vol", price, x["spot"], x["strike"], x["rate"],
                   x["years"])
    return abs(vol - x["vol"]) < 1e-5


PROPERTIES = (
    Property("put-call parity", "put_price", _parity),
    Property("monotone in the spot", "call_price", _in_spot),
    Property("monotone in volatility", "call_price", _in_vol),
    Property("a call within its bounds", "call_price", _bounds),
    Property("an American put worth exercising", "american_put", _early),
    Property("implied volatility returns the volatility", "implied_vol",
             _round_trip))


class PropertyChecker:
    """Tries each law on random inputs, and shrinks the first failure."""

    def __init__(self, seed: int, cases: int = 60):
        self.seed, self.cases = seed, cases

    def check(self, program: Program, law: Property,
              ) -> dict[str, float] | None:
        """A counterexample made as plain as it can be, or None."""
        rng = random.Random(f"{law.name}/{self.seed}")
        for _ in range(self.cases):
            x = {name: round(rng.uniform(low, high), 4)
                 for name, (low, high, _) in RANGES.items()}
            if not self._holds(program, law, x):
                return self._shrink(program, law, x)
        return None

    @staticmethod
    def _holds(program: Program, law: Property,
               x: Mapping[str, float]) -> bool:
        try:
            return bool(law.holds(program.start(), x))
        except Trap:
            return False

    def _shrink(self, program: Program, law: Property,
                x: dict[str, float]) -> dict[str, float]:
        for name, (_, _, plain) in RANGES.items():
            for value in (plain, round(x[name], 0), round(x[name], 1),
                          round(x[name], 2)):
                if value != x[name] and not self._holds(
                        program, law, {**x, name: value}):
                    x = {**x, name: value}
                    break
        return x


@dataclass
class Crash:
    """An input that breaks a program, cut down to what is needed."""

    data: bytes
    reason: str
    runs: int


class Fuzzer:
    """Mutates inputs, and keeps those that reach somewhere new."""

    ENTRY = "LLVMFuzzerTestOneInput"
    WORDS = (b",", b".", b"0", b"9", b"99999", b"-", b",,", b"\x00", b"\xff")

    def __init__(self, program: Program, seeds: Sequence[bytes], seed: int):
        if program.edges == 0:
            raise SkillError("fuzzing needs a build that reports coverage")
        self.program = program
        self.rng = random.Random(f"fuzz/{seed}")
        self.corpus: list[bytes] = []
        self.edges: set[int] = set()
        self.runs = 0
        self.seeds = [b"", *seeds]

    def run_one(self, data: bytes) -> str:
        """Run the harness on one input; what went wrong, if anything."""
        self.runs += 1
        running = self.program.start(fuel=200_000)
        try:
            running.call(self.ENTRY, *running.feed(data))
        except Trap as exc:
            return str(exc)
        finally:
            fresh = running.edges - self.edges
            self.edges |= fresh
        if fresh:
            self.corpus.append(data)
        return ""

    def mutate(self, data: bytes) -> bytes:
        rng = self.rng
        out = bytearray(data)
        for _ in range(rng.choice((1, 1, 2, 4))):
            place = rng.randrange(len(out) + 1)
            kind = rng.randrange(6)
            if kind == 0 and out:
                out[place % len(out)] = rng.randrange(256)
            elif kind == 1:
                out[place:place] = rng.choice(self.WORDS)
            elif kind == 2 and out:
                del out[place:place + rng.randrange(1, 5)]
            elif kind == 3 and out:
                piece = out[place:place + rng.randrange(1, 9)]
                out[place:place] = piece * rng.randrange(1, 4)
            elif kind == 4:
                other = rng.choice(self.corpus or [b","])
                out = out[:place] + bytearray(
                    other[rng.randrange(len(other) + 1):])
            elif out:
                out[place % len(out)] = rng.choice(b"0123456789,.")
        return bytes(out[:256])

    def fuzz(self, limit: int = 4000) -> Crash | None:
        """Look for a crash in at most ``limit`` runs."""
        for data in self.seeds:
            reason = self.run_one(data)
            if reason:
                return self.minimize(data, reason)
        while self.runs < limit:
            data = self.mutate(self.rng.choice(self.corpus))
            reason = self.run_one(data)
            if reason:
                return self.minimize(data, reason)
        return None

    def minimize(self, data: bytes, reason: str) -> Crash:
        """Cut pieces out while it still fails the same way."""
        runs, kind = self.runs, re.sub(r"-?\d+", "N", reason)
        size = max(len(data) // 2, 1)
        while data and size:
            for at in range(0, len(data), size):
                smaller = data[:at] + data[at + size:]
                found = self.run_one(smaller)
                if re.sub(r"-?\d+", "N", found) == kind:
                    data, reason = smaller, found
                    break
            else:
                size //= 2
        return Crash(data, reason, runs)


# ---------------------------------------------------------------------------
# The pipeline: rules 1 to 5
# ---------------------------------------------------------------------------

@dataclass
class Library:
    """A C++ file under change control."""

    name: str
    source: str
    tests: str
    externally_consumed: bool
    calls: list[tuple[str, tuple[Any, ...]]]  # what is measured and recorded
    harness: str = ""
    seeds: tuple[bytes, ...] = ()
    slowdown: float = 0.05                  # the most a change may add
    version: int = 1
    fuel: int = 0                           # for all the calls of a change
    golden: dict[tuple[str, tuple[Any, ...]], tuple[Any, ...]] = field(
        default_factory=dict)

    def __post_init__(self) -> None:
        self.record()

    def record(self) -> None:
        """Keep what this version returns, as the next one's baseline."""
        running = compile_cpp(self.source, self.name).start(fuel=10 ** 9)
        for name, args in self.calls:
            self.golden[name, args] = running.result(name, *args)
        # enough for a change that is too slow to be measured and refused as
        # such, and no more for one that never ends
        self.fuel = int(4 * running.instance.burned
                        * (1 + self.slowdown)) + 1_000_000


@dataclass
class Stage:
    name: str
    passed: bool
    detail: str


@dataclass
class Measurement:
    """One call's instructions, before and after a change."""

    name: str
    before: int
    after: int

    @property
    def delta(self) -> float:
        return self.after / self.before - 1.0


@dataclass
class Report:
    """What happened to one change at each gate it reached."""

    author: str
    summary: str
    slowdown: float = 0.05
    stages: list[Stage] = field(default_factory=list)
    measured: list[Measurement] = field(default_factory=list)
    accepted: bool = False

    @property
    def stopped_at(self) -> str:
        return next((s.name for s in self.stages if not s.passed), "")

    @property
    def feedback(self) -> str:
        return next((s.detail for s in self.stages if not s.passed), "")

    @property
    def delta(self) -> float:
        """The change over everything measured, as a fraction."""
        before = sum(m.before for m in self.measured)
        return sum(m.after for m in self.measured) / before - 1.0


class Stop(Exception):
    """A gate refused the change."""


def same(now: Sequence[float], was: Sequence[float]) -> bool:
    """Whether two results agree to nine digits."""
    return len(now) == len(was) and all(
        math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
        for a, b in zip(now, was))


def careful_approver(report: Report) -> str:
    """Why a change is not approved, or an empty reason."""
    if report.delta > report.slowdown:
        return f"it is {report.delta:.0%} slower than the baseline"
    return ""


class ChangePipeline:
    """Takes a change through every gate, in order, and stops at the first
    that refuses it. Only a change that passes them all alters the library.
    """

    def __init__(self, library: Library, seed: int,
                 approver: Callable[[Report], str] = careful_approver):
        self.library = library
        self.seed = seed
        self.approver = approver
        self.reports: list[Report] = []

    def submit(self, author: str, summary: str, source: str,
               exact: bool = False) -> Report:
        """Run the gates. ``exact`` asks for the baseline's very bits."""
        report = Report(author, summary, self.library.slowdown)
        self.reports.append(report)
        gates: list[tuple[str, Callable[[], str]]] = [
            ("build", lambda: self.build(source)),
            ("unit tests", self.unit_tests),
            ("golden values", lambda: self.golden_values(exact)),
            ("properties", self.properties),
            ("fuzzing", self.fuzzing), ("ABI", self.abi),
            ("benchmark", lambda: self.benchmark(report)),
            ("approval", lambda: self.approval(report))]
        for name, gate in gates:
            try:
                detail = gate()
            except Stop as exc:
                report.stages.append(Stage(name, False, str(exc)))
                return report
            if detail:
                report.stages.append(Stage(name, True, detail))
        report.accepted = True
        self.library.source = source
        self.library.version += 1
        self.library.record()
        return report

    # -- rule 1 -----------------------------------------------------------

    def build(self, source: str) -> str:
        """Compile the library, and again with its tests and its checks."""
        library = self.library
        try:
            self.plain = compile_cpp(source, library.name)
            self.checked = compile_cpp(
                source + library.tests + library.harness, library.name,
                sanitize=True, coverage=bool(library.harness))
        except CompileError as exc:
            raise Stop(exc.diagnostics[0]) from None
        return f"{len(self.plain.module)} bytes"

    # -- rule 2 -----------------------------------------------------------

    def unit_tests(self) -> str:
        count = 0
        lines = self.checked.source.splitlines()
        for name in self.checked.tests:
            running = self.checked.start(fuel=10 ** 7)
            try:
                checks = running.run_test(name)
            except Trap as exc:
                raise Stop(f"{name}: {exc}") from None
            count += len(checks)
            for check in checks:
                if not check.passed:
                    raise Stop(f"{name}: {lines[check.line - 1].strip()} got "
                               f"{check.values[0]:.6g}")
        return f"{len(self.checked.tests)} tests, {count} checks" \
            if self.checked.tests else ""

    def golden_values(self, exact: bool) -> str:
        """The baseline's results, from the changed library."""
        running = self.plain.start(fuel=self.library.fuel)
        for (name, args), was in self.library.golden.items():
            if name not in self.plain.functions:
                raise Stop(f"{name} is gone")
            try:
                now = running.result(name, *args)
            except Trap as exc:
                raise Stop(f"{name}{args}: {exc}") from None
            if now != was if exact else not same(now, was):
                raise Stop(f"{name}{args} was {was!r} and is {now!r}")
        count = len(self.library.golden)
        return (f"{count} values, {'bit for bit' if exact else 'to 1e-9'}"
                if count else "")

    # -- rule 3 -----------------------------------------------------------

    def properties(self) -> str:
        checker = PropertyChecker(self.seed)
        laws = [p for p in PROPERTIES if p.needs in self.plain.functions]
        for law in laws:
            found = checker.check(self.plain, law)
            if found is not None:
                raise Stop(f"{law.name} fails at " + ", ".join(
                    f"{k}={v:g}" for k, v in found.items()))
        return f"{len(laws)} laws, {checker.cases} cases each" if laws else ""

    def fuzzing(self) -> str:
        if not self.library.harness:
            return ""
        fuzzer = Fuzzer(self.checked, self.library.seeds, self.seed)
        crash = fuzzer.fuzz()
        if crash is not None:
            raise Stop(f"{crash.reason}, on {crash.data!r} after "
                       f"{crash.runs} runs")
        return (f"{fuzzer.runs} runs, {len(fuzzer.edges)} of "
                f"{self.checked.edges} branches")

    # -- rule 5 -----------------------------------------------------------

    def abi(self) -> str:
        """Every symbol the last version exported, unchanged."""
        if not self.library.externally_consumed:
            return ""
        before = compile_cpp(self.library.source, self.library.name).symbols
        after = self.plain.symbols
        for symbol, result in before.items():
            if symbol not in after:
                raise Stop(f"{symbol} is no longer exported, and callers "
                           f"link to it")
            if after[symbol] != result:
                raise Stop(f"{symbol} returned {result} and now returns "
                           f"{after[symbol]}")
        added = len(after) - len(before)
        return f"{len(before)} symbols kept" + (
            f", {added} added" if added else "")

    # -- rule 4 -----------------------------------------------------------

    def benchmark(self, report: Report) -> str:
        """Instructions for each measured call, beside the baseline's."""
        before = compile_cpp(self.library.source).start(fuel=10 ** 9)
        after = self.plain.start(fuel=self.library.fuel)
        report.measured = [
            Measurement(name, before.cost(name, *args),
                        after.cost(name, *args))
            for name, args in self.library.calls]
        return f"{report.delta:+.1%} instructions"

    def approval(self, report: Report) -> str:
        """Ask the approver, who is shown the measurements."""
        if not report.measured:
            raise Stop("nothing was measured, so nothing can be approved")
        reason = self.approver(report)
        if reason:
            raise Stop(reason)
        return "approved with the measurements"


# ---------------------------------------------------------------------------
# The modernization agent
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Edit:
    """Text to put in place of a stretch of the source."""

    start: int
    end: int
    text: str


def _walk(node: Any) -> Iterator[Node]:
    if isinstance(node, Node):
        yield node
        for kid in node.kids:
            yield from _walk(kid)


class ModernizationAgent:
    """Finds legacy patterns in the syntax tree, and rewrites each by rule.

    Each rule reads the tree and returns edits. They are applied one rule at a
    time, and the file is parsed again in between, so no rule works on text
    that another has moved.
    """

    RULES = ("alias", "constant", "cast", "qualify", "array", "attributes",
             "inline")
    SAYS = {"alias": "typedef to using", "constant": "#define to constexpr",
            "cast": "C cast to static_cast",
            "qualify": "bare <cmath> name to std::",
            "array": "C array to std::array",
            "attributes": "[[nodiscard]] and noexcept",
            "inline": "one-line function to inline"}

    def __init__(self) -> None:
        self.found: dict[str, int] = {}

    def rewrite(self, source: str, rules: Sequence[str]) -> str:
        """Apply the rules until none of them finds anything."""
        self.found = {}
        for rule in rules:
            while True:
                parser = Parser(source, "legacy")
                parser.parse()
                edits = self.innermost(getattr(self, rule)(source, parser))
                if not edits:
                    break
                self.found[rule] = self.found.get(rule, 0) + len(edits)
                for edit in sorted(edits, key=lambda e: -e.start):
                    source = (source[:edit.start] + edit.text
                              + source[edit.end:])
        return self.includes(source)

    @staticmethod
    def innermost(edits: list[Edit]) -> list[Edit]:
        """Only edits that hold no other, so that none is cut in two."""
        return [e for e in edits if not any(
            o is not e and e.start <= o.start and o.end <= e.end
            for o in edits)]

    @staticmethod
    def nodes(parser: Parser) -> Iterator[Node]:
        for function in parser.functions:
            yield from _walk(function.body)

    def alias(self, source: str, parser: Parser) -> list[Edit]:
        return [Edit(n.start, n.end, "using {} = {};".format(
            n.name, " ".join(source[n.start:n.end].split()[1:-1])))
            for n in parser.legacy if n.kind == "typedef"]

    def constant(self, source: str, parser: Parser) -> list[Edit]:
        edits = []
        for node in parser.legacy:
            if node.kind != "define":
                continue
            kind = "int" if isinstance(node.value, int) else "double"
            text = next((name for name, value in NUMBERS.items()
                         if value == node.value),
                        source[node.start:node.end].split()[-1])
            edits.append(Edit(node.start, node.end, f"inline constexpr "
                              f"{kind} {node.name} = {text};"))
        return edits

    def cast(self, source: str, parser: Parser) -> list[Edit]:
        edits = []
        for node in self.nodes(parser):
            if node.kind == "cast" and node.name == "C":
                inner = node.kids[0]
                kind = source[node.start + 1:source.index(")", node.start)]
                text = source[inner.start:inner.end]
                if inner.kind == "group":
                    text = text[1:-1]
                edits.append(Edit(node.start, node.end,
                                  f"static_cast<{kind.strip()}>({text})"))
        return edits

    def qualify(self, source: str, parser: Parser) -> list[Edit]:
        own = {f.name for f in parser.functions}
        return [Edit(n.start, n.start, "std::") for n in self.nodes(parser)
                if n.kind == "call" and n.name in MATH and n.name not in own]

    def array(self, source: str, parser: Parser) -> list[Edit]:
        edits = []
        for node in self.nodes(parser):
            if node.kind == "declare" and node.value["old_array"]:
                text = source[node.start:node.end]
                kind = source[node.start:node.value["at"]].strip()
                length = text[text.index("[") + 1:text.index("]")]
                edits.append(Edit(node.start, node.end, f"std::array<{kind}, "
                                  f"{length}> {node.name};"))
        return edits

    def attributes(self, source: str, parser: Parser) -> list[Edit]:
        edits = []
        for f in parser.functions:
            if f.test or f.returns.base == "v":
                continue
            if "nodiscard" not in f.specifiers:
                edits.append(Edit(f.start, f.start, "[[nodiscard]] "))
            if "noexcept" not in f.specifiers:
                edits.append(Edit(f.close, f.close, " noexcept"))
        return edits

    def inline(self, source: str, parser: Parser) -> list[Edit]:
        return [Edit(f.start, f.start, "inline ") for f in parser.functions
                if len(f.body.kids) == 1 and not f.test
                and not f.specifiers & {"inline", "static", "constexpr"}]

    @staticmethod
    def includes(source: str) -> str:
        """Add the headers that the new names need."""
        wanted = [h for h, sign in (("array", "std::array"),
                                    ("numbers", "std::numbers"))
                  if sign in source and f"<{h}>" not in source]
        there = re.findall(r"#include <([^>]+)>\n", source)
        block = "".join(f"#include <{h}>\n" for h in sorted(there + wanted))
        bare = re.sub(r"#include <[^>]+>\n", "", source)
        return block + bare

    def modernize(self, pipeline: ChangePipeline) -> list[Report]:
        """Rewrite, build and test. A rule the pipeline refuses is dropped,
        from the last, and the rest is tried again."""
        reports = []
        rules = list(self.RULES)
        while rules:
            source = self.rewrite(pipeline.library.source, rules)
            reports.append(pipeline.submit(
                AGENTS[0], f"modernize by {len(rules)} rules", source,
                exact=True))
            if reports[-1].accepted:
                break
            rules.pop()
        return reports


# ---------------------------------------------------------------------------
# The pair programmers
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Draft:
    """A function to put in place of the one of that name, or to add."""

    function: str
    text: str


class PairProgrammer:
    """Works on a task until a draft passes every gate.

    Its drafts are prepared, as a model's answers to each refusal might be.
    What it is told is real, and is kept in ``heard``.
    """

    def __init__(self, name: str, drafts: Mapping[str, Sequence[Draft]]):
        self.name = name
        self.drafts = drafts
        self.heard: list[str] = []

    def work(self, task: str, pipeline: ChangePipeline) -> list[Report]:
        reports = []
        for draft in self.drafts[task]:
            source = put(pipeline.library.source, draft)
            report = pipeline.submit(self.name, task, source)
            reports.append(report)
            if report.accepted:
                break
            self.heard.append(f"{report.stopped_at}: {report.feedback}")
        return reports


def put(source: str, draft: Draft) -> str:
    """The source with one function replaced, or added at the end."""
    parser = Parser(source, "library")
    parser.parse()
    for function in parser.functions:
        if function.name == draft.function:
            return (source[:function.start] + draft.text.strip()
                    + source[function.end:])
    return source.rstrip() + "\n\n" + draft.text.strip() + "\n"


_TREE = """
[[nodiscard]] real american_put(real spot, real strike, real rate, real vol,
                                real years, int steps) noexcept {{
    std::array<real, 257> values;
    const real dt = years / static_cast<real>(steps);
    const real up = std::exp(vol * std::sqrt(dt));
    const real chance = (std::exp(rate * dt) - 1.0 / up) / (up - 1.0 / up);
    {discount}
    const real square = up * up;
    real lowest = spot * std::pow(up, static_cast<real>(-steps));
    real price = lowest;
    for (int i = 0; i <= steps; ++i) {{
        values[i] = std::max(strike - price, 0.0);
        price *= square;
    }}
    for (int step = steps - 1; step >= 0; --step) {{
        lowest *= up;
        price = lowest;
        for (int i = 0; i <= step; ++i) {{
            const real hold = grown * values[i + 1] + fallen * values[i];
            {keep}
            price *= square;
        }}
    }}
    return values[0];
}}
"""
_DISCOUNT = ("const real discount = std::exp(-rate * dt);\n"
             "    const real grown = discount * chance;\n"
             "    const real fallen = discount * (1.0 - chance);")

_IMPLIED = """
[[nodiscard]] real implied_vol(real price, real spot, real strike, real rate,
                               real years) noexcept {{
{body}
}}
"""
_NEWTON = """    real vol = 0.2;
    for (int i = 0; i < 4; ++i) {
        const real up = call_price(spot, strike, rate, vol + 1e-4, years);
        const real here = call_price(spot, strike, rate, vol, years);
        vol -= (here - price) / ((up - here) / 1e-4);
    }
    return vol;"""
_BISECT = """    real low = 1e-4;
    real high = 5.0;
    for (int i = 0; i < 60; ++i) {
        const KIND middle = (low + high) / 2.0;
        if (call_price(spot, strike, rate, middle, years) < price) {
            low = middle;
        } else {
            high = middle;
        }
    }
    return (low + high) / 2.0;"""

FASTER = "make american_put faster"
IMPLIED = "add implied_vol"
WIDER = "take a longer count of steps"
SLOWER = "go back to the plain tree"
OVERRUN = "stop at the end of the line"


def _longer(source: str) -> str:
    return source.replace("int steps", "long steps").replace(
        "int i", "long i").replace("int step ", "long step ")


def drafts_for(pricing: str) -> dict[str, list[Draft]]:
    """Each task's drafts. Most are wrong, each in its own way."""
    good = _TREE.format(discount=_DISCOUNT,
                        keep="values[i] = std::max(hold, strike - price);")
    before = pricing[pricing.index("[[nodiscard]] real american_put"):]
    bounded = FEED.replace("while (line[at] != ',')",
                           "while (at < size && line[at] != ',')")
    capped = bounded.replace(
        "        count = count * 10 + (line[at] - '0');",
        "        const int digit = line[at] - '0';\n"
        "        if (count > (2147483647 - digit) / 10) {\n"
        "            return 0;\n        }\n"
        "        count = count * 10 + digit;")

    def parser_of(text: str) -> Draft:
        return Draft("parse_tick", text[text.index("[[nodiscard]]"):])

    return {
        FASTER: [
            Draft("american_put", _TREE.format(
                discount="const real grown = discount * chance;\n"
                "    const real fallen = discount * (1.0 - chance);",
                keep="values[i] = std::max(hold, strike - price);")),
            Draft("american_put", _TREE.format(discount=_DISCOUNT,
                                               keep="values[i] = hold;")),
            Draft("american_put", good)],
        SLOWER: [Draft("american_put", before)],
        WIDER: [Draft("american_put", _longer(good))],
        IMPLIED: [
            Draft("implied_vol", _IMPLIED.format(
                body=_BISECT.replace("KIND", "int"))),
            Draft("implied_vol", _IMPLIED.format(body=_NEWTON)),
            Draft("implied_vol", _IMPLIED.format(
                body=_BISECT.replace("KIND", "real")))],
        OVERRUN: [parser_of(bounded), parser_of(capped)]}


# ---------------------------------------------------------------------------
# Rule 8: production, watched
# ---------------------------------------------------------------------------

LATENCY, REQUESTS, PNL = ("pricing_request_duration_seconds",
                          "pricing_requests_total", "trading_pnl_dollars")
ALERTS = (
    telemetry.AlertRule(
        "PricingLatencyHigh", f"histogram_quantile(0.99, sum by (le) "
        f"(rate({LATENCY}_bucket[1m]))) > 0.005", "30s",
        summary="The slowest 1% of prices take more than 5 ms"),
    telemetry.AlertRule(
        "PricingThroughputLow", f"sum(rate({REQUESTS}[1m])) < 0.5", "30s",
        summary="Fewer than one price in two seconds"),
    telemetry.AlertRule(
        "TradingLossDeep", f"max_over_time({PNL}[1h]) - {PNL} > 25000", "15s",
        summary="The book is 25,000 dollars below its best"))
PANELS = (
    ("Latency, 99th percentile", ALERTS[0].expr.split(" > ")[0], "s"),
    ("Prices served", f"sum(rate({REQUESTS}[1m]))", "reqps"),
    ("PnL", PNL, "currencyUSD"))


class Clock:
    """Simulated time, moved on by the work that is done."""

    def __init__(self) -> None:
        self.now = 1_789_000_000.0

    def __call__(self) -> float:
        return self.now


class PricingService:
    """Serves prices from an accepted library, and says what it is doing.

    Time is simulated: a request takes as long as its instructions would at a
    hundred million a second, and as long as its quote took to fetch.
    """

    def __init__(self, library: Library, clock: Clock, collector: str,
                 instrumented: bool = True):
        self.running = compile_cpp(library.source).start(fuel=10 ** 12)
        self.clock = clock
        self.quote_delay = 0.0002
        self.registry = telemetry.Registry()
        self.tracer = telemetry.Tracer("pricing", collector, clock)
        self.instrumented = instrumented
        if instrumented:
            self.latency = self.registry.histogram(
                LATENCY, "Time to answer a pricing request.",
                (0.0005, 0.001, 0.002, 0.005, 0.01, 0.05))
            self.requests = self.registry.counter(
                REQUESTS, "Pricing requests answered.", ("function",))
            self.pnl = self.registry.gauge(PNL, "The book's profit so far.")
            self.pnl.set(0.0)

    def price(self, name: str, *args: float,
              traceparent: str | None = None) -> float:
        if not self.instrumented:
            return self.running.call(name, *args)
        start = self.clock.now
        with self.tracer.span("request", traceparent, function=name):
            with self.tracer.span("fetch_quote"):
                self.clock.now += self.quote_delay
                if self.quote_delay > 0.005:
                    self.tracer.log("WARN", "quote came from the backup feed",
                                    delay=self.quote_delay)
            with self.tracer.span("library_call") as span:
                before = self.running.instance.burned
                value = self.running.call(name, *args)
                used = self.running.instance.burned - before
                span.attributes["instructions"] = used
                self.clock.now += used * 1e-8
            self.tracer.log("INFO", "priced", function=name, value=value)
        self.latency.observe(self.clock.now - start)
        self.requests.inc(function=name)
        return value


class Production:
    """Deploys only a service that can be watched, and then watches it."""

    def __init__(self, rules: Sequence[telemetry.AlertRule] = ALERTS):
        self.clock = Clock()
        self.collector = telemetry.Collector()
        self.monitor = telemetry.Monitor(rules)
        self.server: telemetry.MetricsServer | None = None
        self.service: PricingService | None = None

    def deploy(self, service: PricingService) -> None:
        """Send one request through, and look for it everywhere."""
        server = telemetry.MetricsServer(service.registry)
        caller = telemetry.Tracer("trial", self.collector.url, self.clock)
        with caller.span("trial") as trial:
            service.price("call_price", 100.0, 100.0, 0.02, 0.2, 1.0,
                          traceparent=trial.traceparent)
        service.tracer.flush()
        probe = telemetry.Monitor()
        probe.scrape(server.url + "/metrics", self.clock.now)
        names = {name for name, _ in probe.points}
        missing = [f"no {what} metric" for what, name in (
            ("latency", f"{LATENCY}_count"), ("throughput", REQUESTS),
            ("PnL", PNL)) if name not in names]
        watched = " ".join(rule.expr for rule in self.monitor.rules)
        missing += [f"no {what} alert" for what, name in (
            ("latency", LATENCY), ("throughput", REQUESTS), ("PnL", PNL))
            if name not in watched]
        if not self.collector.trace(trial.trace_id):
            missing.append("no trace")
        if not self.collector.logs(trial.trace_id):
            missing.append("no log tied to its trace")
        if missing:
            server.stop()
            raise SkillError("not deployed: " + ", ".join(missing))
        self.server, self.service = server, service

    def watch(self, lasting: float, traffic: Callable[[int], None],
              step: float = 15.0) -> dict[str, float]:
        """Run traffic and scrape every ``step`` seconds. The alerts that
        fired, and when each did, from the start."""
        assert self.server is not None and self.service is not None
        begun, fired = self.clock.now, {}
        for n in range(int(lasting / step)):
            traffic(n)
            self.service.tracer.flush()
            self.clock.now = max(self.clock.now, begun + (n + 1) * step)
            self.monitor.scrape(self.server.url + "/metrics", self.clock.now)
            for alert in self.monitor.evaluate(self.clock.now):
                fired.setdefault(alert.rule.name, self.clock.now - begun)
        return fired

    def stop(self) -> None:
        if self.server is not None:
            self.server.stop()
        self.collector.stop()


# ---------------------------------------------------------------------------
# The skills, as skill.md blocks
# ---------------------------------------------------------------------------

FRONT = ("version", "category", "complexity", "dependencies", "tags")
SECTIONS = ("description", "context", "instructions", "suggestions",
            "prompt layout", "prompt core", "prompt structure",
            "prompt architecture", "components", "features", "skeleton",
            "functions", "output_contract", "validation", "examples")


@dataclass(frozen=True)
class Skill:
    """One skill, and the code here that performs it."""

    name: str
    category: str
    description: str
    context: str
    steps: tuple[str, ...]
    functions: tuple[str, ...]
    validation: str
    example: str
    complexity: str = "intermediate"


SKILLS = (
    Skill("modernize-to-cpp20", "modernization",
          "Rewrite a legacy C++ file in C++20 idioms, with the same results.",
          "A numerical library written before C++11, used by other programs.",
          ("Parse the file and list its legacy patterns",
           "Rewrite one rule at a time, parsing again in between",
           "Submit the result, and drop a rule the pipeline refuses"),
          ("ModernizationAgent.rewrite", "ModernizationAgent.modernize"),
          "Results equal the baseline's bit for bit, and no symbol is lost.",
          "`typedef double real;` becomes `using real = double;`"),
    Skill("fix-until-it-builds", "engineering",
          "Work on a change until the compiler and every test accept it.",
          "A task on a library under change control.",
          ("Draft the change", "Submit it", "Read the first refusal, and "
           "draft again"), ("PairProgrammer.work", "ChangePipeline.submit"),
          "The change is accepted by every gate, or the library is as it was.",
          "`use of undeclared identifier 'discount'` sends the draft back."),
    Skill("golden-value-regression", "testing",
          "Hold numerical code to the values its last version returned.",
          "Any change to a pricing function.",
          ("Record the baseline's results", "Compare the change's results"),
          ("Library.record", "ChangePipeline.golden_values"),
          "Every value agrees to nine digits.",
          "`american_put` without early exercise is caught."),
    Skill("option-price-properties", "testing",
          "Check the laws that option prices obey, on random inputs.",
          "Pricing code that passes its examples.",
          ("Draw inputs at random", "Check each law",
           "Shrink the first failure"),
          ("PropertyChecker.check",),
          "Put-call parity, monotonicity and bounds hold on every case.",
          "Newton's method for implied volatility fails far from the money."),
    Skill("fuzz-market-data-parser", "testing",
          "Fuzz a parser of market data with a libFuzzer harness.",
          "A parser that reads bytes from outside.",
          ("Build with coverage and the sanitizers' checks",
           "Mutate inputs that reach new branches", "Minimize a crash"),
          ("Fuzzer.fuzz", "Fuzzer.minimize"),
          "No crash in the runs allowed, with every branch reached.",
          "A line with no comma reads past the end of the buffer.",
          "advanced"),
    Skill("risk-constrained-portfolio", "reinforcement-learning",
          "Train a portfolio policy on Sharpe - lambda * drawdown.",
          "Daily returns with calm and stormy periods.",
          ("State the penalty and the drawdown limit", "Train",
           "Admit it on years it has not seen"),
          ("PortfolioTrainer.train", "PortfolioTrainer.admit"),
          "The drawdown of a bad half-year stays within the limit.",
          "A policy trained on return alone is refused.", "advanced"),
    Skill("execution-against-vwap", "reinforcement-learning",
          "Train an execution agent, and accept it only if it beats VWAP.",
          "A block of shares to sell within a day.",
          ("Train on simulated days", "Backtest beside VWAP on others",
           "Accept a saving that is more than chance"),
          ("ExecutionTrainer.train", "validate_execution"),
          "Implementation shortfall is below VWAP's at 95% confidence.",
          "An agent that leaves shares unsold is refused.", "advanced"),
    Skill("observable-pricing-service", "production",
          "Serve prices with metrics, alerts, traces and linked logs.",
          "An accepted library, going into production.",
          ("Instrument the service", "Deploy it after a trial request",
           "Follow an alert to a trace and its logs"),
          ("Production.deploy", "Production.watch"),
          "Latency, throughput and PnL each have a metric and an alert.",
          "A slow quote feed is found from the latency alert."))


def write_skill(skill: Skill) -> str:
    """The skill as a ``skill.md`` block in the page's schema."""
    steps = "\n".join(f"{n}. {s}." for n, s in enumerate(skill.steps, 1))
    body = {
        "description": skill.description, "context": skill.context,
        "instructions": steps,
        "suggestions": "Change one thing at a time, and read the first "
                       "refusal before the rest.",
        "prompt layout": "Role, task, constraints, output contract.",
        "prompt core": f"You are a C++ finance engineer. {skill.description}",
        "prompt structure": "State the task, then the gates it must pass.",
        "prompt architecture": " -> ".join(
            s.split(",")[0].lower() for s in skill.steps),
        "components": "\n".join(f"- `{f.split('.')[0]}`"
                                for f in dict.fromkeys(skill.functions)),
        "features": skill.validation,
        "skeleton": "```python\nfrom atlas.systems import "
                    "c_finance_ai_skills\n```",
        "functions": "\n".join(f"- `{f}`" for f in skill.functions),
        "output_contract": "A report of each gate, and the change accepted "
                           "or refused.",
        "validation": skill.validation, "examples": skill.example}
    front = {"name": skill.name, "version": "1.0.0",
             "category": skill.category, "complexity": skill.complexity,
             "dependencies": "[]",
             "tags": f"[cpp, finance, {skill.category}]"}
    return ("---\n" + "".join(f"{k}: {v}\n" for k, v in front.items())
            + "---\n\n" + f"# {skill.name}\n\n" + "\n\n".join(
                f"## {name}\n\n{body[name]}" for name in SECTIONS) + "\n")


def read_skill(text: str) -> dict[str, str]:
    """The fields and sections of a ``skill.md``, or SkillError."""
    found = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if found is None:
        raise SkillError("a skill opens with its frontmatter")
    fields = dict(line.split(": ", 1) for line in found[1].splitlines())
    parts = re.split(r"^## (.+)\n", text[found.end():], flags=re.M)
    fields.update((name, body.strip()) for name, body in
                  zip(parts[1::2], parts[2::2]))
    missing = [name for name in ("name", *FRONT, *SECTIONS)
               if not fields.get(name)]
    if missing:
        raise SkillError(f"the skill has no {missing[0]}")
    return fields


# ---------------------------------------------------------------------------
# A real compiler, when there is one
# ---------------------------------------------------------------------------

_GTEST = r"""
#include <cmath>
#include <cstdio>
#include <functional>
#include <vector>
namespace testing {
inline std::vector<std::function<void()>>& all() {
    static std::vector<std::function<void()>> tests;
    return tests;
}
inline int failed = 0;
inline int checks = 0;
inline void check(bool good, const char* text, int line) {
    ++checks;
    if (!good) { ++failed; std::printf("line %d: %s\n", line, text); }
}
struct Add { explicit Add(std::function<void()> f) { all().push_back(f); } };
}
#define TEST(a, b) static void a##_##b(); \
    static const testing::Add a##_##b##_add(a##_##b); static void a##_##b()
#define EXPECT_NEAR(a, b, t) testing::check(std::fabs((a) - (b)) <= (t), #a, \
    __LINE__)
#define EXPECT_TRUE(a) testing::check((a), #a, __LINE__)
#define EXPECT_FALSE(a) testing::check(!(a), #a, __LINE__)
#define EXPECT_EQ(a, b) testing::check((a) == (b), #a, __LINE__)
#define EXPECT_LT(a, b) testing::check((a) < (b), #a, __LINE__)
#define EXPECT_LE(a, b) testing::check((a) <= (b), #a, __LINE__)
#define EXPECT_GT(a, b) testing::check((a) > (b), #a, __LINE__)
#define EXPECT_GE(a, b) testing::check((a) >= (b), #a, __LINE__)
"""


def native_compiler() -> str | None:
    """A C++ compiler on this machine, if there is one."""
    return next((path for name in ("clang++", "g++")
                 if (path := shutil.which(name))), None)


def _print_call(name: str, args: Sequence[Any]) -> str:
    """C++ that makes a recorded call, and prints what ``result`` gives."""
    given, outs = [], []
    for arg in args:
        if isinstance(arg, bytes):
            given.append(json.dumps(arg.decode("ascii")))
        elif isinstance(arg, Out):
            outs.append((f"out{len(outs)}",
                         {"d": "double", "i": "int"}[arg.base]))
            given.append(f"&{outs[-1][0]}")
        else:
            given.append(repr(arg))
    lines = [f"{kind} {out} = 0;" for out, kind in outs]
    lines += [f"const auto got = {name}({', '.join(given)});"]
    lines += [f'std::printf("%.17g\\n", static_cast<double>({value}));'
              for value in ("got", *(out for out, _ in outs))]
    return "    {\n        " + "\n        ".join(lines) + "\n    }\n"


def native_check(library: Library, compiler: str) -> tuple[bool, str]:
    """Build a library with a real compiler, run its tests, and compare its
    results with the golden values."""
    calls = list(library.golden.items())
    lines = "".join(_print_call(name, args) for (name, args), _ in calls)
    source = (_GTEST + library.source + library.tests
              + "int main() {\n    for (auto& test : testing::all()) test();\n"
              '    std::printf("checks %d failed %d\\n", testing::checks, '
              "testing::failed);\n" + lines + "    return testing::failed;\n"
              "}\n")
    with tempfile.TemporaryDirectory() as folder:
        path, program = Path(folder) / "all.cpp", Path(folder) / "all.exe"
        path.write_text(source, encoding="utf-8")
        built = subprocess.run(
            [compiler, "-std=c++20", "-O2", "-Wall", "-Wextra",
             "-Wconversion", "-Wno-sign-conversion", "-Werror", "-o", str(program), str(path)],
            capture_output=True, text=True, timeout=300)
        if built.returncode:
            return False, built.stderr[:400]
        done = subprocess.run([str(program)], capture_output=True, text=True,
                              timeout=60)
    said = done.stdout.split()
    values = [float(v) for v in said[4:]]
    agree = same(values, [v for _, was in calls for v in was])
    return done.returncode == 0 and agree, (
        f"{Path(compiler).name}: {' '.join(said[:4])}, {len(values)} golden "
        f"values {'agree' if agree else 'differ'}")


# ---------------------------------------------------------------------------
# The blueprint and the run
# ---------------------------------------------------------------------------

def pricing_library() -> Library:
    at = (100.0, 105.0, 0.03, 0.25, 0.75)
    return Library("pricing.cpp", PRICING, PRICING_TESTS, True, [
        ("norm_cdf", (0.75,)), ("call_price", at), ("put_price", at),
        ("american_put", (*at, 48)),
        ("american_put", (36.0, 40.0, 0.06, 0.2, 1.0, 32))])


def feed_library() -> Library:
    return Library("feed.cpp", FEED, "", False, [
        ("parse_tick", (line, len(line), Out("d"), Out("i")))
        for line in (b"ACME,101.25,300", b"X,7,1", b",7,1", b"ACME,7,x")],
        FEED_HARNESS, (b"ACME,101.25,300", b"X,7,1"), slowdown=0.25)


def policy_for(root: Path) -> AtlasPolicy:
    return AtlasPolicy(risk_ceiling=Risk.HIGH, approval_at=Risk.HIGH,
                       workspace=root)


def build(atlas: Atlas, pricing: ChangePipeline) -> Atlas:
    """The three catalogued agents as workers. Each reads the accepted
    library and says what its own tool finds there."""

    def patterns() -> dict[str, Any]:
        agent = ModernizationAgent()
        agent.rewrite(pricing.library.source, agent.RULES[:-1])
        return {"left": sum(agent.found.values()),
                "version": pricing.library.version}

    def toolchain() -> dict[str, Any]:
        program = compile_cpp(pricing.library.source + pricing.library.tests)
        checks = [c for name in program.tests
                  for c in program.start(fuel=10 ** 8).run_test(name)]
        return {"tests": len(program.tests),
                "failed": sum(not c.passed for c in checks)}

    def exported() -> dict[str, Any]:
        return {"symbols": len(compile_cpp(
            pricing.library.source).symbols)}

    for name, capability, tool, fn in (
            (AGENTS[0], "modernize", "AST parser", patterns),
            (AGENTS[1], "build-and-test", "C++ toolchain", toolchain),
            (AGENTS[2], "pair-programming", "symbol table", exported)):
        atlas.tool(tool, fn, risk=Risk.LOW, capabilities=capability)
        atlas.worker(name, capability=capability, max_retries=0)
    return atlas


def _work(atlas: Atlas, capability: str, tool: str,
          args: Mapping[str, Any]) -> dict[str, Any]:
    atlas.plan([Step(capability, tool, dict(args))])
    result = atlas.run(tool)
    return result.results[-1].output if result.ok else {}


def blueprint() -> Blueprint:
    bp = Blueprint("C++ Finance AI Skills outcomes", width=66)
    bp.declare(
        # the skills
        "every skill that runs is a complete skill.md",
        # rule 1
        "the modernized library builds, and every pattern is gone",
        "a draft that does not compile is refused with the reason",
        "a refused change leaves the library as it was",
        # rule 2
        "a textbook's prices are reproduced",
        "a draft that breaks a test is refused",
        "modernization changes no result by a single bit",
        # rule 3
        "prices obey every law on random inputs",
        "a draft that passes its tests and breaks a law is refused",
        "the fuzzer finds the read past the end of the line",
        "the fuzzer finds the quantity that overflows",
        "the corrected parser survives the fuzzer",
        # rule 4
        "every accepted change was measured before it was approved",
        "the faster tree is faster, and says by how much",
        "a change that is correct and slower is not approved",
        # rule 5
        "making an exported function inline is refused",
        "changing an exported parameter's type is refused",
        "the ABI at the end holds every symbol it began with",
        # rule 6
        "training without a risk penalty does not start",
        "the admitted policy keeps to its drawdown limit",
        "the policy trained on return alone is refused",
        # rule 7
        "the trained execution agent beats VWAP by more than chance",
        "an agent that leaves shares unsold is refused",
        "an agent that ignores the market is refused",
        "a short backtest proves nothing",
        # rule 8
        "a service that cannot be watched is not deployed",
        "a healthy service raises no alert",
        "a slow feed raises the latency alert",
        "the alert leads to the trace, and the trace to the log",
        "a loss and a stall each raise their own alert",
        # runtime
        "the three agents are wired as Atlas workers and reached",
    )
    return bp


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace", type=Path,
                        default=Path(".c-finance-run"))
    parser.add_argument("--blueprint", action="store_true",
                        help="print what the run promises, without running it")
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--native", action="store_true",
                        help="also build the results with clang++ or g++")
    args = parser.parse_args(argv)

    use_utf8_stdout()
    bp = blueprint()
    if args.blueprint:
        print(bp.listing())
        return 0
    root = Path(args.workspace).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return _run(bp, root, args.seed, args.native)


def _section(title: str) -> None:
    print(f"\n{RULE}\n{title}\n{RULE}")


def _show(report: Report) -> None:
    print(f"  {report.author}: {report.summary}")
    for stage in report.stages:
        print(f"    {'ok     ' if stage.passed else 'refused'} "
              f"{stage.name:<14} {stage.detail[:78]}")


def _run(bp: Blueprint, root: Path, seed: int, native: bool) -> int:
    print(RULE)
    print("C++ Finance AI Skills  (agent-atlas, 2026-09-10)")
    print(RULE)
    print(f"workspace : {root}")
    print("3 agents, 8 governance rules, all enforced here")
    atlas = Atlas(workspace=root, policy=policy_for(root), echo=False,
                  budget=Budget(max_steps=20, max_tool_calls=20))
    production = Production()
    try:
        _skills(bp, root)
        pricing = ChangePipeline(pricing_library(), seed)
        feed = ChangePipeline(feed_library(), seed)
        symbols = compile_cpp(PRICING).symbols
        _modernize(bp, pricing)
        _pair(bp, pricing, seed)
        _parser(bp, feed, pricing.library.source, seed)
        _gates(bp, pricing, feed, symbols)
        (root / "pricing.cpp").write_text(pricing.library.source,
                                          encoding="utf-8")
        (root / "feed.cpp").write_text(feed.library.source, encoding="utf-8")
        _portfolio(bp, seed)
        _execution(bp, seed)
        _production(bp, root, production, pricing.library)
        _section("The runtime")
        build(atlas, pricing)
        outputs = {
            AGENTS[0]: _work(atlas, "modernize", "AST parser", {}),
            AGENTS[1]: _work(atlas, "build-and-test", "C++ toolchain", {}),
            AGENTS[2]: _work(atlas, "pair-programming", "symbol table", {})}
        actors = {row["actor"] for row in atlas.audit.tail(500)}
        for name, output in outputs.items():
            print(f"  {name:<24} {json.dumps(output)}")
        bp.hold("the three agents are wired as Atlas workers and reached",
                tuple(atlas._workers) == AGENTS
                and all(name in actors for name in AGENTS)
                and outputs[AGENTS[0]] == {
                    "left": 0, "version": pricing.library.version}
                and outputs[AGENTS[1]].get("failed") == 0
                and outputs[AGENTS[2]].get("symbols", 0) > len(symbols),
                f"{len(outputs)} workers")
        good = not native or _native([pricing.library, feed.library])
        print()
        code = bp.report(trailer=(
            f"the libraries: {root / 'pricing.cpp'}, {root / 'feed.cpp'}",
            f"for Prometheus and Grafana: {root / 'alerts.yml'}, "
            f"{root / 'dashboard.json'}"))
        return code if good else 1
    finally:
        atlas.close()
        production.stop()


def _native(libraries: Sequence[Library]) -> bool:
    _section("A real compiler")
    compiler = native_compiler()
    if compiler is None:
        print("  neither clang++ nor g++ is installed")
        return False
    good = True
    for library in libraries:
        passed, words = native_check(library, compiler)
        good = good and passed
        print(f"  {library.name:<12} {'ok' if passed else 'FAILED'}  {words}")
    return good


def _skills(bp: Blueprint, root: Path) -> None:
    _section("The skills")
    read = []
    for skill in SKILLS:
        path = root / "skills" / skill.name / "skill.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(write_skill(skill), encoding="utf-8")
        read.append(read_skill(path.read_text(encoding="utf-8")))
        print(f"  {skill.name:<28} {skill.description}")
    bp.hold("every skill that runs is a complete skill.md",
            len(read) == len(SKILLS) == 8
            and all(r["name"] == s.name for r, s in zip(read, SKILLS)),
            f"{len(read)} of the 150 the page counts")


def _modernize(bp: Blueprint, pricing: ChangePipeline) -> None:
    _section("The modernization agent")
    before = pricing.library.source
    agent = ModernizationAgent()
    reports = agent.modernize(pricing)
    for rule, count in agent.found.items():
        print(f"  {count:>2} x {agent.SAYS[rule]}")
    for report in reports:
        _show(report)
    last = reports[-1]
    left = ModernizationAgent()
    left.rewrite(pricing.library.source, agent.RULES[:-1])
    bp.hold("the modernized library builds, and every pattern is gone",
            last.accepted and pricing.library.version == 2
            and not left.found and sum(agent.found.values()) > 20
            and "typedef" not in pricing.library.source,
            f"{sum(agent.found.values())} places, "
            f"{len(before.splitlines())} lines")
    bp.hold("modernization changes no result by a single bit",
            last.accepted and any(s.name == "golden values"
                                  and "bit for bit" in s.detail
                                  for s in last.stages),
            f"{len(pricing.library.golden)} values")
    bp.hold("making an exported function inline is refused",
            reports[0].stopped_at == "ABI"
            and "no longer exported" in reports[0].feedback
            and len(reports) == 2, reports[0].feedback)


def _pair(bp: Blueprint, pricing: ChangePipeline, seed: int) -> None:
    _section("ByteAsk and Copilot")
    byteask = PairProgrammer(AGENTS[1], drafts_for(pricing.library.source))
    copilot = PairProgrammer(AGENTS[2], byteask.drafts)
    was = pricing.library.source, pricing.library.version
    faster = byteask.work(FASTER, pricing)
    for report in faster:
        _show(report)
    bp.hold("a draft that does not compile is refused with the reason",
            faster[0].stopped_at == "build"
            and "use of undeclared identifier 'discount'"
            in faster[0].feedback, faster[0].feedback)
    bp.hold("a draft that breaks a test is refused",
            faster[1].stopped_at == "unit tests"
            and "American.LongstaffSchwartz" in faster[1].feedback,
            faster[1].feedback)
    last = faster[-1]
    bp.hold("the faster tree is faster, and says by how much",
            last.accepted and last.delta < -0.3
            and last.stages[-2].name == "benchmark",
            ", ".join(f"{m.before:,} to {m.after:,}" for m in last.measured
                      if m.name == "american_put"))
    kept = pricing.library.source, pricing.library.version
    slower, wider = (byteask.work(task, pricing)[0]
                     for task in (SLOWER, WIDER))
    _show(slower)
    _show(wider)
    bp.hold("a change that is correct and slower is not approved",
            slower.stopped_at == "approval" and slower.delta > 0.05
            and len(slower.measured) == len(pricing.library.calls),
            slower.feedback)
    bp.hold("changing an exported parameter's type is refused",
            wider.stopped_at == "ABI" and "american_put" in wider.feedback,
            wider.feedback)
    bp.hold("a refused change leaves the library as it was",
            (pricing.library.source, pricing.library.version) == kept
            and kept != was and len(byteask.heard) == 4,
            f"version {kept[1]} after {len(byteask.heard)} refusals")
    added = copilot.work(IMPLIED, pricing)
    for report in added:
        _show(report)
    bp.hold("a draft that passes its tests and breaks a law is refused",
            added[0].stopped_at == "build"
            and added[1].stopped_at == "properties"
            and any(s.name == "unit tests" and s.passed
                    for s in added[1].stages) and added[-1].accepted,
            added[1].feedback)
    final = compile_cpp(pricing.library.source + PRICING_TESTS)
    checks = final.start().run_test("BlackScholes.HullExample")
    bp.hold("a textbook's prices are reproduced",
            len(checks) == 2 and all(c.passed for c in checks),
            " and ".join(f"{c.values[0]:.2f}" for c in checks))
    checker = PropertyChecker(seed + 1)
    broken = [law.name for law in PROPERTIES
              if checker.check(final, law) is not None]
    bp.hold("prices obey every law on random inputs",
            not broken and len(PROPERTIES) == 6,
            f"{len(PROPERTIES)} laws, {checker.cases} fresh cases each")


def _parser(bp: Blueprint, feed: ChangePipeline, pricing: str,
            seed: int) -> None:
    _section("The market-data parser, fuzzed")
    program = compile_cpp(FEED + FEED_HARNESS, "feed.cpp", sanitize=True,
                          coverage=True)
    crash = Fuzzer(program, feed.library.seeds, seed).fuzz()
    print(f"  as found: {crash.reason if crash else 'no crash'}, on "
          f"{crash.data if crash else b''!r}")
    bp.hold("the fuzzer finds the read past the end of the line",
            crash is not None and "out of bounds memory" in crash.reason
            and b"," not in crash.data, crash.reason if crash else "")
    reports = PairProgrammer(AGENTS[1], drafts_for(pricing)).work(OVERRUN,
                                                                  feed)
    for report in reports:
        _show(report)
    bp.hold("the fuzzer finds the quantity that overflows",
            reports[0].stopped_at == "fuzzing"
            and "signed integer overflow" in reports[0].feedback,
            reports[0].feedback)
    fuzzed = next((s for s in reports[-1].stages if s.name == "fuzzing"),
                  Stage("", False, ""))
    bp.hold("the corrected parser survives the fuzzer",
            reports[-1].accepted and fuzzed.passed, fuzzed.detail)


def _gates(bp: Blueprint, pricing: ChangePipeline, feed: ChangePipeline,
           symbols: Mapping[str, str]) -> None:
    accepted = [r for r in pricing.reports if r.accepted]
    order = [[s.name for s in r.stages] for r in accepted]
    bp.hold("every accepted change was measured before it was approved",
            len(accepted) == 3 and all(
                names[-2:] == ["benchmark", "approval"] for names in order)
            and all(len(r.measured) == len(pricing.library.calls)
                    for r in accepted),
            ", ".join(f"{r.delta:+.1%}" for r in accepted))
    now = compile_cpp(pricing.library.source).symbols
    bp.hold("the ABI at the end holds every symbol it began with",
            all(now.get(s) == kind for s, kind in symbols.items())
            and len(now) == len(symbols) + 1,
            f"{len(symbols)} kept, {len(now) - len(symbols)} added")


def _portfolio(bp: Blueprint, seed: int) -> None:
    _section("Rule 6: a portfolio policy, held to its risk")
    try:
        trading.RiskConstraint(0.0, 0.15)
        started = "started"
    except trading.Unsafe as exc:
        started = str(exc)
    print(f"  no penalty: {started}")
    bp.hold("training without a risk penalty does not start",
            "must be more than zero" in started, "lambda = 0 is refused")
    constraint = trading.RiskConstraint(12.0, 0.15)
    trainer = trading.PortfolioTrainer(constraint, seed)
    policy = trainer.train()
    greedy = trading.ReturnOnlyTrainer(constraint, seed).train()
    try:
        kept = trainer.admit(policy)
    except trading.Unsafe as exc:
        print(f"  not admitted: {exc}")
        kept = None
    loose = trainer.evaluate(greedy)
    try:
        trainer.admit(greedy)
        verdict = "admitted"
    except trading.Unsafe as exc:
        verdict = str(exc)
    for name, chosen, found in (("Sharpe - lambda * drawdown", policy, kept),
                                ("return alone", greedy, loose)):
        bets = "/".join(f"{chosen.best(s):g}x" for s in range(3))
        print(f"  {name:<27} calm/mixed/wild {bets:<15}"
              + (f" Sharpe {found.mean_sharpe:.2f}, bad half-year "
                 f"-{found.bad_drawdown:.0%}" if found else ""))
    print(f"  return alone: {verdict}")
    bp.hold("the admitted policy keeps to its drawdown limit",
            kept is not None and kept.bad_drawdown <= constraint.max_drawdown
            and kept.score > 0,
            f"-{kept.bad_drawdown:.1%} against -{constraint.max_drawdown:.0%}"
            if kept else "")
    bp.hold("the policy trained on return alone is refused",
            verdict.startswith("it falls")
            and loose.mean_return > (kept.mean_return if kept else 0),
            verdict)


def _execution(bp: Blueprint, seed: int) -> None:
    _section("Rule 7: an execution agent, against VWAP")
    agent = trading.ExecutionTrainer(seed).train()
    hasty = trading.ExecutionTrainer(seed, finishes=False).train()
    tried = {
        "the trained agent": trading.validate_execution(agent, seed),
        "one that may not finish": trading.validate_execution(hasty, seed),
        "all at the open": trading.validate_execution(
            lambda seen: float(seen.left), seed),
        "the agent, on 20 days": trading.validate_execution(agent, seed, 20)}
    for name, found in tried.items():
        print(f"  {name:<24} shortfall {found.shortfall:6.1f} bp, VWAP "
              f"{found.benchmark:4.1f} bp: "
              f"{'accepted' if found.accepted else found.reason}")
    best, unfinished, open_, short = tried.values()
    bp.hold("the trained execution agent beats VWAP by more than chance",
            best.accepted and best.certain > 0
            and best.shortfall < best.benchmark,
            f"saves {best.margin:.1f} bp, at least {best.certain:.1f}")
    bp.hold("an agent that leaves shares unsold is refused",
            not unfinished.accepted and unfinished.unfilled > 0,
            unfinished.reason)
    bp.hold("an agent that ignores the market is refused",
            not open_.accepted and "above VWAP" in open_.reason,
            open_.reason)
    bp.hold("a short backtest proves nothing",
            not short.accepted and "too few" in short.reason, short.reason)


def _production(bp: Blueprint, root: Path, production: Production,
                library: Library) -> None:
    _section("Rule 8: in production, and watched")
    clock, where = production.clock, production.collector.url
    try:
        production.deploy(PricingService(library, clock, where,
                                         instrumented=False))
        words = "deployed"
    except SkillError as exc:
        words = str(exc)
    print(f"  a bare service: {words}")
    bp.hold("a service that cannot be watched is not deployed",
            words.startswith("not deployed: no latency metric")
            and "no trace" in words and "no log" in words, words)
    service = PricingService(library, clock, where)
    production.deploy(service)
    rng = random.Random(7)

    def traffic(n: int, count: int = 20) -> None:
        for _ in range(count):
            service.price("call_price", rng.uniform(80, 120), 100.0, 0.02,
                          0.2, 0.5)
        service.price("american_put", 95.0, 100.0, 0.02, 0.2, 0.5, 24)
        service.pnl.set(1000.0 * n)

    healthy = production.watch(180, traffic)
    print(f"  three healthy minutes: {healthy or 'no alert'}")
    bp.hold("a healthy service raises no alert",
            not healthy and len(production.collector.spans) > 500,
            f"{len(production.collector.spans)} spans, "
            f"{len(production.monitor.points)} series")
    service.quote_delay = 0.02
    began = clock.now
    slow = production.watch(120, traffic)
    service.quote_delay = 0.0002
    print(f"  the quote feed slows to 20 ms: {slow}")
    bp.hold("a slow feed raises the latency alert",
            list(slow) == ["PricingLatencyHigh"],
            f"after {next(iter(slow.values()), 0):.0f} s")
    worst = production.collector.slowest("request", began, clock.now)
    parts = production.collector.trace(worst.trace_id) if worst else []
    blame = max((s for s in parts if s.name != "request"),
                key=lambda s: s.end - s.start, default=None)
    logs = production.collector.logs(worst.trace_id) if worst else []
    warned = [r for r in logs if r["level"] == "WARN"]
    if blame is not None and warned:
        print(f"  its slowest trace: {blame.name} took "
              f"{(blame.end - blame.start) * 1000:.0f} ms; its log: "
              f"{warned[0]['message']}")
    bp.hold("the alert leads to the trace, and the trace to the log",
            blame is not None and blame.name == "fetch_quote"
            and len(warned) == 1 and warned[0]["span_id"] == blame.span_id,
            "fetch_quote, and the backup feed")
    calm = production.watch(90, traffic)

    def losing(n: int) -> None:
        traffic(n)
        service.pnl.set(20_000.0 - 15_000.0 * n)

    loss = production.watch(90, losing)
    production.watch(75, traffic)

    def stalled(n: int) -> None:
        service.pnl.set(20_000.0)

    stall = production.watch(150, stalled)
    print(f"  the book falls 75,000: {loss}\n  requests stop: {stall}")
    bp.hold("a loss and a stall each raise their own alert",
            "TradingLossDeep" in loss and "PricingLatencyHigh" not in loss
            and "PricingThroughputLow" in stall
            and "PricingThroughputLow" not in {**calm, **loss},
            f"{len(ALERTS)} rules, one for each")
    (root / "alerts.yml").write_text(
        telemetry.rules_file("c-finance", ALERTS), encoding="utf-8")
    (root / "dashboard.json").write_text(
        telemetry.dashboard("C++ Finance", PANELS), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
