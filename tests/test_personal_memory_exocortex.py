"""The swarm of five: a morning, its one review, and its edges."""

from __future__ import annotations

import contextlib
import io
import random
import tempfile
import unittest
from pathlib import Path

from atlas.errors import AtlasError, Refusal
from atlas.model import Step
from atlas.systems import exocortex_market as market
from atlas.systems import personal_memory_exocortex_protocol as ex
from atlas.systems.recollect_store import DAY, WEEK


class TestTheRun(unittest.TestCase):
    def test_every_outcome_holds_in_another_market_too(self):
        with tempfile.TemporaryDirectory() as folder:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = ex.main(["--workspace", folder, "--seed", "9"])
            self.assertEqual(code, 0, out.getvalue()[-3000:])
            self.assertIn("all 15 blueprint outcomes held", out.getvalue())


class TestTheOdds(unittest.TestCase):
    def test_paths_come_sorted_and_know_the_trend(self):
        rises = [1.01 ** n for n in range(20)]
        ends = market.paths(rises, 50, random.Random(1))
        self.assertAlmostEqual(ends[0], 1.01 ** 13)
        self.assertEqual(market.chance(ends), 1)
        flat = market.paths(rises, 50, random.Random(1), trend=False)
        self.assertAlmostEqual(flat[-1], 1)
        self.assertEqual(market.chance(flat), 0)
        with self.assertRaises(ValueError):
            market.paths(rises[:8], 5, random.Random(1))

    def test_what_gains_exactly_enough_counts(self):
        self.assertAlmostEqual(market.chance([1.0, 1.02, 1.03]), 2 / 3)

    def test_little_is_known_so_nothing_is_sure(self):
        for earlier in ([], [(.99, True)] * 29):
            self.assertLessEqual(market.Calibration(earlier).worth(1.0), .5)

    def test_few_cases_are_worth_less_than_many(self):
        few, many = (market.Calibration([(.9, True)] * n).worth(.95)
                     for n in (30, 3000))
        self.assertLess(few, many)
        self.assertLess(many, 1)
        self.assertGreater(few, .9)

    def test_more_is_never_worth_less(self):
        rng = random.Random(4)
        rows = [(o, rng.random() < o ** 2) for o in
                (rng.random() for _ in range(900))]
        worth = market.Calibration(rows).worth
        found = [worth(n / 100) for n in range(101)]
        self.assertEqual(found, sorted(found))
        self.assertAlmostEqual(worth(.5), .25, delta=.12)

    def test_odds_that_were_wrong_are_put_right(self):
        rng = random.Random(5)
        rows = [(rng.uniform(.8, 1), rng.random() < .6) for _ in range(2000)]
        self.assertLess(market.Calibration(rows).worth(.97), .75)


class TestTheSwarm(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.world = ex._World(Path(folder.name), 35)
        cls.addClassCleanup(cls.world.close)

    def setUp(self):
        self.exo = self.world.new(self.id().rpartition(".")[2])

    def test_rows_that_are_broken_in_other_ways(self):
        now = self.exo.now
        self.exo.ingest([
            {"feed": "news", "id": "1", "area": "Harbour", "at": now + 9999,
             "text": "Tomorrow's paper"},
            {"feed": "listings", "id": "2", "area": "Harbour", "at": "noon",
             "text": "Three rooms", "price": None},
            {"feed": "news", "id": "3", "at": now, "text": None},
            {"feed": "news", "id": "4", "at": now - WEEK, "text": "Just so"}])
        flags = {e["id"]: e["flags"] for e in self.exo.events}
        self.assertEqual(flags, {"1": ["from the future"], "2": ["no time"],
                                 "3": [], "4": []})

    def test_the_same_words_at_another_price_are_two(self):
        row = {"feed": "listings", "id": "1", "area": "Station",
               "at": self.exo.now, "text": "Three rooms!", "price": 300_000}
        found = self.exo.ingest([row, {**row, "id": "2", "price": 310_000},
                                 {**row, "id": "3", "text": "THREE  rooms"}])
        self.assertEqual(found, {"events": 2, "doubled": 1})

    def test_a_no_frees_the_budget_and_does_nothing(self):
        alerts = ex.morning(self.exo)
        self.assertGreater(self.exo.at_risk(), 0)
        self.assertEqual(self.exo.review(ex.OWNER, {
            alerts[0]["id"]: "no"}), [])
        self.assertEqual({a["answer"] for a in alerts}, {"no"})
        self.assertEqual((self.exo.at_risk(), self.exo.broker.offers), (0, []))

    def test_a_yes_counts_for_the_rest_of_the_week_and_not_for_longer(self):
        alerts = ex.morning(self.exo)
        self.exo.review(ex.OWNER, {alerts[0]["id"]: "yes"})
        self.exo.now += DAY
        self.assertAlmostEqual(self.exo.at_risk(), alerts[0]["risk"])
        self.exo.now += WEEK
        self.assertEqual(self.exo.at_risk(), 0)

    def test_an_answer_to_something_else_is_none(self):
        (first, *_) = ex.morning(self.exo)
        for answers in ({"nothing": "yes"}, {first["id"]: "maybe"}):
            with self.assertRaises(Refusal):
                self.exo.review(ex.OWNER, answers)
        self.assertEqual(len(self.exo.review(ex.OWNER, {
            first["id"]: "yes"})), 1, "a mistake does not use up the day")

    def test_the_same_morning_twice_proposes_once(self):
        first = ex.morning(self.exo)
        self.assertEqual(ex.morning(self.exo), [])
        self.assertEqual(len(self.exo.alerts), len(first))

    def test_yesterdays_yes_does_not_act_today(self):
        (first, *_) = ex.morning(self.exo)
        first["answer"] = "yes"
        self.exo.now += DAY
        with self.assertRaises(AtlasError):
            self.exo._run(Step("executor", "act", {"alert": first["id"]}))
        self.assertEqual(self.exo.broker.offers, [])

    def test_feeds_that_are_silent(self):
        self.assertEqual(self.exo.round([]), [])
        self.assertEqual(self.exo.tried, [])


if __name__ == "__main__":
    unittest.main()
