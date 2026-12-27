"""What a home's sensors say, read from Home Assistant.

Its own database, the file that its History page saves, or a connection that
stays open: ``Live`` speaks WebSocket with nothing but the standard library.
Only sensors that somebody chose are listened to, and nothing is changed in
Home Assistant but by the notifications that it is asked to send.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import json
import os
import secrets
import socket
import sqlite3
import ssl
import struct
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, NamedTuple
from urllib.parse import urlsplit

from ..errors import AtlasError
from .wellcheck_rhythm import Sign

#: Sensors that only change because somebody is there.
KINDS = {"motion", "moving", "occupancy", "presence", "vibration", "door",
         "garage_door", "opening", "window"}
#: Those that say when the movement ended, as well as when it began.
UNTIL = {"motion", "moving", "vibration"}
BLIND = {"unavailable", "unknown", ""}
LARGEST = 64 << 20
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class NoHome(AtlasError):
    """Home Assistant cannot be reached, or does not let this in."""


class State(NamedTuple):
    at: float
    entity: str
    state: str


class Sensor(NamedTuple):
    entity: str
    name: str
    kind: str


def signs(states: Iterable[State], kinds: Mapping[str, str],
          doors: Iterable[str]) -> Iterator[Sign]:
    """The signs of life in what the sensors said.

    A sensor that comes back after it was lost says what it sees, and not
    that anything happened."""
    last: dict[str, str] = {}
    out = set(doors)
    for state in states:
        kind = kinds.get(state.entity)
        if kind is None:
            continue
        before = last.get(state.entity)
        last[state.entity] = state.state
        if before is None or before in BLIND or state.state in BLIND \
                or before == state.state:
            continue
        if state.entity in out:
            yield Sign(state.at, state.entity, True)
        elif state.state == "on" or kind in UNTIL or "door" in kind \
                or kind in ("opening", "window"):
            yield Sign(state.at, state.entity)


def _when(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def from_csv(path: Path) -> tuple[list[State], dict[str, Sensor]]:
    """The file that Home Assistant's History page saves."""
    found = []
    with open(path, newline="", encoding="utf-8-sig") as handle:
        rows = csv.DictReader(handle)
        if not {"entity_id", "state", "last_changed"} <= set(
                rows.fieldnames or ()):
            raise AtlasError(f"{path.name} is not a file from Home "
                             f"Assistant's History page: it has no columns "
                             f"entity_id, state and last_changed")
        for number, row in enumerate(rows, 2):
            try:
                found.append(State(_when(row["last_changed"]),
                                   row["entity_id"], row["state"]))
            except ValueError:
                raise AtlasError(f"{path.name}, line {number}: "
                                 f"{row['last_changed']!r} is not a time"
                                 ) from None
    # the file does not say what kind a sensor is, so its name has to
    names = {s.entity for s in found}
    return sorted(found), {n: s for n in sorted(names)
                           if (s := _guessed(n)) is not None}


def _guessed(entity: str) -> Sensor | None:
    if not entity.startswith("binary_sensor."):
        return None
    words = entity.partition(".")[2].lower().split("_")
    for kind, known in (("motion", {"motion", "pir", "movement"}),
                        ("occupancy", {"occupancy", "presence", "radar"}),
                        ("door", {"door", "contact", "opening", "window"}),
                        ("vibration", {"vibration"})):
        if known & set(words):
            return Sensor(entity, entity, kind)
    return None


def from_database(path: Path) -> tuple[list[State], dict[str, Sensor]]:
    """Home Assistant's own ``home-assistant_v2.db``, opened for reading."""
    if not path.is_file():
        raise AtlasError(f"there is no file {path}")
    base = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        kinds: dict[str, Sensor] = {}
        for entity, text in base.execute(
                "SELECT m.entity_id, a.shared_attrs FROM states_meta m JOIN "
                "states s ON s.metadata_id = m.metadata_id JOIN "
                "state_attributes a ON a.attributes_id = s.attributes_id "
                "WHERE m.entity_id LIKE 'binary_sensor.%' "
                "GROUP BY m.entity_id, a.shared_attrs"):
            more = json.loads(text or "{}")
            if more.get("device_class") in KINDS:
                kinds[entity] = Sensor(entity, str(
                    more.get("friendly_name") or entity),
                    more["device_class"])
        found = [State(*row) for row in base.execute(
            "SELECT coalesce(s.last_changed_ts, s.last_updated_ts) AS at, "
            "m.entity_id, coalesce(s.state, '') FROM states s JOIN "
            "states_meta m ON m.metadata_id = s.metadata_id "
            "WHERE m.entity_id LIKE 'binary_sensor.%' ORDER BY at")
            if row[0] is not None and row[1] in kinds]
    except sqlite3.DatabaseError as error:
        raise AtlasError(f"{path.name} cannot be read as Home Assistant's "
                         f"database: {error}") from None
    finally:
        base.close()
    return found, dict(sorted(kinds.items()))


class Live:
    """A connection to Home Assistant that stays open."""

    def __init__(self, url: str, token: str, timeout: float = 20.0):
        self.url, self._token = url.rstrip("/"), token
        self.parts = urlsplit(self.url)
        if self.parts.scheme not in ("http", "https") \
                or not self.parts.hostname:
            raise AtlasError(f"{url!r} is not an address such as "
                             f"http://homeassistant.local:8123")
        self.timeout = timeout
        self.number = 0
        self.kept: list[dict[str, Any]] = []
        self.rest = self.whole = b""
        self.heard = time.monotonic()
        self.line: socket.socket | None = None
        try:
            self._connect()
            self._hello()
        except (OSError, ValueError) as error:
            self.close()
            raise NoHome(f"Home Assistant at {self.url} does not answer: "
                         f"{error}") from None
        except NoHome:
            self.close()
            raise

    def __repr__(self) -> str:
        return f"Live({self.url!r})"

    # -- the line ---------------------------------------------------------

    def _connect(self) -> None:
        host = self.parts.hostname or ""
        safe = self.parts.scheme == "https"
        port = self.parts.port or (443 if safe else 80)
        line = self.line = socket.create_connection((host, port),
                                                    self.timeout)
        if safe:
            line = self.line = ssl.create_default_context().wrap_socket(
                line, server_hostname=host)
        key = base64.b64encode(secrets.token_bytes(16)).decode()
        where = f"[{host}]" if ":" in host else host
        line.sendall((
            f"GET {self.parts.path}/api/websocket HTTP/1.1\r\n"
            f"Host: {where}:{port}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n").encode("ascii"))
        head = b""
        while b"\r\n\r\n" not in head:
            more = line.recv(4096)
            if not more or len(head) > 65536:
                raise OSError("it closed the line")
            head += more
        said, _, self.rest = head.partition(b"\r\n\r\n")
        first, *rows = said.decode("latin-1").split("\r\n")
        fields = {k.strip().lower(): v.strip() for k, _, v in (
            r.partition(":") for r in rows)}
        wanted = base64.b64encode(hashlib.sha1(
            (key + GUID).encode()).digest()).decode()
        if first.split(" ")[1:2] != ["101"] \
                or fields.get("sec-websocket-accept") != wanted:
            raise OSError(f"it answered {first!r}, and Home Assistant would "
                          f"not")

    def _open(self) -> socket.socket:
        if self.line is None:
            raise OSError("the line is closed")
        return self.line

    def _need(self, size: int) -> None:
        """Wait until so many bytes are here, without taking them, so that a
        wait that runs out loses nothing."""
        while len(self.rest) < size:
            more = self._open().recv(65536)
            if not more:
                raise OSError("it closed the line")
            self.rest += more

    def _send(self, data: bytes, kind: int = 1) -> None:
        size, mask = len(data), secrets.token_bytes(4)
        head = bytes([0x80 | kind])
        if size < 126:
            head += bytes([0x80 | size])
        elif size < 65536:
            head += b"\xfe" + struct.pack(">H", size)
        else:
            head += b"\xff" + struct.pack(">Q", size)
        pad = (mask * (size // 4 + 1))[:size]
        hidden = (int.from_bytes(data, "big")
                  ^ int.from_bytes(pad, "big")).to_bytes(size, "big")
        self._open().sendall(head + mask + hidden)

    def _frame(self) -> tuple[int, bytes]:
        self._need(2)
        size, start = self.rest[1] & 0x7f, 2
        if size >= 126:
            start = 4 if size == 126 else 10
            self._need(start)
            size = int.from_bytes(self.rest[2:start], "big")
        if size + len(self.whole) > LARGEST or self.rest[1] & 0x80:
            raise OSError("it sent what a server may not")
        self._need(start + size)
        first, data = self.rest[0], self.rest[start:start + size]
        self.rest = self.rest[start + size:]
        self.heard = time.monotonic()
        return first, data

    def _message(self) -> dict[str, Any]:
        """The next whole message. Pings are answered on the way."""
        while True:
            first, data = self._frame()
            kind = first & 0x0f
            if kind == 9:
                self._send(data, 10)
            elif kind == 8:
                raise OSError("it ended the connection")
            elif kind in (0, 1):
                self.whole += data
                if first & 0x80:
                    data, self.whole = self.whole, b""
                    found = json.loads(data)
                    if not isinstance(found, dict):
                        raise ValueError("it sent something else than an "
                                         "object")
                    return found

    # -- what is said -----------------------------------------------------

    def _hello(self) -> None:
        self._message()                         # auth_required
        self._send(json.dumps({"type": "auth",
                               "access_token": self._token}).encode())
        if self._message().get("type") != "auth_ok":
            raise NoHome(f"Home Assistant at {self.url} does not accept the "
                         f"token")

    def ask(self, kind: str, **more: Any) -> Any:
        self.number += 1
        number = self.number
        try:
            self._open().settimeout(self.timeout)
            self._send(json.dumps({"id": number, "type": kind,
                                   **more}).encode())
            while True:
                found = self._message()
                if found.get("id") == number and found["type"] == "result":
                    break
                self.kept.append(found)
        except (OSError, ValueError) as error:
            raise NoHome(f"Home Assistant stopped answering: {error}"
                         ) from None
        if not found.get("success"):
            why = found.get("error") or {}
            raise AtlasError(f"Home Assistant refused {kind}: "
                             f"{why.get('message') or why}")
        return found.get("result")

    def sensors(self) -> dict[str, Sensor]:
        """Every sensor that could show that somebody is there."""
        found = {}
        for state in self.ask("get_states"):
            more = state.get("attributes") or {}
            if state["entity_id"].startswith("binary_sensor.") \
                    and more.get("device_class") in KINDS:
                found[state["entity_id"]] = Sensor(
                    state["entity_id"], str(more.get("friendly_name")
                                            or state["entity_id"]),
                    more["device_class"])
        return dict(sorted(found.items()))

    def now(self, entities: Iterable[str]) -> list[State]:
        wanted = set(entities)
        return [State(_when(s["last_changed"]), s["entity_id"], s["state"])
                for s in self.ask("get_states") if s["entity_id"] in wanted]

    def history(self, entities: Iterable[str], since: float) -> list[State]:
        """What it still remembers. It forgets after ten days, unless it was
        told otherwise."""
        wanted = list(entities)
        if not wanted:
            return []
        rows = self.ask(
            "history/history_during_period", entity_ids=wanted,
            start_time=datetime.fromtimestamp(
                since, timezone.utc).isoformat(),
            minimal_response=True, no_attributes=True,
            significant_changes_only=False)
        return sorted(State(float(r.get("lc") or r["lu"]), entity, r["s"])
                      for entity, found in rows.items() for r in found)

    def alive(self) -> None:
        """Ask whether anybody is still there."""
        self.number += 1
        try:
            self._open().settimeout(self.timeout)
            self._send(json.dumps({"id": self.number,
                                   "type": "ping"}).encode())
            while (found := self._message()).get("type") != "pong":
                self.kept.append(found)
        except (OSError, ValueError) as error:
            raise NoHome(f"Home Assistant stopped answering: {error}"
                         ) from None

    def listen(self) -> None:
        for event in ("state_changed", "mobile_app_notification_action"):
            self.ask("subscribe_events", event_type=event)

    def events(self, wait: float) -> Iterator[tuple[str, dict[str, Any]]]:
        """What happened, for as long as ``wait`` seconds."""
        until = time.monotonic() + wait
        while True:
            if self.kept:
                found = self.kept.pop(0)
            else:
                left = until - time.monotonic()
                if left <= 0:
                    return
                try:
                    self._open().settimeout(left)
                    found = self._message()
                except TimeoutError:
                    return
                except (OSError, ValueError) as error:
                    raise NoHome(f"Home Assistant stopped answering: "
                                 f"{error}") from None
            if found.get("type") == "event":
                event = found["event"]
                yield event["event_type"], event["data"]

    def call(self, service: str, data: Mapping[str, Any]) -> None:
        """Have it do something, such as send a notification."""
        domain, _, name = service.partition(".")
        self.ask("call_service", domain=domain, service=name,
                 service_data=dict(data))

    def close(self) -> None:
        if self.line is None:
            return
        try:
            self._send(b"", 8)
        except OSError:
            pass
        self.line.close()
        self.line = None


def state_of(data: Mapping[str, Any]) -> State | None:
    """The new state in an event, if there is one."""
    new = data.get("new_state")
    if not new:
        return None
    return State(_when(new["last_changed"]), new["entity_id"], new["state"])


def post(url: str, title: str, text: str, timeout: float = 20.0) -> None:
    """Send words to an address of the family's own, such as one at ntfy."""
    parts = urlsplit(url)
    if parts.scheme != "https" and parts.hostname not in (
            "127.0.0.1", "localhost", "::1"):
        raise AtlasError(f"{parts.hostname} would get it unencrypted: use "
                         f"https")
    body = f"{title}\n{text}".encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(
                url, body, {"Content-Type": "text/plain; charset=utf-8"}),
                timeout=timeout) as answer:
            answer.read(4096)
    except (OSError, urllib.error.URLError) as error:
        raise NoHome(f"{parts.hostname} did not take the message: {error}"
                     ) from None


def token_from(folder: Path) -> str:
    """The token, from the environment or a file that only its owner reads."""
    found = os.environ.get("WELLCHECK_TOKEN", "").strip()
    path = folder / "token"
    if not found and path.exists():
        if os.name == "posix" and path.stat().st_mode & 0o077:
            raise AtlasError(f"others can read {path}: chmod 600 it")
        found = path.read_text(encoding="utf-8").strip()
    if not found:
        raise AtlasError(
            f"a token of Home Assistant's is needed. Make one there under "
            f"your name, Security, Long-lived access tokens, and put it into "
            f"{path} or WELLCHECK_TOKEN")
    return found
