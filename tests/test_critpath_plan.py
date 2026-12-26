"""Working time and the critical path, worked out by hand and against MPXJ."""

from __future__ import annotations

import json
import random
import unittest
from datetime import date, datetime
from pathlib import Path

from atlas.systems.critpath_files import load
from atlas.systems.critpath_plan import (ALWAYS, DAY, STANDARD, Calendar,
                                         Link, Network, Plan, PlanError, Task,
                                         Week, day_of, in_order, minutes,
                                         moment)

PLANS = Path(__file__).parent / "plans"


def at(text: str) -> int:
    return minutes(datetime.fromisoformat(text))


MONDAY = at("2026-09-07 08:00")


def laid(week: Week = STANDARD) -> Calendar:
    return Calendar(week, day_of(date(2026, 1, 1)), day_of(date(2028, 1, 1)))


def plan(tasks: dict[str, tuple], **more) -> Plan:
    """Tasks as (days, [(before, kind, days of lag)], other fields)."""
    made = {}
    for ident, (days, links, *rest) in tasks.items():
        made[ident] = Task(ident, ident, round(days * 480), links=[
            Link(b, k, round(lag * 480)) for b, k, lag in links],
            **(rest[0] if rest else {}))
    return Plan("p", MONDAY, made, **more)


def dates(p: Plan) -> dict[str, tuple[str, str]]:
    net = Network(p)
    starts, ends, _ = net.forward()
    return {t.ident: tuple(f"{moment(v[n]):%d.%m %H:%M}"
                           for v in (starts, ends))
            for n, t in enumerate(net.order)}


class TestCalendars(unittest.TestCase):
    def test_work_goes_round_nights_and_weekends(self):
        c = laid()
        for start, hours, end in (
                ("2026-09-07 08:00", 8, "2026-09-07 17:00"),
                ("2026-09-07 11:00", 2, "2026-09-07 14:00"),
                ("2026-09-11 16:00", 2, "2026-09-14 09:00"),
                ("2026-09-07 08:00", 40, "2026-09-11 17:00"),
                ("2026-09-07 08:00", 4, "2026-09-07 12:00")):
            with self.subTest(start, hours=hours):
                self.assertEqual(moment(c.add(at(start), hours * 60)),
                                 moment(at(end)))
                self.assertEqual(moment(c.take(at(end), hours * 60)),
                                 moment(at(start)))
        self.assertEqual(c.opens(at("2026-09-07 12:00")),
                         at("2026-09-07 13:00"))
        self.assertEqual(c.closes(at("2026-09-07 13:00")),
                         at("2026-09-07 12:00"))
        self.assertEqual(c.opens(at("2026-09-12 10:00")),
                         at("2026-09-14 08:00"))
        self.assertEqual(c.add(at("2026-09-14 09:00"), -120),
                         at("2026-09-11 16:00"))

    def test_adding_minute_by_minute_gives_the_same(self):
        rng = random.Random(4)
        week = Week("odd", [[(rng.randrange(0, 300), rng.randrange(
            301, 700)), (720, DAY)] if rng.random() < .7 else []
            for _ in range(7)])
        c = Calendar(week, 0, 200)
        works = [any(a <= m % DAY < b for a, b in week.on(m // DAY))
                 for m in range(40 * DAY)]
        for _ in range(300):
            start, work = rng.randrange(10 * DAY), rng.randrange(1, 5000)
            now, left = start, work
            while left:
                left -= works[now]
                now += 1
            self.assertEqual(c.add(start, work), now)
            self.assertEqual(c.worked(start), sum(works[:start]))

    def test_exceptions_and_other_weeks(self):
        week = Week("w", list(STANDARD.days), {
            day_of(date(2026, 9, 8)): [], day_of(date(2026, 9, 12)): [
                (480, 720)]}, [(day_of(date(2026, 9, 14)), day_of(date(
                    2026, 9, 18)), [[(600, 660)]] * 7)])
        c = laid(week)
        self.assertEqual(c.add(MONDAY, 9 * 60), at("2026-09-09 09:00"))
        self.assertEqual(c.opens(at("2026-09-11 17:00")),
                         at("2026-09-12 08:00"))
        self.assertEqual(c.add(at("2026-09-14 08:00"), 90),
                         at("2026-09-15 10:30"))
        both = STANDARD.both(Week("nine to one", [[(540, 780)]] * 7))
        self.assertEqual(both.on(day_of(date(2026, 9, 7))), [(540, 720)])
        self.assertEqual(both.on(day_of(date(2026, 9, 12))), [])
        wet = both.without([day_of(date(2026, 9, 7))])
        self.assertEqual((wet.on(day_of(date(2026, 9, 7))),
                          wet.on(day_of(date(2026, 9, 8)))),
                         ([], [(540, 720)]))
        first, last = (day_of(date(y, 1, 1)) for y in (2026, 2027))
        self.assertIs(both.lay(first, last), both.lay(first, last))
        self.assertNotEqual(both.lay(first, last).total,
                            wet.lay(first, last).total)

    def test_what_is_refused(self):
        for week, words in (
                (Week("none", [[]] * 7), "no working time"),
                (Week("twice", [[(0, 60), (30, 90)]] * 7), "overlap")):
            with self.assertRaisesRegex(PlanError, words):
                laid(week)
        for attempt in (lambda c: c.add(MONDAY, 10 ** 7),
                        lambda c: c.take(MONDAY, 10 ** 7),
                        lambda c: c.opens(at("2030-01-01 00:00"))):
            with self.assertRaisesRegex(PlanError, "goes (on past|back)"):
                attempt(laid())


class TestTheNetwork(unittest.TestCase):
    def test_each_kind_of_link(self):
        for kind, lag, start, end in (
                ("FS", 0, "09.09 13:00", "10.09 12:00"),
                ("FS", 1, "10.09 13:00", "11.09 12:00"),
                ("FS", -1, "08.09 13:00", "09.09 12:00"),
                ("SS", .5, "07.09 13:00", "08.09 12:00"),
                ("FF", 0, "08.09 13:00", "09.09 12:00"),
                ("FF", 1, "09.09 13:00", "10.09 12:00"),
                ("SF", 3, "08.09 17:00", "09.09 17:00")):
            with self.subTest(kind, lag=lag):
                got = dates(plan({"a": (2.5, []), "b": (1, [("a", kind,
                                                             lag)])}))["b"]
                if kind == "SF":
                    self.assertEqual(got[1], end)
                else:
                    self.assertEqual(got, (start, end))

    def test_slack_and_the_path(self):
        p = plan({"a": (2, []), "b": (5, []), "c": (1, [("a", "FS", 0),
                                                        ("b", "FS", 0)]),
                  "end": (0, [("c", "FS", 0)])})
        net = Network(p)
        _, ends, drivers = net.forward()
        self.assertEqual([net.order[n].ident for n in net.path(
            ends, drivers)], ["end", "c", "b"])
        self.assertEqual(net.slack(), {"a": 1440, "b": 0, "c": 0, "end": 0})
        p.tasks["b"].late_finish = at("2026-09-10 17:00")
        self.assertEqual(Network(p).slack()["b"], -480, "a day too late")

    def test_work_under_way(self):
        p = plan({
            "done": (2, [], {"began": MONDAY, "ended": at(
                "2026-09-09 17:00")}),
            "half": (4, [("done", "FS", 0)], {"began": at(
                "2026-09-10 08:00"), "left": 960}),
            "next": (1, [("half", "FS", 0)]),
            "free": (1, []),
            "pinned": (1, [], {"not_before": at("2026-09-21 08:00")}),
            "over": (2, [], {"done_not_before": at("2026-09-22 17:00")})},
            as_of=at("2026-09-14 08:00"))
        got = dates(p)
        self.assertEqual(got, {
            "done": ("07.09 08:00", "09.09 17:00"),
            "half": ("10.09 08:00", "15.09 17:00"),
            "next": ("16.09 08:00", "16.09 17:00"),
            "free": ("14.09 08:00", "14.09 17:00"),
            "pinned": ("21.09 08:00", "21.09 17:00"),
            "over": ("21.09 08:00", "22.09 17:00")})
        self.assertNotIn("done", Network(p).slack())

    def test_night_work_and_lags_in_calendar_days(self):
        p = plan({"pour": (1, []), "cure": (0, [], {"week": ALWAYS}),
                  "strip": (1, [])})
        p.tasks["cure"].work = 3 * DAY
        p.tasks["cure"].links = [Link("pour")]
        p.tasks["strip"].links = [Link("cure"), Link("pour", "FS", 2 * DAY,
                                                     True)]
        self.assertEqual(dates(p)["cure"], ("07.09 17:00", "10.09 17:00"))
        self.assertEqual(dates(p)["strip"][0], "11.09 08:00")
        p.tasks["strip"].links = [Link("pour", "FS", 2 * DAY, True)]
        self.assertEqual(dates(p)["strip"][0], "10.09 08:00")

    def test_a_date_that_cannot_be_right(self):
        p = plan({"a": (1, []), "b": (1, [], {"not_before": at(
            "2226-01-01 08:00")})})
        with self.assertRaisesRegex(PlanError, "from 2026 to 2226"):
            Network(p)

    def test_a_circle_is_named(self):
        with self.assertRaisesRegex(PlanError, "in a circle: b < c"):
            in_order(plan({"a": (1, []), "b": (1, [("c", "FS", 0)]),
                           "c": (1, [("b", "FS", 0), ("a", "FS", 0)]),
                           "d": (1, [("c", "FS", 0)])}).tasks)
        with self.assertRaisesRegex(PlanError, "waits for 'x', which is not"):
            Network(plan({"a": (1, [("x", "FS", 0)])}))


class TestAgainstMpxj(unittest.TestCase):
    """Plans that MPXJ made up and scheduled, with links of every kind, lags,
    two calendars and constraints."""

    def compare(self, name: str, answer: str, dates_of: slice,
                lag_by: str = "") -> int:
        p = load(PLANS / name).plan
        if lag_by:
            p.lag_by = lag_by
        net = Network(p)
        starts, ends, _ = net.forward()
        late = net.backward(max(ends))
        found = {t.name: n for n, t in enumerate(net.order)}
        rows = json.loads((PLANS / answer).read_text("utf-8"))
        for row in rows:
            n = found[row[0]]
            mine = [v[n] for v in (starts, ends, *late)][dates_of]
            theirs = [at(d) for d in row[1:5][dates_of]]
            if dates_of == slice(1, 2) and row[4] != "None":
                theirs = [at(row[4])]       # it is finished
            by = net.calendars[n]
            with self.subTest(name, task=row[0]):
                self.assertEqual([by.worked(v) for v in mine],
                                 [by.worked(v) for v in theirs])
        return len(rows)

    def test_microsofts_way(self):
        self.assertGreater(self.compare("ms5.xml", "ms5.json", slice(4),
                                        "after"), 20)

    def test_primaveras_way(self):
        for name in ("p65.xer", "p65.pm.xml"):
            self.compare(name, "p65.json", slice(4))

    def test_a_plan_under_way(self):
        self.compare("run3.xer", "run3.json", slice(1, 2))


if __name__ == "__main__":
    unittest.main()
