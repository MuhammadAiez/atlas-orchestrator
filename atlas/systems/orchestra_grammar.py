"""A form that every plan has, for a model that may write nothing else.

A language model writes one piece of a word after the other, and each time it
could take any. ``llama.cpp`` can be given a grammar, and then only the pieces
that still lead to an allowed text are left to choose from. So the answer is
always a plan, and never "Sure! Here is your JSON".

The same form is used in two ways here: as text in the notation of
``llama.cpp`` (GBNF), and to follow a text sign by sign. ``constrained`` does
with any model what ``llama.cpp`` does with its own.

It keeps a model from writing nonsense. It does not make it understand: a plan
in the right form can be the wrong plan.
"""

from __future__ import annotations

import json
from typing import Callable, Iterable, Iterator, Sequence

State = frozenset[int]


class Form:
    """Built from the pieces below, and then followed as a machine."""

    def __init__(self, root: "Part"):
        self.root = root
        self.steps: list[list[tuple[frozenset[str] | None, bool, int]]] = []
        end = self._node()
        self.start = root.build(self, end)
        self.end = end

    def _node(self) -> int:
        self.steps.append([])
        return len(self.steps) - 1

    def _on(self, start: int, signs: frozenset[str] | None, no: bool,
            end: int) -> None:
        self.steps[start].append((signs, no, end))

    def _all(self, nodes: Iterable[int]) -> State:
        """These, and what is reached from them without a sign."""
        found, todo = set(nodes), list(nodes)
        while todo:
            for signs, _, end in self.steps[todo.pop()]:
                if signs is None and end not in found:
                    found.add(end)
                    todo.append(end)
        return frozenset(found)

    def begin(self) -> State:
        return self._all([self.start])

    def follow(self, state: State, text: str) -> State:
        """Where one is after the text. Nowhere, if it is not allowed."""
        for sign in text:
            state = self._all({end for node in state
                               for signs, no, end in self.steps[node]
                               if signs is not None
                               and (sign in signs) != no})
            if not state:
                break
        return state

    def done(self, state: State) -> bool:
        return self.end in state

    def accepts(self, text: str) -> bool:
        return self.done(self.follow(self.begin(), text))

    def gbnf(self) -> str:
        return f"root ::= {self.root.gbnf()}\n"


class Part:
    def build(self, form: Form, end: int) -> int:
        raise NotImplementedError

    def gbnf(self) -> str:
        raise NotImplementedError


class Text(Part):
    def __init__(self, text: str):
        self.text = text

    def build(self, form: Form, end: int) -> int:
        for sign in reversed(self.text):
            start = form._node()
            form._on(start, frozenset(sign), False, end)
            end = start
        return end

    def gbnf(self) -> str:
        said = self.text.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{said}"'


class Signs(Part):
    """From ``least`` to ``most`` signs that are none of ``but``."""

    def __init__(self, but: str, least: int, most: int):
        self.but, self.least, self.most = but, least, most

    def build(self, form: Form, end: int) -> int:
        after = end
        for n in range(self.most, 0, -1):
            start = form._node()
            form._on(start, frozenset(self.but), True, after)
            if n > self.least:
                form._on(start, None, False, end)
            after = start
        return after

    def gbnf(self) -> str:
        said = "".join({"\\": "\\\\", '"': '\\"', "]": "\\]"}.get(
            c, c if c.isprintable() else f"\\x{ord(c):02X}")
            for c in self.but)
        return f"[^{said}]{{{self.least},{self.most}}}"


class Row(Part):
    def __init__(self, *parts: Part):
        self.parts = parts

    def build(self, form: Form, end: int) -> int:
        for part in reversed(self.parts):
            end = part.build(form, end)
        return end

    def gbnf(self) -> str:
        return " ".join(p.gbnf() for p in self.parts)


class Either(Part):
    def __init__(self, parts: Sequence[Part]):
        self.parts = list(parts)

    def build(self, form: Form, end: int) -> int:
        start = form._node()
        for part in self.parts:
            form._on(start, None, False, part.build(form, end))
        return start

    def gbnf(self) -> str:
        return "(" + " | ".join(p.gbnf() for p in self.parts) + ")"


class Maybe(Part):
    """Up to ``most`` times."""

    def __init__(self, part: Part, most: int = 1):
        self.part, self.most = part, most

    def build(self, form: Form, end: int) -> int:
        start = end
        for _ in range(self.most):
            node = form._node()
            form._on(node, None, False, end)
            form._on(node, None, False, self.part.build(form, start))
            start = node
        return start

    def gbnf(self) -> str:
        return f"({self.part.gbnf()}){{0,{self.most}}}"


# -- the plans -----------------------------------------------------------------

LONGEST = (800, 1200, 1600, 2000, 3000)
MINUTES = (*range(1, 61), 75, 90, 120, 150, 180)
MOST_STEPS = 4
#: What a sentence to be spoken cannot hold: what would end it, and controls.
_BUT = '"\\' + "".join(map(chr, range(32))) + "\x7f"


def _word(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _one_of(values: Iterable[object]) -> Part:
    return Either([Text(_word(v) if isinstance(v, str) else str(v))
                   for v in values])


def _step(do: str, **parts: Part) -> Part:
    row: list[Part] = [Text(f'{{"do":"{do}"')]
    for name, part in parts.items():
        row += [Text(f',"{name}":'), part]
    return Row(*row, Text("}"))


def plan_form(folders: Sequence[str], phones: Sequence[str],
              programs: Sequence[str] = (), lists: Sequence[str] = (),
              most: int = MOST_STEPS, none: bool = False) -> Form:
    """The form of a plan for what is there. A folder that does not exist
    cannot be written in it. ``none`` adds a step that does nothing: a model
    says "none of these" far sooner if it is an answer like the others."""
    words = Row(Text('"'), Signs(_BUT, 1, 160), Text('"'))
    to = _one_of(["", *phones])
    steps = [_step("say", to=to, text=words),
             _step("remind", minutes=_one_of(MINUTES), to=to, text=words),
             _step("status"), _step("stop"), _step("undo")]
    if folders:
        steps.insert(0, _step("photos", folder=_one_of(folders),
                              longest=_one_of(LONGEST),
                              type=_one_of(("webp", "jpeg"))))
    if programs and lists:
        steps.append(_step("run", program=_one_of(programs),
                           list=_one_of(lists)))
    if none:
        steps.insert(0, _step("none"))
    step = Either(steps)
    return Form(Row(Text('{"steps":['), Either([Text(""), Row(
        step, Maybe(Row(Text(","), step), most - 1))]), Text("]}")))


#: Given what is written so far, a model names what could come next, the
#: likeliest first. An empty piece means that it would stop.
Model = Callable[[str], Iterator[str]]


def constrained(form: Form, model: Model, most: int = 1000,
                look: int = 4000) -> str:
    """What the model writes if it can only take what the form allows."""
    state, text = form.begin(), ""
    while len(text) < most:
        for tries, piece in enumerate(model(text)):
            if not piece:
                if form.done(state):
                    return text
                continue
            if after := form.follow(state, piece):
                state, text = after, text + piece
                break
            if tries > look:
                return text
        else:
            return text
    return text
