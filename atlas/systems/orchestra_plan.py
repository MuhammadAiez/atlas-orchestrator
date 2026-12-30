"""A sentence, typed or dictated, becomes a plan or nothing.

What people say to it is a handful of things, so most of it needs no model: a
form is looked for in each part of the sentence. If one part is not understood,
none of it is done. Half of an order is another order.

With a language model on this computer (Ollama or ``llama.cpp``'s own server)
it is asked for the rest. It is held to the grammar, and what it makes of a
sentence is always read back before anything happens.
"""

from __future__ import annotations

import difflib
import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from ..errors import AtlasError
from .orchestra_grammar import LONGEST, MINUTES, Form, plan_form

FAILED = "Plan parsing failed. Please rephrase."
Step = dict[str, Any]


@dataclass(frozen=True)
class Known:
    """What there is to speak of."""

    folders: tuple[str, ...] = ()
    phones: tuple[str, ...] = ()
    programs: tuple[str, ...] = ()
    lists: tuple[str, ...] = ()

    def form(self, most: int = 4, none: bool = False) -> Form:
        return plan_form(self.folders, self.phones, self.programs, self.lists,
                         most, none)


class Unclear(AtlasError):
    """It could mean two things, and this asks which."""


_NUMBERS = {w: n for n, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve "
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty"
    .split())} | {"a": 1, "an": 1, "half an": 30, "thirty": 30, "forty": 40,
                  "forty five": 45, "fifty": 50, "sixty": 60, "ninety": 90,
                  "twenty five": 25, "thirty five": 35, "fifty five": 55}
_SMALLER = (r"\b(?:shrink|resize|compress|reduce|scale|down ?size|optimi[sz]e"
            r"|convert|squeeze)\b|\bmake\b.*\b(?:small(?:er)?|light(?:er)?|web)\b"
            r"|\bsmall(?:er)? (?:copies|versions?)\b|\bget\b.*\bsmaller\b")
_PICTURES = r"\b(?:photos?|pictures?|images?|pics?|snaps?|photographs?)\b"
_MINUTES = r"(\d+|half an|(?:a )?quarter of an|(?:twenty|thirty|forty|fifty) five|[a-z]+)"
_TIME = rf"\bin (?:about )?{_MINUTES} (minutes?|mins?|hours?)\b"


def _plain(text: str) -> str:
    text = text.lower().replace("\u2019", "'")
    return " ".join(re.sub(r"[^\w' ]+", " ", text).split())


def _spoken(name: str) -> list[str]:
    """The words of a file's or folder's name."""
    return _plain(re.sub(r"[_\-.]+", " ", name)).split()


def named(said: str, names: Sequence[str], what: str = "") -> str:
    """The one of ``names`` that is meant, or "" if none is. A dictated name
    is seldom written as the folder is."""
    said = _plain(said)
    if not said:
        return ""
    score = {}
    for name in names:
        plain = " ".join(_spoken(name))
        if not plain:
            continue
        words, of = said.split(), plain.split()
        near = difflib.SequenceMatcher(None, said, plain).ratio()
        # every word of the name was said, or every word said is in the name
        if plain == said:
            near = 2.0
        elif set(of) <= set(words):
            near = max(near, 1.5 + len(of) / 100)
        elif set(words) <= set(of):
            near = max(near, 1.2)
        score[name] = near
    best = sorted(score, key=lambda n: -score[n])
    if not best or score[best[0]] < .8:
        return ""
    if len(best) > 1 and score[best[1]] > score[best[0]] - .05 \
            and score[best[0]] < 2:
        raise Unclear(f"Which {what or 'one'}: {best[0]} or {best[1]}?")
    return best[0]


def _minutes(number: str, unit: str) -> int:
    count = int(number) if number.isdigit() else _NUMBERS.get(number, 0)
    if number.endswith(" an"):
        return 30 if number == "half an" else 15
    if unit.startswith("h"):
        count *= 60
    if count not in MINUTES:
        return 0
    return count


def _photos(part: str, known: Known) -> Step | None:
    if not re.search(_SMALLER, part):
        return None
    where = re.search(r"\b(?:in|from|of|inside)\b (?:the |my |our )?(.+?)"
                      r"(?: (?:folder|album|directory))?(?= (?:to|for|as|at|so|"
                      r"smaller|small|lighter|into)\b|$)", part)
    folder = named(where[1], known.folders, "folder") if where else ""
    if not folder:
        own = {w for f in known.folders for w in _spoken(f)}
        rest = " ".join(w for w in part.split()
                        if w in own or w not in _FILLING)
        folder = named(rest, known.folders, "folder")
    if not folder and len(known.folders) == 1 and not where \
            and re.search(_PICTURES, part):
        folder = known.folders[0]
    if not folder:
        return None
    # Every word has to be accounted for. "Shrink these and delete the
    # originals" is not to be heard as "shrink these".
    size = re.search(r"\b(?:to|at) (\d{3,4})\b|\b(\d{3,4}) (?:pixels?|px|wide"
                     r"|long)\b", part)
    left = set(part.split()) - set(_spoken(folder)) - _FILLING
    if left - ({size[1] or size[2]} if size else set()):
        return None
    longest = min(LONGEST, key=lambda n: abs(n - int(
        size[1] or size[2]))) if size else (
        1200 if re.search(r"\b(?:mail|e ?mail|whatsapp|message)\b", part)
        else 1600)
    kind = "webp" if re.search(r"\bwebp\b", part) else "jpeg"
    return {"do": "photos", "folder": folder, "longest": longest,
            "type": kind}


def _who(text: str, known: Known) -> tuple[str, str]:
    """To whom, and what is left of the words."""
    text = re.sub(r"^(?:in|to|on|at) (?=the |every|all)", "", text)
    if found := re.match(r"(?:everyone|everybody|all(?: phones| of them)?|the "
                         r"(?:whole )?(?:house|family)) (.*)", text):
        return "", found[1]
    for name in sorted(known.phones, key=len, reverse=True):
        # "bedroom" is written "bed room" as often as not
        plain = " ?".join(map(re.escape, _plain(name).replace(" ", "")))
        if found := re.match(rf"(?:the )?{plain}\b ?(.*)", text):
            return name, found[1]
        if found := re.match(rf"(.*) (?:in|to|on) (?:the )?{plain}$", text):
            return name, found[1]
    return "", text


def _speech(part: str, known: Known) -> Step | None:
    time = re.search(_TIME, part)
    if time:
        part = " ".join((part[:time.start()] + part[time.end():]).split())
    found = re.match(r"(?:(say|announce|call out|shout)(?: out)?|(tell|let)|"
                     r"(remind))\b ?(.*)", part)
    if not found:
        return None
    rest = found[4]
    if found[3]:                            # remind me to take the pills
        if time is None:
            return None
        rest = re.sub(r"^me\b ?", "", rest)
        to, rest = _who(rest, known)
        rest = re.sub(r"^(?:to|that|about)\b ?", "", rest)
    else:
        to, rest = _who(rest, known)
        if found[2] and not to and not re.match(
                r"(?:tell|let) (?:everyone|everybody|all|the (?:whole )?(?:house|"
                r"family))\b", part):
            return None                     # whoever that is, is not here
        if found[2] == "let":               # let the kitchen know that ...
            if not re.match(r"know\b", rest):
                return None
            rest = rest[4:].strip()
        rest = re.sub(r"^(?:that|to)\b ?", "", rest)
    if not rest:
        return None
    text = rest[0].upper() + rest[1:160]
    if time:
        minutes = _minutes(time[1], time[2])
        return {"do": "remind", "minutes": minutes, "to": to, "text": text} \
            if minutes else None
    return {"do": "say", "to": to, "text": text}


def _run(part: str, known: Known) -> Step | None:
    found = re.match(r"(?:run|start|execute|use) (?:the )?(.+?) (?:on|over|"
                     r"with|for) (?:the |my )?(.+)", part)
    if not found:
        return None
    ends = r"\.\w+$"
    programs = {re.sub(ends, "", p): p for p in known.programs}
    lists = {re.sub(ends, "", p): p for p in known.lists}
    program = named(found[1], list(programs), "program")
    data = named(found[2], list(lists), "list")
    if not program or not data:
        return None
    # "on the numbers and delete them" is more than was understood
    for said, name in ((found[1], program), (found[2], data)):
        if set(said.split()) - set(_spoken(name)) - {"list", "program", "the",
                                                     "my"}:
            return None
    return {"do": "run", "program": programs[program], "list": lists[data]}


def _short(part: str) -> Step | None:
    for do, form in (
            ("undo", r"(?:undo|take)(?: (?:that|it|this|the last (?:one|thing)))"
                     r"?(?: back)?|undo(?: (?:everything|all|the|last|work|order|photos|"
                     r"small|copies))*|delete the small (?:photos|pictures|"
                     r"ones|copies)"),
            ("stop", r"(?:stop|halt|cancel|enough|pause|quit)(?: (?:that|it|this|"
                     r"everything|the (?:work|phones)|working|now))*"),
            ("status", r"(?:status|how(?:'s| is) it going|how far(?: are you| is"
                       r" it| along)*|how many(?: (?:of|are|the|them|photos|pictures|pieces|"
                       r"lines|phones|left|done|here|there|ready|still))*|are you (?:done|ready|"
                       r"finished)|what(?:'s| is) (?:the status|happening)"
                       r"|who is (?:here|there|playing)|(?:are|is) (?:the |my |all )*"
                       r"(?:photos?|pictures?|it|they|work) (?:done|ready|"
                       r"finished)|what are (?:the phones|you) doing)"
                       r"(?: (?:yet|now|right now))?")):
        if re.fullmatch(form, part):
            return {"do": do}
    return None


#: Words of an order about photos that change nothing in it, or are read above.
_FILLING = set(
    "shrink resize compress reduce scale down size downsize optimise optimize "
    "convert squeeze bit little ready make get smaller small light lighter web copies copy version "
    "versions photo photos picture pictures image images pic pics snap snaps "
    "photograph photographs the my our all of in from inside folder album "
    "directory to for as at so a an that they are is it them please pixels "
    "pixel px wide long mail email e whatsapp message messages jpg jpeg jpegs "
    "jpgs webp every".split())
_VERBS = r"(?:shrink|resize|compress|reduce|make|say|tell|let|announce|remind|" \
         r"run|stop|undo|convert|call out|in \w+ (?:minutes?|hours?))"


def parts(text: str) -> list[str]:
    """What was said, one order after the other."""
    plain = _plain(text)
    plain = re.sub(r"^(?:(?:hey|ok|okay|hello|please|orchestra|boss|computer|"
                   r"could you|can you|would you|i want you to|i'd like you to)"
                   r" )+|(?: please| thanks| thank you)+$", "", plain)
    return [p for p in re.split(
        rf" (?:and then|then|and also|also|after that|and) (?={_VERBS}\b)",
        plain) if p]


def understand(text: str, known: Known, model: "Local | None" = None,
               ) -> list[Step]:
    """The steps, or none if any part of it is not clear. What the forms do
    not know is asked of the model, one part at a time."""
    steps: list[Step] = []
    for part in parts(text):
        step = _short(part) or _photos(part, known) \
            or _speech(part, known) or _run(part, known)
        found = [step] if step else model.plan(part, known) if model else []
        if not found:
            return []
        steps += found
    return steps if len(steps) <= 4 else []


# -- a model on this computer --------------------------------------------------

def plan_prompt(text: str, known: Known) -> str:
    """What a model is told: what there is, and examples of each step. They
    are made of the folders and phones that there are."""
    def plan(**step: Any) -> str:
        return json.dumps({"steps": [step or {"do": "none"}]},
                          ensure_ascii=False, separators=(",", ":"))
    phone = known.phones[0] if known.phones else ""
    said = [
        "You turn a spoken sentence into a plan. You output only JSON. No "
        "extra text.",
        "What a plan can do: photos (make smaller copies of the photos in a "
        "folder), say (speak now), remind (speak later), status (how far the "
        "work is), stop, undo" + (", run (a program over a list)"
                                  if known.programs and known.lists else "")
        + ". For anything else it is none.",
        f"Folders: {json.dumps(list(known.folders), ensure_ascii=False)}",
        f"Phones: {json.dumps(list(known.phones), ensure_ascii=False)}. "
        'For everybody it is ""']
    shown = [("i need everyone here now", plan(
        do="say", to="", text="I need everyone here now")),
        ("who won the football match", plan())]
    if known.folders:
        folder = known.folders[0]
        shown.append((f"the {folder} pictures are too big", plan(
            do="photos", folder=folder, longest=1600, type="jpeg")))
    shown += [
        (f"let the {phone or 'house'} know in five minutes that the bus is "
         "coming", plan(do="remind", minutes=5, to=phone,
                        text="The bus is coming")),
        ("send an email to my bank", plan()), ("sing a song", plan()),
        ("that is enough now", plan(do="stop")),
        ("is there much left to do", plan(do="status")),
        ("that was wrong i want it as before", plan(do="undo"))]
    if known.programs and known.lists:
        said.append(f"Programs: {json.dumps(list(known.programs))}. Lists: "
                    f"{json.dumps(list(known.lists))}")
        shown.append((f"put {known.lists[0]} through {known.programs[0]}",
                      plan(do="run", program=known.programs[0],
                           list=known.lists[0])))
    for sentence, answer in shown:
        said += [f"Sentence: {json.dumps(sentence, ensure_ascii=False)}",
                 f"Plan: {answer}"]
    said += [f"Sentence: {json.dumps(text[:400], ensure_ascii=False)}",
             "Plan:"]
    return "\n".join(said)


def read_plan(answer: str, form: Form) -> list[Step]:
    """The steps of an answer in strict JSON, or none. Nothing around it is
    tolerated, and nothing in it is mended."""
    try:
        plan = json.loads(answer)
    except (ValueError, RecursionError):
        return []
    # said again as the grammar writes it, so that only its form counts
    tight = json.dumps(plan, ensure_ascii=False, separators=(",", ":"))
    if not form.accepts(tight):
        return []
    return list(plan["steps"])


class Local:
    """A model that runs on this computer."""

    def __init__(self, url: str, model: str = "", seconds: float = 60.0):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "http" or parts.hostname not in (
                "127.0.0.1", "localhost", "::1"):
            raise AtlasError("the model has to run on this computer: "
                             "http://127.0.0.1:11434 for Ollama")
        self.url, self.model, self.seconds = url.rstrip("/"), model, seconds

    def _post(self, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(
            self.url + path, json.dumps(body).encode(),
            {"Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=self.seconds) as answer:
                return dict(json.loads(answer.read(1 << 20)))
        except (OSError, ValueError, TypeError, http.client.HTTPException,
                ) as exc:
            raise AtlasError(f"the model at {self.url} did not answer: "
                             f"{exc}") from None

    def plan(self, text: str, known: Known) -> list[Step]:
        if set(re.split(r"\W+", text.lower())) & _NEVER_ASK:
            return []
        form = known.form(1, none=True)
        if self.model:                      # Ollama, which takes a schema
            said = self._post("/api/chat", {
                "model": self.model, "stream": False, "format": _schema(known),
                "options": {"temperature": 0}, "messages": [
                    {"role": "user", "content": plan_prompt(text, known)}]})
            message = said.get("message")
            answer = str(message.get("content", "")) if isinstance(
                message, dict) else ""
        else:                               # llama-server, which takes GBNF
            said = self._post("/v1/chat/completions", {
                "messages": [{"role": "user",
                              "content": plan_prompt(text, known)}],
                "grammar": form.gbnf(), "temperature": 0, "max_tokens": 400})
            choices = said.get("choices")
            answer = str(choices[0]["message"]["content"]) if choices else ""
        steps = read_plan(answer, form)
        return [] if any(s["do"] == "none" for s in steps) else steps


#: A small model hears "do not shrink" as "shrink", and "delete it" as some
#: other thing that it can do. These sentences it does not get.
_NEVER_ASK = frozenset(
    "not never don don't cannot can't without except unless delete remove "
    "erase wipe format send post upload publish share buy order pay transfer "
    "book".split())


def _schema(known: Known) -> dict[str, Any]:
    def step(do: str, **parts: Any) -> dict[str, Any]:
        return {"type": "object", "additionalProperties": False,
                "required": ["do", *parts],
                "properties": {"do": {"enum": [do]}, **parts}}
    to = {"enum": ["", *known.phones]}
    text = {"type": "string", "minLength": 1, "maxLength": 160}
    steps = [step("say", to=to, text=text),
             step("remind", minutes={"enum": list(MINUTES)}, to=to, text=text),
             step("status"), step("stop"), step("undo"), step("none")]
    if known.folders:
        steps.append(step("photos", folder={"enum": list(known.folders)},
                          longest={"enum": list(LONGEST)},
                          type={"enum": ["webp", "jpeg"]}))
    if known.programs and known.lists:
        steps.append(step("run", program={"enum": list(known.programs)},
                          list={"enum": list(known.lists)}))
    return {"type": "object", "additionalProperties": False,
            "required": ["steps"], "properties": {"steps": {
                "type": "array", "maxItems": 1, "items": {"anyOf": steps}}}}
