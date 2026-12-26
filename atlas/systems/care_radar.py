"""How high above the floor somebody is, from what a small radar hears.

A radar of this kind sends a tone that rises, and what comes back is mixed
with what goes out. The pitch of the mixture says how far away something is,
and the difference between two receivers, one above the other, at what angle.
Together they give a height, and a height that drops within a second and stays
near the floor is a fall. There is no picture in it.

``echo`` works out what the receivers would hear of a body made of five
points. This has not been tried with a radar.
"""

from __future__ import annotations

import array
import cmath
import math
import random
import sys
from typing import NamedTuple, Sequence

from .care_voice import fourier

SAMPLES = 256
#: Metres for each step of pitch, where the radar hangs, and frames a second.
STEP, MOUNTED, RATE = 0.0375, 1.4, 5
#: A fall ends below LOW metres, from above HIGH, within SUDDEN seconds, and
#: the person does not get up for STAYS seconds.
HIGH, LOW, SUDDEN, STAYS = 0.7, 0.32, 1.0, 8.0


class Feature(NamedTuple):
    """All that is kept for longer than three days."""

    at: float
    height: float           # metres above the floor, of the middle of a body
    distance: float
    strength: float


def echo(points: Sequence[tuple[float, float]], rng: random.Random,
         noise: float = .02) -> bytes:
    """What two receivers hear of points at a distance and a height."""
    out = array.array("h")
    turns = [rng.uniform(0, 2 * math.pi) for _ in points]
    for receiver in (0, 1):
        for n in range(SAMPLES):
            value = complex(rng.gauss(0, noise), rng.gauss(0, noise))
            for (away, height), turn in zip(points, turns):
                straight = math.hypot(away, height - MOUNTED)
                rise = (height - MOUNTED) / straight
                value += cmath.exp(1j * (
                    2 * math.pi * n * straight / STEP / SAMPLES + turn
                    + receiver * math.pi * rise)) / len(points)
            out.append(int(value.real * 9000))
            out.append(int(value.imag * 9000))
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes()


def feature(at: float, waveform: bytes) -> Feature:
    """Height and distance from one waveform."""
    raw = array.array("h", waveform)
    if sys.byteorder == "big":
        raw.byteswap()
    found = []
    for receiver in (0, 1):
        part = raw[receiver * 2 * SAMPLES:(receiver + 1) * 2 * SAMPLES]
        found.append(fourier([complex(part[n], part[n + 1]) * (
            .5 - .5 * math.cos(math.pi * n / SAMPLES))
            for n in range(0, len(part), 2)]))
    power = [abs(a) * abs(b) for a, b in zip(*found)]
    top = max(power)
    total = height = distance = 0.0
    for n, p in enumerate(power):
        if n < 4 or p < top * .05:
            continue
        rise = cmath.phase(found[1][n] * found[0][n].conjugate()) / math.pi
        away = n * STEP
        total += p
        height += p * (MOUNTED + away * rise)
        distance += p * away
    return Feature(at, height / total, distance / total, top)


def body(height: float, away: float, rng: random.Random, lying: bool = False,
         ) -> list[tuple[float, float]]:
    """Five points of somebody whose middle is at that height."""
    tall = .12 if lying else height * .8
    return [(away + (n - 2) * (.35 if lying else .03) + rng.gauss(0, .01),
             max(.03, height + (n - 2) / 2 * tall)) for n in range(5)]


def fell(features: Sequence[Feature]) -> float:
    """When somebody fell and stayed down, or nothing (0)."""
    # the middle of three, so that one wrong measurement is not a fall
    smooth = [Feature(b.at, sorted((a.height, b.height, c.height))[1],
                      b.distance, b.strength)
              for a, b, c in zip(features, features[1:], features[2:])]
    for n, now in enumerate(smooth):
        if now.height > LOW:
            continue
        before = [f for f in smooth[:n] if now.at - f.at <= SUDDEN]
        after = [f for f in smooth[n:] if f.at - now.at <= STAYS]
        if before and max(f.height for f in before) >= HIGH \
                and after[-1].at - now.at >= STAYS - 1 \
                and all(f.height <= LOW + .1 for f in after):
            return now.at
    return 0.0
