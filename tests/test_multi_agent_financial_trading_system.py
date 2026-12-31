"""Four agents on made-up markets: spam, risk, leaders, a board, and money."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import math
import tempfile
import unittest
from pathlib import Path

from atlas.errors import Refusal
from atlas.systems import multi_agent_financial_trading_system as fin
from atlas.systems.multi_agent_financial_trading_system import (
    Account, BaseAgent, Dashboard, SlidingMetrics, SpamController, Tick,
    Topics)


class TestTheRun(unittest.TestCase):
    def test_every_outcome_holds(self):
        with tempfile.TemporaryDirectory() as folder:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = fin.main(["--workspace", folder])
            self.assertEqual(code, 0, out.getvalue()[-3000:])
            self.assertIn("all 16 blueprint outcomes held", out.getvalue())


class TestSpam(unittest.TestCase):
    def feed(self, *prices: float) -> tuple[SpamController, list[float]]:
        control, out = SpamController("stock"), []
        for time, price in enumerate(prices):
            if good := control.clean(Tick("stock", time, price)):
                out.append(good.price)
        return control, out

    def test_what_is_no_price_does_not_pass(self):
        control, _ = self.feed(100, 101)
        for tick, why in ((Tick("stock", 9, math.nan), "no number"),
                          (Tick("stock", 9, math.inf), "no number"),
                          (Tick("stock", 9, "101"), "no number"),
                          (Tick("stock", 9, 0), "negative"),
                          (Tick("stock", 1, 101), "late"),
                          (Tick("crypto", 9, 101), "stranger"),
                          (Tick("stock", 9, 9000), "outlier")):
            with self.subTest(why):
                self.assertIsNone(control.clean(tick))
                self.assertEqual(control.refused[why] > 0, True)

    def test_two_faults_are_no_jump_and_three_are(self):
        calm = [100 + n % 3 for n in range(30)]
        self.assertEqual(self.feed(*calm, 900, 900, 101)[1][-1], 101)
        self.assertEqual(self.feed(*calm, 900, 5, 900, 5, 101)[1][-1], 101)
        self.assertEqual(self.feed(*calm, 900, 901, 902)[1][-1], 902)

    def test_one_time_cannot_vouch_for_itself(self):
        control, _ = self.feed(*[100 + n % 3 for n in range(30)])
        for _ in range(9):
            self.assertIsNone(control.clean(Tick("stock", 40, 900)))


class TestRisk(unittest.TestCase):
    def test_both_are_needed_to_risk_more(self):
        for cash, gain, grows in ((5000, .01, True), (5000, 0, False),
                                  (1000, .01, False), (1001, .01, True)):
            agent = BaseAgent("StockAgent", Topics())
            agent.prices, agent.account.cash = [1.0], cash
            agent.metrics.gains.extend([gain, gain / 2] * 9)
            agent.govern()
            with self.subTest(cash, gain=gain):
                self.assertEqual(agent.risk > .2, grows)

    def test_sharpe(self):
        metrics = SlidingMetrics()
        metrics.gains.extend([.01, .03] * 10)
        self.assertAlmostEqual(metrics.sharpe, 2 * math.sqrt(252))
        metrics.gains.extend([.01] * 60)
        self.assertEqual(metrics.sharpe, 0)     # no spread, nothing to say

    def test_the_account(self):
        account = Account()
        account.order(10, 100)
        self.assertAlmostEqual(account.cash, 9000 - 1)
        account.order(-10, 110)
        self.assertAlmostEqual(account.cash, 9999 - 1 - .1 + 100)
        self.assertAlmostEqual(account.paid, 2.1)
        for units, price in ((-1, 5), (5000, 5), (1, -5), (math.nan, 5)):
            with self.subTest(units), self.assertRaises(Refusal):
                account.order(units, price)
        for args in ((10_000.01,), (0,), (100, 0)):
            with self.subTest(args), self.assertRaises(Refusal):
                Account(*args)


class TestLeaders(unittest.TestCase):
    def test_the_best_wins_and_nobody_votes_for_itself(self):
        self.assertEqual(fin._election([
            ("StockAgent", -1), ("CryptoAgent", 3), ("NFTAgent", 2),
            ("BettingAgent", 0)]), {"CryptoAgent"})

    def test_half_is_not_enough(self):
        # two agents can only vote for each other
        self.assertEqual(fin._election([("StockAgent", 1),
                                        ("CryptoAgent", 2)]), {""})

    def test_an_old_message_is_no_sign_of_life(self):
        topics = Topics()
        agent = BaseAgent("StockAgent", topics)
        agent.times = [99]
        for name, time in (("CryptoAgent", 88), ("NFTAgent", 89)):
            topics.publish("metrics", {"agent": name, "time": time,
                                       "sharpe": 1.0, "balance": 1.0})
        agent.vote(2)
        self.assertEqual(set(agent.peers), {"NFTAgent"})

    def test_a_leader_leads_for_its_term(self):
        agent = BaseAgent("StockAgent", Topics())
        agent.leader, agent.term = "StockAgent", 2
        for time, leads in ((98, False), (99, True), (148, True),
                            (149, False)):
            agent.times = [time]
            self.assertEqual(agent.leads, leads, time)


class TestTheBoard(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.mesh = fin.Mesh(Path(folder.name))
        self.addCleanup(self.mesh.close)
        self.mesh.run(12)
        self.app = Dashboard(self.mesh)

    def ask(self, method: str, path: str, body: bytes = b"", word: str = "",
            root: str = "") -> tuple[int, str]:
        parts, sent = [body[:5], body[5:]], []

        async def receive():
            return {"type": "http.request", "body": parts.pop(0),
                    "more_body": bool(parts)}

        async def send(message):
            sent.append(message)
        asyncio.run(self.app({
            "type": "http", "method": method, "path": path,
            "root_path": root,
            "headers": [(b"X-Word", word.encode())]}, receive, send))
        return sent[0]["status"], sent[1]["body"].decode()

    def test_as_fastapi_mounts_it(self):
        for path, root in (("/metrics", ""), ("/board/metrics", "/board")):
            status, text = self.ask("GET", path, root=root)
            self.assertEqual(status, 200)
            self.assertEqual(len(json.loads(text)["agents"]), 4)
        self.assertEqual(self.ask("GET", "/else")[0], 404)

    def test_control_needs_the_word(self):
        body = b'{"agent": "NFTAgent", "action": "pause"}'
        for word, status in (("", 403), ("x", 403), (self.app.word, 200)):
            self.assertEqual(self.ask("POST", "/control", body, word)[0],
                             status)
        self.assertTrue(self.mesh.agents["NFTAgent"].paused)
        for body in (b"", b"[]", b'{"agent": "x", "action": "pause"}',
                     b'{"agent": "NFTAgent", "action": "sell"}', b"[" * 9000):
            with self.subTest(body[:20]):
                self.assertEqual(self.ask("POST", "/control", body,
                                          self.app.word)[0], 400)

    def test_with_the_real_fastapi_where_it_is(self):
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
        except (ImportError, RuntimeError):
            self.skipTest("FastAPI is not installed")
        app = FastAPI()
        app.mount("/board", self.app)
        with TestClient(app) as client:
            self.assertEqual(len(client.get("/board/metrics").json()[
                "agents"]), 4)


if __name__ == "__main__":
    unittest.main()
