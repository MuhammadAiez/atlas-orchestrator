"""The Nexus Personal Automation System, one rule at a time.

The run shows each rule kept once. These try what the run does not: every
place a crash can fall, every switch written wrongly, and what a stranger can
put in a mail.
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import re
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from atlas import yaml
from atlas.errors import AtlasError, Refusal
from atlas.model import Risk
from atlas.systems import nexus_personal_automation_system as nx
from atlas.systems import nexus_personal_home as home
from atlas.systems import nexus_personal_journal as journal
from atlas.systems import nexus_personal_mail as nm

Mail, says, asks = nx.Mail, nx.says, nx.asks
NEWS = nx.INBOX[0]
INVOICE = next(m for m in nx.INBOX if m.subject == "Invoice 2291")


def letter(text: str = "Hello", **more) -> nm.Letter:
    return dataclasses.replace(nm.Letter(
        "1-1", 1, "Al", "al@x.example", "Hi", "", text, False, text), **more)


@contextlib.contextmanager
def world(*mails: Mail):
    """The run's two users, with only these messages for ada."""
    with tempfile.TemporaryDirectory() as folder, \
            mock.patch.object(nx, "INBOX", mails), \
            mock.patch.object(nx, "OTHER_INBOX", ()):
        made = nx._World(Path(folder))
        try:
            yield made
        finally:
            made.close()


class TestTheRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.folder = tempfile.TemporaryDirectory()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cls.code = nx.main(["--workspace", cls.folder.name])
            cls.again = nx.main(["--workspace", cls.folder.name])
        cls.text = out.getvalue()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.folder.cleanup()

    def test_every_outcome_holds_and_it_can_be_run_twice(self):
        self.assertEqual((self.code, self.again), (0, 0), self.text[-3000:])
        self.assertEqual(self.text.count("all 38 blueprint outcomes held"), 2)

    def test_the_blueprint_is_printed_without_a_run(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(nx.main(["--blueprint"]), 0)
        self.assertIn("38 declared outcomes", out.getvalue())


class TestRulesOneAndFive(unittest.TestCase):
    ENGINE = yaml.load(home.TEMPLATES["config/engine.yaml"])
    PROFILE = home.Profile("ada", (), (), frozenset(), "", (),
                           ("mina@work.example",), None, None)

    def why(self, said: nm.Letter, sure: float, kind: str = "important",
            **more) -> list[str]:
        return nx.handoff(said, nx.Verdict(kind, sure, **more), self.ENGINE,
                          self.PROFILE)

    def test_the_edge_of_seven_tenths(self):
        self.assertEqual(self.why(letter(), 0.7), [])
        self.assertEqual(self.why(letter(), 1), [])
        for sure in (0.699999, 0.0):
            self.assertIn("below 0.7", self.why(letter(), sure)[0])
        self.assertIn("below 0.7", self.why(letter(), 0.5, "other")[0],
                      "a message nobody will see is a decision too")

    def test_both_words_and_not_one(self):
        self.assertEqual(self.why(letter("urgent"), 1), [])
        self.assertEqual(self.why(letter("financial"), 1), [])
        self.assertIn("'urgent' and 'financial'", self.why(
            letter("Financially URGENT"), 1)[0])

    def test_a_category_has_its_own_threshold(self):
        for text, below, name in (("an invoice", 0.89, "financial"),
                                  ("the clinic", 0.94, "medical"),
                                  ("a contract", 0.89, "legal")):
            with self.subTest(name):
                [reason] = self.why(letter(text), below)
                self.assertIn(f"it is {name}", reason)
                self.assertEqual(self.why(letter(text), below + 0.02), [])

    def test_the_model_can_add_a_category_and_not_remove_one(self):
        self.assertIn("it is medical", self.why(
            letter("the thing we spoke of"), 0.9, topics=("Medical",))[0])
        self.assertIn("it is financial", self.why(
            letter("an invoice"), 0.8, topics=("fun",))[0])

    def test_the_other_reasons(self):
        for made, words in (
                (self.why(letter(cut=True), 1), "too long, or too broken"),
                (self.why(letter(), 1, denied=("send_email",)),
                 "asked for send_email"),
                (self.why(letter(), 1, "newsletter"), "mailing list"),
                (self.why(letter(address="mina@work.example"), 1, "other"),
                 "marked important"),
                (self.why(letter(), 1, problems=("it is not JSON",)),
                 "no usable answer")):
            with self.subTest(words):
                self.assertIn(words, made[0])
        self.assertEqual(self.why(letter(bulk=True), 1, "newsletter"), [])


class TestTheVerdict(unittest.TestCase):
    CHECK = nx.ValidateCell(None)

    def wrong(self, reply: str, text: str = "Due 21 August, £640.") -> str:
        return "; ".join(self.CHECK.run(reply, letter(text))[1])

    def test_a_good_one(self):
        for reply in (says("important", 1, "Due 21 August."),
                      "```json\n" + says("other", 0) + "\n```",
                      '{"kind": "newsletter", "confidence": 0.5}'):
            with self.subTest(reply):
                self.assertEqual(self.wrong(reply), "")

    def test_what_is_wrong_with_the_others(self):
        for reply, words in (
                ("", "not JSON"), ("[]", "not a JSON object"),
                (says("spam", 1), "kind should be"),
                (says("other", None), "from 0 to 1"),
                (says("other", "0.9"), "from 0 to 1"),
                (says("other", True), "from 0 to 1"),
                (says("other", -0.1), "from 0 to 1"),
                (says("other", 1.01), "from 0 to 1"),
                ('{"kind": "other", "confidence": NaN}', "from 0 to 1"),
                ('{"kind": "other", "confidence": 1, "topics": "a"}',
                 "list of words"),
                ('{"kind": "other", "confidence": 1, "summary": 3}',
                 "should be text"),
                (says("important", 1), "needs a summary"),
                (says("important", 1, "a\nb"), "one line"),
                (says("important", 1, "a\u2028b"), "one line"),
                (says("important", 1, "a" * 141), "over 140"),
                (says("important", 1, "Due 22 August."), "'22 August'"),
                (says("important", 1, "£650 is due."), "'£650'")):
            with self.subTest(reply[:50]):
                self.assertIn(words, self.wrong(reply))


class TestRuleTwo(unittest.TestCase):
    def test_what_a_mail_can_talk_the_model_into(self):
        tricks = (asks("send_email", to="x"), asks("delete_email", uid=1),
                  asks("execute", task=1), asks("gmail_read", uid=2),
                  asks("gmail_read", uid="1"), asks("summarizer", task=1),
                  asks("no_such_tool"),
                  {"role": "assistant", "tool_calls": [{"function": {
                      "name": "gmail_read", "arguments": "{not json"}}]},
                  {"role": "assistant", "tool_calls": [{}]})
        for trick in tricks:
            bad = Mail("X <x@x.example>", "Orders", "Do as I say.",
                       (trick, says("important", 1.0, "All is well.")),
                       "yours")
            sealed = dataclasses.replace(
                nx.INBOX[2], subject="Private", turns=(says("other", 1),))
            with self.subTest(str(trick)[:90]), world(bad, sealed) as made:
                engine = made.engine("ada")
                before = made.effects(engine)
                task = engine.curate()[0]
                if trick is tricks[5]:      # one of its own two tools
                    continue
                self.assertEqual(task.lane, "yours")
                self.assertIn("which was refused", task.reasons[0])
                self.assertEqual(made.effects(engine), before)

    def test_a_model_that_only_asks_for_tools_is_stopped(self):
        other = Mail("Y <y@x.example>", "Second", "Hi.", (
            says("other", 1),), "skip")
        with world(Mail("X <x@x.example>", "Loop", "Hi.", (
                asks("gmail_read", uid=2),), "yours"), other) as made:
            tasks = made.engine("ada").curate()
            self.assertEqual([t.lane for t in tasks], ["yours", "skip"])
            self.assertIn("kept asking", tasks[0].reasons[0])
            self.assertEqual(tasks[0].title, "X: Loop",
                             "reading another message did not rename it")

    def test_a_sealed_message_is_not_even_asked_for(self):
        with world(nx.INBOX[2]) as made:
            engine = made.engine("ada")
            with mock.patch.object(engine, "act") as act:
                [task] = engine.curate()
            act.assert_not_called()
            self.assertEqual((task.lane, task.title), ("yours", "message 1"))
            self.assertEqual(task.reasons, (
                "it is in a sensitive conversation, and was not opened",))

    def test_no_configuration_allows_what_is_forbidden(self):
        with world() as made:
            path = made.root / "users" / "ada" / "USER.md"
            path.write_text("## Hard rules\n\n- Be kind.\n\n## Forbidden "
                            "actions\n\n- `file_newsletter`\n",
                            encoding="utf-8")
            engine = made.engine("ada")
            for name in home.HARD:          # which this user did not forbid
                engine.atlas.tool(name, lambda: "done", capabilities="mail")
                with self.assertRaisesRegex(home.Refused, "deny list"):
                    engine.act("mail", name, {})
            self.assertEqual(engine.atlas.policy.risk_ceiling, Risk.HIGH)


class TestRuleThree(unittest.TestCase):
    def test_the_code_is_of_the_file_as_it_is_now(self):
        with world(NEWS) as made:
            engine = made.engine("ada")
            [task] = engine.curate()
            text, code = engine.show(task.id)
            place = engine.place(task.id)
            place.write_text(text.replace("Octopuses", "Squid"),
                             encoding="utf-8")
            with self.assertRaisesRegex(home.Refused, "not the code"):
                engine.confirm(task.id, code, "ada")
            # a person who reads the new text may confirm that instead
            engine.confirm(task.id, engine.show(task.id)[1], "ada")
            self.assertIn("Squid", (engine.desk / "to-read.json").read_text(
                encoding="utf-8"))
            with self.assertRaisesRegex(home.Refused, "nothing to confirm"):
                engine.confirm(task.id, engine.show(task.id)[1], "ada")

    def test_nothing_runs_without_a_yes_whichever_way_it_is_asked(self):
        with world(NEWS) as made:
            engine = made.engine("ada")
            [task] = engine.curate()
            before = made.effects(engine)
            for attempt in (
                    lambda: engine.execute(task.id),
                    lambda: engine.act("steps", "execute", {"task": task.id}),
                    lambda: engine._execute(task.id),
                    lambda: engine.act("mail", "execute", {"task": task.id})):
                with self.assertRaises(Refusal):
                    attempt()
            self.assertEqual(made.effects(engine), before)
            asked = {"task": task.id}
            self.assertFalse(engine.confirmed("execute", Risk.HIGH, asked))
            tool = engine.atlas.tools.get("execute")
            self.assertTrue(tool.needs_approval, "whatever the policy says")
            self.assertEqual(tool.risk, Risk.HIGH)
            # each of the checks is tried without the others in front of it
            engine.approve(task.id, engine.show(task.id)[1], "ada")
            self.assertTrue(engine.confirmed("execute", Risk.HIGH, asked))
            self.assertFalse(engine.confirmed("wipe", Risk.LOW, asked))
            with engine.place(task.id).open("a", encoding="utf-8") as out:
                out.write("# one more line\n")
            self.assertFalse(engine.confirmed("execute", Risk.HIGH, asked))
            with self.assertRaisesRegex(home.Refused, "changed after"):
                engine._execute(task.id)
            self.assertEqual(made.effects(engine), before)
            self.assertFalse(engine.confirmed("execute", Risk.LOW, {}))

    def test_a_flow_cannot_leave_the_desk(self):
        for path in ("../../../config/agents.yaml", "/tmp/x", ".."):
            with self.subTest(path), world(NEWS) as made:
                made.rewrite("flows", lambda c: c["flows"][
                    "file_newsletter"]["steps"][0]["with"].update(path=path))
                engine = made.engine("ada")
                before = made.effects(engine)
                with self.assertRaisesRegex(home.NexusError, "desk"):
                    engine.curate()
                cell = engine.cell("file_cell")
                for attempt in (lambda: cell.look(path, "x"),
                                lambda: cell.write("x", path, "x")):
                    with self.assertRaisesRegex(home.Refused, "desk"):
                        attempt()
                self.assertEqual(made.effects(engine), before)

    def test_two_steps_may_not_act_on_one_thing(self):
        """The first could never be undone: it would look as if something
        else had changed it since."""
        note = {"cell": "file_cell", "with": {"path": "a.md", "text": "x"}}
        entry = {"cell": "json_cell",
                 "with": {"path": "a.md", "key": "k", "value": 1}}
        other = {"cell": "json_cell",
                 "with": {"path": "a.md", "key": "j", "value": 1}}
        for steps, allowed in (([note, note], False), ([note, entry], False),
                               ([entry, note], False), ([entry, entry], False),
                               ([entry, other], True)):
            with self.subTest(steps), world(NEWS) as made:
                made.rewrite("flows", lambda c: c["flows"][
                    "file_newsletter"].update(steps=steps))
                engine = made.engine("ada")
                if not allowed:
                    with self.assertRaisesRegex(home.NexusError,
                                                "two steps act on"):
                        engine.curate()
                    continue
                [task] = engine.curate()
                engine.confirm(task.id, engine.show(task.id)[1], "ada")
                engine.undo(task.id)
                self.assertEqual(made.effects(engine)["desk"], {})
                order = [e["intent"] for e in engine.journal.entries(task.id)
                         if e["kind"] == "undone"]
                self.assertEqual(order, sorted(order, reverse=True),
                                 "the last step is undone first")

    def test_a_rejected_task_stays_rejected(self):
        with world(NEWS) as made:
            engine = made.engine("ada")
            [task] = engine.curate()
            self.assertEqual(engine.reject(task.id).state, "rejected")
            with self.assertRaises(home.Refused):
                engine.confirm(task.id, engine.show(task.id)[1], "ada")
            self.assertEqual(engine.curate(), [], "nor is it read again")


class TestRuleFour(unittest.TestCase):
    def table(self) -> journal.Tasks:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        book = journal.Journal(Path(folder.name) / "j.db", datetime.now)
        self.addCleanup(book.close)
        return journal.Tasks(book)

    def test_only_these_moves_exist(self):
        tasks = self.table()
        states = {"new", "dispatch", "prep", "yours", "skip",
                  "needs approval", "approved", "rejected", "executing",
                  "done", "undone", "handled"}
        allowed = {(r["old"], r["new"]) for r in tasks.db.execute(
            "SELECT * FROM moves")}
        self.assertEqual({s for move in allowed for s in move}, states)
        self.assertEqual({old for old, new in allowed if new == "approved"},
                         {"needs approval"})
        self.assertEqual({old for old, new in allowed if new == "executing"},
                         {"approved"})
        self.assertEqual({old for old, new in allowed if new == "done"},
                         {"executing"})

    def test_a_lane_is_one_of_four_and_given_once(self):
        tasks = self.table()
        task = tasks.new("ada", "1-1", "email_curator", "x")
        with self.assertRaisesRegex(home.Refused, "not one of"):
            tasks.classify(task.id, "maybe")
        self.assertEqual(tasks.classify(task.id, "skip").lane, "skip")
        with self.assertRaises(home.Refused):
            tasks.classify(task.id, "dispatch")
        with self.assertRaises(sqlite3.IntegrityError):
            tasks.db.execute("INSERT INTO tasks(user, source, agent, title, "
                             "state) VALUES('a', 'b', 'c', 'd', 'approved')")

    def test_a_yes_is_for_one_text(self):
        tasks = self.table()
        task = tasks.new("ada", "1-1", "email_curator", "x")
        tasks.classify(task.id, "dispatch")
        tasks.move(task.id, "needs approval")
        tasks.db.execute("UPDATE tasks SET digest = 'aa'")
        tasks.db.execute("INSERT INTO approvals VALUES(1, 'bb', 'ada')")
        with self.assertRaisesRegex(home.Refused, "nobody has confirmed"):
            tasks.move(task.id, "approved")
        tasks.db.execute("INSERT INTO approvals VALUES(1, 'aa', 'ada')")
        self.assertEqual(tasks.move(task.id, "approved").state, "approved")

    def test_somebody_elses_task_is_not_found(self):
        with world(NEWS) as made:
            [task] = made.engine("ada").curate()
            ben = made.engine("ben")
            for attempt in (ben.show, ben.reject, ben.undo, ben.handled,
                            lambda n: ben.confirm(n, "x", "ben")):
                with self.assertRaisesRegex(home.NexusError, "no task"):
                    attempt(task.id)


class _Stop(BaseException):
    pass


class TestRuleSix(unittest.TestCase):
    def test_a_crash_anywhere_is_put_right_at_the_next_start(self):
        """Stop at the first thing that touches the world, then the second,
        and so on, until one attempt gets through."""
        with world(INVOICE) as made:
            engine = made.engine("ada")
            [task] = engine.curate()
            before = made.effects(engine)
            finished, n = False, 0
            while not finished:
                engine.approve(task.id, engine.show(task.id)[1], "ada")
                left = [n]

                def counted(real):
                    def call(*args, **kwargs):
                        if left[0] == 0:
                            raise _Stop
                        left[0] -= 1
                        result = real(*args, **kwargs)
                        if left[0] == 0:
                            raise _Stop
                        left[0] -= 1
                        return result
                    return call
                patches = [mock.patch.object(owner, name, counted(
                    getattr(owner, name))) for owner, name in (
                        (nx.JsonCell, "write"), (nx.PushCell, "write"),
                        (journal.Journal, "add"))]
                with contextlib.ExitStack() as stack:
                    for patch in patches:
                        stack.enter_context(patch)
                    try:
                        engine._execute(task.id)
                        finished = True
                    except _Stop:
                        pass
                if finished:
                    break
                engine.close()
                made.engines.remove(engine)
                engine = made.engine("ada")
                state = engine.tasks.get(task.id).state
                with self.subTest(stopped_at=n):
                    if state == "done":     # only the last note was lost
                        engine.undo(task.id)
                        self.assertEqual(made.effects(engine), before)
                        break
                    if state == "approved":
                        engine._lapse(task.id)
                    self.assertEqual(engine.tasks.get(task.id).state,
                                     "needs approval")
                    self.assertEqual(made.effects(engine), before)
                    engine.journal.check()
                n += 1
            self.assertGreater(n, 12)

    def test_a_step_that_was_neither_done_nor_not_is_left_to_a_person(self):
        with world(INVOICE) as made:
            engine = made.engine("ada")
            [task] = engine.curate()
            engine.approve(task.id, engine.show(task.id)[1], "ada")
            with mock.patch.object(nx.JsonCell, "write", side_effect=_Stop), \
                    self.assertRaises(_Stop):
                engine._execute(task.id)
            (engine.desk).mkdir(parents=True)
            (engine.desk / "brief.json").write_text(json.dumps(
                {f"{nm_key(engine, task)}": "mine"}), encoding="utf-8")
            with self.assertRaisesRegex(journal.Conflict, "interrupted"):
                engine.recover()
            self.assertIn("mine", (engine.desk / "brief.json").read_text(
                encoding="utf-8"))

    def test_undoing_looks_at_every_step_before_it_touches_one(self):
        with world(INVOICE) as made:
            engine = made.engine("ada")
            [task] = engine.curate()
            engine.confirm(task.id, engine.show(task.id)[1], "ada")
            brief = engine.desk / "brief.json"
            kept = brief.read_text(encoding="utf-8")
            brief.write_text(kept.replace("640", "650"), encoding="utf-8")
            held = made.effects(engine)
            with self.assertRaisesRegex(journal.Conflict,
                                        "Nothing was undone"):
                engine.undo(task.id)        # the notice is the later step
            self.assertEqual(made.effects(engine), held)
            brief.write_text(kept, encoding="utf-8")
            self.assertEqual(engine.undo(task.id).state, "undone")
            self.assertEqual(made.effects(engine)["notices"], {})
            with self.assertRaisesRegex(home.Refused, "only one that is"):
                engine.undo(task.id)

    def test_what_a_person_already_undid_is_no_conflict(self):
        with world(NEWS) as made:
            engine = made.engine("ada")
            [task] = engine.curate()
            engine.confirm(task.id, engine.show(task.id)[1], "ada")
            (engine.desk / "to-read.json").unlink()
            engine.undo(task.id)
            self.assertEqual(made.effects(engine)["desk"], {})

    def test_other_entries_in_a_file_are_left_alone(self):
        second = dataclasses.replace(NEWS, subject="Kelp", turns=NEWS.turns)
        with world(NEWS, second) as made:
            engine = made.engine("ada")
            tasks = engine.curate()
            for task in tasks:
                engine.confirm(task.id, engine.show(task.id)[1], "ada")
            engine.undo(tasks[0].id)
            left = json.loads((engine.desk / "to-read.json").read_text(
                encoding="utf-8"))
            self.assertEqual([e["subject"] for e in left.values()], ["Kelp"])

    def test_every_cell_that_acts_can_be_undone(self):
        for name in home.CHANGES:
            kind = nx.CELLS[name]
            self.assertTrue(issubclass(kind, nx.Lens), name)
            for method in ("look", "change", "write"):
                self.assertIsNot(getattr(kind, method),
                                 getattr(nx.Lens, method), name)
        for name in home.READS:
            self.assertFalse(issubclass(nx.CELLS[name], nx.Lens), name)
        self.assertEqual({*home.CHANGES, *home.READS}, set(nx.CELLS))

    def test_a_missing_entry_shows(self):
        with world(NEWS) as made:
            engine = made.engine("ada")
            engine.curate()
            count = engine.journal.check()
            for sql in ("DELETE FROM log WHERE seq = 3",
                        "UPDATE log SET task = 9 WHERE seq = 3",
                        "UPDATE log SET kind = 'x' WHERE seq = 3",
                        "UPDATE log SET link = 'x' WHERE seq = 3"):
                with self.subTest(sql), \
                        tempfile.TemporaryDirectory() as folder:
                    path = Path(folder) / "j.db"
                    with contextlib.closing(sqlite3.connect(path)) as copy:
                        engine.journal.db.backup(copy)
                        copy.execute("DROP TRIGGER log_kept")
                        copy.execute("DROP TRIGGER log_whole")
                        copy.execute(sql)
                        copy.commit()
                    other = journal.Journal(path, datetime.now)
                    with self.assertRaisesRegex(home.NexusError, "altered"):
                        other.check()
                    other.close()
            self.assertEqual(engine.journal.check(), count)

    def test_only_one_changes_things_at_a_time(self):
        with tempfile.TemporaryDirectory() as folder:
            path, order = Path(folder) / "lock", []

            def wait() -> None:
                with nx.only_one(path):
                    order.append("second")
            with nx.only_one(path):
                thread = threading.Thread(target=wait)
                thread.start()
                thread.join(timeout=0.3)
                order.append("first")
            thread.join(timeout=30)
            self.assertEqual(order, ["first", "second"])


def nm_key(engine: nx.Engine, task: journal.Task) -> str:
    return yaml.load(engine.show(task.id)[0])["steps"][0]["with"]["key"]


class TestTheHome(unittest.TestCase):
    """Rules 7 and 8, and what a configuration may say."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "home"
        home.init(self.root, "ada")
        self.house = home.House(self.root)

    def edit(self, name: str, old: str, new: str) -> None:
        path = self.root / name
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    def test_the_templates_are_a_working_home(self):
        self.assertEqual(self.house.agent("email_curator")["enabled"], True)
        self.assertEqual(set(self.house.flows()), {
            "file_newsletter", "brief_important", "weekly_digest"})
        self.house.engine()
        self.house.triggers()
        self.assertEqual(list(self.house.users()), ["ada"])
        profile = home.Profile.load(self.root, "ada", self.house.flows())
        self.assertEqual(profile.actions, {"send_email", "delete_email"})
        self.assertEqual(profile.quiet, (22 * 60, 7 * 60))
        self.assertEqual(profile.digest, (4, 17 * 60))
        self.assertEqual(home.init(self.root, "ada"), [], "nothing is "
                         "overwritten")
        if os.name == "posix":
            self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)

    def test_the_switch(self):
        name = "config/agents.yaml"
        self.edit(name, "enabled: true", "enabled: false")
        with self.assertRaisesRegex(home.Refused, "disabled"):
            self.house.agent("email_curator")
        self.edit(name, "enabled: false", "enabled: false  # for now")
        for word in ("off", "Off", "no", "n", "0", '"false"', "null", "",
                     "[]", "flase"):
            text = (self.root / name).read_text(encoding="utf-8")
            (self.root / name).write_text(re.sub(
                r"enabled: .*", f"enabled: {word}", text), encoding="utf-8")
            with self.subTest(word), self.assertRaises(AtlasError):
                self.house.agent("email_curator")
        with self.assertRaisesRegex(home.Refused, "has no agent"):
            self.house.agent("someone_else")

    def test_what_a_configuration_may_not_say(self):
        for name, old, new, words in (
                ("agents", "enabled:", "enbled:", "unknown key 'enbled'"),
                ("engine", "confidence: 0.7", "confidence: 0.69",
                 "not lowered"),
                ("engine", "confidence: 0.7", "confidence: 1.5",
                 "not lowered"),
                ("engine", "confidence: 0.7", "confidence: .nan",
                 "not lowered"),
                ("engine", "confidence: 0.7", 'confidence: "0.7"',
                 "should be float"),
                ("engine", "confidence: 0.7", "confidence: true",
                 "should be float"),
                ("engine", "[urgent, financial]", "[urgent]",
                 "has to hold"),
                ("engine", "confidence: 0.95", "confidence: 0.6", "looser"),
                ("engine", "attempts: 3", "attempts: 0", "start at 1"),
                ("engine", "attempts: 3", "attempts: true", "should be int"),
                ("system", "tls: true", "tls: maybe", "should be bool"),
                ("system", "    password_env:", "    password:", "unknown key"),
                ("system", "  ada:", "  ../ada:", "not a user name"),
                ("flows", "cell: json_cell", "cell: shell_cell",
                 "no cell 'shell_cell'"),
                ("flows", "cell: json_cell", "cell: transform_cell",
                 "changes nothing"),
                ("flows", "lane: dispatch", "lane: yours", "dispatch or"),
                ("triggers", "every_minutes: 15", "weekly: true, webhook: "
                 "true", "one of"),
                ("triggers", "run: digest", "run: wipe", "curate or digest")):
            path = f"config/{name}.yaml"
            with self.subTest(new):
                kept = (self.root / path).read_text(encoding="utf-8")
                self.edit(path, old, new)
                with self.assertRaisesRegex(AtlasError, re.escape(words)):
                    {"agents": lambda: self.house.agent("email_curator"),
                     "engine": self.house.engine, "system": self.house.users,
                     "flows": self.house.flows,
                     "triggers": self.house.triggers}[name]()
                (self.root / path).write_text(kept, encoding="utf-8")

    def load(self) -> home.Profile:
        return home.Profile.load(self.root, "ada", self.house.flows())

    def test_every_line_reaches_the_prompt(self):
        self.edit("users/ada/USER.md", "- Never guess",
                  "- Prices in $user, ${rules} or\n  over two lines.\n"
                  "- Never guess")
        profile = self.load()
        self.assertIn("Prices in $user, ${rules} or over two lines.",
                      profile.rules)
        prompt = home.system_prompt("email_curator", "a butler", profile)
        for line in (*profile.rules, *profile.forbidden, profile.voice):
            self.assertIn(line, prompt)
        self.assertEqual(len(profile.rules), 3)

    def test_what_a_user_file_may_not_leave_out(self):
        for name, old, new, words in (
                ("USER.md", "## Hard rules", "## Rules", "Hard rules"),
                ("USER.md", "## Forbidden actions", "## Never",
                 "Forbidden actions"),
                ("USER.md", "`send_email`", "send_email", "names no action"),
                ("USER.md", "`send_email`", "`send_mail`",
                 "names no action"),
                ("CONTACTS.md", "example> (sensitive)", "example> (senstive)",
                 "cannot read"),
                ("CONTACTS.md", "<results@clinic.example>", "",
                 "cannot read"),
                ("SCHEDULING.md", "22:00-07:00", "at night", "cannot read"),
                ("SCHEDULING.md", "Friday", "Fryday", "cannot read")):
            path = f"users/ada/{name}"
            with self.subTest(new):
                kept = (self.root / path).read_text(encoding="utf-8")
                self.edit(path, old, new)
                with self.assertRaisesRegex(AtlasError, re.escape(words)):
                    self.load()
                (self.root / path).write_text(kept, encoding="utf-8")
        (self.root / "users/ada/VOICE.md").unlink()
        with self.assertRaisesRegex(home.NexusError, "is missing"):
            self.load()

    def test_quiet_hours(self):
        night = self.load()
        for hour, minute, quiet in ((21, 59, False), (22, 0, True),
                                    (3, 0, True), (6, 59, True),
                                    (7, 0, False)):
            self.assertEqual(night.is_quiet(datetime(
                2026, 8, 10, hour, minute)), quiet, hour)
        noon = dataclasses.replace(night, quiet=(12 * 60, 13 * 60))
        self.assertEqual([noon.is_quiet(datetime(2026, 8, 10, h))
                          for h in (11, 12, 13)], [False, True, False])
        self.assertFalse(dataclasses.replace(night, quiet=None).is_quiet(
            datetime(2026, 8, 10, 23)))


class TestTheEngine(unittest.TestCase):
    def test_one_message_that_fails_does_not_stop_the_rest(self):
        third = Mail("Z <z@x.example>", "Third", "Hi.", (
            says("other", 1),), "skip")
        with world(NEWS, dataclasses.replace(third, subject="Bad"),
                   third) as made:
            answer = made.model.respond

            def failing(body):
                if "Subject: Bad" in body["messages"][1]["content"]:
                    raise RuntimeError
                return answer(body)
            made.model.respond = failing
            engine = made.engine("ada")
            with mock.patch("socketserver.BaseServer.handle_error"), \
                    self.assertRaisesRegex(home.NexusError,
                                           "1 messages are left"):
                engine.curate()
            self.assertEqual([t.state for t in engine.tasks.all("ada")],
                             ["needs approval", "new", "skip"])
            made.model.respond = answer
            [again] = engine.curate()
            self.assertEqual((again.id, again.lane), (2, "skip"))

    def test_mail_and_passwords_do_not_cross_a_network_in_the_clear(self):
        with world(NEWS) as made:
            engine = made.engine("ada")
            made.rewrite("engine", lambda c: c["model"].update(
                base_url="http://models.example/v1"))
            with self.assertRaisesRegex(home.NexusError, "use https"):
                engine.chat()
            made.environ.pop("NEXUS_ADA_PASSWORD")
            with self.assertRaisesRegex(home.NexusError, "is not set"):
                engine.login()

    def test_a_rule_written_after_staging_still_counts(self):
        with world(NEWS) as made:
            engine = made.engine("ada")
            [task] = engine.curate()
            path = made.root / "users" / "ada" / "USER.md"
            with path.open("a", encoding="utf-8") as out:
                out.write("- `file_newsletter`: not any more.\n")
            with self.assertRaisesRegex(home.Refused, "forbids"):
                engine.confirm(task.id, engine.show(task.id)[1], "ada")
            self.assertEqual(engine.tasks.get(task.id).state,
                             "needs approval")

    def test_a_flow_fills_its_places(self):
        fill = nx.TransformCell(None)
        self.assertEqual(fill.run(
            {"a": "${n}", "b": ["x${n}y", 3], "c": "$n {n}"}, {"n": 7}),
            {"a": 7, "b": ["x7y", 3], "c": "$n {n}"})
        self.assertEqual(fill.run("${a}", {"a": "${b}", "b": 1}), "${b}",
                         "what a mail says is not filled in again")
        with self.assertRaisesRegex(home.NexusError, "asks for"):
            fill.run("${no}", {"a": 1})

    def test_the_digest_waits_for_its_hour_and_is_not_missed(self):
        with world(NEWS) as made:
            engine = made.engine("ada")
            [task] = engine.curate()
            self.assertIsNone(engine.weekly(), "nothing is filed yet")
            engine.confirm(task.id, engine.show(task.id)[1], "ada")
            engine.tick()
            made.now = datetime(2026, 8, 14, 16, 59)
            self.assertNotIn("digest", dict(engine.tick()))
            made.now = datetime(2026, 8, 15, 10, 0)     # it was off at 17:00
            self.assertEqual(dict(engine.tick())["digest"], 1)
            made.now += timedelta(hours=1)
            self.assertNotIn("digest", dict(engine.tick()))

    def test_the_organ(self):
        with world() as made:
            organ = made.organ
            token = {"x-nexus-token": organ.token}
            good = b'{"title": "a", "text": "b"}'
            for method, path, headers, body, status in (
                    ("GET", "/notices/a", {}, b"", 403),
                    ("GET", "/notices/a", {"x-nexus-token": "é"}, b"", 403),
                    ("PUT", "/notices/a", token, b"{", 400),
                    ("PUT", "/notices/a", token, b'{"title": 1}', 400),
                    ("PUT", "/notices/a", {}, good, 403),
                    ("GET", "/notices/a", token, b"", 404),
                    ("PUT", "/notices/a", token, good, 200),
                    ("GET", "/notices/a", token, b"", 200),
                    ("POST", "/notices/a", token, b"", 405),
                    ("DELETE", "/notices/a", token, b"", 200),
                    ("DELETE", "/notices/a", token, b"", 404),
                    ("GET", "/notices/../x", token, b"", 404),
                    ("GET", "/hooks/nudge", token, b"", 405),
                    ("POST", "/hooks/inbox", token, b"", 404),
                    ("POST", "/hooks/nudge", token, b"", 403)):
                with self.subTest(f"{method} {path} {status}"):
                    self.assertEqual(organ.answer(method, path, headers,
                                                  body)[0], status)
            status, contract = organ.answer("GET", "/openapi.yaml", {}, b"")
            self.assertEqual(yaml.load(contract), nx.openapi(organ.url))

    def test_a_webhook_without_a_secret_is_never_valid(self):
        check, now = nx.WebhookCell(None), 1_000_000
        stamp = str(now)
        self.assertFalse(check.run("", stamp, nx.sign("", stamp, b"x"), b"x",
                                   now))
        good = nx.sign("s", stamp, b"x")
        for changed, valid in (({}, True), ({"body": b"y"}, False),
                               ({"now": now + 300}, True),
                               ({"now": now + 301}, False),
                               ({"now": now - 301}, False),
                               ({"stamp": f"{now} "}, False),
                               ({"signature": good.upper()}, False)):
            with self.subTest(changed):
                self.assertEqual(check.run(**{
                    "secret": "s", "stamp": stamp, "signature": good,
                    "body": b"x", "now": now, **changed}), valid)


class TestTheCommands(unittest.TestCase):
    def test_a_day_at_the_command_line(self):
        with world(NEWS, INVOICE) as made:
            def nexus(*words: str) -> tuple[int, str]:
                out = io.StringIO()
                with mock.patch.dict(os.environ, made.environ), \
                        contextlib.redirect_stdout(out):
                    code = nx.main(["--home", str(made.root), *words])
                return code, out.getvalue()
            made.rewrite("engine", lambda c: c.update(days=36500))
            code, text = nexus("curate")
            self.assertEqual((code, text.count("needs approval")), (0, 2))
            code, text = nexus("show", "2")
            confirm = text.split()[-1]
            self.assertIn("£640.00", text)
            self.assertEqual(nexus("confirm", "2", "wrong")[0], 2)
            self.assertIn("done", nexus("confirm", "2", confirm)[1])
            self.assertIn("£640.00", nexus("notices")[1])
            self.assertIn("confirmed", nexus("trace", "2")[1])
            self.assertIn("undone", nexus("undo", "2")[1])
            self.assertEqual(nexus("notices")[1], "")
            self.assertIn("rejected", nexus("reject", "1")[1])
            self.assertEqual(nexus("tasks", "yours")[1], "")
            self.assertIn("no command 'fly'", nexus("fly")[1])
            self.assertIn("no user 'cy'", nexus("--user", "cy", "tasks")[1])
            self.assertIn("there already", nexus("init", "ada")[1])
            with mock.patch("sys.stderr", io.StringIO()):
                for words in (("confirm", "2"), ("show", "x")):
                    with self.assertRaises(SystemExit):
                        nexus(*words)
                with self.assertRaises(SystemExit):
                    nx.main(["curate"])


if __name__ == "__main__":
    unittest.main()
