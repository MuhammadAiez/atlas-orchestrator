"""A small PostgreSQL client: enough to log in and to read.

It speaks version 3 of the protocol, with SCRAM-SHA-256, MD5 and plain
passwords, over TLS or on this machine. Every statement goes through Parse,
Bind and Execute, where the server itself refuses a second statement in one
text. It has no copy, no notifications and no pool, and no way to turn a
connection that reads into one that writes.

It was written for ``sqlguard`` because this package has no dependencies. The
tests run it against a real server where one is installed.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import os
import secrets
import socket
import ssl
import stringprep
import struct
import unicodedata
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from ..chat import is_loopback
from ..errors import AtlasError

#: Errors after which the same query may well work: a lost connection, a
#: server that is starting or full, two transactions in each other's way.
PASSING = ("08", "40001", "40P01", "53300", "57P01", "57P02", "57P03")


class PostgresError(AtlasError):
    """What the server said, or that it said nothing."""

    def __init__(self, message: str, code: str = "08000"):
        self.code = code
        super().__init__(message)

    @property
    def passing(self) -> bool:
        return self.code.startswith(PASSING)


@dataclass(frozen=True)
class Address:
    host: str
    port: int
    user: str
    database: str
    password: str = field(default="", repr=False)
    #: ``verify`` checks the server's certificate, ``require`` only encrypts.
    tls: str = "verify"
    ca: str = ""

    @property
    def label(self) -> str:
        """The address without its password, for logs and messages."""
        return f"postgres://{self.user}@{self.host}:{self.port}/" \
               f"{self.database}"


def address(url: str, environ: Mapping[str, str]) -> Address:
    """An address from a URL, with what it leaves out from the environment
    variables that every PostgreSQL program reads."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port or int(environ.get("PGPORT") or 5432)
    except ValueError:
        raise AtlasError("the database's address is not a URL that can be "
                         "read") from None
    host = parts.hostname or environ.get("PGHOST") or "127.0.0.1"
    if host.startswith("/"):
        raise AtlasError("a socket's folder is not supported: name a host")
    query = dict(urllib.parse.parse_qsl(parts.query))
    unknown = set(query) - {"sslmode", "sslrootcert"}
    if unknown:
        raise AtlasError(f"the address has a setting {sorted(unknown)[0]!r} "
                         f"that is not known here")
    mode = query.get("sslmode") or environ.get("PGSSLMODE") or ""
    modes = {"": "off" if is_loopback(host) else "verify", "disable": "off",
             "require": "require", "verify-ca": "verify",
             "verify-full": "verify"}
    if mode not in modes:
        raise AtlasError(f"sslmode={mode} may go on without encryption. Use "
                         f"verify-full, require or disable")
    user = urllib.parse.unquote(parts.username or "") or environ.get(
        "PGUSER") or ""
    if not user:
        raise AtlasError("the database's address names no user")
    return Address(
        host, port, user,
        urllib.parse.unquote(parts.path.lstrip("/")) or environ.get(
            "PGDATABASE") or user,
        urllib.parse.unquote(parts.password or "") or environ.get(
            "PGPASSWORD") or "", modes[mode],
        query.get("sslrootcert") or environ.get("PGSSLROOTCERT") or "")


def prepared(password: str) -> str:
    """A password as SCRAM wants it (RFC 4013), or as it is if that fails,
    which is what the server does as well."""
    text = "".join(" " if stringprep.in_table_c12(c) else c for c in password
                   if not stringprep.in_table_b1(c))
    text = unicodedata.normalize("NFKC", text)
    banned = (stringprep.in_table_c12, stringprep.in_table_c21_c22,
              stringprep.in_table_c3, stringprep.in_table_c4,
              stringprep.in_table_c5, stringprep.in_table_c6,
              stringprep.in_table_c7, stringprep.in_table_c8,
              stringprep.in_table_c9, stringprep.in_table_a1)
    if not text or any(check(c) for c in text for check in banned):
        return password
    turned = [stringprep.in_table_d1(c) for c in text]
    if any(turned) and (any(stringprep.in_table_d2(c) for c in text)
                        or not (turned[0] and turned[-1])):
        return password
    return text


class Scram:
    """One login with SCRAM-SHA-256. The server has to prove that it knows
    the password as well."""

    def __init__(self, password: str, nonce: str | None = None):
        self.password = prepared(password).encode()
        self.nonce = nonce or base64.b64encode(
            secrets.token_bytes(18)).decode()
        self.first = f"n=,r={self.nonce}"
        self.proof = b""

    def hello(self) -> bytes:
        return ("n,," + self.first).encode()

    def answer(self, challenge: bytes) -> bytes:
        given = dict(part.split("=", 1) for part in
                     challenge.decode().split(","))
        rounds = int(given["i"])
        if not given["r"].startswith(self.nonce) \
                or len(given["r"]) <= len(self.nonce) or rounds < 4096:
            raise PostgresError("the server's login is not one to trust",
                                "28000")
        salted = hashlib.pbkdf2_hmac("sha256", self.password,
                                     base64.b64decode(given["s"]), rounds)

        def mac(key: bytes, text: bytes) -> bytes:
            return hmac.new(key, text, hashlib.sha256).digest()
        client = mac(salted, b"Client Key")
        last = f"c=biws,r={given['r']}"
        signed = ",".join((self.first, challenge.decode(), last)).encode()
        sent = mac(hashlib.sha256(client).digest(), signed)
        self.proof = mac(mac(salted, b"Server Key"), signed)
        proof = bytes(a ^ b for a, b in zip(client, sent))
        return f"{last},p={base64.b64encode(proof).decode()}".encode()

    def check(self, final: bytes) -> None:
        given = final.decode().partition("v=")[2]
        if not self.proof or not hmac.compare_digest(
                base64.b64encode(self.proof), given.encode()):
            raise PostgresError("the server could not show that it knows the "
                                "password", "28000")


@dataclass(frozen=True)
class Column:
    name: str
    #: The table and the number of the column that it was read from, or 0.
    table: int
    number: int
    kind: int


@dataclass
class Rows:
    columns: list[Column]
    rows: list[list[Any]]
    more: bool = False


def value_of(kind: int, text: str) -> Any:
    """A value as JSON can hold it. A number that a float would change stays
    text."""
    if kind == 16:
        return text == "t"
    if kind in (20, 21, 23, 26):
        return int(text)
    if kind in (700, 701, 1700):
        if text.lstrip("-").isdigit():
            return int(text)
        try:
            number = float(text)
        except ValueError:
            return text
        whole = text.rstrip("0").rstrip(".") if "." in text else text
        if repr(number) in (text, whole, whole + ".0"):
            return number
    return text


class Connection:
    """A connection on which every transaction only reads."""

    def __init__(self, where: Address, timeout: float = 15.0):
        self.where, self.timeout = where, timeout
        self.settings: dict[str, str] = {}
        self.key = b""
        self.broken = False
        self._data = b""
        try:
            self.line = self._open()
            self._login()
            # The text that was checked has to be read by the same rules.
            for setting in ("standard_conforming_strings = on",
                            "default_transaction_read_only = on",
                            "client_encoding = 'UTF8'",
                            # Its compiler is loaded even to plan a query,
                            # and that can take seconds the first time.
                            "jit = off",
                            "idle_in_transaction_session_timeout = 60000"):
                self.run(f"SET {setting}")
        except (OSError, struct.error, LookupError, ValueError) as exc:
            self.close()
            raise PostgresError(f"{where.label} cannot be reached: "
                                f"{type(exc).__name__}") from None
        except BaseException:
            self.close()
            raise

    # -- the line -----------------------------------------------------------

    def _open(self) -> socket.socket:
        self.line = line = socket.create_connection(
            (self.where.host, self.where.port), timeout=self.timeout)
        line.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if self.where.tls == "off":
            return line
        line.sendall(struct.pack("!ii", 8, 80877103))
        if line.recv(1) != b"S":
            raise PostgresError(f"{self.where.label} does not encrypt, and "
                                f"this is not on one machine. If that is "
                                f"right, add ?sslmode=disable")
        context = ssl.create_default_context(cafile=self.where.ca or None)
        if self.where.tls == "require":
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        try:
            return context.wrap_socket(line, server_hostname=self.where.host)
        except ssl.SSLCertVerificationError as exc:
            raise PostgresError(
                f"the certificate of {self.where.host} is not one to trust: "
                f"{exc.verify_message}. Name the one that signed it with "
                f"?sslrootcert=FILE", "28000") from None

    def _send(self, kind: bytes, body: bytes) -> None:
        self.line.sendall(kind + struct.pack("!i", len(body) + 4) + body)

    def _take(self, count: int) -> bytes:
        while len(self._data) < count:
            part = self.line.recv(65536)
            if not part:
                raise PostgresError("the server closed the connection")
            self._data += part
        taken, self._data = self._data[:count], self._data[count:]
        return taken

    def _next(self) -> tuple[bytes, bytes]:
        """The server's next message that is an answer."""
        while True:
            kind, size = struct.unpack("!ci", self._take(5))
            if not 4 <= size <= 256 * 1024 * 1024:
                raise PostgresError("the server does not speak PostgreSQL")
            body = self._take(size - 4)
            if kind == b"S":
                name, value = body.split(b"\0")[:2]
                self.settings[name.decode()] = value.decode()
            elif kind not in (b"N", b"A"):  # a notice is not an answer
                return kind, body

    @staticmethod
    def _error(body: bytes) -> PostgresError:
        parts = {p[:1]: p[1:].decode("utf-8", "replace")
                 for p in body.split(b"\0") if p}
        text = parts.get(b"M", "the server refused")
        if parts.get(b"H"):
            text += f" ({parts[b'H']})"
        return PostgresError(text, parts.get(b"C", "XX000"))

    def _login(self) -> None:
        where = self.where
        fields = {"user": where.user, "database": where.database,
                  "application_name": "sqlguard"}
        body = struct.pack("!i", 196608) + b"".join(
            part.encode() + b"\0" for pair in fields.items()
            for part in pair) + b"\0"
        self.line.sendall(struct.pack("!i", len(body) + 4) + body)
        scram: Scram | None = None
        while True:
            kind, body = self._next()
            if kind == b"E":
                raise self._error(body)
            if kind == b"K":
                self.key = body
            elif kind == b"Z":
                return
            elif kind == b"R":
                scram = self._prove(body, scram)
            else:
                raise PostgresError("the server does not speak PostgreSQL")

    def _prove(self, body: bytes, scram: Scram | None) -> Scram | None:
        asked, rest = struct.unpack("!i", body[:4])[0], body[4:]
        password = self.where.password
        if asked == 0:
            if scram is not None and not scram.proof:
                raise PostgresError("the server left out its proof", "28000")
            return scram
        if not password:
            raise PostgresError(f"{self.where.label} asks for a password. "
                                f"Give it in PGPASSWORD", "28P01")
        if asked == 3 and self.where.tls == "off" and not is_loopback(
                self.where.host):
            raise PostgresError("the server asks for the password in the "
                                "open", "28000")
        if asked == 3:
            self._send(b"p", password.encode() + b"\0")
        elif asked == 5:
            inner = hashlib.md5((password + self.where.user).encode())
            outer = hashlib.md5(inner.hexdigest().encode() + rest[:4])
            self._send(b"p", b"md5" + outer.hexdigest().encode() + b"\0")
        elif asked == 10:
            if b"SCRAM-SHA-256" not in rest.split(b"\0"):
                raise PostgresError("the server asks for a login that is not "
                                    "known here", "28000")
            scram = Scram(password)
            hello = scram.hello()
            self._send(b"p", b"SCRAM-SHA-256\0" + struct.pack(
                "!i", len(hello)) + hello)
        elif asked == 11 and scram is not None:
            self._send(b"p", scram.answer(rest))
        elif asked == 12 and scram is not None:
            scram.check(rest)
        else:
            raise PostgresError("the server asks for a login that is not "
                                "known here", "28000")
        return scram

    # -- asking -------------------------------------------------------------

    def run(self, sql: str, values: Sequence[Any] = (), most: int = 0,
            ) -> Rows:
        """One statement's rows. With ``most``, no more than that many are
        made, and ``more`` says whether there were others."""
        if "\0" in sql:
            raise PostgresError("a query cannot hold a null character",
                                "22021")
        bound = struct.pack("!hh", 0, len(values))
        for value in values:
            raw = None if value is None else str(value).encode()
            bound += struct.pack("!i", -1 if raw is None else len(raw)) + (
                raw or b"")
        found, error = Rows([], []), None
        try:
            for kind, body in (
                    (b"P", b"\0" + sql.encode() + b"\0" + struct.pack(
                        "!h", 0)),
                    (b"B", b"\0\0" + bound + struct.pack("!h", 0)),
                    (b"D", b"P\0"),
                    (b"E", b"\0" + struct.pack("!i", most)), (b"S", b"")):
                self._send(kind, body)
            while True:
                kind, body = self._next()
                if kind == b"Z":
                    break
                if kind == b"E":
                    error = self._error(body)
                elif kind == b"T":
                    found.columns = _columns(body)
                elif kind == b"D":
                    found.rows.append(_row(body, found.columns))
                elif kind == b"s":
                    found.more = True
        except (OSError, struct.error) as exc:
            self.broken = True
            self.cancel()
            if isinstance(exc, socket.timeout):
                raise PostgresError(f"no answer in {self.timeout:g} s",
                                    "57014") from None
            raise PostgresError(f"the connection was lost: "
                                f"{type(exc).__name__}") from None
        except PostgresError:
            self.broken = True
            raise
        if error is not None:
            raise error
        return found

    def cancel(self) -> None:
        """Ask the server to stop, on a line of its own."""
        if not self.key:
            return
        with contextlib.suppress(OSError, AtlasError):
            old, self.timeout = self.timeout, min(self.timeout, 3.0)
            kept = self.line
            try:
                line = self._open()
                line.sendall(struct.pack("!ii", 16, 80877102) + self.key)
                line.close()
            finally:
                self.line, self.timeout = kept, old

    def close(self) -> None:
        line = getattr(self, "line", None)
        if line is not None:
            with contextlib.suppress(OSError):
                line.sendall(b"X" + struct.pack("!i", 4))
            with contextlib.suppress(OSError):
                line.close()

    def __enter__(self) -> Connection:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


def _columns(body: bytes) -> list[Column]:
    count, at, found = struct.unpack("!h", body[:2])[0], 2, []
    for _ in range(count):
        end = body.index(b"\0", at)
        table, number, kind = struct.unpack("!ihi", body[end + 1:end + 11])
        found.append(Column(body[at:end].decode(), table & 0xFFFFFFFF,
                            number, kind & 0xFFFFFFFF))
        at = end + 19
    return found


def _row(body: bytes, columns: Sequence[Column]) -> list[Any]:
    at, out = 2, []
    for column in columns:
        size = struct.unpack("!i", body[at:at + 4])[0]
        at += 4
        if size < 0:
            out.append(None)
        else:
            out.append(value_of(column.kind, body[at:at + size].decode(
                "utf-8", "replace")))
            at += size
    return out


def connect(url: str, environ: Mapping[str, str] | None = None,
            timeout: float = 15.0) -> Connection:
    return Connection(address(url, os.environ if environ is None
                              else environ), timeout)
