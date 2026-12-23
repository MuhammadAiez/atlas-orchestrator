"""The 48-agent platform, and the Unicode facts it rests on.

The Urdu algorithms are tested against the Unicode database rather than
against my expectations of it: ``unicodedata.name`` and ``bidirectional``
are the authority for what these letters are, and if a codepoint here were
wrong the module would fail to import.
"""
from __future__ import annotations

import asyncio
import unicodedata
import unittest

from atlas import systems
from atlas.budget import CircuitBreaker
from atlas.bus import EventBus
from atlas.healing import GeneralIntelligenceMind
from atlas.model import AgentMessage
from atlas.systems import urdu_language_algorithms as u
from tests.helpers import temp_workspace


class TestTheUrduFactsAreUnicodeFacts(unittest.TestCase):
    def test_every_urdu_only_letter_is_named_as_claimed(self):
        for char, name in u.URDU_ONLY.items():
            with self.subTest(hex(ord(char))):
                self.assertEqual(unicodedata.name(char), name)

    def test_every_urdu_only_letter_is_right_to_left(self):
        for char in u.URDU_ONLY:
            with self.subTest(hex(ord(char))):
                self.assertEqual(unicodedata.bidirectional(char), "AL")

    def test_the_extended_digits_are_the_extended_set(self):
        for position, char in enumerate(u.EXTENDED_ARABIC_INDIC):
            with self.subTest(position):
                self.assertEqual(unicodedata.digit(char), position)
                self.assertIn("EXTENDED ARABIC-INDIC", unicodedata.name(char))

    def test_the_two_digit_sets_are_different_codepoints(self):
        """Urdu uses U+06Fx, Arabic U+066x. Same values, different characters."""
        self.assertNotEqual(u.EXTENDED_ARABIC_INDIC[4], "٤")
        self.assertEqual(unicodedata.digit(u.EXTENDED_ARABIC_INDIC[4]),
                         unicodedata.digit("٤"))


class TestScriptDetection(unittest.TestCase):
    def test_urdu_is_arabic_script_and_right_to_left(self):
        result = u.detect_script(u.URDU_SAMPLE)
        self.assertEqual(result["script"], "arabic")
        self.assertTrue(result["rtl"])
        self.assertEqual(result["arabic_letters"], result["letters"])

    def test_latin_is_not(self):
        result = u.detect_script("hello world")
        self.assertNotEqual(result["script"], "arabic")
        self.assertFalse(result["rtl"])

    def test_mixed_script_is_reported_as_mixed(self):
        self.assertEqual(u.detect_script(u.URDU_SAMPLE + " hello")["script"],
                         "mixed")

    def test_text_with_no_letters(self):
        self.assertEqual(u.detect_script("123 ...")["script"], "none")


class TestUrduVersusArabic(unittest.TestCase):
    def test_urdu_is_identified_by_letters_arabic_does_not_have(self):
        result = u.discriminate_urdu_arabic(u.URDU_SAMPLE)
        self.assertEqual(result["language"], "urdu")
        self.assertTrue(result["certain"])
        self.assertTrue(result["urdu_only_letters"])

    def test_arabic_has_none_of_them(self):
        result = u.discriminate_urdu_arabic(u.ARABIC_SAMPLE)
        self.assertNotEqual(result["language"], "urdu")
        self.assertEqual(result["urdu_only_letters"], [])
        self.assertFalse(result["certain"])

    def test_the_answer_names_the_letters_it_relied_on(self):
        """A verdict that cannot say why is not worth having."""
        result = u.discriminate_urdu_arabic(u.URDU_SAMPLE)
        for name in result["urdu_only_names"]:
            self.assertTrue(name.startswith("ARABIC LETTER"))

    def test_a_single_urdu_letter_is_enough(self):
        self.assertEqual(
            u.discriminate_urdu_arabic("ے")["language"], "urdu")


class TestNormalisation(unittest.TestCase):
    def test_whitespace_is_collapsed(self):
        self.assertEqual(u.normalize_text("  a   b  ")["normalized"], "a b")

    def test_urdu_is_caseless_so_case_folding_is_a_no_op(self):
        result = u.normalize_text(u.URDU_SAMPLE)
        self.assertTrue(result["caseless"])

    def test_latin_is_not_caseless(self):
        self.assertFalse(u.normalize_text("Hello")["caseless"])

    def test_it_reports_whether_it_changed_anything(self):
        self.assertFalse(u.normalize_text(u.URDU_SAMPLE)["changed"])
        self.assertTrue(u.normalize_text(" x ")["changed"])


class TestDigitTransliteration(unittest.TestCase):
    def test_extended_digits_become_ascii(self):
        result = u.transliterate_digits("۴۲")
        self.assertEqual(result["text"], "42")
        self.assertEqual(result["converted"], 2)

    def test_other_characters_are_untouched(self):
        result = u.transliterate_digits("a۱b")
        self.assertEqual(result["text"], "a1b")
        self.assertEqual(result["converted"], 1)

    def test_arabic_indic_digits_are_left_alone(self):
        """Deliberate: this system's rule is about the Extended set."""
        self.assertEqual(u.transliterate_digits("٤")["converted"], 0)


class TestTranslationIsRefusedNotStubbed(unittest.TestCase):
    def test_it_raises(self):
        with self.assertRaises(NotImplementedError):
            u.translate(u.URDU_SAMPLE)

    def test_the_reason_says_why(self):
        with self.assertRaises(NotImplementedError) as caught:
            u.translate("x")
        self.assertIn("not implemented", str(caught.exception))

    def test_it_is_declared_unimplemented_in_the_registry(self):
        entry = systems.get("urdu-language-algorithms-multi-agent-platform")
        self.assertIn("machine translation", entry.not_implemented)


class TestTheCache(unittest.TestCase):
    def test_urdu_text_round_trips_through_sqlite(self):
        with temp_workspace() as workspace:
            cache = u.UrduCache(workspace / "c.sqlite")
            try:
                cache.put("book", u.URDU_SAMPLE, "urdu")
                hits = cache.search("اردو")
                self.assertEqual(len(hits), 1)
                self.assertEqual(hits[0]["text"], u.URDU_SAMPLE)
                self.assertEqual(cache.count(), 1)
            finally:
                cache.close()

    def test_a_search_that_matches_nothing(self):
        with temp_workspace() as workspace:
            cache = u.UrduCache(workspace / "c.sqlite")
            try:
                cache.put("book", u.URDU_SAMPLE, "urdu")
                self.assertEqual(cache.search("zzz"), [])
            finally:
                cache.close()


class TestTheTopology(unittest.TestCase):
    def test_forty_workers_spread_over_seven_domains(self):
        assigned = [u.Platform.domain_of(i) for i in range(u.WORKER_COUNT)]
        self.assertEqual(len(assigned), 40)
        self.assertEqual(set(assigned), set(u.DOMAINS))

    def test_the_assignment_is_deterministic(self):
        self.assertEqual([u.Platform.domain_of(i) for i in range(10)],
                         [u.Platform.domain_of(i) for i in range(10)])

    def test_the_designed_size_is_one_plus_seven_plus_forty(self):
        self.assertEqual(len(u.DOMAINS), 7)
        self.assertEqual(1 + len(u.DOMAINS) + u.WORKER_COUNT, 48)


class TestARefusalIsNotAFault(unittest.TestCase):
    """The Superintendent must not seek a recovery plan for a denial.

    Asking a model how to recover from a policy denial invites it to propose
    working around the gate. This is the fallback hole closed one level up,
    and it was a real mistake in the first version of this system: the
    denial reached L0, was counted as a fault, and came back with a
    quarantine plan.
    """

    def _superintendent(self):
        mind = GeneralIntelligenceMind(base_url="http://127.0.0.1:1/v1",
                                       timeout=0.2)
        return u.Superintendent("sup", EventBus(), mind, {}, quarantine_at=2)

    def _error(self, text):
        return AgentMessage(kind="error", sender="worker_01", recipient="sup",
                            payload={"error": text})

    def test_every_refusal_class_is_kept_out_of_the_fault_path(self):
        for name in u.REFUSALS:
            with self.subTest(name):
                sup = self._superintendent()
                asyncio.run(sup.handle(self._error(f"{name}: denied 'x'")))
                self.assertEqual(len(sup.refusals), 1)
                self.assertEqual(len(sup.plans), 0)
                self.assertEqual(sup.mind.calls, 0)

    def test_a_tools_own_refusal_is_kept_out_too(self):
        """Its name is the adopter's, so the reply says what it is."""
        sup = self._superintendent()
        asyncio.run(sup.handle(AgentMessage(
            kind="error", sender="worker_01", recipient="sup",
            payload={"error": "OverTheLimit: no", "refused": True})))
        self.assertEqual((len(sup.refusals), len(sup.plans), sup.mind.calls),
                         (1, 0, 0))

    def test_a_refusal_is_still_recorded(self):
        sup = self._superintendent()
        asyncio.run(sup.handle(self._error("PolicyDenied: denied 'x'")))
        self.assertEqual(len(sup.reports), 1)
        self.assertTrue(sup.reports[0]["refusal"])

    def test_a_real_fault_does_go_to_the_mind(self):
        sup = self._superintendent()
        asyncio.run(sup.handle(self._error("RuntimeError: upstream timeout")))
        self.assertEqual(len(sup.plans), 1)
        self.assertEqual(sup.mind.calls, 1)
        self.assertFalse(sup.reports[0]["refusal"])

    def test_refusals_do_not_count_towards_quarantine(self):
        sup = self._superintendent()
        for _ in range(5):
            asyncio.run(sup.handle(self._error("PolicyDenied: denied 'x'")))
        self.assertEqual(sup.quarantined, [])

    def test_repeated_faults_do_quarantine(self):
        breaker = CircuitBreaker(threshold=3, cooldown=60.0)
        mind = GeneralIntelligenceMind(base_url="http://127.0.0.1:1/v1",
                                       timeout=0.2, default_action="quarantine")
        sup = u.Superintendent("sup", EventBus(), mind,
                               {"worker_01": breaker}, quarantine_at=2)
        for _ in range(2):
            asyncio.run(sup.handle(self._error("RuntimeError: boom")))
        self.assertEqual(sup.quarantined, ["worker_01"])
        self.assertTrue(breaker.is_open())
        self.assertEqual(breaker.failures, breaker.threshold)


class TestTheMindServer(unittest.TestCase):
    def test_it_answers_over_a_real_socket_then_stops(self):
        server = u.MindServer()
        try:
            mind = GeneralIntelligenceMind(base_url=server.base_url, timeout=5.0)
            plan = mind.analyze_error("worker_01", "boom")
            self.assertEqual(plan.source, "mind")
            self.assertTrue(plan.from_model)
        finally:
            server.stop()
        # Closing it is a real outage, which is what makes the rule testable.
        after = GeneralIntelligenceMind(base_url=server.base_url, timeout=0.5)
        self.assertEqual(after.analyze_error("worker_01", "boom").source,
                         "default")


class TestTheWholeSystemRuns(unittest.TestCase):
    def test_it_exits_zero_with_every_check_held(self):
        with temp_workspace() as workspace:
            code = u.main(["--workspace", str(workspace)])
        self.assertEqual(code, 0)

    def test_the_registry_can_run_it(self):
        with temp_workspace() as workspace:
            code = systems.get(
                "urdu-language-algorithms-multi-agent-platform"
            ).run(["--workspace", str(workspace)])
        self.assertEqual(code, 0)

    def test_all_four_of_its_rules_are_enforced(self):
        entry = systems.get("urdu-language-algorithms-multi-agent-platform")
        self.assertEqual(len(entry.rules), 4)
        self.assertEqual(len(entry.enforced), 4)
        self.assertEqual(entry.unmet, ())


if __name__ == "__main__":
    unittest.main()
