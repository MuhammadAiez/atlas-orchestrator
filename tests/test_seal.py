"""ChaCha20-Poly1305 against RFC 8439, and what a safe keeps."""

from __future__ import annotations

import os
import random
import tempfile
import unittest
from pathlib import Path

from atlas.errors import AtlasError
from atlas.seal import Safe, SealBroken, _tag, chacha20, poly1305

try:
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
except ImportError:
    ChaCha20Poly1305 = None


class TestTheStandard(unittest.TestCase):
    """The examples of RFC 8439, sections 2.4.2, 2.5.2 and 2.8.2."""

    TEXT = (b"Ladies and Gentlemen of the class of '99: If I could offer you "
            b"only one tip for the future, sunscreen would be it.")

    def test_chacha20(self):
        got = chacha20(bytes(range(32)), bytes.fromhex(
            "000000000000004a00000000"), self.TEXT)
        self.assertEqual(got.hex(), (
            "6e2e359a2568f98041ba0728dd0d6981e97e7aec1d4360c20a27afccfd9fae0b"
            "f91b65c5524733ab8f593dabcd62b3571639d624e65152ab8f530c359f0861d8"
            "07ca0dbf500d6a6156a38e088a22b65e52bc514d16ccf806818ce91ab7793736"
            "5af90bbf74a35be6b40b8eedf2785e42874d"))

    def test_poly1305(self):
        self.assertEqual(poly1305(bytes.fromhex(
            "85d6be7857556d337f4452fe42d506a80103808afb0db2fd4abff6af4149f51b"
        ), b"Cryptographic Forum Research Group").hex(),
            "a8061dc1305136c6c22b8baf0c0127a9")

    def test_both_together(self):
        key = bytes(range(0x80, 0xa0))
        nonce = bytes.fromhex("070000004041424344454647")
        hidden = chacha20(key, nonce, self.TEXT)
        self.assertEqual(hidden[:8].hex(), "d31a8d34648e60db")
        self.assertEqual(_tag(key, nonce, bytes.fromhex(
            "50515253c0c1c2c3c4c5c6c7"), hidden).hex(),
            "1ae10b594f09e26a7e902ecbd0600691")

    @unittest.skipIf(ChaCha20Poly1305 is None, "cryptography is not here")
    def test_against_the_usual_package(self):
        rng = random.Random(1)
        for size in [*range(0, 130, 7), 64, 128, 5000]:
            key, nonce = rng.randbytes(32), rng.randbytes(12)
            data, about = rng.randbytes(size), rng.randbytes(size % 37)
            hidden = chacha20(key, nonce, data)
            self.assertEqual(ChaCha20Poly1305(key).encrypt(
                nonce, data, about), hidden + _tag(key, nonce, about, hidden))


class TestASafe(unittest.TestCase):
    def test_in_and_out(self):
        safe = Safe(Safe.new_key())
        for data in (b"", b"x", bytes(64), os.urandom(1000)):
            sealed = safe.seal(data, "plan")
            self.assertEqual(safe.open(sealed, "plan"), data)
            self.assertNotEqual(sealed, safe.seal(data, "plan"))

    def test_what_does_not_open(self):
        safe, data = Safe(Safe.new_key()), b"the plan of the school"
        sealed = safe.seal(data, "a")
        for n in range(len(sealed)):
            bad = sealed[:n] + bytes([sealed[n] ^ 4]) + sealed[n + 1:]
            with self.assertRaises(SealBroken):
                safe.open(bad, "a")
        for bad, about, who in (
                (sealed, "b", safe), (sealed[:-1], "a", safe),
                (sealed + b"x", "a", safe), (b"", "a", safe),
                (data, "a", safe), (sealed, "a", Safe(Safe.new_key()))):
            with self.assertRaises(SealBroken):
                who.open(bad, about)

    def test_the_key(self):
        self.assertNotIn("key", repr(Safe(b"k" * 32)).lower())
        for size in (0, 16, 33):
            with self.assertRaisesRegex(AtlasError, "32 bytes"):
                Safe(bytes(size))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "key"
            one, two = Safe.at(path), Safe.at(path)
            self.assertEqual(two.open(one.seal(b"x", "a"), "a"), b"x")
            self.assertEqual(path.stat().st_size, 32)
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                path.chmod(0o644)
                with self.assertRaisesRegex(AtlasError, "others can read"):
                    Safe.at(path)

    def test_a_key_that_looks_like_text(self):
        """Every byte is kept, also those that Windows takes for line ends."""
        from unittest import mock
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "key"
            with mock.patch.object(Safe, "new_key",
                                   return_value=b"\n\r\x1a\0" * 8):
                Safe.at(path)
            self.assertEqual(path.read_bytes(), b"\n\r\x1a\0" * 8)


if __name__ == "__main__":
    unittest.main()
