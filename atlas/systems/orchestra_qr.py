"""A QR code for a short address, drawn in a terminal or as an SVG.

Enough of ISO 18004 for what is needed here: bytes, versions 1 to 10, and error
correction of the levels L and M. A phone's camera reads it, so nobody has to
type an address with a long secret in it.
"""

from __future__ import annotations

from typing import Iterator, Sequence

from ..errors import AtlasError

Grid = list[list[bool]]

#: For each version from 1 on: how many bytes correct errors in each block, and
#: the blocks as (how many, bytes of data in each).
_BLOCKS: dict[str, tuple[tuple[int, tuple[tuple[int, int], ...]], ...]] = {
    "L": ((7, ((1, 19),)), (10, ((1, 34),)), (15, ((1, 55),)),
          (20, ((1, 80),)), (26, ((1, 108),)), (18, ((2, 68),)),
          (20, ((2, 78),)), (24, ((2, 97),)), (30, ((2, 116),)),
          (18, ((2, 68), (2, 69)))),
    "M": ((10, ((1, 16),)), (16, ((1, 28),)), (26, ((1, 44),)),
          (18, ((2, 32),)), (24, ((2, 43),)), (16, ((4, 27),)),
          (18, ((4, 31),)), (22, ((2, 38), (2, 39))),
          (22, ((3, 36), (2, 37))), (26, ((4, 43), (1, 44))))}
_CENTRES = ((), (6, 18), (6, 22), (6, 26), (6, 30), (6, 34), (6, 22, 38),
            (6, 24, 42), (6, 26, 46), (6, 28, 50))
_LEVELS = {"L": 1, "M": 0}

_EXP = [1] * 512
_LOG = [0] * 256
for _n in range(1, 256):
    _EXP[_n] = _EXP[_n - 1] << 1
    if _EXP[_n] > 255:
        _EXP[_n] ^= 0x11D
    if _n < 255:
        _LOG[_EXP[_n]] = _n
for _n in range(256, 512):
    _EXP[_n] = _EXP[_n - 255]


def correction(data: Sequence[int], count: int) -> list[int]:
    """The remainder that lets a reader mend what it could not see."""
    form = [1]
    for n in range(count):
        form = [(form[k] if k < len(form) else 0) ^ (
            _EXP[_LOG[form[k - 1]] + n] if k and form[k - 1] else 0)
            for k in range(len(form) + 1)]
    rest = list(data) + [0] * count
    for n in range(len(data)):
        if lead := rest[n]:
            for k in range(1, count + 1):
                if form[k]:
                    rest[n + k] ^= _EXP[_LOG[lead] + _LOG[form[k]]]
    return rest[len(data):]


def _codewords(data: bytes, version: int, level: str) -> list[int]:
    count, blocks = _BLOCKS[level][version - 1]
    room = sum(n * size for n, size in blocks)
    bits = f"0100{len(data):0{8 if version < 10 else 16}b}" + "".join(
        f"{b:08b}" for b in data)
    bits += "0" * min(4, room * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    words = [int(bits[n:n + 8], 2) for n in range(0, len(bits), 8)]
    words += [(0xEC, 0x11)[n % 2] for n in range(room - len(words))]
    parts, at = [], 0
    for n, size in blocks:
        for _ in range(n):
            parts.append(words[at:at + size])
            at += size
    mends = [correction(p, count) for p in parts]
    return [p[n] for n in range(max(map(len, parts))) for p in parts
            if n < len(p)] + [m[n] for n in range(count) for m in mends]


def _remainder(value: int, form: int, bits: int) -> int:
    rest = value << bits
    for n in range(rest.bit_length() - 1, bits - 1, -1):
        if rest >> n & 1:
            rest ^= form << (n - bits)
    return value << bits | rest


_MASKS = (lambda y, x: (y + x) % 2 == 0, lambda y, x: y % 2 == 0,
          lambda y, x: x % 3 == 0, lambda y, x: (y + x) % 3 == 0,
          lambda y, x: (y // 2 + x // 3) % 2 == 0,
          lambda y, x: y * x % 2 + y * x % 3 == 0,
          lambda y, x: (y * x % 2 + y * x % 3) % 2 == 0,
          lambda y, x: ((y + x) % 2 + y * x % 3) % 2 == 0)


def _frame(version: int) -> tuple[Grid, Grid]:
    """The fixed parts, and where they are."""
    size = 17 + 4 * version
    dark = [[False] * size for _ in range(size)]
    fixed = [[False] * size for _ in range(size)]

    def put(y: int, x: int, on: bool) -> None:
        if 0 <= y < size and 0 <= x < size:
            dark[y][x], fixed[y][x] = on, True
    for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):
        for y in range(-1, 8):
            for x in range(-1, 8):
                far = max(abs(y - 3), abs(x - 3))
                put(top + y, left + x, far in (0, 1, 3))
    for n in range(8, size - 8):
        put(6, n, n % 2 == 0)
        put(n, 6, n % 2 == 0)
    centres = _CENTRES[version - 1]
    for cy in centres:
        for cx in centres:
            if not (dark[cy][cx] or fixed[cy][cx]) or (
                    cy == 6) != (cx == 6) and 6 < max(cy, cx) < size - 8:
                for y in range(-2, 3):
                    for x in range(-2, 3):
                        put(cy + y, cx + x, max(abs(y), abs(x)) != 1)
    for n in range(9):                          # room for the format
        for y, x in ((8, n), (n, 8)):
            if not fixed[y][x]:
                put(y, x, False)
    for n in range(8):
        put(8, size - 1 - n, False)
        put(size - 1 - n, 8, False)
    put(size - 8, 8, True)
    if version >= 7:
        said = _remainder(version, 0x1F25, 12)
        for n in range(18):
            on = bool(said >> n & 1)
            put(n // 3, size - 11 + n % 3, on)
            put(size - 11 + n % 3, n // 3, on)
    return dark, fixed


def _path(size: int) -> Iterator[tuple[int, int]]:
    """Up and down in columns of two, from the right."""
    up = True
    x = size - 1
    while x > 0:
        if x == 6:
            x -= 1
        for y in (range(size - 1, -1, -1) if up else range(size)):
            yield y, x
            yield y, x - 1
        up = not up
        x -= 2


def _format(grid: Grid, level: str, mask: int) -> None:
    said = _remainder(_LEVELS[level] << 3 | mask, 0x537, 10) ^ 0x5412
    size = len(grid)
    for n in range(15):
        on = bool(said >> n & 1)
        a = (n, 8) if n < 6 else (n + 1, 8) if n < 8 else (8, 7) if n == 8 \
            else (8, 14 - n)
        b = (8, size - 1 - n) if n < 8 else (size - 15 + n, 8)
        for y, x in (a, b):
            grid[y][x] = on


def _harm(grid: Grid) -> int:
    """How hard it is to read: long runs, blocks, false corners, and too much
    of one colour."""
    size = len(grid)
    total = 0
    for rows in (grid, [list(c) for c in zip(*grid)]):
        for row in rows:
            run = 1
            for a, b in zip(row, [*row[1:], None]):
                if a == b:
                    run += 1
                else:
                    total += run - 2 if run >= 5 else 0
                    run = 1
            text = "".join("#" if d else "." for d in row)
            for form in ("#.###.#....", "....#.###.#"):
                at = text.find(form)
                while at >= 0:
                    total += 40
                    at = text.find(form, at + 1)
    for y in range(size - 1):
        for x in range(size - 1):
            total += 3 * (grid[y][x] == grid[y][x + 1] == grid[y + 1][x]
                          == grid[y + 1][x + 1])
    share = sum(map(sum, grid)) * 100 / size ** 2
    return total + int(abs(share - 50) // 5) * 10


def code(text: str, level: str = "M") -> Grid:
    """The squares of the code, True where they are dark."""
    data = text.encode()
    for version in range(1, 11):
        room = sum(n * s for n, s in _BLOCKS[level][version - 1][1])
        if len(data) + (2 if version < 10 else 3) <= room:
            break
    else:
        raise AtlasError(f"{len(data)} bytes are too many for a code here")
    bits = [w >> n & 1 for w in _codewords(data, version, level)
            for n in range(7, -1, -1)]
    base, fixed = _frame(version)
    best: tuple[int, Grid] | None = None
    for number, mask in enumerate(_MASKS):
        grid = [row[:] for row in base]
        rest = iter(bits)
        for y, x in _path(len(grid)):
            if not fixed[y][x]:
                grid[y][x] = bool(next(rest, 0)) ^ mask(y, x)
        _format(grid, level, number)
        harm = _harm(grid)
        if best is None or harm < best[0]:
            best = harm, grid
    assert best is not None
    return best[1]


def for_terminal(grid: Grid) -> str:
    """Two squares in each sign, light on dark, with the empty border that a
    camera needs."""
    size = len(grid)

    def light(y: int, x: int) -> bool:
        return not (0 <= y < size and 0 <= x < size and grid[y][x])
    return "\n".join("".join(
        " \u2584\u2580\u2588"[light(y, x) * 2 + light(y + 1, x)]
        for x in range(-2, size + 2)) for y in range(-2, size + 2, 2))


def as_svg(grid: Grid) -> str:
    size = len(grid) + 8
    path = "".join(f"M{x + 4} {y + 4}h1v1h-1z" for y, row in enumerate(grid)
                   for x, on in enumerate(row) if on)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} '
            f'{size}" shape-rendering="crispEdges" role="img" aria-label="A '
            f'code for the camera of a phone"><rect width="{size}" height='
            f'"{size}" fill="#fff"/><path d="{path}"/></svg>')
