"""C++ Finance AI Skills, rule by rule.

The run holds 31 outcomes with prepared drafts. These tests go past them: other
faulty changes at every gate, laws broken on purpose, and strategies and
policies the run never tries.
"""

from __future__ import annotations

import contextlib
import io
import json
import math
import random
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from atlas import telemetry
from atlas.systems import c_finance_ai_skills as cf
from atlas.systems import c_finance_trading as ct
from atlas.systems.c_finance_compiler import (CompileError, Out,
                                               compile_cpp)

MODERN = cf.ModernizationAgent().rewrite(cf.PRICING,
                                         cf.ModernizationAgent.RULES[:-1])


def small(source: str, consumed: bool = True, tests: str = "",
          calls: list | None = None, **more) -> cf.ChangePipeline:
    return cf.ChangePipeline(cf.Library(
        "small.cpp", source, tests, consumed,
        [("f", (2.0,))] if calls is None else calls, **more), 1)


class TestTheRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.folder = tempfile.TemporaryDirectory()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cls.code = cf.main(["--workspace", cls.folder.name])
        cls.text = out.getvalue()
        cls.root = Path(cls.folder.name)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.folder.cleanup()

    def test_every_outcome_holds(self):
        self.assertEqual(self.code, 0, self.text[-3000:])
        self.assertIn("all 31 blueprint outcomes held", self.text)

    def test_the_finished_libraries_compile_and_are_modern(self):
        source = (self.root / "pricing.cpp").read_text(encoding="utf-8")
        self.assertIn("implied_vol", compile_cpp(source).functions)
        for old in ("typedef", "#define", "(real)", " exp(", "values[257]"):
            self.assertNotIn(old, source)

    def test_files_for_prometheus_and_grafana(self):
        rules = json.loads((self.root / "alerts.yml").read_text("utf-8"))
        self.assertEqual([r["alert"] for r in rules["groups"][0]["rules"]],
                         [r.name for r in cf.ALERTS])
        board = json.loads((self.root / "dashboard.json").read_text("utf-8"))
        self.assertEqual(len(board["panels"]), 3)

    def test_the_blueprint_is_printed_without_running(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(
                cf, "_run", side_effect=AssertionError):
            self.assertEqual(cf.main(["--blueprint"]), 0)
        self.assertIn("a refused change leaves the library as it was",
                      out.getvalue())

    def test_native_without_a_compiler_says_so(self):
        with mock.patch.object(cf, "native_compiler", return_value=None), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertFalse(cf._native([]))
        self.assertIn("neither", out.getvalue())


class TestGates(unittest.TestCase):
    SOURCE = "double f(double x) {\n    return x * x;\n}\n"

    def refused(self, pipeline: cf.ChangePipeline, source: str, gate: str,
                words: str, **more) -> cf.Report:
        before = (pipeline.library.source, pipeline.library.version,
                  dict(pipeline.library.golden))
        report = pipeline.submit("me", "a change", source, **more)
        self.assertEqual(report.stopped_at, gate, report.stages)
        self.assertIn(words, report.feedback)
        self.assertFalse(report.accepted)
        self.assertEqual((pipeline.library.source, pipeline.library.version,
                          pipeline.library.golden), before)
        return report

    def test_a_good_change_goes_through_and_becomes_the_baseline(self):
        pipeline = small(self.SOURCE)
        report = pipeline.submit("me", "same", self.SOURCE.replace(
            "x * x", "(x * x)"))
        self.assertTrue(report.accepted, report.feedback)
        self.assertEqual(pipeline.library.version, 2)
        self.assertIn("(x * x)", pipeline.library.source)
        self.assertEqual(report.stopped_at, "")

    def test_build(self):
        self.refused(small(self.SOURCE), "double f(double x) { return y; }",
                     "build", "undeclared identifier 'y'")

    def test_the_tests_are_built_with_the_change(self):
        pipeline = small(self.SOURCE, tests="TEST(F, Calls) "
                         "{ EXPECT_NEAR(f(3.0), 9.0, 1e-9); }\n")
        self.refused(pipeline, "double f(double x, double y) "
                     "{ return x * y; }", "build", "it takes 2 arguments")
        self.refused(pipeline, "double f(double x) { return x * 2.0; }",
                     "unit tests", "EXPECT_NEAR(f(3.0), 9.0, 1e-9)")

    def test_a_test_that_traps_is_a_failure(self):
        pipeline = small(self.SOURCE, tests="TEST(F, Calls) "
                         "{ EXPECT_GT(f(3.0), 0.0); }\n")
        self.refused(pipeline, "double f(double x) { double a[2]; int i = 5; "
                     "a[i] = x; return a[0]; }", "unit tests",
                     "out of bounds")

    def test_golden_values(self):
        pipeline = small(self.SOURCE)
        self.refused(pipeline, "double f(double x) { return x * 2.00001; }",
                     "golden values", "was (4.0,)")
        self.refused(pipeline, "double g(double x) { return x * x; }",
                     "golden values", "f is gone")
        nearly = "double f(double x) { return x * x * (1.0 + 1e-12); }"
        self.refused(pipeline, nearly, "golden values", "was (4.0,)",
                     exact=True)
        self.assertTrue(pipeline.submit("me", "x", nearly).stages[1].passed)

    def test_a_call_that_no_longer_fits_is_refused(self):
        """Even where nobody outside uses the library, so no ABI is kept."""
        writes = "void f(double x, double* out) { out[0] = x * x; }"
        out = [("f", (2.0, Out("d")))]
        for base, calls, source, words in (
                (self.SOURCE, None, "double f() { return 4.0; }",
                 "f takes ()"),
                (self.SOURCE, None, "double f(double x, double y) "
                 "{ return x * y; }", "f takes (double, double)"),
                (self.SOURCE, None, "double f(int x) { return x * x; }",
                 "f takes (int)"),
                (self.SOURCE, None, "double f(const double* x) "
                 "{ return x[0]; }", "takes const double * 'x'"),
                (writes, out, "void f(double x, double y) { x += y; }",
                 "takes double 'y'"),
                (writes, out, "void f(double x, int* y) "
                 "{ y[0] = x > 0.0 ? 4 : 0; }", "takes int * 'y'")):
            with self.subTest(source):
                self.refused(small(base, consumed=False, calls=calls),
                             source, "golden values", words)

    def test_a_change_that_never_ends_is_refused(self):
        forever = "{ while (true) { x += 1.0; } }"
        self.refused(small(self.SOURCE), "double f(double x) " + forever,
                     "golden values", "fuel")
        self.refused(small(self.SOURCE, tests="TEST(F, Calls) "
                           "{ EXPECT_GT(f(3.0), 0.0); }\n"),
                     "double f(double x) " + forever, "unit tests", "fuel")

    def test_an_accepted_change_gives_the_next_baseline(self):
        pipeline = small(self.SOURCE, slowdown=9.0)
        nearly = "double f(double x) { return x * x * (1.0 + 1e-12); }"
        self.assertTrue(pipeline.submit("me", "x", nearly).accepted)
        self.assertNotEqual(pipeline.library.golden["f", (2.0,)], (4.0,))
        self.refused(pipeline, self.SOURCE, "golden values", "was (4.0000",
                     exact=True)

    def test_an_answer_that_is_gone_is_not_the_same(self):
        self.refused(small(self.SOURCE, consumed=False),
                     "void f(double x) { x += 1.0; }", "golden values",
                     "was (4.0,)")

    def test_the_abi_only_binds_what_others_use(self):
        inline = "inline " + self.SOURCE
        self.refused(small(self.SOURCE), inline, "ABI",
                     "_Z1fd is no longer exported")
        report = small(self.SOURCE, consumed=False).submit("me", "x", inline)
        self.assertTrue(report.accepted)
        self.assertNotIn("ABI", [s.name for s in report.stages])

    def test_a_changed_return_type_is_a_changed_abi(self):
        """The symbol is the same, so a linker would not notice."""
        self.refused(small("int f(double x) { return x > 0.0 ? 1 : 0; }"),
                     "bool f(double x) { return x > 0.0; }", "ABI",
                     "returned int and now returns bool")

    def test_a_noexcept_or_an_addition_keeps_the_abi(self):
        report = small(self.SOURCE).submit(
            "me", "x", "[[nodiscard]] double f(double x) noexcept "
            "{ return x * x; }\ndouble g(double x) { return x; }")
        self.assertTrue(report.accepted, report.feedback)
        self.assertIn("1 symbols kept, 1 added",
                      [s.detail for s in report.stages])

    def test_slower_is_refused_past_the_allowance(self):
        slow = ("double f(double x) { double y = x * x; for (int i = 0; "
                "i < 9; ++i) { y += 0.0; } return y; }")
        report = self.refused(small(self.SOURCE), slow, "approval",
                              "slower than the baseline")
        self.assertGreater(report.delta, 0.05)
        self.assertTrue(small(self.SOURCE, slowdown=100.0).submit(
            "me", "x", slow).accepted)

    def test_the_approver_is_shown_the_measurements(self):
        shown = []

        def approver(report: cf.Report) -> str:
            shown.append([(m.name, m.before, m.after)
                          for m in report.measured])
            return "not today"
        pipeline = small(self.SOURCE)
        pipeline.approver = approver
        self.refused(pipeline, self.SOURCE, "approval", "not today")
        [[(name, before, after)]] = shown
        self.assertEqual((name, before), ("f", after))
        self.assertGreater(before, 3)

    def test_nothing_measured_is_never_put_to_the_approver(self):
        pipeline = small(self.SOURCE, calls=[])
        pipeline.approver = mock.Mock(side_effect=AssertionError)
        with mock.patch.object(pipeline, "benchmark", return_value="none"):
            self.refused(pipeline, self.SOURCE, "approval",
                         "nothing was measured")


class TestLaws(unittest.TestCase):
    def broken(self, old: str, new: str) -> dict[str, dict]:
        self.assertIn(old, cf.PRICING)
        program = compile_cpp(cf.PRICING.replace(old, new))
        checker = cf.PropertyChecker(5, cases=40)
        found = {law.name: checker.check(program, law)
                 for law in cf.PROPERTIES if law.needs in program.functions}
        return {name: x for name, x in found.items() if x is not None}

    def test_the_library_as_found_breaks_none(self):
        self.assertEqual(self.broken("0.5 * erfc", "0.5 * erfc"), {})

    def test_each_law_catches_a_fault(self):
        for old, new, law in (
                ("- spot * norm_cdf(-d1)", "- spot * norm_cdf(-d2)",
                 "put-call parity"),
                ("return spot * norm_cdf(d1) - strike",
                 "return norm_cdf(d1) - spot * 0.1 - strike",
                 "monotone in the spot"),
                ("real d2 = d1 - vol * sqrt(years);\n    return spot",
                 "real d2 = d1 + vol * sqrt(years);\n    return spot",
                 "monotone in volatility"),
                ("return spot * norm_cdf(d1) - strike",
                 "return 2.0 * spot * norm_cdf(d1) - strike",
                 "a call within its bounds"),
                ("std::max(hold, now)", "std::max(hold, now - now)",
                 "an American put worth exercising")):
            with self.subTest(law):
                self.assertIn(law, self.broken(old, new))

    def test_a_counterexample_is_plain_and_still_fails(self):
        found = self.broken("- spot * norm_cdf(-d1)",
                            "- spot * norm_cdf(-d2)")["put-call parity"]
        self.assertEqual((found["spot"], found["strike"], found["rate"],
                          found["years"]), (100, 100, 0, 1))

    def test_a_trap_breaks_a_law(self):
        found = self.broken("return spot * norm_cdf(d1)",
                            "int i = 90000000;\n    double a[1];\n    "
                            "a[i] = 0.0;\n    return spot * norm_cdf(d1)")
        self.assertIn("put-call parity", found)


class TestFuzzer(unittest.TestCase):
    HARNESS = ('extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* d, '
               "std::size_t n) {{\n    const int size = static_cast<int>(n);"
               "\n    {body}\n    return 0;\n}}\n")
    HEAD = "#include <cstddef>\n#include <cstdint>\n#include <cstdlib>\n"

    def fuzzer(self, body: str, seed: int = 1) -> cf.Fuzzer:
        return cf.Fuzzer(compile_cpp(
            self.HEAD + self.HARNESS.format(body=body), sanitize=True,
            coverage=True), (), seed)

    def test_coverage_leads_it_through_nested_checks(self):
        """Four exact bytes: one chance in four billion without a guide."""
        body = "".join(f"if (size > {k} && d[{k}] == '{c}') {{ "
                       for k, c in enumerate("7,9.")) \
            + "std::abort();" + " }" * 4
        for seed in (1, 2, 3):
            crash = self.fuzzer(body, seed).fuzz(12000)
            assert crash is not None
            self.assertEqual(crash.data, b"7,9.")
            self.assertIn("abort", crash.reason)

    def test_a_crash_is_cut_to_what_matters(self):
        fuzzer = self.fuzzer("int c = 0; for (int i = 0; i < size; ++i) { "
                             "if (d[i] == 'x') { ++c; } } "
                             "if (c >= 2) { std::abort(); }")
        crash = fuzzer.minimize(b"aaxbbbbxcc", fuzzer.run_one(b"aaxbbbbxcc"))
        self.assertEqual(crash.data, b"xx")

    def test_a_program_with_no_fault_has_no_crash(self):
        fuzzer = self.fuzzer("if (size > 3 && d[3] == 'z') { return 0; }")
        self.assertIsNone(fuzzer.fuzz(500))
        self.assertEqual(fuzzer.runs, 500)

    def test_a_build_without_coverage_is_refused(self):
        with self.assertRaisesRegex(cf.SkillError, "coverage"):
            cf.Fuzzer(compile_cpp(cf.FEED + cf.FEED_HARNESS), (), 1)


class TestModernization(unittest.TestCase):
    def rewrite(self, source: str) -> str:
        text = cf.ModernizationAgent().rewrite(
            source, cf.ModernizationAgent.RULES[:-1])
        compile_cpp(text)
        return text

    def test_nested_casts_and_calls(self):
        text = self.rewrite(
            "#include <cmath>\nint f(double x) {\n"
            "    return (int)sqrt((double)(int)exp(x));\n}\n")
        self.assertIn("static_cast<int>(std::sqrt(static_cast<double>("
                      "static_cast<int>(std::exp(x)))))", text)

    def test_a_function_of_its_own_is_not_the_librarys(self):
        text = self.rewrite("double sqrt(double x) { return x; }\n"
                            "double f(double x) { return sqrt(x); }\n")
        self.assertNotIn("std::", text)

    def test_constants_keep_their_value_and_type(self):
        text = self.rewrite("#define N 4\n#define RATE 0.25\n"
                            "#define PI 3.141592653589793\n"
                            "double f() { double a[N]; a[0] = RATE * PI; "
                            "return a[0]; }\n")
        self.assertIn("inline constexpr int N = 4;", text)
        self.assertIn("inline constexpr double RATE = 0.25;", text)
        self.assertIn("double PI = std::numbers::pi;", text)
        self.assertIn("std::array<double, N> a;", text)
        self.assertTrue(text.startswith("#include <array>\n"
                                        "#include <numbers>\n"))

    def test_a_modern_file_is_left_alone(self):
        self.assertEqual(self.rewrite(MODERN), MODERN)

    def test_attributes_are_not_added_twice_or_to_void(self):
        text = self.rewrite("[[nodiscard]] int f() { return 1; }\n"
                            "void g() { }\n")
        self.assertEqual(text.count("nodiscard"), 1)
        self.assertIn("void g() { }", text)


class TestPairProgrammer(unittest.TestCase):
    def test_it_hears_each_refusal_and_stops_when_accepted(self):
        def draft(body: str) -> cf.Draft:
            return cf.Draft("f", f"double f(double x) {{ return {body}; }}")
        agent = cf.PairProgrammer("p", {"t": [draft("y"), draft("x + 1.0"),
                                              draft("x * x"), draft("z")]})
        pipeline = small(TestGates.SOURCE)
        reports = agent.work("t", pipeline)
        self.assertEqual([r.stopped_at for r in reports],
                         ["build", "golden values", ""])
        self.assertEqual(len(agent.heard), 2)
        self.assertIn("undeclared", agent.heard[0])

    def test_put_replaces_one_function_only(self):
        source = "int a() { return 1; }\nint b() { return 2; }\n"
        self.assertEqual(
            cf.put(source, cf.Draft("a", "\nint a() { return 3; }\n")),
            "int a() { return 3; }\nint b() { return 2; }\n")
        self.assertTrue(cf.put(source, cf.Draft(
            "c", "int c() { return 3; }")).endswith("int c() { return 3; }\n"))


class TestPortfolio(unittest.TestCase):
    def test_a_constraint_must_constrain(self):
        for weight, limit in ((0.0, 0.2), (-1.0, 0.2), (math.nan, 0.2),
                              (math.inf, 0.2), (1.0, 0.0), (1.0, 1.0)):
            with self.assertRaises(ct.Unsafe):
                ct.RiskConstraint(weight, limit)
        with self.assertRaises(ct.Unsafe):
            ct.PortfolioTrainer(None, 1)  # type: ignore[arg-type]

    def test_the_reward_is_sharpe_less_the_penalty(self):
        returns = [0.1, -0.5, 0.2, 0.1]
        self.assertAlmostEqual(ct.drawdown(returns), 0.5)
        mean = -0.025
        spread = math.sqrt(sum((r - mean) ** 2 for r in returns) / 3)
        self.assertAlmostEqual(ct.sharpe(returns),
                               mean / spread * math.sqrt(252))
        limit = ct.RiskConstraint(3.0, 0.2)
        self.assertAlmostEqual(ct.reward(returns, limit),
                               ct.sharpe(returns) - 1.5)
        self.assertAlmostEqual(ct.PortfolioTrainer(limit, 1).objective(
            returns), ct.sharpe(returns) - 1.5)
        self.assertEqual(ct.sharpe([0.0] * 5), 0.0)
        self.assertEqual(ct.drawdown([-1.0, 5.0]), 1.0)
        self.assertEqual(ct.drawdown([0.1, 0.1]), 0.0)

    def test_admission(self):
        trainer = ct.PortfolioTrainer(ct.RiskConstraint(12.0, 0.15), 3)

        def always(*picks: int) -> ct.Policy:
            return ct.Policy([[float(k == pick) for k in range(5)]
                              for pick in picks])
        with self.assertRaisesRegex(ct.Unsafe, "limit is 15%"):
            trainer.admit(always(4, 4, 4))
        with self.assertRaisesRegex(ct.Unsafe, "does not earn"):
            trainer.admit(always(0, 0, 0))
        self.assertGreater(trainer.admit(always(1, 0, 0)).score, 0)

    def test_a_policy_is_scored_on_years_it_was_not_trained_on(self):
        seen, real = [], ct.market_days

        def noted(rng: random.Random, *more) -> list:
            days = real(rng, *more)
            seen.append(tuple(days[:9]))
            return days
        trainer = ct.PortfolioTrainer(ct.RiskConstraint(12.0, 0.15), 3)
        trainer.ROUNDS = 2
        with mock.patch.object(ct, "market_days", noted):
            trainer.train_once("0/0")
            for label in ("held-out", "validation"):
                trainer.evaluate(ct.Policy(), 50, label)
        self.assertEqual(len(seen), 2 * trainer.PATHS + 100)
        self.assertEqual(len(set(seen)), len(seen))

    def test_a_step_moves_toward_what_paid(self):
        """With a reward for holding nothing, it learns to hold nothing."""
        trainer = ct.PortfolioTrainer(ct.RiskConstraint(1.0, 0.15), 3)
        trainer.objective = lambda returns: -sum(  # type: ignore
            r != 0 for r in returns)
        policy, rng = ct.Policy(), random.Random(1)
        for _ in range(15):
            trainer.step(policy, rng)
        self.assertGreater(policy.chances(0)[0], 0.5)

    def test_the_days_seen_do_not_hold_the_day_ahead(self):
        """A policy sees recent moves only, so the state cannot tell the
        sign of the move that follows."""
        days = ct.market_days(random.Random(5), 20000)
        for state in range(3):
            ups = [move > 0 for s, move in days if s == state]
            self.assertLess(abs(sum(ups) / len(ups) - 0.52), 0.06)


class TestExecution(unittest.TestCase):
    def test_vwap_against_itself_saves_nothing(self):
        found = ct.validate_execution(ct.vwap, 4, 120)
        self.assertEqual((found.margin, found.accepted), (0.0, False))
        self.assertEqual(found.unfilled, 0)

    def test_a_saving_must_be_more_than_chance(self):
        rng = random.Random(2)

        def fidget(seen: ct.Seen) -> float:
            return ct.vwap(seen) * (rng.uniform(0.5, 1.6)
                                    if seen.bin < ct.BINS - 1 else 1)
        self.assertFalse(ct.validate_execution(fidget, 4, 200).accepted)
        with mock.patch.object(ct, "execute", side_effect=[
                (0.0 if k % 2 else 50.0 if k % 4 else -51.0, 0)
                for k in range(400)]):
            found = ct.validate_execution(ct.vwap, 4, 200)
        self.assertAlmostEqual(found.margin, 0.5)
        self.assertEqual(found.reason, "its saving could be chance")

    def test_a_thin_but_certain_saving_is_accepted(self):
        with mock.patch.object(ct, "execute", side_effect=[
                (5.0 + (k % 2) * 0.1, 0) for k in range(400)]):
            found = ct.validate_execution(ct.vwap, 4, 200)
        self.assertTrue(found.accepted, found.reason)
        self.assertAlmostEqual(found.margin, 0.1)

    def test_reading_the_imbalance_backwards_is_refused(self):
        found = ct.validate_execution(ct.TiltedAgent(-0.4), 4, 200)
        self.assertIn("above VWAP", found.reason)

    def test_an_agent_sees_nothing_of_the_future(self):
        """Change what comes later, and its choices so far are the same."""
        rng = random.Random(6)
        day, other = ct.trading_day(rng), ct.trading_day(rng)
        half = 13
        for name in ("prices", "volumes", "imbalances"):
            getattr(other, name)[:half] = getattr(day, name)[:half]
        seen: list[list[ct.Seen]] = [[], []]
        for k, d in enumerate((day, other)):
            def watch(now: ct.Seen, k: int = k) -> float:
                seen[k].append(now)
                return ct.TiltedAgent(1.0)(now)
            ct.execute(watch, d)
        self.assertEqual(seen[0][:half], seen[1][:half])
        self.assertNotEqual(seen[0], seen[1])

    def test_it_cannot_sell_what_it_does_not_have(self):
        day = ct.trading_day(random.Random(6))
        for greedy in (1e12, math.inf):
            _, left = ct.execute(lambda seen, g=greedy: g, day)
            self.assertEqual(left, 0)
        for idle in (0.0, -5.0, math.nan):
            shortfall, left = ct.execute(lambda seen, w=idle: w, day)
            self.assertEqual(left, ct.ORDER)
            self.assertGreater(shortfall, 100 - 1e4 * abs(
                day.prices[-1] / day.prices[0] - 1))

    def test_shortfall_by_hand(self):
        day = ct.Day([100.0] * ct.BINS, [1e9] * ct.BINS, [0.0] * ct.BINS)
        shortfall, left = ct.execute(lambda seen: 1e9, day)
        self.assertEqual(left, 0)
        self.assertAlmostEqual(shortfall, 1.0 + 25 * ct.ORDER / 1e9)


class TestProduction(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.library = cf.Library("p.cpp", MODERN, "", True, [])

    def production(self, rules=cf.ALERTS) -> cf.Production:
        production = cf.Production(rules)
        self.addCleanup(production.stop)
        return production

    def service(self, production: cf.Production, **more) -> cf.PricingService:
        return cf.PricingService(self.library, production.clock,
                                 production.collector.url, **more)

    def refused(self, production: cf.Production,
                service: cf.PricingService) -> str:
        with self.assertRaises(cf.SkillError) as caught:
            production.deploy(service)
        self.assertIsNone(production.service)
        return str(caught.exception)

    def test_each_missing_signal_is_named(self):
        production = self.production()
        for name, words in ((cf.LATENCY, "no latency metric"),
                            (cf.REQUESTS, "no throughput metric"),
                            (cf.PNL, "no PnL metric")):
            service = self.service(production)
            del service.registry.metrics[name]
            self.assertEqual(self.refused(production, service),
                             f"not deployed: {words}")

    def test_each_missing_alert_is_named(self):
        for k, words in enumerate(("latency", "throughput", "PnL")):
            production = self.production(
                [r for n, r in enumerate(cf.ALERTS) if n != k])
            self.assertEqual(
                self.refused(production, self.service(production)),
                f"not deployed: no {words} alert")

    def test_a_log_must_name_the_trace(self):
        production = self.production()
        service = self.service(production)
        service.tracer.log = lambda *a, **k: None  # type: ignore
        self.assertEqual(self.refused(production, service),
                         "not deployed: no log tied to its trace")

    def test_a_trace_must_continue_the_callers(self):
        production = self.production()
        service = self.service(production)
        price = service.price
        service.price = lambda *a, **k: price(*a)  # type: ignore
        self.assertIn("no trace", self.refused(production, service))

    def test_what_is_served_is_right_and_counted(self):
        production = self.production()
        service = self.service(production)
        production.deploy(service)
        self.assertAlmostEqual(
            service.price("call_price", 42.0, 40.0, 0.1, 0.2, 0.5),
            4.7594, 4)
        found = telemetry.parse_exposition(service.registry.expose())
        self.assertEqual(
            found[cf.REQUESTS, (("function", "call_price"),)], 2)
        self.assertEqual(found[cf.LATENCY + "_count", ()], 2)


class TestSkills(unittest.TestCase):
    def test_every_field_is_needed(self):
        text = cf.write_skill(cf.SKILLS[0])
        fields = cf.read_skill(text)
        self.assertEqual(fields["name"], cf.SKILLS[0].name)
        for name in cf.FRONT:
            with self.assertRaisesRegex(cf.SkillError, name):
                cf.read_skill(text.replace(f"\n{name}: ", "\nx: ", 1))
        for name in cf.SECTIONS:
            with self.assertRaisesRegex(cf.SkillError, name):
                cf.read_skill(text.replace(f"## {name}\n", "## other\n", 1))
        with self.assertRaises(cf.SkillError):
            cf.read_skill("# no frontmatter")

    def test_every_function_a_skill_names_exists(self):
        for skill in cf.SKILLS:
            for name in skill.functions:
                owner, _, method = name.partition(".")
                found = getattr(cf, owner, None) or getattr(ct, owner, None)
                self.assertIsNotNone(found, name)
                if method:
                    self.assertTrue(callable(getattr(found, method)), name)


class TestDrafts(unittest.TestCase):
    def test_the_wrong_drafts_are_wrong_as_meant(self):
        """Each fails where it should, whatever order they are tried in."""
        drafts = cf.drafts_for(MODERN)
        with self.assertRaises(CompileError):
            compile_cpp(cf.put(MODERN, drafts[cf.FASTER][0]))
        for task, k in ((cf.FASTER, 1), (cf.FASTER, 2), (cf.IMPLIED, 1),
                        (cf.IMPLIED, 2), (cf.WIDER, 0)):
            compile_cpp(cf.put(MODERN, drafts[task][k]))


if __name__ == "__main__":
    unittest.main()
