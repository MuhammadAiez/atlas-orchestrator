"""luckcheck: reading prices, rules without tomorrow, a fair test, and luck."""

from __future__ import annotations

import contextlib
import io
import json
import math
import random
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from atlas.errors import AtlasError
from atlas.systems import luckcheck
from atlas.systems import luckcheck_prices as files
from atlas.systems import luckcheck_rules as rules
from atlas.systems.luckcheck_prices import Prices
from atlas.systems.luckcheck_rules import rule
from atlas.systems.luckcheck_show import (as_data, drawing, made_up, page,
                                          words, write_sample)
from atlas.systems.luckcheck_test import (Order, Terms, check, luck, replay)

FREE = Terms(money=100.0, fee=0.0)


def prices(*close: float) -> Prices:
    first = date(2024, 1, 1)
    return Prices([first + timedelta(days=n) for n in range(len(close))],
                  list(map(float, close)))


def wave(count: int = 200) -> Prices:
    return prices(*(100 + 10 * math.sin(n / 9) + n / 10
                    for n in range(count)))


def shuffled(seed: int, count: int = 1000, rise: float = .0003) -> Prices:
    luck_ = random.Random(seed)
    price, out = 100.0, []
    for _ in range(count):
        out.append(price)
        price *= math.exp(luck_.gauss(rise, .012))
    return prices(*out)


class TestReading(unittest.TestCase):
    def rows(self, line, count: int = 40) -> str:
        first = date(2024, 1, 5)
        return "\n".join(line(first + timedelta(days=n), 100 + n)
                         for n in range(count))

    def test_the_forms_that_files_have(self):
        for head, line, first in (
                ("Date,Open,Close", lambda d, p: f"{d},1,{p}.5", 100.5),
                ("Date,Close,Adj Close", lambda d, p: f"{d},{p},{p}.25",
                 100.25),
                ("Datum;Schlusskurs", lambda d, p:
                 f"{d.day}.{d.month}.{d.year};1.{p},5", 1100.5),
                ("Date,Close/Last", lambda d, p:
                 f"{d.month:02}/{d.day:02}/{d.year},$1{p}.50", 1100.5),
                ("Date\tPrice", lambda d, p: f'{d:%b %d, %Y}\t"1,{p}.5"',
                 1100.5),
                ("unix,symbol,close", lambda d, p:
                 f"{(d - date(1970, 1, 1)).days * 86400},X,{p}", 100),
                ("timestamp,close", lambda d, p:
                 f"{(d - date(1970, 1, 1)).days * 86400000},{p}", 100),
                ("\ufeff\"Date\",\"Close\"", lambda d, p:
                 f'"{d}T00:00:00Z","{p}"', 100)):
            with self.subTest(head):
                found = files.of_text(head + "\n" + self.rows(line))
                self.assertEqual(found.days[0], date(2024, 1, 5))
                self.assertEqual(found.days[-1], date(2024, 2, 13))
                self.assertEqual(found.close[0], first)
                self.assertEqual(found.notes, [])

    def test_the_newest_on_top_a_title_and_rows_without_a_price(self):
        rows = self.rows(lambda d, p: f"{d},{p}").split("\n")
        rows[3:4] = ["2024-01-08,null", "2024-01-08,", ",12", "nonsense"]
        found = files.of_text("https://prices.example\nDate,Close\n"
                              + "\n".join(reversed(rows)))
        self.assertEqual((len(found), found.close[0], found.close[-1]),
                         (39, 100, 139))
        self.assertIn("3 rows without", found.notes[0])

    def test_day_or_month_first_is_not_guessed(self):
        def rows(form: str, days: list[date]) -> str:
            return "Date,Close\n" + "\n".join(f"{d:{form}},5" for d in days)
        # none after the 12th, but only one way is in order
        early = [date(2024, m, d) for m in range(1, 13) for d in range(1, 13)]
        for form in ("%d/%m/%Y", "%m/%d/%Y"):
            for days in (early, early[::-1]):
                found = files.of_text(rows(form, days))
                self.assertEqual(found.days, early)
        # the first of each month is in order both ways
        first = [date(y, m, 1) for y in range(2020, 2024)
                 for m in range(1, 13)]
        with self.assertRaisesRegex(AtlasError, "--day-first"):
            files.of_text(rows("%d/%m/%Y", first))
        found = files.of_text(rows("%d/%m/%Y", first), True)
        self.assertEqual(found.days, first)
        self.assertIn("12 prices a year", " ".join(found.notes))

    def test_a_split_that_was_not_adjusted_is_said(self):
        close = [100.0] * 40 + [50.0] * 40
        text = "Date,Close\n" + "\n".join(
            f"{d},{p}" for d, p in zip(prices(*close).days, close))
        self.assertIn("split", files.of_text(text).notes[0])
        self.assertNotIn("split", " ".join(files.of_text(
            text.replace("Close", "Adj Close")).notes))

    def test_what_is_no_file_of_prices(self):
        for text in ("", "a,b\n1,2", "Date,Volume\n2024-01-01,5",
                     "Date,Close\n2024-01-01,5",
                     "Date,Close\n" + "yesterday,5\n" * 50):
            with self.subTest(text[:20]), self.assertRaises(AtlasError):
                files.of_text(text)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "x.csv"
            path.write_bytes(b"PK\x03\x04")
            with self.assertRaisesRegex(AtlasError, "Excel"):
                files.load(path)

    def test_numbers(self):
        for text, value in (("1,234.5", 1234.5), ("1.234,5", 1234.5),
                            ("$ 12.50", 12.5), ("1,234", 1234),
                            ("1e3", 1000)):
            self.assertEqual(files.number(text), value)
        self.assertEqual(files.number("1,5", True), 1.5)
        for text in ("", "null", "-", "nan", "1e999"):
            self.assertTrue(math.isnan(files.number(text)), text)


class TestRules(unittest.TestCase):
    def test_no_rule_knows_tomorrow(self):
        """What a rule says of a day is the same if the file ends there."""
        whole = wave()
        for text in ("price > average(20)", "ema(9) > ema(21)",
                     "price > highest(20) or price < lowest(10)",
                     "rsi(14) < 30", "change(5) < -2%",
                     "volatility(20) < 1.5%", "weekday < 3 and month = 2",
                     "average(5) crosses above average(20)",
                     "not (price - 5) * 2 < average(3) / 2"):
            all_ = rule(text).days(whole)
            for end in (1, 25, 60, 137):
                part = Prices(whole.days[:end], whole.close[:end])
                with self.subTest(text, end=end):
                    self.assertEqual(rule(text).days(part), all_[:end])

    def test_what_the_words_mean(self):
        p = prices(*range(1, 41))
        self.assertEqual(rules.average(p.close, 3)[:4], [None, None, 2, 3])
        # of the days before, so that a new high can be above it
        self.assertEqual(rules.highest(p.close, 3)[:5],
                         [None, None, None, 3, 4])
        self.assertEqual(rules.lowest([5, 3, 4, 9, 2], 2),
                         [None, None, 3, 3, 4])
        self.assertEqual(rules.change([2.0, 3.0, 4.0], 2), [None, None, 1.0])
        self.assertEqual(rules.rsi(p.close, 14)[14], 100)
        self.assertEqual(rules.rsi([5.0] * 20, 14)[14], 50)
        # Wilder's own numbers, as printed in most explanations of it
        close = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42,
                 45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28, 46.00]
        self.assertAlmostEqual(rules.rsi(close, 14)[14], 70.46, places=1)
        self.assertAlmostEqual(rules.volatility([1, 1.1, 1.1 * .9], 2)[2], .1)
        self.assertIsNone(rules.ema([1.0, 3.0, 4.0], 2)[0])
        self.assertAlmostEqual(rules.ema([1.0, 3.0, 4.0], 2)[2], 10 / 3)

    def test_a_long_average_does_not_drift(self):
        luck_ = random.Random(1)
        close = [luck_.uniform(1, 1e6) for _ in range(3000)]
        found = rules.average(close, 7)
        for t in range(6, 3000, 97):
            self.assertAlmostEqual(found[t], sum(close[t - 6:t + 1]) / 7,
                                   places=6)
        close = [1e15] * 5 + [.1] * 2000    # what is left of the large ones
        self.assertAlmostEqual(rules.average(close, 7)[-1], .1)

    def test_a_crossing_is_one_day(self):
        p = prices(*[4, 5, 6, 7, 5, 4, 5, 6] + [6] * 30)
        self.assertEqual([t for t, v in enumerate(rule(
            "price crosses above 5").days(p)) if v], [2, 7])
        self.assertEqual([t for t, v in enumerate(rule(
            "price crosses below 5").days(p)) if v], [5])

    def test_order_of_and_or_not_and_brackets(self):
        p = prices(*range(1, 41))
        for text, value in (("1 < 2 or 1 < 2 and 2 < 1", True),
                            ("(1 < 2 or 1 < 2) and 2 < 1", False),
                            ("not 1 < 2 or 1 < 2", True),
                            ("not (1 < 2 or 1 < 2)", False),
                            ("2 + 3 * 4 = 14", True), ("8 / 2 / 2 = 2", True),
                            ("(2 + 3) * 4 = 20", True), ("-3 < -2", True),
                            ("5% = 0.05", True), (".5 < 1", True)):
            with self.subTest(text):
                self.assertEqual(rule(text).days(p)[0], value)

    def test_too_few_days_are_no_answer(self):
        p = prices(*range(1, 41))
        self.assertEqual(rule("not price > average(3)").days(p)[:4],
                         [None, None, False, False])
        self.assertIsNone(rule("price / (price - price) > 1").days(p)[5])

    def test_what_is_refused_with_its_place(self):
        for text, place in (("price >", "price >>>>"), ("", ">>>"),
                            ("price > tomorrow", ">>>tomorrow"),
                            ("price > average(20", ">>>"),
                            ("__import__('os')", ">>>"),
                            ("price", ">>>"), ("1 < price < 3", ">>>< 3"),
                            ("price > 3 price", ">>>price"),
                            ("price > 1; stop", ">>>; stop")):
            with self.subTest(text), self.assertRaises(AtlasError) as error:
                rule(text)
            self.assertIn(place, str(error.exception))
        for text in ("(" * 900 + "1", "not " * 249 + "1<2", "1" * 1001):
            with self.subTest(text[:9]), self.assertRaises(AtlasError):
                rule(text)
        for text in ("price > average(0)", "price > average(2.5)",
                     "price > average(2001)", "price > average(price)",
                     "price > average(1/0)", "price > average(n)"):
            with self.subTest(text), self.assertRaises(AtlasError):
                rule(text).days(wave())


class TestTheTest(unittest.TestCase):
    def test_an_order_is_filled_a_day_after_it_was_decided(self):
        close = [10.0] * 35
        close[20:] = [20.0] * 15            # it jumps on day 20
        found = check(prices(*close), FREE, rule("price > 15"))
        self.assertEqual(found.idea.end, 100)
        self.assertEqual(found.hold.end, 200)
        self.assertEqual(found.trades[0].bought, date(2024, 1, 22))
        self.assertTrue(found.trades[0].still_open)

    def test_the_money_to_the_cent(self):
        close = [10, 10, 11, 12, 9, 9, 12, 12, 6] + [6] * 30
        found = check(prices(*close), Terms(100, .01),
                      buy=rule("price >= 11"), sell=rule("price < 11"))
        # decided on days 2 and 6, bought at 12 and 12; sold at 9 and 6
        self.assertAlmostEqual(found.idea.end, 100 * .99 ** 4 * 9 / 12 * .5)
        self.assertEqual([round(t.gain, 6) for t in found.trades],
                         [round(.99 ** 2 * .75 - 1, 6),
                          round(.99 ** 2 * .5 - 1, 6)])
        self.assertAlmostEqual(found.hold.end, 100 * .99 ** 2 * .6)
        self.assertAlmostEqual(found.idea.fall, 1 - .99 ** 4 * .375)

    def test_money_outside_earns_the_interest_that_is_said(self):
        flat = prices(*[10.0] * 366)
        found = check(flat, Terms(100, 0, cash=.05), rule("price > 11"))
        self.assertAlmostEqual(found.idea.end, 105, delta=.1)
        self.assertEqual(found.hold.end, 100)

    def test_all_variants_begin_on_the_same_day(self):
        found = check(wave(), FREE, rule("price > average(n)"),
                      vary={"n": [5, 100]})
        self.assertEqual(found.idea.days[0], wave().days[100])
        self.assertEqual(len(found.variants), 2)
        self.assertGreaterEqual(found.variants[0].end, found.variants[1].end)
        self.assertEqual(found.idea.end, found.variants[0].end)

    def test_the_later_years_are_not_looked_at_when_choosing(self):
        vary, others = {"n": [3, 10, 30, 60]}, 0
        for seed in range(8):
            p = shuffled(seed, 700)
            late = check(p, FREE, rule("price > average(n)"), vary=vary)
            cut = p.days.index(late.later.since)
            early = check(Prices(p.days[:cut + 1], p.close[:cut + 1]), FREE,
                          rule("price > average(n)"), vary=vary)
            self.assertEqual(late.later.given, early.variants[0].given)
            others += late.later.place > 1
        self.assertGreater(others, 2)       # or this would show nothing
        # and what comes later cannot change the choice
        base = wave(300)
        one = check(base, FREE, rule("price > average(n)"),
                    vary={"n": [2, 5, 20]}).later
        cut = base.days.index(one.since)
        other = Prices(base.days, base.close[:cut + 1] + [
            base.close[cut] * 1.01 ** n for n in range(1, 300 - cut)])
        two = check(other, FREE, rule("price > average(n)"),
                    vary={"n": [2, 5, 20]}).later
        self.assertEqual((one.given, one.before), (two.given, two.before))
        self.assertNotEqual(one.after, two.after)

    def test_what_cannot_be_tested(self):
        p = wave()
        for more in ({}, {"hold": rule("1<2"), "buy": rule("1<2")},
                     {"buy": rule("1<2")},
                     {"hold": rule("price>average(n)"), "vary": {
                         "n": [5], "m": [3]}},
                     {"hold": rule("price>average(n)"), "vary": {
                         "n": list(range(1, 402))}},
                     {"hold": rule("price > average(180)")}):
            with self.subTest(str(more)[:50]), self.assertRaises(AtlasError):
                check(p, FREE, **more)
        for terms in ({"money": 0}, {"fee": -1}, {"fee": 1}, {"tried": 0},
                      {"money": math.nan}, {"cash": 3}):
            with self.subTest(terms), self.assertRaises(AtlasError):
                Terms(**terms)


class TestLuck(unittest.TestCase):
    def test_it_is_the_share_of_moved_trades_that_do_as_well(self):
        steps = [0.0] * 40
        steps[7] = steps[8] = 1.0
        held = [n in (7, 8) for n in range(40)]
        # of 40 places to be for two days, one is as good
        self.assertAlmostEqual(luck(steps, [held], 0), 1 / 40)
        one_off = [n in (8, 9) for n in range(40)]
        self.assertAlmostEqual(luck(steps, [one_off], 0), 3 / 40)
        self.assertEqual(luck(steps, [[False] * 40], 0), 1.0)
        self.assertEqual(luck(steps, [[True] * 40], 0), 1.0)

    def test_the_end_goes_on_at_the_beginning(self):
        steps = [1.0] + [0.0] * 38 + [1.0]
        held = [n >= 38 for n in range(40)]     # only one of the two
        self.assertAlmostEqual(luck(steps, [held], 0), 3 / 40)

    def test_nothing_to_know_is_seldom_called_more_than_luck(self):
        alarms = quiet = 0
        for seed in range(120):
            found = check(shuffled(seed), Terms(), rule(
                "price > average(20)"), drawn=False)
            alarms += found.chance < .05
            quiet += found.chance > .5
        self.assertLessEqual(alarms, 12)        # 6 are expected
        self.assertGreaterEqual(quiet, 35)      # and it is no constant

    def test_who_tries_many_is_not_fooled_by_the_best(self):
        vary = {"a": [3, 5, 10, 20], "b": [30, 40, 60, 80]}
        alone = among = 0
        for seed in range(50):              # twelve years: four show nothing
            found = check(shuffled(seed, 3000, 0), Terms(), rule(
                "average(a) > average(b)"), vary=vary, drawn=False)
            alone += found.alone < .05
            among += found.chance < .05
            self.assertGreaterEqual(found.chance, found.alone)
            self.assertEqual(found.tried, 16)
        self.assertGreater(alone, among + 3)
        self.assertLessEqual(among, 6)

    def test_what_there_is_to_know_is_found(self):
        found = sum(check(made_up(seed, rise=-.2, knows=.003), Terms(), rule(
            "price > average(50)"), drawn=False).chance < .05
            for seed in range(12))
        self.assertGreaterEqual(found, 11)

    def test_ideas_that_were_tried_before_count(self):
        p = made_up(23, rise=-.2, knows=.0016)
        one = check(p, Terms(), rule("price > average(50)"), drawn=False)
        many = check(p, Terms(tried=50), rule("price > average(50)"),
                     drawn=False)
        self.assertAlmostEqual(many.chance, 1 - (1 - one.alone) ** 50)
        self.assertEqual((one.verdict, many.verdict),
                         ("more than luck", "maybe luck"))

    def test_a_few_trades_say_nothing_however_good(self):
        close = [10.0] * 20 + [100.0] * 20
        found = check(prices(*close), FREE, rule("price < 11"), drawn=False)
        self.assertEqual(found.verdict, "too little to say")

    def test_the_cloud_holds_nine_of_ten(self):
        found = check(shuffled(3), Terms(), rule("price > average(20)"))
        low, high = found.band[-1]
        self.assertLess(low, high)
        self.assertEqual(found.band[0][0], found.band[0][1])
        p = shuffled(4)
        found = check(p, FREE, rule("price > average(20)"))
        start = p.days.index(found.idea.days[0])
        steps = [math.log(b / a) for a, b in zip(p.close[start:],
                                                 p.close[start + 1:])]
        inside = {t for trade in found.trades for t in range(
            p.days.index(trade.bought), p.days.index(trade.sold))}
        size = len(steps)
        ends = [100 * math.exp(sum(steps[(t - start + way) % size]
                                   for t in inside)) for way in range(size)]
        low, high = found.band[-1]
        self.assertAlmostEqual(sum(e < low for e in ends) / size, .05,
                               delta=.03)
        self.assertAlmostEqual(sum(e > high for e in ends) / size, .05,
                               delta=.03)


class TestTrades(unittest.TestCase):
    def orders(self, text: str, **more) -> list[Order]:
        return luckcheck.orders(text, **more)

    def test_the_forms_of_lists(self):
        for text in ("Date,Side,Price\n2024-01-02,BUY,5\n2024-01-05,Sell,6",
                     "Trade Date;Action;Price\n2024-01-02;Bought;5,0\n"
                     "2024-01-05;Sold;6,0",
                     "Time,Symbol,Type,Price\n2024-01-05 10:00,X,s,6\n"
                     "2024-01-02 09:00,X,b,5\n2024-01-02 11:00,X,b,5\n"
                     "2024-01-03 11:00,X,dividend,1"):
            with self.subTest(text[:20]):
                self.assertEqual(self.orders(text), [
                    Order(date(2024, 1, 2), True, 5.0),
                    Order(date(2024, 1, 5), False, 6.0)])
        two = "Date,Symbol,Side\n2024-01-02,A,buy\n2024-01-03,B,buy"
        with self.assertRaisesRegex(AtlasError, "A, B"):
            self.orders(two)
        self.assertEqual(self.orders(two, symbol="b"),
                         [Order(date(2024, 1, 3), True)])
        for text in ("Date,Price\n2024-01-02,5", "Date,Side\n2024-01-02,x"):
            with self.subTest(text), self.assertRaises(AtlasError):
                self.orders(text)

    def test_a_list_is_replayed(self):
        close = [10.0] * 10 + [20.0] * 40
        p = prices(*close)
        found, _ = replay(p, [Order(p.days[5], True), Order(p.days[12],
                                                            False)], FREE)
        self.assertEqual((found.idea.end, len(found.trades)), (200, 1))
        self.assertEqual(found.idea.days[0], p.days[5])
        self.assertIn("counts at the close of its day", " ".join(words(
            found, FREE).split()))
        for bad in ([Order(p.days[5], False)], [],
                    [Order(p.days[5], True), Order(p.days[7], True)],
                    [Order(date(2030, 1, 1), True)]):
            with self.subTest(len(bad)), self.assertRaises(AtlasError):
                replay(p, bad, FREE)

    def test_prices_that_there_were_not(self):
        p = shuffled(3, 100)
        p.low = [c * .99 for c in p.close]
        p.high = [c * 1.01 for c in p.close]
        orders = [Order(p.days[n], n % 4 == 0, p.close[n]) for n in range(
            0, 80, 2)]
        found, fills = replay(p, orders, Terms())
        self.assertEqual((fills.outside, found.doubt), ([], ""))
        self.assertAlmostEqual(fills.place, .5, places=2)
        orders[3] = Order(orders[3].day, orders[3].buy, 50.0)
        found, fills = replay(p, orders, Terms())
        self.assertEqual(found.verdict, "not to be believed")
        self.assertEqual(len(fills.outside), 1)

    def test_always_the_best_price_of_the_day_is_too_good(self):
        p = shuffled(3, 100)
        p.low = [c * .99 for c in p.close]
        p.high = [c * 1.01 for c in p.close]
        found, fills = replay(p, [Order(p.days[n], n % 4 == 0, p.close[n] * (
            .991 if n % 4 == 0 else 1.009)) for n in range(0, 80, 2)],
            Terms())
        self.assertTrue(fills.too_good)
        self.assertEqual(found.verdict, "not to be believed")

    def test_who_knew_the_next_day_is_asked_how(self):
        p, orders, inside = shuffled(2, 400), [], False
        for n in range(399):
            up = p.close[n + 1] > p.close[n]
            if up != inside:
                orders.append(Order(p.days[n], up))
                inside = up
        found, fills = replay(p, orders, Terms())
        self.assertEqual(found.verdict, "ask how it knew")
        self.assertLess(fills.a_day_later, 12_000)
        self.assertGreater(found.idea.end, 50_000)


class TestShowing(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        write_sample(self.root)

    def call(self, *said: object) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = luckcheck.main([str(w) for w in said])
        return code, out.getvalue()

    def test_the_samples_say_what_the_guide_says(self):
        harbour, tides = (self.root / f"{n}.csv" for n in ("harbour",
                                                           "tides"))
        for said, begins in (
                ((harbour, "--hold", "price > average(200)"), "NO."),
                ((harbour, "--hold", "average(a) > average(b)", "--vary",
                  "a=5,10,20,50", "--vary", "b=60,100,150,200"),
                 "MAYBE LUCK."),
                ((tides, "--hold", "price > average(50)"),
                 "MORE THAN LUCK")):
            with self.subTest(begins):
                code, text = self.call("check", *said)
                self.assertEqual((code, text[:len(begins)]), (0, begins))
        code, text = self.call("trades", harbour, self.root / "guru.csv")
        self.assertTrue(text.startswith("NOT TO BE BELIEVED."), text)
        self.assertIn("TOO GOOD.", text)

    def test_no_line_is_too_wide(self):
        _, text = self.call("check", self.root / "harbour.csv", "--hold",
                            "average(a) > average(b)", "--vary", "a=5,10",
                            "--vary", "b=60..200/20")
        self.assertLess(max(map(len, text.splitlines())), 80)
        self.assertIn("and 11 more", text)

    def test_for_a_program_and_as_a_picture(self):
        code, text = self.call(
            "check", self.root / "harbour.csv", "--buy", "rsi(14) < 30",
            "--sell", "rsi(14) > 60", "--json", "--picture",
            self.root / "a.svg")
        data = json.loads(text)
        self.assertEqual(data["ideas_tried"], 1)
        self.assertEqual(data["began_with"], 10_000)
        svg = (self.root / "a.svg").read_text(encoding="utf-8")
        self.assertTrue(svg.startswith("<svg "))
        self.assertEqual(svg.count("<polyline"), 2)
        self.assertNotIn("nan", svg)

    def test_what_goes_wrong_is_one_sentence(self):
        for said in (("check", self.root / "none.csv", "--hold", "1<2"),
                     ("check", self.root / "harbour.csv"),
                     ("check", self.root / "harbour.csv", "--hold",
                      "price > average(n)", "--vary", "n=x"),
                     ("trades", self.root / "harbour.csv",
                      self.root / "tides.csv")):
            code, text = self.call(*said)
            with self.subTest(said[-1]):
                self.assertEqual(code, 2)
                self.assertTrue(text.startswith("luckcheck: "), text)
        self.assertIn("average(50)", self.call("rules")[1])
        self.assertIn("serve", self.call("setup", self.root)[1])

    def test_values_to_vary(self):
        self.assertEqual(luckcheck.varied(["n=10..30/10", "m=1,2.5"]),
                         {"n": [10, 20, 30], "m": [1, 2.5]})
        for bad in ("n", "n=", "nn=3", "n=1..5/0", "n=1..9999999/1"):
            with self.subTest(bad), self.assertRaises(AtlasError):
                luckcheck.varied([bad])

    def test_the_drawing_of_a_flat_price(self):
        found = check(prices(*[10.0] * 60), FREE, rule("price > 11"))
        for text in (drawing(found), page(found)):
            self.assertNotIn("nan", text)
        self.assertEqual(as_data(found, FREE)["verdict"], "too little to say")


class TestForAnAI(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "prices"
        write_sample(self.root)
        (self.root.parent / "secret.csv").write_text("Date,Close\n")
        self.server = luckcheck.server(self.root)

    def call(self, name: str, **given: object) -> dict:
        return self.server.call(name, given)

    def test_it_counts_the_ideas_that_were_tried(self):
        counts = []
        for hold in ("price > average(50)", "price > average(20)",
                     "PRICE  >  average(20)", "rsi(14) < 50"):
            said = self.call("test_rule", file="tides.csv", hold=hold)
            data = json.loads(said["content"][0]["text"])
            counts.append((data["ideas_tried"], data["chance_of_luck"]))
        self.assertEqual([c for c, _ in counts], [1, 2, 2, 3])
        again = json.loads(self.call(
            "test_rule", file="tides.csv", hold="price > average(50)")[
            "content"][0]["text"])
        self.assertGreater(again["chance_of_luck"], counts[0][1])
        # and each file by itself
        other = json.loads(self.call(
            "test_rule", file="harbour.csv", hold="price > average(50)")[
            "content"][0]["text"])
        self.assertEqual(other["ideas_tried"], 1)

    def test_it_reads_in_its_folder_only(self):
        for file in ("../secret.csv", str(self.root.parent / "secret.csv"),
                     "none.csv", ".", ""):
            with self.subTest(file):
                said = self.call("test_rule", file=file, hold="1<2")
                self.assertTrue(said["isError"])
                self.assertIn("no such file", said["content"][0]["text"])
        listed = json.dumps(self.call("price_files"))
        self.assertIn("harbour.csv", listed)
        self.assertNotIn("secret", listed)


if __name__ == "__main__":
    unittest.main()
