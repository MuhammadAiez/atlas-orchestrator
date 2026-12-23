"""The C++ subset compiler, held to clang++, g++ and nm where they exist.

``REFUSED`` and ``ACCEPTED`` were both checked against real compilers, and are
again wherever one is installed.
"""

from __future__ import annotations

import json
import math
import os
import random
import re
import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from atlas.systems import c_finance_ai_skills as cf
from atlas.systems.c_finance_compiler import (CompileError, Out, compile_cpp,
                                              mangle, Type)
from atlas.wasm import Trap

HEAD = ("#include <algorithm>\n#include <array>\n#include <cmath>\n"
        "#include <cstddef>\n#include <cstdint>\n#include <cstdlib>\n"
        "#include <numbers>\n")
FLAGS = ["-std=c++20", "-Wall", "-Wextra", "-Wconversion", "-Wsign-compare",
         "-Wno-sign-conversion", "-Werror"]

#: source, arguments, and what f returns.
ACCEPTED = (
    ("int f(int a, int b) { return a % b - a / b; }", (-17, 5), 1),
    ("double f(int n) { double s = 0.0; for (int i = 0; i < n; ++i) "
     "{ s += i * 0.5; } return s; }", (5,), 5.0),
    ("int f(int n) { int c = 0; while (true) { if (n <= 1) { break; } "
     "n = n % 2 == 0 ? n / 2 : 3 * n + 1; ++c; } return c; }", (27,), 111),
    ("int f(int n) { int c = 0; for (int i = 0; i < n; i++) "
     "{ if (i % 3 == 0) continue; c += i; } return c; }", (10,), 27),
    ("double f(double x) { if (x > 0.0) { return std::log(x); } else "
     "{ return -std::exp(x); } }", (0.0,), -1.0),
    ("double f(double x) { const auto y = x * x; std::array<double, 4> v{}; "
     "v[0] = y; v[3] += 1.0; return v[0] + v[3] + v[1]; }", (3.0,), 10.0),
    ("double f(int n) { double v[8]; for (int i = 0; i < 8; ++i) "
     "{ v[i] = static_cast<double>(i * n); } return v[n % 8]; }", (3,), 9.0),
    ("using real = double;\nconstexpr real kTwo = 2.0;\n[[nodiscard]] real "
     "f(real x) noexcept { return x * kTwo + std::numbers::pi; }", (0.0,),
     math.pi),
    ("inline constexpr double kHalf = 1.0 / 2;\nstatic double half(double x) "
     "{ return x * kHalf; }\ndouble f(double x) { return half(half(x)); }",
     (8.0,), 2.0),
    ("long f(long a, int b) { return a + b; }", (4, -6), -2),
    ("double f(double a, double b) { return std::max(a, b) - "
     "std::min(a, 1.0); }", (3.0, 7.0), 6.0),
    ("int f(double x) { return static_cast<int>(x) + (int)x; }", (-2.9,), -4),
    ("double f(int a) { return (double)a / 3; }", (6,), 2.0),
    ("int f(bool b) { return b + 1; }", (1,), 2),
    ("int f(int a) { int b = -a; b -= 2; b *= 3; b--; return b; }", (4,),
     -19),
    ("double f() { return .5 + 1e3 + 2.; }", (), 1002.5),
    ("int f(int x) { if (x > 0) return 1; else if (x < 0) return -1; else "
     "return 0; }", (-9,), -1),
    ("int f(int x) { /* c */ return x; // d\n}", (6,), 6),
    ("bool f(int a, int b) { return (a > 0 && b / a > 2) || !(b < 0); }",
     (0, -1), 0),
    ("double f(double x) { return x < 0 ? -x : x; }", (-2.5,), 2.5),
    ("int f(int n) { int s = 0; for (int i = 0; i < n; ++i) for (int j = i; "
     "j < n; ++j) s += i * j; return s; }", (4,), 25),
)
#: source, and words of the first error.
REFUSED = (
    ("double f(double x) { return y; }", "undeclared identifier 'y'"),
    ("double f(double x) { return x }", "expected ';'"),
    ("int f(double x) { return x; }", "-Wfloat-conversion"),
    ("int f(int x) { int y = x; return 1; }", "unused variable 'y'"),
    ("int f(int x) { if (x > 0) { int y = x; } return x; }",
     "unused variable 'y'"),
    ("double f(double x, double y) { return x; }", "unused parameter 'y'"),
    ("int f(const int* p) { p[0] = 1; return p[0]; }", "pointer to const"),
    ("double f(double x) { const double y = x; y = 2.0; return y; }",
     "const-qualified"),
    ("double f(double x) { return std::max(x, 1); }", "different types"),
    ("double g(double x) { return x; }\ndouble f(double x) "
     "{ return g(x, x); }", "it takes 1 argument"),
    ("double f(double x) { return h(x); }", "undeclared identifier 'h'"),
    ("bool f(int a, std::size_t n) { return a < n; }", "-Wsign-compare"),
    ("int f(int a) { int a = 2; return a; }", "redefinition of 'a'"),
    ("int f(int a) { break; return a; }", "not in loop"),
    ("double f(double x) { return x % 2.0; }", "invalid operands"),
    ("void f(int a) { return a; }", "should not return a value"),
    ("int f(int a) { return; }", "should return a value"),
    ("double f(double x) { x * 2.0; return x; }", "-Wunused-value"),
    ("int f(const char* s) { char* t = s; return t[0]; }", "discards const"),
    ("double f(double x) { return x[0]; }", "not an array"),
    ("int f(double* p) { return p[0.5] > 0; }", "subscript is of type"),
    ("[[nodiscard]] double g(double x) { return x; }\nvoid f(double x) "
     "{ g(x); }", "'nodiscard'"),
    ("char f(int a) { return a; }", "may change the value"),
    ("int f(int a { return a; }", "expected ','"),
    ("constexpr double k = 1.0;\nvoid f() { k = 2.0; }", "undeclared"),
    ("int f(int a) { return a; }\nint f(int b) { return b; }",
     "redefinition of 'f'"),
    ("int f(int a) { for (int i = 0; i < a; ++i) { } return i; }",
     "undeclared identifier 'i'"),
)
#: What only clang's -Wreturn-type refuses, since g++ needs more passes.
CLANG_ONLY = "double f(double x) { if (x > 0.0) { return x; } }"


def real_accepts(compiler: str, source: str) -> bool:
    return subprocess.run(
        [compiler, *FLAGS, "-x", "c++", "-fsyntax-only", "-"],
        input=HEAD + source + "\n", capture_output=True,
        text=True).returncode == 0


class TestTheSubset(unittest.TestCase):
    def test_what_is_accepted_runs_and_is_right(self):
        for source, args, wanted in ACCEPTED:
            for sanitize in (False, True):
                with self.subTest(source, sanitize=sanitize):
                    program = compile_cpp(HEAD + source, sanitize=sanitize,
                                          coverage=sanitize)
                    self.assertEqual(program.start().call("f", *args), wanted)

    def test_what_is_refused_says_why_and_where(self):
        for source, words in (*REFUSED, (CLANG_ONLY, "-Wreturn-type")):
            with self.subTest(source):
                with self.assertRaises(CompileError) as caught:
                    compile_cpp(HEAD + source, "x.cpp")
                first = caught.exception.diagnostics[0]
                self.assertIn(words, first)
                self.assertRegex(first, r"^x\.cpp:\d+:\d+: error: ")

    def test_an_error_names_its_line_and_column(self):
        with self.assertRaises(CompileError) as caught:
            compile_cpp("double f(double x) {\n    return x +\n        y;\n}")
        self.assertIn("pricing.cpp:3:9:", str(caught.exception))

    def test_every_function_with_an_error_is_reported(self):
        with self.assertRaises(CompileError) as caught:
            compile_cpp("int f() { return a; }\nint g() { return b; }")
        self.assertEqual(len(caught.exception.diagnostics), 2)

    def test_what_is_outside_the_subset_is_named(self):
        for source, words in (
                ("int f(int n) { return n == 0 ? 0 : f(n - 1); }",
                 "recursion is outside"),
                ("void f(int& a) { a = 1; }", "references are outside"),
                ("int f(int a) { do { --a; } while (a > 0); return a; }",
                 "'do' is outside"),
                ("double x = 1.0;", "global that can change"),
                ("#include <vector>\n", "'vector' file not found"),
                ("int f() { double x; return 0; }", "given no value"),
                ("int f(std::size_t n) { return static_cast<int>(n / n); }",
                 "arithmetic on 'std::size_t'")):
            with self.subTest(source):
                with self.assertRaisesRegex(CompileError, re.escape(words)):
                    compile_cpp(source)

    def test_pointers_reach_the_memory_they_are_given(self):
        program = compile_cpp(
            "int f(const char* s, int n, double* d, int* k) {\n"
            "    int c = 0;\n    for (int i = 0; i < n; ++i) {\n"
            "        if (s[i] < 'a') { ++c; }\n    }\n"
            "    d[0] = n * 0.5;\n    k[0] = -c;\n    return c;\n}")
        self.assertEqual(program.start().result(
            "f", b"aB\xffc", 4, Out("d"), Out("i")), (2, 2.0, -2))

    def test_an_unsigned_char_is_not_a_char(self):
        program = compile_cpp(
            HEAD + "int f(const std::uint8_t* d) { return d[0]; }\n"
            "int g(const std::uint8_t* d) "
            "{ return reinterpret_cast<const char*>(d)[0]; }")
        self.assertEqual(program.start().result("f", b"\xff"), (255,))
        self.assertEqual(program.start().result("g", b"\xff"), (-1,))

    def test_two_arrays_do_not_overlap(self):
        program = compile_cpp(
            "double f() { double a[3]; double b[3]; for (int i = 0; i < 3; "
            "++i) { a[i] = 1; b[i] = 2; } return a[2] + b[0] * 10; }")
        self.assertEqual(program.start().call("f"), 21.0)

    def test_an_array_with_braces_is_zeroed_each_time(self):
        program = compile_cpp(
            HEAD + "int f() { std::array<int, 3> a{}; a[2] += 5; "
            "return a[2]; }")
        running = program.start()
        self.assertEqual([running.call("f"), running.call("f")], [5, 5])

    def test_zeroing_an_array_touches_nothing_else(self):
        for kind, one in (("double", "1.0"), ("int", "1"), ("char", "'a'")):
            with self.subTest(kind):
                running = compile_cpp(
                    HEAD + f"int f(int n) {{\n    {kind} left[2];\n"
                    f"    {kind} right[2];\n    for (int i = 0; i < 2; ++i) "
                    f"{{ left[i] = {one}; right[i] = {one}; }}\n"
                    f"    int count = n;\n    for (int i = 0; i < 2; ++i) {{\n"
                    f"        if (left[i] == {one}) {{ ++count; }}\n"
                    f"        if (right[i] == {one}) {{ ++count; }}\n    }}\n"
                    f"    return count;\n}}\n"
                    f"int g() {{ std::array<{kind}, 5> a{{}}; int n = 0; "
                    f"for (int i = 0; i < 5; ++i) {{ if (a[i] == 0) {{ ++n; }}"
                    f" a[i] = {one}; }} return n; }}").start()
                memory = running.instance.memory
                memory[1024:4096] = b"\xff" * 3072
                self.assertEqual(running.call("g"), 5)
                changed = [k for k in range(1024, 4096) if memory[k] != 255]
                size = {"double": 8, "int": 4, "char": 1}[kind]
                self.assertEqual(changed, list(range(
                    changed[0], changed[0] + 5 * size)))
                self.assertEqual(running.call("f", 0), 4)
                self.assertEqual(running.call("g"), 5)


class TestTheModules(unittest.TestCase):
    def test_v8_accepts_every_module(self):
        """The sandbox trusts its compiler more than a browser does."""
        node = shutil.which("node")
        if node is None:
            self.skipTest("no node")
        sources = [HEAD + source for source, *_ in ACCEPTED]
        sources += [cf.PRICING + cf.PRICING_TESTS, cf.FEED + cf.FEED_HARNESS]
        modules = [compile_cpp(s, sanitize=extra, coverage=extra).module.hex()
                   for s in sources for extra in (False, True)]
        done = subprocess.run([node, "-e", (
            "const m = JSON.parse(require('fs').readFileSync(0));"
            "console.log(JSON.stringify(m.map(h => "
            "WebAssembly.validate(Buffer.from(h, 'hex')))))")],
            input=json.dumps(modules), capture_output=True, text=True)
        self.assertEqual(json.loads(done.stdout), [True] * len(modules))


class TestTheSanitizers(unittest.TestCase):
    OVER = "int f(int i) { int a[4]; a[0] = 1; return i < 9 ? a[i] : 0; }"

    def test_an_index_outside_an_array_is_caught(self):
        running = compile_cpp(self.OVER, sanitize=True).start()
        self.assertEqual(running.call("f", 0), 1)
        for index in (4, -1):
            with self.assertRaisesRegex(Trap, "out of bounds for an array"):
                running.call("f", index)
        compile_cpp(self.OVER).start().call("f", 4)     # silent without it

    def test_overflow_is_caught_at_the_edge(self):
        for op, a, b, fits in (("+", 2147483646, 1, 2147483647),
                               ("-", -2147483647, 1, -2147483648),
                               ("*", -65536, 32768, -2147483648)):
            with self.subTest(op):
                running = compile_cpp(
                    f"int f(int a, int b) {{ return a {op} b; }}",
                    sanitize=True).start()
                self.assertEqual(running.call("f", a, b), fits)
                with self.assertRaisesRegex(Trap, "signed integer overflow"):
                    running.call("f", a + (1 if op == "+" else -1), b)

    def test_input_ends_where_memory_does(self):
        program = compile_cpp("int f(const char* s, int i) { return s[i]; }")
        running = program.start()
        room = len(running.instance.memory)
        address, size = running.feed(b"abc")
        self.assertEqual((address + size, len(running.instance.memory)),
                         (room, room))
        self.assertEqual(running.call("f", address, size - 1), 99)
        with self.assertRaises(Trap):
            running.call("f", address, size)

    def test_a_call_to_the_maths_library_costs_more_than_one(self):
        """Or a change could look faster by calling std::exp more often."""
        costs = [compile_cpp(HEAD + f"double f(double x) {{ return {f}(x); }}"
                             ).start().cost("f", 2.0)
                 for f in ("std::sqrt", "std::exp")]
        self.assertGreater(costs[1], costs[0] + 10)

    def test_a_loop_without_end_runs_out_of_fuel(self):
        running = compile_cpp(
            "int f(int a) { while (true) { a = a + 1 > 5 ? 0 : a; } }")
        with self.assertRaises(Trap):
            running.start(fuel=10_000).call("f", 0)

    def test_coverage_tells_branches_apart(self):
        program = compile_cpp(
            "int f(int a) { if (a > 0 && a < 9) { return 1; } return 0; }",
            coverage=True)
        seen = []
        for a in (0, 5, 20):
            running = program.start()
            running.call("f", a)
            seen.append(frozenset(running.edges))
            self.assertLess(max(running.edges), program.edges)
        self.assertEqual(len(set(seen)), 3)


class TestGoogleTest(unittest.TestCase):
    def test_each_check_passes_and_fails(self):
        for good, bad in (("NEAR(1.0, 1.1, 0.2)", "NEAR(1.0, 1.3, 0.2)"),
                          ("TRUE(1 < 2)", "TRUE(2 < 1)"),
                          ("FALSE(2 < 1)", "FALSE(1 < 2)"),
                          ("EQ(2, 2)", "EQ(2, 3)"), ("LT(1, 2)", "LT(2, 2)"),
                          ("LE(2, 2)", "LE(3, 2)"), ("GT(3, 2)", "GT(2, 2)"),
                          ("GE(2, 2)", "GE(1, 2)")):
            with self.subTest(good):
                program = compile_cpp(
                    f"TEST(A, B) {{\n    EXPECT_{good};\n"
                    f"    EXPECT_{bad};\n}}")
                self.assertEqual(program.tests, ["A.B"])
                checks = program.start().run_test("A.B")
                self.assertEqual([(c.passed, c.line) for c in checks],
                                 [(True, 2), (False, 3)])

    def test_a_check_outside_a_test_is_refused(self):
        with self.assertRaisesRegex(CompileError, "belongs in a TEST"):
            compile_cpp("void f() { EXPECT_TRUE(true); }")


class TestSymbols(unittest.TestCase):
    def test_mangling_with_substitutions(self):
        d, i = Type("d"), Type("i")
        text = Type("c", const=True, pointer=True)
        for types, wanted in (
                ([], "_Z1fv"), ([d, i], "_Z1fdi"),
                ([text, text], "_Z1fPKcS0_"),
                ([Type("d", pointer=True), text,
                  Type("d", pointer=True)], "_Z1fPdPKcS_"),
                ([Type("d", const=True, pointer=True),
                  Type("d", const=True, pointer=True),
                  Type("d", pointer=True), text, text],
                 "_Z1fPKdS0_PdPKcS3_")):
            with self.subTest(wanted):
                self.assertEqual(mangle("f", types), wanted)

    def test_only_what_a_library_exports_has_a_symbol(self):
        program = compile_cpp(
            'inline int a() { return 1; }\nstatic int b() { return 2; }\n'
            'extern "C" int c() { return a() + b(); }\n'
            "constexpr int d() { return 4; }\nlong e(long n) { return n; }")
        self.assertEqual(program.symbols, {"c": "int", "_Z1el": "long"})


class TestAgainstRealCompilers(unittest.TestCase):
    def compilers(self) -> list[str]:
        found = [c for c in ("clang++", "g++") if shutil.which(c)
                 and real_accepts(c, "int f() { return 0; }")]
        if not found:
            self.skipTest("no C++20 compiler")
        return found

    def test_they_accept_and_refuse_the_same_programs(self):
        asked = [(compiler, source, wanted) for compiler in self.compilers()
                 for wanted, group in ((True, ACCEPTED), (False, REFUSED))
                 for source, *_ in group]
        with ThreadPoolExecutor(4) as pool:
            answers = pool.map(lambda a: real_accepts(a[0], a[1]), asked)
            for (compiler, source, wanted), found in zip(asked, answers):
                with self.subTest(source, compiler=compiler):
                    self.assertEqual(found, wanted)

    def build(self, compiler: str, source: str, *more: str) -> str:
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        (folder / "a.cpp").write_text(source, encoding="utf-8")
        done = subprocess.run(
            [compiler, "-std=c++20", "-ffp-contract=off", *more, "-o",
             str(folder / "a.out"), str(folder / "a.cpp")],
            capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr[:600])
        return str(folder / "a.out")

    def test_nm_lists_the_same_symbols(self):
        compiler = self.compilers()[0]
        if os.name != "posix" or not shutil.which("nm"):
            self.skipTest("no nm")
        for source in (cf.PRICING, cf.FEED, HEAD + (
                "void h(double* o, const double* i, const double* j, "
                "const char* s, const char* t) "
                "{ o[0] = i[0] + j[0] + s[0] + t[0]; }\n"
                "inline int k() { return 1; }\nint m() { return k(); }")):
            built = self.build(compiler, source, "-c")
            listed = subprocess.run(["nm", "--defined-only", "-g", built],
                                    capture_output=True, text=True).stdout
            real = {line.split()[-1] for line in listed.splitlines()
                    if line.split()[1] == "T"}
            if not real or any(not s.startswith("_Z") for s in real):
                self.skipTest("another object format")
            self.assertEqual(real, set(compile_cpp(source).symbols))

    def test_random_programs_give_the_same_numbers(self):
        """Forty functions of arithmetic, branches and loops."""
        compiler = self.compilers()[0]
        rng = random.Random(27)

        def number(depth: int, names: str) -> str:
            if depth == 0 or rng.random() < 0.15:
                return rng.choice([*names, "1.5", "-3.75", "1e3"])
            a, b = number(depth - 1, names), number(depth - 1, names)
            return rng.choice((
                f"({a} + {b})", f"({a} - {b})", f"({a} * {b})",
                f"({a} / {b})", f"-({a})", f"std::max({a}, {b})",
                f"std::min({a}, {b})", f"std::sqrt(std::fabs({a}))",
                f"std::floor({a})", f"static_cast<double>({whole(1)})",
                f"({a} < {b} ? {b} : {number(depth - 1, names)})"))

        def whole(depth: int) -> str:
            if depth == 0:
                return rng.choice(("n", "m", "7", "-3"))
            return (f"({whole(depth - 1)} {rng.choice('+-*')} "
                    f"{whole(depth - 1)} {rng.choice('%/')} "
                    f"{rng.choice(('3', '-5', '11'))})")

        functions = [
            f"double f{k}(double x, double y, int n, int m) {{\n"
            f"    double a = {number(3, 'xy')};\n    double b = 0.5;\n"
            f"    for (int i = 0; i < 5; ++i) {{\n"
            f"        if ({number(1, 'xa')} < {number(1, 'yb')}) {{\n"
            f"            b += {number(2, 'xab')};\n"
            f"            if (i == {whole(1)}) {{ continue; }}\n"
            f"        }} else {{ b = b * 0.5 - {number(2, 'ya')}; }}\n"
            f"        a = {number(1, 'ab')};\n    }}\n"
            f"    return a + b + x + y + static_cast<double>(n - m);\n}}\n"
            for k in range(40)]
        inputs = [(1.5, -2.0, 7, 3), (-7.5, 0.1, 100, -41),
                  (3e5, -1e-3, 0, 1)]
        source = HEAD + "".join(functions)
        shown = "".join(
            f'    std::printf("%.17g\\n", f{k}({", ".join(map(repr, x))}));\n'
            for k in range(40) for x in inputs)
        built = self.build(compiler, source + "#include <cstdio>\nint main() "
                           "{\n" + shown + "}\n")
        real = [float(v) for v in subprocess.run(
            [built], capture_output=True, text=True).stdout.split()]
        running = compile_cpp(source).start(fuel=10 ** 8)
        ours = [running.call(f"f{k}", *x) for k in range(40) for x in inputs]
        self.assertEqual(len(real), 120)
        for k, (a, b) in enumerate(zip(ours, real)):
            if not (math.isnan(a) and math.isnan(b)):
                self.assertEqual(a, b, functions[k // 3])

    def test_a_real_compiler_takes_the_finished_libraries(self):
        for compiler in self.compilers():
            for library in (cf.pricing_library(), cf.feed_library()):
                if "std::erfc" not in library.source:
                    library.source = cf.ModernizationAgent().rewrite(
                        library.source, cf.ModernizationAgent.RULES[:-1])
                good, words = cf.native_check(
                    library, shutil.which(compiler) or compiler)
                self.assertTrue(good, words)

    def test_a_real_compiler_catches_a_wrong_golden_value(self):
        compiler = shutil.which(self.compilers()[0]) or ""
        library = cf.feed_library()
        key = next(iter(library.golden))
        library.golden[key] = (1, 101.5, 300)
        good, words = cf.native_check(library, compiler)
        self.assertFalse(good)
        self.assertIn("differ", words)


class TestAgainstLibFuzzer(unittest.TestCase):
    """The harness is a real one: libFuzzer finds what ``Fuzzer`` does."""

    def run_it(self, parser: str) -> str:
        clang = shutil.which("clang++")
        if clang is None or os.name != "posix":
            self.skipTest("no clang++")
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        (folder / "f.cpp").write_text(parser + cf.FEED_HARNESS,
                                      encoding="utf-8")
        built = subprocess.run(
            [clang, "-std=c++20", "-g", "-O1", "-fno-sanitize-recover=all",
             "-fsanitize=fuzzer,address,undefined", "-o", str(folder / "f"),
             str(folder / "f.cpp")], capture_output=True, text=True)
        if built.returncode:
            self.skipTest("clang++ has no libFuzzer here")
        corpus = folder / "corpus"
        corpus.mkdir()
        (corpus / "one").write_bytes(b"ACME,101.25,300")
        return subprocess.run(
            [str(folder / "f"), "-seed=1", "-runs=60000", "-max_len=40",
             str(corpus)], cwd=folder, capture_output=True,
            text=True).stderr

    def test_it_finds_the_same_faults(self):
        bounded, fixed = (
            cf.put(cf.FEED, draft)
            for draft in cf.drafts_for(cf.ModernizationAgent().rewrite(
                cf.PRICING, cf.ModernizationAgent.RULES[:-1]))[cf.OVERRUN])
        self.assertIn("heap-buffer-overflow", self.run_it(cf.FEED))
        self.assertIn("signed integer overflow", self.run_it(bounded))
        done = self.run_it(fixed)
        self.assertIn("Done 60000 runs", done)
        self.assertNotIn("ERROR", done)


if __name__ == "__main__":
    unittest.main()
