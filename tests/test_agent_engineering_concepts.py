"""The agent around the SQL guard: hooks, harness, vault, loop and graph."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path

from atlas import wasm
from atlas.chat import Chat, ChatServer
from atlas.errors import AtlasError, Refusal
from atlas.pii import Personal
from atlas.systems import agent_engineering_concepts as aec
from atlas.systems import sqlguard as sg


class TestTheRun(unittest.TestCase):
    def test_every_outcome_holds_for_other_shops_too(self):
        for seed in ("802", "3", "44"):
            with tempfile.TemporaryDirectory() as folder, self.subTest(seed):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = aec.main(["--workspace", folder, "--seed", seed])
                self.assertEqual(code, 0, out.getvalue()[-3000:])
                self.assertIn("all 27 blueprint outcomes held",
                              out.getvalue())


class TestBeforeTheModel(unittest.TestCase):
    def run_(self, text: str, today: date = date(2026, 3, 4)) -> aec.Prepared:
        return aec.PreHooks(Personal(), today).run(text)

    def test_periods(self):
        for words, meant in (
                ("last month", "from 2026-02-01 to 2026-02-28"),
                ("this month", "from 2026-03-01 to 2026-03-04"),
                ("last year", "from 2025-01-01 to 2025-12-31"),
                ("this year", "from 2026-01-01 to 2026-03-04"),
                ("last week", "from 2026-02-23 to 2026-03-01"),
                ("yesterday", "on 2026-03-03"), ("Today", "on 2026-03-04"),
                ("in the last 7 days", "from 2026-02-26 to 2026-03-04"),
                ("past 1 days", "from 2026-03-04 to 2026-03-04"),
                ("recent orders", "from 2026-02-03 to 2026-03-04 orders")):
            with self.subTest(words):
                done = self.run_(f"Sales {words}?")
                self.assertEqual(done.text, f"Sales {meant}?")
                self.assertEqual(len(done.changes), 1)
        self.assertEqual(self.run_("last month", date(2024, 1, 31)).text,
                         "from 2023-12-01 to 2023-12-31")
        self.assertEqual(self.run_("last month", date(2024, 3, 31)).text,
                         "from 2024-02-01 to 2024-02-29")

    def test_a_missing_number(self):
        self.assertEqual(self.run_("Our best products?").text,
                         "Our best 10 products?")
        for text in ("Our top 3 products?", "The top of the list?",
                     "Which is the best month?"):
            self.assertEqual(self.run_(text), aec.Prepared(text, []))

    def test_what_is_taken_out(self):
        key = "gh" + "p_" + "Ab3x" * 9
        done = self.run_(f"Damn, does {key} belong to ada@mail.example?")
        self.assertEqual(done.text,
                         "***, does [redacted] belong to [EMAIL_1]?")
        self.assertEqual(len(done.changes), 3)


class TestAfterTheModel(unittest.TestCase):
    HOOKS = aec.PostHooks(Personal())

    def test_shapes(self):
        for text in ("", "42", "[]", "{", '{"sql": 3}', '{"answer": "a"}',
                     '{"answer": "a", "confidence": "high"}',
                     '{"answer": "a", "confidence": true}',
                     '{"answer": "a", "confidence": 1.01}',
                     '{"answer": 3, "confidence": 1}',
                     '{"answer": "a", "confidence": 1, "sql": "x"}',
                     '{"sql": "a"} {"sql": "b"}'):
            with self.subTest(text), self.assertRaises(Refusal):
                self.HOOKS.parse(text)
        self.assertEqual(self.HOOKS.parse(
            'Here:\n{"answer": "a", "confidence": 0}')["confidence"], 0)

    def test_what_is_held_back(self):
        for text, words in (
                ("Call +92 300 1234567.", "personal data"),
                ("password = hunter2hunter2", "credential"),
                ("That is a pathetic, terrible idea.", "hostile"),
                ("It is risk-free.", "a promise"),
                ("You should invest.", "advice"),
                ("Paste this command.", "orders"),
                ("There were 12 orders.", "12 is in no result")):
            with self.subTest(text):
                self.assertIn(words, "; ".join(self.HOOKS.problems(text, "")))

    def test_what_is_not(self):
        source = '{"rows": [["[NAME_1]", 1234.5, "2026-07-01"]]} top 3'
        for text in ("[NAME_1] spent 1,234.50 since 1 July 2026.",
                     "Sales were bad.", "The top 3 are not in yet."):
            with self.subTest(text):
                self.assertEqual(self.HOOKS.problems(text, source), [])


class TestTheHarness(unittest.TestCase):
    def serve(self, respond, key: str = "") -> Chat:
        server = ChatServer(respond, key)
        self.addCleanup(server.stop)
        return Chat(server.url, timeout=0.3)

    def test_a_model_fails_in_each_way(self):
        good = self.serve(lambda body: {"content": "ok"})

        def late(body):
            time.sleep(0.8)
            return {"content": "late"}
        ways = {"slow": self.serve(late),
                "no text": self.serve(lambda body: {"content": None}),
                "turned away": self.serve(lambda body: {}, key="k"),
                "gone": Chat("http://127.0.0.1:9/v1", timeout=0.3)}
        for name, bad in ways.items():
            with self.subTest(name):
                harness = aec.Harness([("large", bad), ("small", good)])
                self.assertEqual([harness.complete([]) for _ in range(3)],
                                 ["ok"] * 3)
                self.assertEqual((harness.failed, harness.used),
                                 (["large"] * 2, ["small"] * 3),
                                 "the third time it is not asked")

    def test_no_model_is_left(self):
        bad = self.serve(lambda body: {"content": None})
        harness = aec.Harness([("large", bad), ("small", bad)], threshold=1)
        with self.assertRaisesRegex(AtlasError, "large: it did not answer "
                                                "with text; small"):
            harness.complete([])
        with self.assertRaisesRegex(AtlasError, "large is resting; small is"):
            harness.complete([])


class VaultCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = aec.write_vault(Path(folder.name) / "vault")
        self.asked: list[float] = []
        self.answer = {"columns": ["a"], "rows": [[1]]}

        def ask(args, seconds):
            self.asked.append(seconds)
            return self.answer
        self.host = {"sql": ask, "verify": lambda args, seconds: {
            "files": 2}}
        self.waits: list[float] = []

    def vault(self, budget: float = 1.0) -> aec.Vault:
        return aec.Vault(self.folder, self.host, budget,
                         sleep=self.waits.append)

    def change(self, edit) -> None:
        path = self.folder / "registry.json"
        registry = json.loads(path.read_text(encoding="utf-8"))
        edit(registry["skills"])
        path.write_text(json.dumps(registry), encoding="utf-8")
        aec.Vault.lock(self.folder)


class TestTheVault(VaultCase):
    def test_a_call(self):
        vault = self.vault()
        self.assertEqual(vault.call("DATA-SQL-RO-100", {"sql": "x"}),
                         self.answer)
        # rounded, it can be a hair more than the fifteen that there are
        self.assertAlmostEqual(self.asked[0], 15, delta=1)
        for ident, args, words in (
                ("NO-SUCH-100", {}, "no skill"),
                ("DATA-SQL-RO-100", {}, "sql is missing"),
                ("DATA-SQL-RO-100", {"sql": 3}, "not a string"),
                ("DATA-SQL-RO-100", {"sql": "x", "y": 1},
                 "not an argument")):
            with self.assertRaisesRegex(aec.SkillRefused, words):
                vault.call(ident, args)
        self.assertEqual((vault.tries, vault.total), (1, 0.002),
                         "what is not made is not paid for")
        self.answer = {"columns": "a", "rows": []}
        with self.assertRaisesRegex(aec.SkillRefused, "gave something else"):
            vault.call("DATA-SQL-RO-100", {"sql": "x"})

    def test_tries(self):
        left = [2]

        def ask(args, seconds):
            if left[0]:
                left[0] -= 1
                raise sg.Passing("busy")
            return self.answer
        self.host["sql"] = ask
        vault = self.vault()
        vault.call("DATA-SQL-RO-100", {"sql": "x"})
        self.assertEqual((vault.tries, self.waits, vault.total),
                         (3, [0.02, 0.04], 0.006))
        left[0] = 3
        with self.assertRaisesRegex(AtlasError, "failed: busy"):
            vault.call("DATA-SQL-RO-100", {"sql": "x"})
        self.assertEqual((vault.tries, left[0]), (6, 0))

    def test_a_refusal_is_not_tried_again(self):
        def ask(args, seconds):
            raise Refusal("no")
        self.host["sql"] = ask
        vault = self.vault()
        with self.assertRaisesRegex(Refusal, "^no$"):
            vault.call("DATA-SQL-RO-100", {"sql": "x"})
        self.assertEqual(vault.tries, 1)

    def test_the_budget_ends_between_two_tries(self):
        def ask(args, seconds):
            raise sg.Passing("busy")
        self.host["sql"] = ask
        vault = self.vault(0.0045)
        with self.assertRaisesRegex(aec.SkillRefused, "are spent"):
            vault.call("DATA-SQL-RO-100", {"sql": "x"})
        self.assertEqual((vault.tries, vault.total), (2, 0.004))

    def test_what_is_not_loaded(self):
        for words, edit in (
                ("its id", lambda s: s[0].update(skill_id="sql")),
                ("its domain", lambda s: s[0].update(domain="other")),
                ("its timeout", lambda s: s[0]["execution_policy"].update(
                    timeout_ms=15_001)),
                ("its timeout", lambda s: s[0]["execution_policy"].update(
                    timeout_ms=0)),
                ("its retries", lambda s: s[0]["execution_policy"][
                    "retry"].update(max_tries=4)),
                ("its retries", lambda s: s[0]["execution_policy"][
                    "retry"].update(strategy="Forever")),
                ("its cost", lambda s: s[0].update(cost_per_call_usd=-1)),
                ("its entry", lambda s: s[0].update(entry="rm")),
                ("its entry", lambda s: s[1].update(entry="../x.wasm")),
                ("two skills", lambda s: s.append(dict(s[0]))),
                ("does not say", lambda s: s[0].pop("input_schema"))):
            with self.subTest(words):
                kept = (self.folder / "registry.json").read_bytes()
                self.change(edit)
                with self.assertRaisesRegex(aec.SkillRefused, words):
                    self.vault()
                (self.folder / "registry.json").write_bytes(kept)
                aec.Vault.lock(self.folder)
        (self.folder / "vault.lock").unlink()
        with self.assertRaisesRegex(aec.SkillRefused, "no lock"):
            self.vault()

    def test_a_file_that_changes_after_it_was_loaded(self):
        vault = self.vault()
        self.assertEqual(vault.call("CODE-WASM-SBX-100", {
            "old": 4, "new": 5.0}), {"value": 25.0})
        (self.folder / "growth.wasm").write_bytes(aec.growth_module(True))
        with self.assertRaisesRegex(aec.SkillRefused, "not the file"):
            vault.call("CODE-WASM-SBX-100", {"old": 4, "new": 5.0})

    def test_the_sandbox_offers_nothing(self):
        """A module that asks for a function of this program's."""
        module = (wasm.HEADER + wasm.section(1, wasm.vec([wasm.functype(
            (), ())])) + wasm.section(2, wasm.vec([
                wasm.name("host") + wasm.name("open") + b"\x00\x00"])))
        (self.folder / "growth.wasm").write_bytes(module)
        aec.Vault.lock(self.folder)
        with self.assertRaisesRegex(aec.SkillRefused, "no host functions"):
            self.vault().call("CODE-WASM-SBX-100", {"old": 4, "new": 5})


class TestTheLoop(VaultCase):
    def ask(self, replies, review=None, **more) -> aec.Outcome:
        said = iter(replies)

        class Script:
            seen: list = []

            def complete(self, messages):
                self.seen.append([dict(m) for m in messages])
                return json.dumps(next(said))
        self.script = Script()
        self.script.seen = []
        return aec.Analyst(
            self.script, self.vault(), Personal(), date(2026, 8, 2),
            review or (lambda *_: {"approve": True, "critique": ""}),
            **more).ask("How many?")

    SURE = {"answer": "There is 1.", "confidence": 0.8}

    def test_it_ends(self):
        for replies in ([{"sql": "x"}] * 9, [self.SURE] * 9,
                        [{"nothing": 1}] * 9):
            done = self.ask(replies, max_iterations=3)
            self.assertEqual((done.turns, done.sure), (3, False))
            self.assertIn("could not work this out", done.answer)
        for bad in ({"max_iterations": 0}, {"threshold": 0}):
            with self.assertRaisesRegex(AtlasError, "needs an end"):
                self.ask([], **bad)

    def test_the_threshold(self):
        for sure, ok in ((0.8, True), (0.79, False)):
            done = self.ask([{"sql": "x"}] + [
                {**self.SURE, "confidence": sure}] * 9, max_iterations=3)
            self.assertEqual(done.sure, ok)

    def test_what_the_critic_says_reaches_the_model(self):
        verdicts = iter([{"approve": False, "critique": "Of what?"},
                         {"approve": True, "critique": ""}])
        done = self.ask([{"sql": "x"}, self.SURE, self.SURE],
                        lambda *_: next(verdicts))
        self.assertEqual((done.sure, done.turns, done.critiques),
                         (True, 3, ["Of what?"]))
        self.assertIn("Of what?", self.script.seen[-1][-1]["content"])

    def test_a_critic_that_makes_no_sense_approves_nothing(self):
        for reply in ("yes", "{}", '{"approve": "true", "critique": ""}',
                      '{"approve": 1, "critique": ""}'):
            class Says:
                def complete(self, messages, reply=reply):
                    return reply
            self.assertIs(aec.CriticAgent(Says()).review("", "", "")[
                "approve"], False, reply)


class TestTheGraph(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.sent: list[str] = []

    def graph(self, **more) -> aec.Graph:
        return aec.Graph(
            {"write": lambda s: s.update(text=s["text"] + "!"),
             "ask": aec.Approval("text"),
             "send": lambda s: self.sent.append(s["text"])},
            {"write": lambda s: "ask",
             "ask": lambda s: "send" if s["approved"] else ""},
            self.folder, **more)

    def test_yes_and_no(self):
        for run, yes, sent in (("a", True, ["hi!"]), ("b", False, []),
                               ("c", "yes", [])):
            self.sent.clear()
            held = self.graph().start(run, "write", {"text": "hi"})
            self.assertEqual((held["status"], held["shown"], self.sent),
                             ("waiting", "hi!", []))
            done = self.graph().decide(run, yes, "Ada")
            self.assertEqual((done["status"], self.sent), ("done", sent))
            self.assertEqual(done["state"]["by"], "Ada")
            with self.assertRaisesRegex(Refusal, "nobody is asked"):
                self.graph().decide(run, True, "Ada")

    def test_an_approval_has_a_name(self):
        self.graph().start("a", "write", {"text": "hi"})
        for who in ("", " \n"):
            with self.assertRaisesRegex(Refusal, "needs a name"):
                self.graph().decide("a", True, who)
        self.assertEqual(self.graph().look("a")["status"], "waiting")

    def test_a_step_that_fails_is_not_approved_again(self):
        """A report that may have been sent already is not sent twice."""
        graph = self.graph()

        def send(state):
            self.sent.append(state["text"])
            raise OSError("the line broke")
        graph.steps["send"] = send
        graph.start("a", "write", {"text": "hi"})
        with self.assertRaises(OSError):
            graph.decide("a", True, "Ada")
        with self.assertRaisesRegex(Refusal, "it is running"):
            graph.decide("a", True, "Ada")
        self.assertEqual(self.sent, ["hi!"])

    def test_a_run_is_begun_once(self):
        self.graph().start("a", "write", {"text": "hi"})
        with self.assertRaisesRegex(AtlasError, "has begun already"):
            self.graph().start("a", "write", {"text": "hi"})
        for name in ("../a", "", "a b", "a" * 65):
            with self.assertRaisesRegex(AtlasError, "a run's name"):
                self.graph().start(name, "write", {})
        with self.assertRaisesRegex(AtlasError, "no run 'z'"):
            self.graph().decide("z", True, "Ada")

    def test_a_graph_that_goes_round_ends(self):
        count = []
        held = aec.Graph({"a": lambda s: count.append(1)},
                         {"a": lambda s: "a"}, self.folder, most=7).start(
                             "round", "a", {})
        self.assertEqual((held["status"], len(count)),
                         ("stopped after 7 steps", 7))
        with self.assertRaisesRegex(AtlasError, "no step 'b'"):
            aec.Graph({}, {"b": lambda s: ""}, self.folder)
        with self.assertRaisesRegex(AtlasError, "no step 'x'"):
            aec.Graph({"a": lambda s: None}, {"a": lambda s: "x"},
                      self.folder).start("r2", "a", {})


if __name__ == "__main__":
    unittest.main()
