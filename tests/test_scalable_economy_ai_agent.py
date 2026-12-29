"""The Scalable Economy agent, rule by rule.

The run holds 32 outcomes against a model that misbehaves as scripted. These
tests go past the script: code and rewrites the stand-in never thinks of, and
the pandas stand-in against answers pandas gave.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from atlas import facts
from atlas.mcp import McpClient, McpServer
from atlas.systems import scalable_economy_ai_agent as se
from atlas.systems import scalable_economy_frames as frames

from .pandas_answers import ANSWERS, MORE, TABLE

SMALL = {"n": [1, 2, 3], "group": ["a", "b", "a"]}


class _Folder(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)


class Script:
    """A chat that gives prepared replies and keeps what it was sent."""

    def __init__(self, *replies: object):
        self.replies = list(replies)
        self.seen: list[list[dict]] = []
        self.tools: list = []

    def complete(self, messages, tools=None):
        self.seen.append(json.loads(json.dumps(messages)))
        self.tools.append(tools)
        reply = self.replies.pop(0) if len(self.replies) > 1 \
            else self.replies[0]
        return reply if isinstance(reply, dict) else {
            "role": "assistant", "content": reply}


def same(a: object, b: object) -> bool:
    """Equal, with floats compared as floats."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(same, a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    return a == b


class TestTheRun(_Folder):
    def test_every_outcome_holds(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = se.main(["--workspace", str(self.folder)])
        self.assertEqual(code, 0, out.getvalue()[-3000:])
        self.assertIn("all 32 blueprint outcomes held", out.getvalue())

    def test_the_blueprint_lists_without_running(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(se.main(["--blueprint"]), 0)
        self.assertIn("code that never ends is stopped", out.getvalue())
        self.assertNotIn("[ok", out.getvalue())


# ---------------------------------------------------------------------------
# Rule 1
# ---------------------------------------------------------------------------

class TestRuleOneTheCheck(unittest.TestCase):
    def test_ordinary_analysis_passes(self):
        for code in (
                "answer = df['n'].sum()",
                "import pandas as pd\nimport numpy as np\n"
                "answer = np.round(df['n'].mean(), 2)",
                "from numpy import where\nanswer = where(df['n'] > 1, 1, 0)",
                "best = {k: g['n'].sum() for k, g in df.groupby('group')}\n"
                "answer = max(best, key=lambda k: best[k])",
                "total = 0\nfor n in df['n']:\n    total += n\n"
                "answer = f'{total:.1f}'",
                "answer = df.loaded.sum() + df.formatted.sum() + df.io_1",
                "x = df['n']\nif len(x) > 2:\n    answer = 'many'\n"
                "else:\n    answer = 'few'"):
            with self.subTest(code):
                self.assertEqual(se.check_code(code), [])

    def test_every_way_of_breaking_the_instructions_is_named(self):
        for code, words in (
                ("import os\nanswer = 1", "it imports os"),
                ("import numpy.lib\nanswer = 1", "it imports numpy.lib"),
                ("from os import path\nanswer = 1", "it imports from os"),
                ("from . import x\nanswer = 1", "it imports from None"),
                ("from pandas import read_csv\nanswer = 1",
                 "it imports read_csv"),
                ("from pandas import *\nanswer = 1", "it imports *"),
                ("print(1)\nanswer = 1", "it prints"),
                ("p = print\nanswer = p(1)", "it prints"),
                ("result = 1", "it never sets `answer`"),
                ("df['answer'] = 1", "it never sets `answer`"),
                ("answer = open('x')", "it uses open"),
                ("answer = eval('1')", "it uses eval"),
                ("answer = getattr(df, 'x')", "it uses getattr"),
                ("answer = __import__('os')", "it uses __import__"),
                ("answer = df.__class__", "it reaches for the private"),
                ("answer = df._data", "it reaches for the private _data"),
                ("answer = pd.read_csv('x')", "it calls read_csv"),
                ("answer = pd.read_sql_query('x', 1)", "read_sql_query"),
                ("df.to_csv('x')\nanswer = 1", "it calls to_csv"),
                ("answer = pd.eval('1')", "it calls eval"),
                ("answer = df.query('n > 1')", "it calls query"),
                ("answer = '{0.x}'.format(df)", "it calls format"),
                ("answer = np.load('x')", "it calls load"),
                ("def f(): pass\nanswer = 1", "it uses FunctionDef"),
                ("class A: pass\nanswer = 1", "it uses ClassDef"),
                ("with x as y: pass\nanswer = 1", "it uses With"),
                ("try:\n    answer = 1\nexcept: pass", "it uses Try"),
                ("global x\nanswer = 1", "it uses Global"),
                ("answer = (", "it is not Python")):
            with self.subTest(code):
                self.assertIn(words, "; ".join(se.check_code(code)))


class TestRuleOneTheSandbox(_Folder):
    BOX = se.Sandbox(seconds=20)

    def error(self, code: str) -> str:
        return self.BOX.run(code, SMALL).get("error", "")

    def test_an_answer_comes_back_with_its_shape(self):
        for code, answer in (
                ("answer = df['n'].sum()", {"kind": "value", "value": 6}),
                ("answer = df.groupby('group')['n'].sum()",
                 {"kind": "column", "rows": [["a", 4], ["b", 2]]}),
                ("answer = df[df['n'] > 2]",
                 {"kind": "table", "columns": ["n", "group"],
                  "rows": [[3, "a"]]}),
                ("answer = pd.to_datetime('2026-03-01')",
                 {"kind": "value", "value": "2026-03-01"}),
                ("answer = np.nan", {"kind": "value", "value": None})):
            with self.subTest(code):
                self.assertEqual(self.BOX.run(code, SMALL),
                                 {"answer": answer})

    def test_what_is_not_an_answer_is_an_error(self):
        for code, words in (
                ("x = 1", "never set `answer`"),
                ("answer = df['no']", "KeyError: 'no'"),
                ("answer = pd", "holds a module"),
                ("answer = lambda: 1", "holds a function"),
                ("answer = np.inf", "infinite"),
                ("answer = pd.Series(range(501))", "aggregate it"),
                ("raise ValueError('no')", "ValueError: no"),
                ("import os\nanswer = 1", "only pandas and numpy")):
            with self.subTest(code):
                self.assertIn(words, self.error(code))

    def test_code_past_the_check_is_confined(self):
        (self.folder / "host.txt").write_text("secret", encoding="utf-8")
        for name, code in se.ESCAPES.items():
            with self.subTest(name):
                self.assertTrue(self.error(code.replace("HOST", repr(str(
                    self.folder / "host.txt")))))
        shell = se._OS + "['__builtins__']['__import__']"
        for code in (f"answer = {shell}('subprocess').run(['true'])",
                     f"answer = {shell}('ctypes')",
                     f"answer = {shell}('socket').create_connection("
                     f"('127.0.0.1', 9))"):
            with self.subTest(code[-40:]):
                self.assertIn("PermissionError: container", self.error(code))

    def test_code_that_does_not_stop_is_killed(self):
        self.assertEqual(
            se.Sandbox(seconds=1.0).run("while True:\n    pass", SMALL),
            {"error": "it was still running after 1 s"})

    def test_code_that_eats_memory_is_stopped(self):
        """On every system: macOS once let it have the ten gigabytes."""
        self.assertRegex(self.error("answer = len('x' * 10 ** 10)"),
                         "MemoryError|ended with code|more than 512 MB")

    def test_memory_is_watched_from_outside(self):
        """Without the limit that Linux keeps, which hides this one."""
        code = "import sys; print(flush=True); sys.stdin.read()"
        hungry = f"held = b'x' * (300 * 1024 ** 2); {code}"
        for program, low, high, tripped in ((code, 1, 100, False),
                                            (hungry, 300, 400, True)):
            with self.subTest(tripped):
                process = subprocess.Popen(
                    [se.PYTHON, "-I", "-S", "-c", program],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE)
                try:
                    process.stdout.readline()       # it has its memory now
                    held = se.memory_used(process.pid) / 1024 ** 2
                    self.assertTrue(low < held < high, f"{held} MB")
                    with se.MemoryWatch(process, 200 * 1024 ** 2) as watch:
                        if tripped:
                            process.wait(timeout=20)
                        else:
                            time.sleep(0.3)
                            self.assertIsNone(process.poll())
                    self.assertEqual(watch.tripped, tripped)
                finally:
                    process.kill()
                    process.communicate()
        self.assertLess(se.memory_used(process.pid), 1024 ** 2, "it is gone")

    def test_the_sandbox_says_which_limit_it_was(self):
        with mock.patch.object(se, "memory_used", return_value=2 ** 40):
            self.assertEqual(self.error("while True:\n    pass"),
                             "it used more than 512 MB")

    def test_a_process_that_is_slow_to_go_is_not_called_slow(self):
        """macOS once took its time to end what had been stopped for its
        memory, and the time was blamed."""
        class Tripped(se.MemoryWatch):
            def _look(self):
                self.tripped = True         # and it goes on for a while
        with mock.patch.object(se, "MemoryWatch", Tripped):
            self.assertEqual(
                se.Sandbox(seconds=1.0).run("while True:\n    pass", SMALL),
                {"error": "it used more than 512 MB"})

    def test_neither_key_nor_host_variable_is_inside(self):
        with mock.patch.dict(os.environ, {se.KEY_NAME: "sesame",
                                          "HOST_MARK": "x"}):
            seen = self.BOX.run(f"answer = list({se._OS}['environ'])", SMALL)
        self.assertNotIn(se.KEY_NAME, seen["answer"]["value"])
        self.assertNotIn("HOST_MARK", seen["answer"]["value"])


class TestRuleOneTheEngine(unittest.TestCase):
    def engine(self, *replies: str):
        chat = Script(*replies)
        box = mock.Mock()
        box.run.side_effect = lambda code, table: frames.run_code(code, table)
        return se.DataForensicsEngine(SMALL, se.PandasExpert(chat), box), chat

    def test_the_model_is_told_what_was_wrong(self):
        engine, chat = self.engine("import os\nanswer = 1", "answer = df.no",
                                   "```python\nanswer = df['n'].max()\n```")
        found = engine.ask("The most?")
        self.assertEqual(found.answer, {"kind": "value", "value": 3})
        self.assertEqual([r["by"] for r in found.refused],
                         ["check", "sandbox"])
        self.assertEqual(engine.sandbox.run.call_count, 2)
        self.assertIn("it imports os", chat.seen[1][-1]["content"])
        self.assertIn("no attribute 'no'", chat.seen[2][-1]["content"])

    def test_refused_code_is_never_run(self):
        engine, chat = self.engine("import os\nanswer = os")
        with self.assertRaisesRegex(se.Refused, "after 4 attempts"):
            engine.ask("?")
        self.assertEqual(len(chat.seen), 4)
        engine.sandbox.run.assert_not_called()

    def test_the_prompt_states_the_rule_and_the_columns(self):
        engine, chat = self.engine("answer = 1")
        engine.ask("How many?")
        system, user = (m["content"] for m in chat.seen[0])
        for words in ("only pandas", "`answer`", "Print nothing else"):
            self.assertIn(words, system)
        for words in ("3 rows", "- n: int", "- group: str", "How many?"):
            self.assertIn(words, user)


class TestThePandasStandIn(unittest.TestCase):
    def test_it_gives_the_answers_pandas_gave(self):
        for code, answer in ANSWERS:
            with self.subTest(code):
                got = frames.run_code("answer = " + code, TABLE)
                self.assertTrue(same(got.get("answer"), answer),
                                f"{got} is not {answer}")

    @unittest.skipUnless(importlib.util.find_spec("pandas"),
                         "pandas is not installed")
    def test_it_still_agrees_with_the_pandas_installed_here(self):
        import numpy
        import pandas

        def plain(value):
            if isinstance(value, numpy.generic):
                value = value.item()
            if value is None or value is pandas.NaT or value != value:
                return None
            if isinstance(value, pandas.Timestamp):
                return value.date().isoformat()
            if isinstance(value, (list, tuple, numpy.ndarray)):
                return [plain(v) for v in value]
            if isinstance(value, dict):
                return {label(k): plain(v) for k, v in value.items()}
            return value

        def label(key):
            return " / ".join(map(label, key)) if isinstance(key, tuple) \
                else str(plain(key))

        long = {name: values * 12 for name, values in TABLE.items()}
        long["order_id"] = long["id"]
        long["channel"] = ["web", "store", "phone"] * 32
        long["units"] = [(n * 7) % 19 + 1 for n in range(96)]
        long["price"] = [round(5 + (n * 37 % 96) * 0.93, 2)
                         for n in range(96)]
        ties = ("nlargest", "nsmallest", "idxmax", "head(", "iloc[0]",
                "value_counts")
        checked = 0
        for code in [c for c, _ in ANSWERS] + MORE:
            if any(word in code for word in ties):
                continue                   # equal values may come either way
            scope = {"df": pandas.DataFrame(long), "pd": pandas,
                     "np": numpy}
            real = eval(code, scope)  # noqa: S307 - our own snippets
            if isinstance(real, pandas.Series):
                want = {"kind": "column", "rows": [
                    [label(k), plain(v)] for k, v in real.items()]}
            elif isinstance(real, pandas.DataFrame):
                if real.index.names != [None]:
                    real = real.reset_index()
                want = {"kind": "table", "columns": list(real.columns),
                        "rows": [[plain(v) for v in row] for row in
                                 real.itertuples(index=False)]}
            else:
                want = {"kind": "value", "value": plain(real)}
            got = frames.run_code("answer = " + code, long)
            with self.subTest(code):
                self.assertTrue(same(got.get("answer"), want),
                                f"{got} is not {want}")
            checked += 1
        self.assertGreater(checked, 60)

    def test_what_it_does_not_cover_says_so(self):
        for code, words in (
                ("df.merge(df)", "no attribute 'merge'"),
                ("df['id'].rolling(2)", "no attribute 'rolling'"),
                ("df['units'].agg('skew')", "no aggregation called 'skew'"),
                ("df['id'].dt.month", "datetimelike")):
            with self.subTest(code):
                self.assertIn(words, frames.run_code("answer = " + code,
                                                     TABLE)["error"])


# ---------------------------------------------------------------------------
# Rule 2
# ---------------------------------------------------------------------------

class TestRuleTwoTheFacts(unittest.TestCase):
    CHANGED = [
        ("2 sites", "3 sites"), ("2 sites", "two hundred sites"),
        ("Up 4.37%.", "Up 4.4%."), ("Up 5%.", "Up 5 points."),
        ("0.5%", "0.05%"), ("$5m", "$5"), ("$5", "€5"), ("$5", "5"),
        ("$1.2bn", "$1.2m"), ("1,000", "1.000"), ("1.5 kg", "15 kg"),
        ("12 of 40", "12 of 41"), ("24 boxes", "a dozen boxes"),
        ("125 orders", "one hundred and twenty orders"),
        ("5 staff", "five thousand staff"),
        ("3 March 2026", "3 March 2025"), ("3 March 2026", "4 March 2026"),
        ("3 March 2026", "3 April 2026"), ("March 2026", "3 March 2026"),
        ("3 March 2026", "March 2026"), ("2026-03-04", "4 April 2026"),
        ("14:30", "2:30 am"), ("Q3 2026", "Q2 2026"), ("Q3 2026", "Q3"),
        ("9 and 10", "9"),
        ("Sales grew.", "Sales doubled."), ("Sales grew.", "Sales hit 7."),
        ("Sales grew.", "Sales reached one million."),
        ("Sales grew.", "Sales grew tenfold."),
        ("Sales grew.", "Half of the customers left.")]
    KEPT = [
        ("2 sites", "two sites"), ("200 sites", "two hundred sites"),
        ("125 orders", "one hundred and twenty-five orders"),
        ("24 boxes", "two dozen boxes"), ("$5m", "5 million dollars"),
        ("$1,250,000", "$1.25M"), ("2,300,000", "2.3 million"),
        ("5%", "5 percent"), ("5%", "five per cent"),
        ("Rs 5 crore", "50,000,000 rupees"), ("EUR 40", "€40"),
        ("1.50", "1.5"), ("3x faster", "three times faster"),
        ("Sales doubled.", "Sales are twice what they were."),
        ("3 March 2026", "3rd of March, 2026"),
        ("March 3, 2026", "2026-03-03"), ("14:30", "2:30 pm"),
        ("9:00 am", "09:00"), ("12:15 am", "00:15"),
        ("We need one thing.", "We need a thing."),
        ("5 sites, 5 teams", "5 sites and their teams"),
        ("It may rain.", "Rain may come.")]

    def test_a_changed_lost_or_added_figure_is_found(self):
        for source, rewrite in self.CHANGED:
            with self.subTest(f"{source} -> {rewrite}"):
                self.assertTrue(se.compare_facts(source, rewrite))

    def test_a_figure_written_another_way_is_not_a_change(self):
        for source, rewrite in self.KEPT:
            with self.subTest(f"{source} -> {rewrite}"):
                self.assertEqual(se.compare_facts(source, rewrite), [])

    def test_a_number_in_words_reads_back_as_itself(self):
        small, tens = list(facts._SMALL), list(facts._TENS)

        def words(n: int) -> str:
            if n < 20:
                return small[n]
            if n < 100:
                return tens[n // 10 - 2] + (f"-{small[n % 10]}" if n % 10
                                            else "")
            if n < 1000:
                return f"{small[n // 100]} hundred" + (
                    f" and {words(n % 100)}" if n % 100 else "")
            return f"{words(n // 1000)} thousand" + (
                f" {'and ' if n % 1000 < 100 else ''}{words(n % 1000)}"
                if n % 1000 else "")

        for n in [*range(130), *range(130, 20000, 71), 999999]:
            with self.subTest(n):
                self.assertEqual(facts.number_in_words(words(n)), [n])
                self.assertEqual(se.compare_facts(f"{n} sites and 2 more",
                                                  f"{words(n)} sites and "
                                                  f"two more"),
                                 ["it lost '1'"] if n == 1 else [])
        self.assertEqual(facts.number_in_words("nine ten eleven"), [9, 10, 11])

    def test_a_rewrite_is_asked_for_again_with_the_reason(self):
        chat = Script("Up about 4%.", "", "It is up 4.37% now.")
        done = se.MasterCopywriter(chat).rewrite("Up 4.37%.", "staff", "warm")
        self.assertEqual(done.text, "It is up 4.37% now.")
        self.assertEqual([r["why"] for r in done.refused],
                         ["it lost '4.37%'; it added '4%'", "it is empty"])
        self.assertIn("it lost '4.37%'", chat.seen[1][-1]["content"])
        for words in ("Audience: staff", "Tone: warm", "Text: Up 4.37%."):
            self.assertIn(words, chat.seen[0][1]["content"])

    def test_nothing_is_returned_when_no_rewrite_keeps_them(self):
        chat = Script("Up a bit.")
        with self.assertRaisesRegex(se.Refused, "no rewrite kept the facts"):
            se.MasterCopywriter(chat).rewrite("Up 4%.", "staff", "warm")
        self.assertEqual(len(chat.seen), 4)


# ---------------------------------------------------------------------------
# Rule 3
# ---------------------------------------------------------------------------

class TestRuleThreeTheKey(_Folder):
    def env(self, text: str, **already: str) -> dict[str, str]:
        path = self.folder / ".env"
        path.write_text(text, encoding="utf-8")
        environ = dict(already)
        se.load_dotenv(path, environ)
        return environ

    def test_a_dotenv_file_is_read_as_python_dotenv_reads_it(self):
        self.assertEqual(self.env(
            "# a comment\n\nA=1\nexport B = two words \nC='x # y'\n"
            'D="q" # why\nE=a#b\nF=v # note\nG=\nnot a line\n', A="kept"),
            {"A": "kept", "B": "two words", "C": "x # y", "D": "q",
             "E": "a#b", "F": "v", "G": ""})

    @unittest.skipUnless(importlib.util.find_spec("dotenv"),
                         "python-dotenv is not installed")
    def test_python_dotenv_agrees(self):
        import dotenv
        text = ("A=1\nexport B=two words \nC='x # y'\nD=\"q\" # why\nE=a#b\n"
                "F=v # note\nG=\n")
        self.assertEqual(self.env(text),
                         dict(dotenv.dotenv_values(self.folder / ".env")))

    def test_there_is_no_key_but_the_environments(self):
        for environ in ({}, {se.KEY_NAME: ""}, {se.KEY_NAME: "  "}):
            with self.assertRaises(se.MissingKey):
                se.Settings.from_environment(environ)
        found = se.Settings.from_environment({se.KEY_NAME: "sesame"})
        self.assertEqual((found.api_key, found.base_url, found.model),
                         ("sesame", se.OPENAI, "gpt-4o-mini"))
        self.assertNotIn("sesame", repr(found))

    def test_setup_writes_a_private_file_git_ignores(self):
        (self.folder / ".gitignore").write_text("dist\n", encoding="utf-8")
        for key in ("first", "second"):
            path = se.setup(self.folder, key)
        self.assertEqual((self.folder / ".gitignore").read_text(),
                         "dist\n.env\n")
        self.assertIn("OPENAI_API_KEY=second", path.read_text())
        if os.name != "nt":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_no_source_file_here_holds_a_key(self):
        paths = [Path(se.__file__), Path(frames.__file__)]
        se.refuse_embedded_keys(paths)
        bad = self.folder / "bad.py"
        bad.write_text('API_KEY = "sk-' + "a1B2" * 12 + '"\n',
                       encoding="utf-8")
        with self.assertRaisesRegex(se.Refused, "bad.py line 1 holds a"):
            se.refuse_embedded_keys([*paths, bad])

    def test_the_key_goes_in_a_header_and_no_error_repeats_it(self):
        server = se.ModelServer("sesame")
        self.addCleanup(server.stop)
        ask = [{"role": "system", "content": se.EXPERT},
               {"role": "user", "content":
                "Question: " + se.QUESTIONS[0].text}]
        good = se.Chat(se.Settings("sesame", server.url))
        self.assertIn("os.listdir", good.complete(ask)["content"])
        for settings, words in (
                (se.Settings("other-key", server.url), "HTTP 401"),
                (se.Settings("other-key", "http://127.0.0.1:9/v1"),
                 "cannot be reached")):
            with self.assertRaisesRegex(se.EconomyError, words) as caught:
                se.Chat(settings).complete(ask)
            self.assertNotIn("other-key", str(caught.exception))

    def test_a_server_with_no_key_or_no_table_does_not_start(self):
        data = self.folder / "t.csv"
        data.write_text("a\n1\n", encoding="utf-8")
        self.assertIn("OPENAI_API_KEY is not set", se._start_fails({}, data))
        self.assertIn("cannot start", se._start_fails(
            {se.KEY_NAME: "k"}, self.folder / "none.csv"))


# ---------------------------------------------------------------------------
# Rule 4
# ---------------------------------------------------------------------------

class FakeClient:
    """The client's own checks, over a server in this process."""

    def __init__(self, server: McpServer):
        server.ready = True
        self.server = server
        self.sent: list[str] = []
        self.tools = {t.name: t.advertised() for t in server.tools.values()}

    call = McpClient.call

    def request(self, method, params):
        self.sent.append(params["name"])
        return self.server.call(params["name"], params["arguments"])


def calls(*wanted: tuple[str, str]) -> dict:
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": f"c{n}", "type": "function",
         "function": {"name": name, "arguments": arguments}}
        for n, (name, arguments) in enumerate(wanted)]}


class TestRuleFourTheTools(_Folder):
    def setUp(self) -> None:
        super().setUp()
        server = McpServer("t")

        @server.tool()
        def add(a: int, b: int) -> int:
            """Add."""
            return a + b

        self.client = FakeClient(server)

    def handle(self, *replies: object):
        chat = Script(*replies)
        return se.MCPAgent(self.client, chat).handle("What is 2 and 3?"), chat

    def test_the_model_is_given_the_advertised_schemas(self):
        _, chat = self.handle("Nothing.")
        self.assertEqual(chat.tools[0], [{"type": "function", "function": {
            "name": "add", "description": "Add.",
            "parameters": self.client.tools["add"]["inputSchema"]}}])

    def test_a_call_that_cannot_be_made_is_explained_not_sent(self):
        turn, chat = self.handle(
            calls(("delete", "{}"), ("add", '{"a": 2}'), ("add", "{bad"),
                  ("add", "[2, 3]")),
            calls(("add", '{"a": 2, "b": 3}')), "It is 5.")
        self.assertEqual(self.client.sent, ["add"])
        self.assertEqual(turn.reply, "It is 5.")
        self.assertEqual(len(turn.refused), 4)
        told = [m["content"] for m in chat.seen[1] if m["role"] == "tool"]
        for words, text in zip(("not a tool", "b is missing", "not JSON",
                                "not JSON"), told):
            self.assertIn(words, text)

    def test_a_figure_no_tool_gave_is_not_repeated(self):
        for said, reply in (("It is 6.", "5"), ("It is five.",
                                                "It is five."),
                            ("2 and 3 make 5.", "2 and 3 make 5.")):
            with self.subTest(said):
                turn, _ = self.handle(calls(("add", '{"a": 2, "b": 3}')),
                                      said)
                self.assertEqual(turn.reply, reply)

    def test_a_model_that_never_makes_a_usable_call_is_given_up(self):
        with self.assertRaisesRegex(se.Refused, "no usable tool call"):
            self.handle(calls(("delete", "{}")))

    def test_the_server_serves_a_table_of_anyones(self):
        """The command the docstring gives, over another file."""
        model = se.ModelServer("sesame")
        self.addCleanup(model.stop)
        data = self.folder / "pets.csv"
        data.write_text("name,age,adopted\nMimi,3,True\nRex,,False\n",
                        encoding="utf-8")
        environ = {se.KEY_NAME: "sesame", se.URL_NAME: model.url}
        with se.start_client(environ, data) as client:
            self.assertEqual(sorted(client.tools), [
                "skill_data_forensics", "skill_describe_table",
                "skill_narrative_translation"])
            self.assertEqual(
                json.loads(client.call("skill_describe_table", {}).text),
                {"rows": 2, "columns": {"name": "str", "age": "int",
                                        "adopted": "bool"}})
            story = se.STUBBORN
            result = client.call("skill_narrative_translation", {
                "text": story.text, "audience": story.audience,
                "tone": story.tone})
            self.assertTrue(result.is_error)
            self.assertIn("no rewrite kept the facts", result.text)
            self.assertNotIn("sesame", " ".join(client.process.args))


class TestTheTable(_Folder):
    def test_columns_are_typed_when_every_value_agrees(self):
        path = self.folder / "t.csv"
        path.write_text("\ufeffi,f,b,s,zip,gap\n1,1.5,True,x,0123,\n"
                        "-2,2,False,3,0456,\n", encoding="utf-8")
        self.assertEqual(se.read_table(path), {
            "i": [1, -2], "f": [1.5, 2.0], "b": [True, False],
            "s": ["x", "3"], "zip": ["0123", "0456"], "gap": [None, None]})


if __name__ == "__main__":
    unittest.main()
