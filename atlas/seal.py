"""Data that only the holder of a key can read or change, with nothing to
install.

ChaCha20-Poly1305 as RFC 8439 has it. Each message gets a key of its own,
made from yours and a random salt, so that one key may seal as many as you
like. What a message is *about* is sealed with it: a file that is put in the
place of another does not open.

    from atlas.seal import Safe
    safe = Safe(Safe.new_key())
    data = safe.seal(b"the plan", "plan/riverside")
    safe.open(data, "plan/riverside")

Python's integers take a time that depends on their value. Somebody who can
measure this program closely while it works could learn from that, so this is
for data that lies in a file, on a computer that others do not share. It does
about a megabyte a second. Where the ``cryptography`` package may be
installed, use that.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import struct
from pathlib import Path

from .errors import AtlasError

__all__ = ["Safe", "SealBroken", "chacha20", "poly1305"]

MARK = b"ATLASEAL1"
_MASK = 0xFFFFFFFF
_COLUMNS = ((0, 4, 8, 12), (1, 5, 9, 13), (2, 6, 10, 14), (3, 7, 11, 15),
            (0, 5, 10, 15), (1, 6, 11, 12), (2, 7, 8, 13), (3, 4, 9, 14))


class SealBroken(AtlasError):
    """It was changed, or sealed with another key or about something else."""


def chacha20(key: bytes, nonce: bytes, data: bytes, counter: int = 1,
             ) -> bytes:
    """Encrypt or decrypt: the two are the same."""
    if len(key) != 32 or len(nonce) != 12:
        raise ValueError("a key of 32 bytes and a nonce of 12 are needed")
    first = [0x61707865, 0x3320646e, 0x79622d32, 0x6b206574,
             *struct.unpack("<8I", key), 0, *struct.unpack("<3I", nonce)]
    out = bytearray()
    for block in range((len(data) + 63) // 64):
        first[12] = counter + block & _MASK
        x = first[:]
        for _ in range(10):
            for a, b, c, d in _COLUMNS:
                xa, xb, xc, xd = x[a], x[b], x[c], x[d]
                xa = xa + xb & _MASK
                xd ^= xa
                xd = (xd << 16 | xd >> 16) & _MASK
                xc = xc + xd & _MASK
                xb ^= xc
                xb = (xb << 12 | xb >> 20) & _MASK
                xa = xa + xb & _MASK
                xd ^= xa
                xd = (xd << 8 | xd >> 24) & _MASK
                xc = xc + xd & _MASK
                xb ^= xc
                xb = (xb << 7 | xb >> 25) & _MASK
                x[a], x[b], x[c], x[d] = xa, xb, xc, xd
        out += struct.pack("<16I", *[
            i + j & _MASK for i, j in zip(x, first)])
    size = len(data)
    return (int.from_bytes(out[:size], "little")
            ^ int.from_bytes(data, "little")).to_bytes(size, "little")


def poly1305(key: bytes, data: bytes) -> bytes:
    r = int.from_bytes(key[:16], "little") \
        & 0x0ffffffc0ffffffc0ffffffc0fffffff
    total, prime = 0, (1 << 130) - 5
    for n in range(0, len(data), 16):
        part = int.from_bytes(data[n:n + 16] + b"\1", "little")
        total = (total + part) * r % prime
    return (total + int.from_bytes(key[16:32], "little")
            & (1 << 128) - 1).to_bytes(16, "little")


def _tag(key: bytes, nonce: bytes, about: bytes, data: bytes) -> bytes:
    def padded(part: bytes) -> bytes:
        return part + bytes(-len(part) % 16)
    once = chacha20(key, nonce, bytes(32), 0)
    return poly1305(once, padded(about) + padded(data) + struct.pack(
        "<QQ", len(about), len(data)))


class Safe:
    def __init__(self, key: bytes):
        if len(key) != 32:
            raise AtlasError("a key has 32 bytes")
        self._key = key

    def __repr__(self) -> str:
        return "Safe(...)"

    @staticmethod
    def new_key() -> bytes:
        return secrets.token_bytes(32)

    @classmethod
    def at(cls, path: Path) -> "Safe":
        """The safe whose key is in a file, which is made if there is none,
        for its owner alone."""
        try:
            handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | getattr(os, "O_BINARY", 0),
                             0o600)
        except FileExistsError:
            if os.name == "posix" and path.stat().st_mode & 0o077:
                raise AtlasError(f"others can read the key {path}: "
                                 f"chmod 600 it") from None
            return cls(path.read_bytes())
        with os.fdopen(handle, "wb") as file:
            file.write(cls.new_key())
        return cls(path.read_bytes())

    def _own(self, salt: bytes) -> bytes:
        return hmac.new(self._key, MARK + salt, hashlib.sha256).digest()

    def seal(self, data: bytes, about: str) -> bytes:
        salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
        key, name = self._own(salt), about.encode()
        hidden = chacha20(key, nonce, data)
        return MARK + salt + nonce + hidden + _tag(key, nonce, name, hidden)

    def open(self, data: bytes, about: str) -> bytes:
        start = len(MARK)
        if data[:start] != MARK or len(data) < start + 44:
            raise SealBroken("this was not sealed here")
        salt, nonce = data[start:start + 16], data[start + 16:start + 28]
        hidden, tag = data[start + 28:-16], data[-16:]
        key = self._own(salt)
        if not hmac.compare_digest(tag, _tag(key, nonce, about.encode(),
                                             hidden)):
            raise SealBroken(f"{about} does not open: it was changed, or "
                             f"sealed with another key or as something else")
        return chacha20(key, nonce, hidden)
