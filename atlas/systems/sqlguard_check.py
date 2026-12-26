"""What a query says, before any database sees it.

``read`` splits a text into the same words that the database will, so that
``DROP`` in a comment or in quotation marks is not mistaken for a command, and
a command is not hidden by one. ``checked`` then refuses all but one statement
that reads. What it returns is put together again from what was read, without
the comments: that text is what runs, and never the one that came in.

SQLite and PostgreSQL do not split a text alike. Comments nest in one and not
in the other, and PostgreSQL has two more ways to write a string. So the
dialect is part of the question.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Callable, Iterable, Iterator

from ..errors import Refusal

SQLITE, POSTGRES = "sqlite", "postgres"
LONGEST = 20_000

#: Words that change something, or begin what does. As a command they have no
#: place in a query that reads. A column of that name goes in double quotes.
CHANGES = frozenset("""
    drop alter insert update delete merge truncate create grant revoke into
    attach detach pragma vacuum reindex copy execute prepare deallocate
    listen notify reassign refresh cluster checkpoint discard savepoint
    rollback commit""".split())
#: These are functions as well: ``replace(name, 'a', 'b')`` changes nothing.
BOTH = frozenset({"replace", "truncate", "insert"})
STARTS = ("select", "with", "values")
#: What may stand after a table's name and is not a name for it.
_FOLLOW = frozenset("""
    where on join left right full inner outer cross natural using order group
    having limit offset union intersect except window indexed not tablesample
    set fetch for lateral""".split())
#: Functions that take one row at a time, so that a LIMIT ends the reading.
_ROWWISE = frozenset("""
    lower upper length substr substring round abs coalesce ifnull nullif date
    time datetime julianday strftime trim ltrim rtrim replace printf format
    instr hex typeof iif cast in""".split())
#: And words after which a whole table may have to be read first.
_WHOLE = frozenset("""
    where join group order having distinct union intersect except with over
    window exists limit""".split())


class QueryRefused(Refusal):
    """A query that is not run. ``kind`` is a word for the log, and the text
    says what would help."""

    def __init__(self, kind: str, reason: str):
        self.kind, self.reason = kind, reason
        super().__init__(reason)


@dataclass(frozen=True)
class Token:
    kind: str       # word, quoted, string, number, sign or space
    text: str

    @property
    def name(self) -> str:
        """A word, or a quoted name, as the database looks it up."""
        if self.kind == "word":
            return self.text.lower()
        return self.text[1:-1].replace(self.text[-1] * 2, self.text[-1])


_WORD = re.compile(r"[^\W\d][\w$]*")
_NUMBER = re.compile(r"0[xX][0-9a-fA-F_]+|(?:\d[\d_]*(?:\.[\d_]*)?|\.\d[\d_]*)"
                     r"(?:[eE][+-]?\d+)?")
_SPACE = re.compile(r"[ \t\r\n\f]+")
_DOLLAR = re.compile(r"\$(?:[^\W\d]\w*)?\$")


def _bad(what: str) -> QueryRefused:
    return QueryRefused("unreadable", what)


def _until(text: str, at: int, end: str, backslash: bool = False) -> int:
    """Past the end of a quoted stretch, in which a doubled mark is one."""
    n = at
    while n < len(text):
        if backslash and text[n] == "\\":
            n += 2
        elif text[n] == end:
            if text[n:n + 2] != end * 2 or end == "]":
                return n + 1
            n += 2
        else:
            n += 1
    raise _bad(f"a {end} is never closed")


def _comment(text: str, at: int, nests: bool) -> int:
    depth, n = 1, at + 2
    while n < len(text):
        if text.startswith("*/", n):
            depth, n = depth - 1, n + 2
            if not depth:
                return n
        elif nests and text.startswith("/*", n):
            depth, n = depth + 1, n + 2
        else:
            n += 1
    raise _bad("a comment is never closed")


def read(sql: str, dialect: str) -> list[Token]:
    """The words of a text. Each comment is one space."""
    if not isinstance(sql, str) or not sql.strip():
        raise _bad("the query is empty")
    if len(sql) > LONGEST:
        raise _bad(f"the query is over {LONGEST:,} characters")
    if re.search(r"[\x00-\x08\x0b\x0e-\x1f\x7f]", sql):
        raise _bad("the query holds a control character")
    postgres, found, n = dialect == POSTGRES, [], 0

    def take(kind: str, end: int) -> None:
        nonlocal n
        found.append(Token(kind, sql[n:end]))
        n = end
    while n < len(sql):
        char = sql[n]
        if space := _SPACE.match(sql, n):
            take("space", space.end())
        elif sql.startswith("--", n):
            end = re.compile(r"[\r\n]" if postgres else r"\n").search(sql, n)
            n = end.start() if end else len(sql)
            found.append(Token("space", " "))
        elif sql.startswith("/*", n):
            n = _comment(sql, n, postgres)
            found.append(Token("space", " "))
        elif char == "'":
            before = found[-1] if found else None
            take("string", _until(sql, n + 1, "'", postgres and
                                  before is not None and before.kind == "word"
                                  and before.text in ("e", "E")))
        elif char == '"':
            if sql[max(0, n - 2):n].lower() == "u&":
                raise _bad('a name is written with U&""')
            take("quoted", _until(sql, n + 1, '"'))
        elif char in "`[" and not postgres:
            take("quoted", _until(sql, n + 1, "]" if char == "[" else "`"))
        elif postgres and (mark := _DOLLAR.match(sql, n)):
            end = sql.find(mark.group(), mark.end())
            if end < 0:
                raise _bad(f"a {mark.group()} is never closed")
            take("string", end + len(mark.group()))
        elif word := _WORD.match(sql, n):
            take("word", word.end())
        elif number := _NUMBER.match(sql, n):
            take("number", number.end())
        elif char.isspace() or not char.isprintable():
            raise _bad(f"the query holds a character that does not show "
                       f"(U+{ord(char):04X})")
        else:
            take("sign", n + 1)
    return found


@dataclass(frozen=True)
class Checked:
    """One statement that reads, by its own words."""

    sql: str
    #: The functions it names, each with the schema that stands before it.
    calls: tuple[tuple[str, str], ...]
    #: The same query with every value left out, for the log.
    shape: str
    tokens: tuple[Token, ...] = ()

    @property
    def hash(self) -> str:
        return hashlib.sha256(self.sql.encode()).hexdigest()

    def aliases(self, tables: Iterable[str]) -> dict[str, set[str]]:
        """The short names that a query gives its tables."""
        known = {t.lower(): t for t in tables}
        found: dict[str, set[str]] = {}
        names = [t for t in self.tokens if t.text.lower() != "as"]
        for one, two in zip(names, names[1:]):
            if one.kind in ("word", "quoted") and two.kind in (
                    "word", "quoted") and one.name.lower() in known \
                    and two.text.lower() not in _FOLLOW:
                found.setdefault(two.name.lower(), set()).add(
                    known[one.name.lower()])
        return found

    @property
    def edge(self) -> str:
        """The column of ``SELECT max(a) FROM t``, or of ``min``, where that
        is all that is asked."""
        words = [t.text for t in self.tokens]
        return self.tokens[3].name if len(words) >= 7 and words[1].lower() \
            in ("min", "max") and words[2] == "(" and words[4] == ")" \
            and not {w.lower() for w in words} & _WHOLE \
            and self.tokens[3].kind in ("word", "quoted") else ""

    @property
    def first_rows(self) -> int:
        """How many rows a query asks for that takes the first ones it meets:
        ``SELECT a, lower(b) FROM t LIMIT 10``. 0 for any other."""
        words = [t.text.lower() for t in self.tokens]
        if "limit" not in words or {name for _, name in self.calls} - _ROWWISE:
            return 0
        at = len(words) - 1 - words[::-1].index("limit")
        given = words[at + 1:]
        if set(words[:at]) & _WHOLE or len(given) not in (1, 3) \
                or not given[0].isdigit() or not given[-1].isdigit() \
                or len(given) == 3 and given[1] not in ("offset", ","):
            return 0
        return max(1, sum(int(n) for n in given[::2]))


def _calls(tokens: list[Token]) -> Iterator[tuple[str, str]]:
    solid = [t for t in tokens if t.kind != "space"]
    for n, token in enumerate(solid[:-1]):
        if token.kind in ("word", "quoted") and solid[n + 1].text == "(":
            schema = solid[n - 2].name if n > 1 and solid[
                n - 1].text == "." and solid[n - 2].kind in (
                    "word", "quoted") else ""
            yield schema, token.name


def checked(sql: str, dialect: str,
            values: Callable[[str], str | None] = lambda mark: None,
            ) -> Checked:
    """The statement to run, or ``QueryRefused``.

    ``values`` may give the text that a string stands for: a model that was
    shown ``[EMAIL_1]`` asks about ``'[EMAIL_1]'``.
    """
    tokens = read(sql, dialect)
    while tokens and (tokens[-1].kind == "space" or tokens[-1].text == ";"):
        tokens.pop()
    while tokens and tokens[0].kind == "space":
        tokens.pop(0)
    solid = [t for t in tokens if t.kind != "space"]
    if any(t.text == ";" for t in solid):
        raise QueryRefused("two statements", "only one statement at a time")
    for n, token in enumerate(solid):
        word = token.text.lower()
        if token.kind != "word" or word not in CHANGES | BOTH:
            continue
        after = solid[n + 1].text if n + 1 < len(solid) else ""
        if word in BOTH and after == "(":
            continue
        if word in CHANGES or n == 0:
            raise QueryRefused(
                "changes data", f"{word.upper()} is not allowed: this only "
                f"reads" + (f". If it is the name of a column, write "
                            f"\"{token.text}\"" if n else ""))
    first = next((t for t in solid if t.text != "("), None)
    if first is None or first.kind != "word" \
            or first.text.lower() not in STARTS:
        said = first.text[:30] if first else "that"
        raise QueryRefused("not a query", f"a query begins with SELECT or "
                                          f"WITH, and not with {said}")

    out, shape = [], []
    for before, token in zip([None, *tokens], tokens):
        text = token.text
        if token.kind == "space" and before and before.kind == "space":
            continue                        # a comment between two spaces
        if token.kind == "string" and text.startswith("'"):
            value = values(text[1:-1].replace("''", "'"))
            if value is not None:
                if "\\" in value or "\0" in value:
                    raise _bad("a value cannot be put into the query")
                text = "'" + value.replace("'", "''") + "'"
        out.append(" " if token.kind == "space" else text)
        shape.append("?" if token.kind in ("string", "number") else
                     out[-1])
    return Checked("".join(out), tuple(dict.fromkeys(_calls(tokens))),
                   re.sub(r"\?(?:\s*,\s*\?)+", "?, ...", "".join(shape)),
                   tuple(solid))
