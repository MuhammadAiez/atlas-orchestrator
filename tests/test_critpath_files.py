"""Plans read from the three formats, and written back."""

from __future__ import annotations

import random
import unittest
from datetime import date, datetime
from pathlib import Path

from atlas.systems import critpath
from atlas.systems.critpath_files import _xer_week, load, loads
from atlas.systems.critpath_plan import (ALWAYS, DAY, Link, PlanError,
                                         as_json, day_of, in_order, minutes)

PLANS = Path(__file__).parent / "plans"
NAMES = ("ms5.xml", "p65.xer", "p65.pm.xml", "run3.xer")


def at(text: str) -> int:
    return minutes(datetime.fromisoformat(text))


def mspdi(tasks: str, more: str = "", calendars: str = "") -> bytes:
    return (f'<?xml version="1.0"?><Project xmlns="http://schemas.microsoft.'
            f'com/project"><Title>T</Title><StartDate>2026-09-07T08:00:00'
            f'</StartDate>{more}<Calendars>{calendars}</Calendars><Tasks>'
            f'{tasks}</Tasks></Project>').encode()


def task(uid: int, fields: str = "", level: int = 1, hours: int = 8,
         ) -> str:
    return (f"<Task><UID>{uid}</UID><ID>{uid}</ID><Name>t{uid}</Name>"
            f"<OutlineLevel>{level}</OutlineLevel><Duration>PT{hours}H0M0S"
            f"</Duration>{fields}</Task>")


def after(uid: int, kind: int = 1, lag: int = 0, unit: int = 7) -> str:
    return (f"<PredecessorLink><PredecessorUID>{uid}</PredecessorUID><Type>"
            f"{kind}</Type><LinkLag>{lag}</LinkLag><LagFormat>{unit}"
            f"</LagFormat></PredecessorLink>")


class TestMicrosoft(unittest.TestCase):
    def test_constraints_and_progress(self):
        def one(fields: str):
            return loads(mspdi(task(1, fields))).plan.tasks["1"]
        when = "<ConstraintDate>2026-10-01T08:00:00</ConstraintDate>"
        for kind, set_ in ((2, {"not_before", "late_start"}),
                           (3, {"done_not_before", "late_finish"}),
                           (4, {"not_before"}), (5, {"late_start"}),
                           (6, {"done_not_before"}), (7, {"late_finish"}),
                           (0, set())):
            found = one(f"<ConstraintType>{kind}</ConstraintType>{when}")
            self.assertEqual({n for n in (
                "not_before", "late_start", "done_not_before", "late_finish")
                if getattr(found, n) == at("2026-10-01 08:00")}, set_, kind)
        manual = one("<Manual>1</Manual><Start>2026-09-20T08:00:00</Start>")
        self.assertEqual(manual.not_before, at("2026-09-20 08:00"))
        done = one("<ActualStart>2026-09-07T08:00:00</ActualStart>"
                   "<ActualFinish>2026-09-09T12:00:00</ActualFinish>"
                   "<Baseline><Number>0</Number><Duration>PT16H0M0S"
                   "</Duration><Finish>2026-09-08T17:00:00</Finish>"
                   "</Baseline>")
        self.assertEqual((done.work, done.planned, done.left, done.to_do),
                         (20 * 60, 960, 0, 0), "twenty hours, not eight")
        self.assertEqual(done.promised, at("2026-09-08 17:00"))
        half = one("<ActualStart>2026-09-07T08:00:00</ActualStart>"
                   "<RemainingDuration>PT3H0M0S</RemainingDuration>")
        self.assertEqual((half.work, half.to_do), (480, 180))

    def test_summaries_and_what_is_left_out(self):
        found = loads(mspdi(
            task(0) + task(1, "<Summary>1</Summary>") + task(2, level=2)
            + task(3, after(2), 2) + task(4, after(1))
            + task(5, "<Active>0</Active>") + task(6, after(5))
            + task(7, "<IsNull>1</IsNull>")
            + task(8, "<Summary>1</Summary>" + after(4))
            + task(9, "", 2) + task(10, "", 2)))
        tasks = found.plan.tasks
        self.assertEqual(list(tasks), ["2", "3", "4", "6", "9", "10"])
        self.assertEqual({i: [k.before for k in t.links]
                          for i, t in tasks.items()},
                         {"2": [], "3": ["2"], "4": ["2", "3"], "6": [],
                          "9": ["4"], "10": ["4"]})
        self.assertEqual(tasks["3"].group, "t1")
        self.assertIn("'t5' is inactive", found.plan.notes[0])

    def test_lags(self):
        tasks = loads(mspdi(
            task(1, hours=20) + task(2, after(1, 1, 4800)) + task(3, after(
                1, 3, 50, 19)) + task(4, after(1, 0, -14400, 8))
            + task(5, after(1, 2)) + task(6, "<DurationFormat>8"
                                          "</DurationFormat>", hours=24))
            ).plan.tasks
        self.assertEqual([tasks[str(n)].links for n in range(2, 6)], [
            [Link("1", "FS", 480)], [Link("1", "SS", 600)],
            [Link("1", "FF", -1440, True)], [Link("1", "SF", 0)]])
        self.assertIs(tasks["6"].week, ALWAYS)

    def test_calendars(self):
        def period(a: str, b: str) -> str:
            return (f"<TimePeriod><FromDate>{a}T00:00:00</FromDate><ToDate>"
                    f"{b}T23:59:00</ToDate></TimePeriod>")

        def times(a: str, b: str) -> str:
            return (f"<DayWorking>1</DayWorking><WorkingTimes><WorkingTime>"
                    f"<FromTime>{a}:00</FromTime><ToTime>{b}:00</ToTime>"
                    f"</WorkingTime></WorkingTimes>")
        off = "<DayWorking>0</DayWorking>"
        base = ("<Calendar><UID>1</UID><Name>Site</Name><WeekDays>"
                + "".join(f"<WeekDay><DayType>{n}</DayType>"
                          + (times("07:00", "15:00") if n > 1 else off)
                          + "</WeekDay>" for n in range(1, 8))
                + "<WeekDay><DayType>0</DayType>" + period(
                    "2026-10-05", "2026-10-06") + off + "</WeekDay>"
                "</WeekDays><Exceptions>"
                "<Exception>" + period("2026-01-01", "2028-12-31")
                + "<Type>2</Type><Month>11</Month><MonthDay>25</MonthDay>"
                + off + "</Exception><Exception>"
                + period("2026-11-02", "2026-11-30") + "<Type>6</Type>"
                "<DaysOfWeek>32</DaysOfWeek><Period>2</Period>" + off
                + "</Exception><Exception><Name>odd</Name>"
                + period("2026-11-02", "2026-11-30") + "<Type>5</Type>" + off
                + "</Exception></Exceptions><WorkWeeks><WorkWeek>"
                + period("2027-01-04", "2027-01-10") + "<WeekDays><WeekDay>"
                "<DayType>2</DayType>" + times("20:00", "00:00")
                + "</WeekDay></WeekDays></WorkWeek></WorkWeeks></Calendar>"
                "<Calendar><UID>2</UID><Name>Crew</Name><BaseCalendarUID>1"
                "</BaseCalendarUID><WeekDays><WeekDay><DayType>7</DayType>"
                + off + "</WeekDay></WeekDays></Calendar>")
        p = loads(mspdi(task(1, "<CalendarUID>2</CalendarUID>"),
                        "<CalendarUID>1</CalendarUID>", base)).plan
        site, crew = p.week, p.tasks["1"].week

        def on(week, text: str):
            return list(week.on(day_of(date.fromisoformat(text))))
        self.assertEqual(on(site, "2026-09-12"), [(420, 900)])
        self.assertEqual(on(crew, "2026-09-12"), [])
        for free in ("2026-09-13", "2026-10-06", "2026-12-25", "2027-12-25",
                     "2026-11-06", "2026-11-20"):
            self.assertEqual(on(crew, free), [], free)
        self.assertEqual(on(crew, "2026-11-13"), [(420, 900)])
        self.assertEqual(on(site, "2027-01-04"), [(1200, DAY)])
        self.assertIn("'odd'", " ".join(p.notes))

    def test_a_crew_has_a_week_of_its_own(self):
        days = "".join(f"<WeekDay><DayType>{n}</DayType><DayWorking>"
                       f"{int(n == 3)}</DayWorking><WorkingTimes><WorkingTime>"
                       f"<FromTime>08:00:00</FromTime><ToTime>12:00:00"
                       f"</ToTime></WorkingTime></WorkingTimes></WeekDay>"
                       for n in range(1, 8))
        data = mspdi(task(1) + task(2), calendars=(
            f"<Calendar><UID>5</UID><Name>Tuesdays</Name><WeekDays>{days}"
            f"</WeekDays></Calendar>")).replace(b"</Project>", (
                "<Resources><Resource><UID>1</UID><Name>Crane</Name><Type>1"
                "</Type><CalendarUID>5</CalendarUID></Resource><Resource>"
                "<UID>2</UID><Name>Sand</Name><Type>0</Type></Resource>"
                "</Resources><Assignments><Assignment><TaskUID>1</TaskUID>"
                "<ResourceUID>1</ResourceUID></Assignment><Assignment>"
                "<TaskUID>2</TaskUID><ResourceUID>2</ResourceUID>"
                "</Assignment></Assignments></Project>").encode())
        tasks = loads(data).plan.tasks
        self.assertEqual((tasks["1"].week.name, tasks["1"].trades,
                          tasks["2"].trades), ("Tuesdays", ("Crane",), ()))


def xer(**tables: str) -> bytes:
    """Tables given as lines of fields between spaces, with "-" for none."""
    out = ["ERMHDR\t20.12"]
    for name, text in tables.items():
        rows = [[("" if f == "-" else f.replace("_", " ")
                  if n else f) for f in row.split()]
                for n, row in enumerate(text.strip().splitlines())]
        out += [f"%T\t{name}", "%F\t" + "\t".join(rows[0]),
                *("%R\t" + "\t".join(r) for r in rows[1:])]
    return "\r\n".join([*out, "%E", ""]).encode("cp1252")


PROJECTS = "proj_id proj_short_name plan_start_date\n1 ONE 2026-09-07_08:00\n"
TASKS = ("task_id proj_id task_code task_name task_type target_drtn_hr_cnt "
         "remain_drtn_hr_cnt act_start_date act_end_date\n"
         "10 1 A1 Dig- TT-Task 16 0 2026-09-07_08:00 2026-09-09_17:00\n"
         "11 1 A2 Caf\u00e9 TT-Task 8 8 - -\n12 1 A3 Boss TT_LOE 80 80 - -\n")


class TestPrimavera(unittest.TestCase):
    def tables(self, **more: str) -> bytes:
        return xer(**{"PROJECT": PROJECTS, "TASK": TASKS, "TASKPRED": (
            "task_pred_id task_id pred_task_id proj_id pred_proj_id "
            "pred_type lag_hr_cnt\n5 11 10 1 1 PR_SS 4\n"
            "6 11 99 1 2 PR_FS 0\n").replace("PR_SS", "PR_SS"), **more})

    def test_an_xer_by_hand(self):
        source = loads(self.tables().replace(b"PR SS", b"PR_SS").replace(
            b"PR FS", b"PR_FS").replace(b"TT LOE", b"TT_LOE"))
        p = source.plan
        self.assertEqual([t.label for t in p.tasks.values()],
                         ["A1 Dig-", "A2 Caf\u00e9"])
        self.assertEqual(p.tasks["11"].links, [Link("10", "SS", 240)])
        self.assertEqual((p.tasks["10"].work, p.tasks["10"].planned),
                         (1440, 960), "it took a day longer")
        self.assertEqual(p.as_of, at("2026-09-09 17:00"))
        said = " ".join(p.notes)
        for words in ("no status date", "A3 stretches", "not in this plan"):
            self.assertIn(words, said)
        again = source.write({"11": [Link("10", "FS", 90)]}, {
            "11": (at("2026-09-10 08:00"), at("2026-09-10 17:00"))})
        self.assertIn("Caf\u00e9".encode("cp1252"), again)
        self.assertEqual(loads(again).plan.tasks["11"].links,
                         [Link("10", "FS", 90)])

    def test_trades_from_an_activity_code(self):
        data = self.tables(
            ACTVTYPE="actv_code_type_id actv_code_type\n1 Phase\n2 Trade\n",
            ACTVCODE="actv_code_id actv_code_name\n7 One\n8 Steel\n",
            TASKACTV="task_id actv_code_type_id actv_code_id\n11 1 7\n"
                     "11 2 8\n")
        p = loads(data).plan
        self.assertEqual(p.tasks["11"].trades, ("Steel",))
        self.assertIn("activity code", " ".join(p.notes))

    def test_a_calendar_as_primavera_keeps_it(self):
        work = "(0||0(s|07:00|f|15:59)())"
        days = "".join(f"(0||{n}()({work if n in (2, 7) else ''}))"
                       for n in range(1, 8))
        data = ("(0||CalendarData()((0||DaysOfWeek()(" + days + "))"
                "(0||Exceptions()((0||0(d|46384)())(0||1(d|46385)("
                + work + "))))))")
        week = _xer_week("w", data)

        def on(text: str):
            return list(week.on(day_of(date.fromisoformat(text))))
        self.assertEqual([on(d) for d in (
            "2026-12-21", "2026-12-19", "2026-12-22", "2026-12-20")],
            [[(420, 960)], [(420, 960)], [], []], "Monday and Saturday")
        self.assertEqual((on("2026-12-28"), on("2026-12-29")),
                         ([], [(420, 960)]), "a free Monday, for a Tuesday")
        for bad in ("(0||CalendarData()(", "x", "(" * 5000):
            with self.assertRaises(PlanError):
                _xer_week("w", bad)

    def test_several_projects(self):
        data = self.tables(PROJECT=PROJECTS + "2 TWO 2026-09-07_08:00\n",
                           TASK=TASKS + "20 2 B1 Else TT-Task 8 8 - -\n")
        with self.assertRaisesRegex(PlanError, "2 projects.*ONE, TWO"):
            loads(data)
        self.assertEqual(list(loads(data, project="TWO").plan.tasks), ["20"])
        with self.assertRaisesRegex(PlanError, "no project 'X'"):
            loads(data, project="X")


class TestEveryFormat(unittest.TestCase):
    def test_a_file_comes_out_as_it_went_in(self):
        for name in NAMES:
            with self.subTest(name):
                one = load(PLANS / name)
                two = loads(one.write({}, {}))
                self.assertEqual(as_json(two.plan), as_json(one.plan))
                self.assertGreater(len(one.plan.tasks), 10)

    def test_changed_links_are_what_was_asked_for(self):
        rng = random.Random(6)
        for name in NAMES * 5:
            source = load(PLANS / name)
            tasks = source.plan.tasks
            order = [t.ident for t in in_order(tasks)]
            links = {}
            for ident in rng.sample([i for i in order if tasks[i].links], 3):
                kept = tasks[ident].links[1:]
                before = rng.choice(order[:order.index(ident)])
                links[ident] = [k for k in kept if k.before not in (
                    before, tasks[ident].links[0].before)] + [Link(
                        before, rng.choice(("FS", "SS", "FF", "SF")),
                        rng.choice((0, 60, -90, 480)))]
            wanted = critpath._with(source.plan, links)
            found = loads(source.write(links, {})).plan
            self.assertEqual(
                {i: sorted(map(repr, t.links)) for i, t in
                 found.tasks.items()},
                {i: sorted(map(repr, t.links)) for i, t in
                 wanted.tasks.items()}, name)

    def test_what_is_not_a_plan(self):
        bomb = (b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">'
                b'<!ENTITY b "&a;&a;&a;">]><Project xmlns="http://schemas.'
                b'microsoft.com/project"><Title>&b;</Title></Project>')
        for data, words in (
                (b"\xd0\xcf\x11\xe0\xa1\xb1", "save it as XML"),
                (b"PK\x03\x04", "not a plan that is read here"),
                (b"", "not a plan that is read here"),
                (b"<html></html>", "begins with <html>"),
                (b"<Project", "not whole XML"),
                (bomb, "document type"),
                (bomb.decode().encode("utf-16"), "document type"),
                (mspdi(""), "no tasks"),
                (mspdi(task(1, "<ActualStart>soon</ActualStart>")),
                 "not a date"),
                (mspdi(task(1).replace("PT8H0M0S", "8 days")),
                 "not a duration"),
                (xer(PROJECT=PROJECTS), "no project in the file")):
            with self.subTest(data[:20]):
                with self.assertRaisesRegex(PlanError, words):
                    loads(data)
        with self.assertRaisesRegex(PlanError, "cannot be read"):
            load(PLANS / "none.xml")

    def test_mangled_files_end_in_words(self):
        rng = random.Random(8)
        for name in NAMES:
            whole = (PLANS / name).read_bytes()
            for _ in range(25):
                data = bytearray(whole)
                for _ in range(rng.randint(1, 4)):
                    place = rng.randrange(len(data))
                    data[place:place + rng.randint(1, 60)] = rng.randbytes(
                        rng.randint(0, 3))
                try:
                    p = loads(bytes(data)).plan
                    in_order(p.tasks)
                except PlanError:
                    pass


if __name__ == "__main__":
    unittest.main()
