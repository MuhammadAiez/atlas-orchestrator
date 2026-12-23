"""A compiler for the C++ that the finance skills are written in.

``c_finance_ai_skills`` needs a real gate: code that does not compile must be
refused, and code that does must run. This package has no dependencies and
cannot assume a compiler, so it carries one, for the subset of C++20 that
numerical code of this kind uses. It parses a source file, checks its types,
and writes a WebAssembly module that ``atlas.wasm`` runs.

The subset: functions; ``double``, ``int``, ``bool``, ``char``,
``unsigned char``, ``std::uint8_t``, ``long`` and ``std::size_t``; pointers
to them as parameters; local arrays and ``std::array``; ``const``,
``constexpr``, ``auto``, ``static``, ``inline``, ``noexcept``,
``[[nodiscard]]`` and ``extern "C"``; ``if``, ``for``, ``while``, ``break``,
``continue`` and ``return``; arithmetic, comparison, logic, ``?:`` and
assignment; the casts; the ``<cmath>`` functions in ``MATH``; ``std::min``,
``std::max``, ``std::abort`` and ``std::numbers``; type aliases, ``#define``
for a number, and Google Test's ``TEST`` with its ``EXPECT_`` checks. There
are no classes, templates, references, overloads, recursion, exceptions or
``new``. What is outside is refused with a message that says so.

It is as strict as ``-Wall -Wextra -Wconversion -Wsign-compare -Werror``, less
the ``-Wsign-conversion`` that ``clang`` counts in and ``g++`` does not:
narrowing, unused names, a missing ``return`` and mixed signs are errors. It
is stricter in two ways. A scalar must be given a value where it is declared,
and ``c += 1`` on a ``char`` needs a cast.

Two things differ from a compiler for a PC. ``long`` and ``std::size_t`` have
32 bits, as they do on wasm32, and arithmetic on ``std::size_t`` is refused
because it would need unsigned instructions. And a local array has a fixed
address, which is why recursion is refused.

``compile_cpp(source, sanitize=True)`` adds what AddressSanitizer and
UndefinedBehaviorSanitizer add for these programs: a check on every array
index and on every ``int`` operation that can overflow. ``coverage=True``
reports each branch taken, as ``-fsanitize-coverage`` does.
"""

from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, NamedTuple

from .. import wasm
from ..wasm import F64, I32, PAGE, Asm, Trap, WasmInstance, WasmModule

#: What a call into the maths library is charged, in instructions. A compiled
#: ``exp`` or ``log`` takes about this many.
LIBM_COST = 20
#: The last bytes of memory hold a harness's input, so that a read past the
#: end of it leaves the memory and traps.
INPUT_ROOM = 8192


class CompileError(Exception):
    """The program is not accepted. ``diagnostics`` reads as clang's do."""

    def __init__(self, diagnostics: list[str]):
        self.diagnostics = diagnostics
        super().__init__("\n".join(diagnostics))


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------

class Token(NamedTuple):
    kind: str
    text: str
    start: int
    end: int


_TOKEN = re.compile(r"""
    (?P<space>\s+|//[^\n]*|/\*.*?\*/)
  | (?P<directive>\#[ \t]*\w+[^\n]*)
  | (?P<number>(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?|\d+[eE][+-]?\d+|\d+)
  | (?P<char>'(?:\\.|[^'\\\n])')
  | (?P<string>"(?:\\.|[^"\\\n])*")
  | (?P<name>[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)
  | (?P<punct>\+\+|--|&&|\|\||[-+*/%<>=!]=|[-+*/%<>=!&?:;,.(){}\[\]])
""", re.X | re.S)
_ESCAPES = {"n": 10, "t": 9, "r": 13, "0": 0, "'": 39, '"': 34, "\\": 92}
HEADERS = ("algorithm", "array", "cmath", "cstddef", "cstdint", "cstdlib",
           "numbers", "gtest/gtest.h")


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------

class Type(NamedTuple):
    """A scalar's mangled letter, and what is built from it."""

    base: str
    const: bool = False
    pointer: bool = False
    length: int = 0

    @property
    def scalar(self) -> bool:
        return not self.pointer and not self.length

    @property
    def wasm(self) -> int:
        return F64 if self.base == "d" and self.scalar else I32

    def __str__(self) -> str:
        text = ("const " if self.const else "") + _SPELLED[self.base]
        if self.length:
            return f"{text}[{self.length}]"
        return text + (" *" if self.pointer else "")


_SPELLED = {"d": "double", "i": "int", "b": "bool", "c": "char",
            "h": "unsigned char", "l": "long", "m": "std::size_t",
            "v": "void"}
_NAMES = {**{spelled: letter for letter, spelled in _SPELLED.items()},
          "std::uint8_t": "h", "uint8_t": "h", "size_t": "m"}
_SIZE = {"d": 8, "i": 4, "b": 1, "c": 1, "h": 1, "l": 4, "m": 4}
_LOAD = {"d": (0x2B, 3), "i": (0x28, 2), "l": (0x28, 2), "m": (0x28, 2),
         "b": (0x2D, 0), "h": (0x2D, 0), "c": (0x2C, 0)}
_STORE = {"d": (0x39, 3), "i": (0x36, 2), "l": (0x36, 2), "m": (0x36, 2),
          "b": (0x3A, 0), "h": (0x3A, 0), "c": (0x3A, 0)}
DOUBLE, INT, BOOL, CHAR, VOID = (Type(b) for b in "dibcv")
#: Which integers hold every value of which others.
_WIDENS = {"i": "bch", "l": "bchi", "m": "bh", "c": "b", "h": "b", "b": ""}

#: <cmath>, by name: how many doubles it takes, and how it is computed.
MATH: dict[str, tuple[int, int | Callable[..., float]]] = {
    "sqrt": (1, 0x9F), "fabs": (1, 0x99), "floor": (1, 0x9C),
    "exp": (1, lambda x: _guard(math.exp, x)),
    "log": (1, lambda x: (-math.inf if x == 0 else _guard(math.log, x))),
    "erfc": (1, math.erfc),
    "pow": (2, lambda x, y: _guard(math.pow, x, y))}
NUMBERS = {"std::numbers::pi": math.pi, "std::numbers::e": math.e,
           "std::numbers::sqrt2": math.sqrt(2.0),
           "std::numbers::ln2": math.log(2.0)}


def _guard(fn: Callable[..., float], *args: float) -> float:
    """C's results where Python raises."""
    try:
        return fn(*args)
    except OverflowError:
        return math.inf
    except ValueError:
        return math.nan


# ---------------------------------------------------------------------------
# The tree
# ---------------------------------------------------------------------------

@dataclass
class Node:
    """A piece of the program, and where in the source it stands."""

    kind: str
    start: int
    end: int
    name: str = ""
    kids: list[Any] = field(default_factory=list)
    value: Any = None
    type: Type | None = None


@dataclass
class Parameter:
    name: str
    type: Type
    start: int
    used: bool = False


@dataclass
class Function:
    name: str
    returns: Type
    parameters: list[Parameter]
    body: Node
    start: int
    end: int
    close: int                              # just past the parameter list
    specifiers: frozenset[str] = frozenset()
    test: bool = False

    @property
    def exported(self) -> bool:
        """Whether the compiled library has a symbol for it."""
        return not self.test and not self.specifiers & {
            "static", "inline", "constexpr"}

    @property
    def symbol(self) -> str:
        return (self.name if 'extern "C"' in self.specifiers
                else mangle(self.name, [p.type for p in self.parameters]))


def mangle(name: str, types: Iterable[Type]) -> str:
    """The name's symbol by the Itanium C++ ABI, for these types."""
    seen: list[str] = []

    def once(text: str) -> str:
        if text in seen:
            n = seen.index(text)
            return "S_" if n == 0 else f"S{n - 1}_"
        seen.append(text)
        return ""

    out = ""
    for kind in types:
        if not kind.pointer:
            out += kind.base
            continue
        whole = "P" + ("K" if kind.const else "") + kind.base
        if whole in seen:
            out += once(whole)
            continue
        inner = kind.base
        if kind.const:
            inner = once("K" + kind.base) or "K" + kind.base
        seen.append(whole)
        out += "P" + inner
    return f"_Z{len(name)}{name}{out or 'v'}"


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

_BINARY_LEVELS = (("||",), ("&&",), ("==", "!="), ("<", ">", "<=", ">="),
                  ("+", "-"), ("*", "/", "%"))
_ASSIGN = ("=", "+=", "-=", "*=", "/=", "%=")
_CASTS = ("static_cast", "reinterpret_cast")


class Parser:
    """Recursive descent over the tokens of one file."""

    def __init__(self, source: str, name: str):
        self.source, self.name = source, name
        self.tokens = self._scan()
        self.at = 0
        self.aliases: dict[str, Type] = {}
        self.constants: dict[str, Node] = {}
        self.functions: list[Function] = []
        self.legacy: list[Node] = []       # defines and typedefs, for a tool
        self.includes: list[Node] = []

    # -- errors and tokens ------------------------------------------------

    def fail(self, message: str, at: int | None = None) -> CompileError:
        if at is None:
            at = self.peek().start
        line = self.source.count("\n", 0, at) + 1
        column = at - (self.source.rfind("\n", 0, at) + 1) + 1
        return CompileError([f"{self.name}:{line}:{column}: error: "
                             f"{message}"])

    def _scan(self) -> list[Token]:
        tokens, at = [], 0
        while at < len(self.source):
            found = _TOKEN.match(self.source, at)
            if found is None:
                raise self.fail(f"unexpected character "
                                f"{self.source[at]!r}", at)
            kind = found.lastgroup or ""
            if kind != "space":
                tokens.append(Token(kind, found.group(), at, found.end()))
            at = found.end()
        tokens.append(Token("end", "end of file", at, at))
        return tokens

    def peek(self, ahead: int = 0) -> Token:
        return self.tokens[min(self.at + ahead, len(self.tokens) - 1)]

    def next(self) -> Token:
        token = self.peek()
        self.at += 1
        return token

    def has(self, *texts: str) -> bool:
        return self.peek().text in texts and self.peek().kind != "string"

    def take(self, *texts: str) -> Token | None:
        return self.next() if self.has(*texts) else None

    def need(self, text: str) -> Token:
        if not self.has(text):
            last = self.tokens[max(self.at - 1, 0)]
            raise self.fail(f"expected '{text}'", last.end)
        return self.next()

    # -- types ------------------------------------------------------------

    def at_type(self) -> bool:
        token = self.peek()
        return token.kind == "name" and (
            token.text in _NAMES or token.text in self.aliases
            or token.text in ("const", "constexpr", "unsigned", "auto",
                              "std::array"))

    def parse_type(self) -> Type:
        """A type, up to but not with a declared name."""
        const = self.take("const") is not None
        token = self.next()
        if token.text == "unsigned":
            self.need("char")
            kind = Type("h")
        elif token.text == "std::array":
            self.need("<")
            element = self.parse_type()
            self.need(",")
            length = self._length()
            self.need(">")
            kind = Type(element.base, length=length)
        elif token.text in _NAMES:
            kind = Type(_NAMES[token.text])
        elif token.text in self.aliases:
            kind = self.aliases[token.text]
        else:
            raise self.fail(f"unknown type name '{token.text}'", token.start)
        if self.take("const"):
            const = True
        kind = kind._replace(const=const or kind.const)
        if self.take("*"):
            if not kind.scalar:
                raise self.fail("a pointer to a pointer or an array is "
                                "outside this subset")
            kind = kind._replace(pointer=True)
            self.take("const")
        if self.has("&"):
            raise self.fail("references are outside this subset")
        return kind

    def _length(self) -> int:
        node = self.binary(4)              # above ">", which ends a template
        try:
            value = fold(node, self.constants)
        except ValueError:
            value = None
        if not isinstance(value, int) or not 0 < value <= 4096:
            raise self.fail("an array's length must be a constant from 1 to "
                            "4096", node.start)
        return value

    # -- the file ---------------------------------------------------------

    def parse(self) -> None:
        while self.peek().kind != "end":
            token = self.peek()
            if token.kind == "directive":
                self._directive(self.next())
            elif token.text == "typedef":
                self.next()
                kind = self.parse_type()
                name = self.next().text
                end = self.need(";").end
                self.aliases[name] = kind
                self.legacy.append(Node("typedef", token.start, end, name,
                                        type=kind))
            elif token.text == "using":
                self.next()
                name = self.next().text
                self.need("=")
                self.aliases[name] = self.parse_type()
                self.need(";")
            elif token.text == "TEST":
                self._test()
            else:
                self._declaration()

    def _directive(self, token: Token) -> None:
        include = re.fullmatch(r'#\s*include\s*[<"]([^>"]+)[>"]\s*',
                               token.text)
        if include:
            if include.group(1) not in HEADERS:
                raise self.fail(f"'{include.group(1)}' file not found",
                                token.start)
            self.includes.append(Node("include", token.start, token.end,
                                      include.group(1)))
            return
        define = re.fullmatch(r"#\s*define\s+(\w+)\s+(-?[\d.eE+-]+)\s*",
                              token.text)
        if define is None:
            raise self.fail("only #include, and #define of a number, are in "
                            "this subset", token.start)
        name, text = define.groups()
        value = (int(text) if re.fullmatch(r"-?\d+", text) else float(text))
        node = Node("define", token.start, token.end, name, value=value)
        self.legacy.append(node)
        self.constants[name] = Node(
            "number", token.start, token.end, value=value,
            type=INT if isinstance(value, int) else DOUBLE)

    def _test(self) -> None:
        start = self.next().start
        self.need("(")
        suite = self.next().text
        self.need(",")
        case = self.next().text
        close = self.need(")").end
        body = self.block()
        self.functions.append(Function(f"{suite}.{case}", VOID, [], body,
                                       start, body.end, close, test=True))

    def _declaration(self) -> None:
        start = self.peek().start
        specifiers = set()
        while True:
            if self.has("["):
                self.need("[")
                self.need("[")
                if self.next().text != "nodiscard":
                    raise self.fail("only [[nodiscard]] is in this subset")
                self.need("]")
                self.need("]")
                specifiers.add("nodiscard")
            elif self.has("static", "inline", "constexpr"):
                specifiers.add(self.next().text)
            elif self.has("extern"):
                self.next()
                if self.next().text != '"C"':
                    raise self.fail('expected "C" after extern')
                specifiers.add('extern "C"')
            else:
                break
        if not self.at_type():
            raise self.fail(f"unknown type name '{self.peek().text}'")
        kind = self.parse_type()
        token = self.next()
        if token.kind != "name":
            raise self.fail("expected a name", token.start)
        if self.has("("):
            self._function(start, kind, token, frozenset(specifiers))
            return
        self.need("=")
        value = self.ternary()
        self.need(";")
        if "constexpr" not in specifiers and not kind.const:
            raise self.fail("a global that can change is outside this subset",
                            token.start)
        if token.text in self.constants:
            raise self.fail(f"redefinition of '{token.text}'", token.start)
        try:
            known = fold(value, self.constants)
        except ValueError as exc:
            raise self.fail(f"constexpr variable '{token.text}' must be "
                            f"initialized by a constant expression: {exc}",
                            token.start) from None
        self.constants[token.text] = Node(
            "number", token.start, token.end,
            value=float(known) if kind.base == "d" else known,
            type=kind._replace(const=False))

    def _function(self, start: int, returns: Type, name: Token,
                  specifiers: frozenset[str]) -> None:
        self.need("(")
        parameters: list[Parameter] = []
        while not self.has(")"):
            if parameters:
                self.need(",")
            if not self.at_type():
                raise self.fail(f"unknown type name '{self.peek().text}'")
            kind = self.parse_type()
            if kind.length or kind == VOID:
                raise self.fail(f"a parameter of type '{kind}' is outside "
                                f"this subset")
            token = self.next()
            if token.kind != "name":
                raise self.fail("expected a parameter's name", token.start)
            if self.take("["):
                self.need("]")
                kind = kind._replace(pointer=True)
            parameters.append(Parameter(token.text, kind, token.start))
        close = self.need(")").end
        if self.take("noexcept"):
            specifiers = specifiers | {"noexcept"}
        if any(f.name == name.text for f in self.functions):
            raise self.fail(f"redefinition of '{name.text}'", name.start)
        body = self.block()
        self.functions.append(Function(name.text, returns, parameters, body,
                                       start, body.end, close, specifiers))

    # -- statements -------------------------------------------------------

    def block(self) -> Node:
        start = self.need("{").start
        kids = []
        while not self.has("}"):
            if self.peek().kind == "end":
                raise self.fail("expected '}'")
            kids.append(self.statement())
        return Node("block", start, self.next().end, kids=kids)

    def statement(self) -> Node:
        token = self.peek()
        if self.has("{"):
            return self.block()
        if self.has("if"):
            self.next()
            self.need("(")
            test = self.expression()
            self.need(")")
            kids = [test, self.statement()]
            if self.take("else"):
                kids.append(self.statement())
            return Node("if", token.start, kids[-1].end, kids=kids)
        if self.has("while"):
            self.next()
            self.need("(")
            test = self.expression()
            self.need(")")
            body = self.statement()
            return Node("for", token.start, body.end,
                        kids=[None, test, None, body])
        if self.has("for"):
            self.next()
            self.need("(")
            first = None if self.take(";") else self.simple()
            test = None if self.has(";") else self.expression()
            self.need(";")
            step = None if self.has(")") else self.expression()
            self.need(")")
            body = self.statement()
            return Node("for", token.start, body.end,
                        kids=[first, test, step, body])
        if self.has("return", "break", "continue"):
            self.next()
            kids = []
            if token.text == "return" and not self.has(";"):
                kids.append(self.expression())
            return Node(token.text, token.start, self.need(";").end,
                        kids=kids)
        if self.has("do", "switch", "goto", "try", "throw", "new", "delete"):
            raise self.fail(f"'{token.text}' is outside this subset")
        return self.simple()

    def simple(self) -> Node:
        """A declaration or an expression, with its semicolon."""
        token = self.peek()
        if not self.at_type():
            node = self.expression()
            return Node("expression", token.start, self.need(";").end,
                        kids=[node])
        const = self.take("constexpr") is not None
        auto = (self.has("auto") or (self.has("const")
                                     and self.peek(1).text == "auto"))
        if auto:
            const = self.take("const") is not None or const
            self.need("auto")
            kind = None
        else:
            kind = self.parse_type()
            const = const or (kind.const and kind.scalar)
        name = self.next()
        if name.kind != "name":
            raise self.fail("expected a variable's name", name.start)
        old_array = False
        if kind is not None and self.take("["):
            kind = kind._replace(length=self._length())
            self.need("]")
            old_array = True
        kids = []
        zeroed = False
        if self.take("="):
            kids.append(self.expression())
        elif self.take("{"):
            self.need("}")
            zeroed = True
        node = Node("declare", token.start, self.need(";").end, name.text,
                    kids=kids, type=kind)
        node.value = {"const": const, "zeroed": zeroed, "at": name.start,
                      "old_array": old_array}
        return node

    # -- expressions ------------------------------------------------------

    def expression(self) -> Node:
        left = self.ternary()
        if self.has(*_ASSIGN):
            op = self.next().text
            right = self.expression()
            return Node("assign", left.start, right.end, op,
                        kids=[left, right])
        return left

    def ternary(self) -> Node:
        test = self.binary(0)
        if not self.take("?"):
            return test
        yes = self.expression()
        self.need(":")
        no = self.ternary()
        return Node("ternary", test.start, no.end, kids=[test, yes, no])

    def binary(self, level: int) -> Node:
        if level == len(_BINARY_LEVELS):
            return self.unary()
        left = self.binary(level + 1)
        while self.has(*_BINARY_LEVELS[level]):
            op = self.next().text
            right = self.binary(level + 1)
            left = Node("binary", left.start, right.end, op,
                        kids=[left, right])
        return left

    def unary(self) -> Node:
        token = self.peek()
        if self.has("-", "!", "+"):
            self.next()
            inner = self.unary()
            return Node("unary", token.start, inner.end, token.text,
                        kids=[inner])
        if self.has("*"):
            self.next()
            inner = self.unary()
            zero = Node("number", token.start, token.end, value=0, type=INT)
            return Node("index", token.start, inner.end, kids=[inner, zero])
        if self.has("&"):
            raise self.fail("taking an address is outside this subset")
        if self.has("++", "--"):
            self.next()
            inner = self.unary()
            return Node("step", token.start, inner.end, token.text,
                        kids=[inner])
        if self.has("("):
            save = self.at
            self.next()
            if self.at_type():
                kind = self.parse_type()
                self.need(")")
                inner = self.unary()
                return Node("cast", token.start, inner.end, "C",
                            kids=[inner], type=kind)
            self.at = save
        return self.postfix()

    def postfix(self) -> Node:
        node = self.primary()
        while True:
            if self.take("["):
                index = self.expression()
                node = Node("index", node.start, self.need("]").end,
                            kids=[node, index])
            elif self.has("++", "--"):
                token = self.next()
                node = Node("step", node.start, token.end, token.text,
                            kids=[node], value="after")
            elif self.has("."):
                self.next()
                member = self.next()
                if member.text not in ("data", "size"):
                    raise self.fail(f"no member named '{member.text}' in "
                                    f"this subset", member.start)
                self.need("(")
                node = Node(member.text, node.start, self.need(")").end,
                            kids=[node])
            else:
                return node

    def primary(self) -> Node:
        token = self.next()
        if token.kind == "number":
            whole = token.text.isdigit()
            value: Any = int(token.text) if whole else float(token.text)
            if whole and value > 2147483647:
                raise self.fail("integer literal is too large for 'int'",
                                token.start)
            return Node("number", token.start, token.end, value=value,
                        type=INT if whole else DOUBLE)
        if token.kind == "char":
            text = token.text[1:-1]
            code = (_ESCAPES.get(text[1], -1) if text[0] == "\\"
                    else ord(text))
            if not 0 <= code < 128:
                raise self.fail("only ASCII characters are in this subset",
                                token.start)
            return Node("number", token.start, token.end, value=code,
                        type=CHAR)
        if token.text in ("true", "false"):
            return Node("number", token.start, token.end,
                        value=int(token.text == "true"), type=BOOL)
        if token.text in _CASTS:
            self.need("<")
            kind = self.parse_type()
            self.need(">")
            self.need("(")
            inner = self.expression()
            return Node("cast", token.start, self.need(")").end, token.text,
                        kids=[inner], type=kind)
        if token.text == "(":
            inner = self.expression()
            end = self.need(")").end
            return Node("group", token.start, end, kids=[inner])
        if token.kind != "name":
            raise self.fail("expected expression", token.start)
        if not self.take("("):
            return Node("name", token.start, token.end, token.text)
        kids = []
        while not self.has(")"):
            if kids:
                self.need(",")
            kids.append(self.expression())
        return Node("call", token.start, self.next().end, token.text,
                    kids=kids, value=token.end)


def fold(node: Node, constants: Mapping[str, Node]) -> int | float:
    """The value of a constant expression, or ValueError."""
    if node.kind == "number":
        return node.value
    if node.kind == "group":
        return fold(node.kids[0], constants)
    if node.kind == "name":
        if node.name in NUMBERS:
            return NUMBERS[node.name]
        if node.name in constants:
            return constants[node.name].value
        raise ValueError(f"'{node.name}' is not a constant")
    if node.kind == "unary" and node.name in "+-":
        value = fold(node.kids[0], constants)
        return -value if node.name == "-" else value
    if node.kind == "binary" and node.name in ("+", "-", "*", "/"):
        a, b = (fold(kid, constants) for kid in node.kids)
        if node.name == "/":
            if b == 0:
                raise ValueError("division by zero")
            if isinstance(a, int) and isinstance(b, int):
                return int(a / b)
            return a / b
        return a + b if node.name == "+" else \
            a - b if node.name == "-" else a * b
    raise ValueError("it is not constant")


# ---------------------------------------------------------------------------
# Checking and code
# ---------------------------------------------------------------------------

@dataclass
class Local:
    type: Type
    index: int                              # a local, or an array's address
    const: bool
    start: int
    used: bool = False


#: Google Test's checks: the comparison each makes.
_EXPECT = {"NEAR": 3, "TRUE": 1, "FALSE": 1, "EQ": 2, "LT": 2, "LE": 2,
           "GT": 2, "GE": 2}
_COMPARES = {"==": (0x46, 0x61), "!=": (0x47, 0x62), "<": (0x48, 0x63),
             ">": (0x4A, 0x64), "<=": (0x4C, 0x65), ">=": (0x4E, 0x66)}
_ARITHMETIC = {"+": (0x6A, 0xA0), "-": (0x6B, 0xA1), "*": (0x6C, 0xA2),
               "/": (0x6D, 0xA3), "%": (0x6F, 0)}
IMPORTS: dict[str, wasm.Signature] = {
    **{f"libm.{name}": ((F64,) * count, (F64,))
       for name, (count, how) in MATH.items() if callable(how)},
    "gtest.expect": ((I32, I32, F64, F64, F64), ()),
    "std.abort": ((), ()),
    "ubsan.arithmetic": ((I32, I32, I32), (I32,)),
    "asan.index": ((I32, I32), (I32,)),
    "cov.edge": ((I32,), ())}


class Generator:
    """Checks one function's types, and writes its instructions."""

    def __init__(self, unit: Unit, function: Function):
        self.unit, self.function = unit, function
        self.asm = Asm()
        self.locals: list[int] = []
        self.scopes: list[dict[str, Local]] = [{}]
        self.depth = 0
        self.loops: list[tuple[int, int]] = []

    def fail(self, message: str, node: Any) -> CompileError:
        at = node if isinstance(node, int) else node.start
        return self.unit.parser.fail(message, at)

    # -- names ------------------------------------------------------------

    def new_local(self, kind: int) -> int:
        self.locals.append(kind)
        return len(self.function.parameters) + len(self.locals) - 1

    def find(self, node: Node) -> Local | None:
        for scope in reversed(self.scopes):
            if node.name in scope:
                return scope[node.name]
        return None

    def declare(self, name: str, local: Local) -> None:
        if name in self.scopes[-1]:
            raise self.fail(f"redefinition of '{name}'", local.start)
        self.scopes[-1][name] = local

    def close_scope(self) -> None:
        for name, local in self.scopes.pop().items():
            if not local.used:
                raise self.fail(f"unused variable '{name}' "
                                f"[-Wunused-variable]", local.start)

    # -- the function -----------------------------------------------------

    def generate(self) -> tuple[list[tuple[int, int]], bytes]:
        fn = self.function
        for n, parameter in enumerate(fn.parameters):
            self.declare(parameter.name, Local(
                parameter.type, n, parameter.type.const
                and parameter.type.scalar, parameter.start))
        self.edge()
        for kid in fn.body.kids:
            self.statement(kid)
        if fn.returns != VOID:
            if not returns(fn.body):
                raise self.fail(
                    "non-void function does not return a value in all "
                    "control paths [-Wreturn-type]", fn.body.end - 1)
            if fn.returns.wasm == F64:      # never reached; it must be there
                self.asm.f64(0.0)
            else:
                self.asm.i32(0)
        for name, local in self.scopes[0].items():
            if not local.used:
                what = ("parameter" if local.index < len(fn.parameters)
                        and local.type.length == 0 else "variable")
                raise self.fail(f"unused {what} '{name}' "
                                f"[-Wunused-{what}]", local.start)
        return [(1, kind) for kind in self.locals], bytes(self.asm.out)

    def edge(self) -> None:
        """Mark a branch, when the build reports coverage."""
        if self.unit.coverage and not self.function.test:
            self.asm.i32(self.unit.edges)
            self.unit.edges += 1
            self.host("cov.edge")

    def host(self, name: str) -> None:
        self.asm.call(self.unit.imports.index(name))

    def open(self, op: int = 0x02) -> None:
        self.asm.op(op, 0x40)
        self.depth += 1

    def close(self) -> None:
        self.asm.op(0x0B)
        self.depth -= 1

    def jump(self, depth: int, op: int = 0x0C) -> None:
        """Branch out of the block that was opened at ``depth``."""
        self.asm.op(op, *wasm.uleb(self.depth - depth - 1))

    # -- statements -------------------------------------------------------

    def statement(self, node: Node) -> None:
        getattr(self, "do_" + node.kind)(node)

    def do_block(self, node: Node) -> None:
        self.scopes.append({})
        for kid in node.kids:
            self.statement(kid)
        self.close_scope()

    def do_expression(self, node: Node) -> None:
        kid = node.kids[0]
        if kid.kind in ("assign", "step"):
            self.write(kid)
            return
        kind = self.value(kid)
        if kind != VOID:
            called = kid.name if kid.kind == "call" else None
            fn = self.unit.known.get(called or "")
            if fn is None or "nodiscard" in fn.specifiers:
                raise self.fail(
                    "expression result unused [-Wunused-value]"
                    if fn is None else
                    f"ignoring return value of '{called}' declared with "
                    f"'nodiscard' [-Wunused-result]", kid)
            self.asm.op(0x1A)

    def do_declare(self, node: Node) -> None:
        kind, how = node.type, node.value
        if kind is not None and kind.length:
            if node.kids:
                raise self.fail("an array can only be left alone or zeroed "
                                "with {} in this subset", node)
            address = self.unit.reserve(kind)
            local = Local(kind, address, False, how["at"])
            self.declare(node.name, local)
            if how["zeroed"]:
                self.zero(kind, address)
            return
        if not node.kids:
            raise self.fail(f"variable '{node.name}' is given no value",
                            how["at"])
        if kind == VOID:
            raise self.fail("a variable cannot be void", node)
        got = self.value(node.kids[0])
        if kind is None:
            kind = decayed(got)._replace(const=False) if got.length \
                else got._replace(const=got.const and got.pointer)
            got = decayed(got)
        self.convert(got, kind, node.kids[0])
        index = self.new_local(kind.wasm)
        self.asm.set(index)
        self.declare(node.name, Local(kind, index, how["const"],
                                      how["at"]))

    def zero(self, kind: Type, address: int) -> None:
        """Store a zero in every element, one at a time."""
        op, align = _STORE[kind.base]
        at = self.new_local(I32)
        self.asm.i32(_SIZE[kind.base] * kind.length).set(at)
        self.asm.op(0x03, 0x40)
        self.asm.get(at).i32(_SIZE[kind.base]).op(0x6B).set(at).get(at)
        if kind.base == "d":
            self.asm.f64(0.0)
        else:
            self.asm.i32(0)
        self.asm.op(op, align, *wasm.uleb(address))
        self.asm.get(at).op(0x0D, 0x00, 0x0B)

    def do_if(self, node: Node) -> None:
        test, yes, *no = node.kids
        outer = self.depth
        self.open()
        inner = self.depth
        self.open()
        self.condition(test)
        self.asm.op(0x45)
        self.jump(inner, 0x0D)
        self.edge()
        self.nested(yes)
        self.jump(outer)
        self.close()
        self.edge()
        if no:
            self.nested(no[0])
        self.close()

    def nested(self, node: Node) -> None:
        self.do_block(node if node.kind == "block" else Node(
            "block", node.start, node.end, kids=[node]))

    def do_for(self, node: Node) -> None:
        first, test, step, body = node.kids
        self.scopes.append({})
        if first is not None:
            self.statement(first)
        out = self.depth
        self.open()
        again = self.depth
        self.open(0x03)
        if test is not None:
            self.condition(test)
            self.asm.op(0x45)
            self.jump(out, 0x0D)
        self.edge()
        skip = self.depth
        self.open()
        self.loops.append((out, skip))
        self.nested(body)
        self.loops.pop()
        self.close()
        if step is not None:
            if step.kind not in ("assign", "step"):
                raise self.fail("expression result unused [-Wunused-value]",
                                step)
            self.write(step)
        self.jump(again)
        self.close()
        self.close()
        self.close_scope()

    def do_break(self, node: Node) -> None:
        if not self.loops:
            raise self.fail(f"'{node.kind}' statement not in loop statement",
                            node)
        self.jump(self.loops[-1][0 if node.kind == "break" else 1])

    do_continue = do_break

    def do_return(self, node: Node) -> None:
        wanted = self.function.returns
        if not node.kids:
            if wanted != VOID:
                raise self.fail(f"non-void function '{self.function.name}' "
                                f"should return a value [-Wreturn-type]",
                                node)
        else:
            if wanted == VOID:
                raise self.fail(f"void function '{self.function.name}' "
                                f"should not return a value", node)
            self.convert(self.value(node.kids[0]), wanted, node.kids[0])
        self.asm.op(0x0F)

    # -- expressions ------------------------------------------------------

    def convert(self, got: Type, wanted: Type, node: Node) -> None:
        """Turn the value on the stack into ``wanted``, if C++ would."""
        got = decayed(got)
        if got.pointer or wanted.pointer:
            if got.pointer != wanted.pointer or got.base != wanted.base:
                raise self.fail(f"cannot initialize a value of type "
                                f"'{wanted}' with one of type '{got}'", node)
            if got.const and not wanted.const:
                raise self.fail(f"passing '{got}' as '{wanted}' discards "
                                f"const", node)
            return
        if VOID in (got, wanted):
            raise self.fail(f"cannot turn '{got}' into '{wanted}'", node)
        if got.base == wanted.base:
            return
        if wanted.base == "d":
            if got.base == "m":
                raise self.fail("'std::size_t' needs a cast to 'double' "
                                "[-Wimplicit-int-float-conversion]", node)
            self.asm.op(0xB7)
            return
        if got.base == "d":
            raise self.fail(
                f"implicit conversion turns floating-point number into "
                f"integer: 'double' to '{wanted}' [-Wfloat-conversion]", node)
        if node.kind == "number" and wanted.base in "chlm" \
                and 0 <= node.value < 128:
            return
        if got.base not in _WIDENS[wanted.base]:
            raise self.fail(
                f"implicit conversion from '{got}' to '{wanted}' may change "
                f"the value [-Wconversion]", node)

    def condition(self, node: Node) -> None:
        kind = decayed(self.value(node))
        if kind.pointer or kind == VOID:
            raise self.fail(f"value of type '{kind}' is not a condition here",
                            node)
        if kind.base == "d":
            raise self.fail("implicit conversion turns floating-point number "
                            "into bool: 'double' to 'bool' "
                            "[-Wfloat-conversion]", node)

    def value(self, node: Node) -> Type:
        """Leave an expression's value on the stack, and give its type."""
        kind = getattr(self, "on_" + node.kind)(node)
        node.type = node.type or kind
        return kind

    def on_number(self, node: Node) -> Type:
        assert node.type is not None
        if node.type.base == "d":
            self.asm.f64(node.value)
        else:
            self.asm.i32(node.value)
        return node.type

    def on_group(self, node: Node) -> Type:
        return self.value(node.kids[0])

    def on_name(self, node: Node) -> Type:
        local = self.find(node)
        if local is not None:
            local.used = True
            if local.type.length:
                self.asm.i32(local.index)
            else:
                self.asm.get(local.index)
            return local.type
        if node.name in NUMBERS:
            self.asm.f64(NUMBERS[node.name])
            return DOUBLE
        constant = self.unit.parser.constants.get(node.name)
        if constant is None:
            raise self.fail(f"use of undeclared identifier '{node.name}'",
                            node)
        return self.on_number(constant)

    def on_cast(self, node: Node) -> Type:
        wanted = node.type
        assert wanted is not None
        got = decayed(self.value(node.kids[0]))
        if wanted.pointer or got.pointer:
            if not (wanted.pointer and got.pointer):
                raise self.fail(f"cannot cast from '{got}' to '{wanted}'",
                                node)
            if got.const and not wanted.const and node.name != "C":
                raise self.fail(f"{node.name} from '{got}' to '{wanted}' "
                                f"casts away qualifiers", node)
            if got.base != wanted.base and (node.name == "static_cast" or not {
                    got.base, wanted.base} <= {"c", "h"}):
                raise self.fail(f"{node.name} from '{got}' to '{wanted}' is "
                                f"not allowed", node)
            return wanted
        if VOID in (got, wanted) or node.name == "reinterpret_cast":
            raise self.fail(f"cannot cast from '{got}' to '{wanted}'", node)
        if got.base == "d" and wanted.base != "d":
            self.asm.op(0xAA)
        elif wanted.base == "d" and got.base != "d":
            self.asm.op(0xB7)
        if wanted.base == "b":
            self.asm.op(0x45, 0x45)
        elif wanted.base in "ch" and got.base not in (wanted.base, "b"):
            self.asm.i32(256).op(0x6F)      # as -fsanitize would, in range
        return wanted

    def on_unary(self, node: Node) -> Type:
        if node.name == "!":
            self.condition(node.kids[0])
            self.asm.op(0x45)
            return BOOL
        inner = node.kids[0]
        if node.name == "-" and inner.kind == "number" \
                and inner.type == INT:
            self.asm.i32(-inner.value)
            return INT
        mark = len(self.asm.out)
        kind = self.arithmetic(self.value(inner), inner)
        if node.name == "-":
            if kind.base == "d":
                self.asm.op(0x9A)
            else:
                code = bytes(self.asm.out[mark:])
                del self.asm.out[mark:]
                self.asm.i32(0)
                self.asm.out += code
                self.integer("-")
        return kind

    def arithmetic(self, kind: Type, node: Node) -> Type:
        """The type a value has in arithmetic, or an error."""
        kind = decayed(kind)
        if kind.pointer or kind == VOID:
            raise self.fail(f"invalid operand of type '{kind}'", node)
        if kind.base == "m":
            raise self.fail("arithmetic on 'std::size_t' is outside this "
                            "subset; cast it to 'int'", node)
        return kind if kind.base in "dl" else INT

    def integer(self, op: str) -> None:
        """An int operation on the two values on the stack."""
        if self.unit.sanitize and op in "+-*":
            self.asm.i32("+-*".index(op))
            self.host("ubsan.arithmetic")
        else:
            self.asm.op(_ARITHMETIC[op][0])

    def pair(self, left: Node, right: Node) -> Type:
        """Both operands on the stack, as the type they share."""
        a = self.arithmetic(self.value(left), left)
        mark = len(self.asm.out)
        b = self.arithmetic(self.value(right), right)
        if a.base == b.base:
            return a
        if "d" in (a.base, b.base):
            if b.base == "d":
                self.asm.out.insert(mark, 0xB7)
            else:
                self.asm.op(0xB7)
            return DOUBLE
        return Type("l")

    def on_binary(self, node: Node) -> Type:
        left, right = node.kids
        op = node.name
        if op in ("&&", "||"):
            return self.logic(node)
        if op in _COMPARES:
            kinds = {self.peek_type(left).base, self.peek_type(right).base}
            if kinds == {"m"}:
                raise self.fail("comparing 'std::size_t' is outside this "
                                "subset; cast it to 'int'", node)
            if "m" in kinds:
                raise self.fail("comparison of integers of different signs "
                                "[-Wsign-compare]", node)
            kind = self.pair(left, right)
            self.asm.op(_COMPARES[op][kind.base == "d"])
            return BOOL
        kind = self.pair(left, right)
        if kind.base == "d":
            if op == "%":
                raise self.fail("invalid operands to binary expression "
                                "('double' and '%')", node)
            self.asm.op(_ARITHMETIC[op][1])
        else:
            self.integer(op)
        return kind

    def peek_type(self, node: Node) -> Type:
        """An expression's type, without keeping its instructions."""
        mark, count, edges = (len(self.asm.out), len(self.locals),
                              self.unit.edges)
        kind = decayed(self.value(node))
        del self.asm.out[mark:]
        del self.locals[count:]
        self.unit.edges = edges
        return kind

    def logic(self, node: Node) -> Type:
        left, right = node.kids
        result = self.new_local(I32)
        out = self.depth
        self.condition(left)
        self.asm.set(result)
        self.open()
        self.asm.get(result)
        if node.name == "&&":
            self.asm.op(0x45)
        self.jump(out, 0x0D)
        self.edge()
        self.condition(right)
        self.asm.set(result)
        self.close()
        self.asm.get(result)
        return BOOL

    def on_ternary(self, node: Node) -> Type:
        test, yes, no = node.kids
        a, b = self.peek_type(yes), self.peek_type(no)
        if a.pointer or b.pointer or VOID in (a, b):
            raise self.fail("this '?:' is outside this subset", node)
        kind = a._replace(const=False) if a.base == b.base else (
            DOUBLE if "d" in (a.base, b.base) else INT)
        result = self.new_local(kind.wasm)
        out = self.depth
        self.open()
        other = self.depth
        self.open()
        self.condition(test)
        self.asm.op(0x45)
        self.jump(other, 0x0D)
        self.edge()
        self.convert(self.value(yes), kind, yes)
        self.asm.set(result)
        self.jump(out)
        self.close()
        self.edge()
        self.convert(self.value(no), kind, no)
        self.asm.set(result)
        self.close()
        self.asm.get(result)
        return kind

    # -- memory and assignment --------------------------------------------

    def place(self, node: Node) -> Type:
        """Leave the address of an element on the stack; its type."""
        base, index = node.kids
        kind = self.value(base)
        if kind.scalar:
            raise self.fail("subscripted value is not an array or pointer",
                            node)
        got = decayed(self.value(index))
        if got.base not in "ilmch" or got.pointer:
            raise self.fail(f"array subscript is of type '{got}', not an "
                            f"integer", index)
        if self.unit.sanitize and kind.length:
            self.asm.i32(kind.length)
            self.host("asan.index")
        if _SIZE[kind.base] > 1:
            self.asm.i32(_SIZE[kind.base]).op(0x6C)
        self.asm.op(0x6A)
        return Type(kind.base, const=kind.const)

    def on_index(self, node: Node) -> Type:
        kind = self.place(node)
        op, align = _LOAD[kind.base]
        self.asm.op(op, align, 0)
        return kind._replace(const=False)

    def on_data(self, node: Node) -> Type:
        kind = self.value(node.kids[0])
        if not kind.length:
            raise self.fail("data() is a member of std::array only", node)
        return decayed(kind)

    def on_size(self, node: Node) -> Type:
        kind = self.peek_type(node.kids[0])
        local = self.find(node.kids[0])
        if local is None or not local.type.length:
            raise self.fail(f"size() is not a member of '{kind}'", node)
        self.asm.i32(local.type.length)
        return Type("m")

    def on_assign(self, node: Node) -> Type:
        raise self.fail("an assignment used as a value is outside this "
                        "subset", node)

    on_step = on_assign

    def write(self, node: Node) -> None:
        """An assignment, or ``++`` and ``--``, as a statement."""
        target = node.kids[0]
        while target.kind == "group":
            target = target.kids[0]
        one = Node("number", node.start, node.end, value=1, type=INT)
        op = node.name[0] if node.name != "=" else ""
        right = one if node.kind == "step" else node.kids[1]
        if target.kind == "name":
            local = self.find(target)
            if local is None:
                raise self.fail(f"use of undeclared identifier "
                                f"'{target.name}'", target)
            if local.const:
                raise self.fail(f"cannot assign to variable "
                                f"'{target.name}' with const-qualified type",
                                target)
            if not local.type.scalar:
                raise self.fail("assigning a pointer or an array is outside "
                                "this subset", target)
            self.combine(target, op, right, local.type, node)
            self.asm.set(local.index)
            return
        if target.kind != "index":
            raise self.fail("expression is not assignable", target)
        kind = self.place(target)
        if kind.const:
            raise self.fail("cannot assign through a pointer to const",
                            target)
        self.combine(target, op, right, kind, node)
        code, align = _STORE[kind.base]
        self.asm.op(code, align, 0)

    def combine(self, target: Node, op: str, right: Node, kind: Type,
                node: Node) -> None:
        """The value an assignment stores, on the stack as ``kind``."""
        if not op:
            self.convert(self.value(right), kind, right)
            return
        whole = Node("binary", node.start, node.end, op, kids=[target, right])
        got = self.on_binary(whole)
        if got.base == "i" and kind.base in "chb":
            raise self.fail(f"implicit conversion from 'int' to '{kind}' may "
                            f"change the value [-Wconversion]", node)
        self.convert(got, kind, whole)

    # -- calls ------------------------------------------------------------

    def on_call(self, node: Node) -> Type:
        name = node.name.removeprefix("std::")
        if node.name in ("std::max", "std::min"):
            return self.extreme(node, name)
        if node.name in ("std::abort", "abort"):
            self.count_arguments(node, 0)
            self.host("std.abort")
            return VOID
        if name in MATH and (node.name != name or name not in
                             self.unit.known):
            count, how = MATH[name]
            self.count_arguments(node, count)
            for kid in node.kids:
                self.convert(self.value(kid), DOUBLE, kid)
            if isinstance(how, int):
                self.asm.op(how)
            else:
                self.host(f"libm.{name}")
            return DOUBLE
        expect = re.fullmatch(r"EXPECT_([A-Z]+)", node.name)
        if expect and expect.group(1) in _EXPECT:
            return self.expect(node, expect.group(1))
        fn = self.unit.known.get(node.name)
        if fn is None:
            if node.name == self.function.name:
                raise self.fail("recursion is outside this subset", node)
            raise self.fail(f"use of undeclared identifier '{node.name}'",
                            node)
        self.count_arguments(node, len(fn.parameters))
        for kid, parameter in zip(node.kids, fn.parameters):
            self.convert(self.value(kid),
                         parameter.type if parameter.type.pointer else
                         parameter.type._replace(const=False), kid)
        self.asm.call(len(self.unit.imports) + self.unit.order[fn.name])
        return fn.returns

    def count_arguments(self, node: Node, count: int) -> None:
        if len(node.kids) != count:
            raise self.fail(f"no matching function for call to "
                            f"'{node.name}': it takes {count} argument"
                            f"{'s' * (count != 1)}, and {len(node.kids)} "
                            f"{'were' if len(node.kids) != 1 else 'was'} "
                            f"given", node)

    def extreme(self, node: Node, name: str) -> Type:
        """``std::max(a, b)`` is ``a < b ? b : a``, and min ``b < a``."""
        self.count_arguments(node, 2)
        kinds = [self.peek_type(kid)._replace(const=False)
                 for kid in node.kids]
        if kinds[0] != kinds[1] or not kinds[0].scalar:
            raise self.fail(f"no matching function for call to '{name}': "
                            f"'{kinds[0]}' and '{kinds[1]}' are different "
                            f"types", node)
        kind = kinds[0]
        a, b = self.new_local(kind.wasm), self.new_local(kind.wasm)
        self.value(node.kids[0])
        self.asm.set(a)
        self.value(node.kids[1])
        self.asm.set(b)
        out = self.depth
        self.open()
        if name == "max":
            self.asm.get(a).get(b)
        else:
            self.asm.get(b).get(a)
        self.asm.op(_COMPARES["<"][kind.base == "d"], 0x45)
        self.jump(out, 0x0D)
        self.asm.get(b).set(a)
        self.close()
        self.asm.get(a)
        return kind

    def expect(self, node: Node, check: str) -> Type:
        """One Google Test check, reported to the harness as it is made."""
        if not self.function.test:
            raise self.fail(f"'{node.name}' belongs in a TEST", node)
        self.count_arguments(node, _EXPECT[check])
        self.asm.i32(list(_EXPECT).index(check))
        self.asm.i32(self.unit.source.count("\n", 0, node.start) + 1)
        for kid in node.kids:
            if check in ("TRUE", "FALSE"):
                self.condition(kid)
                self.asm.op(0xB7)
            else:
                self.convert(self.value(kid), DOUBLE, kid)
        for _ in range(3 - len(node.kids)):
            self.asm.f64(0.0)
        self.host("gtest.expect")
        return VOID


def decayed(kind: Type) -> Type:
    """An array used as a value is a pointer to its first element."""
    return kind._replace(length=0, pointer=True) if kind.length else kind


def returns(node: Node) -> bool:
    """Whether every path through a statement ends in a return."""
    if node.kind == "return":
        return True
    if node.kind == "block":
        return any(returns(kid) for kid in node.kids)
    if node.kind == "if":
        return len(node.kids) == 3 and returns(node.kids[1]) \
            and returns(node.kids[2])
    if node.kind == "for" and (node.kids[1] is None or (
            node.kids[1].kind == "number" and node.kids[1].value)):
        return not breaks(node.kids[3])
    if node.kind == "expression":
        return node.kids[0].kind == "call" \
            and node.kids[0].name in ("std::abort", "abort")
    return False


def breaks(node: Node) -> bool:
    if node.kind == "break":
        return True
    return node.kind in ("block", "if") and any(
        breaks(kid) for kid in node.kids if isinstance(kid, Node))


# ---------------------------------------------------------------------------
# The unit, and the program it makes
# ---------------------------------------------------------------------------

class Unit:
    """One file being compiled."""

    def __init__(self, source: str, name: str, sanitize: bool,
                 coverage: bool):
        self.source = source
        self.sanitize, self.coverage = sanitize, coverage
        self.parser = Parser(source, name)
        self.known: dict[str, Function] = {}
        self.order: dict[str, int] = {}
        self.imports = list(IMPORTS)
        self.edges = 0
        self.memory = 1024

    def reserve(self, kind: Type) -> int:
        """A fixed address for a local array."""
        address = (self.memory + 7) // 8 * 8
        self.memory = address + _SIZE[kind.base] * kind.length
        if self.memory > PAGE - INPUT_ROOM:
            raise self.parser.fail("the arrays do not fit in memory")
        return address

    def build(self) -> Program:
        self.parser.parse()
        bodies, errors = [], []
        for function in self.parser.functions:
            try:
                locals_, code = Generator(self, function).generate()
                bodies.append(wasm.body(locals_, code))
            except CompileError as exc:
                errors += exc.diagnostics
                bodies.append(b"")
            self.order[function.name] = len(self.order)
            if not function.test:
                self.known[function.name] = function
        if errors:
            raise CompileError(errors)
        return Program(self.source, self.parser, self._module(bodies),
                       self.edges)

    def _module(self, bodies: list[bytes]) -> bytes:
        functions = self.parser.functions
        types = [wasm.functype(*IMPORTS[name]) for name in self.imports]
        types += [wasm.functype(
            tuple(p.type.wasm for p in f.parameters),
            () if f.returns == VOID else (f.returns.wasm,))
            for f in functions]
        entries = []
        for n, full in enumerate(self.imports):
            module, name = full.split(".")
            entries.append(wasm.name(module) + wasm.name(name) + b"\x00"
                           + wasm.uleb(n))
        first = len(self.imports)
        exports = [wasm.name(f.name) + b"\x00" + wasm.uleb(first + n)
                   for n, f in enumerate(functions)]
        return (wasm.HEADER + wasm.section(1, wasm.vec(types))
                + wasm.section(2, wasm.vec(entries))
                + wasm.section(3, wasm.vec([wasm.uleb(first + n)
                                            for n in range(len(functions))]))
                + wasm.section(5, wasm.vec([b"\x00\x01"]))
                + wasm.section(7, wasm.vec(
                    exports + [wasm.name("memory") + b"\x02\x00"]))
                + wasm.section(10, wasm.vec(bodies)))


@dataclass(frozen=True)
class Out:
    """An argument that a function writes one value through."""

    base: str                               # "d" for double, "i" for int


@dataclass
class Check:
    """One EXPECT_ that ran, and how it went."""

    kind: str
    line: int
    values: tuple[float, float, float]
    passed: bool


class Program:
    """A compiled file, and ways to run it."""

    def __init__(self, source: str, parser: Parser, module: bytes,
                 edges: int):
        self.source, self.module, self.edges = source, module, edges
        self.parser = parser
        self.functions = {f.name: f for f in parser.functions
                          if not f.test}
        self.tests = [f.name for f in parser.functions if f.test]
        self.decoded = WasmModule.decode(module, IMPORTS)

    @property
    def symbols(self) -> dict[str, str]:
        """What the library exports: each symbol, and the return type that
        its name does not hold."""
        return {f.symbol: str(f.returns) for f in self.functions.values()
                if f.exported}

    def start(self, fuel: int = 5_000_000) -> Running:
        return Running(self, fuel)


class Running:
    """One instance of a program, with its libm and its test harness."""

    def __init__(self, program: Program, fuel: int):
        self.program = program
        self.checks: list[Check] = []
        self.edges: set[int] = set()
        host: dict[str, Callable[..., list[Any]]] = {
            f"libm.{name}": self._libm(how)
            for name, (_, how) in MATH.items() if callable(how)}
        host.update({
            "gtest.expect": self._expect, "std.abort": self._abort,
            "ubsan.arithmetic": self._arithmetic,
            "asan.index": self._index, "cov.edge": self._edge})
        self.instance = WasmInstance(program.decoded, fuel, host)

    def _libm(self, how: Callable[..., float]) -> Callable[..., list[Any]]:
        def call(*args: float) -> list[Any]:
            self.instance.burned += LIBM_COST - 1
            return [how(*args)]
        return call

    def _expect(self, kind: int, line: int, a: float, b: float,
                c: float) -> list[Any]:
        name = list(_EXPECT)[kind]
        passed = {"NEAR": abs(a - b) <= c, "TRUE": a != 0, "FALSE": a == 0,
                  "EQ": a == b, "LT": a < b, "LE": a <= b, "GT": a > b,
                  "GE": a >= b}[name]
        self.checks.append(Check(name, line, (a, b, c), passed))
        return []

    @staticmethod
    def _abort() -> list[Any]:
        raise Trap("abort() was called")

    @staticmethod
    def _arithmetic(a: int, b: int, op: int) -> list[Any]:
        value = a + b if op == 0 else a - b if op == 1 else a * b
        if not -(1 << 31) <= value < 1 << 31:
            raise Trap(f"signed integer overflow: {a} {'+-*'[op]} {b} cannot "
                       f"be represented in type 'int'")
        return [value]

    @staticmethod
    def _index(index: int, length: int) -> list[Any]:
        if not 0 <= index < length:
            raise Trap(f"index {index} out of bounds for an array of "
                       f"{length}")
        return [index]

    def _edge(self, number: int) -> list[Any]:
        self.edges.add(number)
        return []

    def call(self, name: str, *args: Any) -> Any:
        """Call with numbers, and addresses where there are pointers. A call
        the function's parameters do not fit is refused, as a compiler would
        refuse it."""
        fn = self.program.functions.get(name)
        kinds = [p.type.wasm for p in fn.parameters] if fn else []
        if len(args) != len(kinds) or any(
                not isinstance(a, int if kind == I32 else (int, float))
                for a, kind in zip(args, kinds)):
            takes = ", ".join(str(p.type) for p in fn.parameters) if fn else ""
            raise Trap(f"{name} takes ({takes})")
        found = self.instance.call(name, *(
            a if kind == I32 else float(a) for a, kind in zip(args, kinds)))
        return found[0] if found else None

    def result(self, name: str, *args: Any) -> tuple[Any, ...]:
        """Call with ``bytes`` and ``Out`` where the function has pointers.
        What it returned, unless it is void, and then what it wrote through
        each ``Out``."""
        given, outs = [], []
        fn = self.program.functions.get(name)
        for parameter, arg in zip(fn.parameters if fn else (), args):
            fits = arg.base if isinstance(arg, Out) else "ch"
            if parameter.type.pointer != isinstance(arg, (bytes, Out)) or (
                    parameter.type.pointer
                    and parameter.type.base not in fits):
                raise Trap(f"{name} takes {parameter.type} "
                           f"'{parameter.name}', and was given {arg!r}")
        for arg in args:
            if isinstance(arg, bytes):
                arg = self.feed(arg)[0]
            elif isinstance(arg, Out):      # below 1024 nothing else is kept
                outs.append((8 * len(outs) + 8, "<" + arg.base))
                arg = outs[-1][0]
                self.instance.memory[arg:arg + 8] = bytes(8)
            given.append(arg)
        returned = self.call(name, *given)
        kept = () if returned is None else (returned,)
        return (*kept, *(struct.unpack_from(
            how, self.instance.memory, at)[0] for at, how in outs))

    def cost(self, name: str, *args: Any) -> int:
        """The instructions one call executes. It is the same every time."""
        before = self.instance.burned
        self.result(name, *args)
        return self.instance.burned - before

    def feed(self, data: bytes) -> tuple[int, int]:
        """Put bytes at the very end of memory; their address and size. A
        read past the last one is outside memory, and traps."""
        if len(data) > INPUT_ROOM:
            raise ValueError("the input is too long")
        address = len(self.instance.memory) - len(data)
        self.instance.memory[address:] = data
        return address, len(data)

    def run_test(self, name: str) -> list[Check]:
        """Run one TEST, and give the checks it made."""
        self.checks = []
        self.call(name)
        return self.checks


def compile_cpp(source: str, name: str = "pricing.cpp",
                sanitize: bool = False, coverage: bool = False) -> Program:
    """Compile a file, or raise CompileError with what is wrong."""
    return Unit(source, name, sanitize, coverage).build()
