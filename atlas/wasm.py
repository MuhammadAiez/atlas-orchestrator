"""WebAssembly in the standard library: an encoder, and a sandbox to run it.

Two catalogued systems ask for WebAssembly as a boundary. The Sovereign
Agent ships its trained model as a ``wasm32-unknown-unknown`` module, which
imports nothing. The Nexus Play Entertainment Graph hosts developers'
agents as modules that may call the host only through the scopes they
declare. Both run here, in one interpreter, so the boundary is written once.

What the sandbox guarantees, for any module it agrees to run:

* **It is given only what it was offered.** ``WasmModule.decode`` refuses an
  import the caller did not offer, by name and by type, before anything
  runs. A caller that offers nothing gets a module that can touch nothing
  but its own memory.
* **Its memory is bounds checked and cannot grow.** A load or store outside
  linear memory traps. ``memory.grow`` is not in the instruction set, and a
  module asking for more than ``MAX_PAGES`` pages is refused.
* **It runs on a fixed budget of fuel.** Every instruction, and every call
  to the host, burns one unit. A module that never stops is stopped.
* **Anything the interpreter does not implement is refused at load.** The
  instruction set below is a subset of WebAssembly 1.0, the part these
  systems' compilers emit. An instruction outside it is a refusal, not a
  trap halfway through a run.

This is a subset, not a runtime for code compiled from any language: no
tables, globals, ``if``/``else``, 64-bit integers or ``f32``. Nor does it
validate operand stacks as an engine does: a body that pops a value it
never pushed traps when it runs, rather than being refused at load. That
is why the tests run every module built here in Node.js's engine too, when
one is installed, and require both to agree. Node is how the first such
body was found.
"""

from __future__ import annotations

import math
import operator
import struct
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

__all__ = ["Asm", "F64", "FUEL", "HEADER", "I32", "MAX_PAGES", "PAGE",
           "Refused", "Trap", "WasmFunction", "WasmInstance", "WasmModule",
           "body", "fmax", "functype", "name", "section", "sleb", "uleb",
           "vec"]

HEADER = b"\0asm\x01\0\0\0"
I32, F64 = 0x7F, 0x7C
PAGE = 65536
MAX_PAGES = 16
FUEL = 2_000_000

#: A host function's signature: parameter types and result types.
Signature = tuple[tuple[int, ...], tuple[int, ...]]


class Refused(Exception):
    """A module the sandbox will not run, refused before anything ran."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(f"refused: {reason}")


class Trap(Exception):
    """The sandbox stopped a running module."""


# ---------------------------------------------------------------------------
# Writing modules
# ---------------------------------------------------------------------------

def uleb(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def sleb(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        done = (value == 0 and not byte & 0x40) or (value == -1
                                                    and byte & 0x40)
        out.append(byte | (0 if done else 0x80))
        if done:
            return bytes(out)


def vec(items: list[bytes]) -> bytes:
    return uleb(len(items)) + b"".join(items)


def name(text: str) -> bytes:
    raw = text.encode("utf-8")
    return uleb(len(raw)) + raw


def section(number: int, payload: bytes) -> bytes:
    return bytes([number]) + uleb(len(payload)) + payload


def functype(params: tuple[int, ...], results: tuple[int, ...]) -> bytes:
    return b"\x60" + vec([bytes([p]) for p in params]) + vec(
        [bytes([r]) for r in results])


def body(locals_: list[tuple[int, int]], code: bytes) -> bytes:
    out = vec([uleb(count) + bytes([kind]) for count, kind in locals_])
    out += code + b"\x0b"
    return uleb(len(out)) + out


class Asm:
    """Writes instructions for one function body."""

    def __init__(self) -> None:
        self.out = bytearray()

    def op(self, *codes: int) -> Asm:
        self.out += bytes(codes)
        return self

    def i32(self, value: int) -> Asm:
        self.out += b"\x41" + sleb(value)
        return self

    def f64(self, value: float) -> Asm:
        self.out += b"\x44" + struct.pack("<d", value)
        return self

    def get(self, index: int) -> Asm:
        self.out += b"\x20" + uleb(index)
        return self

    def set(self, index: int) -> Asm:
        self.out += b"\x21" + uleb(index)
        return self

    def call(self, index: int) -> Asm:
        self.out += b"\x10" + uleb(index)
        return self

    def address(self, base: int, row: int, width: int, col: int) -> Asm:
        """base + (row * width + col) * 8, from locals."""
        self.get(base).get(row).get(width).op(0x6C).get(col).op(0x6A)
        self.i32(3).op(0x74).op(0x6A)
        return self

    def count(self, var: int, limit: int, body: Callable[[], None]) -> Asm:
        """for var in range(limit): body()"""
        self.i32(0).set(var)
        self.op(0x02, 0x40, 0x03, 0x40)
        self.get(var).get(limit).op(0x4E, 0x0D, 0x01)
        body()
        self.get(var).i32(1).op(0x6A).set(var)
        self.op(0x0C, 0x00, 0x0B, 0x0B)
        return self

    def unless(self, condition: Callable[[], None],
               body: Callable[[], None]) -> Asm:
        """Run body unless condition leaves a non-zero i32.

        The condition is written inside the block: a block starts with an
        empty operand stack, so a value pushed before it is out of reach.
        """
        self.op(0x02, 0x40)
        condition()
        self.op(0x0D, 0x00)
        body()
        self.op(0x0B)
        return self


# ---------------------------------------------------------------------------
# Reading modules
# ---------------------------------------------------------------------------

#: The instructions the sandbox runs. Anything else is refused at load.
INSTRUCTIONS = {
    0x02: "block", 0x03: "loop", 0x0B: "end", 0x0C: "br", 0x0D: "br_if",
    0x0F: "return", 0x10: "call", 0x1A: "drop",
    0x20: "local.get", 0x21: "local.set", 0x22: "local.tee",
    0x28: "i32.load", 0x2B: "f64.load", 0x2C: "i32.load8_s",
    0x2D: "i32.load8_u", 0x36: "i32.store", 0x39: "f64.store",
    0x3A: "i32.store8",
    0x41: "i32.const", 0x44: "f64.const",
    0x45: "i32.eqz", 0x46: "i32.eq", 0x47: "i32.ne", 0x48: "i32.lt_s",
    0x4A: "i32.gt_s", 0x4C: "i32.le_s", 0x4E: "i32.ge_s",
    0x61: "f64.eq", 0x62: "f64.ne", 0x63: "f64.lt", 0x64: "f64.gt",
    0x65: "f64.le", 0x66: "f64.ge",
    0x6A: "i32.add", 0x6B: "i32.sub", 0x6C: "i32.mul", 0x6D: "i32.div_s",
    0x6F: "i32.rem_s", 0x74: "i32.shl",
    0x99: "f64.abs", 0x9A: "f64.neg", 0x9C: "f64.floor", 0x9F: "f64.sqrt",
    0xA0: "f64.add", 0xA1: "f64.sub", 0xA2: "f64.mul", 0xA3: "f64.div",
    0xA5: "f64.max", 0xAA: "i32.trunc_f64_s", 0xB7: "f64.convert_i32_s",
}

_WIDTH = {0x28: 4, 0x36: 4, 0x2B: 8, 0x39: 8, 0x2C: 1, 0x2D: 1, 0x3A: 1}


class _Reader:
    def __init__(self, data: bytes, pos: int = 0, end: int | None = None):
        self.data = data
        self.pos = pos
        self.end = len(data) if end is None else end

    def byte(self) -> int:
        if self.pos >= self.end:
            raise Refused("it ends in the middle of a section")
        value = self.data[self.pos]
        self.pos += 1
        return value

    def uleb(self) -> int:
        result = shift = 0
        while True:
            byte = self.byte()
            result |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                return result

    def sleb(self) -> int:
        result = shift = 0
        while True:
            byte = self.byte()
            result |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                if byte & 0x40:
                    result -= 1 << shift
                return result

    def raw(self, n: int) -> bytes:
        if self.pos + n > self.end:
            raise Refused("it ends in the middle of a section")
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def name(self) -> str:
        return self.raw(self.uleb()).decode("utf-8")


@dataclass
class WasmFunction:
    params: tuple[int, ...]
    results: tuple[int, ...]
    locals: tuple[int, ...]
    code: list[tuple[int, Any, int]]
    ends: dict[int, int]


@dataclass
class WasmModule:
    """A decoded module the sandbox has agreed to run.

    ``imports`` are the host functions it was granted, in its function index
    space before its own ``functions``.
    """

    functions: list[WasmFunction]
    pages: int
    exports: dict[str, tuple[int, int]]
    data: list[tuple[int, bytes]]
    size: int
    imports: list[tuple[str, Signature]] = field(default_factory=list)

    @classmethod
    def decode(cls, wasm: bytes,
               offered: Mapping[str, Signature] | None = None,
               ) -> WasmModule:
        """Read a module, and refuse anything the sandbox does not offer.

        ``offered`` maps ``"module.name"`` to the signature of each host
        function the caller is prepared to give. An import of anything else,
        or of an offered name at another signature, is refused. So are the
        instructions and sections the interpreter does not implement, and
        more memory than it gives.
        """
        offered = dict(offered or {})
        if wasm[:8] != HEADER:
            raise Refused("it is not WebAssembly version 1")
        reader = _Reader(wasm, 8)
        types: list[Signature] = []
        indices: list[int] = []
        imports: list[tuple[str, Signature]] = []
        pages = 0
        exports: dict[str, tuple[int, int]] = {}
        bodies: list[WasmFunction] = []
        data: list[tuple[int, bytes]] = []
        while reader.pos < len(wasm):
            number = reader.byte()
            size = reader.uleb()
            part = _Reader(wasm, reader.pos, reader.pos + size)
            reader.pos += size
            if number == 0:
                continue
            if number == 1:
                for _ in range(part.uleb()):
                    if part.byte() != 0x60:
                        raise Refused("a type is not a function")
                    params = tuple(part.byte() for _ in range(part.uleb()))
                    results = tuple(part.byte() for _ in range(part.uleb()))
                    types.append((params, results))
            elif number == 2:
                for _ in range(part.uleb()):
                    full = f"{part.name()}.{part.name()}"
                    if full not in offered:
                        raise Refused(f"it imports {full}; " + (
                            "the sandbox offers no host functions"
                            if not offered else "the host offers only "
                            + ", ".join(sorted(offered))))
                    if part.byte() != 0x00:
                        raise Refused(f"{full} is imported as something "
                                      f"other than a function")
                    signature = types[part.uleb()]
                    if signature != offered[full]:
                        raise Refused(f"{full} is imported at another "
                                      f"signature than the host offers")
                    imports.append((full, signature))
            elif number == 3:
                indices = [part.uleb() for _ in range(part.uleb())]
            elif number == 5:
                for _ in range(part.uleb()):
                    flag = part.byte()
                    pages = part.uleb()
                    if flag:
                        part.uleb()
                if pages > MAX_PAGES:
                    raise Refused(f"it asks for {pages} pages of memory; the "
                                  f"sandbox gives {MAX_PAGES}")
            elif number == 7:
                for _ in range(part.uleb()):
                    label = part.name()
                    exports[label] = (part.byte(), part.uleb())
            elif number == 10:
                for index in range(part.uleb()):
                    params, results = types[indices[index]]
                    bodies.append(cls._function(part, params, results))
            elif number == 11:
                for _ in range(part.uleb()):
                    if part.byte() != 0:
                        raise Refused("a data segment is passive")
                    if part.byte() != 0x41:
                        raise Refused("a data offset is not a constant")
                    offset = part.sleb()
                    if part.byte() != 0x0B:
                        raise Refused("a data offset is not a constant")
                    data.append((offset, part.raw(part.uleb())))
            else:
                raise Refused(f"section {number} is outside what the "
                              f"sandbox runs")
        return cls(bodies, pages, exports, data, len(wasm), imports)

    @staticmethod
    def _function(part: _Reader, params: tuple[int, ...],
                  results: tuple[int, ...]) -> WasmFunction:
        size = part.uleb()
        code_reader = _Reader(part.data, part.pos, part.pos + size)
        part.pos += size
        local_types: list[int] = []
        for _ in range(code_reader.uleb()):
            count, kind = code_reader.uleb(), code_reader.byte()
            local_types += [kind] * count
        code: list[tuple[int, Any, int]] = []
        ends: dict[int, int] = {}
        open_blocks: list[int] = []
        while code_reader.pos < code_reader.end:
            op = code_reader.byte()
            if op not in INSTRUCTIONS:
                raise Refused(f"instruction 0x{op:02x} is outside the "
                              f"sandbox's instruction set")
            a: Any = 0
            if op in (0x02, 0x03):
                if code_reader.byte() != 0x40:
                    raise Refused("a block returns a value")
                open_blocks.append(len(code))
            elif op == 0x0B:
                if open_blocks:
                    ends[open_blocks.pop()] = len(code)
                elif code_reader.pos < code_reader.end:
                    raise Refused("there is code after a function's end")
            elif op in (0x0C, 0x0D, 0x10, 0x20, 0x21, 0x22):
                a = code_reader.uleb()
            elif op in _WIDTH:
                code_reader.uleb()
                a = code_reader.uleb()
            elif op == 0x41:
                a = code_reader.sleb()
            elif op == 0x44:
                a = struct.unpack("<d", code_reader.raw(8))[0]
            code.append((op, a, 0))
        if open_blocks or not code or code[-1][0] != 0x0B:
            raise Refused("a function body is not closed")
        return WasmFunction(params, results, tuple(local_types), code, ends)


# ---------------------------------------------------------------------------
# Running modules
# ---------------------------------------------------------------------------

def fmax(a: float, b: float) -> float:
    """WebAssembly's f64.max: NaN wins, and +0 beats -0."""
    if a != a or b != b:
        return math.nan
    if a == 0.0 and b == 0.0:
        return b if math.copysign(1.0, a) < 0 else a
    return a if a > b else b


def _i32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - (1 << 32) if value & 0x80000000 else value


def _divide(a: float, b: float) -> float:
    """f64.div: no error for zero, as IEEE 754 has it."""
    if b != 0.0:
        return a / b
    if a == 0.0 or a != a:
        return math.nan
    return math.copysign(math.inf, a) * math.copysign(1.0, b)


def _quotient(a: int, b: int) -> int:
    """i32.div_s: towards zero, trapping where there is no answer."""
    if b == 0:
        raise Trap("integer divide by zero")
    if a == -(1 << 31) and b == -1:
        raise Trap("integer overflow")
    return abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)


def _remainder(a: int, b: int) -> int:
    if b == 0:
        raise Trap("integer divide by zero")
    return abs(a) % abs(b) * (-1 if a < 0 else 1)


def _truncate(a: float) -> int:
    if a != a:
        raise Trap("invalid conversion to integer")
    if not -2147483649.0 < a < 2147483648.0:
        raise Trap("integer overflow")
    return int(a)


_COMPARE: dict[int, Callable[[Any, Any], bool]] = {
    0x46: operator.eq, 0x47: operator.ne, 0x48: operator.lt,
    0x4A: operator.gt, 0x4C: operator.le, 0x4E: operator.ge,
    0x61: operator.eq, 0x62: operator.ne, 0x63: operator.lt,
    0x64: operator.gt, 0x65: operator.le, 0x66: operator.ge}
_BINARY: dict[int, Callable[[Any, Any], Any]] = {
    0x6D: _quotient, 0x6F: _remainder, 0xA1: operator.sub, 0xA3: _divide}
_UNARY: dict[int, Callable[[Any], Any]] = {
    0x99: abs, 0x9A: operator.neg,
    0x9C: lambda x: (x if x == 0.0 or not math.isfinite(x) else math.copysign(
        float(math.floor(x)), x)),
    0x9F: lambda x: (x if x == 0.0 else math.sqrt(x) if x > 0.0
                     else math.nan),
    0xAA: _truncate, 0xB7: float}


class WasmInstance:
    """A running module: its own memory, its host functions, and fuel.

    ``host`` gives the Python callable behind each import the module was
    granted at decode. Each takes the arguments as integers or floats and
    returns a list of results.
    """

    def __init__(self, module: WasmModule, fuel: int = FUEL,
                 host: Mapping[str, Callable[..., list[Any]]] | None = None):
        self.module = module
        self.memory = bytearray(module.pages * PAGE)
        self.fuel = fuel
        self.burned = 0
        self.depth = 0
        host = dict(host or {})
        missing = [full for full, _ in module.imports if full not in host]
        if missing:
            raise Refused(f"no host function is bound to {missing[0]}")
        self.host = [host[full] for full, _ in module.imports]
        for offset, chunk in module.data:
            if offset < 0 or offset + len(chunk) > len(self.memory):
                raise Refused("a data segment lies outside memory")
            self.memory[offset:offset + len(chunk)] = chunk

    def call(self, export: str, *args: Any) -> list[Any]:
        kind, index = self.module.exports.get(export, (None, None))
        if kind != 0x00 or index is None:
            raise Trap(f"no exported function {export!r}")
        try:
            return self._invoke(index, list(args))
        except (IndexError, KeyError, struct.error) as exc:
            raise Trap(f"invalid module: {type(exc).__name__}") from exc

    def read_f64s(self, offset: int, count: int) -> list[float]:
        return list(struct.unpack_from(f"<{count}d", self.memory, offset))

    def read_i32(self, offset: int) -> int:
        return struct.unpack_from("<i", self.memory, offset)[0]

    def _address(self, base: int, offset: int, width: int = 8) -> int:
        address = (base & 0xFFFFFFFF) + offset
        if address + width > len(self.memory):
            raise Trap("out of bounds memory access")
        return address

    def _burn(self) -> None:
        if self.burned >= self.fuel:
            raise Trap("out of fuel")
        self.burned += 1

    def _invoke(self, index: int, args: list[Any]) -> list[Any]:
        imported = len(self.module.imports)
        if index < imported:
            self._burn()
            _, (_, results) = self.module.imports[index]
            returned = list(self.host[index](*args))
            if len(returned) != len(results):
                raise Trap(f"host function {self.module.imports[index][0]} "
                           f"returned {len(returned)} values")
            return returned
        self.depth += 1
        if self.depth > 64:
            raise Trap("call stack exhausted")
        fn = self.module.functions[index - imported]
        local = args + [0.0 if t == F64 else 0 for t in fn.locals]
        stack: list[Any] = []
        labels: list[tuple[int, int, bool]] = []
        code, pc = fn.code, 0
        while True:
            self._burn()
            op, a, _ = code[pc]
            pc += 1
            if op == 0x20:
                stack.append(local[a])
            elif op == 0x21:
                local[a] = stack.pop()
            elif op == 0x41 or op == 0x44:
                stack.append(a)
            elif op == 0x6A:
                y = stack.pop()
                stack.append(_i32(stack.pop() + y))
            elif op == 0x6B:
                y = stack.pop()
                stack.append(_i32(stack.pop() - y))
            elif op == 0x6C:
                y = stack.pop()
                stack.append(_i32(stack.pop() * y))
            elif op == 0x74:
                y = stack.pop()
                stack.append(_i32(stack.pop() << (y & 31)))
            elif op == 0x2B:
                at = self._address(stack.pop(), a)
                stack.append(struct.unpack_from("<d", self.memory, at)[0])
            elif op == 0x39:
                value = stack.pop()
                at = self._address(stack.pop(), a)
                struct.pack_into("<d", self.memory, at, value)
            elif op == 0x28:
                at = self._address(stack.pop(), a, 4)
                stack.append(struct.unpack_from("<i", self.memory, at)[0])
            elif op == 0x36:
                value = stack.pop()
                at = self._address(stack.pop(), a, 4)
                struct.pack_into("<i", self.memory, at, _i32(value))
            elif op == 0xA0:
                y = stack.pop()
                stack.append(stack.pop() + y)
            elif op == 0xA2:
                y = stack.pop()
                stack.append(stack.pop() * y)
            elif op == 0xA5:
                y = stack.pop()
                stack.append(fmax(stack.pop(), y))
            elif op in _COMPARE:
                y = stack.pop()
                stack.append(1 if _COMPARE[op](stack.pop(), y) else 0)
            elif op in _BINARY:
                y = stack.pop()
                stack.append(_BINARY[op](stack.pop(), y))
            elif op in _UNARY:
                stack.append(_UNARY[op](stack.pop()))
            elif op == 0x2C or op == 0x2D:
                at = self._address(stack.pop(), a, 1)
                byte = self.memory[at]
                stack.append(byte - 256 if op == 0x2C and byte > 127
                             else byte)
            elif op == 0x3A:
                value = stack.pop()
                at = self._address(stack.pop(), a, 1)
                self.memory[at] = value & 0xFF
            elif op == 0x45:
                stack.append(1 if stack.pop() == 0 else 0)
            elif op == 0x02:
                labels.append((fn.ends[pc - 1] + 1, len(stack), False))
            elif op == 0x03:
                labels.append((pc, len(stack), True))
            elif op == 0x0B:
                if not labels:
                    break
                labels.pop()
            elif op == 0x0C or (op == 0x0D and stack.pop() != 0):
                target, height, is_loop = labels[-1 - a]
                del stack[height:]
                del labels[len(labels) - a - (0 if is_loop else 1):]
                pc = target
            elif op == 0x0D:
                pass
            elif op == 0x22:
                local[a] = stack[-1]
            elif op == 0x1A:
                stack.pop()
            elif op == 0x10:
                if a < imported:
                    params = self.module.imports[a][1][0]
                else:
                    params = self.module.functions[a - imported].params
                count = len(params)
                call_args = stack[len(stack) - count:] if count else []
                del stack[len(stack) - count:]
                stack.extend(self._invoke(a, call_args))
            elif op == 0x0F:
                break
        self.depth -= 1
        return stack[len(stack) - len(fn.results):] if fn.results else []
