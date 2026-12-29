"""Reading what ChatGPT, Claude and DeepSeek give people of their chats."""

from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from atlas.systems import recollect_files as files
from atlas.systems.recollect_show import (ANSWERED_BEFORE, CHATS, archive,
                                          exports, write_sample)

AT = 1_790_000_000.0


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def read(self, content, name: str = "conversations.json"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content), encoding="utf-8")
        reading = files.Reading(path)
        return list(reading), reading


def node(ident, parent, children, role, text, **more):
    content = more.pop("content", {"content_type": "text", "parts": [text]})
    return {"id": ident, "parent": parent, "children": children, "message": {
        "author": {"role": role}, "create_time": more.pop("at", AT),
        "content": content, **more}}


def chatgpt(*nodes, **more):
    return {"title": "A chat", "conversation_id": "c1",
            "mapping": {n["id"]: n for n in nodes}, **more}


class TestTheSample(Case):
    def test_every_chat_comes_out_as_it_went_in(self):
        found = {}
        for path in write_sample(self.root):
            reading = files.Reading(path)
            for chat in reading:
                found[chat.title] = chat
            self.assertEqual(reading.faults, [])
        self.assertEqual(len(found), len(CHATS))
        for source, day, title, said in CHATS:
            chat = found[title]
            self.assertEqual(chat.source, source)
            self.assertEqual([t.me for t in chat.turns],
                             [n % 2 == 0 for n in range(len(said))])
            for turn, text in zip(chat.turns, said):
                self.assertIn(text.split("{key}")[0], turn.text)
                self.assertNotIn("Let me think", turn.text)
            self.assertAlmostEqual(chat.began, files.when(f"{day}T11:00:00Z"),
                                   delta=1)

    def test_the_answer_that_was_replaced_is_said_and_not_taken(self):
        self.assertIn(ANSWERED_BEFORE, json.dumps(exports()))
        chat = next(c for p in write_sample(self.root)
                    for c in files.Reading(p) if "Tomatoes" in c.title)
        self.assertEqual(chat.flags, ["other branches hold 1 more turns"])
        self.assertNotIn(ANSWERED_BEFORE, [t.text for t in chat.turns])
        self.assertEqual(chat.confidence, 1.0)

    def test_an_unpacked_export_is_read_like_the_packed_one(self):
        path = self.root / "claude.zip"
        path.write_bytes(archive(exports()["claude-export.zip"]))
        with zipfile.ZipFile(path) as packed:
            packed.extractall(self.root / "open")
        self.assertEqual([c.title for c in files.Reading(path)],
                         [c.title for c in files.Reading(self.root / "open")])


class TestChatGPT(Case):
    def test_what_nobody_said_is_left_out(self):
        rows = [
            node("a", None, ["b"], "user", "About me", content={
                "content_type": "user_editable_context", "parts": ["me"]}),
            node("b", "a", ["c"], "user", "hidden", metadata={
                "is_visually_hidden_from_conversation": True}),
            node("c", "b", ["d"], "user", "Where is it?"),
            node("d", "c", ["e"], "assistant", "search()",
                 recipient="browser"),
            node("e", "d", ["f"], "tool", "a page"),
            node("f", "e", ["g"], "assistant", "", content={
                "content_type": "thoughts", "thoughts": []}),
            node("g", "f", [], "assistant",
                 "In Bodo.\ue200cite\ue202turn0search1\ue201")]
        (chat,), _ = self.read([chatgpt(*rows, current_node="g")])
        self.assertEqual([t.text for t in chat.turns],
                         ["Where is it?", "In Bodo."])
        self.assertEqual(chat.flags, [])

    def test_a_picture_and_what_was_spoken(self):
        parts = [{"content_type": "image_asset_pointer", "asset_pointer": "x"},
                 {"content_type": "audio_transcription", "text": "Hello"},
                 "and this"]
        (chat,), _ = self.read([chatgpt(node("a", None, [], "user", "", content={
            "content_type": "multimodal_text", "parts": parts},
            metadata={"attachments": [{"name": "a.pdf"}, {"id": "x"}]}),
            current_node="a")])
        self.assertEqual(chat.turns[0].text, "Hello\n\nand this\n\n[a.pdf]")

    def test_without_a_current_node_the_newest_end_is_taken(self):
        rows = [node("a", None, ["b", "c"], "user", "Q"),
                node("b", "a", [], "assistant", "old", at=AT + 1),
                node("c", "a", [], "assistant", "new", at=AT + 9)]
        (chat,), _ = self.read([chatgpt(*rows)])
        self.assertEqual([t.text for t in chat.turns], ["Q", "new"])

    def test_a_circle_ends(self):
        rows = [node("a", "b", ["b"], "user", "Q"),
                node("b", "a", ["a"], "assistant", "A")]
        (chat,), _ = self.read([chatgpt(*rows, current_node="b")])
        self.assertEqual(len(chat.turns), 2)

    def test_split_files_are_read_in_order_and_others_are_not(self):
        path = self.root / "x.zip"
        path.write_bytes(archive({
            f"export/conversations-00{n}.json": [chatgpt(
                node("a", None, [], "user", f"Q{n}"), current_node="a")]
            for n in (1, 0)} | {"export/shared_conversations.json": [{}],
                                "export/user.json": {"email": "x"}}))
        reading = files.Reading(path)
        self.assertEqual([c.turns[0].text for c in reading], ["Q0", "Q1"])
        self.assertEqual(reading.faults, [])


class TestClaude(Case):
    def test_text_files_and_thoughts(self):
        rows = [{"sender": "human", "text": "old", "created_at":
                 "2026-03-01T10:00:00.12Z", "content": [
                     {"type": "text", "text": "One"},
                     {"type": "text", "text": "two"}],
                 "attachments": [{"file_name": "a.txt",
                                  "extracted_content": "inside"}]},
                {"sender": "assistant", "text": "Only here", "created_at":
                 "2026-03-01T10:00:01Z", "content": [
                     {"type": "thinking", "thinking": "secret"},
                     {"type": "tool_use", "name": "x"}]}]
        (chat,), _ = self.read([{"uuid": "u", "name": "", "chat_messages":
                                 rows}])
        self.assertEqual([t.text for t in chat.turns],
                         ["One\n\ntwo\n\n[a.txt]\ninside", "Only here"])
        self.assertTrue(chat.untitled)
        self.assertAlmostEqual(chat.turns[0].at % 60, .12, places=3)


class TestDeepSeek(Case):
    def test_the_newest_end_is_taken_if_none_is_named(self):
        def said(n, parent, role, *pieces):
            return {"id": n, "parent_id": parent, "role": role,
                    "inserted_at": "2026-03-01T10:00:00+08:00", "fragments": [
                        dict(zip(("type", "content"), p)) for p in pieces]}
        item = {"id": "d", "title": None, "current_message_id": None,
                "messages": [
                    said(1, None, "USER", ("REQUEST", "Q")),
                    said(2, 1, "ASSISTANT", ("RESPONSE", "first")),
                    said(3, 1, "ASSISTANT", ("THINK", "hm"),
                         ("TOOL_SEARCH", "x"), ("RESPONSE", "second"),
                         ("TIP", "no"))]}
        item["messages"][0]["fragments"].append(
            {"type": "FILE", "files": [{"file_name": "plan.pdf"}]})
        (chat,), _ = self.read(item, "chat_sessions/d.json")
        self.assertEqual([t.text for t in chat.turns],
                         ["Q\n\n[plan.pdf]", "second"])
        self.assertEqual(chat.flags, ["other branches hold 1 more turns"])
        self.assertEqual(chat.began, files.when("2026-03-01T02:00:00Z"))

    def test_the_file_before_that(self):
        def one(ident, parent, children, **message):
            return {"id": ident, "parent": parent, "children": children,
                    "message": message and {
                        "inserted_at": "2025-03-01T10:00:00Z", **message}}
        item = {"id": "o", "title": "Old", "mapping": {
            "root": {**one("root", None, ["1"]), "message": None},
            "1": one("1", "root", ["2"], fragments=[
                {"type": "REQUEST", "content": "Q"}]),
            "2": one("2", "1", ["3"], fragments=[
                {"type": "THINK", "content": "hm"},
                {"type": "RESPONSE", "content": "A"}]),
            "3": one("3", "2", [], role="USER", content="older still")}}
        (chat,), _ = self.read([item])
        self.assertEqual([(t.me, t.text) for t in chat.turns],
                         [(True, "Q"), (False, "A"), (True, "older still")])
        self.assertEqual(chat.source, "deepseek")


class TestOthers(Case):
    def test_notes_in_a_folder(self):
        notes = self.root / "notes"
        (notes / ".trash").mkdir(parents=True)
        (notes / ".trash" / "gone.md").write_text("gone")
        (notes / "a.md").write_text("# The boat\nIt is blue.")
        (notes / "b.txt").write_text("plain")
        (notes / "c.png").write_bytes(b"\x89PNG")
        found = list(files.Reading(notes))
        self.assertEqual([c.title for c in found], ["The boat", "b.txt"])
        self.assertTrue(all(c.source == "note" and c.turns[0].me
                            for c in found))

    def test_a_list_of_role_and_content(self):
        (chat,), _ = self.read([{"role": "system", "content": "be nice"},
                                {"role": "user", "content": "Q"},
                                {"role": "assistant", "content": "A"}])
        self.assertEqual([t.me for t in chat.turns], [True, False])
        self.assertEqual(chat.flags, ["2 turns have no time"])
        self.assertLess(chat.confidence, .7)

    def test_what_cannot_be_read_is_said_and_the_rest_is_read(self):
        good = chatgpt(node("a", None, [], "user", "Q"), current_node="a")
        found, reading = self.read([{"something": 1}, {
            "mapping": {}, "title": "empty"}, good, 7, {
                "uuid": "u", "chat_messages": ["not a dict"]},
            {"mapping": {"a": 5}}])
        self.assertEqual(len(found), 1)
        self.assertEqual(len(reading.faults), 5, reading.faults)

    def test_files_that_are_nothing(self):
        for name, content in (("x.json", b"{\"a\": "), ("y.json", b"\xff\xfe")):
            path = self.root / name
            path.write_bytes(content)
            reading = files.Reading(path)
            self.assertEqual(list(reading), [])
            self.assertEqual(len(reading.faults), 1)
        path = self.root / "z.zip"
        path.write_bytes(archive({"other.json": []}))
        (self.root / "empty").mkdir()
        for missing in (path, self.root / "empty", self.root / "no"):
            with self.assertRaises(files.NotReadable):
                list(files.Reading(missing))

    def test_times_in_every_writing(self):
        same = 1_772_359_200.0
        for value in (same, same * 1000, int(same), "2026-03-01T10:00:00Z",
                      "2026-03-01T18:00:00+08:00",
                      "2026-03-01T10:00:00.000000000Z"):
            self.assertEqual(files.when(value), same, value)
        for value in (None, True, "", "yesterday", 5, -1, float("nan"),
                      float("inf"), 1e300, [], "0001-01-01T00:00:00+10:00"):
            self.assertEqual(files.when(value), 0.0, value)

    def test_a_turn_without_a_time_gets_that_of_the_one_before(self):
        rows = [node("a", None, ["b"], "user", "Q", at=AT),
                node("b", "a", ["c"], "assistant", "A", at=None),
                node("c", "b", [], "user", "", at=AT + 60)]
        (chat,), _ = self.read([chatgpt(*rows, current_node="c")])
        self.assertEqual([t.at for t in chat.turns], [AT, AT])
        self.assertEqual(chat.flags, ["1 turns are empty",
                                      "1 turns have no time"])


if __name__ == "__main__":
    unittest.main()
