"""How often recollect finds the chat in which something was said.

    python scripts/measure_recollect.py longmemeval_s_cleaned.json [--tune]

LongMemEval (Wu and others, 2024, arXiv:2410.10813; MIT licence) asks 500
questions, each about its own history of some fifty chats, and says in which of
them the answer lies. The file is at
https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned

The question is typed into recollect as it stands. 30 questions have no answer
in the history and are left out, as others do. A third of the rest, chosen by
the hash of its name, was looked at while the search was made (``--tune``).
What is printed without that is of the other two thirds.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from multiprocessing import Pool
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from atlas.systems.recollect_files import Chat, Turn  # noqa: E402
from atlas.systems.recollect_store import Store  # noqa: E402

PLACES = (1, 3, 5, 10)


def for_making(ident: str) -> bool:
    return int(hashlib.sha256(ident.encode()).hexdigest(), 16) % 3 == 0


def place(row: dict[str, Any]) -> tuple[str, list[int]]:
    """At which places the chats with the answer came."""
    with tempfile.TemporaryDirectory() as folder:
        store = Store(Path(folder) / "memory.db", lambda: 1.9e9)
        store.db.execute("PRAGMA synchronous = OFF")
        names = []
        for n, (name, day, said) in enumerate(zip(
                row["haystack_session_ids"], row["haystack_dates"],
                row["haystack_sessions"])):
            at = datetime.strptime(day, "%Y/%m/%d (%a) %H:%M").replace(
                tzinfo=timezone.utc).timestamp()
            turns = [Turn(t["role"] == "user", t["content"], at)
                     for t in said if t["content"].strip()]
            if turns:
                store.add(Chat("other", str(n), "", turns, untitled=True))
                names.append(name)
        found = [names[f.chat - 1] for f in store.find(row["question"], 50)]
        store.close()
    return row["question_type"], sorted(
        found.index(a) + 1 if a in found else 999
        for a in set(row["answer_session_ids"]))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--tune", action="store_true")
    args = parser.parse_args()
    rows = [r for r in json.loads(args.file.read_text("utf-8"))
            if not r["question_id"].endswith("_abs")
            and for_making(r["question_id"]) == args.tune]
    kinds: dict[str, list[list[int]]] = defaultdict(list)
    with Pool() as pool:
        for kind, places in pool.imap_unordered(place, rows, 4):
            kinds[kind].append(places)
            kinds["all"].append(places)
    print(f"{'':28}{'':>4}" + "".join(f"  one in {n:<2}" for n in PLACES)
          + "  all in 5")
    for kind, found in sorted(kinds.items()):
        share = [sum(p[0] <= n for p in found) / len(found) for n in PLACES]
        whole = sum(p[-1] <= 5 for p in found) / len(found)
        print(f"{kind:28}{len(found):>4}" + "".join(
            f"{s:>10.1%}" for s in (*share, whole)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
