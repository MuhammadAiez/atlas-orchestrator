"""What is kept, found, ended and deleted."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from atlas.errors import AtlasError, Refusal
from atlas.redact import MARK as TAKEN
from atlas.systems import recollect_store as rs
from atlas.systems.recollect_files import Chat, Turn
from atlas.systems.recollect_state import State, folded

NOW = 1_790_000_000.0
KEY = "sk-" + "a1B2" * 9


def chat(ident: str, *said: str, title: str = "", at: float = NOW,
         source: str = "claude") -> Chat:
    return Chat(source, ident, title, [
        Turn(n % 2 == 0, text, at + n) for n, text in enumerate(said)],
        untitled=not title)


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "in" / "memory.db"
        self.now = NOW
        self.store = rs.Store(self.path, lambda: self.now)
        self.addCleanup(self.store.close)

    def titles(self, query: str, **more) -> list[str]:
        return [f.title for f in self.store.find(query, **more)]

    def on_disk(self) -> bytes:
        return b"".join(p.read_bytes() for p in self.path.parent.iterdir())


class TestWhatComesIn(Case):
    def test_a_credential_is_never_written(self):
        said = f"use {KEY} and password = hunter2hunter2 to sail"
        self.assertEqual(self.store.add(chat("1", said, title=f"My {KEY}")),
                         ("new", 2))
        self.assertEqual(self.store.add(chat("2", "x " + KEY)), ("new", 1))
        self.assertNotIn(b"a1B2a1B2", self.on_disk())
        self.assertNotIn(b"hunter2", self.on_disk())
        self.assertIn(TAKEN, self.store.chat(1)["turns"][0].text)

    def test_the_same_file_again_changes_nothing(self):
        one = chat("1", "about boats", "yes", title="Boats")
        self.assertEqual(self.store.add(one)[0], "new")
        self.assertEqual(self.store.add(one)[0], "known")
        self.assertEqual(self.store.counts()["turns"], 2)

    def test_a_chat_that_went_on_is_replaced_and_keeps_its_marks(self):
        self.store.add(chat("1", "about boats", title="Boats"), keep=True,
                       private=True)
        done, _ = self.store.add(chat("1", "about boats", "yes", "and zebras",
                                      title="Boats"))
        self.assertEqual(done, "changed")
        self.assertEqual(self.store.counts(), {
            "chats": 1, "permanent": 1, "private": 1, "ended": 0, "turns": 3,
            "end_within_a_week": 0})
        self.assertEqual(self.titles("zebras"), ["Boats"])

    def test_known_ones_can_be_marked_by_importing_them_again(self):
        one = chat("1", "about boats")
        self.store.add(one)
        self.store.add(one, keep=True, private=True)
        self.store.add(one)
        found = self.store.chat(1)
        self.assertEqual((found["keep"], found["private"]), (1, 1))

    def test_two_sources_may_use_the_same_number(self):
        self.store.add(chat("1", "boats"))
        self.store.add(chat("1", "boats", source="chatgpt"))
        self.assertEqual(self.store.counts()["chats"], 2)

    def test_marks_count_in_what_the_person_said_and_nowhere_else(self):
        for n, (said, keep, private) in enumerate((
                (("x #permanent",), 1, 0), (("x #Private.",), 0, 1),
                (("x", "write #permanent"), 0, 0),
                (("a#permanent and #permanently",), 0, 0)), 1):
            self.store.add(chat(str(n), *said))
            found = self.store.chat(n)
            self.assertEqual((found["keep"], found["private"]),
                             (keep, private), said)

    @unittest.skipUnless(os.name == "posix", "the modes of POSIX")
    def test_only_its_owner_can_read_it(self):
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.path.parent.stat().st_mode & 0o077, 0)
        self.store.close()
        self.path.chmod(0o644)
        with self.assertRaisesRegex(AtlasError, "chmod 600"):
            rs.Store(self.path)

    def test_another_file_is_not_opened_and_not_harmed(self):
        path = self.path.parent / "letter.db"
        path.write_bytes(b"Dear all, this is not a database." * 40)
        path.chmod(0o600)
        with self.assertRaisesRegex(AtlasError, "not a memory"):
            rs.Store(path)
        self.assertTrue(path.read_bytes().startswith(b"Dear all"))

    def test_half_a_chat_is_never_kept(self):
        self.store.add(chat("1", "about boats", title="Boats"))
        broken = chat("1", "about boats", "new")
        self.store.db.execute(
            "CREATE TRIGGER no BEFORE INSERT ON turns WHEN new.n = 2 BEGIN "
            "SELECT raise(ABORT, 'full'); END")
        with self.assertRaises(sqlite3.DatabaseError):
            self.store.add(broken)
        self.assertEqual(self.titles("boats"), ["Boats"])
        self.assertEqual(len(self.store.chat(1)["turns"]), 1)


class TestFinding(Case):
    def setUp(self):
        super().setUp()
        for n, (said, title) in enumerate((
                (("How do I repair a wooden boat?", "Sand it, then varnish."),
                 "Wood"),
                (("Which paint for the kitchen?", "A washable one."),
                 "Kitchen paint"),
                (("Mein Müll wird Dienstags geholt.", "Gut."), "Müll"),
                (("我喜欢在北京吃火锅", "好"), "火锅"),
                (("The boats, the boats, the boats!", "Which?"), "Song"))):
            self.store.add(chat(str(n), *said, title=title,
                                at=NOW - n * 40 * rs.DAY))

    def test_forms_of_a_word_accents_and_other_writing(self):
        self.assertEqual(set(self.titles("repairing boats")),
                         {"Wood", "Song"})
        self.assertEqual(self.titles("mull"), ["Müll"])
        self.assertEqual(self.titles("火锅"), ["火锅"])
        self.assertEqual(self.titles("北京"), ["火锅"])

    def test_what_has_more_of_the_words_comes_first(self):
        self.assertEqual(self.titles("repair my wooden boat")[0], "Wood")

    def test_a_phrase_has_to_stand_together(self):
        self.assertEqual(self.titles('"wooden boat"'), ["Wood"])
        self.assertEqual(self.titles('"boat wooden"'), [])
        self.assertEqual(self.titles('"washable one" kitchen'),
                         ["Kitchen paint"])

    def test_nothing_that_somebody_types_is_an_error(self):
        for text in ("", " ", '"', '""', "AND", "NOT boat", "boat*", "a:b",
                     "(", "boat OR", "it's", "NEAR(a b)", "-", "^x", "\0",
                     "the", "{a}", '"unfinished', "\ud800"):
            with self.subTest(text):
                self.store.find(text.encode("utf-8", "replace").decode())

    def test_between_two_days_from_one_source_and_only_what_i_said(self):
        self.assertEqual(self.titles("boat", since=NOW - rs.DAY), ["Wood"])
        self.assertEqual(self.titles("boat", until=NOW - rs.DAY), ["Song"])
        self.assertEqual(self.titles("boat", source="chatgpt"), [])
        self.assertEqual(self.titles("washable"), ["Kitchen paint"])
        self.assertEqual(self.titles("washable", mine=True), [])
        self.assertEqual(self.titles("Wood", mine=True), [])
        self.assertEqual(self.titles("kitchen", until=NOW - 90 * rs.DAY), [])

    def test_what_is_private_is_not_there_for_an_app(self):
        self.store.mark(1, private=True)
        self.assertEqual(self.titles("repair wooden", open_only=True), [])
        self.assertEqual(self.titles("Wood", open_only=True), [])
        self.assertIn("Wood", self.titles("wooden"))
        with self.assertRaises(Refusal):
            self.store.chat(1, open_only=True)
        self.assertNotIn("repair", str(self.store.weeks()))

    def test_only_common_words_still_find(self):
        self.assertIn("Kitchen paint", self.titles("which for the"))


class TestNotes(Case):
    def test_two_in_the_same_moment_are_two(self):
        self.assertEqual([self.store.note("one"), self.store.note("two")],
                         [1, 2])
        with self.assertRaises(Refusal):
            self.store.note(" \n")


class TestTheEnd(Case):
    def test_after_90_days_and_not_before(self):
        self.store.add(chat("1", "zanzibar trip " * 9, title="A trip"))
        self.store.add(chat("2", "samarkand trip"), keep=True)
        self.store.add(chat("3", "timbuktu"))
        self.now += 90 * rs.DAY - 1
        self.assertEqual(self.store.sweep(), 0)
        self.assertEqual(len(self.store.ending()), 2)
        self.now += 1
        self.assertEqual(self.store.sweep(), 2)
        self.assertEqual(self.store.sweep(), 0)
        left = self.on_disk()
        self.assertNotIn(b"zanzibar trip", left)
        self.assertIn(b"samarkand trip", left)
        found = self.store.chat(1)
        self.assertEqual((found["title"], found["gone"], found["turns"]),
                         ("A trip", 1, []))
        self.assertRegex(self.store.chat(3)["title"], r"^claude, \d\d ")
        self.assertEqual(self.titles("trip")[-1], "A trip")
        self.assertEqual(sum(w["zanzibar"] for w in
                             self.store.weeks().values()), 9)

    def test_of_a_private_one_no_word_stays(self):
        self.store.add(chat("1", "zanzibar"), private=True)
        self.now += rs.KEPT
        self.store.sweep()
        self.assertNotIn(b"zanzibar", self.on_disk())

    def test_only_the_words_that_a_week_was_mostly_about_stay(self):
        words = [f"w{chr(97 + n // 26)}{chr(97 + n % 26)}x"
                 for n in range(rs.WORDS_A_WEEK + 20)]
        self.store.add(chat("1", " ".join(words)))
        self.store.add(chat("2", " ".join(words[-20:])))
        self.now += rs.KEPT
        self.store.sweep()
        (week,) = self.store.weeks().values()
        self.assertEqual(len(week), rs.WORDS_A_WEEK)
        self.assertTrue(set(words[-20:]) <= set(week))

    def test_what_is_forgotten_is_in_no_part_of_the_file(self):
        for n in range(30):
            self.store.add(chat(str(n), f"zanzibar{n} " * 50, title="Zz"))
        self.assertIn(b"zanzibar7 ", self.on_disk())
        before = self.path.stat().st_size
        self.assertEqual(self.store.forget([8]), 1)
        self.assertNotIn(b"zanzibar7", self.on_disk())
        self.assertIn(b"zanzibar8", self.on_disk())
        self.store.forget(range(9, 30))
        self.assertLess(self.path.stat().st_size, before)
        with self.assertRaises(Refusal):
            self.store.chat(8)

    def test_a_mark_can_be_taken_back(self):
        self.store.add(chat("1", "x y"), keep=True)
        self.store.mark(1, keep=False)
        self.now += rs.KEPT
        self.assertEqual(self.store.sweep(), 1)
        with self.assertRaises(Refusal):
            self.store.mark(9, keep=True)


class TestSuggestions(Case):
    def test_nothing_is_kept_before_somebody_said_yes(self):
        first = self.store.suggest(f"Ada sails #permanent {KEY}", "an app")
        second = self.store.suggest("Ada flies", "an app" * 50)
        self.assertEqual(self.titles("Ada"), [])
        (_, text, by, _), (_, _, long, _) = self.store.suggestions()
        self.assertEqual((text, by), (f"Ada sails  {TAKEN}", "an app"))
        self.assertEqual(len(long), 80)
        self.store.answer(first, True)
        self.store.answer(second, False)
        self.assertEqual(len(self.titles("Ada")), 1)
        self.assertEqual(self.store.chat(1)["keep"], 1)
        self.assertEqual(self.store.suggestions(), [])
        with self.assertRaises(Refusal):
            self.store.answer(first, True)

    def test_there_is_an_end_to_them(self):
        for text in ("", "  #permanent ", "x" * 2001):
            with self.assertRaises(Refusal):
                self.store.suggest(text, "x")
        for n in range(200):
            self.store.suggest(f"fact {n}", "x")
        with self.assertRaisesRegex(Refusal, "200"):
            self.store.suggest("one more", "x")


class TestTheState(unittest.TestCase):
    def test_a_week_takes_a_twentieth(self):
        state = State()
        state.fold(0, {"a": 3, "b": 1})
        self.assertEqual(state.shares(), {"a": .75, "b": .25})
        state.fold(1, {"c": 10})
        self.assertAlmostEqual(state.shares()["a"], .75 * .95 / 1.95)
        self.assertAlmostEqual(sum(state.shares().values()), 1)

    def test_an_empty_week_ages_it_and_adds_nothing(self):
        state = State()
        state.fold(0, {"a": 1})
        state.fold(5, {})
        state.fold(5, {"b": 1})
        self.assertEqual(state.slices, 2)
        self.assertAlmostEqual(state.shares()["a"], .95 ** 5 / (1 + .95 ** 5))

    def test_surprise_lies_between_nothing_and_all(self):
        state = folded({n: {"boat": 5, "sea": 3, f"x{n}": 1}
                        for n in range(4)})
        self.assertLess(state.surprise({"boat": 5, "sea": 3}), .5)
        self.assertEqual(state.surprise({"opera": 1}), 1)
        self.assertEqual(state.surprise({}), 1)
        self.assertEqual(State().surprise({"a": 1}), 1)

    def test_what_lies_after_the_week_that_is_asked_for_is_left_out(self):
        weeks = {1: Counter(a=1), 3: Counter(b=1), 9: Counter(c=1)}
        self.assertEqual(set(folded(weeks, 4).shares()), {"a", "b"})
        self.assertEqual(folded(weeks, 4).week, 4)

    def test_weeks_come_in_their_order(self):
        state = State()
        state.fold(5, {"a": 1})
        with self.assertRaises(ValueError):
            state.fold(4, {"a": 1})
        for decay in (0, -1, 1.1):
            with self.assertRaises(ValueError):
                State(decay)


if __name__ == "__main__":
    unittest.main()
