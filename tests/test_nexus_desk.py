"""Sign-in, roles and the desk."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import json
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from atlas.errors import AtlasError, Refusal
from atlas.systems import nexus_desk as nd
from atlas.systems.nexus_desk import (NotSignedIn, Person, SignIn, allowed,
                                      fetch, signed_by)

KEY = nd.new_key()


def b64(value) -> str:
    data = value if isinstance(value, bytes) else json.dumps(value).encode()
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Folder(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)


class TestRsa(Folder):
    def test_a_signature(self):
        message = b"a.b"
        good = KEY.sign(message)
        self.assertTrue(signed_by(KEY.n, KEY.e, message, good))
        self.assertGreaterEqual(KEY.n.bit_length(), 2047)
        self.assertNotIn(str(KEY.d)[:9], repr(KEY))
        size = len(good)
        # what a forger can make where only the end is looked at
        loose = int.from_bytes(b"\0\1\xff\0" + nd._SHA256 + hashlib.sha256(
            message).digest(), "big") << 8 * (size - 55)
        for n, e, said, signature in (
                (KEY.n, KEY.e, b"a.c", good), (KEY.n, KEY.e, message, b""),
                (KEY.n, KEY.e, message, good[1:]),
                (KEY.n, KEY.e, message, b"\0" + good),
                (KEY.n, 1, message, nd._padded(message, size).to_bytes(
                    size, "big")),
                (KEY.n, KEY.e, message, pow(loose, KEY.d, KEY.n).to_bytes(
                    size, "big")),
                (KEY.n >> 1100, KEY.e, message, good)):
            self.assertFalse(signed_by(n, e, said, signature))
        import random
        p, q = (nd._prime(512, 65537, random.Random(s)) for s in (1, 2))
        small = nd.RsaKey(p * q, pow(65537, -1, (p - 1) * (q - 1)), p, q)
        self.assertFalse(signed_by(small.n, small.e, message, small.sign(
            message)), "a key that is short enough to be broken")

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl")
    def test_openssl_reads_the_certificate_and_the_key(self):
        cert, key = nd.write_certificate(self.folder, KEY)

        def ask(*words: str) -> str:
            done = subprocess.run(["openssl", *words], capture_output=True,
                                  text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout + done.stderr
        ask("verify", "-CAfile", str(cert), str(cert))
        self.assertIn("127.0.0.1", ask("x509", "-in", str(cert), "-noout",
                                       "-text"))
        self.assertIn("ok", ask("rsa", "-in", str(key), "-check", "-noout"))
        (self.folder / "m").write_bytes(b"message")
        (self.folder / "s").write_bytes(KEY.sign(b"message"))
        (self.folder / "p").write_text(ask("x509", "-in", str(cert),
                                           "-noout", "-pubkey"))
        ask("dgst", "-sha256", "-verify", str(self.folder / "p"),
            "-signature", str(self.folder / "s"), str(self.folder / "m"))
        if os.name == "posix":
            self.assertEqual(key.stat().st_mode & 0o777, 0o600)


class TestTokens(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.identity = nd.IdentityStandIn(KEY)
        cls.identity.people = {"u1": {"name": "Ada", "groups": ["PM"]}}
        cls.identity.next = "u1"
        cls.sign_in = SignIn(cls.identity.url, "nexus-desk",
                             "http://127.0.0.1:1/callback")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.identity.stop()

    def token(self, head: dict | None = None, key=KEY, **change) -> str:
        now = int(time.time())
        body = {"iss": self.identity.url, "aud": "nexus-desk", "sub": "u1",
                "iat": now, "exp": now + 300, "nonce": "n", "groups": ["PM"],
                "amr": ["pwd", "mfa"], **change}
        parts = ".".join(map(b64, (
            {"alg": "RS256", "kid": "1", **(head or {})},
            {k: v for k, v in body.items() if v is not None})))
        return parts + "." + b64(key.sign(parts.encode()))

    def why(self, token: str) -> str:
        with self.assertRaises(NotSignedIn) as caught:
            self.sign_in.read(token, "n")
        return str(caught.exception)

    def test_a_good_one(self):
        self.assertEqual(self.sign_in.read(self.token(), "n"),
                         Person("u1", "u1", "PM"))
        for change in ({"aud": ["nexus-desk"]},
                       {"aud": ["nexus-desk", "x"], "azp": "nexus-desk"},
                       {"groups": "PM"}, {"exp": int(time.time()) - 30}):
            self.assertEqual(self.sign_in.read(self.token(**change),
                                               "n").role, "PM", change)
        for groups in ([], ["pm"], None, {"PM": 1}, [["PM"]]):
            self.assertEqual(self.sign_in.read(self.token(groups=groups),
                                               "n").role, "", groups)

    def test_each_part_is_looked_at(self):
        now = time.time()
        for words, change in (
                ("another provider", {"iss": "https://x.example"}),
                ("another provider", {"iss": None}),
                ("another application", {"aud": "x"}),
                ("another application", {"aud": None}),
                ("another application", {"aud": ["nexus-desk", "x"]}),
                ("another application", {"azp": "x"}),
                ("how long it holds", {"exp": None}),
                ("how long it holds", {"exp": "9999999999"}),
                ("how long it holds", {"iat": True}),
                ("too old", {"exp": now - 90}),
                ("too old", {"iat": now - 700}),
                ("too old", {"iat": now + 90}),
                ("another sign-in", {"nonce": "m"}),
                ("another sign-in", {"nonce": None}),
                ("second factor", {"amr": ["pwd"]}),
                ("second factor", {"amr": ["otp"]}),
                ("second factor", {"amr": "mfa"}),
                ("second factor", {"amr": None})):
            with self.subTest(words, change=str(change)[:40]):
                self.assertIn(words, self.why(self.token(**change)))
        for ways in (["mfa"], ["pwd", "otp"], ["pwd", "hwk"]):
            self.sign_in.read(self.token(amr=ways), "n")

    def test_who_signed_it(self):
        good = self.token()
        head, body, sign = good.split(".")
        other = nd.new_key()
        for words, token in (
                ("signature is not", self.token(key=other)),
                ("signature is not", f"{head}.{b64({'sub': 'u2'})}.{sign}"),
                ("not signed with RS256", self.token({"alg": "none"})),
                ("not signed with RS256", self.token({"alg": "HS256"})),
                ("not signed with RS256", self.token({"crit": ["x"]})),
                ("does not have", self.token({"kid": "2"})),
                ("no ID token", ""), ("no ID token", f"{head}.{body}"),
                ("cannot be read", f"{b64(b'x')}.{body}.{sign}"),
                ("not written", f"{head}.{body}.{sign}="),
                ("not written", f"{head}.{body}.\u00e9")):
            with self.subTest(words, token=token[:20]):
                self.assertIn(words, self.why(token))

    def test_a_provider_that_has_to_be_asked(self):
        asks = "http://schemas.openid.net/pape/policies/2007/06/multi-factor"
        sign_in = SignIn(self.identity.url, "nexus-desk", "http://x/",
                         asks=asks)
        self.assertIn(urllib.parse.quote_plus(asks), sign_in.begin()[0])
        sign_in.read(self.token(amr=None, acr=asks), "n")
        with self.assertRaises(NotSignedIn):
            self.sign_in.read(self.token(amr=None, acr=asks), "n")

    def test_a_code_is_good_once_and_for_who_began(self):
        def back(where: str) -> dict:
            _, headers, _ = fetch(where)
            return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(
                headers["Location"]).query))
        where, state = self.sign_in.begin()
        given = back(where)
        self.assertEqual(given["state"], state)
        self.assertEqual(self.sign_in.finish(given).name, "Ada")
        for words, wrong in (
                ("not begun here", given), ("not begun here", {}),
                ("did not let them in", {"state": self.sign_in.begin()[1],
                                         "error": "access_denied"}),
                ("another provider", {"state": self.sign_in.begin()[1],
                                      "code": "c", "iss": "https://x"}),
                ("400 invalid_grant", {"state": self.sign_in.begin()[1],
                                       "code": back(self.sign_in.begin()[
                                           0])["code"]})):
            with self.subTest(words):
                with self.assertRaisesRegex(NotSignedIn, words):
                    self.sign_in.finish(wrong)
        now = [0.0]
        slow = SignIn(self.identity.url, "nexus-desk", "http://x/",
                      clock=lambda: now[0])
        given = back(slow.begin()[0])
        now[0] = 601.0
        with self.assertRaisesRegex(NotSignedIn, "too long ago"):
            slow.finish(given)

    def test_only_the_provider_itself(self):
        with self.assertRaisesRegex(AtlasError, "says that it is"):
            SignIn(self.identity.url + "/", "x", "y")
        with self.assertRaisesRegex(Refusal, "not encrypted"):
            SignIn("http://login.example", "x", "y")
        self.assertRegex(self.sign_in.begin()[0], "code_challenge_method="
                                                  "S256")


OIDC = """
import { createRequire } from 'module';
import { generateKeyPairSync } from 'crypto'; import http from 'http';
const r = createRequire(process.env.NODE_PATH + '/x.js');
const { default: Provider } = await import(r.resolve('oidc-provider'));
const [port, back, amr] = process.argv.slice(2);
const { privateKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
const p = new Provider('http://127.0.0.1:' + port, {
  jwks: { keys: [{ ...privateKey.export({ format: 'jwk' }), alg: 'RS256',
                   use: 'sig', kid: 'k' }] },
  clients: [{ client_id: 'desk', client_secret: 's'.repeat(40),
    redirect_uris: [back], token_endpoint_auth_method: 'client_secret_post',
    grant_types: ['authorization_code'], response_types: ['code'] }],
  conformIdTokenClaims: false, cookies: { keys: ['x'.repeat(20)] },
  claims: { openid: ['sub', 'amr'], profile: ['name'], groups: ['groups'] },
  features: { devInteractions: { enabled: false } },
  findAccount: async (c, id) => ({ accountId: id, claims: async () => (
    { sub: id, name: 'Ada Park', groups: ['PM'] }) }),
  interactions: { url: (c, i) => '/interaction/' + i.uid } });
const answer = p.callback();
http.createServer(async (q, s) => {
  if (!q.url.startsWith('/interaction/')) return answer(q, s);
  const d = await p.interactionDetails(q, s);
  if (d.prompt.name === 'login') return p.interactionFinished(q, s,
    { login: { accountId: 'u1', amr: amr.split(',') } });
  const g = new p.Grant({ accountId: 'u1', clientId: 'desk' });
  g.addOIDCScope('openid profile groups');
  return p.interactionFinished(q, s,
    { consent: { grantId: await g.save() } },
    { mergeWithLastSubmission: true });
}).listen(+port, '127.0.0.1', () => console.log('up'));
"""


def provider_is_here() -> bool:
    if not shutil.which("node") or "NODE_PATH" not in os.environ:
        return False
    return (Path(os.environ["NODE_PATH"]) / "oidc-provider").is_dir()


@unittest.skipUnless(provider_is_here(), "needs Node's oidc-provider")
class TestWithACertifiedProvider(Folder):
    def visit(self, amr: str) -> Person:
        with contextlib.closing(socket.create_server(("127.0.0.1", 0))) as s:
            port = s.getsockname()[1]
        script = self.folder / "op.mjs"
        script.write_text(OIDC, "utf-8")
        back = "http://127.0.0.1:9/callback"
        process = subprocess.Popen(
            ["node", str(script), str(port), back, amr], text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            assert process.stdout is not None
            while (line := process.stdout.readline()).strip() != "up":
                self.assertTrue(line, "it did not start")
            sign_in = SignIn(f"http://127.0.0.1:{port}", "desk", back,
                             "s" * 40)
            url, jar = sign_in.begin()[0], {}
            while not url.startswith(back):
                where = urllib.parse.urlsplit(url)
                line = http.client.HTTPConnection("127.0.0.1", port,
                                                  timeout=30)
                line.request("GET", f"{where.path}?{where.query}", headers={
                    "Cookie": "; ".join(f"{k}={v}" for k, v in jar.items())})
                reply = line.getresponse()
                for name, value in reply.getheaders():
                    if name.lower() == "set-cookie":
                        key, _, rest = value.partition("=")
                        jar[key] = rest.partition(";")[0]
                url = urllib.parse.urljoin(url, reply.getheader("Location"))
                line.close()
            return sign_in.finish(dict(urllib.parse.parse_qsl(
                urllib.parse.urlsplit(url).query)))
        finally:
            process.kill()
            process.wait(timeout=20)
            process.stdout.close()

    def test_with_and_without_a_second_factor(self):
        self.assertEqual(self.visit("pwd,otp,mfa"),
                         Person("u1", "Ada Park", "PM"))
        with self.assertRaisesRegex(NotSignedIn, "second factor"):
            self.visit("pwd")


class Office:
    """As much of one as the desk needs."""

    def __init__(self) -> None:
        self.decided: list[tuple] = []

    def today(self, person: Person) -> dict:
        allowed(person, "read")
        return {"project": "School <1>", "words": "Win & save", "changes": [
            "East <b> first"], "sha256": "ab" * 32}

    def decide(self, person: Person, sha256: str, answer: str) -> None:
        allowed(person, "decide")
        self.decided.append((person.name, sha256, answer))


class TestTheDesk(Folder):
    def setUp(self) -> None:
        super().setUp()
        self.cert, key = nd.write_certificate(self.folder, KEY)
        self.now = [time.time()]
        self.office = Office()
        self.desk = nd.Desk(None, self.office, nd.server_tls(self.cert, key),
                            clock=lambda: self.now[0])
        self.desk.sign_in = mock.Mock()
        self.addCleanup(self.desk.stop)

    def enter(self, role: str) -> dict[str, str]:
        return {"Cookie": self.desk.enter(Person("u", "Ada", role))
                .partition(";")[0]}

    def ask(self, path: str = "/", headers=None, form=None):
        return fetch(self.desk.url + path, self.cert, None if form is None
                     else urllib.parse.urlencode(form).encode(), headers)

    def test_what_is_shown_is_escaped_and_guarded(self):
        status, headers, body = self.ask(headers=self.enter("PM"))
        self.assertEqual(status, 200)
        self.assertIn(b"School &lt;1&gt;", body)
        self.assertNotIn(b"<b>", body)
        self.assertIn("frame-ancestors 'none'",
                      headers["Content-Security-Policy"])
        self.assertIn("Strict-Transport-Security", headers)
        cookie = self.desk.enter(Person("u", "Ada", "PM"))
        for word in ("HttpOnly", "Secure", "SameSite=Lax"):
            self.assertIn(word, cookie)
        self.assertNotIn(b"Approve", self.ask(headers=self.enter("PE"))[2])

    def test_a_decision_needs_the_form(self):
        who = self.enter("PM")
        form = next(iter(self.desk.sessions.values())).form
        good = {"form": form, "sha256": "ab" * 32, "answer": "approve"}
        for headers, given, words in (
                ({}, good, b"sign in first"),
                (who, {**good, "form": "x"}, b"did not come from the form"),
                (who, {}, b"did not come from the form"),
                (self.enter("PM"), good, b"did not come from the form")):
            status, _, body = self.ask("/decide", headers, given)
            self.assertEqual((status, words in body), (403, True), words)
        self.assertEqual(self.office.decided, [])
        self.assertEqual(self.ask("/decide", who, good)[0], 303)
        self.assertEqual(self.office.decided, [("Ada", "ab" * 32,
                                                "approve")])

    def test_a_session_ends(self):
        who = self.enter("PM")
        self.assertIsNotNone(self.desk.session(who["Cookie"]))
        for cookie in ("", "desk=x", "a=b", "desk", ";;=\x01"):
            self.assertIsNone(self.desk.session(cookie))
        self.now[0] += nd.SESSION + 1
        self.assertIsNone(self.desk.session(who["Cookie"]))
        self.enter("PM")
        self.assertEqual(len(self.desk.sessions), 1, "the old one is gone")

    def test_only_over_tls(self):
        port = int(self.desk.url.rpartition(":")[2])
        with socket.create_connection(("127.0.0.1", port), 20) as line:
            line.sendall(b"GET / HTTP/1.1\r\n\r\n")
            with contextlib.suppress(OSError):
                self.assertNotIn(b"HTTP/1", line.recv(100))
        with self.assertRaisesRegex(AtlasError, "cannot be reached safely"):
            fetch(self.desk.url + "/")
        self.assertEqual(self.ask(headers=self.enter("PM"))[0], 200)
        old = ssl.create_default_context(cafile=str(self.cert))
        self.assertGreaterEqual(old.minimum_version, ssl.TLSVersion.TLSv1_2)
        with self.assertRaisesRegex(Refusal, "needs a certificate"):
            nd.Desk(None, self.office, None, "0.0.0.0")


class TestRoles(unittest.TestCase):
    def test_the_table(self):
        may = {role: {act for act in ("read", "report", "try", "decide",
                                      "x") if self.may(role, act)}
               for role in ("PM", "PE", "Superintendent", "", "pm")}
        self.assertEqual(may, {
            "PM": {"read", "report", "try", "decide"},
            "PE": {"read", "report", "try"},
            "Superintendent": {"read", "report"}, "": set(), "pm": set()})

    @staticmethod
    def may(role: str, act: str) -> bool:
        try:
            allowed(Person("u", "Ada", role), act)
        except Refusal:
            return False
        return True


if __name__ == "__main__":
    unittest.main()
