"""AgentGate's framer: MCP messages over stdio, read strictly.

A proxy that reads a message one way while the server behind it reads it
another judges a call that was never made. So a message is parsed here, held to
the shape of JSON-RPC 2.0, and written out again by ``encode``; the bytes that
arrived are never passed on. What two readers could take differently is
refused: a key given twice, a number too large for a double, text that is not
UTF-8, an id that JavaScript would round.

``Framer`` cuts a stream into lines. It holds no more than ``max_bytes`` of a
message, and says when an unfinished one has been waiting too long.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any

from ..errors import Refusal

MAX_BYTES = 4 * 1024 * 1024
MAX_DEPTH = 64
#: The largest whole number that JavaScript holds exactly.
SAFE = 2 ** 53 - 1
METHOD = re.compile(r"[A-Za-z0-9_$][A-Za-z0-9_$./-]{0,127}")


class BadFrame(Refusal):
    """A message that is not passed on, because its meaning is in doubt."""


@dataclass(frozen=True)
class Message:
    """One JSON-RPC message, of a kind that its keys settle."""

    kind: str                       # request, notification, result or error
    body: dict[str, Any]

    @property
    def id(self) -> Any:
        return self.body.get("id")

    @property
    def method(self) -> str:
        return self.body.get("method", "")

    @property
    def params(self) -> dict[str, Any]:
        return self.body.get("params", {})


class Framer:
    """Cuts bytes into lines, within a size and a time."""

    def __init__(self, max_bytes: int = MAX_BYTES, seconds: float = 10.0):
        self.max_bytes, self.seconds = max_bytes, seconds
        self.held = bytearray()
        self.since: float | None = None     # when the unfinished one began
        self.skipping = False

    def feed(self, data: bytes, now: float) -> list[bytes | BadFrame]:
        """The lines that ``data`` completes. One that is too long is given
        as an error as soon as it is, and the rest of it is thrown away."""
        found: list[bytes | BadFrame] = []
        for n, part in enumerate(data.split(b"\n")):
            if n:                           # a line ended before this part
                if not self.skipping and self.held.strip():
                    found.append(bytes(self.held).rstrip(b"\r"))
                self.held.clear()
                self.skipping, self.since = False, None
            if self.skipping or not part:
                continue
            if len(self.held) + len(part) > self.max_bytes:
                found.append(BadFrame(f"a message is over {self.max_bytes} "
                                      f"bytes"))
                self.held.clear()
                self.skipping = True
                continue
            if self.since is None:
                self.since = now
            self.held += part
        return found

    def stale(self, now: float) -> bool:
        """Whether a message was begun and not finished in time."""
        return self.since is not None and now - self.since > self.seconds


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for key, value in pairs:
        if key in found:
            raise BadFrame(f"the key {key[:40]!r} is given twice")
        found[key] = value
    return found


def _constant(name: str) -> Any:
    raise BadFrame(f"{name} is not JSON")


def _number(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise BadFrame("a number is too large")
    return value


def decode(line: bytes) -> Any:
    """The JSON value on a line, if every reader would see the same one."""
    try:
        text = line.decode("utf-8", "strict")
    except UnicodeDecodeError:
        raise BadFrame("it is not UTF-8") from None
    if text.startswith("\ufeff"):
        raise BadFrame("it starts with a byte order mark")
    try:
        value = json.loads(text, object_pairs_hook=_pairs,
                           parse_constant=_constant, parse_float=_number)
    except BadFrame:
        raise
    except RecursionError:
        raise BadFrame(f"it is nested over {MAX_DEPTH} deep") from None
    except ValueError:
        raise BadFrame("it is not JSON") from None
    level: list[Any] = [value]
    for _ in range(MAX_DEPTH):
        level = [inner for outer in level if isinstance(outer, (dict, list))
                 for inner in (outer.values() if isinstance(outer, dict)
                               else outer)]
        if not level:
            return value
    raise BadFrame(f"it is nested over {MAX_DEPTH} deep")


def _check_id(value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise BadFrame("the id is not a string or a whole number")
    if isinstance(value, int) and abs(value) > SAFE:
        raise BadFrame("the id is a number that some readers would round")
    if isinstance(value, str) and len(value) > 256:
        raise BadFrame("the id is over 256 characters")


def parse(line: bytes) -> Message:
    """One message, or BadFrame with what is wrong with it."""
    body = decode(line)
    if isinstance(body, list):
        raise BadFrame("it is a batch, which MCP no longer has")
    if not isinstance(body, dict):
        raise BadFrame("it is not a JSON object")
    if body.get("jsonrpc") != "2.0":
        raise BadFrame("jsonrpc is not \"2.0\"")
    keys = set(body) - {"jsonrpc"}
    if "method" in keys:
        kind = "request" if "id" in keys else "notification"
        allowed = {"id", "method", "params"}
    elif "result" in keys:
        kind, allowed = "result", {"id", "result"}
    elif "error" in keys:
        kind, allowed = "error", {"id", "error"}
    else:
        raise BadFrame("it has no method, result or error")
    extra = sorted(keys - allowed)
    if extra:
        raise BadFrame(f"a {kind} does not have {extra[0][:40]!r}")
    if kind != "notification" and not (kind == "error"
                                       and body.get("id", 0) is None):
        if "id" not in keys:
            raise BadFrame(f"a {kind} needs an id")
        _check_id(body["id"])
    if "method" in keys:
        method = body["method"]
        if not isinstance(method, str) or not METHOD.fullmatch(method):
            raise BadFrame("the method is not a name")
        if "params" in keys and not isinstance(body["params"], dict):
            raise BadFrame("params is not an object")
    if kind == "result" and not isinstance(body["result"], dict):
        raise BadFrame("the result is not an object")
    if kind == "error":
        error = body["error"]
        if not isinstance(error, dict) or not isinstance(
                error.get("message"), str) or not isinstance(
                error.get("code"), int) or isinstance(error["code"], bool):
            raise BadFrame("the error has no code and message")
    return Message(kind, body)


def encode(body: dict[str, Any]) -> bytes:
    """A message as one line, in ASCII, as it was understood here."""
    return json.dumps(body, separators=(",", ":"),
                      allow_nan=False).encode("ascii") + b"\n"
