"""Old phones help a computer with its work, and one sentence is enough to begin.

A phone scans a code, and its browser is the helper. Nothing is installed on it.
Together they make a folder of photos smaller, or run a small program of yours
over a long list, and they can speak a sentence in the room where they are.

    orchestra play Pictures/                begin, and say what to do
    orchestra shrink Pictures/              make smaller copies of all photos
    orchestra run primes.js numbers.txt     your function, for each line
    orchestra plan Pictures/ "a sentence"   what it would understand
    orchestra sample                        something to try it on

Everything stays in your Wi-Fi. The originals are only read, and what comes back
from a phone is checked before it is kept. Use it at home, and not in the Wi-Fi
of a café: what goes between the phones and the computer is not encrypted.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import struct
import sys
import textwrap
import threading
import zlib
from pathlib import Path
from typing import Any

from ..console import GONE, done, reader_left, use_utf8_stdout
from ..errors import AtlasError
from .orchestra_boss import Boss, House
from .orchestra_hall import Hall
from .orchestra_plan import (FAILED, Known, Local, Unclear, read_plan,
                             understand)
from .orchestra_qr import code, for_terminal
from .orchestra_share import train_on_log

PORT = 8787
#: So many pieces of earlier evenings are read to know how fast a phone is.
REMEMBERED = 5000


class State:
    """What is kept from one evening to the next: the codes, so that phones
    find back by themselves, and how fast each was."""

    def __init__(self, folder: Path):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.keys, self.log = folder / "codes.json", folder / "pace.jsonl"
        self.lock = threading.Lock()

    def codes(self) -> dict[str, str]:
        try:
            found = json.loads(self.keys.read_text(encoding="utf-8"))
            return {n: str(found[n]) for n in ("secret", "owner")}
        except (OSError, ValueError, KeyError, TypeError):
            return {}

    def keep(self, hall: Hall) -> None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        with open(os.open(self.keys, flags, 0o600), "w",
                  encoding="utf-8") as handle:
            json.dump({"secret": hall.secret, "owner": hall.owner}, handle)

    def paces(self) -> dict[str, dict[str, float]]:
        rows = []
        try:
            lines = self.log.read_text(encoding="utf-8").splitlines()
        except (OSError, ValueError):
            return {}
        for line in lines[-REMEMBERED:]:
            try:
                name, kind, size, seconds = json.loads(line)
                rows.append((str(name), str(kind), float(size),
                             float(seconds)))
            except (ValueError, TypeError):
                continue                    # it was cut off in the middle
        return train_on_log(rows)

    def wrote(self, name: str, kind: str, size: float, took: float) -> None:
        with self.lock, open(self.log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps([name, kind, round(size, 3),
                                     round(took, 4)]) + "\n")


def _fill(text: str) -> str:
    return textwrap.fill(text, 79, break_long_words=False,
                         break_on_hyphens=False)


def _open(args: argparse.Namespace) -> Hall:
    state = State(args.state)
    try:
        hall = Hall(host=args.host, port=args.port, **state.codes())
    except OSError as exc:
        raise AtlasError(f"port {args.port} cannot be used: {exc.strerror}. "
                         "Is it running already? --port takes another") \
            from None
    state.keep(hall)
    hall.paces, hall.wrote = state.paces(), state.wrote
    return hall


def _invite(hall: Hall, owner: bool = False) -> str:
    where = hall.address(owner)
    who = "This code is for the phone that gives the orders. Keep it to " \
          "yourself." if owner else "Scan this with each phone that helps."
    return f"\n{for_terminal(code(where))}\n\n{who}\nOr open {where}\n"


def _news(hall: Hall) -> None:
    with hall.lock:
        notes, hall.notes[:] = list(hall.notes), []
    for note in notes:
        print(f"  {note}", flush=True)


def _work(args: argparse.Namespace, order: Any) -> int:
    """One piece of work with whichever phones come, and then the end."""
    hall = _open(args)
    boss = Boss(hall, House())
    print(_invite(hall), flush=True)
    answer: list[str] = []
    fault: list[BaseException] = []

    def go() -> None:
        try:
            answer.append(order(boss))
        except BaseException as exc:        # shown by the main thread
            fault.append(exc)
    hand = threading.Thread(target=go, daemon=True)
    hand.start()
    try:
        shown = ""
        while hand.is_alive():
            hand.join(.3)
            _news(hall)
            now = f"  {boss.status()}"[:78]
            if now != shown and sys.stdout.isatty():
                print(f"\r{now:<78}", end="", flush=True)
                shown = now
        if shown:
            print()
        if fault:
            raise fault[0]
        with hall.lock:
            row = sorted(hall.players.values(), key=lambda p: -p.done)
        for player in row:
            print(f"  {player.name:<24} did {player.done:,}")
        print(_fill(answer[0]))
        return 1 if hall.job and hall.job.lost else 0
    finally:
        hall.stop_work()
        boss.close()
        hall.close()


def _play(args: argparse.Namespace) -> int:
    if not args.folder.is_dir():
        raise AtlasError(f"{args.folder} is not a folder")
    hall = _open(args)
    house = House(args.folder, args.to, args.programs)
    boss = Boss(hall, house, _model(args), print_=lambda t: print(
        f"  {t}", flush=True))
    try:
        print(_invite(hall, args.conductor))
        folders = ", ".join(list(boss.known().folders)[:6])
        print(_fill(f"Folders with photos: {folders or 'none'}."))
        print(_fill("Now say what to do, such as: make the photos in "
                    f"{next(iter(house.folders()), 'a folder')} smaller. "
                    "\"conductor\" shows the code for a phone that may give "
                    "orders, \"code\" the one for the others, \"bye\" ends."))
        ended = threading.Event()

        def typed() -> None:
            for line in sys.stdin:
                word = line.strip().lower()
                if word in ("bye", "exit", "quit"):
                    ended.set()
                    return
                if word in ("conductor", "code"):
                    print(_invite(hall, word == "conductor"), flush=True)
                elif word:
                    print(f"  {boss.hear(line.strip())}", flush=True)
        threading.Thread(target=typed, daemon=True).start()
        while not ended.wait(.3):
            _news(hall)
        return 0
    finally:
        hall.stop_work()
        boss.close()
        hall.close()


def _model(args: argparse.Namespace) -> Local | None:
    return Local(args.model, args.name or "") if args.model else None


def _plan(args: argparse.Namespace) -> int:
    house = House(args.folder, None, args.programs)
    known = Known(tuple(house.folders()), tuple(args.phones),
                  tuple(house.files(".js")), tuple(house.files(".txt")))
    if args.grammar:
        print(known.form(1, none=True).gbnf(), end="")
        return 0
    if not args.sentence:
        raise AtlasError("which sentence?")
    try:
        steps = understand(args.sentence, known, _model(args))
    except Unclear as exc:
        print(exc)
        return 1
    steps = read_plan(json.dumps({"steps": steps}), known.form())
    if not steps:
        print(FAILED)
        return 1
    for step in steps:
        print(json.dumps(step, ensure_ascii=False))
    return 0


def picture(wide: int, high: int, luck: random.Random) -> bytes:
    """A made-up photo as a PNG: hills in the evening."""
    top = [luck.randrange(120, 256) for _ in range(3)]
    low = [luck.randrange(20, 120) for _ in range(3)]
    hills = [(luck.uniform(.45, .8), luck.uniform(.02, .1),
              luck.uniform(100, 500), luck.uniform(0, 6)) for _ in range(3)]
    small, rows = 8, []
    line = [min(int(high * (at + swing * (abs((x / width + off) % 2 - 1))))
                for at, swing, width, off in hills)
            for x in range(0, wide, small)]
    for y in range(high):
        part = y / high
        sky = bytes(int(a + (b - a) * part) for a, b in zip(top, low))
        dark = bytes(int(c * (1.2 - part) * .5) for c in low)
        rows.append(b"\0" + b"".join((sky if y < edge else dark) * small
                                     for edge in line)[:wide * 3])

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(
            ">I", zlib.crc32(kind + data))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(
        ">IIBBBBB", wide, high, 8, 2, 0, 0, 0)) + chunk(
        b"IDAT", zlib.compress(b"".join(rows), 1)) + chunk(b"IEND", b"")


PROGRAM = """// Is this number a prime? One answer for each line of the list.
function work(line) {
  const n = Number(line);
  for (let d = 2; d * d <= n; d++) {
    if (n % d === 0) return line + ' = ' + d + ' x ' + n / d;
  }
  return line + ' is prime';
}
"""


def sample(to: Path) -> None:
    """Some pictures, a program and a list to try it on."""
    luck = random.Random(37)
    for folder, count in (("Holiday 2024", 5), ("Garden", 3)):
        (to / "photos" / folder).mkdir(parents=True, exist_ok=True)
        for n in range(count):
            wide = luck.choice((2400, 3200, 4000))
            (to / "photos" / folder / f"IMG_{n + 1:03}.png").write_bytes(
                picture(wide, wide * 3 // 4, luck))
    (to / "programs").mkdir(exist_ok=True)
    (to / "programs/primes.js").write_text(PROGRAM, encoding="utf-8")
    (to / "programs/numbers.txt").write_text("".join(
        f"{luck.randrange(10 ** 13, 10 ** 14) | 1}\n" for _ in range(400)),
        encoding="utf-8")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="orchestra", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    verbs = parser.add_subparsers(dest="verb", required=True)

    def verb(name: str, words: str) -> argparse.ArgumentParser:
        return verbs.add_parser(name, help=words, description=words)

    def net(one: argparse.ArgumentParser) -> None:
        one.add_argument("--host", default="0.0.0.0",
                         help="where to listen (%(default)s: the home network)")
        one.add_argument("--port", type=int, default=PORT)
        one.add_argument("--state", type=Path,
                         default=Path.home() / ".orchestra",
                         help="where the codes and the phones' speed are kept")

    def model(one: argparse.ArgumentParser) -> None:
        one.add_argument("--programs", type=Path, metavar="FOLDER",
                         help="a folder with .js programs and .txt lists")
        one.add_argument("--model", metavar="URL", help="a language model on "
                         "this computer, for what is not understood")
        one.add_argument("--name", help="its name, if it runs in Ollama")
    one = verb("play", "Begin, and do what is said.")
    one.add_argument("folder", type=Path)
    one.add_argument("--to", type=Path, help="where small photos go (next to "
                     "the folder, with \"(small)\" after its name)")
    one.add_argument("--conductor", action="store_true", help="begin with the "
                     "code for a phone that may give orders")
    model(one)
    net(one)
    one = verb("shrink", "Make smaller copies of all photos in a folder.")
    one.add_argument("folder", type=Path)
    one.add_argument("--to", type=Path)
    one.add_argument("--longest", type=int, default=1600,
                     help="pixels on the longer side (%(default)s)")
    one.add_argument("--type", choices=("jpeg", "webp"), default="jpeg")
    net(one)
    one = verb("run", "Run function work(line) for each line of a list.")
    one.add_argument("program", type=Path)
    one.add_argument("list", type=Path)
    one.add_argument("--to", type=Path, help="the file for the answers")
    net(one)
    one = verb("plan", "Say what a sentence would be understood as.")
    one.add_argument("folder", type=Path)
    one.add_argument("sentence", nargs="?")
    one.add_argument("--phones", nargs="*", default=[], metavar="NAME")
    one.add_argument("--grammar", action="store_true",
                     help="print the grammar that a model is held to")
    model(one)
    one = verb("sample", "Make up some photos, a program and a list.")
    one.add_argument("to", type=Path, nargs="?",
                     default=Path("orchestra-sample"))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    use_utf8_stdout()
    try:
        if args.verb == "play":
            return done(_play(args))
        if args.verb == "plan":
            return done(_plan(args))
        if args.verb == "sample":
            sample(args.to)
            print(f"8 made-up photos, a program and a list are in {args.to}. "
                  f"Try:\n\n    orchestra shrink {args.to / 'photos'}\n"
                  f"    orchestra run {args.to / 'programs' / 'primes.js'} "
                  f"{args.to / 'programs' / 'numbers.txt'}")
            return done(0)
        if args.verb == "shrink":
            if not args.folder.is_dir():
                raise AtlasError(f"{args.folder} is not a folder")
            root = args.folder.resolve()
            out = args.to or root.with_name(f"{root.name} (small)")
            step = {"longest": args.longest, "type": args.type}
            code_ = _work(args, lambda boss: boss.shrink(step, root, out))
            print(f"They are in {out}")
            return done(code_)
        return done(_work(args, lambda boss: boss.run(
            {}, args.program, args.list, args.to)))
    except KeyboardInterrupt:
        return 130
    except (AtlasError, OSError, UnicodeDecodeError) as error:
        if reader_left(error):
            return GONE
        print(_fill(f"orchestra: {error}"), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
