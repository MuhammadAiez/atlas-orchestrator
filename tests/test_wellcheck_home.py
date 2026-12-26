"""Home Assistant: its files, its line, and the command that uses both.

``Stand`` answers as Home Assistant 2026.2 was seen to answer, and can also
misbehave. The real one was tried by hand."""

from __future__ import annotations

import base64
import contextlib
import csv
import hashlib
import io
import json
import os
import socket
import sqlite3
import struct
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from atlas.errors import AtlasError, Refusal
from atlas.systems import wellcheck as wc
from atlas.systems import wellcheck_home as wh
from atlas.systems import wellcheck_watch as ww
from atlas.systems.wellcheck_rhythm import Clock, Sign

NOW = time.time()


def stamp(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


class Stand:
    """A home with three sensors and three phones."""

    TOKEN = "let me in"

    def __init__(self) -> None:
        self.states = {
            "binary_sensor.kitchen_motion": ["off", "motion", "Kitchen"],
            "binary_sensor.bath_presence": ["off", "occupancy", "Bath"],
            "binary_sensor.front_door": ["off", "door", "Front door"],
            "binary_sensor.fall": ["off", "problem", "Fall"],
            "input_boolean.pause": ["off", None, "Pause"],
            "sensor.power": ["12", None, "Power"]}
        self.past: dict[str, list] = {}
        self.sent: list = []
        self.asked: list = []
        self.pongs: list = []
        self.lines: list = []
        self.every: list = []
        self.threads: list = []
        self.wrong = ""
        self.lock = threading.Lock()
        self.door = socket.create_server(("127.0.0.1", 0))
        self.door.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        self.url = f"http://127.0.0.1:{self.door.getsockname()[1]}"
        threading.Thread(target=self._serve, daemon=True).start()

    def stop(self) -> None:
        """Each thread closes what it reads from. To close that from here
        would wait for the reader, which Windows does not wake."""
        self.door.close()
        self._end(self.every)
        for thread in self.threads:
            thread.join(5)

    def drop(self) -> None:
        self._end(self.lines)
        self.lines = []

    @staticmethod
    def _end(lines: list) -> None:
        for line in list(lines):
            with contextlib.suppress(OSError):
                line.shutdown(socket.SHUT_RDWR)

    def _serve(self) -> None:
        while True:
            try:
                line, _ = self.door.accept()
            except OSError:
                return
            # as small as on Windows, where who sends before anybody reads
            # waits for ever
            line.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
            self.every.append(line)
            self.threads.append(threading.Thread(
                target=self._talk, args=(line,), daemon=True))
            self.threads[-1].start()

    # -- frames, as the standard has them

    def send(self, line: socket.socket, what: object, kind: int = 1,
             pieces: int = 1) -> None:
        data = what if isinstance(what, bytes) else json.dumps(what).encode()
        size = len(data) // pieces + 1
        parts = [data[n:n + size] for n in range(0, len(data), size)] or [b""]
        out = b""
        for n, part in enumerate(parts):
            head = bytes([(0x80 if n == len(parts) - 1 else 0)
                          | (kind if n == 0 else 0)])
            head += (bytes([len(part)]) if len(part) < 126 else
                     b"\x7e" + struct.pack(">H", len(part))
                     if len(part) < 65536 else
                     b"\x7f" + struct.pack(">Q", len(part)))
            out += head + part
        with self.lock:
            line.sendall(out)

    def _frame(self, file) -> tuple[int, bytes]:
        one, two = file.read(2)
        assert two & 0x80, "a client has to mask"
        size = two & 0x7f
        if size == 126:
            size, = struct.unpack(">H", file.read(2))
        elif size == 127:
            size, = struct.unpack(">Q", file.read(8))
        mask, data = file.read(4), file.read(size)
        return one & 15, bytes(b ^ mask[n % 4] for n, b in enumerate(data))

    def _talk(self, line: socket.socket) -> None:
        with contextlib.suppress(OSError, ValueError, TypeError), line, \
                line.makefile("rb") as file:
            head = b""
            while not head.endswith(b"\r\n\r\n"):
                head += file.readline()
            key = head.partition(b"Sec-WebSocket-Key: ")[2].partition(
                b"\r\n")[0]
            accept = base64.b64encode(hashlib.sha1(
                key + wh.GUID.encode()).digest())
            if self.wrong == "accept":
                accept = b"something"
            if self.wrong == "http":
                line.sendall(b"HTTP/1.1 200 OK\r\n\r\nhello")
                return
            line.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: "
                         b"websocket\r\nConnection: Upgrade\r\n"
                         b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
            self.send(line, {"type": "auth_required"})
            _, data = self._frame(file)
            if json.loads(data).get("access_token") != self.TOKEN:
                self.send(line, {"type": "auth_invalid"})
                return
            self.send(line, {"type": "auth_ok"})
            while True:
                kind, data = self._frame(file)
                if kind == 8:
                    return
                if kind == 10:
                    self.pongs.append(data)
                    continue
                self._answer(line, json.loads(data))

    def _answer(self, line: socket.socket, ask: dict) -> None:
        self.asked.append(ask)
        kind, result = ask["type"], None
        if kind == "ping":
            self.send(line, {"id": ask["id"], "type": "pong"})
            return
        if kind == "get_states":
            result = [{"entity_id": e, "state": s, "last_changed": stamp(NOW),
                       "attributes": {"device_class": c, "friendly_name": n}}
                      for e, (s, c, n) in self.states.items()]
        elif kind == "get_services":
            result = {"notify": {n: {} for n in (
                "notify", "mobile_app_mina", "mobile_app_sam",
                "mobile_app_ada")}, "light": {}}
        elif kind == "history/history_during_period":
            result = {e: self.past[e] for e in ask["entity_ids"]
                      if e in self.past}
        elif kind == "subscribe_events":
            self.lines.append(line)
        elif kind == "call_service":
            if ask["service"] == "mobile_app_gone":
                self.send(line, {"id": ask["id"], "type": "result",
                                 "success": False, "error": {
                                     "code": "not_found",
                                     "message": "Service not found."}})
                return
            self.sent.append((ask["service"], ask["service_data"]))
        self.send(line, {"id": ask["id"], "type": "result", "success": True,
                         "result": result})

    def event(self, kind: str, data: dict) -> None:
        for line in dict.fromkeys(self.lines):
            self.send(line, {"id": 1, "type": "event",
                             "event": {"event_type": kind, "data": data}})

    def change(self, entity: str, state: str, at: float | None = None,
               ) -> None:
        self.states[entity][0] = state
        self.event("state_changed", {"entity_id": entity, "new_state": {
            "entity_id": entity, "state": state,
            "last_changed": stamp(at or time.time())}})


class WithStand(unittest.TestCase):
    def setUp(self):
        self.stand = Stand()
        self.addCleanup(self.stand.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def live(self, token: str = Stand.TOKEN, **more) -> wh.Live:
        line = wh.Live(self.stand.url, token, **more)
        self.addCleanup(line.close)
        return line


class TestTheLine(WithStand):
    def test_what_there_is(self):
        line = self.live()
        self.assertEqual({e: s.kind for e, s in line.sensors().items()}, {
            "binary_sensor.kitchen_motion": "motion",
            "binary_sensor.bath_presence": "occupancy",
            "binary_sensor.front_door": "door"})
        [state] = line.now(["binary_sensor.fall"])
        self.assertEqual(state.state, "off")
        self.assertNotIn(Stand.TOKEN, repr(line))

    def test_history_is_in_order(self):
        self.stand.past = {
            "binary_sensor.kitchen_motion": [
                {"s": "off", "lu": 10.0}, {"s": "on", "lu": 30.5}],
            "binary_sensor.front_door": [
                {"s": "off", "lu": 5.0}, {"s": "on", "lu": 22.0, "lc": 20.0}]}
        found = self.live().history(["binary_sensor.kitchen_motion",
                                     "binary_sensor.front_door"], 1.0)
        self.assertEqual([(s.at, s.state) for s in found], [
            (5.0, "off"), (10.0, "off"), (20.0, "on"), (30.5, "on")])
        self.assertEqual(self.live().history([], 1.0), [])

    def test_long_and_broken_up_messages_and_pings(self):
        line = self.live()
        line.listen()

        def send() -> None:
            for size, pieces in ((10, 1), (200, 3), (70_000, 5),
                                 (70_000, 1)):
                self.stand.send(self.stand.lines[0], b"are you there", 9)
                self.stand.send(self.stand.lines[0], {
                    "type": "event", "event": {"event_type": "x", "data": {
                        "text": "é" * size}}}, pieces=pieces)
        sender = threading.Thread(target=send, daemon=True)
        sender.start()
        events = line.events(30.0)
        found = [next(events)[1]["text"] for _ in range(4)]
        sender.join(30)
        self.assertEqual([len(t) for t in found], [10, 200, 70_000, 70_000])
        line.alive()
        self.assertEqual(self.stand.pongs, [b"are you there"] * 4)

    def test_a_wait_that_ends_inside_a_message_loses_nothing(self):
        line = self.live()
        line.listen()
        text = json.dumps({"type": "event", "event": {
            "event_type": "x", "data": {"n": 7}}}).encode()
        frame = bytes([0x81, len(text)]) + text
        for part in (frame[:1], frame[1:20], frame[20:]):
            self.assertEqual(list(line.events(.05)), [])
            self.stand.lines[0].sendall(part)
        self.assertEqual(list(line.events(1.0)), [("x", {"n": 7})])

    def test_what_comes_in_between_is_kept(self):
        line = self.live()
        line.listen()
        self.stand.change("binary_sensor.kitchen_motion", "on")
        line.sensors()
        [(kind, data)] = line.events(.2)
        self.assertEqual((kind, wh.state_of(data).state),
                         ("state_changed", "on"))
        self.assertIsNone(wh.state_of({"new_state": None}))

    def test_a_service_that_is_not_there(self):
        line = self.live()
        with self.assertRaisesRegex(AtlasError, "Service not found"):
            line.call("notify.mobile_app_gone", {})
        line.call("notify.mobile_app_sam", {"message": "x"})
        self.assertEqual(self.stand.sent, [("mobile_app_sam",
                                            {"message": "x"})])

    def test_who_is_not_let_in_or_does_not_find_it(self):
        with self.assertRaisesRegex(wh.NoHome, "does not accept the token"):
            wh.Live(self.stand.url, "wrong")
        for wrong in ("accept", "http"):
            self.stand.wrong = wrong
            with self.assertRaisesRegex(wh.NoHome, "Home Assistant would"):
                wh.Live(self.stand.url, Stand.TOKEN)
        with self.assertRaisesRegex(AtlasError, "is not an address"):
            wh.Live("homeassistant.local", "x")
        self.stand.stop()
        with self.assertRaisesRegex(wh.NoHome, "does not answer"):
            wh.Live(self.stand.url, "x", 2)

    def test_a_line_that_breaks(self):
        for end in ("drop", "close"):
            line = self.live()
            line.listen()
            if end == "drop":
                self.stand.drop()
            else:
                self.stand.send(self.stand.lines[0], b"", 8)
            with self.assertRaisesRegex(wh.NoHome, "stopped answering"):
                list(line.events(1.0))

    def test_a_server_that_lies_about_a_size(self):
        line = self.live()
        line.listen()
        self.stand.lines[0].sendall(b"\x81\x7f" + struct.pack(">Q", 1 << 40))
        with self.assertRaisesRegex(wh.NoHome, "what a server may not"):
            list(line.events(1.0))


class TestSigns(unittest.TestCase):
    KINDS = {"m": "motion", "o": "occupancy", "d": "door", "w": "window"}

    def signs(self, *rows, doors=("d",)):
        return [(s.at, s.place, s.door) for s in wh.signs(
            [wh.State(float(n), e, s) for n, (e, s) in enumerate(rows)],
            self.KINDS, doors)]

    def test_what_is_a_sign(self):
        self.assertEqual(self.signs(
            ("m", "off"), ("m", "on"), ("m", "off"), ("o", "off"),
            ("o", "on"), ("o", "off"), ("d", "off"), ("d", "on"),
            ("d", "off"), ("w", "on"), ("w", "off"), ("lamp", "on")), [
            (1.0, "m", False), (2.0, "m", False), (4.0, "o", False),
            (7.0, "d", True), (8.0, "d", True), (10.0, "w", False)])

    def test_a_sensor_that_comes_back_saw_nothing(self):
        self.assertEqual(self.signs(
            ("m", "off"), ("m", "unavailable"), ("m", "off"),
            ("m", "unknown"), ("m", "on"), ("m", "on")), [])


class TestFiles(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_the_history_page(self):
        path = self.folder / "history.csv"
        path.write_text(
            "entity_id,state,last_changed\n"
            "binary_sensor.kitchen_motion,off,2026-11-01T10:00:00.000Z\n"
            "binary_sensor.kitchen_motion,on,2026-11-01T11:00:00.500Z\n"
            "sensor.power,12,2026-11-01T10:30:00.000Z\n", encoding="utf-8")
        states, known = wh.from_csv(path)
        self.assertEqual(list(known), ["binary_sensor.kitchen_motion"])
        self.assertEqual(states[2].at - states[0].at, 3600.5)
        path.write_text("a,b\n1,2\n", encoding="utf-8")
        with self.assertRaisesRegex(AtlasError, "it has no columns"):
            wh.from_csv(path)
        path.write_text("entity_id,state,last_changed\nx,on,noon\n",
                        encoding="utf-8")
        with self.assertRaisesRegex(AtlasError, "line 2: 'noon' is not"):
            wh.from_csv(path)

    def test_its_own_database(self):
        """The tables as version 53 of its schema has them."""
        path = self.folder / "home-assistant_v2.db"
        with contextlib.closing(sqlite3.connect(path)) as base:
            base.executescript(
                "CREATE TABLE states_meta (metadata_id INTEGER PRIMARY KEY, "
                "entity_id TEXT);"
                "CREATE TABLE state_attributes (attributes_id INTEGER PRIMARY "
                "KEY, shared_attrs TEXT);"
                "CREATE TABLE states (state_id INTEGER PRIMARY KEY, state "
                "TEXT, last_changed_ts REAL, last_updated_ts REAL, "
                "attributes_id INTEGER, metadata_id INTEGER);")
            for n, (entity, attrs) in enumerate((
                    ("binary_sensor.k", {"device_class": "motion",
                                         "friendly_name": "Kitchen"}),
                    ("binary_sensor.leak", {"device_class": "moisture"}),
                    ("light.hall", {})), 1):
                base.execute("INSERT INTO states_meta VALUES (?, ?)",
                             (n, entity))
                base.execute("INSERT INTO state_attributes VALUES (?, ?)",
                             (n, json.dumps(attrs)))
                base.executemany(
                    "INSERT INTO states (state, last_changed_ts, "
                    "last_updated_ts, attributes_id, metadata_id) VALUES "
                    "(?, ?, ?, ?, ?)", [("on", None, 20.0, n, n),
                                        ("off", 10.0, 11.0, n, n),
                                        (None, None, 30.0, n, n)])
            base.commit()
        states, known = wh.from_database(path)
        self.assertEqual(known, {"binary_sensor.k": wh.Sensor(
            "binary_sensor.k", "Kitchen", "motion")})
        self.assertEqual([(s.at, s.state) for s in states],
                         [(10.0, "off"), (20.0, "on"), (30.0, "")])
        path.write_bytes(b"SQLite format 3\0" + b"x" * 200)
        with self.assertRaisesRegex(AtlasError, "cannot be read as Home"):
            wh.from_database(path)

    def test_a_token_is_kept_for_oneself(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("WELLCHECK_TOKEN", None)
            with self.assertRaisesRegex(AtlasError, "a token of Home"):
                wh.token_from(self.folder)
            path = self.folder / "token"
            path.write_text("abc\n", encoding="utf-8")
            path.chmod(0o600)
            self.assertEqual(wh.token_from(self.folder), "abc")
            if os.name == "posix":
                path.chmod(0o644)
                with self.assertRaisesRegex(AtlasError, "others can read"):
                    wh.token_from(self.folder)
            os.environ["WELLCHECK_TOKEN"] = "def"
            self.assertEqual(wh.token_from(self.folder), "def")

    def test_nothing_goes_out_in_the_clear(self):
        with self.assertRaisesRegex(AtlasError, "unencrypted: use https"):
            wh.post("http://ntfy.example/x", "a", "b")


class TestTheRunner(WithStand):
    """From a sensor to a phone and back."""

    def setUp(self):
        super().setUp()
        self.found = {
            "home": "Ada", "address": self.stand.url,
            "sensors": {"binary_sensor.kitchen_motion": "Kitchen",
                        "binary_sensor.front_door": "Front door"},
            "doors": ["binary_sensor.front_door"],
            "falls": ["binary_sensor.fall"], "pause": "input_boolean.pause",
            "ask": "notify.mobile_app_ada",
            "call": {"Mina": "notify.mobile_app_mina",
                     "Sam": "notify.mobile_app_sam"}}
        self.later = 0.0
        self.runner = wc.Runner(
            self.folder / "w", self.found, Stand.TOKEN, Clock(timezone.utc),
            lambda: time.time() + self.later)
        self.watch = self.runner.watch
        self.watch.agree(time.time() - 60, "Ada", ["watch"])
        self.addCleanup(lambda: self.runner.line and self.runner.line.close())

    def step(self, count: int = 1) -> None:
        for _ in range(count):
            self.runner.step(.15)

    def phones(self) -> list[tuple[str, str]]:
        return [(name.removeprefix("mobile_app_"), data["title"])
                for name, data in self.stand.sent]

    def test_a_quiet_that_is_too_long(self):
        self.stand.past = {"binary_sensor.kitchen_motion": [
            {"s": "off", "lu": NOW - 900}, {"s": "on", "lu": NOW - 600}]}
        self.step()
        self.assertEqual([s.at for s in self.watch.signs], [NOW - 600])
        self.stand.change("binary_sensor.kitchen_motion", "on")
        self.step()
        self.assertEqual(len(self.watch.signs), 2)
        self.later = 12 * 3600 + 60
        self.step()
        self.assertEqual(self.phones(), [("ada", "Are you all right?")])
        self.later += 660
        self.step()
        name, data = self.stand.sent[-1]
        self.assertEqual(name, "mobile_app_mina")
        seen, well = data["data"]["actions"]
        self.assertEqual((seen["title"], well["title"]),
                         ("I am looking after it", "All is well"))
        self.stand.event("mobile_app_notification_action",
                         {"action": "SOMETHING_ELSE"})
        self.stand.event("mobile_app_notification_action",
                         {"action": seen["action"]})
        self.step()
        self.assertEqual(self.watch.alarm.holder, "Mina")
        self.assertEqual(self.phones()[-1],
                         ("mina", "Ada: Mina is looking after it"))

    def test_a_fall_and_a_pause(self):
        self.step()
        self.stand.change("binary_sensor.fall", "on")
        self.step()
        self.assertEqual(self.phones(), [("ada", "Are you all right?"),
                                         ("mina", "Ada may have fallen")])
        self.stand.change("input_boolean.pause", "on")
        self.step()
        self.assertFalse(self.watch.watching)
        self.assertIsNone(self.watch.alarm)
        self.stand.change("input_boolean.pause", "off")
        self.step()
        self.assertTrue(self.watch.watching)

    def test_home_assistant_goes_away_and_comes_back(self):
        self.step()
        self.stand.drop()
        self.stand.wrong = "http"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.step(2)
            self.assertIsNone(self.runner.line)
            self.assertTrue(self.watch.blind)
            self.later = 1000
            self.step()
        self.assertIn("Trying again.", out.getvalue())
        self.assertIn("did not arrive", (
            self.folder / "w" / "log.jsonl").read_text())
        self.stand.wrong = ""
        self.step()
        self.assertFalse(self.watch.blind)
        self.assertEqual(self.phones(), [], "it was not heard, so it is not "
                                            "said to be over")

    def test_an_address_of_the_family_works_without_home_assistant(self):
        with mock.patch.object(wh, "post") as post:
            self.runner.home.call["Mina"] = "https://ntfy.example/ada"
            self.runner.tell("Mina", "t", "words", [])
        post.assert_called_once_with("https://ntfy.example/ada", "t", "words")
        with self.assertRaisesRegex(wh.NoHome, "cannot be reached"):
            self.runner.tell("Sam", "t", "words", [])

    def test_a_sensor_that_is_gone(self):
        self.stand.states["binary_sensor.front_door"][0] = "unavailable"
        del self.stand.states["binary_sensor.fall"]
        self.step()
        self.assertEqual(set(self.watch.gone), {"binary_sensor.front_door",
                                                "binary_sensor.fall"})
        self.stand.change("binary_sensor.front_door", "off")
        self.step()
        self.assertEqual(set(self.watch.gone), {"binary_sensor.fall"})
        self.assertEqual(self.watch.signs, [])


class TestTheCommand(WithStand):
    def run_it(self, *words: str, answers: tuple = (), code: int = 0) -> str:
        out, wrong, left = io.StringIO(), io.StringIO(), iter(answers)

        def ask(question: str) -> str:
            out.write(question)
            return next(left)
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(wrong):
            found = wc.main(["--folder", str(self.folder / "f"), *words], ask)
        self.assertEqual(found, code, out.getvalue() + wrong.getvalue())
        self.assertEqual(list(left), [])
        # what Python itself warns of is no part of what was said
        return out.getvalue() + (wrong.getvalue() if code else "")

    def set_up(self, *last: str, code: int = 0) -> str:
        with mock.patch.dict(os.environ, {"WELLCHECK_TOKEN": Stand.TOKEN}):
            return self.run_it("setup", answers=(
                self.stand.url, "", "2", "2 3", "", "Sam", "1", "Ada", *last),
                code=code)

    def test_the_sample_and_what_is_said_of_it(self):
        path = self.folder / "history.csv"
        self.run_it("sample", str(path))
        self.assertIn("is there already", self.run_it(
            "sample", str(path), code=2))
        with open(path, newline="", encoding="utf-8") as handle:
            self.assertEqual(next(csv.reader(handle)),
                             ["entity_id", "state", "last_changed"])
        page = self.folder / "page.html"
        text = self.run_it("check", str(path), "--door", "front",
                           "--html", str(page))
        self.assertRegex(text, r"58 whole days, 6 sensors")
        self.assertIn("each time knowing only the days before", text)
        self.assertNotIn("No door leads out", text)
        self.assertLess(max(map(len, text.split("\n"))), 80 + len(str(page)))
        self.assertIn("<svg", page.read_text(encoding="utf-8"))
        self.assertNotRegex(page.read_text(encoding="utf-8"), "https?:")
        found = json.loads(self.run_it("check", str(path), "--door", "front",
                                       "--json"))
        self.assertIn(ww.long(found["noticed_half"]), text)
        self.assertLess(found["noticed_by_day"], found["fixed_by_day"])
        self.assertIn("No door leads out", self.run_it("check", str(path)))
        for words, why in ((("--door", "cellar"), "is none of the sensors"),
                           (("--sensor", "room"), "is 3 of the sensors")):
            self.assertIn(why, self.run_it("check", str(path), *words,
                                           code=2).replace("\n", " "))
        self.assertIn("there is no file", self.run_it("check", "no.csv",
                                                      code=2))

    def test_set_up_with_the_person_who_lives_there(self):
        text = self.set_up("yes", "09:30")
        self.assertIn("This is for Ada to read and to answer", text)
        self.assertIn("tells mina, Sam.", " ".join(text.split()))
        found = wc.settings(self.folder / "f")
        self.assertEqual(found["call"], {"mina": "notify.mobile_app_mina",
                                         "Sam": "notify.mobile_app_sam"})
        self.assertEqual((found["ask"], found["daily"]),
                         ("notify.mobile_app_ada", "09:30"))
        self.assertEqual(found["doors"], ["binary_sensor.front_door"])
        watch = ww.Watch(self.folder / "f", wc.household(found),
                         lambda *_: None)
        self.assertEqual(watch.consent, ["daily", "watch"])
        self.assertIn("is there already", self.run_it("setup", code=2))

    def test_a_no_leaves_nothing_set_up(self):
        for answer in ("no", "", "y"):
            self.set_up(answer, code=1)
            self.assertFalse((self.folder / "f" / "wellcheck.yaml").exists())
        self.assertIn("is not a time", self.set_up("yes", "9.30", code=2))
        self.assertIn("nothing is set up yet", self.run_it("run", code=2))

    def test_pause_resume_and_stop_while_it_does_not_run(self):
        self.set_up("yes", "")
        self.assertIn("Not known yet", self.run_it("status"))
        self.run_it("pause", "2")
        self.assertIn("Paused by Ada until", self.run_it("status"))
        self.assertIn("a pause has an end", self.run_it("pause", "999",
                                                        code=2))
        self.run_it("resume")
        self.assertNotIn("Paused", self.run_it("status"))
        signs = self.folder / "f" / "signs.jsonl"
        signs.write_text(ww.as_line(Sign(time.time(), "k")), encoding="utf-8")
        self.assertIn("deleted", self.run_it("stop"))
        self.assertFalse(signs.exists())
        self.assertIn("has not agreed", self.run_it("status", code=1))
        with mock.patch.dict(os.environ, {"WELLCHECK_TOKEN": Stand.TOKEN}):
            self.assertIn("has not agreed", self.run_it("run", code=2))

    def test_stop_while_it_runs(self):
        self.set_up("yes", "")
        done: list = []
        with mock.patch.dict(os.environ, {"WELLCHECK_TOKEN": Stand.TOKEN}), \
                mock.patch.object(wc.Runner.step, "__defaults__", (.1,)):
            thread = threading.Thread(target=lambda: done.append(
                wc.main(["--folder", str(self.folder / "f"), "run"])))
            thread.start()
            try:
                end = time.monotonic() + 20
                while not self.stand.lines and time.monotonic() < end:
                    time.sleep(.02)
                self.assertIn("it is running already",
                              self.run_it("run", code=2))
            finally:
                self.assertIn("deleted", self.run_it("stop"))
                thread.join(20)
        self.assertEqual(done, [0])

    def test_a_program_cannot_say_yes(self):
        with mock.patch("sys.stdin", io.StringIO("yes\n")):
            with self.assertRaisesRegex(Refusal, "a person has to answer"):
                wc.ask_person("? ")

    def test_settings_that_are_not_right(self):
        folder = self.folder / "f"
        folder.mkdir()
        good = {"home": "Ada", "address": "x", "sensors": {"a": "A"},
                "call": {"Mina": "m"}}
        for change, why in (({"home": ""}, "home is missing"),
                            ({"call": ["m"]}, "call is missing, or not"),
                            ({"camera": "yes"}, "camera is not a setting"),
                            ({"doors": "a"}, "doors is not a setting")):
            (folder / "wellcheck.yaml").write_text("".join(
                f"{k}: {json.dumps(v)}\n" for k, v in {
                    **good, **change}.items()), encoding="utf-8")
            with self.assertRaisesRegex(AtlasError, why):
                wc.settings(folder)


if __name__ == "__main__":
    unittest.main()
