"""The WebAssembly sandbox in the library, on its own terms.

The systems that use it test what they do with it. These test the boundary
itself: a module is given only the host functions it was offered, at the
signatures offered, and everything it runs is bounded.
"""

from __future__ import annotations

import base64
import itertools
import json
import math
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from atlas import wasm
from atlas.wasm import F64, I32, PAGE, Asm, Refused, Trap, WasmInstance, \
    WasmModule

NODE = shutil.which("node")
NOTE = (("env", "note"), ((I32,), ()))


def module(code: bytes, *, imports: list[tuple[tuple[str, str],
                                                  wasm.Signature]] = (),
           params: tuple[int, ...] = (), results: tuple[int, ...] = (),
           locals_: list[tuple[int, int]] = (), pages: int = 1) -> bytes:
    """One exported function, ``run``, after the given imports."""
    signatures = [sig for _, sig in imports] + [(params, results)]
    types = [wasm.functype(p, r) for p, r in signatures]
    entries = [wasm.name(m) + wasm.name(n) + b"\x00" + wasm.uleb(i)
               for i, ((m, n), _) in enumerate(imports)]
    return (wasm.HEADER
            + wasm.section(1, wasm.vec(types))
            + (wasm.section(2, wasm.vec(entries)) if entries else b"")
            + wasm.section(3, wasm.vec([wasm.uleb(len(imports))]))
            + wasm.section(5, wasm.vec([b"\x00" + wasm.uleb(pages)]))
            + wasm.section(7, wasm.vec([wasm.name("run") + b"\x00"
                                        + wasm.uleb(len(imports)),
                                        wasm.name("memory") + b"\x02"
                                        + wasm.uleb(0)]))
            + wasm.section(10, wasm.vec([wasm.body(list(locals_), code)])))


def noting_module() -> bytes:
    """run(x): note(x - 3) if x > 3, then note(1) if x == 7. Keeps a count
    of calls at address 0."""
    asm = Asm()
    asm.unless(lambda: asm.get(0).i32(3).op(0x4A, 0x45),
               lambda: asm.get(0).i32(3).op(0x6B).call(0))
    asm.unless(lambda: asm.get(0).i32(7).op(0x47),
               lambda: asm.i32(1).call(0))
    asm.i32(0).i32(0).op(0x28, 0x02, 0x00).i32(1).op(0x6A).op(0x36, 0x02,
                                                             0x00)
    return module(bytes(asm.out), imports=[NOTE], params=(I32,))


class TestTheEncoding(unittest.TestCase):
    def test_leb128_matches_the_specification_examples(self):
        self.assertEqual(wasm.uleb(624485), bytes([0xE5, 0x8E, 0x26]))
        self.assertEqual(wasm.sleb(-123456), bytes([0xC0, 0xBB, 0x78]))
        self.assertEqual(wasm.sleb(63), b"\x3f")
        self.assertEqual(wasm.sleb(64), b"\xc0\x00")
        for value in (0, 1, -1, 300, -300, 2**31 - 1, -2**31):
            self.assertEqual(wasm._Reader(wasm.sleb(value)).sleb(), value)


class TestOnlyWhatIsOffered(unittest.TestCase):
    def test_nothing_offered_nothing_imported(self):
        with self.assertRaises(Refused) as caught:
            WasmModule.decode(noting_module())
        self.assertIn("env.note", caught.exception.reason)
        self.assertIn("offers no host functions", caught.exception.reason)

    def test_an_import_outside_the_offer_is_refused_by_name(self):
        with self.assertRaises(Refused) as caught:
            WasmModule.decode(noting_module(),
                              {"env.other": ((I32,), ())})
        self.assertIn("offers only env.other", caught.exception.reason)

    def test_an_offered_name_at_another_signature_is_refused(self):
        with self.assertRaises(Refused) as caught:
            WasmModule.decode(noting_module(), {"env.note": ((), ())})
        self.assertIn("another signature", caught.exception.reason)

    def test_an_offered_import_is_granted_and_bound(self):
        decoded = WasmModule.decode(noting_module(),
                                    {"env.note": ((I32,), ())})
        self.assertEqual(decoded.imports, [("env.note", ((I32,), ()))])

    def test_a_granted_import_must_be_bound_to_run(self):
        decoded = WasmModule.decode(noting_module(),
                                    {"env.note": ((I32,), ())})
        with self.assertRaises(Refused):
            WasmInstance(decoded)

    def test_a_memory_import_is_refused(self):
        entry = (wasm.name("env") + wasm.name("note") + b"\x02\x00\x01")
        raw = (wasm.HEADER + wasm.section(1, wasm.vec([wasm.functype(
            (I32,), ())])) + wasm.section(2, wasm.vec([entry])))
        with self.assertRaises(Refused) as caught:
            WasmModule.decode(raw, {"env.note": ((I32,), ())})
        self.assertIn("other than a function", caught.exception.reason)


class TestTheHostCalls(unittest.TestCase):
    def run_with(self, x: int, fuel: int = wasm.FUEL):
        notes: list[int] = []
        instance = WasmInstance(
            WasmModule.decode(noting_module(), {"env.note": ((I32,), ())}),
            fuel=fuel, host={"env.note": lambda v: notes.append(v) or []})
        instance.call("run", x)
        return notes, instance

    def test_the_module_decides_what_reaches_the_host(self):
        self.assertEqual(self.run_with(2)[0], [])
        self.assertEqual(self.run_with(5)[0], [2])
        self.assertEqual(self.run_with(7)[0], [4, 1])

    def test_memory_keeps_state_between_calls(self):
        notes, instance = self.run_with(5)
        instance.call("run", 9)
        self.assertEqual(instance.read_i32(0), 2)

    def test_a_host_call_burns_fuel(self):
        """x = 7 enters both bodies: get, const, sub, call and the host
        call for the first, const, call and the host call for the second,
        and each block's end, which a taken br_if skips. That is ten more
        units than x = 2, which enters neither."""
        _, quiet = self.run_with(2)
        _, busy = self.run_with(7)
        self.assertEqual(busy.burned - quiet.burned, 10)

    def test_fuel_runs_out_at_the_host_call_and_the_host_sees_nothing(self):
        """x = 5 reaches its call after ten instructions; the eleventh unit
        is the host call."""
        for fuel, reached in ((10, []), (11, [2])):
            with self.subTest(fuel=fuel):
                notes: list[int] = []
                instance = WasmInstance(
                    WasmModule.decode(noting_module(),
                                      {"env.note": ((I32,), ())}),
                    fuel=fuel,
                    host={"env.note": lambda v: notes.append(v) or []})
                with self.assertRaises(Trap) as caught:
                    instance.call("run", 5)
                self.assertEqual(str(caught.exception), "out of fuel")
                self.assertEqual(notes, reached)

    def test_a_host_function_returning_the_wrong_count_traps(self):
        instance = WasmInstance(
            WasmModule.decode(noting_module(), {"env.note": ((I32,), ())}),
            host={"env.note": lambda v: [v]})
        with self.assertRaises(Trap):
            instance.call("run", 5)


class TestTheInstructions(unittest.TestCase):
    def run_code(self, asm: Asm, *args: int, params=(), results=(I32,)):
        decoded = WasmModule.decode(module(bytes(asm.out), params=params,
                                           results=results))
        return WasmInstance(decoded).call("run", *args)

    def test_comparisons_and_subtraction_are_signed(self):
        cases = {0x46: (3, 3, 1), 0x47: (3, 3, 0), 0x48: (-1, 0, 1),
                 0x4A: (-1, 0, 0), 0x4E: (0, 0, 1), 0x6B: (2, 5, -3)}
        for op, (x, y, want) in cases.items():
            with self.subTest(wasm.INSTRUCTIONS[op]):
                got = self.run_code(Asm().get(0).get(1).op(op), x, y,
                                    params=(I32, I32))
                self.assertEqual(got, [want])

    def test_subtraction_wraps_at_32_bits(self):
        self.assertEqual(self.run_code(Asm().i32(-2**31).i32(1).op(0x6B)),
                         [2**31 - 1])

    def test_an_i32_store_at_the_last_slot_is_allowed_and_one_past_traps(self):
        last = Asm().i32(PAGE - 4).i32(9).op(0x36, 0x02, 0x00).i32(0)
        self.assertEqual(self.run_code(last), [0])
        past = Asm().i32(PAGE - 3).i32(9).op(0x36, 0x02, 0x00).i32(0)
        with self.assertRaises(Trap) as caught:
            self.run_code(past)
        self.assertEqual(str(caught.exception), "out of bounds memory access")

    def test_code_after_the_end_is_refused(self):
        """V8 refuses it. This ran it, until a test asked both."""
        with self.assertRaisesRegex(Refused, "after a function's end"):
            WasmModule.decode(module(bytes(Asm().op(0x0B).i32(1).op(0x1A)
                                           .out)))

    def test_an_instruction_outside_the_set_is_refused_at_load(self):
        with self.assertRaises(Refused) as caught:
            WasmModule.decode(module(bytes(Asm().i32(1).op(0x04, 0x40, 0x0B)
                                           .out)))
        self.assertIn("0x04", caught.exception.reason)


@unittest.skipUnless(NODE, "Node.js is not installed")
class TestNodeAgrees(unittest.TestCase):
    def test_v8_makes_the_same_host_calls(self):
        folder = Path(tempfile.mkdtemp())
        try:
            path = folder / "m.wasm"
            path.write_bytes(noting_module())
            script = (
                "const b=require('fs').readFileSync(process.argv[1]);"
                "const notes=[];"
                "WebAssembly.instantiate(b,{env:{note:v=>notes.push(v)}})"
                ".then(({instance})=>{for(const x of [2,5,7,9])"
                "instance.exports.run(x);"
                "const count=new Int32Array(instance.exports.memory.buffer,0,1)"
                "[0];console.log(JSON.stringify([notes,count]));});")
            out = subprocess.run([NODE, "-e", script, str(path)],
                                 capture_output=True, text=True, timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)
            notes: list[int] = []
            instance = WasmInstance(
                WasmModule.decode(noting_module(), {"env.note": ((I32,), ())}),
                host={"env.note": lambda v: notes.append(v) or []})
            for x in (2, 5, 7, 9):
                instance.call("run", x)
            self.assertEqual(json.loads(out.stdout),
                             [notes, instance.read_i32(0)])
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_v8_computes_every_number_the_same(self):
        """Each instruction on the values where implementations differ."""
        nan, inf = math.nan, math.inf
        floats = [0.0, -0.0, 1.5, -1.5, 2.0, -7.25, 0.1, 1e308, -1e308, 5e-324,
                  inf, -inf, nan, 2147483647.9, -2147483648.9, 2147483648.0]
        ints = [0, 1, -1, 7, -7, 2, 255, 256, 2147483647, -2147483648]
        cases = [(op, I32, I32, pair) for op in (
            0x46, 0x47, 0x48, 0x4A, 0x4C, 0x4E, 0x6A, 0x6B, 0x6C, 0x6D, 0x6F)
            for pair in itertools.product(ints, ints)]
        cases += [(op, F64, I32, pair) for op in range(0x61, 0x67)
                  for pair in itertools.product(floats, floats)]
        cases += [(op, F64, F64, pair) for op in (0xA0, 0xA1, 0xA2, 0xA3, 0xA5)
                  for pair in itertools.product(floats, floats)]
        cases += [(op, F64, F64, (x,)) for op in (0x99, 0x9A, 0x9C, 0x9F)
                  for x in floats]
        cases += [(0xAA, F64, I32, (x,)) for x in floats]
        cases += [(0xB7, I32, F64, (x,)) for x in ints]
        ours, asked = [], {}
        for op, takes, gives, args in cases:
            key = f"{op},{len(args)}"
            if key not in asked:
                code = Asm()
                for n in range(len(args)):
                    code.get(n)
                asked[key] = module(bytes(code.op(op).out),
                                    params=(takes,) * len(args),
                                    results=(gives,))
            instance = WasmInstance(WasmModule.decode(asked[key]))
            try:
                [value] = instance.call("run", *args)
                ours.append("nan" if value != value else value.hex()
                            if isinstance(value, float) else value)
            except Trap:
                ours.append("trap")
        bits = "[" + ",".join(json.dumps([
            f"{op},{len(args)}", [a.hex() if isinstance(a, float) else a
                                  for a in args]])
            for op, _, _, args in cases) + "]"
        script = (
            "const [m,cases]=JSON.parse(require('fs').readFileSync(0,'utf8'));"
            "const hex=s=>{if(typeof s==='number')return s;"
            "if(s==='nan')return NaN;if(s==='inf')return Infinity;"
            "if(s==='-inf')return -Infinity;"
            "const [,g,a,b,e]=/^(-?)0x(\\d)\\.([0-9a-f]+)p([+-]\\d+)$/.exec(s);"
            "const v=parseInt(a+b,16)*2**(-52);"
            "const p=Number(e);const r=p<-1000?v*2**-1000*2**(p+1000):v*2**p;"
            "return g?-r:r;};"
            "const run={};for(const k in m)run[k]=new WebAssembly.Instance("
            "new WebAssembly.Module(Buffer.from(m[k],'base64'))).exports.run;"
            "const f=new Float64Array(1),u=new BigUint64Array(f.buffer);"
            "console.log(JSON.stringify(cases.map(([k,a])=>{try{"
            "const r=run[k](...a.map(hex));f[0]=r;"
            "return r!==r?'nan':u[0].toString();}"
            "catch(e){return 'trap';}})));")
        done = subprocess.run(
            [NODE, "-e", script], capture_output=True, text=True, timeout=60,
            input=json.dumps([{k: base64.b64encode(v).decode()
                               for k, v in asked.items()},
                              json.loads(bits)]))
        self.assertEqual(done.returncode, 0, done.stderr)
        theirs = json.loads(done.stdout)
        self.assertGreater(len(cases), 3500)
        for case, mine, real in zip(cases, ours, theirs):
            if mine not in ("nan", "trap"):
                number = float.fromhex(mine) if isinstance(mine, str) \
                    else float(mine)
                mine = str(struct.unpack("<Q", struct.pack("<d", number))[0])
            self.assertEqual(mine, real, f"0x{case[0]:02x} {case[3]}")


if __name__ == "__main__":
    unittest.main()
