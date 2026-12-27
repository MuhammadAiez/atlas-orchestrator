"""The watch: a day at a time, without waiting for it."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from atlas.errors import AtlasError, Refusal
from atlas.systems import agentgate_audit as audit
from atlas.systems.wellcheck_rhythm import (ANSWER, DAY, HOUR, MINUTE,
                                            REMEMBERED, TRIED, Clock, Sign)
from atlas.systems.wellcheck_show import made_up, story
from atlas.systems.wellcheck_watch import (AGAIN, BLIND, GONE, PERSON,
                                           Household, Watch, long)

UTC = Clock(timezone.utc)
START = UTC.at(datetime(2026, 11, 20), 0)
SENSORS = {"k": "Kitchen", "h": "Hall", "d": "Front door"}


class Home(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "watch"
        self.told: list = []
        self.off: set = set()
        self.now = START
        self.watch = self.new()
        self.watch.agree(START, "Ada", ["watch"])

    def new(self, **more) -> Watch:
        def tell(who, title, text, buttons):
            if who in self.off:
                raise AtlasError(f"{who} is off")
            self.told.append((who, title, text, list(buttons)))
        return Watch(self.folder, Household(
            "Ada", dict(SENSORS), {"Mina": "m", "Sam": "s"}, ["d"], ["f"],
            **more), tell, UTC)

    def sign(self, minutes: float, place: str = "k") -> None:
        self.watch.sign(Sign(START + minutes * MINUTE, place, place == "d"))

    def until(self, minutes: float, step: float = 1) -> None:
        """Let the time go by."""
        while self.now < START + minutes * MINUTE:
            self.now += step * MINUTE
            self.watch.tick(self.now)

    def who(self) -> list[str]:
        return [who for who, *_ in self.told]

    def notes(self) -> list[str]:
        return [e["what"] for e in audit.read(self.folder / "log.jsonl")]


class TestCalls(Home):
    """Until the home is known, twelve hours are too long."""

    def quiet(self) -> None:
        self.sign(0)
        self.until(12 * 60)
        self.assertEqual(self.told, [])
        self.until(12 * 60 + 1)

    def test_the_person_first_and_then_one_after_the_other(self):
        self.quiet()
        self.assertEqual(self.who(), [PERSON])
        self.until(12 * 60 + 10)
        self.assertEqual(self.who(), [PERSON])
        self.until(12 * 60 + 11)
        self.assertEqual(self.who(), [PERSON, "Mina"])
        self.until(12 * 60 + 41)
        self.assertEqual(self.who(), [PERSON, "Mina", "Sam", "Mina", "Sam"])
        title, text = self.told[1][1:3]
        self.assertEqual(title, "Ada: nothing has moved for 12h11")
        self.assertIn("The last movement was at 00:00.", text)
        self.assertIn("asked at 12:01 and nothing moved", text)

    def test_moving_is_answer_enough(self):
        self.quiet()
        self.sign(12 * 60 + 5)
        self.until(13 * 60)
        self.assertEqual(self.who(), [PERSON])
        self.assertIn("moved again", self.notes())

    def test_whoever_cannot_be_reached_is_passed_over_at_once(self):
        self.off = {PERSON, "Mina"}
        self.quiet()
        self.until(12 * 60 + 11)
        self.assertEqual(self.who(), ["Sam"])
        self.assertEqual(self.notes().count("did not arrive"), 2)
        self.off = {PERSON, "Mina", "Sam"}
        self.until(12 * 60 + 60)
        self.off = set()
        self.until(12 * 60 + 71)
        self.assertGreater(len(self.told), 1)

    def test_a_named_person_ends_the_calls_and_the_others_hear_of_it(self):
        self.quiet()
        self.until(12 * 60 + 21)
        self.assertEqual(self.who()[-1], "Sam")
        seen, well = (b for b, _ in self.told[-1][3])
        self.assertFalse(self.watch.answer(self.now, seen + "0"))
        self.assertFalse(self.watch.answer(self.now, "SEEN_0_1"))
        self.assertTrue(self.watch.answer(self.now, seen))
        self.assertEqual([t[:2] for t in self.told[-2:]], [
            ("Mina", "Ada: Sam is looking after it"),
            ("Sam", "Ada: Sam is looking after it")])
        count = len(self.told)
        self.until(12 * 60 + 20 + AGAIN / 60)
        self.assertEqual(len(self.told), count)
        # and if still nothing moves, they are asked again
        self.until(12 * 60 + 21 + AGAIN / 60)
        self.assertEqual(len(self.told), count + 1)
        self.assertTrue(self.watch.answer(self.now, well))
        self.assertIsNone(self.watch.alarm)
        self.assertFalse(self.watch.answer(self.now, seen), "it is over")

    def test_the_person_can_say_so_by_their_phone(self):
        self.quiet()
        [(button, words)] = self.told[0][3]
        self.assertEqual(words, "I am well")
        self.assertTrue(self.watch.answer(self.now, button))
        self.assertIsNone(self.watch.alarm)

    def test_once_called_it_takes_more_than_one_sign(self):
        """Motion sensors see things in empty homes too."""
        self.quiet()
        self.until(12 * 60 + 11)
        self.sign(12 * 60 + 12)
        self.sign(12 * 60 + 13)
        self.assertIsNotNone(self.watch.alarm)
        self.sign(12 * 60 + 14, "h")
        self.assertIsNone(self.watch.alarm)
        self.assertEqual(self.told[-1][:3], (
            "Mina", "Ada: movement again",
            "Hall, at 12:14. The call of 12:01 is over."))
        self.assertNotIn("Sam", self.who(), "who was not called is left be")

    def test_who_is_out_is_missed_later(self):
        self.sign(0)
        self.sign(5, "d")
        self.until(5 + 24 * 60, 5)
        self.assertEqual(self.told, [])
        self.until(5 + 24 * 60 + 15, 5)
        self.assertEqual(self.told[-1][1], "Ada is not back")

    def test_a_fall_waits_for_nobody(self):
        self.sign(0)
        self.watch.fell(START + 60, "f")
        self.assertEqual(self.told[-1][:2], ("Mina", "Ada may have fallen"))
        self.watch.fell(START + 70, "f")
        self.assertEqual(self.who().count("Mina"), 1)
        self.sign(3)
        self.sign(4, "h")
        self.assertIsNotNone(self.watch.alarm, "movement does not end it")
        self.now = START + 60
        self.until(12)
        self.assertEqual(self.who()[-1], "Sam")
        self.watch.answer(self.now, self.told[-1][3][1][0])
        self.assertIsNone(self.watch.alarm)

    def test_a_restart_in_the_middle_goes_on(self):
        self.quiet()
        self.until(12 * 60 + 11)
        before = self.watch.alarm
        self.watch = self.new()
        self.assertEqual(self.watch.alarm, before)
        self.until(12 * 60 + 21)
        self.assertEqual(self.who(), [PERSON, "Mina", "Sam"])


class TestWhatItLearns(Home):
    def test_a_home_that_is_known(self):
        signs = made_up(3, date(2026, 9, 11), 71, UTC)
        self.watch.withdraw(START, "Ada")
        self.watch.agree(signs[0].at, "Ada", ["watch"])
        for sign in signs:
            if sign.at < START + 9 * HOUR:
                self.watch.sign(Sign(sign.at, "d" if sign.door else "k",
                                     sign.door))
        self.now = self.watch.signs[-1].at
        self.until(24 * 60)
        self.assertIsNotNone(self.watch.rhythm)
        self.assertEqual(self.who()[:3], [PERSON, "Mina", "Sam"])
        alarm = self.watch.alarm
        self.assertLess(alarm.asked - alarm.since, 3 * HOUR)
        self.assertRegex(self.told[1][2], r"was never more than (\dh\d\d|\d+ "
                                          r"minutes) in the last weeks")

    def test_the_past_is_taken_in_at_once_and_only_once(self):
        signs = [Sign(START + n * MINUTE, "k") for n in range(120)]
        self.sign(5)
        self.watch.past(reversed(signs))
        self.assertEqual(self.watch.signs, signs[5:])
        self.assertEqual(self.new().signs, signs[5:])
        self.watch.past(signs)
        self.assertEqual(len(self.watch.signs), 115)
        self.watch.withdraw(START, "Ada")
        self.watch.past([Sign(START + DAY, "k")])
        self.assertEqual(len(self.watch.signs), 115)

    def test_the_past_can_end_a_call(self):
        self.sign(0)
        self.until(12 * 60 + 11)
        self.watch.past(Sign(self.now + n, place)
                        for n, place in ((1, "k"), (30, "h")))
        self.assertIsNone(self.watch.alarm)

    def test_what_is_old_is_deleted(self):
        keep = REMEMBERED + TRIED
        self.watch.withdraw(START, "Ada")
        self.watch.agree(START - 200 * DAY, "Ada", ["watch"])
        for day in range(200, 0, -1):
            self.watch.sign(Sign(START - day * DAY + 9 * HOUR, "k"))
        self.watch.tick(START)
        rows = (self.folder / "signs.jsonl").read_text().splitlines()
        self.assertEqual(len(rows), keep)
        self.assertGreaterEqual(json.loads(rows[0])[0], START - keep * DAY)

    def test_what_it_remembers_and_who_can_read_it(self):
        self.sign(1)
        self.sign(2, "d")
        again = self.new()
        self.assertEqual(again.signs, self.watch.signs)
        self.assertEqual(len(again.signs), 2)
        with open(self.folder / "signs.jsonl", "a") as handle:
            handle.write("[17632")          # the power went
        self.assertEqual(len(self.new().signs), 2)
        if os.name == "posix":
            for path in self.folder.iterdir():
                if path.suffix != ".lock":
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode),
                                     0o600, path.name)


class TestSight(Home):
    def test_a_line_that_is_down_is_said_and_is_no_quiet(self):
        self.sign(0)
        self.watch.connection(START + 60, False)
        self.until(BLIND / 60)
        self.assertEqual(self.told, [])
        self.until(BLIND / 60 + 1)
        self.assertEqual(self.who(), ["Mina", "Sam"])
        self.assertEqual(self.told[0][1], "Ada: nothing can be seen")
        self.assertIn("Not heard from: Home Assistant", self.told[0][2])
        self.until(20 * 60, 5)
        self.assertEqual(len(self.told), 2, "once, and no call for quiet")
        self.watch.connection(self.now, True)
        self.watch.tick(self.now)
        self.assertIn("Heard from again: Home Assistant. The watch goes on.",
                      self.told[2][2])
        self.assertEqual(self.watch.unseen, [(START + 60, self.now)])

    def test_a_dead_battery(self):
        self.until(1)
        self.sign(1)
        self.watch.sensor(self.now, "k", False)
        self.watch.sensor(self.now, "lamp", False)
        self.until(GONE / 60)
        self.assertEqual(self.told, [])
        self.until(GONE / 60 + 2)
        self.assertEqual(self.told[0][1:3], (
            "Ada: the sensors", "Not heard from: Kitchen. The watch goes on "
                                "with the others."))
        for entity in SENSORS:
            self.watch.sensor(self.now, entity, False)
        self.until(GONE / 60 + 2 + BLIND / 60)
        self.assertEqual(self.told[-1][1], "Ada: nothing can be seen")

    def test_it_is_said_again_until_somebody_hears_it(self):
        self.off = {"Mina", "Sam"}
        self.watch.connection(START, False)
        self.until(30)
        self.off = set()
        self.until(31)
        self.assertEqual(self.who(), ["Mina", "Sam"])


class TestConsent(Home):
    def test_without_it_nothing_is_kept_and_nobody_is_called(self):
        self.watch.withdraw(START, "Ada")
        self.sign(0)
        self.watch.fell(START + 60, "f")
        self.until(20 * 60, 5)
        self.assertEqual((self.told, self.watch.signs), ([], []))
        self.assertFalse((self.folder / "signs.jsonl").exists())
        with self.assertRaisesRegex(Refusal, "nobody can agree to film"):
            self.watch.agree(START, "Ada", ["film"])

    def test_it_ends_a_call_too(self):
        self.sign(0)
        self.until(12 * 60 + 11)
        self.watch.withdraw(self.now, "Ada")
        count = len(self.told)
        self.until(14 * 60)
        self.assertEqual(len(self.told), count)
        self.assertIsNone(self.new().alarm)

    def test_a_pause_has_an_end_and_is_told(self):
        self.sign(0)
        for seconds in (0, -5, 15 * DAY):
            with self.assertRaisesRegex(Refusal, "a pause has an end"):
                self.watch.pause(START, "Ada", seconds)
        self.now = START + HOUR
        self.watch.pause(self.now, "Ada", 20 * HOUR)
        self.assertEqual(self.who(), ["Mina", "Sam"])
        self.assertIn("until 21:00", self.told[0][2])
        self.sign(5 * 60)
        self.until(21 * 60)
        self.assertEqual((len(self.told), len(self.watch.signs)), (2, 1))
        # what was not watched does not count as quiet
        self.until(32 * 60 + 59)
        self.assertEqual(len(self.told), 2)
        self.until(33 * 60 + 1)
        self.assertEqual(self.who()[-1], PERSON)

    def test_an_end_before_the_end(self):
        self.watch.pause(START, "Ada", 20 * HOUR)
        self.watch.resume(START + HOUR, "Ada")
        self.assertTrue(self.watch.watching)
        self.assertEqual(self.watch.unseen, [(START, START + HOUR)])

    def test_to_forget(self):
        self.sign(0)
        self.watch.withdraw(START, "Ada")
        self.watch.forget()
        self.assertEqual({p.name for p in self.folder.iterdir()},
                         {"log.jsonl", "log.jsonl.lock", "state.json"})
        self.assertNotIn("Kitchen", (self.folder / "state.json").read_text())

    def test_one_word_a_day_if_it_was_agreed_to(self):
        self.watch = self.new(daily="09:30")
        self.sign(8 * 60)
        self.until(10 * 60)
        self.assertEqual(self.told, [])
        self.watch.agree(self.now, "Ada", ["daily"])
        self.until(11 * 60)
        self.assertEqual(self.who(), ["Mina", "Sam"])
        self.assertEqual(self.told[0][1], "Ada: as usual")
        self.sign(19 * 60)
        self.until(24 * 60)
        self.sign(24 * 60)
        self.until(24 * 60 + 9 * 60 + 29)
        self.assertEqual(len(self.told), 2)
        self.until(24 * 60 + 9 * 60 + 30)
        self.assertEqual(self.who(), ["Mina", "Sam", "Mina", "Sam"])

    def test_a_home_that_nobody_could_look_after(self):
        with self.assertRaisesRegex(AtlasError, "somebody has to be called"):
            Household("Ada", dict(SENSORS), {})
        with self.assertRaisesRegex(AtlasError, "no sensor"):
            Household("Ada", {}, {"Mina": "m"})
        with self.assertRaisesRegex(AtlasError, "x: a door out has"):
            Household("Ada", dict(SENSORS), {"Mina": "m"}, ["x"])


class TestWords(Home):
    def test_long(self):
        self.assertEqual([long(s) for s in (0, 60, 59.6 * 60, 7500, 86400)],
                         ["0 minutes", "1 minute", "1h00", "2h05", "24h00"])

    def test_a_time_of_another_day_says_so(self):
        self.watch.now = START + HOUR
        self.assertEqual([self.watch._at(START + d * DAY + 60 * 90)
                          for d in (0, -1, -2)],
                         ["01:30", "01:30 yesterday", "01:30 on 18 November"])

    def test_the_story_in_the_guide(self):
        found = story(self.folder.parent / "story")
        self.assertEqual([who for _, who, *_ in found],
                         ["Ada", "Mina", "Sam", "Mina", "Sam", "Mina", "Sam"])
        times = [timedelta(hours=int(t[:2]), minutes=int(t[3:]))
                 for t, *_ in found]
        self.assertEqual(times[1] - times[0], timedelta(seconds=ANSWER))
        self.assertEqual(times, sorted(times))


if __name__ == "__main__":
    unittest.main()
