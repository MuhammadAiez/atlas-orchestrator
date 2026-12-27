"""A few words, understood at home."""

from __future__ import annotations

import cmath
import io
import math
import random
import unittest
import wave
from unittest import mock

from atlas.errors import AtlasError
from atlas.systems import care_voice as cv


def wav(samples: list[int], rate: int = 8000, channels: int = 1) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setnchannels(channels)
        file.setsampwidth(2)
        file.setframerate(rate)
        file.writeframes(b"".join(s.to_bytes(2, "little", signed=True)
                                  for s in samples))
    return out.getvalue()


class TestTheParts(unittest.TestCase):
    def test_the_pitches_are_those_of_the_formula(self):
        rng = random.Random(1)
        x = [complex(rng.random(), rng.random()) for _ in range(cv.SIZE)]
        found = cv.fourier(x)
        for k in (0, 1, 7, 128, 255):
            by_hand = sum(v * cmath.exp(-2j * math.pi * k * n / cv.SIZE)
                          for n, v in enumerate(x))
            self.assertAlmostEqual(abs(found[k] - by_hand), 0, places=9)

    def test_a_faster_recording_is_brought_to_the_same_rate(self):
        found = cv.sound(wav([1000, 3000, -2000, -4000], 16000))
        self.assertEqual([round(v * 32768) for v in found], [2000, -3000])

    def test_what_is_no_recording_of_a_word(self):
        for data, why in ((b"RIFF", "not a WAV"),
                          (wav([0] * 80, 11025), "not a multiple"),
                          (wav([0] * 80, 8000, 2), "one channel")):
            with self.assertRaisesRegex(AtlasError, why):
                cv.sound(data)
        with self.assertRaisesRegex(AtlasError, "too short"):
            cv.features([0.0] * 100)

    def test_the_silence_around_a_word_does_not_matter(self):
        samples = cv.sound(cv.spoken("yes", 5))
        rng = random.Random(2)
        quiet = [rng.gauss(0, .001) for _ in range(4000)]
        one = cv.features(samples)
        two = cv.features(quiet + samples + quiet)
        self.assertLess(abs(len(one) - len(two)), 12)
        self.assertLess(cv.distance(one, two), .35)

    def test_how_far_apart(self):
        yes, no = (cv.features(cv.sound(cv.spoken(w, 1)))
                   for w in ("yes", "no"))
        self.assertEqual(cv.distance(yes, yes), 0)
        self.assertAlmostEqual(cv.distance(yes, no), cv.distance(no, yes),
                               delta=.1)
        # each step twice is the same word, said slowly
        slow = [row for row in yes for _ in (0, 1)]
        self.assertLess(cv.distance(yes, slow), .01)


class TestTheEar(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ear = cv.Ear.taught({w: [cv.spoken(w, n) for n in (1, 2)]
                                 for w in ("yes", "no", "help")})

    def test_it_knows_what_it_was_taught(self):
        for word in ("yes", "no", "help"):
            heard = [self.ear.word(cv.spoken(word, n)) for n in range(10, 22)]
            self.assertGreaterEqual(heard.count(word), 11, heard)
            self.assertLessEqual(set(heard), {word, ""})

    def test_not_sure_is_an_answer(self):
        rng = random.Random(3)
        hiss = wav([int(rng.gauss(0, 3000)) for _ in range(6000)])
        for data in (hiss, wav([0] * 6000), b"nothing", b""):
            self.assertEqual(self.ear.word(data), "")
        heard = [self.ear.word(cv.spoken("maybe", n)) for n in range(10, 22)]
        self.assertGreaterEqual(heard.count(""), 8)
        self.assertNotIn("yes", heard)

    def test_two_words_that_are_alike_are_not_told_apart_by_a_hair(self):
        row = self.ear.words["yes"][0]
        ear = cv.Ear({"yes": [row], "oui": [row]})
        self.assertEqual(ear.word(cv.spoken("yes", 1)), "")

    def test_what_is_far_from_every_word_is_none_of_them(self):
        for scores, wanted in (({"yes": 1.1, "no": 2.0}, "yes"),
                               ({"yes": 1.2, "no": 2.0}, ""),
                               ({"yes": 1.0, "no": 1.05}, "")):
            with mock.patch.object(self.ear, "scores", lambda _: scores):
                self.assertEqual(self.ear.word(cv.spoken("yes", 1)), wanted)

    def test_it_needs_two_words(self):
        for words in ({}, {"yes": self.ear.words["yes"]},
                      {"yes": self.ear.words["yes"], "no": []}):
            with self.assertRaisesRegex(AtlasError, "at least two words"):
                cv.Ear(words)


if __name__ == "__main__":
    unittest.main()
