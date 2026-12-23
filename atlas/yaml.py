"""YAML for configuration files, with nothing to install.

Seven catalogued designs keep their configuration in YAML. This reads and
writes the part of it that such files use: block and flow collections, plain
and quoted scalars, literal and folded blocks, and comments.

It holds one line that a full parser does not. **YAML 1.1 and 1.2 read some
words differently, and this refuses those words.** ``enabled: off`` is false
to PyYAML and the *string* ``"off"`` to a 1.2 parser, and a string is true
wherever a program asks ``if enabled``. The same goes for ``yes`` and ``no``,
``010``, ``1_000``, ``12:30``, ``1e3`` and ``2026-08-10``. Each one raises
:class:`YamlError` with its line and what to write in its place.

Refused by name as well: anchors, aliases, merge keys, tags, several documents
in one file, ``? `` keys, a key given twice, tabs as indentation, and plain or
quoted text that runs over several lines.

    from atlas import yaml
    config = yaml.load(path.read_text(encoding="utf-8"))
    path.write_text(yaml.dump(config), encoding="utf-8")
"""

from __future__ import annotations

import math
import re
from typing import Any, NoReturn

from .errors import AtlasError

__all__ = ["YamlError", "dump", "load"]

MAX_DEPTH = 60

_INT = re.compile(r"[-+]?(0|[1-9][0-9]*)")
_HEX = re.compile(r"0x[0-9a-fA-F]+")
_FLOAT = re.compile(
    r"([-+]?(0|[1-9][0-9]*)\.[0-9]*|\.[0-9]+)([eE][-+][0-9]+)?")
_SPECIAL = {"": None, "~": None, "null": None, "Null": None, "NULL": None,
            "true": True, "True": True, "TRUE": True,
            "false": False, "False": False, "FALSE": False}
_INFINITE = re.compile(r"([-+]?)\.(inf|Inf|INF)")
_NAN = re.compile(r"\.(nan|NaN|NAN)")
#: What the two versions of YAML disagree about, and what to write instead.
_DISPUTED = (
    (re.compile(r"(?i:yes|no|on|off)"),
     "is a boolean in YAML 1.1 and text in 1.2; write true or false, or "
     "quote it"),
    (re.compile(r"[-+]?[0-9][0-9_]*(:[0-5]?[0-9])+(\.[0-9_]*)?"),
     "is a number of seconds or minutes in YAML 1.1 and text in 1.2; quote "
     "it"),
    (re.compile(r"[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}([Tt \t].*)?"),
     "is a date in YAML 1.1 and text in 1.2; quote it"),
    (re.compile(r"[-+]?(0[0-9_]+|0b[01_]+|0o[0-7]+|[-+]0x[0-9a-fA-F_]+"
                r"|0x[0-9a-fA-F_]+)"),
     "is a different number, or no number, in YAML 1.1 and 1.2; write it in "
     "decimal, or quote it"),
    (re.compile(r"[-+]?\.?[0-9][0-9_]*(\.[0-9_]*)?([eE][-+]?[0-9]+)?"),
     "is a number in one version of YAML and text in the other; write it "
     "plainly, as 1000 or 1.0e+3, or quote it"),
    (re.compile(r"[-+]\.(nan|NaN|NAN)|\.[0-9_]+([eE][-+]?[0-9]+)?|=|<<"),
     "has a meaning in only one version of YAML; quote it"),
)
_ESCAPES = {"0": "\0", "a": "\a", "b": "\b", "t": "\t", "\t": "\t",
            "n": "\n", "v": "\v", "f": "\f", "r": "\r", "e": "\x1b",
            " ": " ", '"': '"', "/": "/", "\\": "\\", "N": "\x85",
            "_": "\xa0", "L": "\u2028", "P": "\u2029"}
_FORBIDDEN = re.compile(
    "[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x84\x86-\x9f\ud800-\udfff\ufffe\uffff]")
_REFUSED_STARTS = {
    "&": "an anchor (&)", "*": "an alias (*)", "!": "a tag (!)",
    "%": "a directive (%)", "@": "the reserved character @",
    "`": "the reserved character `"}


class YamlError(AtlasError):
    """The text is not YAML, or is YAML this refuses to guess about."""

    def __init__(self, reason: str, line: int):
        self.reason, self.line = reason, line
        super().__init__(f"line {line}: {reason}")


def load(text: str) -> Any:
    """The value of one YAML document. An empty one is None."""
    return _Reader(text).document()


class _Reader:
    """Reads block structure by line, and flow structure by character."""

    def __init__(self, text: str):
        text = text.removeprefix("\ufeff")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        bad = _FORBIDDEN.search(text)
        if bad:
            raise YamlError(f"the character {bad.group()!r} is not allowed",
                            text.count("\n", 0, bad.start()) + 1)
        for mark in "\x85\u2028\u2029":     # line breaks to 1.1 alone
            if mark in text:
                raise YamlError(f"the character {mark!r} is a line break in "
                                f"YAML 1.1 only; write it escaped",
                                text[:text.index(mark)].count("\n") + 1)
        self.lines = text.split("\n")
        self.at = 0                         # the next line to read
        self.depth = 0

    def fail(self, reason: str, line: int | None = None) -> NoReturn:
        raise YamlError(reason, (self.at if line is None else line) + 1)

    # -- lines ------------------------------------------------------------

    def peek(self) -> tuple[int, str] | None:
        """The next line with content: its indentation and its text."""
        while self.at < len(self.lines):
            line = self.lines[self.at]
            body = line.lstrip(" ")
            if body.lstrip("\t") == "" or body.lstrip("\t")[0] == "#":
                self.at += 1
                continue
            self.check_tabs(body, self.at)
            return len(line) - len(body), body.rstrip(" \t")
        return None

    def check_tabs(self, text: str, line: int) -> None:
        """Tabs may stand in quoted text and comments, and nowhere else."""
        if "\t" in text:
            bare = re.sub(r"\"(\\.|[^\"\\])*\"|'[^']*'", "", text)
            if "\t" in re.split(r"(?:^|[ \t])#", bare, maxsplit=1)[0]:
                self.fail("a tab is used as space; use spaces", line)

    def document(self) -> Any:
        found = self.peek()
        if found and found[1].startswith("%"):
            self.fail("a directive (%) is not supported")
        if found and self.marker(found, "---"):
            if found[1] != "---" and not found[1][3:].lstrip().startswith("#"):
                self.fail("start the document on the line after ---")
            self.at += 1
            found = self.peek()
        if found is None:
            return None
        if self.marker(found, "---"):
            self.fail("a second document starts here; one file holds one")
        if self.marker(found, "..."):
            self.fail("nothing stands before the ...")
        value = self.block(found[0])
        found = self.peek()
        if found and self.marker(found, "..."):
            self.at += 1
            found = self.peek()
        if found:
            self.fail("a second document starts here; one file holds one"
                      if self.marker(found, "---") else
                      "this line does not belong to anything above it; check "
                      "its indentation")
        return value

    @staticmethod
    def marker(found: tuple[int, str], mark: str) -> bool:
        return found[0] == 0 and re.match(
            re.escape(mark) + r"(\s|$)", found[1]) is not None

    # -- block collections ------------------------------------------------

    def block(self, indent: int, parent: int = -1) -> Any:
        """The collection or scalar that starts at the next line.
        ``parent`` is the indentation of the collection it stands in."""
        found = self.peek()
        assert found is not None
        self.depth += 1
        if self.depth > MAX_DEPTH:
            self.fail(f"nested more than {MAX_DEPTH} deep")
        text = found[1]
        if text == "-" or text.startswith(("- ", "-\t")):
            value: Any = self.sequence(indent)
        elif self.key_of(text) is not None:
            value = self.mapping(indent)
        else:
            value = self.value(self.at, indent, parent)
        self.depth -= 1
        return value

    def sequence(self, indent: int) -> list[Any]:
        items: list[Any] = []
        while True:
            found = self.peek()
            if found is None or found[0] < indent or self.ends(found):
                return items
            if found[0] > indent:
                self.fail("this line is indented further than the list it "
                          "is in")
            text = found[1]
            if not (text == "-" or text.startswith(("- ", "-\t"))):
                return items
            rest = text[1:].lstrip(" \t")
            if rest == "" or rest[0] == "#":
                items.append(self.nested(indent))
                continue
            inner = indent + len(text) - len(rest)
            if (rest == "-" or rest.startswith("- ")
                    or self.key_of(rest) is not None):
                # "- a: 1" opens a collection on the dash's own line
                self.lines[self.at] = " " * inner + rest
                items.append(self.block(inner, indent))
            else:
                items.append(self.value(self.at, inner, indent))

    def mapping(self, indent: int) -> dict[Any, Any]:
        pairs: dict[Any, Any] = {}
        while True:
            found = self.peek()
            if found is None or found[0] < indent or self.ends(found):
                return pairs
            if found[0] > indent:
                self.fail("this line is indented further than the mapping it "
                          "is in")
            text = found[1]
            if text == "-" or text.startswith("- "):
                self.fail("a list item stands where a key should")
            split = self.key_of(text)
            if split is None:
                self.fail(f"expected 'key: value', and found {text!r}")
            key, offset = split
            if key in pairs:
                self.fail(f"the key {key!r} is given twice")
            rest = text[offset:].lstrip(" \t")
            if rest == "" or rest[0] == "#":
                pairs[key] = self.nested(indent, inside_mapping=True)
            else:
                if rest == "-" or rest.startswith("- "):
                    self.fail("a list starts on the line after its key")
                pairs[key] = self.value(self.at, indent + len(text)
                                        - len(rest), indent)

    def ends(self, found: tuple[int, str]) -> bool:
        return self.marker(found, "---") or self.marker(found, "...")

    def nested(self, indent: int, inside_mapping: bool = False) -> Any:
        """What stands below a key or a dash that has nothing beside it."""
        self.at += 1
        found = self.peek()
        if found is None or self.ends(found):
            return None
        if found[0] > indent:
            return self.block(found[0], indent)
        if (inside_mapping and found[0] == indent
                and (found[1] == "-" or found[1].startswith("- "))):
            return self.block(indent, indent)   # a list may sit under its key
        return None

    def key_of(self, text: str) -> tuple[Any, int] | None:
        """The key a line starts with, and where its value starts."""
        if text[0] in "\"'":
            scan = _Flow(self, self.at, text, 0)
            try:
                key: Any = scan.quoted()
            except YamlError:
                return None                 # reported when it is read
            rest = text[scan.column:]
            spaces = len(rest) - len(rest.lstrip(" "))
            if re.match(r" *:([ \t]|$)", rest):
                return key, scan.column + spaces + 1
            return None
        if text == "?" or text.startswith("? "):
            self.fail("a key written with '? ' is not supported")
        if text[0] in "[{":
            return None
        found = re.search(r":(?=[ \t]|$)|[ \t]#", text)
        if found is None or found.group() != ":":
            return None
        return self.key(text[:found.start()].rstrip(" \t"),
                        self.at), found.end()

    def key(self, text: str, line: int) -> Any:
        if text[:1] in _REFUSED_STARTS:
            self.fail(f"{_REFUSED_STARTS[text[0]]} is not supported", line)
        if text[:1] in ("|", ">", ",", "]", "}"):
            self.fail(f"a key cannot start with {text[0]!r}; quote it", line)
        key = self.scalar(text, line)
        if not isinstance(key, (str, int)) or isinstance(key, bool):
            self.fail(f"{text!r} cannot be a key; quote it", line)
        return key

    # -- values -----------------------------------------------------------

    def value(self, line: int, column: int, indent: int) -> Any:
        """The scalar or flow collection at a column, to the end of its
        line. ``indent`` is that of the collection it belongs to."""
        text = self.lines[line]
        first = text[column]
        if first in "|>":
            return self.literal(text[column:], indent)
        if first in "[{\"'":
            scan = _Flow(self, line, text, column)
            value = scan.node()
            rest = scan.text[scan.column:]
            if rest.strip(" \t") and not re.match(r"[ \t]+#", rest):
                self.fail(f"unexpected {rest.strip()!r} after the value",
                          scan.line)
            self.at = scan.line + 1
        else:
            plain = re.split(r"[ \t]+#", text[column:], maxsplit=1)[0]
            plain = plain.rstrip(" \t")
            self.check_plain(plain, line)
            if re.search(r":([ \t]|$)", plain):
                self.fail("a second ': ' on one line; quote the value", line)
            value = self.scalar(plain, line)
            self.at = line + 1
        found = self.peek()
        if found and found[0] > indent and not self.ends(found):
            self.fail("this line continues the value above it; quote the "
                      "value on one line, or use > or |")
        return value

    def check_plain(self, text: str, line: int) -> None:
        if "\t" in text:
            self.fail("a tab stands inside unquoted text; quote it", line)
        if text[:1] in _REFUSED_STARTS:
            self.fail(f"{_REFUSED_STARTS[text[0]]} is not supported", line)
        if text[:1] in ("|", ">", ",", "]", "}", "#") or re.match(
                r"[-?:]([ \t]|$)", text):
            self.fail(f"a value cannot start with {text[0]!r}; quote it",
                      line)

    def scalar(self, text: str, line: int) -> Any:
        """What a plain word is, or an error where the versions disagree."""
        if text in _SPECIAL:
            return _SPECIAL[text]
        if _INT.fullmatch(text):
            return int(text)
        if _HEX.fullmatch(text):
            return int(text, 16)
        if _FLOAT.fullmatch(text):
            return float(text)
        endless = _INFINITE.fullmatch(text)
        if endless:
            return -math.inf if endless.group(1) == "-" else math.inf
        if _NAN.fullmatch(text):
            return math.nan
        for pattern, why in _DISPUTED:
            if pattern.fullmatch(text):
                self.fail(f"{text!r} {why}", line)
        return text

    def literal(self, header: str, indent: int) -> str:
        """A ``|`` block, kept line by line, or a ``>`` block, folded."""
        found = re.fullmatch(r"([|>])([-+]?)([1-9]?)([-+]?)([ \t]+#.*|[ \t]*)",
                             header)
        if found is None or found.group(2) and found.group(4):
            self.fail(f"{header!r} is not the start of a text block")
        chomp = found.group(2) or found.group(4)
        self.at += 1
        start = self.at
        least = max(indent + 1, 1)
        width = least - 1 + int(found.group(3)) if found.group(3) else 0
        lines: list[str] = []
        while self.at < len(self.lines):
            line = self.lines[self.at]
            blank = line.strip(" ") == ""
            lead = len(line) - len(line.lstrip(" "))
            if not width and not blank:
                if lead < least:
                    break
                if any(len(x) > lead for x in self.lines[start:self.at]):
                    self.fail("the block's first lines are blank and longer "
                              "than its indentation", start)
                width = lead
            if not blank and lead < width:
                break
            if self.at == len(self.lines) - 1 and line == "":
                break                       # after the last line break
            lines.append(line)
            self.at += 1
        closed = self.at < len(self.lines)
        found_next = self.peek()
        if found_next and found_next[0] > indent and lines and width:
            if not self.ends(found_next):
                self.fail("this line is indented less than the text block "
                          "above it")
        kept = [line[width:] if width else "" for line in lines]
        while kept and kept[-1] == "":
            kept.pop()
        breaks = len(lines) - len(kept) + bool(kept)
        if lines and not closed:
            breaks -= 1                     # the last line has no line break
        ending = {"-": "", "": "\n" if kept and breaks else ""}.get(
            chomp, "\n" * breaks)
        if header[0] == "|":
            return "\n".join(kept) + ending
        return self.folded(kept) + ending

    @staticmethod
    def folded(lines: list[str]) -> str:
        """One line break between two lines of text becomes a space."""
        text, breaks, before = "", 0, None
        for line in lines:
            if line == "":
                breaks += 1
                continue
            indented = line[0] in " \t"
            if before is None:
                text = "\n" * breaks
            elif indented or before:
                text += "\n" * (breaks + 1)
            else:
                text += "\n" * breaks or " "
            text += line
            breaks, before = 0, indented
        return text


class _Flow:
    """Reads ``[...]``, ``{...}`` and quoted text, over several lines."""

    def __init__(self, reader: _Reader, line: int, text: str, column: int):
        self.reader, self.line = reader, line
        self.text, self.column = text, column

    def fail(self, reason: str) -> NoReturn:
        self.reader.fail(reason, self.line)

    def skip(self) -> str:
        """Pass blanks, comments and line ends; the character that follows."""
        while True:
            found = re.compile(r"[ \t]*").match(self.text, self.column)
            assert found is not None
            spaced = found.end() > self.column or self.column == 0
            self.column = found.end()
            if self.column < len(self.text) and not (
                    self.text[self.column] == "#" and spaced):
                return self.text[self.column]
            self.line += 1
            if self.line >= len(self.reader.lines):
                self.line -= 1
                self.fail("a bracket is never closed")
            self.text, self.column = self.reader.lines[self.line], 0
            self.reader.check_tabs(self.text, self.line)
            if re.match(r"(---|\.\.\.)(\s|$)", self.text):
                self.fail("a bracket is never closed")

    def node(self) -> Any:
        self.reader.depth += 1
        if self.reader.depth > MAX_DEPTH:
            self.fail(f"nested more than {MAX_DEPTH} deep")
        first = self.text[self.column]
        value = (self.items() if first == "[" else self.pairs()
                 if first == "{" else self.quoted() if first in "\"'"
                 else self.plain())
        self.reader.depth -= 1
        return value

    def items(self) -> list[Any]:
        self.column += 1
        found: list[Any] = []
        while self.skip() != "]":
            if self.text[self.column] == ",":
                self.fail("a comma with nothing before it")
            found.append(self.node())
            after = self.skip()
            if after == ",":
                self.column += 1
            elif after == ":":
                self.fail("a 'key: value' inside [ ] needs its own { }")
            elif after != "]":
                self.fail(f"expected , or ] and found {after!r}")
        self.column += 1
        return found

    def pairs(self) -> dict[Any, Any]:
        self.column += 1
        found: dict[Any, Any] = {}
        while self.skip() != "}":
            first = self.text[self.column]
            if first in ",[{?":
                self.fail(f"a key cannot start with {first!r}")
            line = self.line
            key = self.node()
            if not isinstance(key, (str, int)) or isinstance(key, bool):
                self.fail(f"{key!r} cannot be a key; quote it")
            if self.skip() != ":" or self.line != line:
                self.fail(f"the key {key!r} has no value")
            self.column += 1
            if self.text[self.column:self.column + 1] not in (
                    "", " ", "\t"):
                self.fail("put a space after the colon")
            if key in found:
                self.fail(f"the key {key!r} is given twice")
            found[key] = None if self.skip() in ",}" else self.node()
            after = self.skip()
            if after == ",":
                self.column += 1
            elif after != "}":
                self.fail(f"expected , or }} and found {after!r}")
        self.column += 1
        return found

    def plain(self) -> Any:
        rest = self.text[self.column:]
        end = re.search(r"[,\[\]{}]|:(?=[ \t,\[\]{}]|$)|[ \t]#", rest)
        text = rest[:end.start() if end else len(rest)]
        if end and end.group() in ("[", "{") or "?" in text:
            self.fail(f"quote a value that holds "
                      f"{'?' if '?' in text else end.group()!r}")
        self.reader.check_plain(text.rstrip(" \t") or ":", self.line)
        self.column += len(text)
        value = self.reader.scalar(text.rstrip(" \t"), self.line)
        if end is None or end.group().strip() == "#":
            line = self.line                # text may not run on below
            after = self.skip()
            if after not in ",]}" or after == ":" and self.line != line:
                self.fail("text inside brackets runs over two lines; quote "
                          "it on one")
        return value

    def quoted(self) -> str:
        quote = self.text[self.column]
        out, n = [], self.column + 1
        while True:
            if n >= len(self.text):
                self.fail(f"the text is not closed by {quote} on its line")
            char = self.text[n]
            n += 1
            if char == quote:
                if quote == "'" and self.text[n:n + 1] == "'":
                    out.append("'")
                    n += 1
                    continue
                self.column = n
                return "".join(out)
            if char == "\\" and quote == '"':
                kind = self.text[n:n + 1]
                n += 1
                size = {"x": 2, "u": 4, "U": 8}.get(kind)
                if size is None:
                    if kind not in _ESCAPES or kind == "":
                        self.fail(f"\\{kind} is not an escape")
                    out.append(_ESCAPES[kind])
                    continue
                digits = self.text[n:n + size]
                if not re.fullmatch(r"[0-9a-fA-F]{%d}" % size, digits):
                    self.fail(f"\\{kind} needs {size} hexadecimal digits")
                code = int(digits, 16)
                if code > 0x10FFFF or 0xD800 <= code < 0xE000:
                    self.fail(f"\\{kind}{digits} is not a character")
                out.append(chr(code))
                n += size
            else:
                out.append(char)


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

def dump(value: Any) -> str:
    """YAML that ``load``, and any other parser, reads back as the value."""
    lines = _lines(value, set())
    return "\n".join(lines) + "\n"


def _lines(value: Any, above: set[int]) -> list[str]:
    if not isinstance(value, (dict, list, tuple)) or not value:
        text = _scalar(value)
        return text if isinstance(text, list) else [text]
    if id(value) in above:
        raise ValueError("a value that holds itself cannot be written")
    above = above | {id(value)}
    out = []
    if isinstance(value, dict):
        for key, inner in value.items():
            if not isinstance(key, (str, int)) or isinstance(key, bool):
                raise TypeError(f"{key!r} cannot be a key")
            name = _word(key) if isinstance(key, str) else str(key)
            found = _lines(inner, above)
            if isinstance(inner, (dict, list, tuple)) and inner:
                out += [f"{name}:", *("  " + line for line in found)]
            else:
                out += [f"{name}: {found[0]}",
                        *("  " + line if line else "" for line in found[1:])]
    else:
        for inner in value:
            first, *more = _lines(inner, above)
            out += [f"- {first}", *("  " + line if line else ""
                                    for line in more)]
    return out


def _scalar(value: Any) -> str | list[str]:
    if value is None or isinstance(value, bool):
        return {None: "null", True: "true", False: "false"}[value]
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return ".nan"
        if math.isinf(value):
            return ".inf" if value > 0 else "-.inf"
        text = repr(value)
        if "e" in text:                     # 1e+16 is text to YAML 1.1
            whole, power = text.split("e")
            text = (whole if "." in whole else whole + ".0") + "e" + (
                power if power[0] in "+-" else "+" + power)
        return text
    if isinstance(value, str):
        return _word(value)
    if value in ([], (), {}):
        return "{}" if isinstance(value, dict) else "[]"
    raise TypeError(f"{type(value).__name__} cannot be written as YAML")


def _word(text: str) -> str:
    """Bare where every reader sees the same text, and quoted elsewhere."""
    if re.fullmatch(r"[A-Za-z_/$][\w ./$()@+-]*", text, re.ASCII) and (
            text == text.strip()):
        try:
            if load(text) == text:
                return text
        except YamlError:
            pass
    return '"' + re.sub(
        "[\x00-\x1f\x7f-\xa0\\\\\"\u2028\u2029\ufeff\ufffe\uffff\ud800-\udfff]",
        _escape, text) + '"'


def _escape(found: re.Match[str]) -> str:
    char = found.group()
    code = ord(char)
    if 0xD800 <= code < 0xE000:
        raise ValueError(f"{char!r} is half a character and cannot be written")
    short = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\t": "\\t",
             "\r": "\\r"}.get(char)
    return short or (f"\\x{code:02x}" if code < 256 else f"\\u{code:04x}")
