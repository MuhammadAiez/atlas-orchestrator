"""Credentials taken out of text and JSON. Every one here is made up when the
test runs, so that no file holds anything like a real key."""

from __future__ import annotations

import base64
import json
import random
import time
import unittest
import urllib.parse

from atlas.redact import MARK, Redactor, is_secret_name
from atlas.secrets import PROVIDER_PREFIXES

RNG = random.Random(11)
LETTERS = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def made(length: int) -> str:
    return "".join(RNG.choices(LETTERS, k=length))


class TestText(unittest.TestCase):
    PLAIN = Redactor()

    def test_every_form_a_provider_issues(self):
        for prefix, length in PROVIDER_PREFIXES.items():
            key = prefix + made(length)
            with self.subTest(prefix):
                self.assertEqual(self.PLAIN.text(f"use {key}, please"),
                                 f"use {MARK}, please")

    def test_the_other_forms(self):
        word = made(24)
        jwt = f"eyJ{made(12)}.eyJ{made(12)}.{made(20)}"
        dashes = "-" * 5
        for text in (f"x {jwt} y", f"postgres://ada:{word}@db.example/x",
                     f"Authorization: Bearer {word}",
                     f"authorization: Token {word}",
                     f"Proxy-Authorization: Digest a=1, b={word}",
                     f"Cookie: a={word}; b=2", f"GET /x?access_token={word}&y=1",
                     f"password = {word}", f"db_password: '{word} {word}'",
                     f'{{"apiKey": "{word}"}}',
                     json.dumps({"inner": json.dumps({"token": word})}),
                     f"{dashes}BEGIN EC PRIVATE KEY{dashes}\n{word}\n",
                     f"curl -H 'X-Api-Key: {word}'"):
            with self.subTest(text[:30]):
                clean = self.PLAIN.text(text)
                self.assertNotIn(word, clean)
                self.assertIn(MARK, clean)
                self.assertEqual(self.PLAIN.text(clean), clean,
                                 "a second pass changes nothing")

    def test_ordinary_text_is_left_alone(self):
        for text in ("risk-management-framework-v2", "max_tokens=500",
                     "the token count: 3", "https://a.example/b?c=d",
                     "password", "a key idea", "secret_name=db", "token: null",
                     "pinned = 3"):
            with self.subTest(text):
                self.assertEqual(self.PLAIN.text(text), text)

    def test_a_known_value_is_found_however_it_is_written(self):
        value = 'p@ss "w\\ord/é+=' + made(8)
        redactor = Redactor([value, "abc"])
        raw = value.encode()
        for text in (value, json.dumps(value), urllib.parse.quote(value),
                     urllib.parse.quote_plus(value), raw.hex(),
                     urllib.parse.quote(value, safe=""),
                     urllib.parse.quote(value).lower().replace(
                         value[-8:].lower(), value[-8:]),
                     json.dumps({"x": {"y": value}}, ensure_ascii=False),
                     *(base64.b64encode(b"x" * n + raw + b"y" * m).decode()
                       for n in range(4) for m in range(3))):
            with self.subTest(text[:24]):
                clean = redactor.text(text)
                self.assertIn(MARK, clean)
                self.assertNotIn(value, clean)
                self.assertNotIn(raw.hex()[8:24], clean)
        self.assertEqual(redactor.text("abcdef"), "abcdef",
                         "a value this short is in ordinary words")


class TestHostileText(unittest.TestCase):
    def test_no_text_takes_more_than_its_length(self):
        """Text like this once took minutes, and a server could send it."""
        redactor, size = Redactor(["hunter2hunter2"]), 25_000

        def seconds(text: str) -> float:
            started = time.perf_counter()
            redactor.text(text)
            redactor.text("token:\"" + text)
            return time.perf_counter() - started
        for part in ("x", "token", "token-", "eyJ-", "eyJ", "-----BEGIN ",
                     "\\", "token:\"\\", "token: ", "token=\\\\", "'", "a:b@",
                     "://", "bearer ", "cookie", "sk-", "sk-.", "password='",
                     "password\\\"", "=", "_", "authorization: "):
            text = part * (size // len(part))
            # eight times the text takes eight times as long, and where it is
            # gone over again for each character, sixty-four times. How fast
            # the machine is does not matter; one that was busy gets another
            # try.
            with self.subTest(part):
                for _ in range(3):
                    times = seconds(text * 8) / seconds(text)
                    if times < 20:
                        break
                self.assertLess(times, 20)

    def test_a_long_name_before_a_secret(self):
        word = made(20)
        self.assertNotIn(word, Redactor().text("x" * 5000 + f"_token={word}"))


class TestValues(unittest.TestCase):
    def test_names_say_what_a_field_holds(self):
        for name in ("password", "dbPassword", "API_KEY", "x-api-key",
                     "accessToken", "client-secret", "privateKey", "PIN",
                     "Authorization", "credentials"):
            self.assertTrue(is_secret_name(name), name)
        for name in ("tokens", "max_tokens", "token_count", "password_env",
                     "secret_name", "keyboard", "path", "opinion", "key"):
            self.assertFalse(is_secret_name(name), name)

    def test_a_json_value(self):
        key = "gh" + "p_" + made(36)
        given = {"password": {"deep": ["a", 1, None, True]}, "pin": 1234,
                 "n": 5, "list": [key, {"note": f"it is {key}"}], key: "x",
                 "key": "row-17", "token": "", "ok": None}
        kept = json.dumps(given)
        self.assertEqual(Redactor().value(given), {
            "password": {"deep": [MARK, MARK, None, True]}, "pin": MARK,
            "n": 5, "list": [MARK, {"note": f"it is {MARK}"}], MARK: "x",
            "key": "row-17", "token": "", "ok": None})
        self.assertEqual(json.dumps(given), kept, "the original is not "
                                                  "changed")
        self.assertEqual(Redactor().value({"key": made(30) + "9"}),
                         {"key": MARK}, "a key that looks like one")


if __name__ == "__main__":
    unittest.main()
