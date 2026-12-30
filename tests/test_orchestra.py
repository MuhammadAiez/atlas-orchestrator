"""orchestra: the code to scan, the hall, the sharing, the words, the boss."""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import io
import json
import os
import re
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from atlas.errors import AtlasError, Refusal
from atlas.systems import orchestra, orchestra_page
from atlas.systems import orchestra_plan as plan
from atlas.systems.orchestra_boss import Boss, House, Made
from atlas.systems.orchestra_grammar import constrained, plan_form
from atlas.systems.orchestra_hall import Hall, Job
from atlas.systems.orchestra_qr import as_svg, code, for_terminal
from atlas.systems.orchestra_share import (Learned, Piece, Player, Turns,
                                           train_on_log)
from atlas.systems.orchestra_work import Lines, measure, photos

KNOWN = plan.Known(("Holiday 2024", "Garden", "Birthday_Mina"),
                   ("Kitchen", "Bed room"), ("primes.js",), ("numbers.txt",))


def jpeg(wide: int, high: int) -> bytes:
    """Enough of one to be measured."""
    return (b"\xff\xd8\xff\xe1\x00\x08Exif\0\0\xff\xc0\x00\x11\x08"
            + struct.pack(">HH", high, wide) + b"\x03" + b"\0" * 60)


def until(true, seconds: float = 30.0) -> bool:
    end = time.monotonic() + seconds
    while not true():
        if time.monotonic() > end:
            return False
        time.sleep(.01)
    return True


class TestTheCode(unittest.TestCase):
    #: Made once by the qrcode package and by zxing found to be readable; 426
    #: more were compared with it when this was written.
    SAME = (("a", "L", 21, "c3a309e714b176be"),
            ("http://192.168.1.20:8787/#k3j4h5", "M", 29, "056aba94251344ea"),
            ("x" * 100, "M", 41, "066a2db72631cb40"),
            ("y" * 150, "L", 45, "bdab35d05fd0092c"),
            ("z" * 213, "M", 57, "ceef4b85aa6a3b41"),
            ("http://10.0.0.8:8787/#abc", "M", 25, "dab5bd17c0d99f25"))

    def test_codes_are_those_that_another_program_makes(self):
        for text, level, size, digest in self.SAME:
            grid = code(text, level)
            flat = "".join("#" if c else "." for row in grid for c in row)
            with self.subTest(len(text)):
                self.assertEqual(len(grid), size)
                self.assertEqual(hashlib.sha256(flat.encode()).hexdigest()
                                 [:16], digest)

    def test_too_much_is_refused(self):
        with self.assertRaises(AtlasError):
            code("z" * 214, "M")

    def test_the_border_that_a_camera_needs_is_drawn(self):
        lines = for_terminal(code("a")).split("\n")
        self.assertEqual(set(lines[0]), {"\u2588"})
        self.assertTrue(all(row[:2] == "\u2588\u2588" for row in lines))
        self.assertEqual(len({len(row) for row in lines}), 1)
        self.assertIn('viewBox="0 0 29 29"', as_svg(code("a")))


class Visitor:
    """A phone, one request at a time."""

    def __init__(self, hall: Hall, name: str = "P", owner: bool = False,
                 can: tuple[str, ...] = ()):
        self.hall, self.key = hall, ""
        status, said = self.post("/join", {
            "secret": hall.owner if owner else hall.secret, "name": name,
            "can": list(can)})
        self.key, self.status, self.said = said.get("key", ""), status, said

    def ask(self, method: str, path: str, body: bytes = b"",
            **headers: str) -> tuple[int, bytes]:
        line = http.client.HTTPConnection("127.0.0.1", self.hall.port,
                                          timeout=30)
        try:
            line.request(method, path, body, {"X-Key": self.key, **headers})
            answer = line.getresponse()
            return answer.status, answer.read()
        finally:
            line.close()

    def get(self, path: str) -> tuple[int, bytes]:
        return self.ask("GET", path)

    def post(self, path: str, body: object) -> tuple[int, dict]:
        status, said = self.ask("POST", path, json.dumps(body).encode())
        return status, json.loads(said)

    @property
    def player(self) -> Player:
        return self.hall.who(self.key)


class HallCase(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.hall = Hall(now=lambda: self.now)
        self.addCleanup(self.hall.close)

    def job(self, count: int = 3, check=lambda p, d, a: "",
            keep=lambda p, d, b: None, **more) -> Job:
        job = Job("run", [Piece(f"r{n}", "run", 1.0) for n in range(count)],
                  lambda p: p.ident.encode(), check, keep, **more)
        self.hall.start(job)
        return job


class TestTheDoor(HallCase):
    def test_without_the_secret_nobody_comes_in(self):
        for secret in ("", "x", self.hall.secret + "x", self.hall.secret[:-1]):
            line = Visitor.__new__(Visitor)
            line.hall, line.key = self.hall, ""
            status, said = line.post("/join", {"secret": secret})
            with self.subTest(secret):
                self.assertEqual(status, 403)
                self.assertNotIn("key", said)
        self.assertEqual(self.hall.players, {})

    def test_each_way_needs_a_key(self):
        guest = Visitor(self.hall)
        self.job()
        guest.key = "0" * 32
        for method, path in (("GET", "/work"), ("GET", "/program"),
                             ("GET", "/piece/r0"), ("POST", "/piece/r0"),
                             ("POST", "/state"), ("POST", "/order"),
                             ("POST", "/leave")):
            with self.subTest(path):
                self.assertEqual(guest.ask(method, path, b"{}")[0], 403)

    def test_a_page_that_borrows_the_address_is_turned_away(self):
        guest = Visitor(self.hall)
        for host in ("evil.example", f"evil.example:{self.hall.port}",
                     "127.0.0.1:1", ""):
            with self.subTest(host):
                self.assertEqual(guest.ask("GET", "/", Host=host)[0], 403)

    def test_only_the_owners_phone_gives_orders(self):
        self.hall.hear = lambda text, who: f"{who}: {text}"
        guest, owner = Visitor(self.hall, "A"), Visitor(self.hall, "B", True)
        self.assertEqual(guest.post("/order", {"text": "stop"})[0], 403)
        self.assertEqual(owner.post("/order", {"text": "stop"}),
                         (200, {"answer": "B: stop"}))

    def test_what_is_not_understood_ends_nothing(self):
        guest = Visitor(self.hall)
        for body in (b"", b"[]", b"nul", b"[" * 5000, b"\xff"):
            with self.subTest(body[:5]):
                self.assertIn(guest.ask("POST", "/state", body)[0],
                              (200, 400))
        self.assertEqual(guest.ask("POST", "/state", b"x" * 10_001)[0], 403)
        self.assertEqual(guest.get("/")[0], 200)

    def test_a_large_photo_that_is_refused_hears_why(self):
        guest = Visitor(self.hall)
        for path, key in (("/piece/r0", guest.key), ("/piece/r0", "x"),
                          ("/nowhere", guest.key)):
            guest.key = key
            status, said = guest.ask("POST", path, b"x" * 3_000_000)
            with self.subTest(path, key=key[:1]):
                self.assertIn(status, (403, 404))
                self.assertIn(b"error", said)

    def test_names_are_cleaned_and_differ(self):
        names = [Visitor(self.hall, n).said["name"] for n in (
            "Kitchen", "kitchen", "<b>Attic</b>", "")]
        self.assertEqual(names, ["Kitchen", "kitchen 2", "bAtticb", "Phone 4"])

    def test_the_page_may_load_nothing_from_elsewhere(self):
        self.assertNotRegex(orchestra_page.PAGE + orchestra_page.SCRIPT
                            + orchestra_page.STYLE, r"https?://|innerHTML")
        line = http.client.HTTPConnection("127.0.0.1", self.hall.port)
        self.addCleanup(line.close)
        line.request("GET", "/")
        policy = line.getresponse().headers["Content-Security-Policy"]
        self.assertIn("default-src 'none'", policy)
        self.assertNotIn("unsafe", policy)

    def test_the_secret_is_where_a_browser_does_not_send_it(self):
        self.assertTrue(self.hall.address().endswith(f"/#{self.hall.secret}"))


class TestTheWork(HallCase):
    def test_a_piece_goes_out_and_comes_back(self):
        kept = []
        job = self.job(1, keep=lambda p, d, b: kept.append(d))
        guest = Visitor(self.hall)
        self.assertEqual(json.loads(guest.get("/work")[1])["piece"], "r0")
        self.assertEqual(guest.get("/piece/r0"), (200, b"r0"))
        self.now += 4
        self.assertEqual(guest.ask("POST", "/piece/r0", b"done")[0], 200)
        self.assertEqual(kept, [b"done"])
        self.assertTrue(job.over.is_set())
        self.assertEqual(guest.player.pace, {"run": 4.0})
        self.assertEqual(guest.ask("POST", "/piece/r0", b"again")[0], 403)
        self.assertEqual(kept, [b"done"])

    def test_nobody_can_touch_a_piece_of_another(self):
        self.job(1)
        one, two = Visitor(self.hall), Visitor(self.hall)
        one.get("/work")
        self.assertEqual(two.get("/piece/r0")[0], 403)
        self.assertEqual(two.ask("POST", "/piece/r0", b"x")[0], 403)

    def test_what_is_wrong_goes_to_another_and_then_is_given_up(self):
        job = self.job(1, check=lambda p, d, a: "bad")
        for n in range(3):
            Visitor(self.hall, f"P{n}")
        for player in list(self.hall.players.values()):
            self.assertEqual(self.hall.ask(player, 0)["piece"], "r0")
            self.hall.bring(player, "r0", b"", {})
        self.assertEqual(job.lost, {"r0": "bad"})
        self.assertTrue(job.over.is_set())

    def test_the_only_phone_does_not_wait_for_ever(self):
        job = self.job(2, check=lambda p, d, a: "bad")
        Visitor(self.hall)
        (player,) = self.hall.players.values()
        for _ in range(2):
            piece = self.hall.ask(player, 0)["piece"]
            self.hall.bring(player, piece, b"", {})
        self.assertTrue(job.over.is_set())
        self.assertEqual(len(job.lost), 2)

    def test_what_only_somebody_who_left_could_do_is_given_up(self):
        job = self.job(1, check=lambda p, d, a: "bad")
        one, two = Visitor(self.hall, "One"), Visitor(self.hall, "Two")
        self.hall.ask(one.player, 0)
        self.hall.bring(one.player, "r0", b"", {})
        self.assertFalse(job.over.is_set())
        two.post("/leave", {})
        self.assertEqual(self.hall.ask(one.player, 0), {})
        self.assertTrue(job.over.is_set())
        self.assertIn("no phone here", job.lost["r0"])

    def test_a_piece_whose_file_is_gone_is_given_up(self):
        def gone(piece):
            raise FileNotFoundError(2, "No such file")
        job = self.job(1)
        job.fetch = gone
        guest = Visitor(self.hall)
        guest.get("/work")
        self.assertEqual(guest.get("/piece/r0")[0], 403)
        self.assertIn("cannot be read", job.lost["r0"])
        self.assertTrue(job.over.is_set())

    def test_a_full_disk_ends_the_work_and_says_so(self):
        def full(piece, data, by):
            raise OSError(28, "No space left on device")
        job = self.job(1, keep=full)
        guest = Visitor(self.hall)
        guest.get("/work")
        guest.ask("POST", "/piece/r0", b"x")
        self.assertIn("No space", job.lost["r0"])
        self.assertTrue(job.over.is_set())

    def test_who_leaves_or_falls_silent_gives_its_piece_back(self):
        job = self.job(1)
        one = Visitor(self.hall, "One")
        one.get("/work")
        one.post("/leave", {})
        self.assertEqual([p.ident for p in job.waiting], ["r0"])
        Visitor(self.hall, "Two").get("/work")
        self.assertEqual(job.waiting, [])
        self.now += 31
        three = Visitor(self.hall, "Three")
        self.assertEqual(json.loads(three.get("/work")[1])["piece"], "r0")
        self.assertIn("Two is silent", self.hall.notes)

    def test_a_phone_that_always_fails_is_left_out_if_others_can(self):
        job = self.job(9, check=lambda p, d, a: d.decode())
        good, bad = Visitor(self.hall, "Good"), Visitor(self.hall, "Bad")
        first = self.hall.ask(good.player, 0)["piece"]
        self.hall.bring(good.player, first, b"", {})
        for _ in range(3):
            piece = self.hall.ask(bad.player, 0)["piece"]
            self.hall.bring(bad.player, piece, b"nonsense", {})
        self.assertEqual(job.banned, {bad.player.ident})
        self.assertEqual(self.hall.ask(bad.player, 0), {})
        self.assertIn("piece", self.hall.ask(good.player, 0))

    def test_roles_are_kept_to(self):
        self.job(1, need="photos/webp")
        iphone = Visitor(self.hall, "I", can=("photos/jpeg", "run"))
        other = Visitor(self.hall, "O", can=("photos/webp",))
        self.assertEqual(self.hall.ask(iphone.player, 0), {})
        self.assertEqual(self.hall.ask(other.player, 0)["piece"], "r0")

    def test_who_was_slower_is_known_to_be_slow(self):
        job = self.job(1)
        slow, fast = Visitor(self.hall, "Slow"), Visitor(self.hall, "Fast")
        self.hall.ask(slow.player, 0)
        fast.player.pace["run"] = 1.0
        self.now += 7
        self.assertEqual(self.hall.ask(fast.player, 0)["piece"], "r0")
        self.hall.bring(fast.player, "r0", b"", {})
        self.now += 1
        with self.assertRaises(Refusal):
            self.hall.bring(slow.player, "r0", b"", {})
        self.assertEqual(slow.player.pace["run"], 8.0)
        self.assertEqual(job.done, 1)


class TestSharing(unittest.TestCase):
    def players(self, *paces: float) -> list[Player]:
        return [Player(f"p{n}", f"p{n}", pace={"x": p})
                for n, p in enumerate(paces)]

    def test_near_the_end_a_slow_phone_gets_nothing(self):
        fast, slow = players = self.players(1, 9)
        waiting = [Piece("a", "x", 2), Piece("b", "x", 1)]
        way = Learned()
        self.assertIsNone(way.pick(slow, waiting, [], players, 0))
        self.assertEqual(way.pick(fast, waiting, [], players, 0), waiting[0])

    def test_while_there_is_much_to_do_everybody_works(self):
        fast, slow = players = self.players(1, 9)
        waiting = [Piece(f"{n:02}", "x", n + 1) for n in range(40)]
        way = Learned()
        self.assertEqual(way.pick(fast, waiting, [], players, 0).size, 40)
        self.assertEqual(way.pick(slow, waiting, [], players, 0).size, 1)

    def test_a_low_battery_rests_unless_it_is_charged(self):
        (one,) = players = self.players(1)
        waiting = [Piece("a", "x", 1)]
        for charger, battery, works in ((False, .29, False), (False, .3, True),
                                        (True, .05, True),
                                        (False, None, True)):
            one.charger, one.battery = charger, battery
            got = Learned().pick(one, waiting, [], players, 0)
            with self.subTest(battery):
                self.assertEqual(got is not None, works)

    def test_who_is_idle_begins_what_a_slow_phone_still_has(self):
        fast, slow = players = self.players(1, 9)
        piece = Piece("a", "x", 10, held={"p1": 0.0})
        way = Learned()
        self.assertEqual(way.pick(fast, [], [piece], players, 1), piece)
        # but not if that will be done soon, nor for the third time
        self.assertIsNone(way.pick(fast, [], [piece], players, 80))
        piece.held["p2"] = 1.0
        self.assertIsNone(way.pick(fast, [], [piece], players, 1))

    def test_turns_are_turns(self):
        players = self.players(1, 9)
        waiting = [Piece(str(n), "x", 1) for n in range(4)]
        way = Turns()
        self.assertEqual([way.pick(p, waiting, [], players, 0).ident
                          for p in players], ["0", "1"])

    def test_a_log_teaches_and_newer_times_count_more(self):
        paces = train_on_log([("A", "x", 2, 4), ("A", "x", 1, 4),
                              ("B", "x", 1, 1)])
        self.assertAlmostEqual(paces["A"]["x"], 2 + .35 * 2)
        self.assertEqual(paces["B"]["x"], 1)


class TestPhotos(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "in/sub").mkdir(parents=True)
        (self.root / "in/a.jpg").write_bytes(jpeg(4000, 3000))
        (self.root / "in/sub/b.JPG").write_bytes(jpeg(800, 600))
        (self.root / "in/a.png").write_bytes(
            b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", 10, 20))
        (self.root / "in/.hidden.jpg").write_bytes(b"x")
        (self.root / "in/notes.txt").write_text("x")
        self.job = photos(self.root / "in", self.root / "out", 1600)

    def piece(self, name: str) -> Piece:
        return next(p for p in self.job.pieces if p.item[0].name == name)

    def test_each_photo_once_under_a_name_of_its_own(self):
        out = [p.item[1].relative_to((self.root / "out").resolve()).as_posix()
               for p in self.job.pieces]
        self.assertEqual(sorted(out), ["a (png).jpg", "a.jpg", "sub/b.jpg"]
                         if "a (png).jpg" in out else
                         ["a (jpg).jpg", "a.jpg", "sub/b.jpg"])
        self.assertEqual(self.piece("a.jpg").size, 12.0)

    def test_what_is_no_photo_or_another_one_is_refused(self):
        piece, was = self.piece("a.jpg"), {"wide": 4000, "high": 3000}
        good = jpeg(1600, 1200)
        self.assertEqual(self.job.check(piece, good, was), "")
        # a camera held upright writes it lying, and the phone turns it
        self.assertEqual(self.job.check(piece, jpeg(1200, 1600), {
            "wide": 3000, "high": 4000}), "")
        for data, about in (
                (b"", was), (b"<html>", was), (good[:9], was), (good, {}),
                (jpeg(4000, 3000), was), (jpeg(1600, 900), was),
                (good, {"wide": 800, "high": 600}), (good[:36], was),
                (good, {"wide": 8000, "high": 6000}),
                (b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"
                 + struct.pack(">II", 1600, 1200) + b"\0" * 40, was),
                (good, {"wide": "4000", "high": 3000}),
                (b"RIFF\0\0\0\0WEBPVP8X" + b"\0" * 40, was)):
            with self.subTest(data[:12], about=about):
                self.assertNotEqual(self.job.check(piece, data, about), "")

    def test_what_is_there_already_is_not_done_again(self):
        piece = self.piece("a.jpg")
        self.job.keep(piece, b"small", "p")
        self.assertEqual(piece.item[1].read_bytes(), b"small")
        self.assertEqual((self.root / "in/a.jpg").read_bytes(),
                         jpeg(4000, 3000))
        again = photos(self.root / "in", self.root / "out", 1600)
        self.assertEqual(len(again.pieces), 2)
        self.assertEqual(again.about["skipped"], ["a.jpg"])

    def test_small_ones_never_go_among_the_originals(self):
        for out in ("in", "in/small", "."):
            with self.subTest(out), self.assertRaises(AtlasError):
                photos(self.root / "in", self.root / out)

    def test_sizes_are_read_from_each_kind(self):
        lossless = (b"RIFF\0\0\0\0WEBPVP8L\0\0\0\0\x2f"
                    + ((799 | 599 << 14).to_bytes(4, "little")) + b"\0" * 9)
        self.assertEqual(measure(lossless), ("webp", 800, 600))
        extended = (b"RIFF\0\0\0\0WEBPVP8X\0\0\0\0\0\0\0\0"
                    + (799).to_bytes(3, "little")
                    + (599).to_bytes(3, "little") + b"\0" * 9)
        self.assertEqual(measure(extended), ("webp", 800, 600))
        for bad in (b"", b"\xff\xd8\xff", b"\xff\xd8\xff\xe1\0\0", b"GIF89a"):
            with self.subTest(bad), self.assertRaises(
                    (AtlasError, struct.error)):
                measure(bad)


class TestLines(unittest.TestCase):
    def play(self, lines: Lines, *phones) -> None:
        """Phones that answer as they do, one piece each in turn."""
        hall = Hall()
        self.addCleanup(hall.close)
        players = [(Visitor(hall, f"P{n}").player, work)
                   for n, work in enumerate(phones)]
        hall.start(lines.job)
        for _ in range(500):
            if lines.job.over.is_set():
                return
            for player, work in players:
                task = hall.ask(player, 0)
                if "piece" in task:
                    row = json.loads(hall.fetch(player, task["piece"]))
                    hall.bring(player, task["piece"], json.dumps(
                        [work(v) for v in row]).encode(), {})
        self.fail("it did not end")

    def test_a_liar_is_found_and_all_it_said_is_done_again(self):
        lines = Lines("function work(l) {}", [str(n) for n in range(200)], 5)
        self.play(lines, lambda v: "0", str.upper, str.upper)
        self.assertEqual(lines.answers(), [str(n) for n in range(200)])
        self.assertEqual(len(lines.wrong), 1)

    def test_the_first_portion_of_each_phone_is_looked_at(self):
        lines = Lines("function work(l) {}", list("abcdefgh"), 1)
        three, four, five, six = lines.job.pieces[3:7]
        again, = lines._keep(three, b'["x"]', "A")
        self.assertEqual((again.refused, again.extra), ({"A"}, True))
        self.assertEqual(lines._keep(four, b'["x"]', "A"), [])
        self.assertEqual(len(lines._keep(five, b'["x"]', "B")), 1)
        self.assertEqual(lines._keep(six, b'["x"]', "B"), [])
        # and one in twelve, whoever did it
        self.assertEqual(len(lines._keep(lines.job.pieces[0], b'["x"]',
                                         "A")), 1)

    def test_two_that_differ_and_no_third_leave_a_gap(self):
        lines = Lines("function work(l) {}", ["a", "b"], 2)
        self.play(lines, lambda v: v + "1", lambda v: v + "2")
        self.assertEqual(lines.answers(), [None, None])

    def test_one_phone_alone_is_believed(self):
        lines = Lines("function work(l) {}", ["a", "b", "c"], 1)
        self.play(lines, lambda v: v + "1")
        self.assertEqual(lines.answers(), ["a1", "b1", "c1"])

    def test_answers_that_are_never_the_same_come_to_an_end(self):
        count = iter(range(10_000))
        lines = Lines("function work(l) {}", list("abcdef"), 1)
        self.play(lines, *[lambda v: str(next(count))] * 4)
        self.assertIn(None, lines.answers())

    def test_a_wrong_form_is_refused(self):
        lines = Lines("function work(l) {}", ["a", "b"], 2)
        piece = lines.job.pieces[0]
        self.assertEqual(lines.job.check(piece, b'["1", "2"]', {}), "")
        for data in (b"", b"[]", b'["1"]', b'["1", 2]', b'{"0": "1"}',
                     b"[" * 9000):
            with self.subTest(data[:9]):
                self.assertNotEqual(lines.job.check(piece, data, {}), "")


class TestTheGrammar(unittest.TestCase):
    form = plan_form(['Müll "x"', "Garden"], ["Kitchen"])

    def test_it_takes_plans_and_nothing_else(self):
        say = '{"do":"say","to":"","text":"Hi \u00e9"}'
        for text, fine in (
                ('{"steps":[]}', True), ('{"steps":[%s]}' % say, True),
                ('{"steps":[%s]}' % ",".join([say] * 4), True),
                ('{"steps":[%s]}' % ",".join([say] * 5), False),
                ('{"steps":[%s,]}' % say, False), ("", False),
                ('{"steps":[]} ', False),
                ('{"steps":[%s]}' % say.replace("Hi", "\n"), False),
                ('{"steps":[%s]}' % say.replace('"Hi \u00e9"', '""'), False),
                ('{"steps":[%s]}' % say.replace("Hi", "x" * 200), False),
                ('{"steps":[{"do":"photos","folder":"M\u00fcll \\"x\\"",'
                 '"longest":800,"type":"jpeg"}]}', True),
                ('{"steps":[{"do":"photos","folder":"/etc","longest":800,'
                 '"type":"jpeg"}]}', False)):
            with self.subTest(text[:60]):
                self.assertEqual(self.form.accepts(text), fine)

    def test_in_the_notation_of_llama_cpp(self):
        text = self.form.gbnf()
        self.assertTrue(text.startswith('root ::= "{\\"steps\\":["'))
        self.assertIn('"\\"M\u00fcll \\\\\\"x\\\\\\"\\""', text)
        self.assertIn('[^\\"\\\\\\x00', text)
        self.assertIn("{1,160}", text)
        self.assertEqual(text.count("("), text.count(")"))

    def test_any_model_can_be_held_to_it(self):
        wants = iter(["Sure! ", '{"steps":[', "{", '"do":"stop"', "}]", "}",
                      ""] * 9)

        def model(text):
            yield from (w for w in ("Sure!", '{"steps":[', '{"do":"stop"',
                                    "}]", "}", "") if w is not None)
        self.assertEqual(constrained(self.form, model),
                         '{"steps":[{"do":"stop"}]}')
        self.assertTrue(wants)


class TestTheWords(unittest.TestCase):
    def steps(self, text: str) -> list[tuple]:
        return [tuple(s.values()) for s in plan.understand(text, KNOWN)]

    def test_what_is_said_is_understood(self):
        photo = ("photos", "Garden", 1600, "jpeg")
        for text, *steps in (
                ("Please shrink the photos in garden.", photo),
                ("make smaller copies of the garden photos", photo),
                ("resize garden to 800 pixels as webp",
                 ("photos", "Garden", 800, "webp")),
                ("make the birthday mina pictures smaller for email",
                 ("photos", "Birthday_Mina", 1200, "jpeg")),
                ("tell the kitchen dinner is ready",
                 ("say", "Kitchen", "Dinner is ready")),
                ("let the bedroom know that tea is ready",
                 ("say", "Bed room", "Tea is ready")),
                ("In half an hour tell the bedroom to take the pills",
                 ("remind", 30, "Bed room", "Take the pills")),
                ("remind me in a quarter of an hour to call",
                 ("remind", 15, "", "Call")),
                ("run primes on numbers",
                 ("run", "primes.js", "numbers.txt")),
                ("shrink the garden photos and then stop", photo, ("stop",)),
                ("undo that", ("undo",)), ("how far are you", ("status",))):
            with self.subTest(text):
                self.assertEqual(self.steps(text), steps)

    def test_half_an_order_is_not_an_order(self):
        for text in ("shrink the photos in garden and delete the originals",
                     "shrink the photos in garden but not the big ones",
                     "do not shrink the photos in garden",
                     "never make the garden photos smaller", "do not stop",
                     "run primes on numbers and delete numbers",
                     "shrink the garden photos and post them online",
                     "shrink the photos in paris", "tell grandma hello",
                     "how many legs has a spider", "remind me to call", "",
                     "tell grandma hello and then stop",
                     "tell the kitchen", "in 0 minutes say hello",
                     "undo everything and delete garden"):
            with self.subTest(text):
                self.assertEqual(self.steps(text), [])

    def test_two_folders_that_could_be_meant_are_asked_about(self):
        known = plan.Known(("Holiday 2023", "Holiday 2024"))
        with self.assertRaisesRegex(plan.Unclear, "Which folder: Holiday"):
            plan.understand("shrink the holiday photos", known)

    def test_an_answer_is_strict_json_or_nothing(self):
        good = '{"steps":[{"do":"stop"}]}'
        form = KNOWN.form()
        self.assertEqual(plan.read_plan(good, form), [{"do": "stop"}])
        self.assertEqual(plan.read_plan(' {"steps": [{"do": "stop"}]}', form),
                         [{"do": "stop"}])
        for bad in (f"Sure! {good}", f"```{good}```", good * 2, good[:-1],
                    good.replace("stop", "none"), "1", "[" * 99_999,
                    '{"steps":[{"do":"stop"}],"more":1}'):
            with self.subTest(bad[:40]):
                self.assertEqual(plan.read_plan(bad, form), [])

    def test_the_prompt_says_what_the_page_says(self):
        text = plan.plan_prompt('do "it"', KNOWN)
        self.assertIn("You output only JSON. No extra text.", text)
        self.assertTrue(text.endswith('Sentence: "do \\"it\\""\nPlan:'))
        for line in text.splitlines():      # the examples are plans, too
            if line.startswith("Plan: "):
                with self.subTest(line):
                    self.assertTrue(KNOWN.form(1, none=True).accepts(line[6:]))


class TestTheModel(unittest.TestCase):
    def test_it_has_to_be_on_this_computer(self):
        for url in ("http://example.com", "https://127.0.0.1", "file:///x",
                    "http://127.0.0.1.example.com", "127.0.0.1:80"):
            with self.subTest(url), self.assertRaises(AtlasError):
                plan.Local(url)

    def answer(self, said: object, name: str = "") -> tuple[list, list]:
        model = plan.Local("http://127.0.0.1:1", name)
        with mock.patch.object(model, "_post", return_value=said) as post:
            return model.plan("fly me there", KNOWN), post.call_args_list

    def test_llama_cpp_gets_the_grammar_and_ollama_the_schema(self):
        good = '{"steps":[{"do":"stop"}]}'
        steps, (call,) = self.answer({"choices": [
            {"message": {"content": good}}]})
        self.assertEqual(steps, [{"do": "stop"}])
        self.assertEqual(call.args[1]["grammar"],
                         KNOWN.form(1, none=True).gbnf())
        steps, (call,) = self.answer({"message": {"content": good}}, "phi3")
        self.assertEqual(steps, [{"do": "stop"}])
        kinds = [s["properties"]["do"]["enum"][0] for s in call.args[1][
            "format"]["properties"]["steps"]["items"]["anyOf"]]
        self.assertEqual(sorted(kinds), sorted((
            "say", "remind", "status", "stop", "undo", "none", "photos",
            "run")))

    def test_none_is_nothing(self):
        for said in ('{"steps":[{"do":"none"}]}', "Sure!", ""):
            self.assertEqual(self.answer({"choices": [
                {"message": {"content": said}}]})[0], [])
        self.assertEqual(self.answer({})[0], [])

    def test_some_sentences_it_never_gets(self):
        model = plan.Local("http://127.0.0.1:1")
        with mock.patch.object(model, "_post") as post:
            for text in ("don't make them small", "delete the garden",
                         "send it to my brother"):
                self.assertEqual(model.plan(text, KNOWN), [])
        post.assert_not_called()

    def test_a_model_that_is_not_there_is_said(self):
        with self.assertRaisesRegex(AtlasError, "did not answer"):
            plan.Local("http://127.0.0.1:1", seconds=5).plan("x", KNOWN)


class TestTheBoss(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        orchestra.sample(self.root)
        self.now = 0.0
        self.hall = Hall()
        self.addCleanup(self.hall.close)
        self.boss = Boss(self.hall, House(
            self.root / "photos", None, self.root / "programs"),
            now=lambda: self.now)
        self.addCleanup(self.boss.close)

    def test_a_clear_and_harmless_order_is_done_at_once(self):
        self.assertIn("on their way", self.boss.hear("shrink the garden "
                                                     "photos"))
        self.assertTrue(until(lambda: self.hall.job is not None))
        self.assertEqual(len(self.hall.job.pieces), 3)
        self.assertEqual(self.boss.hear("stop"), "Stopped.")
        self.assertTrue(until(self.boss.idle))

    def test_code_waits_for_a_yes_of_the_same_person_in_time(self):
        ask = "run primes on numbers"
        self.assertIn("Yes or no?", self.boss.hear(ask, "A"))
        self.assertIn("A was asked", self.boss.hear("yes", "B"))
        self.assertIn("nothing was done", self.boss.hear("no", "A"))
        self.assertEqual(self.boss.hear("yes", "A"), plan.FAILED)
        self.boss.hear(ask, "A")
        self.now += 121
        self.assertEqual(self.boss.hear("yes", "A"), plan.FAILED)
        self.boss.hear(ask, "A")
        self.boss.hear("how far are you", "A")  # takes the question's place
        self.assertEqual(self.boss.hear("yes", "A"), plan.FAILED)
        self.assertIsNone(self.hall.job)
        with self.assertRaisesRegex(Refusal, "nobody said yes"):
            self.boss.act({"do": "run", "program": "primes.js",
                           "list": "numbers.txt"})

    def test_a_yes_is_for_one_time(self):
        self.boss.do = lambda step: ""
        self.boss.hear("undo that")
        self.boss.hear("yes")
        self.assertTrue(self.boss.agreed({"do": "undo"}))
        self.assertFalse(self.boss.agreed({"do": "undo"}))

    def test_what_a_model_made_of_it_is_always_said_back(self):
        self.boss.model = mock.Mock()
        self.boss.model.plan.return_value = [{"do": "stop"}]
        said = self.boss.hear("fly me to the moon")
        self.assertEqual(said, "I understood: stop the work. Yes or no?")
        # and what it makes up goes through the same strict reading
        self.boss.model.plan.return_value = [
            {"do": "photos", "folder": "/etc", "longest": 1600,
             "type": "jpeg"}]
        self.assertEqual(self.boss.hear("fly me to the moon"), plan.FAILED)

    def test_a_reminder_outlives_a_stop_and_waits_for_a_phone(self):
        self.boss.hear("in 5 minutes say take the pills")
        self.assertIn("1 reminder stays", self.boss.hear("stop"))
        # another sentence between, and the next stop is a first one again
        self.boss.hear("how far are you")
        self.assertIn("1 reminder stays", self.boss.hear("stop"))
        self.now += 299
        time.sleep(.6)
        self.assertEqual(len(self.boss.later), 1)
        self.now += 2                       # nobody is here to say it
        time.sleep(.6)
        self.assertEqual(len(self.boss.later), 1)
        self.assertGreater(self.boss.later[0].when, self.now)
        guest = Visitor(self.hall)
        self.now += 5
        self.assertTrue(until(lambda: not self.boss.later))
        self.assertEqual(json.loads(guest.get("/work")[1]),
                         {"say": "Take the pills"})
        self.boss.hear("in 5 minutes say hello")
        self.assertIn("1 reminder stays", self.boss.hear("stop"))
        self.assertEqual(self.boss.hear("stop"), "1 reminder dropped.")
        self.assertEqual(self.boss.hear("stop"), "Nothing was running.")

    def test_if_the_phone_is_gone_the_others_say_it(self):
        guest = Visitor(self.hall, "Kitchen")
        self.boss.hear("in 5 minutes tell the kitchen to come")
        guest.post("/leave", {})
        other = Visitor(self.hall, "Hall")
        self.now += 301
        self.assertEqual(json.loads(other.get("/work")[1]),
                         {"say": "For Kitchen: Come"})

    def test_taking_back_leaves_what_was_changed(self):
        made, kept = self.root / "a", self.root / "b"
        made.write_text("1")
        kept.write_text("1")
        what = Made()
        what.add(made)
        what.add(kept)
        kept.write_text("changed")
        self.assertEqual(what.undo(), (1, 1))
        self.assertFalse(made.exists())
        self.assertEqual(kept.read_text(), "changed")
        self.assertEqual(what.undo(), (0, 0))

    def test_photos_from_order_to_folder(self):
        guest = Visitor(self.hall)
        self.boss.hear("shrink the garden photos to 800")

        def play() -> None:
            while not self.boss.idle():
                task = json.loads(guest.get("/work")[1])
                if "piece" in task:
                    at = f"/piece/{task['piece']}"
                    _, wide, high = measure(guest.get(at)[1])
                    guest.ask("POST", at, jpeg(800, 600), **{
                        "X-About": json.dumps({"wide": wide, "high": high})})
        hand = threading.Thread(target=play)
        hand.start()
        hand.join(60)
        small = self.root / "photos (small)" / "Garden"
        self.assertEqual(sorted(p.name for p in small.iterdir()),
                         ["IMG_001.jpg", "IMG_002.jpg", "IMG_003.jpg"])
        self.boss.hear("undo that")
        self.boss.hear("yes")
        self.assertTrue(until(self.boss.idle))
        self.assertEqual(list(small.iterdir()), [])
        self.assertEqual(len(list((self.root / "photos/Garden").iterdir())), 3)


class TestTheCommand(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        orchestra.sample(self.root)

    def call(self, *words: object) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            status = orchestra.main([str(w) for w in words])
        return status, out.getvalue()

    def test_plan_says_what_it_would_do(self):
        folder = self.root / "photos"
        status, said = self.call("plan", folder, "shrink the garden photos "
                                 "then tell the kitchen hello", "--phones",
                                 "Kitchen")
        self.assertEqual(status, 0)
        self.assertEqual([json.loads(row)["do"] for row in said.splitlines()],
                         ["photos", "say"])
        self.assertEqual(self.call("plan", folder, "make tea"),
                         (1, plan.FAILED + "\n"))
        self.assertTrue(self.call("plan", folder, "--grammar")[1].startswith(
            "root ::= "))
        self.assertEqual(self.call("plan", folder)[0], 2)
        self.assertEqual(self.call("shrink", self.root / "nowhere")[0], 2)

    def test_a_list_is_run_by_phones_that_come(self):
        state = self.root / "state"
        seen: list[int] = []

        def phone() -> None:
            if not until(lambda: (state / "codes.json").exists()):
                return
            hall = mock.Mock(port=port, secret="", owner="")
            until(lambda: self._codes(state, hall))
            guest = None
            while guest is None or not guest.key:
                with contextlib.suppress(OSError):
                    guest = Visitor(hall)
            with contextlib.suppress(OSError, ValueError, KeyError):
                while True:
                    task = json.loads(guest.get("/work")[1])
                    if "error" in task:
                        return
                    if "piece" in task:
                        at = f"/piece/{task['piece']}"
                        row = json.loads(guest.get(at)[1])
                        guest.post(at, [f"<{v}>" for v in row])
                        seen.append(len(row))
        with contextlib.closing(Hall()) as hall:    # a port that is free
            port = hall.port
        hand = threading.Thread(target=phone, daemon=True)
        hand.start()
        status, said = self.call(
            "run", self.root / "programs/primes.js",
            self.root / "programs/numbers.txt", "--host", "127.0.0.1",
            "--port", port, "--state", state)
        hand.join(30)
        self.assertEqual(status, 0, said)
        self.assertIn("400 of 400 lines are done", said)
        numbers = (self.root / "programs/numbers.txt").read_text().split()
        self.assertEqual((self.root / "programs/primes-numbers.out")
                         .read_text().split(), [f"<{n}>" for n in numbers])
        self.assertEqual(sum(seen), 400)
        if os.name == "posix":
            self.assertEqual((state / "codes.json").stat().st_mode & 0o777,
                             0o600)
        self.assertGreater(orchestra.State(state).paces()["P"]["run"], 0)

    @staticmethod
    def _codes(state: Path, hall: mock.Mock) -> bool:
        found = orchestra.State(state).codes()
        hall.secret = found.get("secret", "")
        return bool(found)

    def test_the_codes_stay_from_one_evening_to_the_next(self):
        state = orchestra.State(self.root / "s")
        self.assertEqual(state.codes(), {})
        with contextlib.closing(Hall()) as hall:
            state.keep(hall)
            self.assertEqual(state.codes(), {"secret": hall.secret,
                                             "owner": hall.owner})
        state.wrote("A", "run", 2, 4)
        with open(state.log, "a", encoding="utf-8") as handle:
            handle.write('["cut off", 1')
        self.assertEqual(state.paces(), {"A": {"run": 2.0}})
        state.keys.write_text("[]")
        self.assertEqual(state.codes(), {})

    def test_a_port_in_use_is_said(self):
        with contextlib.closing(Hall()) as hall:
            status, said = self.call(
                "shrink", self.root / "photos", "--host", "127.0.0.1",
                "--port", hall.port, "--state", self.root / "s")
        self.assertEqual(status, 2)
        self.assertIn("cannot be used", re.sub(r"\s+", " ", said))


if __name__ == "__main__":
    unittest.main()
