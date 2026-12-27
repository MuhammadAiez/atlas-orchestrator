"""A few words, understood at home, in whatever language they were recorded.

The person says "yes", "no" and "help" two or three times each, in their own
words and voice. What is heard later is compared with those recordings. No
sound has to leave the house for it, and none has to be kept.

It is the way that was usual before large models: the sound is cut into short
pieces, each is described by how loud it is at a dozen pitches as an ear hears
them, and the two rows of pieces are laid over each other as well as they go,
since nobody says a word twice at the same speed. It knows the words of one
person, and answers "not sure" rather than guess.
"""

from __future__ import annotations

import array
import cmath
import io
import math
import random
import sys
import wave
from typing import Mapping, Sequence

from ..errors import AtlasError

RATE = 8000
FRAME, HOP, SIZE = 200, 80, 256         # 25 and 10 milliseconds
BANDS, KEPT = 24, 12
#: A word is taken if it is so much nearer than any other word, and no
#: farther than this from the recording of it.
CLEARER = 0.92
FARTHEST = 1.15

Row = list[tuple[float, ...]]


def sound(data: bytes | bytearray) -> list[float]:
    """The samples of a WAV file, at 8000 a second."""
    try:
        with wave.open(io.BytesIO(data)) as file:
            if file.getsampwidth() != 2 or file.getnchannels() != 1:
                raise AtlasError("one channel of 16 bits is needed")
            rate = file.getframerate()
            found = array.array("h", file.readframes(file.getnframes()))
    except (wave.Error, EOFError) as error:
        raise AtlasError(f"this is not a WAV file: {error}") from None
    if sys.byteorder == "big":
        found.byteswap()
    if rate % RATE:
        raise AtlasError(f"{rate} samples a second is not a multiple of "
                         f"{RATE}")
    step = rate // RATE
    # the mean of each few, so that high pitches do not fold into low ones
    return [sum(found[n:n + step]) / step / 32768
            for n in range(0, len(found) - step + 1, step)]


def _twiddles(size: int) -> list[list[complex]]:
    found = []
    while size > 1:
        found.append([cmath.exp(-2j * math.pi * k / size)
                      for k in range(size // 2)])
        size //= 2
    return found


def _bands() -> list[list[tuple[int, float]]]:
    """Which pitches belong to which band, evenly spaced for an ear."""
    def mel(hertz: float) -> float:
        return 2595 * math.log10(1 + hertz / 700)
    low, high = mel(100), mel(3800)
    edges = [700 * (10 ** ((low + (high - low) * n / (BANDS + 1)) / 2595) - 1)
             for n in range(BANDS + 2)]
    found = []
    for a, b, c in zip(edges, edges[1:], edges[2:]):
        band = []
        for k in range(SIZE // 2 + 1):
            f = k * RATE / SIZE
            weight = min((f - a) / (b - a), (c - f) / (c - b))
            if weight > 0:
                band.append((k, weight))
        found.append(band)
    return found


_TWIDDLES = _twiddles(SIZE)
_WINDOW = [.54 - .46 * math.cos(2 * math.pi * n / (FRAME - 1))
           for n in range(FRAME)]
_BANDS = _bands()
_COSINES = [[math.cos(math.pi * k * (n + .5) / BANDS) for n in range(BANDS)]
            for k in range(1, KEPT + 1)]


def fourier(x: list[complex], level: int = 0) -> list[complex]:
    """The pitches in a piece of sound whose length is a power of two."""
    if len(x) == 1:
        return x
    even, odd = fourier(x[::2], level + 1), fourier(x[1::2], level + 1)
    turned = [t * o for t, o in zip(_TWIDDLES[level], odd)]
    return [e + t for e, t in zip(even, turned)] + [
        e - t for e, t in zip(even, turned)]


def features(samples: Sequence[float]) -> Row:
    """The word in a recording, as one short row of numbers for each
    hundredth of a second. Silence before and after it is left out."""
    if len(samples) < FRAME + 4 * HOP:
        raise AtlasError("this is too short to be a word")
    pieces, loud = [], []
    sharp = [b - .95 * a for a, b in zip(samples, samples[1:])]
    for at in range(0, len(sharp) - FRAME + 1, HOP):
        piece = sharp[at:at + FRAME]
        pieces.append(piece)
        loud.append(math.log10(sum(v * v for v in piece) + 1e-9))
    top, floor = max(loud), sorted(loud)[len(loud) // 10]
    level = max(floor + .35 * (top - floor), top - 3.2)
    inside = [n for n, v in enumerate(loud) if v >= level]
    first, last = max(0, inside[0] - 3), min(len(loud), inside[-1] + 4)
    if last - first < 8:
        raise AtlasError("there is no word in this")
    rows = []
    for piece in pieces[first:last]:
        x: list[complex] = [complex(v * w) for v, w in zip(piece, _WINDOW)]
        found = fourier(x + [0j] * (SIZE - FRAME))
        power = [abs(v) ** 2 for v in found[:SIZE // 2 + 1]]
        bands = [math.log(sum(power[k] * w for k, w in band) + 1e-9)
                 for band in _BANDS]
        rows.append([sum(c * b for c, b in zip(row, bands)) / BANDS
                     for row in _COSINES])
    # what the room and the microphone add is the same all the time
    count = len(rows)
    means = [sum(r[k] for r in rows) / count for k in range(KEPT)]
    spread = [math.sqrt(sum((r[k] - means[k]) ** 2 for r in rows) / count)
              + 1e-6 for k in range(KEPT)]
    flat = [[(r[k] - means[k]) / spread[k] for k in range(KEPT)]
            for r in rows]
    # and how it changes, which tells sounds apart that stand alike
    return [tuple(row) + tuple(
        b - a for a, b in zip(flat[max(0, n - 2)],
                              flat[min(count - 1, n + 2)]))
        for n, row in enumerate(flat)]


def distance(one: Row, two: Row) -> float:
    """How far apart two words are, however fast each was said."""
    width = max(12, abs(len(one) - len(two)) + 6)
    far = float("inf")
    before = [far] * (len(two) + 1)
    before[0] = 0.0
    for n, a in enumerate(one, 1):
        here = [far] * (len(two) + 1)
        middle = n * len(two) // len(one)
        for m in range(max(1, middle - width),
                       min(len(two), middle + width) + 1):
            step = math.dist(a, two[m - 1])
            here[m] = min(before[m - 1] + 2 * step, before[m] + step,
                          here[m - 1] + step)
        before = here
    return before[-1] / (len(one) + len(two)) / math.sqrt(2 * KEPT)


class Ear:
    """Knows the words of one person."""

    def __init__(self, words: Mapping[str, Sequence[Row]]):
        if len(words) < 2 or not all(words.values()):
            raise AtlasError("at least two words are needed, each recorded")
        self.words = {name: list(rows) for name, rows in words.items()}

    @classmethod
    def taught(cls, recordings: Mapping[str, Sequence[bytes]]) -> "Ear":
        return cls({name: [features(sound(d)) for d in found]
                    for name, found in recordings.items()})

    def scores(self, heard: Row) -> dict[str, float]:
        return {name: min(distance(heard, row) for row in rows)
                for name, rows in self.words.items()}

    def word(self, data: bytes | bytearray) -> str:
        """The word that was said, or nothing if that is not sure."""
        try:
            found = self.scores(features(sound(data)))
        except AtlasError:
            return ""
        best, second = sorted(found, key=lambda n: found[n])[:2]
        if found[best] > FARTHEST \
                or found[best] >= CLEARER * found[second]:
            return ""
        return best


#: For words that are made up: where the mouth stands (two pitches, Hertz),
#: for how long (seconds), and how much of it is breath.
_SPOKEN = {
    "yes": ((280, 2200, .07, 0.), (560, 1800, .16, 0.), (3000, 3600, .16, 1.)),
    "no": ((260, 1100, .09, 0.), (520, 950, .16, 0.), (320, 750, .14, 0.)),
    "help": ((700, 1500, .06, 1.), (580, 1750, .15, 0.), (360, 950, .10, 0.),
             (900, 1800, .03, 1.)),
    "maybe": ((260, 1000, .07, 0.), (480, 2000, .15, 0.), (250, 900, .05, 0.),
              (290, 2300, .18, 0.)),
}


def spoken(word: str, seed: int) -> bytes:
    """A made-up voice, for a run without a microphone. It says a word a
    little differently each time, and is no measure of how well real ones are
    understood."""
    rng = random.Random(seed)
    pitch, pace = rng.uniform(105, 125), rng.uniform(.85, 1.2)
    out = [rng.gauss(0, .002) for _ in range(int(RATE * rng.uniform(.1, .3)))]
    phase = 0.0
    past = [[0.0, 0.0], [0.0, 0.0]]
    parts = [(a * rng.uniform(.96, 1.04), b * rng.uniform(.96, 1.04), t, h)
             for a, b, t, h in _SPOKEN[word]]
    for n, (a, b, seconds, breath) in enumerate(parts):
        c, d = parts[min(n + 1, len(parts) - 1)][:2]
        count = int(RATE * seconds * pace)
        for k in range(count):
            phase += pitch * (1 + .1 * math.sin(k / count)) / RATE
            source = rng.gauss(0, .3) * breath + (1 - breath) * (
                1.0 if phase % 1 < .1 else -.1)
            share = max(0.0, k / count - .5)    # on the way to the next
            value = source
            for memory, one, two in zip(past, (a, b), (c, d)):
                middle = min(3700.0, one + (two - one) * share)
                r = math.exp(-math.pi * 110 / RATE)
                value = value * .25 + 2 * r * math.cos(
                    2 * math.pi * middle / RATE) * memory[0] \
                    - r * r * memory[1]
                memory[1], memory[0] = memory[0], value
            out.append(value)
    out += [rng.gauss(0, .002) for _ in range(int(RATE * .2))]
    top = max(map(abs, out))
    data = array.array("h", (int(v / top * 20000) for v in out))
    if sys.byteorder == "big":
        data.byteswap()
    file = io.BytesIO()
    with wave.open(file, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        wav.writeframes(data.tobytes())
    return file.getvalue()
