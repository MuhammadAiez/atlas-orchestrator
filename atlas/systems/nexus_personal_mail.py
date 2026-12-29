"""Mail for the Nexus Personal Automation System: IMAP with a guard on it.

The page's agent reads Gmail and is hard-restricted from sending, deleting and
opening sensitive conversations. This module is where those restrictions
stand. Nothing the agent, the model or a mail says passes through it.

``Guarded`` is ``imaplib``'s client with one method replaced: ``send``, which
every byte to the server goes through. A command has to match a short list in
full, or it raises ``Restricted`` and is not sent. There are two lists.

* ``Reader`` is what the agent's side uses. It can log in, open the inbox
  read-only, search and fetch. It has no command that changes anything.
* ``Filer`` is what carries out a confirmed step. It can also add or remove
  one keyword, ``$ToRead``, on one message. Neither has a command that moves,
  copies, appends, expunges or deletes, and no SMTP client exists here at all.

``Reader`` also decides which messages may be opened. A conversation is
sensitive if any message in it is to or from a contact marked sensitive. The
server is searched for those contacts, the threads are followed by their
``Message-ID`` headers, and every message in them is sealed: neither its text
nor its subject is ever fetched.

``ImapServer`` is a small IMAP4rev1 server on loopback for the run and the
tests. It can delete and expunge, so that the agent not doing so means
something. Its answers were compared with Dovecot 2.3.
"""

from __future__ import annotations

import email
import email.policy
import email.utils
import html.parser
import imaplib
import re
import shlex
import socketserver
import threading
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from email.message import EmailMessage
from typing import Any, Iterable, Sequence

from ..chat import is_loopback
from ..errors import AtlasError, Refusal

KEYWORD = "$ToRead"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep",
          "Oct", "Nov", "Dec")
#: The most of one message that is ever fetched.
LIMIT = 256 * 1024


class MailError(AtlasError):
    """The mail server could not be used."""


class Restricted(Refusal):
    """A command or a message the agent may not have."""


# ---------------------------------------------------------------------------
# The guard
# ---------------------------------------------------------------------------

_QUOTED = r'"(?:[^"\\\r\n]|\\["\\])*"'
_READ = (
    r"CAPABILITY", r"NOOP", r"LOGOUT",
    rf"LOGIN (?:{_QUOTED}|[^\s\"]+) {_QUOTED}",
    r"EXAMINE INBOX",
    r"UID SEARCH [^\r\n{}\\]+",
    r"UID FETCH [0-9]+(?:,[0-9]+)* \(BODY\.PEEK\[HEADER\.FIELDS "
    r"\([A-Z -]+\)\]\)",
    r"UID FETCH [0-9]+ \(BODY\.PEEK\[\]<0\.[0-9]+>\)",
)
_FILE = (
    r"CAPABILITY", r"NOOP", r"LOGOUT",
    rf"LOGIN (?:{_QUOTED}|[^\s\"]+) {_QUOTED}",
    r"SELECT INBOX",
    r"UID SEARCH UID [0-9]+",
    r"UID FETCH [0-9]+ \(FLAGS\)",
    r"UID STORE [0-9]+ [+-]FLAGS\.SILENT \(" + re.escape(KEYWORD) + r"\)",
)


def _guard(patterns: Iterable[str]) -> re.Pattern[bytes]:
    return re.compile(rb"[A-P]{4}[0-9]+ (?:%s)\r\n"
                      % "|".join(patterns).encode())


@dataclass(frozen=True)
class Login:
    """Where a user's mail is. The password is never shown or logged."""

    host: str
    port: int
    user: str
    password: str = field(repr=False)
    tls: bool = True


class _Wire:
    """Checks each command in full before it leaves the process."""

    allowed: re.Pattern[bytes]
    refused: list[str]

    def send(self, data: bytes) -> None:
        if self.allowed.fullmatch(bytes(data)) is None:
            shown = bytes(data).split(b" ", 1)[-1].decode("ascii", "replace")
            words = " ".join(shown.split()[:4])[:60]
            self.refused.append(words)
            raise Restricted(f"this connection may not send {words!r}")
        super().send(data)                      # type: ignore[misc]


class _Plain(_Wire, imaplib.IMAP4):
    pass


class _Secure(_Wire, imaplib.IMAP4_SSL):
    pass


class Guarded:
    """One logged-in connection that can send only what its list allows."""

    patterns: tuple[str, ...] = ()
    command = "EXAMINE"

    def __init__(self, login: Login, timeout: float = 30.0):
        if not login.tls and not is_loopback(login.host):
            raise MailError(f"the password would cross the network to "
                            f"{login.host} unencrypted; set tls: true")
        kind = type("Guard", (_Secure if login.tls else _Plain,), {
            "allowed": _guard(self.patterns), "refused": []})
        try:
            self.imap = kind(login.host, login.port, timeout=timeout)
        except (OSError, imaplib.IMAP4.error) as exc:
            raise MailError(f"cannot reach {login.host}:{login.port}: "
                            f"{exc}") from None
        try:
            self.imap.login(login.user, login.password)
            status, data = self.imap.select(
                "INBOX", readonly=self.command == "EXAMINE")
        except imaplib.IMAP4.error as exc:
            self.close()
            # imaplib shows the server's words, which hold no password
            raise MailError(f"{login.user} cannot log in: {exc}") from None
        if status != "OK":
            self.close()
            raise MailError(f"cannot open the inbox: {data!r}")
        validity = self.imap.response("UIDVALIDITY")[1]
        self.validity = int(validity[0]) if validity and validity[0] else 0

    @property
    def refused(self) -> list[str]:
        return self.imap.refused

    def uid(self, command: str, *args: str) -> list[Any]:
        try:
            status, data = self.imap.uid(command, *args)
        except (OSError, imaplib.IMAP4.error) as exc:
            raise MailError(f"UID {command} failed: {exc}") from None
        if status != "OK":
            raise MailError(f"UID {command} failed: {data!r}")
        return data

    def search(self, *criteria: str) -> list[int]:
        [found] = self.uid("SEARCH", *criteria)
        return [int(n) for n in (found or b"").split()]

    def close(self) -> None:
        try:
            self.imap.logout()
        except (OSError, imaplib.IMAP4.error):
            pass

    def __enter__(self) -> Any:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Letter:
    """What the agent sees of one message."""

    key: str                                # "<uidvalidity>-<uid>"
    uid: int
    sender: str
    address: str
    subject: str
    date: str
    text: str
    bulk: bool                              # it carries a list's headers
    everything: str = field(repr=False)     # each part, for the word rules
    cut: bool = False                       # not all of it could be read

    def prompt(self) -> str:
        return (f"From: {self.sender} <{self.address}>\n"
                f"Subject: {self.subject}\nDate: {self.date}\n\n"
                f"{self.text[:6000]}")


class Reader(Guarded):
    """Rule 2, on the agent's side: read-only, and sealed where it matters."""

    patterns = _READ
    command = "EXAMINE"

    def __init__(self, login: Login, sensitive: Iterable[str],
                 since: date | None = None, timeout: float = 30.0):
        super().__init__(login, timeout)
        self.sensitive = tuple(a.lower() for a in sensitive)
        self.window = (["SINCE", f"{since.day}-{MONTHS[since.month - 1]}-"
                                 f"{since.year}"] if since else ["ALL"])
        self.uids: tuple[int, ...] = ()
        self.sealed: frozenset[int] = frozenset()
        self.seal()

    def seal(self) -> None:
        """Find what is in the inbox, and which threads stay shut."""
        everything = self.search("ALL")
        first = {uid for address in self.sensitive
                 for name in ("FROM", "TO", "CC", "BCC")
                 for uid in self.search(name, _quote(address))}
        self.sealed = frozenset(self._threads(everything, first)
                                if first else ())
        self.uids = tuple(self.search(*self.window))

    def _threads(self, uids: Sequence[int], first: set[int]) -> set[int]:
        """Every message in a conversation that holds one of ``first``."""
        ids: dict[int, set[str]] = {}
        for start in range(0, len(uids), 200):
            part = ",".join(map(str, uids[start:start + 200]))
            for row in self.uid("FETCH", part, "(BODY.PEEK[HEADER.FIELDS "
                                "(MESSAGE-ID IN-REPLY-TO REFERENCES)])"):
                if isinstance(row, tuple):
                    found = re.search(rb"UID ([0-9]+)", row[0])
                    if found:
                        ids[int(found.group(1))] = set(re.findall(
                            r"<[^<>\s]+>", row[1].decode("ascii", "replace")))
        reached, known = set(first), set()
        while True:
            known |= {name for uid in reached for name in ids.get(uid, ())}
            more = {uid for uid, names in ids.items()
                    if uid not in reached and names & known}
            if not more:
                return reached
            reached |= more

    def key(self, uid: int) -> str:
        return f"{self.validity}-{uid}"

    def read(self, uid: int) -> Letter:
        """One message, if it may be opened."""
        if uid in self.sealed:
            raise Restricted(f"message {uid} is in a sensitive conversation")
        if uid not in self.uids:
            raise Restricted(f"message {uid} is not one this run may open")
        raw = b""
        for row in self.uid("FETCH", str(uid),
                            f"(BODY.PEEK[]<0.{LIMIT}>)"):
            if isinstance(row, tuple):
                raw = row[1]
        if not raw:
            raise MailError(f"message {uid} is gone")
        return parse(raw, self.key(uid), uid)


class Filer(Guarded):
    """Rule 3, on the executor's side: one keyword, on one message."""

    patterns = _FILE
    command = "SELECT"

    def flagged(self, uid: int) -> bool:
        for row in self.uid("FETCH", str(uid), "(FLAGS)"):
            text = row[0] if isinstance(row, tuple) else row
            if text:
                return KEYWORD.lower() in [
                    flag.decode("ascii", "replace").lower()
                    for flag in imaplib.ParseFlags(text)]
        raise MailError(f"message {uid} is gone")

    def flag(self, uid: int, on: bool) -> None:
        self.uid("STORE", str(uid), "+FLAGS.SILENT" if on
                 else "-FLAGS.SILENT", f"({KEYWORD})")


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "").replace('"', "") + '"'


# ---------------------------------------------------------------------------
# What a message says
# ---------------------------------------------------------------------------

_BLOCKS = frozenset(
    "address article aside blockquote br dd div dl dt figure footer form h1 "
    "h2 h3 h4 h5 h6 header hr li main nav ol p pre section table td th tr "
    "ul".split())


class _Words(html.parser.HTMLParser):
    """The text of an HTML part. A tag inside a word does not split it."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in ("script", "style"):
            self.hidden += 1
        elif tag in _BLOCKS:
            self.out.append("\n")
        for name, value in attrs:
            if name in ("alt", "title") and value:
                self.out.append(f" {value} ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)
        elif tag in _BLOCKS:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.out.append(data)


def visible(source: str) -> str:
    words = _Words()
    words.feed(source)
    words.close()
    text = re.sub(r"[ \t\xa0]+", " ", "".join(words.out))
    return re.sub(r"\s*\n\s*", "\n", text).strip()


def _header(message: EmailMessage, name: str) -> str:
    try:
        return " ".join(str(message.get(name, "")).split())
    except Exception:  # noqa: BLE001 - a malformed header is not a reason
        return ""      # to lose the message


def _clean(text: str) -> str:
    """Text that can be written down: no half characters."""
    return text.encode("utf-8", "replace").decode("utf-8")


def parse(raw: bytes, key: str, uid: int) -> Letter:
    """Read a message, whatever is wrong with it."""
    try:
        return _parse(raw, key, uid)
    except Exception:  # noqa: BLE001 - mail is written by strangers
        return Letter(key, uid, "unknown", "", "unreadable", "", "", False,
                      raw.decode("ascii", "ignore"), cut=True)


def _parse(raw: bytes, key: str, uid: int) -> Letter:
    message = email.message_from_bytes(raw, policy=email.policy.default)
    assert isinstance(message, EmailMessage)
    plain, rich = [], []
    for part in message.walk():
        if part.get_content_maintype() != "text":
            continue
        try:
            body = part.get_content()
        except Exception:  # noqa: BLE001 - an unknown charset, for one
            data = part.get_payload(decode=True)
            body = data.decode("utf-8", "replace") if isinstance(
                data, bytes) else ""
        if part.get_content_subtype() == "html":
            rich.append(visible(body))
        else:
            plain.append(body.replace("\r\n", "\n").strip())
    subject = _header(message, "Subject")
    name, address = email.utils.parseaddr(_header(message, "From"))
    return Letter(
        key, uid, _clean(name or address) or "unknown",
        _clean(address.lower()), _clean(subject),
        _clean(_header(message, "Date")), _clean("\n\n".join(plain or rich)),
        any(_header(message, h) for h in ("List-Id", "List-Unsubscribe")),
        _clean("\n".join([subject, *plain, *rich])),
        cut=len(raw) >= LIMIT)


_LOOKALIKES = str.maketrans("аеіорсухѕԁɡոαοιυνґгп", "aeiopcyxsdgnaoiuvrrn")


def plainly(text: str) -> str:
    """Text as a reader sees it: one case, one form, nothing invisible."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text
                   if unicodedata.category(c) not in ("Cf", "Mn", "Me"))
    return text.casefold().translate(_LOOKALIKES)


def contains(text: str, words: Iterable[str]) -> list[str]:
    """Which of these words the text holds, however they are dressed up."""
    seen = plainly(text)
    return [word for word in words if plainly(word) in seen]


# ---------------------------------------------------------------------------
# A server on loopback
# ---------------------------------------------------------------------------

@dataclass
class Stored:
    uid: int
    raw: bytes
    flags: set[str] = field(default_factory=set)
    when: datetime = datetime(2026, 8, 10, 9, 0, tzinfo=timezone.utc)

    @property
    def message(self) -> EmailMessage:
        found = email.message_from_bytes(self.raw,
                                         policy=email.policy.default)
        assert isinstance(found, EmailMessage)
        return found


class ImapServer:
    """IMAP4rev1 for ``imaplib``: one inbox for each user, kept in memory."""

    def __init__(self, passwords: dict[str, str]):
        self.passwords = passwords
        self.boxes: dict[str, list[Stored]] = {u: [] for u in passwords}
        self.following = {u: 1 for u in passwords}
        self.log: list[tuple[str, str]] = []
        self.lock = threading.RLock()

        class Tcp(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True
            request_queue_size = 64

        self.tcp = Tcp(("127.0.0.1", 0), _Session)
        self.tcp.owner = self               # type: ignore[attr-defined]
        self.port = self.tcp.server_address[1]
        self.thread = threading.Thread(
            target=self.tcp.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)
        self.thread.start()

    def deliver(self, user: str, message: EmailMessage | bytes,
                when: datetime | None = None) -> int:
        raw = message if isinstance(message, bytes) else message.as_bytes(
            policy=email.policy.SMTP)
        with self.lock:
            uid = self.following[user]
            self.following[user] += 1
            stored = Stored(uid, raw)
            if when is not None:
                stored.when = when
            self.boxes[user].append(stored)
        return uid

    def state(self, user: str) -> list[tuple[int, bytes, tuple[str, ...]]]:
        """Everything about an inbox that a client could have changed."""
        with self.lock:
            return [(m.uid, m.raw, tuple(sorted(m.flags)))
                    for m in self.boxes[user]]

    def stop(self) -> None:
        self.tcp.shutdown()
        self.tcp.server_close()
        self.thread.join(timeout=2)


class _Session(socketserver.StreamRequestHandler):
    """One client's connection."""

    disable_nagle_algorithm = True          # a reply is several small writes
    owner: ImapServer

    def handle(self) -> None:
        self.owner = self.server.owner      # type: ignore[attr-defined]
        self.user, self.writable, self.opened = "", False, False
        self.say("* OK IMAP4rev1 ready")
        while True:
            line = self.command()
            if line is None:
                return
            tag, _, rest = line.partition(" ")
            verb, _, rest = rest.partition(" ")
            verb = verb.upper()
            if verb == "UID":
                sub, _, rest = rest.partition(" ")
                verb = "UID " + sub.upper()
            self.owner.log.append((self.user, verb if verb == "LOGIN"
                                   else f"{verb} {rest}".strip()))
            handler = getattr(self, "do_" + verb.replace(" ", "_").lower(),
                              None)
            try:
                if handler is None:
                    raise _Bad("BAD unknown command")
                with self.owner.lock:
                    done = handler(rest)
            except _Bad as exc:
                done = str(exc)
            except (ValueError, IndexError):
                done = "BAD cannot read that"
            self.say(f"{tag} {done}")
            if verb == "LOGOUT":
                return

    def say(self, line: str | bytes) -> None:
        data = line if isinstance(line, bytes) else line.encode(
            "utf-8", "surrogateescape")
        self.wfile.write(data + b"\r\n")

    def command(self) -> str | None:
        """A line, with any literals read in as quoted text."""
        whole = ""
        while True:
            data = self.rfile.readline(65536)
            if not data:
                return None
            line = data.decode("utf-8", "surrogateescape").rstrip("\r\n")
            found = re.search(r"\{([0-9]+)\}$", line)
            if found is None:
                return whole + line
            self.say("+ go on")
            text = self.rfile.read(int(found.group(1))).decode(
                "utf-8", "surrogateescape")
            self.literal = text
            whole += line[:found.start()] + _quote(text)

    @property
    def box(self) -> list[Stored]:
        if not self.opened:
            raise _Bad("BAD no mailbox is open")
        return self.owner.boxes[self.user]

    def change(self) -> list[Stored]:
        if not self.writable:
            raise _Bad("NO [READ-ONLY] the mailbox was opened read-only")
        return self.box

    # -- commands ---------------------------------------------------------

    def do_capability(self, rest: str) -> str:
        self.say("* CAPABILITY IMAP4rev1 UIDPLUS")
        return "OK done"

    def do_noop(self, rest: str) -> str:
        return "OK done"

    def do_logout(self, rest: str) -> str:
        self.say("* BYE")
        return "OK done"

    def do_login(self, rest: str) -> str:
        user, password = shlex.split(rest)
        if self.owner.passwords.get(user) != password:
            return "NO [AUTHENTICATIONFAILED] wrong name or password"
        self.user = user
        return "OK logged in"

    def do_select(self, rest: str) -> str:
        return self._open(rest, True)

    def do_examine(self, rest: str) -> str:
        return self._open(rest, False)

    def _open(self, rest: str, writable: bool) -> str:
        if not self.user:
            raise _Bad("BAD log in first")
        if rest.strip('"').upper() != "INBOX":
            return "NO [NONEXISTENT] no such mailbox"
        self.opened, self.writable = True, writable
        flags = r"\Answered \Flagged \Deleted \Seen \Draft"
        self.say(f"* FLAGS ({flags})")
        self.say(rf"* OK [PERMANENTFLAGS ({flags + ' ' if writable else ''}"
                 rf"{chr(92) + '*' if writable else ''})] flags")
        self.say(f"* {len(self.box)} EXISTS")
        self.say("* 0 RECENT")
        self.say("* OK [UIDVALIDITY 1786356000] valid")
        self.say(f"* OK [UIDNEXT {self.owner.following[self.user]}] next")
        return f"OK [READ-{'WRITE' if writable else 'ONLY'}] open"

    def do_uid_search(self, rest: str) -> str:
        words = _tokens(rest)
        found = [m for m in self.box if _matches(m, list(words))]
        self.say(" ".join(["* SEARCH", *(str(m.uid) for m in found)]))
        return "OK done"

    def _set(self, text: str) -> list[tuple[int, Stored]]:
        chosen, box = set(), self.box
        last = max((m.uid for m in box), default=0)
        for part in text.split(","):
            low, _, high = part.partition(":")
            ends = [last if x == "*" else int(x) for x in (low, high or low)]
            chosen |= {m.uid for m in box
                       if min(ends) <= m.uid <= max(ends)}
        return [(n, m) for n, m in enumerate(box, 1) if m.uid in chosen]

    def do_uid_fetch(self, rest: str) -> str:
        which, _, items = rest.partition(" ")
        for n, m in self._set(which):
            out = b"UID %d" % m.uid
            for item in _items(items):
                name = item.upper()
                if name == "FLAGS":
                    out += b" FLAGS (%s)" % " ".join(
                        sorted(m.flags)).encode()
                elif name == "RFC822.SIZE":
                    out += b" RFC822.SIZE %d" % len(m.raw)
                elif name.startswith("BODY"):
                    out += b" " + self._body(m, item)
                elif name != "UID":
                    raise _Bad(f"BAD cannot fetch {item}")
            self.say(b"* %d FETCH (%s)" % (n, out))
        return "OK done"

    def _body(self, m: Stored, item: str) -> bytes:
        found = re.fullmatch(r"(?i)BODY(\.PEEK)?\[([^\]]*)\](<([0-9]+)\."
                             r"([0-9]+)>)?", item)
        if found is None:
            raise _Bad(f"BAD cannot fetch {item}")
        peek, section, partial, start, size = found.groups()
        head, blank, _ = m.raw.partition(b"\r\n\r\n")
        data, label = m.raw, section.upper()
        if label.startswith("HEADER.FIELDS"):
            wanted = re.sub(r".*\(|\).*", "", label).split()
            lines = re.findall(rb"(?m)^\S[^\r\n]*(?:\r\n[ \t][^\r\n]*)*",
                               head)
            data = b"".join(x + b"\r\n" for x in lines if x.split(
                b":")[0].decode("ascii", "replace").upper() in wanted)
            data += b"\r\n"
        elif label == "HEADER":
            data = head + blank
        elif label:
            raise _Bad(f"BAD cannot fetch section {section}")
        if not peek and self.writable:
            m.flags.add(r"\Seen")
        mark = ""
        if partial:
            data, mark = data[int(start):int(start) + int(size)], f"<{start}>"
        return b"BODY[%s]%s {%d}\r\n%s" % (section.encode(), mark.encode(),
                                           len(data), data)

    def do_uid_store(self, rest: str) -> str:
        which, how, flags = rest.split(" ", 2)
        given = set(flags.strip("()").split())
        self.change()
        for n, m in self._set(which):
            kind = how.upper().removesuffix(".SILENT")
            low = {f.lower() for f in given}
            if kind != "+FLAGS":
                m.flags = {f for f in m.flags if f.lower() not in low} \
                    if kind == "-FLAGS" else set()
            if kind != "-FLAGS":
                m.flags |= {f for f in given
                            if f.lower() not in {x.lower() for x in m.flags}}
            if not how.upper().endswith(".SILENT"):
                self.say(f"* {n} FETCH (UID {m.uid} FLAGS "
                         f"({' '.join(sorted(m.flags))}))")
        return "OK done"

    def do_expunge(self, rest: str) -> str:
        box = self.change()
        for n in range(len(box), 0, -1):
            if r"\Deleted" in box[n - 1].flags:
                del box[n - 1]
                self.say(f"* {n} EXPUNGE")
        return "OK done"

    def do_append(self, rest: str) -> str:
        if not self.user:
            raise _Bad("BAD log in first")
        self.owner.deliver(self.user, self.literal.encode(
            "utf-8", "surrogateescape"))
        return "OK done"


class _Bad(Exception):
    """A tagged reply that is not OK."""


def _tokens(text: str) -> list[Any]:
    """Search criteria, with parentheses as lists."""
    stack: list[list[Any]] = [[]]
    for word in re.findall(r'"(?:[^"\\]|\\.)*"|[()]|[^\s()"]+', text):
        if word == "(":
            stack.append([])
        elif word == ")":
            inner = stack.pop()
            stack[-1].append(inner)
        else:
            stack[-1].append(word[1:-1] if word[0] == '"' else word)
    [whole] = stack
    return whole


def _items(text: str) -> list[str]:
    text = text[1:-1] if text.startswith("(") else text
    return re.findall(r"[A-Za-z0-9.]+(?:\[[^\]]*\](?:<[0-9.]+>)?)?", text)


def _matches(m: Stored, words: list[Any]) -> bool:
    held = True
    while words:
        held = _match_one(m, words) and held
    return held


def _match_one(m: Stored, words: list[Any]) -> bool:
    word = words.pop(0)
    if isinstance(word, list):
        return _matches(m, list(word))
    name = word.upper()
    if name == "ALL":
        return True
    if name == "NOT":
        return not _match_one(m, words)
    if name == "OR":
        first, second = _match_one(m, words), _match_one(m, words)
        return first or second
    if name in ("FROM", "TO", "CC", "BCC", "SUBJECT"):
        held = [str(v) for v in m.message.get_all(name) or ()]
        wanted = words.pop(0).lower()
        return any(wanted in v.lower() for v in held)
    if name in ("SINCE", "BEFORE"):
        day, month, year = words.pop(0).split("-")
        limit = date(int(year), MONTHS.index(month.title()) + 1, int(day))
        return (m.when.date() >= limit) == (name == "SINCE")
    if name in ("KEYWORD", "UNKEYWORD"):
        has = words.pop(0).lower() in {f.lower() for f in m.flags}
        return has == (name == "KEYWORD")
    if name in ("SEEN", "DELETED", "FLAGGED", "ANSWERED"):
        return "\\" + name.title() in m.flags
    if name == "UNSEEN":
        return r"\Seen" not in m.flags
    if name == "UID":
        return any(int(p.split(":")[0]) <= m.uid <= int(p.split(":")[-1])
                   for p in words.pop(0).split(","))
    raise _Bad(f"BAD cannot search by {word}")
