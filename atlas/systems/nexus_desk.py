"""The desk where a project manager says yes or no: sign-in with a second
factor, a role for each person, and a page over TLS.

``SignIn`` is the part of OpenID Connect that a web application needs, which
is what Okta and Auth0 both speak: the code flow with PKCE, a state and a
nonce, and an ID token whose signature, issuer, audience, age and second
factor are all checked before anybody is let in.

``IdentityStandIn`` is such a provider on this computer, for the run and the
tests. The tests put ``SignIn`` in front of a certified one as well, where
Node's ``oidc-provider`` is installed.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import http.client
import json
import random
import secrets
import ssl
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ..chat import is_loopback
from ..errors import AtlasError, Refusal

#: Who may do what. A role that is not here may do nothing.
ROLES: dict[str, frozenset[str]] = {
    "PM": frozenset({"read", "report", "try", "decide"}),
    "PE": frozenset({"read", "report", "try"}),
    "Superintendent": frozenset({"read", "report"})}
#: How long a sign-in lasts, and how old the provider's may be.
SESSION = 8 * 3600
SKEW = 60
MULTI = {"mfa", "otp", "hwk", "swk", "sms", "fpt", "face", "phr", "phrh"}


class NotSignedIn(Refusal):
    """Nobody is let in on this."""


@dataclass(frozen=True)
class Person:
    ident: str
    name: str
    role: str


def allowed(person: Person, act: str) -> None:
    """The one place that decides what a role may do."""
    if act not in ROLES.get(person.role, frozenset()):
        raise Refusal(f"{person.name} is {person.role or 'nobody here'}, who "
                      f"may not {act}")


# ---------------------------------------------------------------------------
# RSA, as far as a token and a certificate need it
# ---------------------------------------------------------------------------

_SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    if not isinstance(text, str) or not text.isascii() or "=" in text:
        raise NotSignedIn("the token is not written as one is")
    try:
        return base64.b64decode(text + "=" * (-len(text) % 4), b"-_", True)
    except ValueError:
        raise NotSignedIn("the token is not written as one is") from None


def _padded(message: bytes, size: int) -> int:
    body = _SHA256 + hashlib.sha256(message).digest()
    return int.from_bytes(b"\0\1" + b"\xff" * (size - len(body) - 3) + b"\0"
                          + body, "big")


def signed_by(n: int, e: int, message: bytes, signature: bytes) -> bool:
    """RS256: the whole of what the signature holds is compared, so that
    nothing can be hidden in it."""
    size = (n.bit_length() + 7) // 8
    if n.bit_length() < 2048 or e < 3 or e % 2 == 0 \
            or len(signature) != size:
        return False
    return hmac.compare_digest(
        pow(int.from_bytes(signature, "big"), e, n).to_bytes(size, "big"),
        _padded(message, size).to_bytes(size, "big"))


@dataclass(frozen=True)
class RsaKey:
    n: int
    d: int
    p: int
    q: int
    e: int = 65537

    def __repr__(self) -> str:
        return "RsaKey(...)"

    def sign(self, message: bytes) -> bytes:
        size = (self.n.bit_length() + 7) // 8
        return pow(_padded(message, size), self.d, self.n).to_bytes(
            size, "big")


_SMALL = [p for p in range(3, 2000, 2)
          if all(p % q for q in range(3, int(p ** .5) + 1, 2))]


def _prime(bits: int, e: int, rng: random.Random) -> int:
    while True:
        found = rng.getrandbits(bits) | 3 << bits - 2 | 1
        if any(found % p == 0 for p in _SMALL) or found % e == 1:
            continue
        odd, twos = found - 1, 0
        while odd % 2 == 0:
            odd, twos = odd // 2, twos + 1
        for _ in range(8):
            x = pow(rng.randrange(2, found - 1), odd, found)
            if x in (1, found - 1):
                continue
            for _ in range(twos - 1):
                x = x * x % found
                if x == found - 1:
                    break
            else:
                break
        else:
            return found


def new_key(rng: random.Random | None = None) -> RsaKey:
    rng = rng or secrets.SystemRandom()
    p, q, e = _prime(1024, 65537, rng), 0, 65537
    while q in (0, p):
        q = _prime(1024, e, rng)
    return RsaKey(p * q, pow(e, -1, (p - 1) * (q - 1)), p, q, e)


def _der(tag: int, *parts: bytes) -> bytes:
    body = b"".join(parts)
    size = len(body)
    if size < 128:
        return bytes([tag, size]) + body
    length = size.to_bytes((size.bit_length() + 7) // 8, "big")
    return bytes([tag, 128 + len(length)]) + length + body


def _number(value: int) -> bytes:
    return _der(2, value.to_bytes(value.bit_length() // 8 + 1, "big"))


def _pem(kind: str, data: bytes) -> str:
    text = base64.b64encode(data).decode()
    lines = "\n".join(text[n:n + 64] for n in range(0, len(text), 64))
    return f"-----BEGIN {kind}-----\n{lines}\n-----END {kind}-----\n"


def write_certificate(folder: Path, key: RsaKey, days: int = 7,
                      now: float | None = None) -> tuple[Path, Path]:
    """A certificate for this computer alone, signed by itself, and its key:
    for the run. Anything that others reach needs a real one."""
    now = time.time() if now is None else now
    null = _der(5)
    algorithm = _der(0x30, _der(6, bytes.fromhex("2a864886f70d01010b")), null)
    rsa = _der(0x30, _der(6, bytes.fromhex("2a864886f70d010101")), null)
    name = _der(0x30, _der(0x31, _der(0x30, _der(6, b"\x55\x04\x03"),
                                      _der(0x0c, b"127.0.0.1"))))

    def when(at: float) -> bytes:
        return _der(0x18, time.strftime("%Y%m%d%H%M%SZ",
                                        time.gmtime(at)).encode())
    public = _der(0x30, _number(key.n), _number(key.e))
    extra = _der(0xa3, _der(
        0x30, _der(0x30, _der(6, b"\x55\x1d\x11"), _der(4, _der(
            0x30, _der(0x87, bytes([127, 0, 0, 1]))))),
        _der(0x30, _der(6, b"\x55\x1d\x13"), _der(1, b"\xff"), _der(
            4, _der(0x30, _der(1, b"\xff"))))))
    body = _der(
        0x30, _der(0xa0, _number(2)), _number(secrets.randbits(120) | 1),
        algorithm, name, _der(0x30, when(now - 3600),
                              when(now + days * 86400)), name,
        _der(0x30, rsa, _der(3, b"\0", public)), extra)
    whole = _der(0x30, body, algorithm, _der(3, b"\0", key.sign(body)))
    private = _der(0x30, _number(0), _number(key.n), _number(key.e),
                   _number(key.d), _number(key.p), _number(key.q),
                   _number(key.d % (key.p - 1)), _number(key.d % (key.q - 1)),
                   _number(pow(key.q, -1, key.p)))
    cert, secret = folder / "tls.pem", folder / "tls.key"
    cert.write_text(_pem("CERTIFICATE", whole), "ascii")
    secret.touch(0o600)
    secret.write_text(_pem("RSA PRIVATE " + "KEY", private), "ascii")
    return cert, secret


def server_tls(cert: Path, key: Path) -> ssl.SSLContext:
    found = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    found.minimum_version = ssl.TLSVersion.TLSv1_2
    found.load_cert_chain(cert, key)
    return found


# ---------------------------------------------------------------------------
# Sign-in
# ---------------------------------------------------------------------------

def fetch(url: str, trust: Path | None = None, body: bytes | None = None,
          headers: Mapping[str, str] | None = None, seconds: float = 30.0,
          ) -> tuple[int, Mapping[str, str], bytes]:
    """One request, without following where it is sent on to. In the clear
    only to this computer itself."""
    where = urllib.parse.urlsplit(url)
    host = where.hostname or ""
    link: http.client.HTTPConnection
    if where.scheme == "https":
        link = http.client.HTTPSConnection(
            host, where.port or 443, timeout=seconds,
            context=ssl.create_default_context(
                cafile=str(trust) if trust else None))
    elif where.scheme == "http" and is_loopback(host):
        link = http.client.HTTPConnection(host, where.port or 80,
                                          timeout=seconds)
    else:
        raise Refusal(f"{url!r} is not encrypted, and is not this computer")
    try:
        path = urllib.parse.urlunsplit(("", "", where.path or "/",
                                        where.query, ""))
        link.request("GET" if body is None else "POST", path, body,
                     dict(headers or {}))
        reply = link.getresponse()
        return reply.status, dict(reply.getheaders()), reply.read(1 << 20)
    except (OSError, http.client.HTTPException) as exc:
        raise AtlasError(f"{host} cannot be reached safely: {exc}") from None
    finally:
        link.close()


class SignIn:
    """Lets people in on the word of one provider, and only with a second
    factor."""

    def __init__(self, issuer: str, client: str, back: str,
                 secret: str = "", roles: Mapping[str, str] | None = None,
                 trust: Path | None = None, claim: str = "groups",
                 asks: str = "", clock: Callable[[], float] = time.time):
        self.issuer, self.client, self.back = issuer, client, back
        self.secret, self.trust, self.claim = secret, trust, claim
        #: Which of the provider's groups is which role here.
        self.roles = dict(roles or {r: r for r in ROLES})
        #: What asks the provider for a second factor, where it wants to be
        #: asked: Auth0 takes "http://schemas.openid.net/pape/policies/2007/
        #: 06/multi-factor".
        self.asks, self.clock = asks, clock
        self.waiting: dict[str, tuple[str, str, float]] = {}
        self.lock = threading.Lock()
        about = self._json(issuer.rstrip("/")
                           + "/.well-known/openid-configuration")
        if about.get("issuer") != issuer:
            raise AtlasError(f"{issuer} says that it is {about.get('issuer')}")
        self.about = about
        self.keys: dict[str, tuple[int, int]] = {}

    def _json(self, url: str, **more: Any) -> dict[str, Any]:
        status, _, body = fetch(url, self.trust, **more)
        try:
            found = json.loads(body)
        except ValueError:
            found = None
        if status != 200 or not isinstance(found, dict):
            why = found.get("error") if isinstance(found, dict) else ""
            raise NotSignedIn(f"the provider answered {status} {why}".strip())
        return found

    def begin(self) -> tuple[str, str]:
        """The address that the browser is sent to, and the state that this
        browser alone may come back with."""
        state, nonce, proof = (secrets.token_urlsafe(32) for _ in range(3))
        with self.lock:
            now = self.clock()
            self.waiting = {k: v for k, v in self.waiting.items()
                            if now - v[2] < 600}
            if len(self.waiting) > 1000:
                raise Refusal("too many people are signing in at once")
            self.waiting[state] = nonce, proof, now
        asked = {"response_type": "code", "client_id": self.client,
                 "redirect_uri": self.back,
                 "scope": f"openid profile {self.claim}", "state": state,
                 "nonce": nonce, "code_challenge_method": "S256",
                 "code_challenge": _b64(hashlib.sha256(
                     proof.encode()).digest())}
        if self.asks:
            asked["acr_values"] = self.asks
        return (self.about["authorization_endpoint"] + "?"
                + urllib.parse.urlencode(asked)), state

    def finish(self, given: Mapping[str, str]) -> Person:
        """Who has come back from the provider, once all of it is checked."""
        with self.lock:
            begun = self.waiting.pop(given.get("state", ""), None)
        if begun is None or self.clock() - begun[2] > 600:
            raise NotSignedIn("this sign-in was not begun here, or too long "
                              "ago")
        if "error" in given or not given.get("code"):
            raise NotSignedIn("the provider did not let them in")
        if given.get("iss", self.issuer) != self.issuer:
            raise NotSignedIn("another provider has answered")
        nonce, proof, _ = begun
        asked = {"grant_type": "authorization_code", "code": given["code"],
                 "redirect_uri": self.back, "client_id": self.client,
                 "code_verifier": proof}
        if self.secret:
            asked["client_secret"] = self.secret
        reply = self._json(
            self.about["token_endpoint"],
            body=urllib.parse.urlencode(asked).encode(), headers={
                "Content-Type": "application/x-www-form-urlencoded"})
        return self.read(str(reply.get("id_token", "")), nonce)

    def _key(self, ident: str) -> tuple[int, int]:
        if ident not in self.keys:              # new keys are looked up
            found = self._json(self.about["jwks_uri"]).get("keys", [])
            self.keys = {
                str(k.get("kid", "")): (
                    int.from_bytes(_unb64(k["n"]), "big"),
                    int.from_bytes(_unb64(k["e"]), "big"))
                for k in found if k.get("kty") == "RSA"
                and k.get("use", "sig") == "sig" and "n" in k and "e" in k}
        if ident not in self.keys:
            raise NotSignedIn("the token is signed with a key that the "
                              "provider does not have")
        return self.keys[ident]

    def read(self, token: str, nonce: str) -> Person:
        """The person in an ID token, if every part of it is right."""
        parts = token.split(".")
        if len(parts) != 3:
            raise NotSignedIn("there is no ID token")
        try:
            head, body = (json.loads(_unb64(p)) for p in parts[:2])
        except ValueError:
            raise NotSignedIn("the token cannot be read") from None
        if not isinstance(head, dict) or not isinstance(body, dict) \
                or head.get("alg") != "RS256" or "crit" in head:
            raise NotSignedIn("the token is not signed with RS256")
        n, e = self._key(str(head.get("kid", "")))
        if not signed_by(n, e, f"{parts[0]}.{parts[1]}".encode(),
                         _unb64(parts[2])):
            raise NotSignedIn("the token's signature is not the provider's")
        to, now = body.get("aud"), self.clock()
        to = to if isinstance(to, list) else [to]
        if body.get("iss") != self.issuer:
            raise NotSignedIn("the token is from another provider")
        if self.client not in to or body.get("azp", self.client) \
                != self.client or len(to) > 1 and "azp" not in body:
            raise NotSignedIn("the token was made for another application")
        times = [body.get(k) for k in ("exp", "iat")]
        if not all(isinstance(t, (int, float)) and not isinstance(t, bool)
                   for t in times):
            raise NotSignedIn("the token does not say how long it holds")
        if now > times[0] + SKEW or times[1] > now + SKEW \
                or now - times[1] > 600 + SKEW:
            raise NotSignedIn("the token is too old, or from the future")
        if not hmac.compare_digest(str(body.get("nonce", "")).encode(),
                                   nonce.encode()):
            raise NotSignedIn("the token answers another sign-in")
        if not self._twice(body):
            raise NotSignedIn("they signed in without a second factor")
        groups = body.get(self.claim) or []
        groups = [groups] if isinstance(groups, str) else groups
        role = next((r for g, r in self.roles.items()
                     if isinstance(groups, list) and g in groups), "")
        return Person(str(body.get("sub", "")), str(
            body.get("name") or body.get("sub", ""))[:80], role)

    def _twice(self, body: Mapping[str, Any]) -> bool:
        """RFC 8176: ``mfa``, or a password and something else beside it."""
        ways = body.get("amr")
        ways = set(map(str, ways)) if isinstance(ways, list) else set()
        return "mfa" in ways or "pwd" in ways and bool(ways & MULTI) \
            or bool(self.asks) and body.get("acr") == self.asks


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------

@dataclass
class Session:
    person: Person
    ends: float
    form: str = field(default_factory=lambda: secrets.token_urlsafe(24))


_PAGE = """<!DOCTYPE html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>
body{{font:17px/1.55 system-ui,sans-serif;margin:0;background:#f4f6f9;
color:#1c2430}}main{{max-width:720px;margin:40px auto;padding:28px;
background:#fff;border:1px solid #d9dee6;border-radius:12px}}
button{{font:inherit;padding:9px 20px;margin:0 8px 8px 0;border-radius:8px;
border:1px solid #275da8;background:#fff;color:#275da8}}
button.yes{{background:#275da8;color:#fff}}.soft{{color:#5d6878}}
</style><main><h1>{title}</h1>{body}</main></html>"""


class Desk:
    """The page over TLS: who has not signed in sees nothing of the plan, and
    a decision needs the form that was shown to that person."""

    def __init__(self, sign_in: SignIn | None, office: Any,
                 tls: ssl.SSLContext | None, host: str = "127.0.0.1",
                 port: int = 0, clock: Callable[[], float] = time.time):
        if tls is None and not is_loopback(host):
            raise Refusal(f"a desk that others reach at {host} needs a "
                          f"certificate")
        desk = self

        class Handler(_DeskHandler):
            pass
        Handler.desk = desk
        self.sign_in, self.office, self.clock = sign_in, office, clock
        self.sessions: dict[str, Session] = {}
        self.server = _Server((host, port), Handler)
        self.secure = tls is not None
        if tls is not None:
            self.server.socket = tls.wrap_socket(
                self.server.socket, server_side=True,
                do_handshake_on_connect=False)
        scheme = "https" if tls else "http"
        self.url = f"{scheme}://{host}:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       args=(0.05,), daemon=True)
        self.thread.start()

    @staticmethod
    def cookie(name: str, text: str) -> str:
        try:
            jar = SimpleCookie(text)
        except CookieError:
            return ""
        return jar[name].value if name in jar else ""

    def session(self, cookies: str) -> Session | None:
        key = self.cookie("desk", cookies)
        found = self.sessions.get(hashlib.sha256(key.encode()).hexdigest())
        return found if found and self.clock() < found.ends else None

    def begin(self) -> tuple[str, str]:
        """Where to sign in, and a cookie that ties it to this browser. Else
        somebody could be led to a sign-in that another person began."""
        assert self.sign_in is not None
        where, state = self.sign_in.begin()
        return where, (f"begun={state}; HttpOnly; SameSite=Lax; "
                       f"Path=/callback; Max-Age=600"
                       + "; Secure" * self.secure)

    def enter(self, person: Person) -> str:
        """A new session, and the cookie for it. Only its hash is kept."""
        key = secrets.token_urlsafe(32)
        self.sessions = {k: s for k, s in self.sessions.items()
                         if self.clock() < s.ends}
        self.sessions[hashlib.sha256(key.encode()).hexdigest()] = Session(
            person, self.clock() + SESSION)
        return (f"desk={key}; HttpOnly; SameSite=Lax; Path=/; "
                f"Max-Age={SESSION}" + "; Secure" * self.secure)

    def show(self, session: Session) -> str:
        person = session.person
        now = self.office.today(person)
        lines = "".join(f"<li>{html.escape(t)}" for t in now["changes"])
        body = (f"<p class=soft>{html.escape(person.name)}, {person.role}</p>"
                f"<p>{html.escape(now['words'])}</p><ul>{lines}</ul>")
        if now["sha256"] and "decide" in ROLES[person.role]:
            body += (
                f'<form method="post" action="/decide">'
                f'<input type="hidden" name="form" value="{session.form}">'
                f'<input type="hidden" name="sha256" value="{now["sha256"]}">'
                f'<button class="yes" name="answer" value="approve">Approve'
                f'</button><button name="answer" value="keep">Keep the plan'
                f"</button></form>")
        return _PAGE.format(title=html.escape(now["project"]), body=body)

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Somebody hung up, or speaks no TLS: nobody has to know."""


class _DeskHandler(BaseHTTPRequestHandler):
    desk: Desk
    server_version, sys_version = "Desk", ""
    timeout = 30

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _send(self, status: int, body: str = "", **headers: str) -> None:
        data = body.encode()
        self.send_response(status)
        for name, value in {
                "Content-Type": "text/html; charset=utf-8",
                "Content-Length": str(len(data)), "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; style-src "
                "'unsafe-inline'; form-action 'self'; frame-ancestors 'none'",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                **({"Strict-Transport-Security": "max-age=31536000"}
                   if self.desk.secure else {}),
                **{k.replace("_", "-"): v for k, v in headers.items()},
                "Connection": "close"}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    def _told(self, exc: Exception) -> None:
        title = "Not signed in" if isinstance(exc, NotSignedIn) else \
            "That is not possible"
        self._send(403, _PAGE.format(title=title, body="<p>" + html.escape(
            str(exc)) + "</p><p><a href='/'>Back</a></p>"))

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        where = urllib.parse.urlsplit(self.path)
        cookies = self.headers.get("Cookie", "")
        desk, session = self.desk, self.desk.session(cookies)
        assert desk.sign_in is not None
        try:
            if where.path == "/callback":
                given = dict(urllib.parse.parse_qsl(where.query))
                if not hmac.compare_digest(
                        desk.cookie("begun", cookies).encode(),
                        given.get("state", "-").encode()):
                    raise NotSignedIn("this browser did not begin that "
                                      "sign-in")
                person = desk.sign_in.finish(given)
                allowed(person, "read")
                self._send(303, Location="/", Set_Cookie=desk.enter(person))
            elif where.path != "/":
                self._send(404, "There is nothing here.")
            elif session is None:
                to, tied = desk.begin()
                self._send(303, Location=to, Set_Cookie=tied)
            else:
                self._send(200, desk.show(session))
        except AtlasError as exc:
            self._told(exc)

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        size = self.headers.get("Content-Length", "")
        data = self.rfile.read(int(size)) if size.isdigit() \
            and int(size) < 10_000 else b""
        session = self.desk.session(self.headers.get("Cookie", ""))
        given = dict(urllib.parse.parse_qsl(data.decode("latin-1")))
        try:
            if session is None:
                raise NotSignedIn("sign in first")
            if self.path != "/decide" or not hmac.compare_digest(
                    given.get("form", "").encode(), session.form.encode()):
                raise Refusal("this did not come from the form that was "
                              "shown")
            self.desk.office.decide(session.person, given.get("sha256", ""),
                                    given.get("answer", ""))
            self._send(303, Location="/")
        except AtlasError as exc:
            self._told(exc)


# ---------------------------------------------------------------------------
# A provider, for the run
# ---------------------------------------------------------------------------

class IdentityStandIn:
    """What Okta or Auth0 is to the desk. ``people`` are those who have an
    account; ``ways`` is how the next one signs in."""

    def __init__(self, key: RsaKey, tls: ssl.SSLContext | None = None):
        stand_in = self

        class Handler(_IdentityHandler):
            pass
        Handler.stand_in = stand_in
        self.key, self.client = key, "nexus-desk"
        self.people: dict[str, Mapping[str, Any]] = {}
        self.next = ""
        self.ways: Sequence[str] = ("pwd", "otp", "mfa")
        self.codes: dict[str, dict[str, Any]] = {}
        #: Changes the token before or after it is signed, to be found out.
        self.spoil: Callable[[dict[str, Any]], None] = lambda body: None
        self.after: Callable[[str], str] = lambda token: token
        self.server = _Server(("127.0.0.1", 0), Handler)
        if tls is not None:
            self.server.socket = tls.wrap_socket(
                self.server.socket, server_side=True,
                do_handshake_on_connect=False)
        self.url = (f"{'https' if tls else 'http'}://127.0.0.1:"
                    f"{self.server.server_address[1]}")
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       args=(0.05,), daemon=True)
        self.thread.start()

    def token(self, nonce: str) -> str:
        now = int(time.time())
        body = {"iss": self.url, "aud": self.client, "sub": self.next,
                "iat": now, "exp": now + 300, "nonce": nonce,
                "amr": list(self.ways), **self.people[self.next]}
        self.spoil(body)
        parts = ".".join(_b64(json.dumps(p).encode()) for p in (
            {"alg": "RS256", "kid": "1", "typ": "JWT"}, body))
        return self.after(parts + "." + _b64(self.key.sign(parts.encode())))

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class _IdentityHandler(BaseHTTPRequestHandler):
    stand_in: IdentityStandIn

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _send(self, status: int, value: Any = None, where: str = "") -> None:
        data = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if where:
            self.send_header("Location", where)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        it, where = self.stand_in, urllib.parse.urlsplit(self.path)
        given = dict(urllib.parse.parse_qsl(where.query))
        if where.path == "/.well-known/openid-configuration":
            self._send(200, {
                "issuer": it.url, "authorization_endpoint": it.url + "/go",
                "token_endpoint": it.url + "/token",
                "jwks_uri": it.url + "/keys"})
        elif where.path == "/keys":
            size = (it.key.n.bit_length() + 7) // 8
            self._send(200, {"keys": [{
                "kty": "RSA", "kid": "1", "use": "sig", "alg": "RS256",
                "n": _b64(it.key.n.to_bytes(size, "big")),
                "e": _b64(it.key.e.to_bytes(3, "big"))}]})
        elif where.path == "/go" and it.next in it.people:
            code = secrets.token_urlsafe(16)
            it.codes[code] = given
            self._send(302, None, given["redirect_uri"] + "?"
                       + urllib.parse.urlencode({
                           "code": code, "state": given["state"],
                           "iss": it.url}))
        else:
            self._send(404)

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        size = int(self.headers.get("Content-Length", 0))
        given = dict(urllib.parse.parse_qsl(self.rfile.read(size).decode()))
        it = self.stand_in
        begun = it.codes.pop(given.get("code", ""), None)
        proof = _b64(hashlib.sha256(
            given.get("code_verifier", "").encode()).digest())
        if begun is None or begun["code_challenge"] != proof \
                or begun["redirect_uri"] != given.get("redirect_uri"):
            self._send(400, {"error": "invalid_grant"})
            return
        self._send(200, {"token_type": "Bearer", "access_token": "x",
                         "id_token": it.token(begun["nonce"])})
