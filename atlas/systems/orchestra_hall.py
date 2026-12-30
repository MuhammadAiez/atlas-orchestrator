"""The hall: a small server on the laptop where the phones come together.

A phone opens an address, which it reads from a QR code, and is in. Nothing is
installed on it. It asks for a piece of work, does it in its browser, brings it
back and asks again.

Who is let in has a secret from the code, and gets a key of its own for all that
follows. It is plain HTTP in the home network: a phone does not believe a
certificate that a laptop made for itself, and to teach people to click such a
warning away would be worse. So this is for the Wi-Fi at home, and not for one
in a café.

What a phone brings back is a stranger's bytes until it is checked.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import socket
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from ..errors import AtlasError, Refusal
from .orchestra_page import PAGE, SCRIPT, STYLE
from .orchestra_share import SILENT, Learned, Piece, Player, Way

#: Nothing larger comes in or goes out in one piece.
LARGEST = 80 << 20
#: How long a phone waits for work before it asks again.
WAIT = 10.0
MOST_PHONES = 64
_NAME = re.compile(r"[^\w .'-]+")


@dataclass
class Job:
    """A pile of pieces, and what became of them."""

    kind: str
    pieces: list[Piece]
    fetch: Callable[[Piece], bytes]         # what a phone is given
    check: Callable[[Piece, bytes, dict[str, Any]], str]  # what is wrong
    #: Keeps it. It is told by whom it is, and may ask for more pieces.
    keep: Callable[[Piece, bytes, str], list[Piece] | None]
    about: dict[str, Any] = field(default_factory=dict)
    program: str = ""
    need: str = ""                          # the role that it takes
    waiting: list[Piece] = field(default_factory=list)
    running: list[Piece] = field(default_factory=list)
    done: int = 0
    lost: dict[str, str] = field(default_factory=dict)
    banned: set[str] = field(default_factory=set)   # who was wrong
    good: set[str] = field(default_factory=set)     # who has done a piece
    fails: dict[str, int] = field(default_factory=dict)     # in a row
    log: list[tuple[str, str, float, float]] = field(default_factory=list)
    over: threading.Event = field(default_factory=threading.Event)
    TRIES = 3

    def __post_init__(self) -> None:
        self.waiting = list(self.pieces)
        if not self.pieces:
            self.over.set()

    def end(self) -> None:
        if self.done + len(self.lost) >= len(self.pieces):
            self.over.set()


class Hall:
    def __init__(self, way: Way | None = None, host: str = "127.0.0.1",
                 port: int = 0, secret: str = "", owner: str = "",
                 now: Callable[[], float] = time.monotonic):
        self.way: Way = way or Learned()
        self.secret = secret or secrets.token_hex(8)
        #: With this one a phone may give orders, and not only take them.
        self.owner = owner or secrets.token_hex(12)
        self.now = now
        self.players: dict[str, Player] = {}
        self._keys: dict[str, str] = {}             # key to phone
        self.owners: set[str] = set()
        self.job: Job | None = None
        self.said: dict[str, list[str]] = {}        # words to be spoken
        #: By name, what is known from earlier evenings, and what to add.
        self.paces: dict[str, dict[str, float]] = {}
        self.wrote: Callable[[str, str, float, float], None] | None = None
        self.hear: Callable[[str, str], str] | None = None
        self.notes: list[str] = []
        self.lock = threading.Condition()
        #: How often a phone that waits looks whether a piece has become late.
        self.tick = 1.0
        self.closed = False
        self.httpd = _Server((host, port), _Handler)
        self.httpd.owner = self
        self.port = self.httpd.server_address[1]
        self.host = host
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": .05},
            daemon=True)
        self.thread.start()

    # -- where it is ------------------------------------------------------

    def address(self, owner: bool = False) -> str:
        """What stands in the code. The secret comes after the ``#``, which a
        browser sends to nobody."""
        host = home_address() if self.host in ("", "0.0.0.0") else self.host
        return f"http://{host}:{self.port}/#" + (
            self.owner if owner else self.secret)

    def known_as(self, host: str) -> bool:
        """Whether a request was meant for this server. A page elsewhere can
        point its own name here, and is turned away by it."""
        name, _, port = host.rpartition(":")
        return port == str(self.port) and (
            name in ("127.0.0.1", "localhost") or name == home_address()
            or name == self.host)

    # -- phones -----------------------------------------------------------

    def join(self, given: dict[str, Any]) -> dict[str, Any]:
        secret = str(given.get("secret", ""))
        owner = hmac.compare_digest(secret.encode(), self.owner.encode())
        if not owner and not hmac.compare_digest(secret.encode(),
                                                 self.secret.encode()):
            raise Refusal("this code is not of today. Scan the new one")
        name = _NAME.sub("", str(given.get("name", ""))).strip()[:24]
        with self.lock:
            self._sweep()
            if len(self.players) >= MOST_PHONES:
                raise Refusal(f"{MOST_PHONES} phones are here already")
            taken = {p.name.lower() for p in self.players.values()}
            base, n = name or f"Phone {len(self.players) + 1}", 2
            name = base
            while name.lower() in taken:
                name, n = f"{base} {n}", n + 1
            ident, key = secrets.token_hex(4), secrets.token_hex(16)
            player = Player(ident, name, seen=self.now())
            for kind, value in dict(given.get("pace") or {}).items():
                if isinstance(value, (int, float)) and 0 < value < 1e4 \
                        and len(player.trial) < 8:
                    player.trial[str(kind)[:20]] = float(value)
            can = given.get("can")
            if isinstance(can, list):
                player.can = frozenset(str(c)[:20] for c in can[:12])
            if known := self.paces.get(name):
                player.pace.update(known)
            self.players[ident] = player
            self._keys[key] = ident
            self.said[ident] = []
            if owner:
                self.owners.add(ident)
            self.notes.append(f"{name} is here")
            self.lock.notify_all()
        return {"key": key, "name": name, "owner": owner}

    def who(self, key: str) -> Player:
        with self.lock:
            ident = next((i for k, i in self._keys.items()
                          if hmac.compare_digest(k.encode(), key.encode())),
                         "")
            player = self.players.get(ident)
            if player is None:
                raise Refusal("this phone is not known. Open the page again")
            player.seen = self.now()
            return player

    def state(self, player: Player, given: dict[str, Any]) -> None:
        battery = given.get("battery")
        with self.lock:
            player.charger = bool(given.get("charger", True))
            player.battery = float(battery) if isinstance(
                battery, (int, float)) and 0 <= battery <= 1 else None
            self.lock.notify_all()

    def leave(self, ident: str, why: str = "left") -> None:
        with self.lock:
            player = self.players.pop(ident, None)
            if player is None:
                return
            self._keys = {k: i for k, i in self._keys.items() if i != ident}
            self.owners.discard(ident)
            self.said.pop(ident, None)
            self.notes.append(f"{player.name} {why}")
            if self.job:
                for piece in list(self.job.running):
                    if piece.held.pop(ident, None) is not None \
                            and not piece.held:
                        self.job.running.remove(piece)
                        self.job.waiting.append(piece)
            self.lock.notify_all()

    def _sweep(self) -> None:
        for player in list(self.players.values()):
            if self.now() - player.seen > SILENT + WAIT:
                self.leave(player.ident, "is silent")

    # -- work -------------------------------------------------------------

    def start(self, job: Job) -> None:
        with self.lock:
            if self.job is not None and not self.job.over.is_set():
                raise Refusal("the phones are busy. Say stop first")
            self.job = job
            self.lock.notify_all()

    def stop_work(self) -> bool:
        with self.lock:
            busy = self.job is not None and not self.job.over.is_set()
            if self.job and busy:
                self.job.waiting.clear()
                self.job.running.clear()
                self.job.over.set()
            self.lock.notify_all()
            return busy

    def ask(self, player: Player, wait: float = WAIT) -> dict[str, Any]:
        """What a phone is to do now. It waits a while if there is nothing."""
        end = self.now() + wait
        with self.lock:
            while not self.closed and player.ident in self.players:
                if self.said[player.ident]:
                    return {"say": self.said[player.ident].pop(0)}
                self._sweep()
                if piece := self._next(player):
                    job = self.job
                    assert job is not None
                    return {"piece": piece.ident, "kind": job.kind,
                            "about": job.about}
                left = end - self.now()
                if left <= 0:
                    break
                # wake now and then: a piece may have become late meanwhile
                self.lock.wait(min(left, self.tick))
        return {}

    def _next(self, player: Player) -> Piece | None:
        job = self.job
        if job is None or job.over.is_set():
            return None
        able = [p for p in self.players.values()
                if p.ident not in job.banned and p.may(job.need)]
        self._settle(job, able)
        if player not in able or job.over.is_set():
            return None
        piece = self.way.pick(player, job.waiting, job.running, able,
                              self.now())
        if piece is None:
            return None
        if piece in job.waiting:
            job.waiting.remove(piece)
            job.running.append(piece)
        piece.held[player.ident] = now = self.now()
        player.last = piece.ident, job.kind, piece.size, now
        return piece

    def _settle(self, job: Job, able: list[Player]) -> None:
        """Let go of what nobody here may do any more, or it would wait for
        ever. Where no phone is, it waits for one."""
        for piece in list(job.waiting):
            left = [p for p in able if p.ident not in piece.refused]
            if piece.extra and not any(not p.rests() for p in left):
                job.waiting.remove(piece)
                job.pieces.remove(piece)
            elif able and not left:
                job.waiting.remove(piece)
                job.lost[piece.ident] = "no phone here could do it"
        job.end()

    def _piece(self, player: Player, ident: str) -> tuple[Job, Piece]:
        job = self.job
        piece = next((p for p in job.running if p.ident == ident
                      and player.ident in p.held), None) if job else None
        if job is None or piece is None:
            raise Refusal("somebody else has done this piece")
        return job, piece

    def fetch(self, player: Player, ident: str) -> bytes:
        with self.lock:
            job, piece = self._piece(player, ident)
        try:
            return job.fetch(piece)
        except OSError as exc:              # it was moved or deleted meanwhile
            with self.lock:
                if piece in job.running:
                    job.running.remove(piece)
                    job.lost[piece.ident] = f"it cannot be read: {exc.strerror}"
                    job.end()
            raise Refusal("this piece is gone") from None

    def bring(self, player: Player, ident: str, data: bytes,
              given: dict[str, Any]) -> None:
        """Take a piece back. It counts only if it is right."""
        with self.lock:
            try:
                job, piece = self._piece(player, ident)
            except Refusal:                 # another was sooner: learn from it
                last, kind, size, since = player.last
                if last == ident and "error" not in given:
                    player.learn(kind, size, self.now() - since)
                    player.last = "", "", 0.0, 0.0
                raise
            took = self.now() - piece.held[player.ident]
        fault = str(given["error"])[:200] if "error" in given \
            else job.check(piece, data, given)
        with self.lock:
            # while it was checked, another phone may have brought it, too
            job, piece = self._piece(player, ident)
            if not fault:
                job.running.remove(piece)
                job.good.add(player.ident)
                job.fails.pop(player.ident, None)
                player.done += 1
                player.learn(job.kind, piece.size, took)
                job.log.append((player.name, job.kind, piece.size, took))
            else:
                self._back(job, piece, player, fault)
        if not fault and self.wrote:
            self.wrote(player.name, job.kind, piece.size, took)
        more: list[Piece] = []
        full = ""
        try:
            more = [] if fault else job.keep(piece, data, player.ident) or []
        except OSError as exc:              # the disk is full, or closed to us
            full = f"it cannot be written: {exc.strerror}"
        with self.lock:
            if full:
                job.lost[piece.ident] = full
            job.done += not fault and not full
            job.pieces += more
            job.waiting += more
            job.end()
            self.lock.notify_all()

    def _back(self, job: Job, piece: Piece, player: Player,
              fault: str) -> None:
        player.failed += 1
        piece.tries += 1
        piece.held.pop(player.ident, None)
        piece.refused.add(player.ident)
        job.fails[player.ident] = job.fails.get(player.ident, 0) + 1
        # It may be the phone and not the piece, if others can do it.
        if job.fails[player.ident] >= Job.TRIES and any(
                i in self.players for i in job.good - job.banned
                - {player.ident}):
            job.banned.add(player.ident)
        others = {p.ident for p in self.players.values()
                  if p.may(job.need)} - piece.refused - job.banned
        if not piece.held:
            job.running.remove(piece)
            if piece.tries >= Job.TRIES or not others:
                job.lost[piece.ident] = fault
            else:
                job.waiting.append(piece)

    # -- words ------------------------------------------------------------

    def say(self, text: str, to: str = "") -> list[str]:
        """Have phones speak. Without a name, all of them do."""
        text = " ".join(text.split())[:300]
        with self.lock:
            heard = [p for p in self.players.values()
                     if not to or p.name.lower() == to.lower()]
            if to and not heard:
                raise Refusal(f"there is no phone called {to}")
            for player in heard:
                self.said[player.ident].append(text)
            self.lock.notify_all()
            return [p.name for p in heard]

    def tell(self, text: str) -> None:
        """To whoever gives the orders."""
        with self.lock:
            for ident in self.owners:
                self.said[ident].append(" ".join(text.split())[:300])
            self.lock.notify_all()

    def close(self) -> None:
        with self.lock:
            self.closed = True
            self.lock.notify_all()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def home_address() -> str:
    """This computer's address in the home network. Nothing is sent: a
    connection without a connection only asks for the way."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as line:
        try:
            line.connect(("192.0.2.1", 9))
            return str(line.getsockname()[0])
        except OSError:
            return "127.0.0.1"


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    #: On Windows this would let two programs have one port, and each phone
    #: would find one or the other.
    allow_reuse_address = os.name != "nt"
    request_queue_size = 64
    owner: Hall

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass                                # a phone went out of the Wi-Fi


_POLICY = ("default-src 'none'; script-src 'self'; style-src 'self'; "
           "connect-src 'self'; worker-src blob:; img-src blob:; "
           "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.1"
    timeout = 60
    unread = 0

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _send(self, status: int, body: bytes = b"", kind: str =
              "application/json", **more: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", _POLICY)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        for name, value in more.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value: Any, status: int = 200) -> None:
        self._send(status, json.dumps(value).encode())

    def _refused(self, exc: Exception, status: int = 403) -> None:
        # Who is answered before all was read hears a line that broke, and no
        # answer. So the rest is read, and thrown away.
        self.close_connection = True
        while self.unread > 0 and (part := self.rfile.read(
                min(self.unread, 1 << 16))):
            self.unread -= len(part)
        self._json({"error": str(exc)}, status)

    def _hall(self) -> Hall:
        hall = self.server.owner
        if not hall.known_as(self.headers.get("Host", "")):
            raise Refusal("this is another address than the one of the hall")
        return hall

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        try:
            hall = self._hall()
            still = {"/": (PAGE, "text/html; charset=utf-8"),
                     "/page.js": (SCRIPT, "text/javascript; charset=utf-8"),
                     "/page.css": (STYLE, "text/css; charset=utf-8")}
            if self.path in still:
                text, kind = still[self.path]
                self._send(200, text.encode(), kind)
                return
            player = hall.who(self.headers.get("X-Key", ""))
            if self.path == "/work":
                self._json(hall.ask(player))
            elif self.path == "/program":
                job = hall.job
                self._json({"program": job.program if job else ""})
            elif found := re.fullmatch(r"/piece/([\w-]{1,40})", self.path):
                self._send(200, hall.fetch(player, found[1]),
                           "application/octet-stream")
            else:
                self._json({"error": "there is no such page"}, 404)
        except Refusal as exc:
            self._refused(exc)

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        size = self.headers.get("Content-Length", "")
        self.unread = int(size) if re.fullmatch(r"\d{1,9}", size) else 0
        try:
            hall = self._hall()
            if not size.isdigit() or int(size) > LARGEST:
                self.unread = min(self.unread, LARGEST)
                raise Refusal("that is too large")
            if self.path == "/join":
                self._json(hall.join(self._given(int(size))))
                return
            player = hall.who(self.headers.get("X-Key", ""))
            if found := re.fullmatch(r"/piece/([\w-]{1,40})", self.path):
                about = json.loads(self.headers.get("X-About") or "{}")
                data = self._body(int(size))
                if not isinstance(about, dict) or len(data) != int(size):
                    raise ValueError
                hall.bring(player, found[1], data, about)
                self._json({})
            elif self.path == "/state":
                hall.state(player, self._given(int(size)))
                self._json({})
            elif self.path == "/leave":
                self._given(int(size))
                hall.leave(player.ident)
                self._json({})
            elif self.path == "/order":
                text = str(self._given(int(size)).get("text", ""))[:500]
                if player.ident not in hall.owners or hall.hear is None:
                    raise Refusal("this phone plays, and does not conduct")
                self._json({"answer": hall.hear(text, player.name)})
            else:
                self._refused(AtlasError("there is no such page"), 404)
        except Refusal as exc:
            self._refused(exc)
        except (ValueError, TypeError, RecursionError):
            self._refused(AtlasError("that was not understood"), 400)

    def _body(self, size: int) -> bytes:
        data = self.rfile.read(size)
        self.unread = 0
        return data

    def _given(self, size: int) -> dict[str, Any]:
        if size > 10_000:
            raise Refusal("that is too large")
        value = json.loads(self._body(size) or b"{}")
        if not isinstance(value, dict):
            raise ValueError
        return value
