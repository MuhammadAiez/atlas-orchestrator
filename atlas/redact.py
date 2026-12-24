"""Takes credentials out of text and JSON before they are written down.

Five catalogued designs ask for this. ``atlas.secrets`` finds a credential in
source code, and this removes one from data on its way to a log, a report or
another program:

    from atlas.redact import Redactor
    redactor = Redactor(known=[os.environ["DB_PASSWORD"]])
    redactor.text("Authorization: Bearer abc123abc123")
    redactor.value({"apiKey": "x", "path": "/tmp"})   # {'apiKey': '[redacted]', ...}

Four things count as a credential:

* text in a form that providers issue: the prefixes ``atlas.secrets`` knows, a
  JWT, a PEM private key, a password inside a URL, a bearer or basic header;
* the value of a field whose name says so, such as ``password`` or
  ``accessToken``, whatever the value is;
* the same written inside text, as in ``token=abc`` or ``"secret": "abc"``;
* any value given as ``known``, also when it is base64, hexadecimal, or
  escaped for a URL or for JSON.

A credential in none of these forms is not found: a password in a sentence, or
one cut into two fields. Where there is doubt this removes too much.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.parse
from typing import Any, Iterable

from .secrets import _PREFIX_PATTERNS, _looks_like_a_secret

__all__ = ["MARK", "Redactor", "is_secret_name"]

MARK = "[redacted]"
#: Shorter known values would be found inside ordinary words.
SHORTEST = 6

_NAMES = (
    "password|passwd|pwd|passphrase|passcode|secret|token|api_?key|access_?key"
    "|private_?key|secret_?key|signing_?key|encryption_?key|credentials?"
    "|authorization|bearer|cookie|connection_?string|session_?id|otp|pin")
_SECRET_NAME = re.compile(rf"(?:^|_)(?:{_NAMES})(?:$|_)", re.I)
#: Names that hold the name of a secret, a count or a kind, and not a value.
_ABOUT = re.compile(r"_(?:env|name|type|count|limit|length|id_token_type)$",
                    re.I)

_FORMS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
               r"(?:.*?-----END [A-Z0-9 ]*PRIVATE KEY-----|.*)", re.S),
    re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
               r"(?:\.[A-Za-z0-9_-]*)?"),
    re.compile(r"(?<=://)[^/\s:@]*:[^/\s@]+(?=@)"),
    re.compile(r"(?<=\bbearer )\s*[A-Za-z0-9._~+/=-]{6,}", re.I),
    re.compile(r"(?<=\bbasic )\s*[A-Za-z0-9+/=]{8,}", re.I),
)
#: A header whose whole value is the credential, whatever its scheme.
_HEADER = re.compile(r"\b((?:proxy-)?authorization|(?:set-)?cookie)"
                     r"(\\*[\"']?\s*[:=]\s*\\*[\"']?)([^\"'\\\r\n]+)", re.I)
#: ``name = value`` in text: a query string, an ini line, JSON inside JSON.
#: The match starts at the telling part of a name, and not at every letter
#: before it, so that a long run of letters takes no longer than its length.
_ASSIGNED = re.compile(
    r"(?P<name>(?:" + _NAMES.replace("_?", "[_-]?")
    + r")[A-Za-z0-9_-]{0,64})(?P<gap>\\*[\"']?\s*[:=]\s*)"
    r"(?P<value>\\+\"[^\"]*\"|\"(?:[^\"\\]|\\.)*\"|'[^']*'"
    r"|[^\s\"',;&}\])]+)", re.I | re.S)
_BEFORE = re.compile(r"[A-Za-z0-9_-]{0,64}\Z")


def _snake(name: str) -> str:
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return re.sub(r"[^A-Za-z0-9]+", "_", name)


def is_secret_name(name: str) -> bool:
    """Whether a field with this name holds a credential."""
    snake = _snake(name)
    return bool(_SECRET_NAME.search(snake)) and not _ABOUT.search(snake)


class Redactor:
    """Removes credentials. The same input always gives the same output."""

    def __init__(self, known: Iterable[str] = ()):
        forms: set[str] = set()
        for value in known:
            if len(value) >= SHORTEST:
                forms |= _written(value)
        self._known = (re.compile("|".join(
            re.escape(f) for f in sorted(forms, key=lambda f: (-len(f), f))))
            if forms else None)

    def text(self, text: str) -> str:
        """The text, with each credential in it replaced by ``MARK``."""
        if self._known is not None:
            text = self._known.sub(MARK, text)
        for form in _FORMS:
            text = form.sub(MARK, text)
        for _, minimum, pattern in _PREFIX_PATTERNS:
            text = pattern.sub(lambda m, least=minimum: MARK if len(
                m.group()) >= least else m.group(), text)
        text = _HEADER.sub(lambda m: f"{m[1]}{m[2]}{MARK}", text)
        return _ASSIGNED.sub(self._assigned, text)

    @staticmethod
    def _assigned(found: re.Match[str]) -> str:
        value, start = found["value"], found.start()
        before = _BEFORE.search(found.string, max(0, start - 64), start)
        name = (before.group() if before else "") + found["name"]
        if not is_secret_name(name) or value.strip("\\\"'") in (
                "", MARK, "null", "true", "false") or value.startswith(
                MARK[:-1]):
            return found.group()
        quote = re.match(r"\\*[\"']", value)
        around = quote.group() if quote else ""
        return f"{found['name']}{found['gap']}{around}{MARK}{around}"

    def value(self, value: Any, secret: bool = False) -> Any:
        """A copy of a JSON value. Field names are searched as well."""
        if isinstance(value, dict):
            return {self.text(str(key)): self.value(
                inner, secret or is_secret_name(str(key)) or (
                    str(key).lower() in ("key", "auth")
                    and isinstance(inner, str)
                    and _looks_like_a_secret(inner)))
                for key, inner in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.value(inner, secret) for inner in value]
        if value is None or isinstance(value, bool):
            return value
        if secret:
            return MARK if value != "" else value
        return self.text(value) if isinstance(value, str) else value


def _written(value: str) -> set[str]:
    """The ways one value is likely to be written."""
    raw = value.encode("utf-8", "surrogatepass")
    forms = {value, raw.hex(), raw.hex().upper(), json.dumps(value)[1:-1],
             json.dumps(value, ensure_ascii=False)[1:-1]}
    for safe in ("", "/", "/:?#[]@!$&'()*+,;="):    # all of these are usual
        for quoted in (urllib.parse.quote(raw, safe=safe),
                       urllib.parse.quote_plus(raw, safe=safe)):
            forms |= {quoted, re.sub("%..", lambda m: m.group().lower(),
                                     quoted)}
    # In base64 a value shows differently at each of three offsets. What is
    # common to all is the middle, whatever stands before and after it.
    for encode in (base64.b64encode, base64.urlsafe_b64encode):
        for pad in range(3):
            text = encode(b"\0" * pad + raw).decode()
            start = (0, 2, 3)[pad]
            whole = len(b"\0" * pad + raw) * 8 // 6
            if whole - start >= SHORTEST + 2:
                forms.add(text[start:whole])
    return {f for f in forms if len(f) >= SHORTEST}
