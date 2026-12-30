"""How well `orchestra` shares work, and how well it understands.

    python scripts/measure_orchestra.py
    python scripts/measure_orchestra.py --model http://127.0.0.1:8080
    python scripts/measure_orchestra.py --browsers

The first sends made-up pieces of work through both ways of sharing, on a clock
that is only counted, and reads the sentences of ``orchestra_sentences.json``
with the forms alone. ``--model`` asks a llama-server for what the forms do not
know, with the grammar and, to compare, without it. ``--browsers`` lets four
real browsers, slowed down by different amounts, make real photos smaller. It
needs node, Playwright and Pillow.
"""

from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from atlas.errors import AtlasError  # noqa: E402
from atlas.systems import orchestra_plan as plan  # noqa: E402
from atlas.systems.orchestra_hall import Hall  # noqa: E402
from atlas.systems.orchestra_share import Learned, Turns  # noqa: E402
from atlas.systems.orchestra_work import photos  # noqa: E402
from atlas.systems.phone_orchestra_under_laptop_command import (  # noqa: E402
    played)

KNOWN = plan.Known(("Holiday 2024", "Garden", "Birthday Mina"),
                   ("Kitchen", "Bedroom"))
#: Seconds that each of ten old phones needs for a piece of size 1.
PACES = (1, 1.2, 1.5, 2, 2, 2.5, 3, 3, 5, 9)


def sharing() -> None:
    print("ten phones, the slowest nine times as slow as the fastest")
    for count in (12, 40, 200):
        turns = learned = best = 0.0
        for seed in range(20):
            sizes = [random.Random(seed * 1000 + n).uniform(1, 12)
                     for n in range(count)]
            turns += played(Turns(), PACES, sizes, seed)[0] / 20
            learned += played(Learned(), PACES, sizes, seed)[0] / 20
            best += max(sum(sizes) / sum(1 / p for p in PACES),
                        max(sizes)) / 20
        print(f"  {count:>3} pieces: one after the other {turns:6.0f} s, "
              f"learned {learned:4.0f} s, at the very best {best:4.0f} s, "
              f"{turns / learned:.1f} times as fast")


def right(steps: list[plan.Step], do: str, what: str) -> bool:
    if not do:
        return not steps
    if len(steps) != 1 or steps[0]["do"] != do:
        return False
    if do == "photos":
        return bool(steps[0]["folder"] == what)
    if do == "say":
        return bool(steps[0]["to"] == what)
    return do != "remind" or steps[0]["minutes"] == int(what)


class Free(plan.Local):
    """The same model without the grammar."""

    def _post(self, path: str, body: dict) -> dict:  # type: ignore
        return super()._post(path, {k: v for k, v in body.items()
                                    if k != "grammar"})


def reading(model: plan.Local | None, name: str, show: bool,
            halves: tuple[str, ...]) -> None:
    rows = json.loads((ROOT / "scripts/orchestra_sentences.json").read_text(
        encoding="utf-8"))
    for half in halves:
        good = wrong = nothing = 0
        began = time.monotonic()
        for text, do, what in rows[half]:
            try:
                steps = plan.understand(text, KNOWN, model)
            except plan.Unclear:
                steps = []
            fine = right(steps, do, what)
            good += fine
            nothing += not fine and not steps
            wrong += not fine and bool(steps)
            if show and not fine:
                print(f"      {text}: {steps}")
        print(f"  {name:<22}{half:<5} {good:>2} of {len(rows[half])} right, "
              f"{nothing:>2} not understood, {wrong:>2} wrong, "
              f"{(time.monotonic() - began) / len(rows[half]):.2f} s each")


_PHONES = """
const {chromium} = require('playwright');
(async () => {
  const [url, slow] = process.argv.slice(2);
  const browser = await chromium.launch();
  for (const [n, rate] of slow.split(',').entries()) {
    const page = await (await browser.newContext()).newPage();
    const cdp = await page.context().newCDPSession(page);
    await cdp.send('Emulation.setCPUThrottlingRate', {rate: +rate});
    await page.goto(url);
    await page.fill('#name', 'P' + (n + 1));
    await page.click('button');
    await page.waitForSelector('#stage:not([hidden])', {timeout: 60000});
  }
  console.log('all in');
  process.stdin.resume();
  process.stdin.on('end', () => browser.close().then(() => process.exit()));
})();
"""


def browsers(slow: str = "1,2,4,12", count: int = 40) -> None:
    from PIL import Image
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "in").mkdir()
        luck = random.Random(1)
        for n in range(count):
            wide = luck.choice((1600, 2400, 3200, 4000))
            small = Image.frombytes("RGB", (80, 60), luck.randbytes(14400))
            small.resize((wide, wide * 3 // 4), Image.Resampling.BICUBIC).save(
                root / "in" / f"{n:03}.jpg", quality=92)
        (root / "phones.js").write_text(_PHONES)
        for name, way in (("one after the other", Turns()),
                          ("learned", Learned())):
            hall = Hall(way)
            node = subprocess.Popen(
                ["node", str(root / "phones.js"), hall.address(), slow],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            assert node.stdout and node.stdin
            node.stdout.readline()
            job = photos(root / "in", root / name)
            began = time.monotonic()
            hall.start(job)
            job.over.wait(200)
            took = time.monotonic() - began
            print(f"  {name:<20} {job.done} of {count} photos in {took:5.1f} "
                  "s, each browser did " + ", ".join(str(p.done) for p in
                                                     hall.players.values()))
            node.stdin.close()
            node.wait()
            hall.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", metavar="URL")
    parser.add_argument("--browsers", action="store_true")
    parser.add_argument("--show", action="store_true",
                        help="print each sentence that was misunderstood")
    parser.add_argument("--tune", action="store_true",
                        help="leave the sentences alone that were kept aside")
    args = parser.parse_args()
    halves = ("try",) if args.tune else ("try", "kept")
    try:
        if args.browsers:
            print("four browsers, slowed down 1, 2, 4 and 12 times")
            browsers()
            return 0
        if not args.model:
            sharing()
        print("sentences")
        reading(None, "forms alone", args.show, halves)
        if args.model:
            reading(plan.Local(args.model, seconds=120), "and a model",
                    args.show, halves)
            reading(Free(args.model, seconds=120), "without its grammar",
                    False, halves)
    except AtlasError as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
