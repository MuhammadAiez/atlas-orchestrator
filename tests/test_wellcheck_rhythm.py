"""How long it is usually quiet, and what that would have been worth."""

from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta, timezone

from atlas.systems.wellcheck_rhythm import (ANSWER, DAY, HOUR, LEAST, MARGINS,
                                            MINUTE, OUT_AT_LEAST, SLOTS, STEP,
                                            Clock, Quiet, Rhythm, Sign,
                                            TooFewDays, quiets)
from atlas.systems.wellcheck_show import curve, made_up

UTC = Clock(timezone.utc)
FIRST = datetime(2026, 9, 1)
MIDNIGHT = UTC.at(FIRST, 0)


def at(day: int, hour: float) -> float:
    return MIDNIGHT + day * DAY + hour * HOUR


def regular(days: int, up: float = 7, bed: float = 22, nap: float = 14,
            ) -> list[Sign]:
    """Somebody who moves every ten minutes from morning to evening, but for
    two hours after dinner."""
    return [Sign(at(day, up + n / 6), "kitchen" if n % 2 else "hall")
            for day in range(days) for n in range(int((bed - up) * 6) + 1)
            if not nap < up + n / 6 < nap + 2]


class TestQuiets(unittest.TestCase):
    def signs(self, *minutes, door=()):
        return sorted([Sign(m * MINUTE, "x") for m in minutes]
                      + [Sign(m * MINUTE, "door", True) for m in door])

    def lengths(self, signs, until):
        return [(round(q.begin / 60), round(q.end / 60), q.out)
                for q in quiets(signs, until * MINUTE)]

    def test_between_two_signs(self):
        self.assertEqual(self.lengths(self.signs(0, 10, 40), 100),
                         [(0, 10, False), (10, 40, False), (40, 100, False)])
        self.assertEqual(quiets([], 5.0), [])
        self.assertEqual(self.lengths(self.signs(0, 10, 40), 20),
                         [(0, 10, False), (10, 20, False)])

    def test_who_leaves_is_out_until_they_are_back(self):
        # one minute after the door is still the way out
        signs = self.signs(0, 11, 200, 203, 206, 220, door=(10, 199))
        self.assertEqual(self.lengths(signs, 230), [
            (0, 10, False), (10, 199, True), (199, 203, False),
            (203, 206, False), (206, 220, False), (220, 230, False)])

    def test_a_sensor_that_sees_something_once_brings_nobody_back(self):
        # as in the empty homes of the records: hours apart, and in pairs
        signs = self.signs(0, 80, 300, 304, 700, door=(10,))
        self.assertEqual(self.lengths(signs, 900)[-1], (10, 900, True))

    def test_three_minutes_do(self):
        signs = self.signs(0, 80, 85, 95, door=(10,))
        self.assertEqual(self.lengths(signs, 200), [
            (0, 10, False), (10, 80, True), (80, 85, False), (85, 95, False),
            (95, 200, False)])

    def test_a_door_that_only_opened_is_no_absence_at_once(self):
        self.assertEqual(self.lengths(self.signs(0, door=(10,)), 18)[-1],
                         (10, 18, False))
        self.assertEqual(self.lengths(self.signs(0, door=(10,)), 25)[-1],
                         (10, 25, True))

    def test_signs_in_any_order(self):
        signs = self.signs(0, 10, 40)
        self.assertEqual(quiets(signs[::-1], 6000.0), quiets(signs, 6000.0))


class TestTheClock(unittest.TestCase):
    def test_a_day_has_all_its_steps(self):
        for slot in (0, 1, 100, SLOTS - 1):
            when = UTC.at(datetime(2026, 5, 3), slot)
            self.assertEqual(UTC.slot(when), slot)
            self.assertEqual(UTC.slot(when + STEP - 1), slot)

    def test_summer_time(self):
        try:
            from zoneinfo import ZoneInfo
            clock = Clock(ZoneInfo("Europe/Oslo"))
        except Exception:                       # Windows has no such table
            self.skipTest("no time zones here")
        day = datetime(2026, 3, 29)             # has 23 hours
        self.assertEqual(clock.at(day + timedelta(1), 0) - clock.at(day, 0),
                         23 * HOUR)
        self.assertEqual(clock.slot(clock.at(day, 12 * 12)), 12 * 12)


class TestRhythm(unittest.TestCase):
    def test_the_limit_is_the_longest_quiet_and_a_little_more(self):
        home = Rhythm(regular(40), at(40, 0), UTC)
        self.assertEqual((home.days, home.margin), (39, 0.0))
        # the night begins at 22, and at 7 it is over
        self.assertEqual(home.usual(at(39, 3)), 6 * HOUR)
        self.assertEqual(home.usual(at(39, 15.99)), 2 * HOUR - STEP)
        self.assertLess(home.usual(at(39, 12)), 20 * MINUTE)
        self.assertEqual(home.limit(at(39, 12)), LEAST)
        self.assertEqual(home.limit(at(39, 3)), 6 * HOUR)
        more = Rhythm(regular(40), at(40, 0), UTC, margin=HOUR)
        self.assertEqual(more.limit(at(39, 3)), 7 * HOUR)

    def test_when_it_would_ask(self):
        home = Rhythm(regular(40), at(40, 0), UTC)
        last = Quiet(at(39, 10), at(39, 10), False)
        self.assertFalse(home.due(last, at(39, 12)))
        self.assertTrue(home.due(last, at(39, 12) + 1))
        self.assertAlmostEqual(home.will_call(last), at(39, 12), delta=STEP)

    def test_one_odd_day_does_not_blind_it(self):
        # on one day, nothing moved from noon on
        signs = [s for s in regular(60) if not at(30, 12) <= s.at < at(31, 7)]
        home = Rhythm(signs, at(60, 0), UTC, margin=0.0)
        self.assertGreater(home._usual[False][UTC.slot(at(59, 5))], 15 * HOUR)
        # but the nights are nine hours long, and it waits for ten
        self.assertAlmostEqual(home.limit(at(59, 5)), 10 * HOUR, delta=STEP)

    def test_what_nobody_saw_is_not_quiet(self):
        signs = [s for s in regular(60) if not at(30, 9) <= s.at < at(33, 9)]
        blind = Rhythm(signs, at(60, 0), UTC, margin=0.0,
                       unseen=[(at(30, 9), at(33, 9))])
        whole = Rhythm(regular(60), at(60, 0), UTC, margin=0.0)
        self.assertEqual([blind.limit(at(59, h)) for h in range(24)],
                         [whole.limit(at(59, h)) for h in range(24)])

    def test_too_few_days(self):
        with self.assertRaisesRegex(TooFewDays, "9 whole days .* 14 are"):
            Rhythm(regular(10), at(10, 0), UTC)
        with self.assertRaisesRegex(TooFewDays, "nothing has moved"):
            Rhythm([], at(10, 0), UTC)
        self.assertEqual(Rhythm(regular(17), at(17, 0), UTC).results, [])

    def test_who_is_out_may_stay_away(self):
        signs = regular(40)
        for day in range(40):
            signs = [s for s in signs if not at(day, 9) < s.at < at(day, 11)]
            signs += [Sign(at(day, h), "door", True) for h in (9.05, 10.9)]
        home = Rhythm(signs, at(40, 0), UTC)
        self.assertEqual(home.limit(at(39, 10), True), OUT_AT_LEAST)


class TestTheTrial(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Rhythm(made_up(3, date(2026, 9, 1), 75, UTC),
                          at(75, 0), UTC)

    def test_nothing_is_called_for_when_every_day_is_the_same(self):
        home = Rhythm(regular(60), at(60, 0), UTC)
        for result in home.results:
            self.assertEqual((result.asks, result.calls, result.days),
                             (0, 0, 45))

    def test_what_counts_as_asked_and_as_called(self):
        signs = regular(60)
        for day, until in ((50, 12.15), (55, 13)):
            signs = [s for s in signs
                     if not at(day, 10) < s.at < at(day, until)]
        result = Rhythm(signs, at(60, 0), UTC).results[0]
        # two hours and five minutes are asked about; after three hours the
        # family has been called as well, once
        self.assertEqual((result.asks, result.calls), (2, 1))

    def test_the_delays_are_what_comes_out_by_hand(self):
        home = Rhythm(regular(60), at(60, 0), UTC)
        result = home.results[0]
        self.assertEqual(len(result.delays), 45 * 48)
        self.assertEqual(len(result.by_day), 45 * 24)
        # who stops at noon is asked when it is more than two hours, and the
        # family hears of it ten minutes later
        self.assertEqual(result.within_by_day(.5), 2 * HOUR + STEP + ANSWER)
        # who stops when they go to bed is noticed when the night is over
        self.assertAlmostEqual(result.delays[-1], 9 * HOUR + ANSWER,
                               delta=2 * STEP)

    def test_more_patience_means_later_and_fewer(self):
        results = self.home.results
        self.assertEqual([r.margin for r in results], list(MARGINS))
        for one, two in zip(results, results[1:]):
            self.assertGreaterEqual(one.calls, two.calls)
            self.assertGreaterEqual(one.asks, two.asks)
            self.assertLessEqual(one.within(.5), two.within(.5))
        self.assertGreater(results[0].asks, results[-1].asks)
        for result in results:
            self.assertGreaterEqual(result.asks, result.calls)

    def test_the_least_that_is_bearable_is_chosen(self):
        chosen = next(r for r in self.home.results
                      if r.margin == self.home.margin)
        self.assertLessEqual(chosen.a_month, 1)
        for result in self.home.results:
            if result.margin < self.home.margin:
                self.assertGreater(result.a_month, 1)
        eager = Rhythm(made_up(3, date(2026, 9, 1), 75, UTC), at(75, 0), UTC,
                       a_month=99)
        self.assertEqual(eager.margin, 0)

    def test_a_day_is_judged_by_the_days_before_it(self):
        """What happens later changes nothing about an earlier day."""
        signs = made_up(5, date(2026, 9, 1), 80, UTC)
        whole = Rhythm(signs, at(50, 0), UTC)
        early = Rhythm([s for s in signs if s.at < at(50, 0)], at(50, 0), UTC)
        self.assertEqual(whole.results, early.results)

    def test_one_limit_for_the_whole_day(self):
        best = self.home.results[3]
        plain = self.home.plain(best.calls)
        self.assertLessEqual(plain.calls, best.calls)
        shorter = plain.margin - HOUR // 2
        rows = self.home._table.days[-plain.days:]
        begun = {round((n * DAY + slot * STEP - found[0]) / 600)
                 for n, row in enumerate(rows)
                 for slot, found in enumerate(row)
                 if found and not found[1]
                 and found[0] >= shorter + ANSWER}
        self.assertGreater(len(begun), best.calls)
        # by day the learned limit is the faster one, which is its point
        self.assertLess(best.within_by_day(.5), plain.within_by_day(.5))

    def test_the_chart_says_what_the_limits_are(self):
        text = curve(self.home)
        self.assertEqual((text.count("<polygon"), text.count("<polyline")),
                         (1, 1))
        points = text.partition("<polyline")[2].partition('points="')[
            2].partition('"')[0].split()
        self.assertEqual(len(points), SLOTS)
        self.assertRegex(text, r"At 3 in the night after \d+h\d\d, at noon")

    def test_a_made_up_home_is_the_same_each_time(self):
        self.assertEqual(made_up(3, date(2026, 9, 1), 5, UTC),
                         made_up(3, date(2026, 9, 1), 5, UTC))


if __name__ == "__main__":
    unittest.main()
