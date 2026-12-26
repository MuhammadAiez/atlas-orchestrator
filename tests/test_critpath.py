"""The odds, the suggestions, and the command."""

from __future__ import annotations

import contextlib
import copy
import io
import json
import statistics
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from atlas import yaml
from atlas.errors import Refusal
from atlas.mcp import McpClient
from atlas.systems import critpath as cp
from atlas.systems import critpath_show as show
from atlas.systems.critpath_files import loads
from atlas.systems.critpath_plan import (DAY, Link, Network, Plan, PlanError,
                                         Task, as_json, day_of, minutes,
                                         moment)

START = minutes(moment(day_of(date(2026, 9, 7)) * DAY + 480))
FREE = ("Electrical", "Plumbing", "Drywall", "Painting")


def plan(tasks: dict[str, tuple], **more) -> Plan:
    """Tasks as (days, those before, trade, area)."""
    return Plan("p", START, {i: Task(
        i, i, d * 480, links=[Link(b) for b in before.split()],
        trades=(rest[0],) if rest and rest[0] else (),
        group=rest[1] if len(rest) > 1 else "")
        for i, (d, before, *rest) in tasks.items()}, **more)


def finished(ratios: dict[str, list[float]]) -> Plan:
    """An earlier project in which each trade's tasks took so long."""
    tasks = {}
    for trade, row in ratios.items():
        for n, ratio in enumerate(row):
            i = f"{trade}{n}"
            tasks[i] = Task(i, i, round(480 * ratio), trades=(trade,),
                            planned=480, began=START, ended=START + 540,
                            left=0)
    return Plan("old", START, tasks)


def site(seed: int = 1) -> tuple[Plan, cp.Habits]:
    """A building under way, and what is learned from two others."""
    p = show.played(show.made_up(seed, "S", date(2026, 9, 7), late=2), seed,
                    day_of(date(2026, 9, 28)) * DAY + 480)
    return p, cp.Habits([p, *(show.played(show.made_up(
        seed + n, "o", date(2024, 3, 4), 6), seed + n) for n in (50, 51))])


class TestHabits(unittest.TestCase):
    def test_a_trade_goes_by_its_own_record(self):
        habits = cp.Habits([finished({"A": [1.0] * 8, "B": [2.0] * 7,
                                      "C": [3.0] * 2})])

        def of(trade: str) -> set[float]:
            return set(habits.of(Task("x", "x", 480, trades=(trade,))))
        self.assertEqual(of("A"), {1.0})
        self.assertEqual(of("C"), of(""), "two say nothing")
        # seven are too few by themselves: all of them, but slower
        self.assertEqual(len(habits.of(Task("x", "x", 1, trades=("B",)))),
                         len(habits.wide[""]))
        shift = min(of("B")) / min(of(""))
        self.assertAlmostEqual(shift, (2 / (28 / 17)) ** (7 / 9))
        self.assertEqual(set(cp.Habits([finished({"A": [1.0] * 11})]).of(
            Task("x", "x", 480, trades=("A",)))), {1.0})
        self.assertEqual(cp.Habits().of(Task("x", "x", 480)), cp.ASSUMED)

    def test_the_worst_so_far_is_not_the_worst(self):
        wide = cp._wider([1.2, 1.0, 1.5])
        self.assertEqual([round(r, 6) for r in wide],
                         [0.8, 1.0, 1.2, 1.5, 1.8])
        self.assertEqual([cp._at([1, 2, 4], s) for s in (0, .25, .5, .75, 1)],
                         [1, 1.5, 2, 3, 4])

    def test_what_is_not_learned_from(self):
        p = finished({"A": [1.0] * 3})
        p.tasks["A0"].planned = None
        p.tasks["A1"].ended = None
        self.assertEqual(cp.Habits([p]).all, [1.0])

    def test_the_basis_is_said(self):
        p = plan({"a": (1, "", "A")})
        self.assertIn("Assumed: tasks take from 0.9 to 1.5",
                      cp.Habits().basis(p))
        self.assertIn("12 finished tasks, in 1 plan; A by their own",
                      cp.Habits([finished({"A": [1.0] * 12})]).basis(p))


class TestForecast(unittest.TestCase):
    def test_a_plan_without_luck_ends_on_its_day(self):
        p = plan({"a": (3, ""), "b": (2, "a")})
        found = cp.forecast(p, cp.Habits([finished({"A": [1.0] * 20})]), 50)
        self.assertEqual({found.by(s) for s in (0.0, .5, .8, 1.0)},
                         {found.planned})
        self.assertEqual(cp.shown(found.planned), "11 Sep 2026")
        day = day_of(date(2026, 9, 11)) * DAY
        self.assertEqual((found.chance(day), found.chance(day - DAY)),
                         (1.0, 0.0), "the whole of the day counts")

    def test_one_task_has_the_odds_of_its_record(self):
        ratios = [0.5 + n / 40 for n in range(41)]
        found = cp.forecast(plan({"a": (20, "")}), cp.Habits([finished(
            {"A": ratios})]), 4000)
        days = [cp.working_days(found.plan, Network(found.plan).calendars[
            0].worked(e) - Network(found.plan).calendars[0].worked(START))
            for e in (found.by(.1), found.by(.5), found.by(.9))]
        for got, want in zip(days, (12, 20, 28)):
            self.assertAlmostEqual(got, want, delta=.8)

    def test_two_tasks_at_once_are_later_than_either(self):
        """The larger of two even draws is on average at two thirds."""
        ratios = [n / 40 + .5 for n in range(41)]
        with mock.patch.object(cp, "TOGETHER", 0.0):
            found = cp.forecast(plan({"a": (20, ""), "b": (20, "")}),
                                cp.Habits([finished({"A": ratios})]), 4000)
        by = Network(found.plan).calendars[0]
        mean = statistics.fmean(by.worked(e) - by.worked(START)
                                for e in found.ends) / 480
        self.assertAlmostEqual(mean, 10 + 20 * 2 / 3, delta=.5)
        self.assertAlmostEqual(sum(r.share for r in found.risks), 1.0)

    def test_shared_luck_makes_the_ends_go_further_apart(self):
        p = plan({str(n): (5, str(n - 1) if n else "") for n in range(20)})
        habits = cp.Habits([finished({"A": [.8, .9, 1, 1.1, 1.5] * 5})])
        spread = []
        for share in (0.0, 0.3, 1.0):
            with mock.patch.object(cp, "TOGETHER", share):
                found = cp.forecast(p, habits, 1500)
            spread.append(found.by(.9) - found.by(.1))
        self.assertLess(spread[0] * 1.4, spread[1])
        self.assertLess(spread[1] * 1.4, spread[2])

    def test_what_decides_the_end(self):
        found = cp.forecast(plan({
            "short": (1, ""), "long": (30, "", "Slow"),
            "end": (0, "short long")}), cp.Habits([finished({
                "Slow": [1.5] * 8, "Other": [1.0] * 8})]), 200)
        [risk] = found.risks
        self.assertEqual((risk.task.name, risk.share), ("long", 1.0))
        self.assertAlmostEqual(risk.days, 15)
        self.assertEqual(found.middle["long"][0], START)

    def test_the_same_seed_gives_the_same(self):
        p, habits = site()
        one, two, three = (cp.forecast(p, habits, 100, s).ends
                           for s in (1, 1, 2))
        self.assertEqual(one, two)
        self.assertNotEqual(one, three)
        for runs in (9, 200_001):
            with self.assertRaisesRegex(PlanError, "runs have to be"):
                cp.forecast(p, habits, runs)

    def test_the_dates_hold_as_often_as_they_say(self):
        """Made-up buildings whose trades keep to a truth that the forecast
        only knows from earlier ones."""
        met = {.5: 0, .8: 0}
        for seed in range(100):
            habits = cp.Habits([show.played(show.made_up(
                9000 + 2 * seed + n, "h", date(2024, 1, 8), 6),
                9000 + 2 * seed + n) for n in range(2)])
            p = show.made_up(500 + seed, "p", date(2026, 9, 7), 4)
            found = cp.forecast(p, habits, 200)
            end = max(t.ended for t in show.played(
                copy.deepcopy(p), 500 + seed).tasks.values())
            for share in met:
                met[share] += end <= found.by(share)
        self.assertTrue(35 <= met[.5] <= 68 and 68 <= met[.8] <= 94, met)

    def test_a_share_of_the_runs(self):
        found = cp.Forecast(plan({"a": (1, "")}), [float(n) for n in range(
            1, 11)], 1.0, [], "")
        self.assertEqual([found.by(s) for s in (0, .05, .1, .5, .8, .81, 1)],
                         [1, 1, 1, 5, 8, 9, 10])

    def test_odds_in_words(self):
        self.assertEqual([cp.odds(s) for s in (0, .004, .01, .5, .99, 1)],
                         ["under 1%", "under 1%", "1%", "50%", "99%",
                          "over 99%"])


class TestTheSite(unittest.TestCase):
    P = {"dig": (3, ""), "wall": (2, "dig", "Masons"),
         "roof": (2, "wall", "Steel")}

    def see(self, text: str) -> tuple[Plan, list[str]]:
        return cp.observed(plan(self.P), yaml.load(text))

    def test_what_the_site_says(self):
        p, said = self.see("""
date: "2026-09-10"
progress:
  - {task: dig, started: "2026-09-08", finished: "2026-09-10"}
  - {task: wall, left: 1.5}
deliveries:
  - {task: roof, arrives: "2026-09-16", what: beams}
weather:
  - {days: ["2026-09-11", "2026-09-17"], stops: [Masons, Steel]}
""")
        self.assertEqual(len(said), 5)
        net = Network(p)
        starts, ends, _ = net.forward()
        self.assertEqual({t.ident: (f"{moment(starts[n]):%d %H}",
                                    f"{moment(ends[n]):%d %H}")
                          for n, t in enumerate(net.order)}, {
            "dig": ("08 08", "10 17"), "wall": ("10 08", "15 12"),
            "roof": ("16 08", "18 17")})
        self.assertIsNone(plan(self.P).tasks["dig"].began)

    def test_what_is_refused(self):
        for text, words in (
                ("wether: []", "no 'wether'"), ("- a", "has to have names"),
                ("progress:\n  - {task: dig, lft: 1}", "'lft'"),
                ("progress:\n  - {task: dug, left: 1}", "no task is called"),
                ("progress:\n  - {task: dig, left: -1}", "number of days"),
                ("progress:\n  - {task: dig, left: true}", "number of days"),
                ('date: "2026-09-01"', "older than the plan"),
                ('date: "1.9.2026"', "not a date like"),
                ('date: "2026-09-08"\nprogress:\n  - {task: dig, finished: '
                 '"2026-09-09"}', "after the report's"),
                ('date: "2026-09-09"\nprogress:\n  - {task: dig, started: '
                 '"2026-09-09", finished: "2026-09-08"}', "before it"),
                ('weather:\n  - {days: ["2026-09-08"], stops: [Elves]}',
                 "'Elves'")):
            with self.subTest(text), self.assertRaisesRegex(PlanError,
                                                            words):
                self.see(text)
        same = plan({"a": (1, ""), "b": (1, "")})
        same.tasks["b"].name = "a"
        same.tasks["a"].code = same.tasks["b"].code = "x"
        with self.assertRaisesRegex(PlanError, "several are"):
            cp.observed(same, {"progress": [{"task": "a", "left": 1}]})


class TestCheck(unittest.TestCase):
    def test_what_stands_out(self):
        p = plan({"a": (1, ""), "loose": (1, ""), "long": (60, "a"),
                  "early": (1, "long"), "end": (0, "early")},
                 as_of=START + DAY)
        p.tasks["a"].not_before = p.tasks["a"].late_start = START
        p.tasks["early"].began = START
        p.tasks["long"].late_finish = START + 20 * DAY
        p.tasks["loose"].start, p.tasks["loose"].finish = START, START + 540
        said = " / ".join(cp.check(p))
        for words in ("1 have nothing after them, so a delay in them is not "
                      "seen: loose", "wait for nothing", "are pinned",
                      "cannot meet the date", "more than two months",
                      "before what they wait for", "should be finished"):
            self.assertIn(words, said)
        self.assertEqual(cp.check(plan({"a": (1, ""), "b": (1, "a")})), [])


class TestSuggestions(unittest.TestCase):
    #: One crew goes north, east, south. The east is not ready for a while.
    P = {"n": (5, "", "Paint", "north"), "e": (5, "n", "Paint", "east"),
         "s": (5, "e", "Paint", "south"), "end": (0, "s")}
    H = {"Paint": [.9, 1.0, 1.1, 1.0] * 4}

    def late(self) -> Plan:
        p = plan(self.P)
        p.tasks["e"].not_before = START + 14 * DAY
        return p

    def test_a_crew_goes_where_it_can_work(self):
        habits = cp.Habits([finished(self.H)])
        found = cp.suggest(self.late(), habits, ["Paint"])
        self.assertEqual([m.text for m in found[0].moves],
                         ["Do south before east: Paint"])
        links = {i: [k.before for k in t.links]
                 for i, t in found[0].plan.tasks.items()}
        self.assertEqual(links, {"n": [], "s": ["n"], "e": ["s"],
                                 "end": ["s"]})
        self.assertAlmostEqual(found[0].trial.saved, 5, delta=1)
        self.assertEqual(cp.suggest(plan(self.P), habits, ["Paint"])[
            0].moves[0].kind, "second crew", "a swap alone wins nothing")

    def test_only_an_order_that_is_a_choice(self):
        p = self.late()
        self.assertEqual(cp.crews_to_ask_about(p), ["Paint"])
        self.assertEqual(cp.moves(p, []), [])
        self.assertEqual({m.kind for m in cp.moves(p, ["Paint"])},
                         {"swap", "second crew"})
        p.tasks["x"] = Task("x", "x", 480, links=[Link("e")])
        p.tasks["s"].links.append(Link("x"))
        kinds = [m.text for m in cp.moves(p, ["Paint"])]
        self.assertFalse(any("south before east" in t for t in kinds),
                         "the south needs what is done after the east")
        with self.assertRaisesRegex(PlanError, "'Elves'. There are: Paint"):
            cp.suggest(p, cp.Habits([finished(self.H)]), ["Elves"])
        for change in ({"group": "north"}, {"trades": ("Paint", "Steel")},
                       {"trades": ("Steel",)}, {"began": START}):
            p = self.late()
            for name, value in change.items():
                setattr(p.tasks["e"], name, value)
            self.assertFalse(any({"n", "e"} <= {i for i, _ in m.links}
                                 or [i for i, _ in m.links] == ["e"]
                                 for m in cp.moves(p, ["Paint", "Steel"])),
                             change)

    def test_all_the_trades_go_together(self):
        p, habits = site()
        found = cp.suggest(p, habits, FREE)
        self.assertEqual([{m.kind for m in s.moves} for s in found],
                         [{"swap"}, {"second crew"}])
        self.assertIn("Drywall, Electrical, Painting, Plumbing",
                      found[0].moves[0].text)
        for one in found:
            self.assertEqual({t: sorted(x.ident for x in p.tasks.values()
                                        if x.trades == (t,)) for t in FREE},
                             {t: sorted(x.ident for x in
                                        one.plan.tasks.values()
                                        if x.trades == (t,)) for t in FREE})
            self.assertTrue(one.trial.passed)

    def test_a_trial_gives_both_the_same_luck(self):
        habits = cp.Habits([finished({"A": [.5, 2.0] * 10}),
                            finished({"A": [1.0] * 10})])
        p = plan({"a": (5, "", "A"), "b": (5, "a", "A")})
        sim = cp.Simulator(habits, 100)
        same = sim.trial(p, copy.deepcopy(p))
        self.assertEqual((same.saved, same.wins, same.losses, same.passed,
                          same.projects), (0, 0, 0, False, 2))
        shorter = copy.deepcopy(p)
        shorter.tasks["b"].links = []
        self.assertEqual((sim.trial(p, shorter).wins,
                          sim.trial(shorter, p).losses), (1.0, 1.0))
        # every second run is played with the second project, where nothing
        # was late
        ends = sim.ends(p, 10)
        self.assertEqual(len(set(ends[1::2])), 1)
        self.assertGreater(len(set(ends[::2])), 1)
        self.assertEqual(cp.Simulator(habits, 100).ends(p, 10), ends,
                         "and the same again tomorrow")

    def test_it_has_to_win_often_and_enough(self):
        for saved, wins, passed in ((.5, .8, True), (.4, 1, False),
                                    (9, .79, False)):
            self.assertIs(cp.Trial(1, 1, saved, wins, 0).passed, passed)

    def test_without_finished_work(self):
        with self.assertRaisesRegex(Refusal, "are 11 finished tasks"):
            cp.suggest(self.late(), cp.Habits([finished({"A": [1.0] * 11})]),
                       ["Paint"])


class TestProposals(unittest.TestCase):
    def setUp(self) -> None:
        self.plan, self.habits = site()
        self.source = loads(show.as_xml(self.plan))
        self.made = cp.proposal(self.source.plan, cp.suggest(
            self.source.plan, self.habits, FREE)[0])

    def test_what_is_written_is_what_was_proposed(self):
        data = cp.changed(self.source, json.loads(json.dumps(self.made)))
        new = loads(data).plan
        self.assertEqual(new.target, self.source.plan.target,
                         "the promise stays as it was")
        self.assertEqual(cp.shown(max(Network(new).forward()[1])),
                         self.made["finish_as_planned"][1])
        net = Network(new)
        starts, ends, _ = net.forward()
        for ident, n in net.at.items():
            if new.tasks[ident].began is None:
                self.assertEqual((new.tasks[ident].start, new.tasks[
                    ident].finish), (starts[n], ends[n]), ident)

    def test_a_proposal_is_bound_to_its_plan_and_its_words(self):
        for change in ({"moves": ["Do nothing"]}, {"links": {}},
                       {"sha256": "0" * 64}):
            with self.assertRaisesRegex(Refusal, "not as it was made"):
                cp.changed(self.source, {**self.made, **change})
        self.source.plan.tasks[next(iter(self.source.plan.tasks))].work += 1
        with self.assertRaisesRegex(Refusal, "has changed since"):
            cp.changed(self.source, self.made)

    def test_a_writer_that_does_something_else(self):
        with mock.patch.object(type(self.source), "write", return_value=(
                show.as_xml(self.plan))):
            with self.assertRaisesRegex(PlanError, "nothing was kept"):
                cp.changed(self.source, self.made)


class TestTheSample(unittest.TestCase):
    def test_a_plan_survives_the_file(self):
        for p in (site()[0], show.made_up(3, "a & <b>", date(2026, 9, 7))):
            again = loads(show.as_xml(p)).plan
            net, new = Network(p), Network(again)
            self.assertEqual(max(net.forward()[1]), max(new.forward()[1]))
            self.assertEqual(
                [(t.name, t.work, t.to_do, t.began, t.ended, t.planned,
                  t.trades, t.group, len(t.links))
                 for t in p.tasks.values()],
                [(t.name, t.work, t.to_do, t.began, t.ended, t.planned,
                  t.trades, t.group, len(t.links))
                 for t in again.tasks.values()])
            self.assertEqual((again.name, again.target, again.as_of),
                             (p.name, p.target, p.as_of))

    def test_luck_does_not_depend_on_the_order(self):
        p, habits = site()
        other = cp.suggest(p, habits, FREE)[0].plan
        one, two = (show.played(copy.deepcopy(x), 77) for x in (p, other))
        self.assertEqual({i: t.work for i, t in one.tasks.items()},
                         {i: t.work for i, t in two.tasks.items()})


class TestThePage(unittest.TestCase):
    def test_it_stands_alone_and_says_no_more_than_it_may(self):
        p, habits = site()
        p.name = "<script>alert(1)</script>"
        for task in p.waiting:
            task.name = "a<b>&c"
        found = cp.forecast(p, habits, 100)
        text = show.page(found, p.target or 0, ["x < y"],
                         cp.suggest(p, habits, FREE))
        self.assertNotIn("<script", text)
        self.assertNotIn("a<b>", text)
        for words in ("&lt;script&gt;", "x &lt; y", "What could win time",
                      "Do South wing before East wing", "28 Sep 2026"):
            self.assertIn(words, text)
        self.assertNotIn("http", text)
        self.assertNotIn("src=", text)
        self.assertEqual(text.count("<svg"), text.count("</svg>"))


class TestTheCommand(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.run_("sample", str(self.folder))
        self.plan = str(self.folder / "plan.xml")
        self.old = [w for n in (1, 2) for w in (
            "--history", str(self.folder / f"finished-{n}.xml"))]

    def run_(self, *words: str, answer: str = "", code: int = 0) -> str:
        """What it says, on one line: where a line ends depends on how long
        the names of this computer's folders are."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            got = cp.main(list(words), lambda q: answer)
        self.assertEqual(got, code, out.getvalue())
        return " ".join(out.getvalue().split())

    def test_from_a_plan_to_a_new_one(self):
        html = self.folder / "r.html"
        said = self.run_("forecast", self.plan, *self.old, "--html",
                         str(html), "--runs", "200")
        for words in ("Riverside School, as of 1 Oct 2026",
                      "the chance to finish by", "8 chances in 10",
                      "Learned from"):
            self.assertIn(words, said)
        self.assertIn("Riverside School", html.read_text("utf-8"))
        told = json.loads(self.run_("forecast", self.plan, "--json", "--by",
                                    "2030-01-01", "--runs", "50"))
        self.assertEqual((told["target"], told["chance_to_meet_target"]),
                         ("1 Jan 2030", 1.0))
        said = self.run_("forecast", self.plan, "--site", str(
            self.folder / "site.yaml"), "--runs", "50")
        self.assertIn("waits for the steel on 30 Oct 2026", said)
        self.assertIn("22 tasks, 21 to go", self.run_("check", self.plan))

        asked = self.run_("suggest", self.plan, *self.old, code=1)
        self.assertIn('--any-order "Electrical"', asked)
        made = self.folder / "p.json"
        words = [w for t in FREE for w in ("--any-order", t)]
        said = self.run_("suggest", self.plan, *self.old, *words, "--save",
                         str(made))
        self.assertIn("The plan has not been changed", said)
        before = Path(self.plan).read_bytes()
        new = self.folder / "new.xml"
        self.assertIn("Nothing was written", self.run_(
            "apply", self.plan, str(made), "--out", str(new), answer="no",
            code=1))
        self.assertFalse(new.exists())
        self.run_("apply", self.plan, str(made), "--out", str(new),
                  answer="Yes")
        self.assertEqual(Path(self.plan).read_bytes(), before)
        self.assertNotEqual(as_json(loads(new.read_bytes()).plan),
                            as_json(loads(before).plan))
        self.assertIn("is there already", self.run_(
            "apply", self.plan, str(made), "--out", str(new), answer="yes",
            code=2))
        self.assertIn("has changed since", self.run_(
            "apply", str(new), str(made), "--out", str(new) + "2",
            answer="yes", code=1))
        second = self.folder / "p2.json"
        self.run_("suggest", self.plan, *self.old, *words, "--take", "2",
                  "--save", str(second))
        self.assertIn("second crew", second.read_text("utf-8"))

    def test_what_goes_wrong_is_said(self):
        for words, code, says in (
                (("check", "none.xml"), 2, "cannot be read"),
                (("forecast", self.plan, "--by", "soon"), 2, "not a date"),
                (("suggest", self.plan, "--any-order", "Drywall"), 1,
                 "Give earlier projects with --history"),
                (("suggest", self.plan, *self.old, "--any-order", "Drywall",
                  "--any-order", "Painting", "--any-order", "Plumbing",
                  "--any-order", "Electrical", "--take", "7", "--save", str(
                      self.folder / "x")), 2, "has to be from 1 to 2"),
                (("apply", self.plan, str(self.folder / "site.yaml"),
                  "--out", "x.xml"), 2, "is not a proposal")):
            with self.subTest(words[0]):
                self.assertIn(says, self.run_(*words, code=code))

    def test_only_a_person_can_say_yes(self):
        with mock.patch("sys.stdin", io.StringIO("yes\n")):
            with self.assertRaisesRegex(Refusal, "a person has to approve"):
                cp.ask_person("? ")

    def test_an_app_can_ask_and_change_nothing(self):
        import os
        import sys
        root = str(Path(cp.__file__).resolve().parents[2])
        client = McpClient([sys.executable, "-m", "atlas.systems.critpath",
                            "serve", self.plan, *self.old],
                           env={"PYTHONPATH": root, **{
                               k: v for k, v in os.environ.items()
                               if k in ("SYSTEMROOT", "PATH")}},
                           cwd=self.folder, timeout=60)
        self.addCleanup(client.close)
        before = sorted(p.name for p in self.folder.iterdir())
        self.assertEqual(set(client.tools),
                         {"finish_forecast", "plan_problems",
                          "ways_to_win_time"})
        self.assertIn("eight_in_ten", client.call("finish_forecast", {
            "by": "2027-01-01"}).text)
        self.assertIn("South wing", client.call("ways_to_win_time", {
            "any_order": list(FREE)}).text)
        self.assertTrue(client.call("finish_forecast", {"by": "x"}).is_error)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()),
                         before)


if __name__ == "__main__":
    unittest.main()
