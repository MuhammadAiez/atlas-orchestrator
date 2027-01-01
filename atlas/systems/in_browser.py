"""jobcheck, luckcheck and agentgate for the website, where they run in the
browser.

The pages ``is-this-job-real.html``, ``was-it-luck.html`` and
``what-can-my-ai-do.html`` load Python itself, as WebAssembly, and this module
with those programs. So what they answer is
what the installed programs answer: it is the same code. A page hands over what
somebody typed or a file, and gets back what to show. Nothing leaves the browser.
"""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping

from .._version import __version__
from ..errors import AtlasError
from . import agentgate_known, jobcheck, luckcheck, luckcheck_show
from . import luckcheck_prices as prices
from .jobcheck_show import SAMPLE
from .jobcheck_signs import STOP, Checked, check
from .jobcheck_text import LARGEST, load, of_text
from .luckcheck_rules import rule
from .luckcheck_test import Terms
from .luckcheck_test import check as tested


def _file(data: bytes, name: str, kinds: set[str]) -> Path:
    """What somebody opened, as a file of a kind that is known."""
    end = Path(name).suffix.lower()
    path = Path(tempfile.mkdtemp()) / f"file{end if end in kinds else '.txt'}"
    path.write_bytes(data)
    return path


def marked(found: Checked) -> list[list[Any]]:
    """The text in pieces, each with whether a sign was found in it."""
    text = found.post.text
    spots = []
    for sign in found.signs:
        words = r"\s+".join(map(re.escape, sign.words.strip(". ").split()))
        if words and (spot := re.search(words, text)):
            spots.append(spot.span())
    out: list[list[Any]] = []
    at = 0
    for begin, end in sorted(spots):
        if begin < at:                      # two signs in one sentence
            begin = at
        if end <= begin:
            continue
        if text[at:begin]:
            out.append([text[at:begin], False])
        out.append([text[begin:end], True])
        at = end
    if text[at:]:
        out.append([text[at:], False])
    return out


def job(asked: Mapping[str, Any], data: bytes | None) -> dict[str, Any]:
    """What is wrong with a post, for a page to show."""
    if data is not None:
        if len(data) > LARGEST:
            raise AtlasError("this file is too large for a job post")
        post = load(_file(data, str(asked.get("name", "")), jobcheck.KINDS))
    else:
        post = of_text(str(asked.get("text", ""))[:LARGEST])
    if not post.text.strip():
        raise AtlasError("there is nothing to read yet. Paste the post or the "
                         "message first")
    found = check(post)
    return {
        "verdict": found.verdict, "meaning": jobcheck.VERDICTS[found.verdict],
        "text": marked(found),
        "signs": [{"stop": s.level == STOP, "title": s.title, "why": s.why}
                  for s in found.signs],
        "hidden": [{"how": h.how, "text": h.text[:300]}
                   for h in found.hidden],
        "facts": [[k, v] for k, v in found.facts.items()],
        "asked": found.asked,
        "missing": [jobcheck.QUESTIONS[m] for m in found.missing],
        "letter": "" if found.verdict == "stop" else jobcheck.letter(found)}


#: Which ideas were tried on which prices, since the page was opened.
_tried: dict[str, set[str]] = {}


def luck(asked: Mapping[str, Any], data: bytes | None) -> dict[str, Any]:
    """A rule on made-up prices or on somebody's own, for a page to show."""
    if data is not None:
        name = str(asked.get("name", "")) + str(len(data))
        table = prices.load(_file(data, "prices.csv", {".csv"}),
                            asked.get("day_first"))
    else:
        name = str(asked.get("prices", ""))
        if f"{name}.csv" not in luckcheck_show.SAMPLES:
            raise AtlasError("choose some prices first")
        table = luckcheck_show.sample_prices(f"{name}.csv")
    said = [" ".join(str(asked.get(k) or "").lower().split())
            for k in ("hold", "buy", "sell")]
    read = [rule(t) if t else None for t in said]
    if not any(read):
        raise AtlasError("write a rule first, such as price > average(200)")
    try:
        fee = float(asked.get("fee", .1)) / 100
        before = int(asked.get("before") or 0)
    except (TypeError, ValueError):
        raise AtlasError("the fee and the number of ideas have to be "
                         "numbers") from None
    seen = _tried.setdefault(name, set())
    terms = Terms(fee=fee, tried=len(seen | {"|".join(said)}) + max(0, before))
    result = tested(table, terms, *read)
    seen.add("|".join(said))                # a rule with a fault is no idea
    return {**luckcheck.as_data(result, terms),
            "headline": luckcheck_show.VERDICTS[result.verdict],
            "picture": luckcheck_show.drawing(result, "", 400, 290),
            "halves": [list(h) for h in result.halves]}


def app(asked: Mapping[str, Any], data: bytes | None) -> dict[str, Any]:
    """What the helpers of somebody's AI app can do, for a page to show. Not
    one value of their settings is in the answer: keys are among them."""
    if data is not None:
        if len(data) > LARGEST:
            raise AtlasError("this file is too large for an app's settings")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise AtlasError("this is not a file of settings") from None
    else:
        text = str(asked.get("text", ""))[:LARGEST]
    return agentgate_known.look(agentgate_known.pasted(text),
                                bool(asked.get("code")))


def samples() -> dict[str, str]:
    """The made-up posts, for the buttons of the page."""
    return dict(SAMPLE)


_ASKED: dict[str, Callable[[Mapping[str, Any], bytes | None],
                           dict[str, Any]]] = {"job": job, "luck": luck,
                                           "app": app}


def answer(name: str, asked: str, data: Any = None) -> str:
    """What a page calls. A fault that the reader can mend is a sentence."""
    try:
        return json.dumps({"version": __version__, **_ASKED[name](
            json.loads(asked), None if data is None else bytes(data))})
    except AtlasError as error:
        return json.dumps({"error": str(error)})
