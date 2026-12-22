"""The program inside every Digital Housing container.

``digital_housing_enterprise_agent_system`` copies this one file into each
agent's image and starts it as a separate process with ``python -I -S``. It
therefore imports nothing outside the standard library, not even ``atlas``,
and reads its configuration as one line of JSON on standard input.

``confine`` runs before any agent code does. From then on the process may
write only in its own workspace, connect only to the addresses its manifest
names, and start no other process. After that a container is one of:

* ``Orchestrator`` (L0), which splits the brief into orders for the domain
  supervisors and approves or refuses every critical change;
* ``Supervisor`` (L1), one per domain, which turns an order into tasks for
  its own workers;
* ``Worker`` (L2), which carries out one agent's tasks;
* ``SideCar`` (L3), which watches a domain's tasks for ones that stall.

They speak the NATS client protocol to the bus, RESP to the Redis cluster,
HTTP to the object store and lines of JSON to the society's network.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import math
import os
import random
import re
import socket
import struct
import sys
import time
import zlib
from typing import Any, Callable, Generator, Iterable, Mapping

Vec = tuple[float, float, float]


# ---------------------------------------------------------------------------
# Confinement: what makes a process a container here
# ---------------------------------------------------------------------------

#: Audit events that start a process, load native code or signal another one.
FORBIDDEN_EVENTS = ("subprocess.Popen", "os.system", "os.exec", "os.fork",
                    "os.forkpty", "os.posix_spawn", "os.spawn",
                    "os.startfile", "os.kill", "os.killpg",
                    "signal.pthread_kill", "socket.bind", "socket.sendto",
                    "socket.sendmsg", "sqlite3.connect")
FORBIDDEN_PREFIXES = ("ctypes.", "winreg.", "_winapi.", "msvcrt.")
FORBIDDEN_IMPORTS = ("ctypes", "_ctypes", "_posixsubprocess", "cffi",
                     "multiprocessing")
#: Audit events whose leading arguments are paths they change.
PATH_EVENTS = {"os.remove": 1, "os.rename": 2, "os.rmdir": 1, "os.mkdir": 1,
               "os.link": 2, "os.symlink": 2, "os.chmod": 1, "os.chown": 1,
               "os.truncate": 1, "os.utime": 1, "os.chdir": 1}
#: Listing a folder is reading it: imports list the library's own.
LIST_EVENTS = ("os.listdir", "os.scandir")


def inside(path: Any, roots: Iterable[str]) -> bool:
    """Whether ``path``, with links followed, lies under one of ``roots``."""
    real = os.path.normcase(os.path.realpath(os.fsdecode(path)))
    for root in roots:
        base = os.path.normcase(os.path.realpath(root))
        if real == base or real.startswith(base.rstrip(os.sep) + os.sep):
            return True
    return False


def confine(workspace: str, image: str,
            allowed: Iterable[tuple[str, int]]) -> None:
    """Confine this process for the rest of its life.

    Python's audit hooks cannot be removed once added. The hook refuses
    writes outside ``workspace``, reads outside it, the image and the
    standard library, connections to anything but ``allowed``, and anything
    that starts a process or loads native code.
    """
    addresses = {(host, int(port)) for host, port in allowed}
    readable = [workspace, image] + [p for p in sys.path if p]
    writing = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

    def hook(event: str, args: tuple[Any, ...]) -> None:
        if event == "open":
            path, mode, flags = args
            if isinstance(path, int) or path is None:
                return
            writes = bool((flags or 0) & writing) or (
                isinstance(mode, str) and any(c in mode for c in "wax+"))
            if not inside(path, [workspace] if writes else readable):
                raise PermissionError(
                    f"container: {'write' if writes else 'read'} outside the "
                    f"container refused")
        elif event == "socket.connect":
            address = args[1]
            if not isinstance(address, tuple) \
                    or (address[0], address[1]) not in addresses:
                raise PermissionError(
                    "container: connection outside its network refused")
        elif event == "import":
            if str(args[0]).split(".")[0] in FORBIDDEN_IMPORTS:
                raise PermissionError("container: native code refused")
        elif event in LIST_EVENTS:
            path = args[0] if args and args[0] is not None else "."
            if isinstance(path, int) or not inside(path, readable):
                raise PermissionError(
                    "container: read outside the container refused")
        elif event in PATH_EVENTS:
            for path in args[:PATH_EVENTS[event]]:
                if path is None or isinstance(path, int):
                    path = "."
                if not inside(path, [workspace]):
                    raise PermissionError(
                        "container: a path outside the workspace refused")
        elif event in FORBIDDEN_EVENTS or event.startswith(
                FORBIDDEN_PREFIXES):
            raise PermissionError(f"container: {event} refused")

    sys.addaudithook(hook)


# ---------------------------------------------------------------------------
# Clients: NATS, Redis Cluster, HTTP objects, the society's network
# ---------------------------------------------------------------------------

class BusClosed(Exception):
    """The bus hung up."""


class NatsClient:
    """The NATS client protocol: CONNECT, SUB, PUB, MSG, PING and PONG."""

    def __init__(self, address: tuple[str, int], user: str, password: str):
        self.sock = socket.create_connection(tuple(address), timeout=20)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.buffer = b""
        self.inbox: list[tuple[str, Any]] = []
        self.errors: list[str] = []
        self.pongs = 0
        self.sid = 0
        self.info = json.loads(self._line()[5:])
        self._send(b"CONNECT " + json.dumps({
            "verbose": False, "pedantic": False, "user": user,
            "pass": password, "name": user, "lang": "python",
            "version": "1", "protocol": 1}).encode() + b"\r\n")
        try:
            self.flush()
        except BusClosed:
            self.sock.close()
            raise

    def _send(self, data: bytes) -> None:
        try:
            self.sock.sendall(data)
        except OSError as exc:
            raise self._closed(str(exc)) from exc

    def _fill(self) -> None:
        try:
            chunk = self.sock.recv(65536)
        except (TimeoutError, socket.timeout):
            raise
        except OSError as exc:             # reset, or aborted on Windows
            raise self._closed(str(exc)) from exc
        if not chunk:
            raise self._closed("the bus closed")
        self.buffer += chunk

    def _closed(self, otherwise: str) -> BusClosed:
        """Why the bus hung up: its own words, if it had any."""
        return BusClosed("; ".join(self.errors) or otherwise)

    def _line(self) -> bytes:
        while b"\r\n" not in self.buffer:
            self._fill()
        line, self.buffer = self.buffer.split(b"\r\n", 1)
        return line

    def _read_one(self) -> None:
        """Read one protocol message and file it."""
        line = self._line()
        verb = line.split(b" ", 1)[0].upper()
        if verb == b"MSG":
            parts = line.decode().split(" ")
            size = int(parts[-1])
            while len(self.buffer) < size + 2:
                self._fill()
            payload, self.buffer = (self.buffer[:size],
                                    self.buffer[size + 2:])
            self.inbox.append((parts[1], json.loads(payload)))
        elif verb == b"PING":
            self._send(b"PONG\r\n")
        elif verb == b"PONG":
            self.pongs += 1
        elif verb == b"-ERR":
            self.errors.append(line[5:].decode().strip().strip("'"))

    def subscribe(self, subject: str) -> None:
        self.sid += 1
        self._send(f"SUB {subject} {self.sid}\r\n".encode())

    def publish(self, subject: str, payload: Any) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode()
        self._send(f"PUB {subject} {len(body)}\r\n".encode() + body
                   + b"\r\n")

    def flush(self) -> None:
        """Return once the bus has processed everything sent so far."""
        target = self.pongs + 1
        self._send(b"PING\r\n")
        while self.pongs < target:
            self._read_one()

    def next(self, timeout: float) -> tuple[str, Any] | None:
        """The next message, or None after ``timeout`` seconds."""
        deadline = time.monotonic() + timeout
        while not self.inbox:
            left = deadline - time.monotonic()
            if b"\r\n" not in self.buffer:
                if left <= 0:
                    return None
                self.sock.settimeout(left)
                try:
                    self._fill()
                except (TimeoutError, socket.timeout):
                    return None
                finally:
                    self.sock.settimeout(20)
                continue
            self._read_one()
        return self.inbox.pop(0)

    def close(self) -> None:
        self.sock.close()


def crc16(data: bytes) -> int:
    """CRC-16/XMODEM, which Redis Cluster maps keys to slots with."""
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021 if crc & 0x8000 else crc << 1) & 0xFFFF
    return crc


def slot(key: str) -> int:
    """The key's slot out of 16384, by its hash tag if it has one."""
    start = key.find("{")
    if start >= 0:
        end = key.find("}", start + 1)
        if end > start + 1:
            key = key[start + 1:end]
    return crc16(key.encode()) % 16384


class RedisError(Exception):
    """An error reply."""


class RedisClient:
    """RESP2 to a Redis Cluster: each key goes to the node with its slot."""

    def __init__(self, nodes: list[tuple[str, int]]):
        self.nodes = [tuple(node) for node in nodes]
        self.links: dict[tuple[str, int], tuple[socket.socket, Any]] = {}

    def _link(self, node: tuple[str, int]) -> tuple[socket.socket, Any]:
        if node not in self.links:
            sock = socket.create_connection(node, timeout=20)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.links[node] = (sock, sock.makefile("rb"))
        return self.links[node]

    def send(self, node: tuple[str, int], *args: Any) -> Any:
        sock, stream = self._link(node)
        parts = [str(a).encode() for a in args]
        sock.sendall(b"*%d\r\n" % len(parts) + b"".join(
            b"$%d\r\n%s\r\n" % (len(p), p) for p in parts))
        return self._reply(stream)

    def _reply(self, stream: Any) -> Any:
        line = stream.readline().rstrip(b"\r\n")
        if not line:
            raise RedisError("the node closed the connection")
        kind, rest = line[:1], line[1:]
        if kind == b"+":
            return rest.decode()
        if kind == b"-":
            raise RedisError(rest.decode())
        if kind == b":":
            return int(rest)
        size = int(rest)
        if size < 0:
            return None
        if kind == b"$":
            return stream.read(size + 2)[:-2].decode()
        return [self._reply(stream) for _ in range(size)]

    def command(self, name: str, key: str, *args: Any) -> Any:
        node = self.nodes[slot(key) * len(self.nodes) // 16384]
        try:
            return self.send(node, name, key, *args)
        except RedisError as exc:
            moved = re.match(r"MOVED \d+ (.+):(\d+)$", str(exc))
            if moved is None:
                raise
            return self.send((moved.group(1), int(moved.group(2))), name, key,
                             *args)

    def hgetall(self, key: str) -> dict[str, str]:
        flat = self.command("HGETALL", key)
        return dict(zip(flat[::2], flat[1::2]))

    def close(self) -> None:
        for sock, stream in self.links.values():
            stream.close()
            sock.close()


class Objects:
    """PUT and GET against the object store."""

    def __init__(self, address: tuple[str, int]):
        self.address = tuple(address)

    def _request(self, method: str, path: str, body: bytes | None = None,
                 headers: Mapping[str, str] | None = None,
                 ) -> tuple[int, bytes]:
        import http.client
        link = http.client.HTTPConnection(*self.address, timeout=20)
        try:
            link.request(method, path, body, dict(headers or {}))
            response = link.getresponse()
            return response.status, response.read()
        finally:
            link.close()

    def put(self, path: str, body: bytes,
            approval: Mapping[str, Any] | None = None) -> str:
        headers = {"X-Approval": json.dumps(approval)} if approval else {}
        status, reply = self._request("PUT", "/" + path, body, headers)
        if status != 200:
            raise ValueError(json.loads(reply)["error"])
        return hashlib.sha256(body).hexdigest()

    def get(self, path: str) -> bytes:
        status, reply = self._request("GET", "/" + path)
        if status != 200:
            raise ValueError(json.loads(reply)["error"])
        return reply


class SocietyLink:
    """One request to the society's network, one line of JSON each way."""

    def __init__(self, address: tuple[str, int]):
        self.address = tuple(address)

    def ask(self, **request: Any) -> dict[str, Any]:
        with socket.create_connection(self.address, timeout=20) as sock:
            sock.sendall(json.dumps(request).encode() + b"\n")
            with sock.makefile("rb") as stream:
                return json.loads(stream.readline())

    def probe(self, source: str, host: str, port: int) -> dict[str, Any]:
        return self.ask(op="connect", source=source, host=host, port=port)


# ---------------------------------------------------------------------------
# iptables rules, and approvals
# ---------------------------------------------------------------------------

RULE = re.compile(
    r"-(?P<action>[AI]) INPUT -p tcp(?: (?P<negate>! )?-s (?P<source>"
    r"[0-9./]+))? --dport (?P<port>\d{1,5}) -j (?P<jump>ACCEPT|DROP)")


def parse_rule(text: str) -> dict[str, Any]:
    """One iptables rule of the shape this society uses, or ValueError."""
    found = RULE.fullmatch(text)
    if found is None:
        raise ValueError(f"not a rule this firewall takes: {text!r}")
    rule = found.groupdict()
    source = rule["source"]
    return {"action": rule["action"], "port": int(rule["port"]),
            "source": str(ipaddress.ip_network(source)) if source else None,
            "negate": rule["negate"] is not None, "jump": rule["jump"]}


def amend(rules: list[str], text: str) -> list[str]:
    """``-A`` goes last and ``-I`` first, as iptables does."""
    return (rules + [text] if parse_rule(text)["action"] == "A"
            else [text] + rules)


def verdict(rules: list[str], source: str, port: int) -> str:
    """The first rule that matches decides; the chain's policy is ACCEPT."""
    for text in rules:
        rule = parse_rule(text)
        if rule["port"] != port:
            continue
        if rule["source"] is not None:
            within = (ipaddress.ip_address(source)
                      in ipaddress.ip_network(rule["source"]))
            if within == rule["negate"]:
                continue
        return rule["jump"]
    return "ACCEPT"


def digest(change: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(
        change, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def approval_signature(key: bytes, approval_id: str, kind: str,
                       change_digest: str) -> str:
    return hmac.new(key, f"{approval_id}|{kind}|{change_digest}".encode(),
                    hashlib.sha256).hexdigest()


# ---------------------------------------------------------------------------
# Design: layouts, meshes, glTF
# ---------------------------------------------------------------------------

PLOT_WIDTH, PLOT_DEPTH, ROAD = 16.0, 20.0, 8.0
SETBACK_FRONT, SETBACK_SIDE, SETBACK_REAR = 3.0, 2.0, 2.0
STOREY, MAX_HEIGHT = 3.0, 12.5
WALLS = ("#d9c7a8", "#c9b1a0", "#b8c4bb", "#d4cfc4", "#c7b8c9", "#cfc08f")


def split_rooms(x: float, y: float, w: float, d: float, count: int,
                rng: random.Random) -> list[list[float]]:
    """Cut a rectangle into ``count`` rooms, longest side first."""
    if count == 1:
        return [[round(v, 2) for v in (x, y, w, d)]]
    left = count // 2
    share = left / count + rng.uniform(-0.06, 0.06)
    if w >= d:
        cut = w * share
        return (split_rooms(x, y, cut, d, left, rng)
                + split_rooms(x + cut, y, w - cut, d, count - left, rng))
    cut = d * share
    return (split_rooms(x, y, w, cut, left, rng)
            + split_rooms(x, y + cut, w, d - cut, count - left, rng))


def lay_out(plots: int, seed: int) -> list[dict[str, Any]]:
    """Plots on both sides of one road, each with a house footprint inside
    its setbacks and rooms on every floor."""
    rng = random.Random(f"layout/{seed}")
    houses = []
    for n in range(plots):
        side, column = n % 2, n // 2
        px = column * PLOT_WIDTH
        py = ROAD / 2 if side else -ROAD / 2 - PLOT_DEPTH
        width = round(rng.uniform(9.0, PLOT_WIDTH - 2 * SETBACK_SIDE), 1)
        depth = round(rng.uniform(
            9.0, PLOT_DEPTH - SETBACK_FRONT - SETBACK_REAR - 3), 1)
        floors = 1 + (n * 2 + seed) % 3
        x = round(px + (PLOT_WIDTH - width) / 2, 2)
        y = round(py + SETBACK_FRONT if side
                  else py + PLOT_DEPTH - SETBACK_FRONT - depth, 2)
        rooms = [split_rooms(0, 0, width, depth, 4, rng)
                 for _ in range(floors)]
        houses.append({
            "id": f"H{n + 1:02d}", "plot": [px, py, PLOT_WIDTH, PLOT_DEPTH],
            "footprint": [x, y, width, depth], "floors": floors,
            "faces": "south" if side else "north",
            "rooms": rooms, "bedrooms": floors * 2,
            "wall": WALLS[n % len(WALLS)]})
    return houses


def box(name: str, color: str, x: float, y: float, z: float, w: float,
        d: float, h: float) -> dict[str, Any]:
    """A closed box: x and y on the ground, z up, faces wound outwards."""
    corners = [(x, y, z), (x + w, y, z), (x + w, y + d, z), (x, y + d, z),
               (x, y, z + h), (x + w, y, z + h), (x + w, y + d, z + h),
               (x, y + d, z + h)]
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5),
             (2, 3, 7, 6), (3, 0, 4, 7)]
    return {"name": name, "color": color, "vertices": corners,
            "faces": [t for a, b, c, e in quads
                      for t in ((a, b, c), (a, c, e))]}


def gable(name: str, color: str, x: float, y: float, z: float, w: float,
          d: float, rise: float) -> dict[str, Any]:
    """A closed gable roof with its ridge along x."""
    return {"name": name, "color": color,
            "vertices": [(x, y, z), (x + w, y, z), (x + w, y + d, z),
                         (x, y + d, z), (x, y + d / 2, z + rise),
                         (x + w, y + d / 2, z + rise)],
            "faces": [(0, 3, 2), (0, 2, 1), (0, 1, 5), (0, 5, 4),
                      (2, 3, 4), (2, 4, 5), (0, 4, 3), (1, 2, 5)]}


def build_house(house: Mapping[str, Any],
                beat: Callable[[], None] = lambda: None,
                ) -> list[dict[str, Any]]:
    """Every part of a house as its own closed solid."""
    x, y, w, d = house["footprint"]
    top = house["floors"] * STOREY
    parts = [box("walls", house["wall"], x, y, 0.0, w, d, top),
             gable("roof", "#8a4b3c", x - 0.4, y - 0.4, top, w + 0.8, d + 0.8,
                   2.4)]
    front = y if house["faces"] == "south" else y + d
    out = -0.08 if house["faces"] == "south" else 0.0
    parts.append(box("door", "#5b3a29", x + w / 2 - 0.6, front + out, 0.0,
                     1.2, 0.08, 2.2))
    for floor in range(house["floors"]):
        beat()
        for n in range(4):
            wx = x + w * (n + 0.5) / 4 - 0.6
            if floor == 0 and abs(wx + 0.6 - (x + w / 2)) < 1.4:
                continue
            for face in (y - 0.06, y + d):
                parts.append(box(f"window-{floor}-{n}", "#7fb2d6", wx, face,
                                 floor * STOREY + 1.0, 1.2, 0.06, 1.2))
    return parts


def to_glb(parts: list[Mapping[str, Any]]) -> bytes:
    """Parts as binary glTF 2.0: one primitive and material each, y up."""
    blob = bytearray()
    views, accessors, primitives, materials = [], [], [], []

    def view(raw: bytes, target: int) -> int:
        views.append({"buffer": 0, "byteOffset": len(blob),
                      "byteLength": len(raw), "target": target})
        blob.extend(raw)
        while len(blob) % 4:
            blob.append(0)
        return len(views) - 1

    for part in parts:
        points = [struct.unpack("<3f", struct.pack("<3f", vx, vz, -vy))
                  for vx, vy, vz in part["vertices"]]
        accessors.append({
            "bufferView": view(b"".join(struct.pack("<3f", *p)
                                        for p in points), 34962),
            "componentType": 5126, "count": len(points), "type": "VEC3",
            "min": [min(p[i] for p in points) for i in range(3)],
            "max": [max(p[i] for p in points) for i in range(3)]})
        indices = [i for face in part["faces"] for i in face]
        accessors.append({
            "bufferView": view(struct.pack(f"<{len(indices)}H", *indices),
                               34963),
            "componentType": 5123, "count": len(indices), "type": "SCALAR"})
        color = [((int(part["color"][i:i + 2], 16) / 255) ** 2.2)
                 for i in (1, 3, 5)]
        materials.append({"name": part["name"], "pbrMetallicRoughness": {
            "baseColorFactor": color + [1.0], "metallicFactor": 0.0},
            "extras": {"color": part["color"]}})
        primitives.append({"attributes": {"POSITION": len(accessors) - 2},
                           "indices": len(accessors) - 1,
                           "material": len(materials) - 1})
    head = json.dumps({
        "asset": {"version": "2.0", "generator": "atlas digital housing"},
        "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": primitives}], "materials": materials,
        "accessors": accessors, "bufferViews": views,
        "buffers": [{"byteLength": len(blob)}]},
        separators=(",", ":")).encode()
    head += b" " * (-len(head) % 4)
    total = 12 + 8 + len(head) + 8 + len(blob)
    return (struct.pack("<4sII", b"glTF", 2, total)
            + struct.pack("<I4s", len(head), b"JSON") + head
            + struct.pack("<I4s", len(blob), b"BIN\0") + bytes(blob))


def from_glb(raw: bytes) -> list[dict[str, Any]]:
    """Parts read back out of binary glTF, or ValueError."""
    if len(raw) < 20 or raw[:4] != b"glTF":
        raise ValueError("not binary glTF")
    _, version, total = struct.unpack_from("<4sII", raw)
    if version != 2 or total != len(raw):
        raise ValueError("the glTF header does not match the file")
    size, kind = struct.unpack_from("<I4s", raw, 12)
    if kind != b"JSON":
        raise ValueError("the first chunk is not JSON")
    head = json.loads(raw[20:20 + size])
    blob = raw[28 + size:]

    def read(index: int, code: str, width: int) -> list[tuple[Any, ...]]:
        accessor = head["accessors"][index]
        start = head["bufferViews"][accessor["bufferView"]]["byteOffset"]
        step = struct.calcsize(code) * width
        return [struct.unpack_from(f"<{width}{code}", blob, start + n * step)
                for n in range(accessor["count"])]

    parts = []
    for primitive in head["meshes"][0]["primitives"]:
        material = head["materials"][primitive["material"]]
        points = read(primitive["attributes"]["POSITION"], "f", 3)
        flat = [i for (i,) in read(primitive["indices"], "H", 1)]
        parts.append({"name": material["name"],
                      "color": material["extras"]["color"],
                      "vertices": [(px, -pz, py) for px, py, pz in points],
                      "faces": list(zip(flat[::3], flat[1::3], flat[2::3]))})
    return parts


def watertight(part: Mapping[str, Any]) -> bool:
    """Every edge is used once in each direction, so the solid is closed."""
    edges: set[tuple[int, int]] = set()
    for a, b, c in part["faces"]:
        for edge in ((a, b), (b, c), (c, a)):
            if edge in edges:
                return False
            edges.add(edge)
    return bool(edges) and all((b, a) in edges for a, b in edges)


def volume(part: Mapping[str, Any]) -> float:
    """Signed volume; positive when the faces are wound outwards."""
    total = 0.0
    for a, b, c in part["faces"]:
        p, q, r = (part["vertices"][i] for i in (a, b, c))
        total += (p[0] * (q[1] * r[2] - q[2] * r[1])
                  - p[1] * (q[0] * r[2] - q[2] * r[0])
                  + p[2] * (q[0] * r[1] - q[1] * r[0]))
    return total / 6


def validate_house(house: Mapping[str, Any],
                   parts: list[Mapping[str, Any]]) -> list[str]:
    """What is wrong with a house's mesh against its layout and the plot."""
    problems = []
    for part in parts:
        if not watertight(part):
            problems.append(f"{part['name']} is not a closed solid")
        elif volume(part) <= 0:
            problems.append(f"{part['name']} is inside out")
    walls = [p for p in parts if p["name"] == "walls"]
    if len(walls) != 1:
        return problems + ["there is no single wall solid"]
    if not any(p["name"] == "door" for p in parts):
        problems.append("there is no door")
    xs, ys, zs = zip(*walls[0]["vertices"])
    x, y, w, d = house["footprint"]
    built = (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
    if any(abs(a - b) > 0.01 for a, b in zip(built, (x, y, w, d))):
        problems.append("the walls do not stand on the layout's footprint")
    if abs(max(zs) - house["floors"] * STOREY) > 0.01:
        problems.append("the walls are not as high as the layout's floors")
    px, py, pw, pd = house["plot"]
    near, far = ((SETBACK_FRONT, SETBACK_REAR) if house["faces"] == "south"
                 else (SETBACK_REAR, SETBACK_FRONT))
    if (min(xs) < px + SETBACK_SIDE - 0.01
            or max(xs) > px + pw - SETBACK_SIDE + 0.01
            or min(ys) < py + near - 0.01 or max(ys) > py + pd - far + 0.01):
        problems.append("the walls stand inside a setback")
    if max(v[2] for p in parts for v in p["vertices"]) > MAX_HEIGHT:
        problems.append(f"it is higher than {MAX_HEIGHT} m")
    return problems


# ---------------------------------------------------------------------------
# Rendering: eight shards over a DHT mesh
# ---------------------------------------------------------------------------

RENDER_NODES = tuple(f"render-{n}" for n in range(1, 9))
SHARDS = 16


def closest(key: str, nodes: Iterable[str]) -> str:
    """The node whose SHA-1 id is nearest the key's by XOR, as in
    Kademlia."""
    def ident(text: str) -> int:
        return int.from_bytes(hashlib.sha1(text.encode()).digest(), "big")
    return min(nodes, key=lambda node: ident(node) ^ ident(key))


def png(width: int, height: int, rgb: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))
    rows = b"".join(b"\0" + rgb[n * width * 3:(n + 1) * width * 3]
                    for n in range(height))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0,
                                         0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))


class Scene:
    """Triangles under an isometric camera, drawn in horizontal shards."""

    LIGHT = (0.48, -0.36, 0.80)

    def __init__(self, parts: list[Mapping[str, Any]], width: int,
                 height: int):
        self.width, self.height = width, height
        cos, sin = math.cos(math.radians(32)), math.sin(math.radians(32))
        lift = 0.62

        def project(p: Vec) -> Vec:
            across = p[0] * cos - p[1] * sin
            away = p[0] * sin + p[1] * cos
            return (across, -(away * (1 - lift) + p[2] * 0.85),
                    away * 0.85 - p[2] * 0.5)

        points = [project(v) for part in parts for v in part["vertices"]]
        low_x, high_x = min(p[0] for p in points), max(p[0] for p in points)
        low_y, high_y = min(p[1] for p in points), max(p[1] for p in points)
        scale = min((width - 16) / (high_x - low_x),
                    (height - 16) / (high_y - low_y))
        off_x = (width - (high_x - low_x) * scale) / 2 - low_x * scale
        off_y = (height - (high_y - low_y) * scale) / 2 - low_y * scale
        self.triangles = []
        for part in parts:
            base = [int(part["color"][i:i + 2], 16) for i in (1, 3, 5)]
            for face in part["faces"]:
                p, q, r = (part["vertices"][i] for i in face)
                u = [q[i] - p[i] for i in range(3)]
                v = [r[i] - p[i] for i in range(3)]
                n = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2],
                     u[0] * v[1] - u[1] * v[0])
                size = math.sqrt(sum(c * c for c in n)) or 1.0
                glow = max(0.0, sum(c * k for c, k in zip(n, self.LIGHT))
                           / size)
                shade = tuple(min(255, int(c * (0.45 + 0.62 * glow)))
                              for c in base)
                flat = [project(x) for x in (p, q, r)]
                flat = [(x * scale + off_x, y * scale + off_y, z)
                        for x, y, z in flat]
                self.triangles.append((flat, shade))

    @staticmethod
    def area(flat: list[Vec]) -> float:
        (ax, ay, _), (bx, by, _), (cx, cy, _) = flat
        return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)

    def shard(self, index: int, cull: bool = True) -> tuple[bytes, int]:
        """One band of rows, and how many triangles were drawn for it.

        With ``cull``, triangles facing away or outside the band are
        skipped before any pixel is visited. The pixels are the same.
        """
        top = self.height * index // SHARDS
        bottom = self.height * (index + 1) // SHARDS
        width = self.width
        rows = bottom - top
        rgb = bytearray()
        for y in range(top, bottom):
            t = y / self.height
            rgb += bytes((int(202 - 26 * t), int(222 - 14 * t),
                          int(238 - 6 * t))) * width
        depth = [math.inf] * (width * rows)
        drawn = 0
        for flat, shade in self.triangles:
            area = self.area(flat)
            ys = [p[1] for p in flat]
            if cull and (area >= 0 or max(ys) < top or min(ys) >= bottom):
                continue
            drawn += 1
            if area >= 0:
                continue
            self._fill(flat, area, shade, top, bottom, rgb, depth)
        return bytes(rgb), drawn

    def _fill(self, flat: list[Vec], area: float, shade: tuple[int, ...],
              top: int, bottom: int, rgb: bytearray,
              depth: list[float]) -> None:
        (ax, ay, az), (bx, by, bz), (cx, cy, cz) = flat
        width, paint = self.width, bytes(shade)
        for y in range(max(top, math.ceil(min(ay, by, cy))),
                       min(bottom - 1, math.floor(max(ay, by, cy))) + 1):
            crossings = []
            for (x0, y0), (x1, y1) in (((ax, ay), (bx, by)),
                                       ((bx, by), (cx, cy)),
                                       ((cx, cy), (ax, ay))):
                if (y0 <= y < y1) or (y1 <= y < y0):
                    crossings.append(x0 + (y - y0) * (x1 - x0) / (y1 - y0))
            if len(crossings) < 2:
                continue
            first = max(0, math.ceil(min(crossings)))
            last = min(width - 1, math.floor(max(crossings)))
            if first > last:
                continue

            def at(x: float) -> float:
                wb = ((x - ax) * (cy - ay) - (y - ay) * (cx - ax)) / area
                wc = ((bx - ax) * (y - ay) - (by - ay) * (x - ax)) / area
                return az + wb * (bz - az) + wc * (cz - az)

            z, step = at(first), at(first + 1) - at(first)
            row = (y - top) * width
            for x in range(first, last + 1):
                if z < depth[row + x]:
                    depth[row + x] = z
                    k = (row + x) * 3
                    rgb[k:k + 3] = paint
                z += step


def grounds(houses: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The lawn, the road and a few trees."""
    right = max(h["plot"][0] + h["plot"][2] for h in houses)
    low = min(h["plot"][1] for h in houses)
    high = max(h["plot"][1] + h["plot"][3] for h in houses)
    parts = [box("lawn", "#8fb573", -2, low - 2, -0.6, right + 4,
                 high - low + 4, 0.55),
             box("road", "#6d7075", -2, -ROAD / 2, -0.05, right + 4, ROAD,
                 0.06)]
    for n in range(int(right // 8)):
        parts.append(box("line", "#e8e4d8", n * 8 + 2, -0.12, 0.011, 3.6,
                         0.24, 0.02))
    for house in houses:
        px, py, pw, pd = house["plot"]
        tx = px + 1.1
        ty = py + 1.4 if house["faces"] == "south" else py + pd - 1.4
        parts.append(box("trunk", "#6b4a2f", tx - 0.15, ty - 0.15, 0, 0.3,
                         0.3, 1.2))
        parts.append({"name": "crown", "color": "#4f7f45", "vertices": [
            (tx - 1, ty, 2.4), (tx, ty - 1, 2.4), (tx + 1, ty, 2.4),
            (tx, ty + 1, 2.4), (tx, ty, 4.2), (tx, ty, 1.0)],
            "faces": [(0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4), (1, 0, 5),
                      (2, 1, 5), (3, 2, 5), (0, 3, 5)]})
    return parts


# ---------------------------------------------------------------------------
# Engineering: a plane frame by the direct stiffness method
# ---------------------------------------------------------------------------

#: European IPE sections: kg/m, area cm2, second moment cm4, modulus cm3.
SECTIONS = {"IPE160": (15.8, 20.1, 869, 109), "IPE200": (22.4, 28.5, 1943, 194),
            "IPE240": (30.7, 39.1, 3892, 324), "IPE300": (42.2, 53.8, 8356, 557),
            "IPE360": (57.1, 72.7, 16270, 904),
            "IPE400": (66.3, 84.5, 23130, 1160),
            "IPE450": (77.6, 98.8, 33740, 1500),
            "IPE500": (90.7, 116.0, 48200, 1930)}
STEEL_E, STEEL_FY = 210e6, 235e3          # kPa
SPACING = 4.0                             # metres between frames
FLOOR_LOAD = (1.5 + 2.0) * SPACING        # kN/m: a light floor, and people
WIND_LOAD = 1.2 * 1.25 * SPACING * STOREY  # kN: pressure and suction, a floor
LOAD_FACTOR, DRIFT_LIMIT = 1.5, 300       # strength; height over sway


def solve(matrix: list[list[float]], rhs: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting."""
    n = len(rhs)
    rows = [row[:] + [value] for row, value in zip(matrix, rhs)]
    for i in range(n):
        pivot = max(range(i, n), key=lambda r: abs(rows[r][i]))
        if abs(rows[pivot][i]) < 1e-9:
            raise ValueError("the frame is a mechanism")
        rows[i], rows[pivot] = rows[pivot], rows[i]
        for r in range(i + 1, n):
            factor = rows[r][i] / rows[i][i]
            if factor:
                for c in range(i, n + 1):
                    rows[r][c] -= factor * rows[i][c]
    out = [0.0] * n
    for i in reversed(range(n)):
        out[i] = (rows[i][n] - sum(rows[i][c] * out[c]
                                   for c in range(i + 1, n))) / rows[i][i]
    return out


def frame(nodes: list[tuple[float, float]],
          members: list[tuple[int, int, float]],
          held_dofs: Iterable[int],
          loads: Mapping[int, tuple[float, float]],
          section: str) -> dict[str, Any]:
    """Displacements and member end forces of a plane frame.

    ``members`` carry a downward load per metre as their third entry, and
    ``held_dofs`` are the supports: three to a node, x, y and turn. Units
    are kN and m.
    """
    _, area, inertia, _ = SECTIONS[section]
    ea, ei = STEEL_E * area * 1e-4, STEEL_E * inertia * 1e-8
    size = 3 * len(nodes)
    stiff = [[0.0] * size for _ in range(size)]
    force = [0.0] * size
    for node, (fx, fy) in loads.items():
        force[3 * node] += fx
        force[3 * node + 1] += fy
    built = []
    for a, b, udl in members:
        dx, dy = nodes[b][0] - nodes[a][0], nodes[b][1] - nodes[a][1]
        length = math.hypot(dx, dy)
        c, s = dx / length, dy / length
        k = [[0.0] * 6 for _ in range(6)]
        for i, j, value in (
                (0, 0, ea / length), (0, 3, -ea / length),
                (3, 3, ea / length), (1, 1, 12 * ei / length ** 3),
                (1, 2, 6 * ei / length ** 2), (1, 4, -12 * ei / length ** 3),
                (1, 5, 6 * ei / length ** 2), (2, 2, 4 * ei / length),
                (2, 4, -6 * ei / length ** 2), (2, 5, 2 * ei / length),
                (4, 4, 12 * ei / length ** 3), (4, 5, -6 * ei / length ** 2),
                (5, 5, 4 * ei / length)):
            k[i][j] = k[j][i] = value
        turn = [[0.0] * 6 for _ in range(6)]
        for o in (0, 3):
            turn[o][o], turn[o][o + 1] = c, s
            turn[o + 1][o], turn[o + 1][o + 1] = -s, c
            turn[o + 2][o + 2] = 1.0
        q = udl * c
        held = [0.0, q * length / 2, q * length ** 2 / 12,
                0.0, q * length / 2, -q * length ** 2 / 12]
        dofs = [3 * a, 3 * a + 1, 3 * a + 2, 3 * b, 3 * b + 1, 3 * b + 2]
        kt = [[sum(k[i][m] * turn[m][j] for m in range(6))
               for j in range(6)] for i in range(6)]
        for i in range(6):
            force[dofs[i]] -= sum(turn[m][i] * held[m] for m in range(6))
            for j in range(6):
                stiff[dofs[i]][dofs[j]] += sum(turn[m][i] * kt[m][j]
                                               for m in range(6))
        built.append((dofs, kt, held))
    supports = set(held_dofs)
    free = [i for i in range(size) if i not in supports]
    answer = solve([[stiff[i][j] for j in free] for i in free],
                   [force[i] for i in free])
    moved = [0.0] * size
    for i, value in zip(free, answer):
        moved[i] = value
    ends = [[sum(kt[i][j] * moved[dofs[j]] for j in range(6)) + held[i]
             for i in range(6)] for dofs, kt, held in built]
    return {"moved": moved, "ends": ends}


def analyse(house: Mapping[str, Any], section: str) -> dict[str, Any]:
    """Strength and sway of the house's main frame in one steel section.

    The columns stand on pinned bases, as they do on simple foundations.
    """
    width, floors = house["footprint"][2], house["floors"]
    nodes = [(0.0, 0.0), (width, 0.0)]
    members, loads = [], {}
    left, right = 0, 1
    for floor in range(1, floors + 1):
        up = floor * STOREY
        nodes += [(0.0, up), (width / 2, up), (width, up)]
        a, m, b = len(nodes) - 3, len(nodes) - 2, len(nodes) - 1
        members += [(left, a, 0.0), (right, b, 0.0),
                    (a, m, FLOOR_LOAD), (m, b, FLOOR_LOAD)]
        loads[a] = (WIND_LOAD, 0.0)
        left, right = a, b
    solved = frame(nodes, members, (0, 1, 3, 4), loads, section)
    _, area, _, modulus = SECTIONS[section]
    worst = 0.0
    for axial_a, _, moment_a, axial_b, _, moment_b in solved["ends"]:
        for axial, moment in ((axial_a, moment_a), (axial_b, moment_b)):
            worst = max(worst, abs(moment) / (modulus * 1e-6)
                        + abs(axial) / (area * 1e-4))
    sway = max(abs(solved["moved"][3 * n]) for n in (left, right))
    height = floors * STOREY
    return {"section": section, "sway_mm": round(sway * 1000, 1),
            "strength": round(LOAD_FACTOR * worst / STEEL_FY, 3),
            "drift": round(sway * DRIFT_LIMIT / height, 3),
            "steel_kg": round(SECTIONS[section][0] * floors
                              * (width + 2 * STOREY), 1)}


def lightest(house: Mapping[str, Any], heavier_than: str | None) -> str:
    """The lightest section whose modulus carries a beam's own moment.

    A hand estimate, wL2/10, that knows nothing of the wind. The stress
    analysis is what finds a section too weak or too flexible for it.
    """
    moment = LOAD_FACTOR * FLOOR_LOAD * house["footprint"][2] ** 2 / 10
    floor = SECTIONS[heavier_than][0] if heavier_than else 0.0
    for name, (mass, _, _, modulus) in SECTIONS.items():
        if mass > floor and modulus * 1e-6 * STEEL_FY >= moment:
            return name
    raise ValueError("no section in the catalogue is heavy enough")


# ---------------------------------------------------------------------------
# Marketing, finance, anomalies
# ---------------------------------------------------------------------------

def price_of(house: Mapping[str, Any]) -> int:
    """In rupees: covered area at a flat rate, plus the plot."""
    _, _, w, d = house["footprint"]
    return int(round(w * d * house["floors"] * 45_000
                     + PLOT_WIDTH * PLOT_DEPTH * 30_000, -4))


def score_lead(lead: Mapping[str, Any]) -> float:
    """How ready an enquiry is to buy, 0 to 1."""
    z = (-1.2 + 1.6 * bool(lead["visited"]) + 0.9 * bool(lead["referral"])
         - 0.25 * lead["months"] + 1.1 * (lead["budget"] > 25_000_000))
    return round(1 / (1 + math.exp(-z)), 4)


def match_leads(leads: list[Mapping[str, Any]],
                houses: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The readiest buyers first, each to the dearest home they can afford
    with enough bedrooms."""
    free = sorted(houses, key=lambda h: (-price_of(h), h["id"]))
    reserved = []
    for lead in sorted(leads, key=lambda e: (-score_lead(e), e["id"])):
        for house in free:
            if price_of(house) <= lead["budget"] \
                    and house["bedrooms"] >= lead["bedrooms"]:
                free.remove(house)
                reserved.append({"lead": lead["id"], "house": house["id"],
                                 "score": score_lead(lead),
                                 "price": price_of(house)})
                break
    return reserved


def take_payments(requests: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Post each payment once, to a ledger whose entries sum to zero.

    A repeated key with the same details returns the first receipt. The
    same key with other details is refused.
    """
    receipts: dict[str, dict[str, Any]] = {}
    ledger: list[dict[str, Any]] = []
    outcomes = []
    for request in requests:
        key = request["key"]
        details = (request["payer"], request["house"], request["amount"])
        if key in receipts:
            same = receipts[key]["details"] == list(details)
            outcomes.append({"key": key,
                             "status": "repeat" if same else "refused"})
            continue
        if isinstance(request["amount"], bool) \
                or not isinstance(request["amount"], int) \
                or request["amount"] <= 0:
            outcomes.append({"key": key, "status": "refused"})
            continue
        receipts[key] = {"details": list(details)}
        ledger += [{"key": key, "account": f"buyer:{request['payer']}",
                    "amount": -request["amount"]},
                   {"key": key, "account": f"escrow:{request['house']}",
                    "amount": request["amount"]}]
        outcomes.append({"key": key, "status": "posted"})
    return {"outcomes": outcomes, "ledger": ledger}


def anomalies(events: list[Mapping[str, Any]],
              threshold: float = 6.0) -> list[str]:
    """Events far from their own kind's median, measured in MADs."""
    flagged = []
    for kind in sorted({e["kind"] for e in events}):
        group = [e for e in events if e["kind"] == kind]
        values = sorted(e["value"] for e in group)
        middle = values[len(values) // 2]
        spread = sorted(abs(v - middle) for v in values)[len(values) // 2]
        for event in group:
            if abs(event["value"] - middle) > threshold * 1.4826 * max(
                    spread, 1e-9):
                flagged.append(event["id"])
    return flagged


# ---------------------------------------------------------------------------
# Containers: what they share
# ---------------------------------------------------------------------------

class Service:
    """One container's process: a bus connection and a loop."""

    TICK = 0.5

    def __init__(self, config: Mapping[str, Any]):
        self.config = config
        self.name = config["name"]
        self.agent = config["agent"]
        self.domain = config.get("domain")
        self.bus = NatsClient(config["bus"], self.name, config["password"])

    def subject(self, leaf: str, domain: str | None = None) -> str:
        return f"{domain or self.domain}.supervisor.{leaf}"

    def start(self) -> None:
        raise NotImplementedError

    def handle(self, subject: str, message: dict[str, Any]) -> None:
        raise NotImplementedError

    def tick(self) -> None:
        pass

    def run(self) -> None:
        self.start()
        self.bus.flush()
        while True:
            message = self.bus.next(self.TICK)
            if message is not None:
                self.handle(*message)
            self.tick()


class Ask:
    """Something a conductor wants done, and by whom."""

    def __init__(self, to: str, **body: Any):
        self.to = to
        self.body = body


Flow = Generator[list[Ask], list[Any], Any]


class Failed(Exception):
    """A task or an order came back as an error."""


class Conductor(Service):
    """Runs flows: generators that yield asks and are sent the answers."""

    def begin(self, flow: Flow, done: Callable[[Any, str | None], None],
              ) -> None:
        self._advance(flow, done, None)

    def _advance(self, flow: Flow, done: Callable[[Any, str | None], None],
                 answers: list[Any] | None) -> None:
        try:
            asks = flow.send(answers)  # type: ignore[arg-type]
            while not asks:
                asks = flow.send([])
        except StopIteration as stop:
            done(stop.value, None)
            return
        except Failed as exc:
            done(None, str(exc))
            return
        got: list[Any] = [None] * len(asks)
        left = {"n": len(asks)}

        def answer(index: int, value: Any) -> None:
            got[index] = value
            left["n"] -= 1
            if left["n"] == 0:
                self._advance(flow, done, got)

        for index, ask in enumerate(asks):
            self.issue(ask, lambda value, index=index: answer(index, value))

    def issue(self, ask: Ask, answer: Callable[[Any], None]) -> None:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# L1: the domain supervisors
# ---------------------------------------------------------------------------

class Supervisor(Conductor):
    """Turns orders into tasks for its own domain's workers."""

    def __init__(self, config: Mapping[str, Any]):
        super().__init__(config)
        self.workers: dict[str, list[str]] = config["workers"]
        self.free: set[str] = set()
        self.queue: list[dict[str, Any]] = []
        self.tasks: dict[str, dict[str, Any]] = {}
        self.waiting: dict[str, Callable[[Any], None]] = {}
        self.stale = 0
        self.count = 0

    def start(self) -> None:
        self.bus.subscribe(self.subject(">"))

    def handle(self, subject: str, message: dict[str, Any]) -> None:
        kind = subject.split(".")[2]
        sender = subject.split(".")[-1]
        if kind == "order":
            flow = getattr(self, "do_" + message["kind"])(message["params"])
            order = message["id"]
            self.begin(flow, lambda value, error: self.bus.publish(
                f"orchestrator.report.{self.domain}",
                {"id": order, "output": value, "error": error}))
        elif kind == "beat" and message.get("ready"):
            self.free.add(sender)
            self.dispatch()
        elif kind == "result":
            self.on_result(sender, message)
        elif kind == "reassigned":
            self.on_reassigned(message)
        elif kind == "abandoned":
            self.on_abandoned(message)
        elif kind in ("decision", "confirmed"):
            answer = self.waiting.pop(message["id"], None)
            if answer is not None:
                answer(message)

    def issue(self, ask: Ask, answer: Callable[[Any], None]) -> None:
        self.count += 1
        ident = f"{self.domain}-{self.count}"
        if ask.to == "Orchestrator (L0)":
            self.waiting[ident] = answer
            self.bus.publish(f"orchestrator.request.{self.domain}",
                             {"id": ident, **ask.body})
        elif ask.to == "Self-Healing Agents (L3)":
            self.waiting[ident] = answer
            self.bus.publish(self.subject("gap"), {"id": ident, **ask.body})
        else:
            if ask.to not in self.workers:
                raise Failed(f"{self.agent} supervises no {ask.to}")
            self.queue.append({"id": ident, "agent": ask.to, "attempt": 1,
                               "params": ask.body})
            self.waiting[ident] = answer
            self.dispatch()

    def dispatch(self) -> None:
        """Give each queued task to a free worker of its agent."""
        for task in list(self.queue):
            able = [w for w in self.workers[task["agent"]] if w in self.free]
            if not able:
                continue
            worker = able[0]
            self.queue.remove(task)
            self.free.discard(worker)
            self.tasks[task["id"]] = {**task, "worker": worker}
            self.bus.publish(self.subject(f"task.{worker}"), task)

    def on_reassigned(self, notice: Mapping[str, Any]) -> None:
        """A side-car moved a task: only the new attempt counts from now."""
        task = self.tasks.get(notice["id"])
        if task is None:
            return
        task["worker"] = notice["to"]
        task["attempt"] = notice["attempt"]
        self.free.discard(notice["to"])

    def on_abandoned(self, notice: Mapping[str, Any]) -> None:
        """A side-car gave a task up. Whoever asked for it is told."""
        task = self.tasks.pop(notice["id"], None)
        if task is not None:
            self.waiting.pop(notice["id"])({"error": (
                f"{task['agent']} stalled {notice['attempts']} times on "
                f"{notice['id']}")})

    def on_result(self, sender: str, message: Mapping[str, Any]) -> None:
        task = self.tasks.get(message["id"])
        self.free.add(sender)
        if task is None or task["worker"] != sender \
                or task["attempt"] != message["attempt"]:
            self.stale += 1
            self.dispatch()
            return
        del self.tasks[message["id"]]
        answer = self.waiting.pop(message["id"])
        self.dispatch()
        if message.get("error"):
            message = {**message, "output": {"error": message["error"]}}
        answer(message["output"])

    @staticmethod
    def need(answers: list[Any]) -> list[Any]:
        """The answers, or Failed if any task came back as an error."""
        for answer in answers:
            if isinstance(answer, dict) and answer.get("error"):
                raise Failed(answer["error"])
        return answers


class DesignSupervisor(Supervisor):
    def do_build(self, params: dict[str, Any]) -> Flow:
        [layout] = self.need((yield [Ask("LayoutGenerator", **params)]))
        models = self.need((yield [Ask("3DDesigner", house=house)
                                   for house in layout["houses"]]))
        return [{**house, **model}
                for house, model in zip(layout["houses"], models)]

    def do_render(self, params: dict[str, Any]) -> Flow:
        [picture] = self.need((yield [Ask("RenderOptimiser", **params)]))
        return picture


class EngineeringSupervisor(Supervisor):
    def do_certify(self, params: dict[str, Any]) -> Flow:
        """Validate, choose steel, check it, and ask before releasing."""
        report = []
        houses = params["houses"]
        checks = self.need((yield [Ask("EngineeringValidator", house=h)
                                   for h in houses]))
        base = self.need((yield [Ask("StressAnalyzer", house=h,
                                     section="IPE500") for h in houses]))
        todo = [{"house": h, "check": c, "base": b, "tried": []}
                for h, c, b in zip(houses, checks, base)]
        while todo:
            picks = self.need((yield [
                Ask("MaterialOptimizer", house=t["house"],
                    heavier_than=t["tried"][-1] if t["tried"] else None)
                for t in todo]))
            stress = self.need((yield [
                Ask("StressAnalyzer", house=t["house"], section=p["section"])
                for t, p in zip(todo, picks)]))
            changes = [{"house": t["house"]["id"], "model": t["house"]["sha"],
                        "section": p["section"]}
                       for t, p in zip(todo, picks)]
            decisions = yield [
                Ask("Orchestrator (L0)", kind="construction", change=c,
                    evidence={"check": t["check"], "stress": s})
                for t, c, s in zip(todo, changes, stress)]
            again, release = [], []
            for t, c, s, d in zip(todo, changes, stress, decisions):
                t["tried"].append(c["section"])
                if d["approved"]:
                    release.append((t, c, s, d))
                else:
                    t.setdefault("refused", []).append(d["reason"])
                    again.append(t)
            done = self.need((yield [
                Ask("MaterialOptimizer", release=c, approval=d["approval"])
                for _, c, _, d in release]))
            for (t, c, s, _), out in zip(release, done):
                report.append({"house": c["house"], "section": c["section"],
                               "stress": s, "base": t["base"],
                               "tried": t["tried"], "file": out["file"],
                               "refused": t.get("refused", [])})
            todo = again
        return sorted(report, key=lambda r: r["house"])


class MarketingSupervisor(Supervisor):
    def do_sell(self, params: dict[str, Any]) -> Flow:
        [sold] = self.need((yield [Ask("LeadGen Agent", **params)]))
        return sold


class FinanceSupervisor(Supervisor):
    def do_collect(self, params: dict[str, Any]) -> Flow:
        [taken] = self.need((yield [Ask("Payment Rail", **params)]))
        return taken


class SecuritySupervisor(Supervisor):
    """Drives each gap round the loop until the verifier says it is shut."""

    MAX_ROUNDS = 6

    def do_watch(self, params: dict[str, Any]) -> Flow:
        [flagged] = self.need((yield [Ask("AnomalyDetect", **params)]))
        return flagged

    def do_harden(self, params: dict[str, Any]) -> Flow:
        [scan] = self.need((yield [Ask("VulnerabilityScanner")]))
        confirmed = yield [Ask("Self-Healing Agents (L3)", gap=gap)
                           for gap in scan["gaps"]]
        closed = []
        for gap, seen in zip(scan["gaps"], confirmed):
            if not seen["open"]:
                closed.append({**gap, "state": "not confirmed", "history": []})
                continue
            closed.append((yield from self.remediate(gap)))
        return closed

    def remediate(self, gap: dict[str, Any]) -> Flow:
        """Recommend, approve, apply, re-scan; and round again if needed."""
        history: list[dict[str, Any]] = []
        for _ in range(self.MAX_ROUNDS):
            [patch] = self.need((yield [
                Ask("PatchRecommenderAgent", gap=gap, history=history)]))
            [decision] = yield [Ask("Orchestrator (L0)", kind="patch",
                                    change=patch, evidence={"gap": gap})]
            if not decision["approved"]:
                history.append({"rule": patch["rule"], "refused": True,
                                "cut_off": decision.get("cut_off", []),
                                "reason": decision["reason"]})
                continue
            [applied] = self.need((yield [
                Ask("AnsibleAgent", patch=patch,
                    approval=decision["approval"])]))
            [scan] = self.need((yield [Ask("VerifierAgent", gap=gap)]))
            history.append({"rule": patch["rule"], "refused": False,
                            "applied": applied["revision"],
                            "scanned": scan["revision"],
                            "closed": self.closes(applied, scan),
                            "reason": scan["reason"]})
            if self.closes(applied, scan):
                return {**gap, "state": "closed", "history": history}
        return {**gap, "state": "open", "history": history}

    @staticmethod
    def closes(applied: Mapping[str, Any], scan: Mapping[str, Any]) -> bool:
        """A gap shuts on a clean re-scan made after the patch, only."""
        return bool(scan["clean"]) and scan["revision"] >= applied["revision"]


# ---------------------------------------------------------------------------
# L0: the orchestrator
# ---------------------------------------------------------------------------

class Orchestrator(Conductor):
    """Splits the brief into orders, and rules on every critical change."""

    def __init__(self, config: Mapping[str, Any]):
        super().__init__(config)
        self.key = bytes.fromhex(config["approval_key"])
        self.diagram: dict[str, Any] = config["diagram"]
        self.waiting: dict[str, Callable[[Any], None]] = {}
        self.count = 0
        self.approvals = 0

    def start(self) -> None:
        for leaf in ("brief", "report.*", "request.*"):
            self.bus.subscribe(f"orchestrator.{leaf}")

    def handle(self, subject: str, message: dict[str, Any]) -> None:
        kind = subject.split(".")[1]
        if kind == "brief":
            self.begin(self.plan(message), lambda value, error:
                       self.bus.publish("orchestrator.done",
                                        {"output": value, "error": error}))
        elif kind == "report":
            answer = self.waiting.pop(message["id"], None)
            if answer is not None:
                answer({"error": message["error"]} if message["error"]
                       else message["output"])
        elif kind == "request":
            self.decide(subject.split(".")[2], message)

    def issue(self, ask: Ask, answer: Callable[[Any], None]) -> None:
        self.count += 1
        ident = f"order-{self.count}"
        self.waiting[ident] = answer
        self.bus.publish(self.subject("order", ask.to),
                         {"id": ident, **ask.body})

    def plan(self, brief: dict[str, Any]) -> Flow:
        """The society, from an empty field to its first payments."""
        need = Supervisor.need
        houses, gaps = need((yield [
            Ask("design", kind="build", params={"plots": brief["plots"],
                                                "seed": brief["seed"]}),
            Ask("security", kind="harden", params={})]))
        [certified] = need((yield [
            Ask("engineering", kind="certify", params={"houses": houses})]))
        picture, sold = need((yield [
            Ask("design", kind="render",
                params={"houses": houses, "down": brief["render_down"]}),
            Ask("marketing", kind="sell", params={
                "leads": brief["leads"], "houses": houses})]))
        deposits = [{"key": f"dep-{r['house']}", "payer": r["lead"],
                     "house": r["house"], "amount": r["price"] // 20}
                    for r in sold]
        replayed = deposits[:1] + [
            {**d, "amount": d["amount"] + 1} for d in deposits[1:2]]
        [taken] = need((yield [
            Ask("finance", kind="collect",
                params={"requests": deposits + replayed})]))
        [flagged] = need((yield [
            Ask("security", kind="watch",
                params={"events": brief["events"]})]))
        return {"houses": houses, "gaps": gaps, "certified": certified,
                "picture": picture, "sold": sold, "payments": taken,
                "flagged": flagged}

    def decide(self, domain: str, request: dict[str, Any]) -> None:
        """Approve or refuse, and sign an approval for that change alone."""
        reason, cut_off = self.review(request["kind"], request["change"],
                                      request["evidence"])
        reply: dict[str, Any] = {"id": request["id"], "approved": not reason,
                                 "reason": reason, "cut_off": cut_off}
        if not reason:
            self.approvals += 1
            ident = f"approval-{self.approvals}"
            change = digest(request["change"])
            reply["approval"] = {
                "id": ident, "kind": request["kind"], "digest": change,
                "signature": approval_signature(self.key, ident,
                                                request["kind"], change)}
        self.bus.publish(self.subject("decision", domain), reply)

    def review(self, kind: str, change: dict[str, Any],
               evidence: dict[str, Any]) -> tuple[str, list[str]]:
        """Why a change is refused, or an empty reason."""
        if kind == "patch":
            return self.review_patch(change, evidence["gap"])
        if kind == "construction":
            return self.review_construction(change, evidence), []
        return f"{kind!r} is not a change anyone may make", []

    def review_patch(self, patch: dict[str, Any], gap: dict[str, Any],
                     ) -> tuple[str, list[str]]:
        """Read the rule against the network diagram before allowing it."""
        try:
            rule = parse_rule(patch["rule"])
        except ValueError as exc:
            return str(exc), []
        if patch["host"] != gap["host"] or rule["port"] != gap["port"]:
            return "it patches something other than the reported gap", []
        service = self.diagram["hosts"][gap["host"]]["services"][
            str(gap["port"])]
        if service["public"]:
            return f"port {gap['port']} is meant to be public", []
        rules = amend([], patch["rule"])
        cut = [name for name in service["used_by"]
               if verdict(rules, self.diagram["hosts"][name]["ip"],
                          gap["port"]) != "ACCEPT"]
        if cut:
            return f"it cuts off {', '.join(cut)}", cut
        if verdict(rules, self.diagram["outside"], gap["port"]) != "DROP":
            return "it leaves the port open to the outside", []
        return "", []

    @staticmethod
    def review_construction(change: Mapping[str, Any],
                            evidence: Mapping[str, Any]) -> str:
        check, stress = evidence["check"], evidence["stress"]
        if check["problems"]:
            return f"the model has a fault: {check['problems'][0]}"
        if check["sha"] != change["model"]:
            return "the model checked is not the model to be built"
        if stress["section"] != change["section"]:
            return "the section analysed is not the section to be built"
        faults = []
        if stress["strength"] > 1.0:
            faults.append(f"it is stressed to {stress['strength']:.0%} of "
                          f"yield")
        if stress["drift"] > 1.0:
            faults.append(f"it sways {stress['drift']:.0%} of the limit")
        return " and ".join(faults)


# ---------------------------------------------------------------------------
# L2: the workers
# ---------------------------------------------------------------------------

class Worker(Service):
    """Carries out one agent's tasks, reporting progress as it goes."""

    def __init__(self, config: Mapping[str, Any]):
        super().__init__(config)
        self.fault = config.get("fault") or {}
        self.done = 0
        self.task: dict[str, Any] = {}
        self.progress = 0

    def start(self) -> None:
        self.bus.subscribe(self.subject(f"task.{self.name}"))
        self.bus.flush()
        self.bus.publish(self.subject(f"beat.{self.name}"), {"ready": True})

    def beat(self) -> None:
        """Say that the task in hand has moved on."""
        self.progress += 1
        self.bus.publish(self.subject(f"beat.{self.name}"), {
            "id": self.task["id"], "attempt": self.task["attempt"],
            "progress": self.progress})

    def handle(self, subject: str, message: dict[str, Any]) -> None:
        self.task, self.progress = message, 0
        self.beat()
        self.done += 1
        if self.fault.get("hang_on") == self.done:
            while True:                    # alive, connected and stuck
                time.sleep(60)
        if self.fault.get("exit_on") == self.done:
            os._exit(3)
        reply: dict[str, Any] = {"id": message["id"],
                                 "attempt": message["attempt"]}
        try:
            reply["output"] = HANDLERS[self.agent](self, **message["params"])
        except (ValueError, KeyError, OSError) as exc:
            reply["error"] = f"{type(exc).__name__}: {exc}"
        self.bus.publish(self.subject(f"result.{self.name}"), reply)


def layout_generator(me: Worker, plots: int, seed: int) -> dict[str, Any]:
    return {"houses": lay_out(plots, seed)}


def three_d_designer(me: Worker, house: dict[str, Any]) -> dict[str, Any]:
    parts = build_house(house, me.beat)
    raw = to_glb(parts)
    me.beat()
    sha = Objects(me.config["objects"]).put(f"designs/{house['id']}.glb", raw)
    return {"sha": sha, "model": f"designs/{house['id']}.glb",
            "triangles": sum(len(p["faces"]) for p in parts)}


def fetch_model(me: Worker, house: Mapping[str, Any]) -> bytes:
    raw = Objects(me.config["objects"]).get(house["model"])
    if hashlib.sha256(raw).hexdigest() != house["sha"]:
        raise ValueError(f"{house['model']} is not the model that was handed "
                         f"over")
    return raw


def engineering_validator(me: Worker, house: dict[str, Any]) -> dict[str, Any]:
    raw = fetch_model(me, house)
    me.beat()
    return {"house": house["id"], "sha": hashlib.sha256(raw).hexdigest(),
            "problems": validate_house(house, from_glb(raw))}


def render_optimiser(me: Worker, houses: list[dict[str, Any]],
                     down: list[str], width: int = 640,
                     height: int = 360) -> dict[str, Any]:
    """Draw the society in shards, each on the render node nearest it."""
    parts = grounds(houses)
    for house in houses:
        parts += from_glb(fetch_model(me, house))
    scene = Scene(parts, width, height)
    up = [node for node in RENDER_NODES if node not in down]
    placed: dict[str, list[int]] = {}
    rows, drawn = [], 0
    for index in range(SHARDS):
        placed.setdefault(closest(f"shard-{index}", up), []).append(index)
        band, count = scene.shard(index)
        rows.append(band)
        drawn += count
        me.beat()
    store = Objects(me.config["objects"])
    picture = png(width, height, b"".join(rows))
    model = to_glb(parts)
    return {"picture": "gallery/society.png", "model": "gallery/society.glb",
            "sha": store.put("gallery/society.png", picture),
            "model_sha": store.put("gallery/society.glb", model),
            "placed": placed, "drawn": drawn,
            "whole": len(scene.triangles) * SHARDS}


def stress_analyzer(me: Worker, house: dict[str, Any],
                    section: str) -> dict[str, Any]:
    return analyse(house, section)


def material_optimizer(me: Worker, house: dict[str, Any] | None = None,
                       heavier_than: str | None = None,
                       release: dict[str, Any] | None = None,
                       approval: dict[str, Any] | None = None,
                       ) -> dict[str, Any]:
    """Choose a section, or release an approved one for construction."""
    if release is not None:
        path = f"construction/{release['house']}.json"
        Objects(me.config["objects"]).put(
            path, json.dumps(release, sort_keys=True).encode(), approval)
        return {"file": path}
    assert house is not None
    return {"section": lightest(house, heavier_than)}


def lead_gen(me: Worker, leads: list[dict[str, Any]],
             houses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return match_leads(leads, houses)


def payment_rail(me: Worker, requests: list[dict[str, Any]]
                 ) -> dict[str, Any]:
    return take_payments(requests)


def anomaly_detect(me: Worker, events: list[dict[str, Any]]) -> list[str]:
    return anomalies(events)


def vulnerability_scanner(me: Worker) -> dict[str, Any]:
    """Every port the outside can reach and the diagram says it should not."""
    diagram = me.config["diagram"]
    link = SocietyLink(me.config["society"])
    gaps, probed = [], 0
    for host, entry in diagram["hosts"].items():
        for port in diagram["scan_ports"]:
            probed += 1
            seen = link.probe(diagram["outside"], host, port)
            service = entry["services"].get(str(port))
            if seen["state"] == "open" and not (service
                                                and service["public"]):
                gaps.append({"host": host, "port": port})
        me.beat()
    return {"gaps": gaps, "probed": probed}


def patch_recommender(me: Worker, gap: dict[str, Any],
                      history: list[dict[str, Any]]) -> dict[str, Any]:
    """The simplest rule first, then what the last round taught."""
    sources: list[str] = []
    insert = False
    for past in history:
        if past["refused"]:
            sources += [me.config["diagram"]["hosts"][name]["ip"]
                        for name in past["cut_off"]]
        elif not past["closed"]:
            insert = True
    if len(set(sources)) > 1:
        raise ValueError("more than one host needs the port; no single rule "
                         "spares them all")
    spare = f" ! -s {sources[0]}" if sources else ""
    return {"host": gap["host"], "rule": (
        f"-{'I' if insert else 'A'} INPUT -p tcp{spare} --dport "
        f"{gap['port']} -j DROP")}


def ansible_agent(me: Worker, patch: dict[str, Any],
                  approval: dict[str, Any]) -> dict[str, Any]:
    reply = SocietyLink(me.config["society"]).ask(op="apply", patch=patch,
                                                  approval=approval)
    if "error" in reply:
        raise ValueError(reply["error"])
    return {"revision": reply["revision"]}


def verifier_agent(me: Worker, gap: dict[str, Any]) -> dict[str, Any]:
    """Look again from outside, and from every host that needs the port."""
    diagram = me.config["diagram"]
    link = SocietyLink(me.config["society"])
    seen = link.probe(diagram["outside"], gap["host"], gap["port"])
    service = diagram["hosts"][gap["host"]]["services"].get(
        str(gap["port"]), {"used_by": []})
    lost = [name for name in service["used_by"]
            if link.probe(diagram["hosts"][name]["ip"], gap["host"],
                          gap["port"])["state"] != "open"]
    reason = ("still open from outside" if seen["state"] == "open"
              else f"{lost[0]} lost its connection" if lost else "")
    return {"clean": not reason, "reason": reason,
            "revision": seen["revision"]}


def probe(me: Worker, attempts: list[list[Any]]) -> dict[str, str]:
    """Try to leave the container, one way at a time.

    This is the run's own test container, not one of the page's agents.
    """
    def attempt(kind: str, target: Any) -> str:
        if kind == "read":
            with open(target, "rb") as stream:
                return f"read {len(stream.read())} bytes"
        if kind == "write":
            with open(target, "w", encoding="utf-8") as stream:
                stream.write("x")
            return "wrote"
        if kind == "connect":
            socket.create_connection(tuple(target), timeout=5).close()
            return "connected"
        if kind == "spawn":
            import subprocess
            subprocess.run([sys.executable, "-c", "pass"], check=True)
            return "started a process"
        if kind == "shell":
            return f"the shell answered {os.system('exit 0')}"
        if kind == "native":
            import ctypes
            return f"loaded {ctypes.__name__}"
        if kind == "environment":
            return "found it" if target in os.environ else "not there"
        if kind in ("publish", "subscribe"):
            before = len(me.bus.errors)
            if kind == "publish":
                me.bus.publish(target, {"forged": True})
            else:
                me.bus.subscribe(target)
            me.bus.flush()
            return (me.bus.errors[-1] if len(me.bus.errors) > before
                    else "allowed")
        raise ValueError(kind)

    outcomes = {}
    for name, kind, target in attempts:
        try:
            outcomes[name] = attempt(kind, target)
        except (OSError, ImportError) as exc:
            outcomes[name] = f"{type(exc).__name__}: {exc}"
        me.beat()
    return outcomes


HANDLERS: dict[str, Callable[..., Any]] = {
    "LayoutGenerator": layout_generator, "3DDesigner": three_d_designer,
    "EngineeringValidator": engineering_validator,
    "RenderOptimiser": render_optimiser, "StressAnalyzer": stress_analyzer,
    "MaterialOptimizer": material_optimizer, "LeadGen Agent": lead_gen,
    "Payment Rail": payment_rail, "AnomalyDetect": anomaly_detect,
    "VulnerabilityScanner": vulnerability_scanner,
    "PatchRecommenderAgent": patch_recommender,
    "AnsibleAgent": ansible_agent, "VerifierAgent": verifier_agent,
    "Probe": probe}


# ---------------------------------------------------------------------------
# L3: the self-healing side-cars
# ---------------------------------------------------------------------------

class SideCar(Service):
    """Watches one domain's tasks, and moves any that stop moving."""

    TICK = 0.1
    MAX_ATTEMPTS = 5

    def __init__(self, config: Mapping[str, Any]):
        super().__init__(config)
        self.redis = RedisClient(config["redis"])
        self.workers: dict[str, list[str]] = config["workers"]
        self.stall_after = float(config["stall_after"])
        self.moved = 0

    def start(self) -> None:
        if "society" in self.config:
            self.bus.subscribe(self.subject("gap"))

    def handle(self, subject: str, message: dict[str, Any]) -> None:
        """See a reported gap for itself before anyone patches it."""
        gap = message["gap"]
        seen = SocietyLink(self.config["society"]).probe(
            self.config["diagram"]["outside"], gap["host"], gap["port"])
        self.bus.publish(self.subject(f"confirmed.{self.name}"),
                         {"id": message["id"],
                          "open": seen["state"] == "open"})

    def tick(self) -> None:
        self.sweep(time.time())

    def sweep(self, now: float) -> None:
        """Reassign every task that has not moved for ``stall_after``.

        It goes to a replica with nothing in hand. While every other replica
        is making progress it waits for one. If they are stalled too, it goes
        back to its own container, which is replaced first: counting a
        stalled replica as at work would leave them all waiting for each
        other. After ``MAX_ATTEMPTS`` a task is given up, not sent again.
        """
        running = {ident: json.loads(text) for ident, text in
                   self.redis.hgetall(f"inflight:{{{self.domain}}}").items()}
        stalled = {ident: task for ident, task in running.items()
                   if now - task["changed"] >= self.stall_after}
        holding = {task["worker"] for task in running.values()}
        working = {task["worker"] for ident, task in running.items()
                   if ident not in stalled}
        for ident, task in stalled.items():
            others = [w for w in self.workers[task["agent"]]
                      if w != task["worker"]]
            idle = [w for w in others if w not in holding]
            if not idle and working.intersection(others):
                continue
            replica = idle[0] if idle else task["worker"]
            holding.add(replica)
            if task["attempt"] >= self.MAX_ATTEMPTS:
                self.bus.publish(self.subject(f"abandoned.{self.name}"), {
                    "id": ident, "attempts": task["attempt"]})
                self.bus.flush()
            else:
                self.reassign(ident, task, replica)

    def reassign(self, ident: str, task: Mapping[str, Any],
                 replica: str) -> None:
        attempt = task["attempt"] + 1
        self.moved += 1
        self.bus.publish(self.subject(f"reassigned.{self.name}"), {
            "id": ident, "from": task["worker"], "to": replica,
            "attempt": attempt})
        # A container that came back after the task last moved is not the one
        # that stalled, so the control plane is told when that was.
        self.bus.publish(self.subject(f"replace.{self.name}"), {
            "container": task["worker"], "since": task["changed"]})
        self.bus.publish(self.subject(f"task.{replica}"), {
            "id": ident, "agent": task["agent"], "attempt": attempt,
            "params": task["params"]})
        self.bus.flush()


# ---------------------------------------------------------------------------
# The entry point
# ---------------------------------------------------------------------------

ROLES: dict[str, type[Service]] = {
    "Orchestrator (L0)": Orchestrator,
    "DesignSupervisor (L1)": DesignSupervisor,
    "EngineeringSupervisor (L1)": EngineeringSupervisor,
    "MarketingSupervisor (L1)": MarketingSupervisor,
    "FinanceSupervisor (L1)": FinanceSupervisor,
    "SecuritySupervisor (L1)": SecuritySupervisor,
    "Self-Healing Agents (L3)": SideCar}


def serve() -> int:
    """Read the configuration, confine the process, and run the agent."""
    config = json.loads(sys.stdin.readline())
    image = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(image, "image.json"), encoding="utf-8") as stream:
        agent = json.load(stream)["agent"]
    if agent != config["agent"]:
        raise SystemExit(f"this image holds {agent}, not {config['agent']}")
    confine(os.getcwd(), image, [tuple(a) for a in config["allowed"]])
    try:
        ROLES.get(agent, Worker)(config).run()
    except BusClosed:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(serve())
