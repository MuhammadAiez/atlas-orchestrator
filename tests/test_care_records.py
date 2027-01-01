"""Consent, what is kept under it, and what the radar hears."""

from __future__ import annotations

import json
import math
import random
import tempfile
import unittest
from pathlib import Path

from atlas.errors import AtlasError, Refusal
from atlas.seal import Safe, SealBroken
from atlas.systems import agentgate_audit as audit
from atlas.systems import care_radar as radar
from atlas.systems.care_records import (KEEP, TRUSTED, Cloud, ConsentCache,
                                        Medicines, NoCloud, Outbox, Records,
                                        SealedBook)
from atlas.systems.wellcheck_rhythm import DAY, HOUR, Sign

NOW = 1_800_000_000.0


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.safe = Safe(Safe.new_key())
        self.cache = ConsentCache(self.folder / "consents", self.safe)
        self.records = Records(self.folder / "r", self.safe, self.cache)
        self.now = NOW
        self.cloud = Cloud(self.folder / "cloud", "Ada", lambda: self.now)


class TestConsent(Folder):
    def test_only_who_lives_there_and_one_thing_at_a_time(self):
        give = self.cloud.consent.give
        for who, what, why in (("Mina", "voice", "cannot agree for Ada"),
                               ("Ada", "all", "nothing that can be"),
                               ("Ada", "summary", "nothing that can be"),
                               ("Ada", "voice:Mina", "nothing that can be"),
                               ("Ada", "clip:", "nothing that can be")):
            with self.assertRaisesRegex(Refusal, why):
                give(who, what, NOW)
        give("Ada", "summary:Mina", NOW)
        self.assertEqual(self.cloud.consents(), ["summary:Mina"])
        with self.assertRaisesRegex(Refusal, "cannot take back"):
            self.cloud.consent.take_back("Mina", "summary:Mina")
        self.cloud.consent.take_back("Ada", "summary:Mina")
        self.assertEqual(self.cloud.consents(), [])

    def test_the_cache_lasts_three_days_and_the_watch_longer(self):
        self.cache.fresh(["watch", "voice"], NOW)
        self.cache.need("voice", NOW + TRUSTED)
        with self.assertRaisesRegex(Refusal, "three days"):
            self.cache.need("voice", NOW + TRUSTED + 1)
        self.cache.need("watch", NOW + 30 * DAY)
        with self.assertRaisesRegex(Refusal, "nobody agreed to radar"):
            self.cache.need("radar", NOW)
        again = ConsentCache(self.folder / "consents", self.safe)
        self.assertEqual((again.given, again.at), (["voice", "watch"], NOW))
        self.cache.drop("voice")
        again = ConsentCache(self.folder / "consents", self.safe)
        self.assertEqual((again.given, again.at), (["watch"], NOW))

    def test_a_cache_that_was_written_to_grants_nothing(self):
        self.cache.fresh(["watch"], NOW)
        path = self.folder / "consents"
        sealed = path.read_bytes()
        # Each byte is really another one: to write an "x" at the end changed
        # nothing where there was one, as there is once in 256 times.
        changed = [sealed[:n] + bytes([sealed[n] ^ 1]) + sealed[n + 1:]
                   for n in range(len(sealed))]
        for data in (*changed, sealed[:-1], b'{"given":["voice"]}', b"",
                     Safe(Safe.new_key()).seal(b"{}", "consents")):
            path.write_bytes(data)
            self.assertEqual(ConsentCache(path, self.safe).given, [])
        path.write_bytes(sealed)
        self.assertEqual(ConsentCache(path, self.safe).given, ["watch"])


class TestRecords(Folder):
    def setUp(self):
        super().setUp()
        self.cache.fresh(["radar", "clip:one", "clip:two"], NOW)

    def test_kept_and_read_and_nothing_without_consent(self):
        path = self.records.keep("clip:one", "clip", b"the sound", NOW)
        self.assertNotIn(b"sound", path.read_bytes())
        self.assertNotIn("one", str(path.relative_to(self.folder)))
        self.assertEqual(self.records.read("clip:one", "clip", NOW),
                         [(NOW, b"the sound")])
        self.assertEqual(self.records.read("clip:two", "clip", NOW), [])
        for attempt in (
                lambda: self.records.keep("clip:x", "clip", b"", NOW),
                lambda: self.records.read("clip:x", "clip", NOW)):
            with self.assertRaisesRegex(Refusal, "nobody agreed"):
                attempt()

    def test_one_consent_opens_nothing_of_another(self):
        one = self.records.keep("clip:one", "clip", b"1", NOW)
        two = self.records.keep("clip:two", "clip", b"2", NOW)
        two.write_bytes(one.read_bytes())
        with self.assertRaises(SealBroken):
            self.records.read("clip:two", "clip", NOW)

    def test_the_end_of_a_waveform_is_after_72_hours(self):
        self.assertEqual(KEEP["waveform"], 72 * HOUR)
        for hours in (0, 1):
            self.records.keep("radar", "waveform", b"w", NOW + hours * HOUR)
            self.records.keep("radar", "feature", b"f", NOW + hours * HOUR)
        self.assertEqual(self.records.sweep(NOW + 72 * HOUR - 1), {})
        self.assertEqual(self.records.sweep(NOW + 72 * HOUR),
                         {"waveform": 1})
        self.assertEqual(self.records.sweep(NOW + 73 * HOUR),
                         {"waveform": 1})
        self.assertEqual(self.records.sweep(NOW + 30 * DAY), {"feature": 1})

    def test_what_is_destroyed_stays_so(self):
        path = self.records.keep("radar", "feature", b"f", NOW)
        copy, name = path.read_bytes(), path.name
        self.records.keep("clip:one", "clip", b"1", NOW)
        self.assertEqual(self.records.destroy("radar"), 1)
        self.assertEqual(self.records.read("radar", "feature", NOW), [])
        with self.assertRaises(SealBroken):
            self.records.key("radar").open(copy, f"radar/feature/{name}")
        self.assertEqual(len(self.records.read("clip:one", "clip", NOW)), 1)
        self.assertEqual(self.records.destroy("radar"), 0)


class TestTheSealedBook(Folder):
    def book(self) -> SealedBook:
        return SealedBook(self.folder / "watch", lambda: self.safe)

    def test_it_is_a_book_that_nobody_can_read(self):
        signs = [Sign(NOW + n * DAY / 3, "kitchen", n == 2) for n in range(7)]
        book = self.book()
        for sign in signs[:4]:
            book.add(sign)
        self.assertEqual(self.book().signs(), signs[:4])
        again = self.book()             # after a restart it goes on
        for sign in signs[4:]:
            again.add(sign)
        self.assertEqual(self.book().signs(), signs)
        again.keep({"alarm": None, "who": "Mina"})
        self.assertEqual(self.book().state(), {"alarm": None, "who": "Mina"})
        for path in (self.folder / "watch").iterdir():
            self.assertFalse({b"kitchen", b"Mina"} & {
                w for w in (b"kitchen", b"Mina") if w in path.read_bytes()})
        about = again.about({"to": "Mina"})["about"]
        self.assertRegex(about, r"^[A-Za-z0-9+/]{60,}=*$")
        again.replace(signs[5:])
        self.assertEqual(self.book().signs(), signs[5:])
        again.forget()
        self.assertEqual(self.book().signs(), [])


class TestMedicines(Folder):
    FACTS = {"dose": "one", "times": ["08:00", "20:00"], "how": "with water",
             "missed": "leave it out", "effects": ["a cough"],
             "not_with": {"Samplafen": "Not on the same day."}}

    def test_what_is_answered(self):
        path = self.folder / "m.json"
        path.write_text(json.dumps({"Examplol": self.FACTS}))
        known = Medicines(path, Medicines.approve(path))
        for question, wanted in (
                ("I forgot my examplol", "leave it out"),
                ("When do I take Examplol?", "08:00, 20:00"),
                ("How much Examplol?", "one"),
                ("How many Examplol?", "one"),
                ("How many times a day, Examplol?", "08:00, 20:00"),
                ("How do I take Examplol?", "with water"),
                ("Examplol with samplafen?", "Not on the same day."),
                ("Examplol with wine?", ""), ("Is Examplol any good", ""),
                ("Can I take wine?", ""), ("", "")):
            with self.subTest(question):
                self.assertEqual(known.look_up(question)[1], wanted)
        approved = Medicines.approve(path)
        path.write_text(json.dumps({"Examplol": {**self.FACTS,
                                                 "dose": "two"}}))
        with self.assertRaisesRegex(Refusal, "not the list that was"):
            Medicines(path, approved)
        path.write_text(json.dumps({"Examplol": {"dose": "one"}}))
        with self.assertRaisesRegex(AtlasError, "a medicine needs"):
            Medicines(path, Medicines.approve(path))


class TestTheCloud(Folder):
    def test_each_thing_is_written_down_first(self):
        cloud = self.cloud
        cloud.consent.give("Ada", "watch", NOW)
        cloud.put("a", self.safe.seal(b"x", "a"))
        with self.assertRaisesRegex(Refusal, "only what is sealed"):
            cloud.put("b", b"Ada is out")
        self.assertEqual(self.safe.open(cloud.get("a", "Mina"), "a"), b"x")
        cloud.order("Examplol", 1, "Mina")
        self.assertEqual([e["action"] for e in audit.read(cloud.log.path)],
                         ["consent given", "object stored", "object refused",
                          "object read", "refill ordered"])
        self.assertFalse((self.folder / "cloud" / "b").exists())
        cloud.up = False
        for attempt in (cloud.consents, lambda: cloud.get("a", "Mina"),
                        lambda: cloud.order("Examplol", 1, "Mina")):
            with self.assertRaises(NoCloud):
                attempt()
        self.assertEqual(len(cloud.orders), 1)

    def test_what_waits_goes_out_once_and_in_order(self):
        box = Outbox(self.folder / "out", self.safe, self.cloud)
        self.cloud.up = False
        for n in range(3):
            box.send("event", {"n": n})
        self.assertEqual(box.flush(), 3)
        self.assertNotIn(b"event", b"".join(
            p.read_bytes() for p in (self.folder / "out").iterdir()))
        box = Outbox(self.folder / "out", self.safe, self.cloud)
        self.cloud.up = True
        box.send("event", {"n": 3})
        self.assertEqual(box.flush(), 0)
        self.assertEqual([e["id"] for e in audit.read(self.cloud.log.path)],
                         [f"{n:08}" for n in (1, 2, 3, 4)])


class TestTheRadar(unittest.TestCase):
    def test_height_and_distance(self):
        rng = random.Random(1)
        for away, height in ((1.5, .2), (2.5, 1.0), (3.5, .6), (4.0, 1.7)):
            straight = math.hypot(away, height - radar.MOUNTED)
            found = radar.feature(5.0, radar.echo([(away, height)], rng))
            self.assertAlmostEqual(found.height, height, delta=.06)
            self.assertAlmostEqual(found.distance, straight, delta=.05)
            self.assertEqual(found.at, 5.0)

    def track(self, *points: tuple[float, float]) -> list[radar.Feature]:
        """Heights at five a second, in a straight line between points."""
        out = []
        for (a, one), (b, two) in zip(points, points[1:]):
            for n in range(round((b - a) * 5)):
                t = a + n / 5
                out.append(radar.Feature(t, one + (two - one) * (t - a)
                                         / (b - a), 2.0, 1.0))
        return out

    def test_what_is_a_fall(self):
        for name, points, fall in (
                ("a fall", ((0, .95), (3, .95), (3.6, .15), (14, .15)), True),
                ("sitting down", ((0, .95), (3, .95), (4, .6), (14, .6)),
                 False),
                ("down and up again", ((0, .95), (3, .95), (3.6, .15),
                                       (7, .15), (8, .9), (14, .9)), False),
                ("down slowly", ((0, .95), (3, .95), (7, .15), (18, .15)),
                 False),
                ("lying all the time", ((0, .15), (14, .15)), False),
                ("not over yet", ((0, .95), (3, .95), (3.6, .15), (6, .15)),
                 False)):
            with self.subTest(name):
                self.assertEqual(bool(radar.fell(self.track(*points))), fall)

    def test_one_wrong_measurement_is_no_fall(self):
        track = self.track((0, .95), (14, .95))
        track[20] = track[20]._replace(height=.1)
        self.assertEqual(radar.fell(track), 0)
        self.assertEqual(radar.fell([]), 0)
        # and one that shows somebody standing hides no fall
        track = self.track((0, .95), (3, .95), (3.6, .15), (14, .15))
        track[30] = track[30]._replace(height=.95)
        self.assertAlmostEqual(radar.fell(track), 3.5, delta=.3)


if __name__ == "__main__":
    unittest.main()
