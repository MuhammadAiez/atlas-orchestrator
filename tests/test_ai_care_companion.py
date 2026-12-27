"""The companion: a day in a made-up home, and its edges."""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from atlas.errors import Refusal
from atlas.model import Step
from atlas.systems import ai_care_companion as ac
from atlas.systems.care_voice import spoken
from atlas.systems.wellcheck_rhythm import DAY, HOUR, MINUTE, Sign


class TestTheRun(unittest.TestCase):
    def test_every_outcome_holds_for_another_home_too(self):
        with tempfile.TemporaryDirectory() as folder:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = ac.main(["--workspace", folder, "--seed", "9"])
            self.assertEqual(code, 0, out.getvalue()[-3000:])
            self.assertIn("all 19 blueprint outcomes held", out.getvalue())


class TestTheCompanion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.world = ac._World(Path(folder.name), 34)
        cls.addClassCleanup(cls.world.close)

    def setUp(self):
        self.phones = ac.Phones()
        self.name = f"home-{self.id().rpartition('.')[2]}"
        self.hub = self.world.new(self.name, self.phones)
        self.hub.now = self.world.start
        for consent in ("watch", "voice", "radar"):
            self.hub.agree(ac.ADA, consent)

    def says(self, *words: str) -> None:
        self.hub.answers = [bytearray(spoken(w, 100 + n))
                            for n, w in enumerate(words)]

    def quiet(self) -> str:
        """Twelve hours without a sign, which is too long in a new home."""
        self.hub.watch.sign(Sign(self.hub.now, "kitchen"))
        self.hub.now += 12 * HOUR + MINUTE
        return self.hub.round()

    def test_who_does_not_want_to_be_heard_is_still_looked_after(self):
        self.hub.take_back(ac.ADA, "voice")
        self.says("yes")
        self.assertEqual(self.quiet(), "no answer yet")
        self.assertEqual(len(self.hub.answers), 1, "nobody listened")
        self.hub.now += 11 * MINUTE
        self.assertEqual(self.hub.round(), "calling")
        self.assertEqual(len(self.phones.to("Mina")), 1)

    def test_help_is_called_at_once(self):
        self.says("help")
        self.assertEqual(self.quiet(), "asked for help")
        self.assertEqual(len(self.phones.to("Mina")), 1)

    def test_a_no_is_not_a_yes(self):
        self.says("no")
        self.assertEqual(self.quiet(), "asked for help")

    def test_a_yes_ends_it(self):
        self.says("yes")
        self.assertEqual(self.quiet(), "is well")
        self.assertEqual(self.phones.to("Mina"), [])

    def test_no_watch_no_call(self):
        self.hub.watch.sign(Sign(self.hub.now, "kitchen"))
        self.hub.take_back(ac.ADA, "watch")
        self.hub.now += 2 * DAY
        self.assertEqual(self.hub.round(), "as usual")
        self.assertEqual((self.phones.got, self.hub.watch.signs), ([], []))

    def test_the_cloud_hears_later_of_what_was_taken_back(self):
        self.hub.cloud.up = False
        self.hub.take_back(ac.ADA, "radar")
        self.assertIn("radar", self.hub.cloud.consent.given)
        self.assertFalse(self.hub.meet_cloud())
        self.hub.cloud.up = True
        self.assertTrue(self.hub.meet_cloud())
        self.assertNotIn("radar", self.hub.cloud.consent.given)
        self.assertNotIn("radar", self.hub.cache.given)

    def test_a_yes_is_for_one_order(self):
        order = Step("medication_agent", "refill",
                     {"medicine": "Examplol", "boxes": 2})
        with self.assertRaises(Exception):
            self.hub.run(order)
        self.hub.approve("Sam", "Examplol", 2)
        self.hub.run(order)
        with self.assertRaises(Exception):
            self.hub.run(order)
        self.assertEqual(len(self.hub.cloud.orders), 1)

    def test_the_sound_goes_even_if_it_was_not_allowed(self):
        self.hub.take_back(ac.ADA, "voice")
        sound = bytearray(spoken("yes", 1))
        with self.assertRaises(Refusal):
            self.hub.listener.heard(sound, self.hub.now)
        self.assertFalse(any(sound))

    def test_a_summary_has_three_lines_whatever_happened(self):
        self.hub.agree(ac.ADA, "summary:Sam")
        made = self.hub.summarise("Sam")
        lines = self.hub.dashboard("Sam", made["name"])
        self.assertEqual(lines, ["Nothing has moved yet today.",
                                 "Medicine: 0 of 2 confirmed.",
                                 "No call was needed."])
        self.quiet()
        lines = self.hub.dashboard("Sam", self.hub.summarise("Sam")["name"])
        self.assertEqual(lines[2], "The family was called 1 time.")


if __name__ == "__main__":
    unittest.main()
