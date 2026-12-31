"""Multi-Agent Financial Trading System: four agents, four made-up markets, and
an honest look at what they earned.

The page's agents watch a market each, learn as they go, elect a leader and
trade with made-up money. That runs here, under its six rules. What the page
does not ask is whether any of it is better than doing nothing. So at the end
``luckcheck``, a program for everybody, tests the agents' own trades.

What the page names and this module substitutes:

* ``Feed``, four made-up markets with the faults that real feeds have, for
  streams from an exchange. Nothing here can place a real order.
* ``Topics``, for Redis or ZeroMQ, with the same three calls.
* ``Dashboard``, an ASGI application. FastAPI and uvicorn can carry it as it
  is, and without them ``serve`` does, on this computer only.

Definitions that are this module's, not the page's:

* **An outlier** is a change more than ``WILD`` times the usual one. If the
  next ticks stay there it was no fault but a jump, and is believed.
* **Sharpe** is the mean change of the balance over its spread, for the last
  ``WINDOW`` ticks, as for a year of 252.
* **Adjusting risk** is a tenth more while Sharpe is above 0.5 and the balance
  above 1000, and a fifth less otherwise. At 1000 or below nothing is bought.
* **A leader** has the votes of more than half of the agents who are heard. It
  says how much of its money each may use, for one term, and no longer.
* **Bounded** is that no account can spend what it does not have. There is no
  credit and no selling of what one does not own.

Not built:

* real money, and a broker's API to it.
* the ZIP and the Gumroad product: the whole of it is free.

    python -m atlas.systems.multi_agent_financial_trading_system
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import math
import random
import secrets
import shutil
import statistics
import threading
import urllib.error
import urllib.request
from collections import Counter, deque
from dataclasses import dataclass
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping

from .. import catalog
from ..blueprint import Blueprint
from ..budget import Budget, CircuitBreaker
from ..console import RULE, use_utf8_stdout
from ..errors import Refusal
from ..model import Risk, Step
from ..policy import Policy
from ..runtime import Atlas
from . import luckcheck_test as luck
from .luckcheck_prices import Prices

BALANCE = 10_000.0
COMMISSION = 0.001
FLOOR = 1000.0
GOOD = 0.5
WINDOW = 60
WILD = 8.0
TERM = 50                                   # ticks from one election to the next
FRESH = 10                                  # and so long somebody is heard
MARKETS = {"StockAgent": "stock", "CryptoAgent": "crypto", "NFTAgent": "nft",
           "BettingAgent": "betting"}


# ---------------------------------------------------------------------------
# Markets that nobody traded in, and what is wrong with their feeds
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Tick:
    market: str
    time: int
    price: float


class Feed:
    """One price for each time, and between them what a feed sends by mistake.
    """

    #: start, change a day, spread of it, and how much of it goes on tomorrow
    KINDS = {"stock": (180.0, .0003, .012, .0), "crypto": (42_000.0, .0006,
             .035, .0), "nft": (11.0, -.0004, .06, .0),
             "betting": (2.4, .0, .025, .0)}

    def __init__(self, market: str, seed: int, jump: int = 0):
        self.market, self.luck = market, random.Random(f"{market} {seed}")
        self.jump = jump                    # when the price really doubles
        self.price = self.KINDS[market][0]
        self.last = 0.0
        self.sent: Counter[str] = Counter()
        self.true: list[float] = []

    def at(self, time: int) -> list[Tick]:
        _, drift, wide, keeps = self.KINDS[self.market]
        self.last = drift + keeps * self.last + self.luck.gauss(0, wide)
        self.price *= math.exp(self.last)
        if time == self.jump:
            self.price *= 2
        price = round(self.price, 6)
        self.true.append(price)
        out = [Tick(self.market, time, price)]
        if self.luck.random() < .12:
            kind, spam = self.luck.choice((
                ("outlier", Tick(self.market, time, price * 30)),
                ("outlier", Tick(self.market, time, price / 40)),
                ("negative", Tick(self.market, time, -price)),
                ("no number", Tick(self.market, time, math.nan)),
                ("late", Tick(self.market, time - 9, price * 1.01)),
                ("stranger", Tick("forex", time, price))))
            self.sent[kind] += 1
            out.insert(self.luck.randrange(2), spam)
        return out


class SpamController:
    """Between a feed and an agent. It lets through one good price for each
    time, and counts what it keeps back."""

    #: So many in a row at a new level are a jump, and no fault.
    BELIEVED = 3

    def __init__(self, market: str):
        self.market = market
        self.time = -1
        self.kept: deque[float] = deque(maxlen=60)
        self.changes: deque[float] = deque(maxlen=60)
        self.odd: list[Tick] = []
        self.refused: Counter[str] = Counter()

    def clean(self, tick: Tick) -> Tick | None:
        why = self._wrong(tick)
        if why == "outlier":
            # is it like the odd one of the time before?
            near = [o for o in self.odd if o.time < tick.time
                    and abs(math.log(tick.price / o.price))
                    < WILD * self._usual()]
            self.odd = [*near, tick]
            if len(self.odd) >= self.BELIEVED:
                why = ""
        if why:
            self.refused[why] += 1
            return None
        if self.kept and not self.odd:
            self.changes.append(abs(math.log(tick.price / self.kept[-1])))
        self.odd = []
        self.time = tick.time
        self.kept.append(tick.price)
        return tick

    def _usual(self) -> float:
        return max(.004, statistics.median(self.changes)) \
            if len(self.changes) >= 5 else .1

    def _wrong(self, tick: Tick) -> str:
        if tick.market != self.market:
            return "stranger"
        if not (isinstance(tick.price, (int, float))
                and math.isfinite(tick.price)):
            return "no number"
        if tick.price <= 0:
            return "negative"
        if tick.time <= self.time:
            return "late"
        # over several times without a price, more change is usual
        steps = max(1, tick.time - self.time) ** .5
        if self.kept and abs(math.log(tick.price / self.kept[-1])) \
                > WILD * self._usual() * steps:
            return "outlier"
        return ""


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------

class Topics:
    """Who listens to a topic gets what is said there, in that order."""

    def __init__(self) -> None:
        self.queues: dict[str, list[asyncio.Queue[Any]]] = {}
        self.said: Counter[str] = Counter()

    def subscribe(self, topic: str) -> "asyncio.Queue[Any]":
        queue: asyncio.Queue[Any] = asyncio.Queue()
        self.queues.setdefault(topic, []).append(queue)
        return queue

    def publish(self, topic: str, message: Any) -> None:
        self.said[topic] += 1
        for queue in self.queues.get(topic, ()):
            queue.put_nowait(message)


def read(queue: "asyncio.Queue[Any]") -> list[Any]:
    """All that has come so far."""
    out = []
    while not queue.empty():
        out.append(queue.get_nowait())
    return out


# ---------------------------------------------------------------------------
# Learning, measuring and paying
# ---------------------------------------------------------------------------

class OnlinePredictor:
    """The next change from the last five, by passive-aggressive regression:
    it stays as it is while it is right to within ``slack``, and otherwise
    moves just as far as it must, but no farther than ``most``."""

    def __init__(self, inputs: int = 5, slack: float = .1, most: float = .02):
        self.weights = [0.0] * (inputs + 1)
        self.inputs, self.slack, self.most = inputs, slack, most

    def features(self, changes: list[float]) -> list[float] | None:
        if len(changes) < 20:
            return None
        wide = statistics.pstdev(changes[-20:]) or 1e-9
        return [c / wide for c in changes[-self.inputs:]] + [1.0]

    def predict(self, x: list[float]) -> float:
        return math.fsum(w * v for w, v in zip(self.weights, x))

    def learn(self, x: list[float], truth: float) -> None:
        wrong = truth - self.predict(x)
        loss = abs(wrong) - self.slack
        if loss > 0:
            step = min(self.most, loss / math.fsum(v * v for v in x))
            self.weights = [w + math.copysign(step, wrong) * v
                            for w, v in zip(self.weights, x)]


class SlidingMetrics:
    """The mean error and the Sharpe ratio of the last ticks."""

    def __init__(self, size: int = WINDOW):
        self.errors: deque[float] = deque(maxlen=size)
        self.gains: deque[float] = deque(maxlen=size)

    @property
    def mae(self) -> float:
        return math.fsum(self.errors) / len(self.errors) if self.errors \
            else 0.0

    @property
    def sharpe(self) -> float:
        if len(self.gains) < 10:
            return 0.0
        wide = statistics.pstdev(self.gains)
        return statistics.fmean(self.gains) / wide * math.sqrt(252) \
            if wide > 1e-12 else 0.0


class Account:
    """Made-up money. It begins with a set amount, each trade costs a
    commission, and nothing can be spent that is not there."""

    def __init__(self, balance: float = BALANCE,
                 commission: float = COMMISSION):
        if not (0 < balance <= BALANCE):
            raise Refusal(f"an account begins with at most {BALANCE:,.0f}")
        if commission < COMMISSION:
            raise Refusal(f"the commission is {COMMISSION}, and not less")
        self.cash, self.units, self.commission = balance, 0.0, commission
        self.paid = 0.0

    def worth(self, price: float) -> float:
        return self.cash + self.units * price

    def order(self, units: float, price: float) -> float:
        """Buy, or sell if ``units`` is less than nothing."""
        if not (math.isfinite(units) and math.isfinite(price) and price > 0):
            raise Refusal("this is no order")
        value = units * price
        fee = abs(value) * self.commission
        if value + fee > self.cash + 1e-9:
            raise Refusal(f"it costs {value + fee:,.2f}, and there are "
                          f"{self.cash:,.2f}")
        if self.units + units < -1e-12:
            raise Refusal("it would sell what it does not have")
        self.cash = max(0.0, self.cash - value - fee)
        self.units = max(0.0, self.units + units)
        self.paid += fee
        return fee


# ---------------------------------------------------------------------------
# The agents
# ---------------------------------------------------------------------------

@dataclass
class Intent:
    """What an agent wants to have done at the next price."""

    agent: str
    share: float                            # of its money in the market
    time: int                               # of the price that it saw


class BaseAgent:
    """Watches one market. What is said to the others goes over the topics."""

    def __init__(self, name: str, topics: Topics):
        self.name, self.market = name, MARKETS[name]
        self.topics = topics
        self.control = SpamController(self.market)
        self.predictor = OnlinePredictor()
        self.metrics = SlidingMetrics()
        self.account = Account()
        self.risk = .2
        self.cap = 1.0                      # what the leader allows
        self.leader, self.term = "", 0
        self.paused = False
        self.prices: list[float] = []
        self.times: list[int] = []
        self.changes: list[float] = []
        self.guess: tuple[list[float], float] | None = None
        self.before = BALANCE
        self.peers: dict[str, dict[str, Any]] = {}
        self.votes: dict[int, dict[str, str]] = {}
        self.orders: list[tuple[int, float, float]] = []
        self.ticks = topics.subscribe(f"ticks.{self.market}")
        self.heard = topics.subscribe("metrics")
        self.ballots = topics.subscribe("votes")
        self.plans = topics.subscribe("strategy")

    # -- the market -------------------------------------------------------

    def see(self) -> Intent | None:
        """Take what the feed sent, learn from it, and want something."""
        wanted = None
        for raw in read(self.ticks):
            tick = self.control.clean(raw)
            if tick is None:
                continue
            if self.prices:
                self.changes.append(math.log(tick.price / self.prices[-1]))
            self.prices.append(tick.price)
            self.times.append(tick.time)
            self.learn()
            self.govern()
            wanted = self.want()
        return wanted

    def learn(self) -> None:
        """Hold the last guess against what came, and make the next one."""
        if self.guess and self.changes:
            x, said = self.guess
            wide = statistics.pstdev(self.changes[-21:-1]) or 1e-9
            truth = max(-4.0, min(4.0, self.changes[-1] / wide))
            self.metrics.errors.append(abs(truth - said))
            self.predictor.learn(x, truth)
        x_ = self.predictor.features(self.changes)
        self.guess = (x_, self.predictor.predict(x_)) if x_ else None
        now = self.account.worth(self.prices[-1])
        self.metrics.gains.append(now / self.before - 1)
        self.before = now

    def govern(self) -> None:
        """More risk only for who does well and has something to lose."""
        if self.balance <= FLOOR:
            self.risk = 0.0
        elif self.metrics.sharpe > GOOD:
            self.risk = min(.9, max(self.risk, .05) * 1.1)
        else:
            self.risk = max(.05, self.risk * .8)

    @property
    def balance(self) -> float:
        return self.account.worth(self.prices[-1]) if self.prices \
            else self.account.cash

    def want(self) -> Intent | None:
        if self.guess is None:
            return None
        inside = self.account.units > 0
        # going in and out has to pay for itself
        good = self.guess[1] > (0 if inside else .08)
        share = min(self.risk, self.cap) if good and not self.paused else 0.0
        if (share > 0) == inside:
            return None
        return Intent(self.name, share, self.times[-1])

    # -- the others -------------------------------------------------------

    @property
    def leads(self) -> bool:
        """For its term, and no longer: who was away may not know that another
        has been chosen."""
        return self.leader == self.name \
            and (self.times[-1] + 1) // TERM == self.term

    def aware(self) -> dict[str, Any]:
        """Tell everybody how it stands."""
        said = {"agent": self.name, "time": self.times[-1],
                "balance": round(self.balance, 2),
                "mae": round(self.metrics.mae, 4),
                "sharpe": round(self.metrics.sharpe, 3),
                "leader": self.leads}
        self.topics.publish("metrics", said)
        return said

    def vote(self, term: int) -> None:
        """For the peer who did best, by what was heard. Nobody can vote for
        itself."""
        for said in read(self.heard):
            # what somebody said long ago does not show that it is there
            if said["time"] >= self.times[-1] - FRESH:
                self.peers[said["agent"]] = said
        others = [p for n, p in self.peers.items() if n != self.name]
        if others:
            best = max(others, key=lambda p: (p["sharpe"], p["balance"],
                                              p["agent"]))
            self.topics.publish("votes", {
                "term": term, "by": self.name, "for": best["agent"]})

    def count(self, term: int) -> None:
        """A leader needs more than half of all who are heard."""
        for ballot in read(self.ballots):
            # one voice each, and only the first
            self.votes.setdefault(ballot["term"], {}).setdefault(
                ballot["by"], ballot["for"])
        votes = self.votes.pop(term, {})
        self.leader, self.term = "", term
        for name, count in Counter(votes.values()).most_common(1):
            if 2 * count > len(self.peers):
                self.leader = name
        self.cap = 1.0
        self.peers.clear()

    def lead(self) -> dict[str, Any] | None:
        """The leader's plan for this term: who may risk how much."""
        if self.leader != self.name:
            return None
        plan = {"term": self.term, "by": self.name, "caps": {
            n: .9 if s > GOOD else .5 if s > 0 else .2
            for n, s in self.standing.items()}}
        self.topics.publish("strategy", plan)
        return plan

    standing: Mapping[str, float] = {}

    def follow(self) -> None:
        for plan in read(self.plans):
            if plan["by"] == self.leader and plan["term"] == self.term:
                self.cap = float(plan["caps"].get(self.name, .2))


class StockAgent(BaseAgent):
    """Shares."""


class CryptoAgent(BaseAgent):
    """Coins."""


class NFTAgent(BaseAgent):
    """The floor price of a collection."""


class BettingAgent(BaseAgent):
    """The odds of a bet."""


# ---------------------------------------------------------------------------
# The mesh, and Atlas's gate before each order
# ---------------------------------------------------------------------------

class Mesh:
    """Four agents and their markets, one tick after the other."""

    def __init__(self, work: Path, seed: int = 38, jump: int = 150):
        self.topics = Topics()
        self.agents: dict[str, BaseAgent] = {
            kind.__name__: kind(kind.__name__, self.topics)
            for kind in (StockAgent, CryptoAgent, NFTAgent, BettingAgent)}
        self.feeds = {n: Feed(MARKETS[n], seed, jump if n == "CryptoAgent"
                              else 0) for n in self.agents}
        self.time = 0
        self.silent: set[str] = set()       # who fell over
        self.leaders: list[tuple[int, str]] = []
        self.plans: list[dict[str, Any]] = []
        self.intents: list[Intent] = []
        self.refused: list[str] = []
        self.lags: list[int] = []           # from the decision to the price
        self.state: dict[str, dict[str, Any]] = {}
        self.atlas = Atlas(workspace=work, policy=Policy(
            risk_ceiling=Risk.MEDIUM, approval_at=Risk.HIGH, workspace=work),
            echo=False, budget=Budget(max_steps=20_000, max_tool_calls=20_000,
                                      max_seconds=900))
        for name in self.agents:
            self.atlas.tool(f"trade_{MARKETS[name]}", self._trade(name),
                            risk=Risk.MEDIUM, capabilities=name)
            self.atlas.worker(name, capability=name, max_retries=0,
                              breaker=CircuitBreaker(threshold=1000))

    def _trade(self, name: str) -> Callable[[float], dict[str, float]]:
        def trade(share: float) -> dict[str, float]:
            return self.fill(name, share)
        return trade

    def fill(self, name: str, share: float) -> dict[str, float]:
        """Fill what was wanted before, at the price of now."""
        agent = self.agents[name]
        account, price = agent.account, agent.prices[-1]
        worth = account.worth(price)
        if share > 0 and worth <= FLOOR:
            raise Refusal(f"{name} has {worth:,.0f} left, and stops")
        units = share * worth / (price * (1 + account.commission)) \
            - account.units
        fee = account.order(units, price)
        agent.orders.append((agent.times[-1], units, price))
        return {"units": units, "price": price, "fee": fee}

    def tick(self) -> None:
        """One time step for everybody."""
        due, self.intents = self.intents, []
        asyncio.run(self._step(due))
        self.time += 1

    async def _step(self, due: list[Intent]) -> None:
        for name, feed in self.feeds.items():
            for tick in feed.at(self.time):
                self.topics.publish(f"ticks.{feed.market}", tick)
        awake = [a for n, a in self.agents.items() if n not in self.silent]

        async def see(agent: BaseAgent) -> Intent | None:
            await asyncio.sleep(0)
            return agent.see()
        wanted = await asyncio.gather(*map(see, awake))
        self.intents = [w for w in wanted if w]
        await asyncio.to_thread(self._orders, due)
        if self.time and self.time % 10 == 0 or self.time % TERM == TERM - 1:
            for agent in awake:
                self.state[agent.name] = agent.aware()
        if self.time % TERM == TERM - 1:
            self.elect(awake)

    def _orders(self, due: list[Intent]) -> None:
        for intent in due:
            if intent.agent in self.silent:
                continue
            self.atlas.plan([Step(intent.agent, f"trade_{MARKETS[intent.agent]}",
                                  {"share": intent.share})])
            done = self.atlas.run("trade")
            self.lags.append(self.agents[intent.agent].times[-1]
                             - intent.time)
            self.refused += [str(r.error) for r in done.results if r.error]

    def elect(self, awake: list[BaseAgent]) -> None:
        """Everybody votes, everybody counts, and the leader says its plan."""
        term = self.time // TERM + 1
        for agent in awake:
            agent.vote(term)
        for agent in awake:
            agent.standing = {n: p["sharpe"] for n, p in agent.peers.items()}
            agent.count(term)
        self.plans += [p for a in awake if (p := a.lead())]
        for agent in awake:
            agent.follow()
        self.leaders.append((term, awake[0].leader if awake else ""))
        for agent in awake:
            self.state[agent.name] = agent.aware()

    def run(self, ticks: int) -> None:
        for _ in range(ticks):
            self.tick()

    def close(self) -> None:
        self.atlas.close()


# ---------------------------------------------------------------------------
# The dashboard
# ---------------------------------------------------------------------------

PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Four agents</title></head><body><h1>Four agents</h1>
<p>Made-up markets and made-up money.</p><table><thead><tr><th>agent</th>
<th>balance</th><th>MAE</th><th>Sharpe</th><th>leader</th></tr></thead>
<tbody>{rows}</tbody></table></body></html>"""


class Dashboard:
    """An ASGI application: ``app.mount("/", Dashboard(mesh))`` in FastAPI, or
    ``serve``. Anybody on this computer may look, and who has the word may
    pause an agent."""

    def __init__(self, mesh: Mesh, word: str = ""):
        self.mesh, self.word = mesh, word or secrets.token_urlsafe(16)

    async def __call__(self, scope: Mapping[str, Any], receive: Callable[
            [], Awaitable[dict[str, Any]]], send: Callable[
            [dict[str, Any]], Awaitable[None]]) -> None:
        if scope["type"] == "lifespan":
            while True:
                kind = (await receive())["type"]
                await send({"type": f"{kind}.complete"})
                if kind == "lifespan.shutdown":
                    return
        if scope["type"] != "http":
            return
        body, more = b"", True
        while more:
            part = await receive()
            body += part.get("body", b"")
            more = part.get("more_body", False) and len(body) < 10_000
        head = {k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in scope["headers"]}
        path = str(scope["path"])[len(scope.get("root_path", "")):] \
            if str(scope["path"]).startswith(scope.get("root_path") or "\0") \
            else str(scope["path"])
        status, kind, text = self.answer(scope["method"], path or "/", head,
                                         body)
        data = text.encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", kind.encode()),
                                (b"content-length", str(len(data)).encode()),
                                (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": data})

    def answer(self, method: str, path: str, head: Mapping[str, str],
               body: bytes) -> tuple[int, str, str]:
        def said(status: int, value: Any) -> tuple[int, str, str]:
            return status, "application/json", json.dumps(value)
        state = [dict(s) for _, s in sorted(self.mesh.state.items())]
        if method == "GET" and path == "/":
            rows = "".join(
                f"<tr><td>{s['agent']}</td><td>{s['balance']:,.2f}</td><td>"
                f"{s['mae']}</td><td>{s['sharpe']}</td><td>"
                f"{'yes' if s['leader'] else ''}</td></tr>" for s in state)
            return 200, "text/html; charset=utf-8", PAGE.replace("{rows}",
                                                                 rows)
        if method == "GET" and path == "/metrics":
            return said(200, {"time": self.mesh.time, "agents": state})
        if method == "POST" and path == "/control":
            if not hmac.compare_digest(head.get("x-word", "").encode(),
                                       self.word.encode()):
                return said(403, {"error": "who are you?"})
            try:
                asked = json.loads(body)
                agent = self.mesh.agents[asked["agent"]]
                agent.paused = {"pause": True, "resume": False}[
                    asked["action"]]
            except (ValueError, KeyError, TypeError, RecursionError):
                return said(400, {"error": "say an agent, and pause or "
                                           "resume"})
            return said(200, {"agent": agent.name, "paused": agent.paused})
        return said(404, {"error": "there is no such page"})


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64
    owner: Any


class _Handler(BaseHTTPRequestHandler):
    """Carries an ASGI application where there is no uvicorn."""

    server: _Server
    timeout = 30

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _carry(self) -> None:
        size = self.headers.get("Content-Length") or "0"
        body = self.rfile.read(min(int(size), 10_000)) \
            if size.isdigit() else b""
        parts: list[dict[str, Any]] = []

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(part: dict[str, Any]) -> None:
            parts.append(part)
        asyncio.run(self.server.owner({
            "type": "http", "method": self.command, "path": self.path,
            "headers": [(k.encode("latin-1"), v.encode("latin-1"))
                        for k, v in self.headers.items()]}, receive, send))
        if not parts:
            self.send_error(500)
            return
        self.send_response(parts[0]["status"])
        for name, value in parts[0]["headers"]:
            self.send_header(name.decode(), value.decode())
        self.end_headers()
        self.wfile.write(parts[1]["body"])

    do_GET = do_POST = _carry               # noqa: N815 - the base's names


@dataclass
class Served:
    url: str
    httpd: _Server

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def serve(app: Dashboard, port: int = 0) -> Served:
    httpd = _Server(("127.0.0.1", port), _Handler)
    httpd.owner = app
    threading.Thread(target=httpd.serve_forever, kwargs={
        "poll_interval": .05}, daemon=True).start()
    return Served(f"http://127.0.0.1:{httpd.server_address[1]}", httpd)


# ---------------------------------------------------------------------------
# What it was worth
# ---------------------------------------------------------------------------

def tested(agent: BaseAgent) -> luck.Result | None:
    """The agent's times in the market, through luckcheck: as if all the money
    had gone in and out."""
    first = date(2020, 1, 1)
    days = [first + timedelta(days=t) for t in agent.times]
    prices = Prices(days, agent.prices)
    orders, inside = [], False
    for time, units, _ in agent.orders:
        now = units > 0
        if now != inside:
            orders.append(luck.Order(first + timedelta(days=time), now))
            inside = now
    if not orders:
        return None
    return luck.replay(prices, orders, luck.Terms(
        BALANCE, COMMISSION, tried=len(MARKETS)))[0]


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

def blueprint() -> Blueprint:
    bp = Blueprint("Multi-Agent Financial Trading outcomes", width=66)
    bp.declare(
        # rule 1
        "no spam reaches an agent, and no good price is kept back",
        "a price that really doubles is believed after three ticks",
        # rule 2
        "risk grows only with Sharpe above 0.5 and more than 1000 left",
        "at 1000 or less nothing is bought any more",
        # rule 3
        "each term has the leader that most peers chose, by performance",
        "the others keep to the leader's plan, and to nobody else's",
        "if the leader falls silent, the next election finds another",
        # rule 4
        "each agent tells its balance, MAE, Sharpe and whether it leads",
        # rule 5
        "the dashboard shows what the agents told, live",
        "who has the word can pause an agent, and nobody else",
        # rule 6
        "each begins with 10000, and each trade costs a thousandth",
        "nobody spends what is not there, or sells what it has not",
        # the design
        "an agent decides on one price and is filled at the next",
        "the predictor learns a pattern where there is one",
        "luckcheck does not call what they earned skill",
        "the page's four agents are the ones that run",
    )
    return bp


def _section(title: str) -> None:
    print(f"\n{title}\n{'-' * len(title)}")


def _why(attempt: Callable[[], Any]) -> str:
    try:
        attempt()
    except Refusal as exc:
        return str(exc)
    return ""


def _run(bp: Blueprint, root: Path) -> int:
    print(RULE)
    print("Multi-Agent Financial Trading System  (agent-atlas, 2026-05-07)")
    print(RULE)
    demo = root / "demo"
    if demo.exists():
        shutil.rmtree(demo)
    demo.mkdir()
    print(f"workspace : {demo}")
    mesh = Mesh(demo)
    try:
        _markets(bp, mesh)
        _leaders(bp, mesh)
        _money(bp, mesh)
        _board(bp, mesh)
        _worth(bp, mesh)
        page = {a.name for a in catalog.get(
            "multi-agent-financial-trading-system").agents}
        working = json.dumps(mesh.atlas.summary())
        bp.hold("the page's four agents are the ones that run",
                page == set(mesh.agents) and all(n in working for n in page),
                ", ".join(sorted(page)))
        print()
        return bp.report()
    finally:
        mesh.close()


def _markets(bp: Blueprint, mesh: Mesh) -> None:
    _section("Four markets")
    mesh.run(300)
    sent = sum((f.sent for f in mesh.feeds.values()), Counter[str]())
    kept = sum((a.control.refused for a in mesh.agents.values()),
               Counter[str]())
    clean = True
    for name, agent in mesh.agents.items():
        true = mesh.feeds[name].true
        # the doubling costs two prices, until it is believed
        clean &= all(true[t] == p for t, p in zip(agent.times, agent.prices))
        clean &= len(agent.prices) == 300 - 2 * (name == "CryptoAgent")
        print(f"  {name:<13} {len(agent.prices)} prices, kept back "
              + ", ".join(f"{n} {k}" for k, n in sorted(
                  agent.control.refused.items())))
    bp.hold("no spam reaches an agent, and no good price is kept back",
            clean and len(sent) == 5
            and sum(kept.values()) == sum(sent.values()) + 2,
            f"{sum(sent.values())} of {sum(sent.values())} kept back")
    crypto = mesh.agents["CryptoAgent"]
    bp.hold("a price that really doubles is believed after three ticks",
            crypto.times[148:152] == [148, 149, 152, 153]
            and crypto.prices[150] > 1.5 * crypto.prices[149],
            "at 150, believed at 152")


def _leaders(bp: Blueprint, mesh: Mesh) -> None:
    _section("Leaders")
    for term, name in mesh.leaders:
        print(f"  term {term}: {name or 'nobody has more than half'}")
    led = [name for _, name in mesh.leaders if name]
    votes = _election([("StockAgent", 2.0), ("CryptoAgent", 1.0),
                       ("NFTAgent", -1.0), ("BettingAgent", .2)])
    bp.hold("each term has the leader that most peers chose, by performance",
            len(mesh.leaders) == 6 and len(led) >= 4
            and votes == {"StockAgent"}, "3 of 4 votes for the best")
    agent = mesh.agents["NFTAgent"]
    agent.leader, agent.term = "StockAgent", 99
    caps = []
    for by, term, cap in (("BettingAgent", 99, .77), ("StockAgent", 98, .66),
                          ("StockAgent", 99, .55)):
        mesh.topics.publish("strategy", {"by": by, "term": term,
                                         "caps": {"NFTAgent": cap}})
        before = agent.cap
        agent.follow()
        caps.append(agent.cap != before)
    agent.risk = .9
    agent.guess = ([0.0] * 5 + [1.0], 9.0)
    units, agent.account.units = agent.account.units, 0.0
    want = agent.want()
    agent.account.units = units
    bp.hold("the others keep to the leader's plan, and to nobody else's",
            caps == [False, False, True] and want is not None
            and want.share == .55 and len(mesh.plans) == len(led),
            f"{len(mesh.plans)} plans")
    gone = led[-1]
    mesh.silent.add(gone)
    mesh.run(100)
    after = [n for _, n in mesh.leaders[-2:]]
    print(f"  {gone} falls silent. Then: {', '.join(n or '-' for n in after)}")
    mesh.silent.clear()                     # it comes back, and leads nobody
    mesh.run(10)
    bp.hold("if the leader falls silent, the next election finds another",
            gone not in after and any(after)
            and sum(a.leads for a in mesh.agents.values()) <= 1,
            next(filter(None, after), ""))


def _election(standing: list[tuple[str, float]]) -> set[str]:
    """One vote among agents who said how they stand."""
    topics = Topics()
    agents = [BaseAgent(name, topics) for name, _ in standing]
    for agent in agents:
        agent.times = [49]
    for name, sharpe in standing:
        topics.publish("metrics", {"agent": name, "sharpe": sharpe,
                                   "balance": BALANCE, "time": 49})
    for agent in agents:
        agent.vote(1)
    # somebody who votes twice has one voice
    for _ in range(5):
        topics.publish("votes", {"term": 1, "by": "NFTAgent",
                                 "for": "NFTAgent"})
    for agent in agents:
        agent.count(1)
    return {a.leader for a in agents}


def _money(bp: Blueprint, mesh: Mesh) -> None:
    _section("Money")
    agent = BaseAgent("StockAgent", Topics())
    agent.prices = [100.0]
    rows = []
    for balance, gain in ((10_000.0, .01), (10_000.0, -.01), (1_000.0, .01)):
        agent.account.cash = balance
        agent.metrics = SlidingMetrics()
        agent.metrics.gains.extend([gain, gain / 2] * 10)
        agent.risk = .2
        agent.govern()
        rows.append(agent.risk)
        print(f"  balance {balance:>8,.0f}, Sharpe "
              f"{agent.metrics.sharpe:7.1f}: risk 0.20 becomes {rows[-1]:.2f}")
    bp.hold("risk grows only with Sharpe above 0.5 and more than 1000 left",
            rows[0] > .2 > rows[1] > rows[2] == 0, "0.22, 0.16, 0")
    poor = mesh.agents["BettingAgent"]
    saved = poor.account.cash, poor.account.units
    poor.account.cash, poor.account.units = 1000.0, 0.0
    said = _why(lambda: mesh.fill("BettingAgent", .5))
    poor.account.cash, poor.account.units = saved
    bp.hold("at 1000 or less nothing is bought any more", "stops" in said,
            said)
    count = sum(len(a.orders) for a in mesh.agents.values())
    fair = all(math.isclose(a.account.paid, COMMISSION * math.fsum(
        abs(u) * p for _, u, p in a.orders), rel_tol=1e-9)
        for a in mesh.agents.values())
    whole = all(math.isclose(a.account.cash, BALANCE - math.fsum(
        u * p for _, u, p in a.orders) - a.account.paid, abs_tol=1e-6)
        for a in mesh.agents.values())
    dear = _why(lambda: Account(10_001)), _why(lambda: Account(5, .0005))
    bp.hold("each begins with 10000, and each trade costs a thousandth",
            fair and whole and all(dear) and count > 40, f"{count} trades")
    empty = Account()
    refused = [_why(lambda u=u: empty.order(u, 100.0))
               for u in (100.0, 1e9, -.01, math.nan, math.inf)]
    empty.order(99.9, 100.0)
    bp.hold("nobody spends what is not there, or sells what it has not",
            all(refused) and 0 <= empty.cash < .02
            and all(a.account.cash >= 0 and a.account.units >= 0
                    for a in mesh.agents.values()) and not mesh.refused,
            f"{len(refused)} refused")


def _board(bp: Blueprint, mesh: Mesh) -> None:
    _section("The dashboard")
    app = Dashboard(mesh)
    served = serve(app)

    def ask(path: str, body: Any = None, word: str = "") -> tuple[int, str]:
        request = urllib.request.Request(
            served.url + path, None if body is None
            else json.dumps(body).encode(), {"X-Word": word})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=30) as answer:
                return answer.status, answer.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()
    try:
        heard = mesh.topics.subscribe("metrics")
        mesh.run(10)
        first = json.loads(ask("/metrics")[1])
        said = {s["agent"]: s for s in read(heard)}
        for one in first["agents"]:
            print(f"  {one['agent']:<13} {one['balance']:>10,.2f}  MAE "
                  f"{one['mae']:.2f}  Sharpe {one['sharpe']:>6.2f}"
                  + ("  leads" if one["leader"] else ""))
        bp.hold("each agent tells its balance, MAE, Sharpe and whether it "
                "leads", len(said) == 4 and all(
                    set(s) == {"agent", "time", "balance", "mae", "sharpe",
                               "leader"}
                    and s["mae"] > 0 for s in said.values()),
                "on the topic metrics")
        mesh.run(10)
        second = json.loads(ask("/metrics")[1])
        page = ask("/")[1]
        bp.hold("the dashboard shows what the agents told, live",
                {s["agent"]: s for s in first["agents"]} == said
                and second["time"] == first["time"] + 10
                and second["agents"] != first["agents"]
                and all(n in page for n in mesh.agents), served.url)
        order = {"agent": "NFTAgent", "action": "pause"}
        no = ask("/control", order)[0], ask("/control", order, "guess")[0]
        yes = ask("/control", order, app.word)[0]
        mesh.run(60)
        nft = mesh.agents["NFTAgent"]
        still = nft.account.units == 0 and not any(
            u > 0 for t, u, _ in nft.orders if t > second["time"] + 2)
        ask("/control", {**order, "action": "resume"}, app.word)
        bp.hold("who has the word can pause an agent, and nobody else",
                no == (403, 403) and yes == 200 and still and not nft.paused,
                "60 ticks without buying")
    finally:
        served.close()


def _worth(bp: Blueprint, mesh: Mesh) -> None:
    _section("Was it worth it?")
    mesh.run(1000 - mesh.time)
    late = all(any(abs(p - f) < 1e-9 for f in (
        mesh.feeds[n].true[t],)) for n, a in mesh.agents.items()
        for t, _, p in a.orders)
    asked = Mesh.__new__(Mesh)              # one agent, by hand
    asked.agents = {"StockAgent": BaseAgent("StockAgent", Topics())}
    one = asked.agents["StockAgent"]
    one.prices, one.times = [100.0, 104.0], [0, 1]
    price = asked.fill("StockAgent", .5)["price"]
    bp.hold("an agent decides on one price and is filled at the next",
            late and price == 104.0 and min(mesh.lags) == 1
            and len(mesh.lags) > 400, "never at the price it saw")
    luck_, model = random.Random(1), OnlinePredictor()
    changes, right = [luck_.gauss(0, .01) for _ in range(20)], 0
    for n in range(3000):                   # each day undoes half of the last
        x = model.features(changes)
        assert x is not None
        guess = model.predict(x)
        changes.append(-.5 * changes[-1] + luck_.gauss(0, .01))
        right += n >= 1000 and guess * changes[-1] > 0
        model.learn(x, changes[-1] / statistics.pstdev(changes[-21:-1]))
    bp.hold("the predictor learns a pattern where there is one",
            right > 1200, f"right on {right / 20:.0f}% of 2,000 ticks")
    found = {n: tested(a) for n, a in mesh.agents.items()}
    for name, result in found.items():
        if result:
            print(f"  {name:<13} {len(result.trades):>3} times in, "
                  f"{result.idea.end:>9,.0f}  holding "
                  f"{result.hold.end:>9,.0f}  as good by luck in "
                  f"{result.chance:.0%}: {result.verdict}")
    bp.hold("luckcheck does not call what they earned skill",
            all(r is not None and r.verdict != "more than luck"
                and len(r.trades) >= luck.FEWEST for r in found.values()),
            "the markets here have no pattern to know")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace", type=Path,
                        default=Path(".trading-run"))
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
