"""How many real fake adverts jobcheck finds, and how often it cries wolf.

    python scripts/measure_jobcheck.py fake_job_postings.csv [--tune]
    python scripts/measure_jobcheck.py fake_job_postings.csv --learn
    python scripts/measure_jobcheck.py train.csv val.csv test.csv [--tune]

The Employment Scam Aegean Dataset holds 17,880 adverts that a job site showed
from 2012 to 2014. Its own people marked 866 of them as fakes. The file is at
https://huggingface.co/datasets/victor/real-or-fake-fake-jobposting-prediction
and said to be in the public domain (CC0).

Fakes come in copies: one person posts the same advert in fifty towns. If some
copies are looked at while a program is made and others are used to try it, it
seems far better than it is. Here all adverts that are alike stand on one side,
and each of them counts once. Half of these groups were looked at while the
signs were written (``--tune``); what is printed without that is of the others.

With ``--learn`` a program learns from the words of one half, and is asked about
the other: once with the copies on both sides, and once with them apart.

The last form is for messages that people received and reported, from
https://huggingface.co/datasets/rasheq/scam-shield-sms (CC BY 4.0; Agarwal and
others, "Fishing for Smishing", 2025; Mishra and Soni, 2022; Nahapetyan and
others, 2024; Nazario; Metsis and others, 2006). Those that a program wrote for
it are left out. Numbers and addresses are masked there, and get one here. In a
first try the halves were made before that and in a second one after it, so that
what counts as not looked at is what was in neither.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import math
import re
import sys
from collections import Counter
from multiprocessing import Pool
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from atlas.systems.jobcheck_signs import check  # noqa: E402
from atlas.systems.jobcheck_text import of_text  # noqa: E402

PARTS = ("title", "company_profile", "description", "requirements",
         "benefits")


def marks(row: dict[str, str]) -> list[str]:
    """Adverts that are alike share one of these: the same words about the
    company, or two of the eight smallest hashes of six words in a row."""
    words = re.findall(r"[a-z]+", (row["description"] + " "
                                   + row["requirements"]).lower())
    runs = {" ".join(words[n:n + 6]) for n in range(max(1, len(words) - 5))}
    found = []
    for salt in range(6):
        low = sorted(hashlib.blake2b(r.encode(), digest_size=8, salt=bytes(
            [salt])).hexdigest() for r in runs)[:2]
        found.append(f"{salt}" + "".join(low))
    about = " ".join(row["company_profile"].split())
    return found + ([about[:300]] if len(about) > 40 else [])


def looked(row: dict[str, str]) -> tuple[list[str], str, list[str], bool]:
    post = of_text(html.unescape("\n".join(row[p] for p in PARTS)))
    said = check(post)
    return (marks(row), said.verdict, [s.name for s in said.signs],
            "pay" in said.facts)


def groups(rows: list[list[str]]) -> list[int]:
    """The number of the first advert that each is like."""
    up = list(range(len(rows)))

    def top(n: int) -> int:
        while up[n] != n:
            up[n] = up[up[n]]
            n = up[n]
        return n
    first: dict[str, int] = {}
    for n, found in enumerate(rows):
        for mark in found:
            if mark in first:
                a, b = sorted((top(n), top(first[mark])))
                up[b] = a
            else:
                first[mark] = n
    return [top(n) for n in range(len(rows))]


FILLED = (("<PHONE_NUMBER>", "3000-8000"), ("<NUMBER>", "5000"),
          ("<EMAIL_ADDRESS>", "x@company.example"),
          ("<URL>", "https://link.example"))


def messages(files: list[Path], tune: bool) -> int:
    def first(text: str) -> bool:
        return int(hashlib.sha256(f"jobcheck 1{text}".encode()).hexdigest(),
                   16) % 2 == 0
    counts: dict[str, Counter[str]] = {}
    for path in files:
        with open(path, encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                text = row["text"]
                for mask, given in FILLED:
                    text = text.replace(mask, given)
                kind = "about a job" if row["family"] == "job_task" else \
                    f"honest, {row['channel']}" if row["label"] == "safe" \
                    else ""
                if row["origin"] != "written" and kind and tune == (
                        first(row["text"]) or first(text)):
                    counts.setdefault(kind, Counter())[
                        check(of_text(text)).verdict] += 1
    for kind, found in sorted(counts.items()):
        total = sum(found.values())
        print(f"{kind:16}{total:>7,}  " + ", ".join(
            f"{name} {n / total:.1%}" for name, n in found.most_common()))
    return 0


def learned(rows: list[dict[str, Any]], first: list[bool]) -> float:
    """What part of the fakes in the second half a naive Bayes finds, if it
    may suspect 3 honest adverts in 100."""
    words = [frozenset(re.findall(r"[a-z]{3,}", " ".join(
        row[p] for p in PARTS).lower())) for row in rows]
    fakes = [row["fraudulent"] == "1" for row in rows]
    counts: dict[bool, Counter[str]] = {True: Counter(), False: Counter()}
    size: Counter[bool] = Counter()
    for found, fake, mine in zip(words, fakes, first):
        if mine:
            counts[fake].update(found)
            size[fake] += 1
    weight = {w: math.log((counts[True][w] + .1) / (size[True] + .2))
              - math.log((counts[False][w] + .1) / (size[False] + .2))
              for w in counts[True] | counts[False]}
    marks_: dict[bool, list[float]] = {True: [], False: []}
    for found, fake, mine in zip(words, fakes, first):
        if not mine:
            marks_[fake].append(sum(weight.get(w, 0.0) for w in found))
    line = sorted(marks_[False], reverse=True)[len(marks_[False]) * 3 // 100]
    return sum(m > line for m in marks_[True]) / len(marks_[True])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, nargs="+")
    parser.add_argument("--tune", action="store_true")
    parser.add_argument("--learn", action="store_true")
    parser.add_argument("--show", metavar="SIGN", help="print honest adverts "
                        "of the first half in which this was found")
    args = parser.parse_args()
    csv.field_size_limit(1 << 30)
    with open(args.file[0], encoding="utf-8", newline="") as handle:
        if "family" in handle.readline():
            return messages(args.file, args.tune)
    with open(args.file[0], encoding="utf-8", newline="") as handle:
        rows: list[dict[str, Any]] = list(csv.DictReader(handle))
    if args.learn:
        with Pool() as pool:
            alike = groups(pool.map(marks, rows, 200))

        def half(name: str) -> bool:
            return int(hashlib.sha256(name.encode()).hexdigest(), 16) % 2 == 0
        for name, first in (
                ("copies on both sides", [half(r["job_id"]) for r in rows]),
                ("copies kept apart", [half(rows[g]["job_id"])
                                       for g in alike])):
            print(f"{name:24}{learned(rows, first):.0%} of the fakes found")
        return 0
    with Pool() as pool:
        said = pool.map(looked, rows, 200)
    group = groups([s[0] for s in said])
    seen: set[int] = set()
    tried: Counter[bool] = Counter()
    verdicts: Counter[tuple[bool, str]] = Counter()
    signs: Counter[tuple[bool, str]] = Counter()
    for n, row in enumerate(rows):
        half = int(hashlib.sha256(rows[group[n]]["job_id"].encode()
                                  ).hexdigest(), 16) % 2 == 0
        if group[n] in seen or half != (args.tune or bool(args.show)):
            continue
        seen.add(group[n])
        fake = row["fraudulent"] == "1"
        tried[fake] += 1
        verdicts[fake, said[n][1]] += 1
        signs.update((fake, s) for s in said[n][2])
        if args.show in said[n][2] and not fake:
            words = next(s.words for s in check(of_text(html.unescape(
                "\n".join(row[p] for p in PARTS)))).signs
                if s.name == args.show)
            print(f"  {words}")
    if args.show:
        return 0
    print(f"{len(rows):,} adverts, {len(set(group)):,} that are not alike; of "
          f"these {tried[True]} fake and {tried[False]:,} honest ones tried\n")
    print(f"{'':26}{'of the fakes':>14}{'of the honest':>16}")
    for name, table in (("", verdicts), ("signs", signs)):
        print(name)
        for one in sorted({k[1] for k in table}, key=lambda o: (
                -table[True, o])):
            print(f"  {one:24}" + "".join(
                f"{table[f, one] / max(1, tried[f]):>14.1%}"
                for f in (True, False)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
