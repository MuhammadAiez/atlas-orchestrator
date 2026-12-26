"""The office: a day's round, people's decisions, and what is kept."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from atlas.errors import AtlasError, Refusal
from atlas.model import Step
from atlas.runtime import Atlas
from atlas.seal import Safe, SealBroken
from atlas.systems import agentgate_audit as audit
from atlas.systems import project_nexus as nx
from atlas.systems.critpath_plan import DAY, day_of
from atlas.systems.critpath_show import as_xml, made_up, played
from atlas.systems.nexus_desk import Person

TODAY = date(2026, 9, 28)


class TestTheRun(unittest.TestCase):
    def test_every_outcome_holds_for_other_buildings_too(self):
        for seed in ("802", "9"):
            with tempfile.TemporaryDirectory() as folder, self.subTest(seed):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = nx.main(["--workspace", folder, "--seed", seed])
                self.assertEqual(code, 0, out.getvalue()[-3000:])
                self.assertIn("all 21 blueprint outcomes held",
                              out.getvalue())


class OfficeCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.safe = Safe(Safe.new_key())
        self.plan = played(made_up(4, "School", date(2026, 9, 7), late=2), 4,
                           day_of(TODAY) * DAY + 480)
        self.old = [as_xml(played(made_up(n, "o", date(2024, 3, 4), 6), n))
                    for n in (60, 61)]
        self.office = nx.Office(self.folder / "o", self.safe, TODAY, nx.FREE,
                                50)
        self.office.begin(as_xml(self.plan), self.old)
        self.open(self.office)

    def open(self, office: nx.Office) -> None:
        folder = self.folder / f"atlas-{len(list(self.folder.iterdir()))}"
        folder.mkdir()
        atlas = Atlas(workspace=folder, policy=nx.policy_for(folder),
                      echo=False, approver=office.approved)
        self.addCleanup(atlas.close)
        nx.build(atlas, office)

    def master(self) -> bytes:
        return self.office.archive.read("master")


class TestDecisions(OfficeCase):
    def test_what_a_manager_may_answer(self):
        made = self.office.round()
        way = made["ways"][0]["sha256"]
        before = self.master()
        for who, sha256, answer, words in (
                (nx.PE, way, "approve", "may not decide"),
                (nx.BOSS, way, "keep", "may not decide"),
                (nx.PM, "0" * 64, "approve", "not what is proposed"),
                (nx.PM, "", "approve", "not what is proposed"),
                (nx.PM, way, "yes", "the answer is"),
                (nx.PM, way, "override", "the answer is")):
            with self.assertRaisesRegex(Refusal, words):
                self.office.decide(who, sha256, answer)
        self.assertEqual(self.master(), before)
        self.assertEqual(self.office.round(), made, "none of it counted")
        self.office.decide(nx.PM, way, "approve")
        self.assertNotEqual(self.master(), before)
        with self.assertRaisesRegex(Refusal, "decided on"):
            self.office.decide(nx.PM, way, "keep")

    def test_the_gate_opens_once_and_for_one_way(self):
        made = self.office.round()
        one, two = (w["sha256"] for w in made["ways"])

        def update(sha256: str) -> None:
            self.office._run(Step("action_agent", "update",
                                  {"sha256": sha256}))
        for sha256 in (one, two):
            with self.assertRaisesRegex(AtlasError, "approv"):
                update(sha256)
        self.office.decide(nx.PM, one, "approve")
        after = self.master()
        for sha256 in (one, two):
            with self.assertRaisesRegex(AtlasError, "approv"):
                update(sha256)
        self.assertEqual(self.master(), after)

    def test_the_gate_asks_what_was_said_yes_to(self):
        made = self.office.round()
        one, two = (w["sha256"] for w in made["ways"])
        name = f"proposal-{TODAY}"
        for answer, done, opens in (("approve", False, [one]),
                                    ("override", False, [one]),
                                    ("approve", True, []), ("keep", False,
                                                            []),
                                    ("", False, [])):
            self.office.archive.keep(name, json.dumps({
                **made, "answer": answer, "way": one, "done": done}).encode())
            self.assertEqual([s for s in (one, two, None, "")
                              if self.office.approved("update", None, {
                                  "sha256": s})], opens, answer)

    def test_a_yes_to_a_plan_that_changed_is_not_taken_down(self):
        way = self.office.round()["ways"][0]["sha256"]
        moved = made_up(4, "School", date(2026, 9, 7), late=2)
        self.office.archive.keep("master", as_xml(moved))
        with self.assertRaisesRegex(Refusal, "has changed since"):
            self.office.decide(nx.PM, way, "approve")
        self.assertEqual(self.office._proposal()["answer"], "")
        self.assertFalse(any(e["agent"] == "PM" for e in audit.read(
            self.office.log.path)))

    def test_keeping_the_plan_opens_nothing(self):
        way = self.office.round()["ways"][0]["sha256"]
        before = self.master()
        self.office.decide(nx.PM, way, "keep")
        self.assertFalse(self.office.approved("update", None,
                                              {"sha256": way}))
        self.assertEqual(self.master(), before)
        self.assertIn("kept as it is", self.office.today(nx.PM)["words"])
        self.assertEqual(self.office.today(nx.PM)["sha256"], "")

    def test_a_decision_is_written_down_before_it_is_carried_out(self):
        way = self.office.round()["ways"][0]["sha256"]
        before = self.master()
        with mock.patch.object(self.office.log, "add",
                               side_effect=OSError("the disk is full")):
            with self.assertRaises(OSError):
                self.office.decide(nx.PM, way, "approve")
        self.assertEqual(self.master(), before)
        self.assertEqual(self.office._proposal()["answer"], "")

    def test_a_plan_that_is_on_time_is_left_alone(self):
        habits_of = nx.critpath.Forecast.chance
        with mock.patch.object(nx.critpath.Forecast, "chance",
                               lambda self, when: 0.8):
            made = self.office.round()
        self.assertIsNot(habits_of, None)
        self.assertEqual(made["ways"], [])
        self.assertIn("is enough", made["words"])
        self.assertEqual(self.office.today(nx.BOSS)["changes"], [])


class TestRounds(OfficeCase):
    def test_a_round_a_day(self):
        self.assertIn("still to come", self.office.today(nx.PM)["words"])
        first = self.office.round()
        with mock.patch.object(nx.critpath, "forecast",
                               side_effect=AssertionError("again")):
            self.assertEqual(self.office.round(), first)
        self.office.today_is += timedelta(1)
        self.assertEqual(self.office.round()["day"], "2026-09-29")

    def test_after_a_restart(self):
        first = self.office.round()
        other = nx.Office(self.folder / "o", self.safe, TODAY, nx.FREE, 50)
        self.open(other)
        self.assertEqual(other.round(), first)
        other.decide(nx.PM, first["ways"][0]["sha256"], "approve")
        self.assertIn("approved", self.office.today(nx.PM)["words"])
        with self.assertRaisesRegex(Refusal, "a master schedule already"):
            other.begin(b"", [])

    def test_a_report_that_makes_no_sense_is_not_kept(self):
        for site, words in (
                ({"progress": [{"task": "No such", "left": 1}]}, "no task"),
                ({"date": "2020-01-01"}, "older")):
            with self.assertRaisesRegex(AtlasError, words):
                self.office.report(nx.BOSS, site)
        self.assertEqual(self.office.archive.read("reports"), b"[]")
        with self.assertRaisesRegex(Refusal, "may not report"):
            self.office.report(Person("x", "X", "Guest"), {})

    def test_trying_out_keeps_nothing(self):
        with self.assertRaisesRegex(Refusal, "no round yet"):
            self.office.try_out(nx.PE, nx.FREE)
        self.office.round()
        before = {p.name: p.read_bytes()
                  for p in self.office.archive.folder.iterdir()}
        self.assertTrue(self.office.try_out(nx.PE, nx.FREE))
        self.assertEqual(before, {
            p.name: p.read_bytes()
            for p in self.office.archive.folder.iterdir()})


class TestTheLog(OfficeCase):
    def test_who_what_and_on_what_grounds(self):
        self.office.round()
        entries = audit.read(self.office.log.path)
        self.assertEqual([e["agent"] for e in entries], [
            "supervisor", "ingestion agent", "observation agent",
            "risk agent", "action agent"])
        said = self.office.explained(entries[3])
        self.assertIn("chance_to_meet_target", said)
        text = self.office.log.path.read_text("utf-8")
        self.assertNotIn("School", text)
        with self.assertRaises(SealBroken):
            other = nx.Office(self.folder / "x", Safe(Safe.new_key()), TODAY)
            other.explained(entries[3])

    def test_a_file_is_whole_or_as_it_was(self):
        archive = self.office.archive
        archive.keep("a", b"one")
        with mock.patch.object(nx.os, "replace", side_effect=OSError):
            with self.assertRaises(OSError):
                archive.keep("a", b"two")
        self.assertEqual(archive.read("a"), b"one")
        self.assertNotIn(b"one", json.dumps([
            p.name for p in archive.folder.iterdir()]).encode())


if __name__ == "__main__":
    unittest.main()
