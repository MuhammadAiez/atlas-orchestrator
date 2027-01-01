"""The pages on which the programs run: the same answers as installed, and
nothing that could leave the browser."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from atlas import __version__, yaml
from atlas.systems import agentgate_known, in_browser
from atlas.systems.jobcheck_show import SAMPLE

ROOT = Path(__file__).resolve().parent.parent
PYTHON = ROOT / "docs" / "python"
#: Pyodide 314.0.8 as npm has it, whose own checksum was compared.
FILES = {
    "pyodide.mjs":
        "1bb8cc14f9405aaa7cd4e00c12edd0a8539de9cc026618d6ee5a9663f367dc70",
    "pyodide.asm.mjs":
        "22514b8be6980e28a02c8b1d6387ce8dfe666fc4edf8d547cff5dce29ff4d972",
    "pyodide.asm.wasm":
        "e14d49ceca9b4a0e274ea918f3a898de2d3880b6e5573a6cfe1a2267ecc70329",
    "python_stdlib.zip":
        "2bd3394a145bfbbe5bbc9d9d6ab9136abbb986c6fef6c142b3a2962227aa5c28",
    "pyodide-lock.json":
        "5dc2fc119108bc148c7457dc86e7675b5c87e1cafd420b9c34c1eaef7b36c010",
}
ASKED = (
    ("job", {"text": SAMPLE["message.txt"]}, None),
    ("job", {"text": SAMPLE["data.txt"]}, None),
    ("job", {"name": "a.html"}, SAMPLE["assistant.html"]),
    ("job", {"text": "  "}, None),
    ("luck", {"prices": "harbour", "hold": "price > average(200)"}, None),
    ("luck", {"prices": "harbour", "hold": "price > average(20)"}, None),
    ("luck", {"prices": "tides", "buy": "rsi(14) < 30",
              "sell": "rsi(14) > 60"}, None),
    ("luck", {"prices": "harbour", "hold": "price >"}, None),
    ("app", {"text": agentgate_known.SAMPLE["files"]}, None),
    ("app", {"text": agentgate_known.SAMPLE["code"], "code": True}, None),
    ("app", {"text": "npx -y a-thing /home ~ / C:/Users/b"}, None),
    ("app", {"text": "hello"}, None),
    ("app", {"name": "config.toml"}, '[mcp_servers.a]\ncommand = "uvx"\n'
     'args = ["mcp-server-fetch"]\n'))[:None if sys.version_info
                                          >= (3, 11) else -1]


def build():
    spec = importlib.util.spec_from_file_location(
        "build_site", ROOT / "scripts" / "build_site.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def ask(name: str, asked: object, data: str | None = None) -> dict:
    return json.loads(in_browser.answer(
        name, json.dumps(asked), None if data is None else data.encode()))


class TestWhatAPageIsTold(unittest.TestCase):
    def setUp(self):
        in_browser._tried.clear()

    def test_a_post_in_pieces_is_the_post(self):
        for name, text in SAMPLE.items():
            if name.endswith(".html"):
                continue
            said = ask("job", {"text": text})
            with self.subTest(name):
                self.assertEqual("".join(t for t, _ in said["text"]).split(),
                                 text.split())
                self.assertEqual(any(m for _, m in said["text"]),
                                 bool(said["signs"]))

    def test_a_scam_gets_no_answer_and_a_short_post_does(self):
        self.assertEqual(ask("job", {"text": SAMPLE["message.txt"]})[
            "letter"], "")
        self.assertIn("I would like to know", " ".join(ask("job", {
            "text": SAMPLE["designer.txt"]})["letter"].split()))

    def test_a_saved_page_shows_what_it_hides(self):
        said = ask("job", {"name": "x.html"}, SAMPLE["assistant.html"])
        self.assertTrue(said["hidden"])
        self.assertEqual(said["verdict"], "stop")

    def test_each_idea_counts_and_a_fault_is_none(self):
        counts = [ask("luck", {"prices": p, "hold": h, "before": b}).get(
            "ideas_tried") for p, h, b in (
                ("tides", "price > average(50)", 0),
                ("tides", "PRICE >  average(50)", 0),
                ("tides", "price > nonsense", 0),
                ("tides", "price > average(20)", 0),
                ("tides", "price > average(20)", 5),
                ("harbour", "price > average(20)", 0))]
        self.assertEqual(counts, [1, 1, None, 2, 7, 1])

    def test_a_file_of_ones_own(self):
        rows = "\n".join(f"{1 + n % 28:02}/{1 + n // 28:02}/2024,{100 + n}"
                         for n in range(300))
        said = ask("luck", {"hold": "price > average(5)", "name": "a.csv",
                            "prices": "own"}, "Date,Close\n" + rows)
        self.assertEqual(said["from"], "2024-01-06")
        self.assertIn("<svg", said["picture"])

    def test_what_a_reader_can_mend_is_a_sentence(self):
        for name, asked in (("job", {"text": ""}), ("luck", {}),
                            ("app", {}), ("app", {"text": "{"}),
                            ("luck", {"prices": "../x", "hold": "1<2"}),
                            ("luck", {"prices": "tides"}),
                            ("luck", {"prices": "tides", "hold": "1<2",
                                      "fee": "much"}),
                            ("luck", {"prices": "tides", "hold": "1<2",
                                      "fee": 99})):
            with self.subTest(asked):
                self.assertEqual(set(ask(name, asked)), {"error"})


    def test_an_app_that_works_on_code_can_more(self):
        text = "npx -y @upstash/context7-mcp@1.0.0"
        self.assertEqual([ask("app", {"text": text, "code": code})["verdict"]
                          for code in (False, True)], ["fine", "leak"])

    def test_a_file_that_is_no_settings(self):
        for data in (b"\xff\xfe\x00", b"x" * 20_000_000):
            with self.subTest(len(data)):
                self.assertEqual(set(json.loads(in_browser.answer(
                    "app", "{}", data))), {"error"})


class TestWhatTheBrowserIsGiven(unittest.TestCase):
    def test_the_modules_are_enough_and_no_more_is_needed(self):
        """As in the browser: these files, the standard library, and nothing
        else of this project."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "atlas.zip"
            path.write_bytes(build().packed())
            done = subprocess.run([sys.executable, "-I", "-c", (
                "import sys, json; sys.path.insert(0, sys.argv[1])\n"
                "from atlas.systems import in_browser as b\n"
                "assert sys.argv[1] in b.__file__\n"
                "print(json.dumps([b.answer(n, json.dumps(a), None if d is "
                "None else d.encode()) for n, a, d in json.loads("
                "sys.argv[2])]))"), str(path), json.dumps(ASKED)],
                capture_output=True, text=True, timeout=120)
        self.assertEqual(done.stderr, "")
        in_browser._tried.clear()
        self.assertEqual([json.loads(a) for a in json.loads(done.stdout)],
                         [ask(*one) for one in ASKED])

    def test_the_same_wherever_it_is_made(self):
        made = build().packed()
        with zipfile.ZipFile(io.BytesIO(made)) as found:
            for entry in found.infolist():
                self.assertEqual((entry.date_time, entry.compress_type,
                                  entry.create_system),
                                 ((1980, 1, 1, 0, 0, 0), 0, 3))
                self.assertNotIn(b"\r", found.read(entry))


@unittest.skipUnless(PYTHON.is_dir(), "the source archive has no Python for "
                                      "the browser")
class TestPythonForTheBrowser(unittest.TestCase):
    def test_it_is_the_one_that_was_checked(self):
        self.assertEqual({p.name for p in PYTHON.iterdir()},
                         {*FILES, "atlas.zip", "LICENSE.txt"})
        for name, digest in FILES.items():
            with self.subTest(name):
                self.assertEqual(hashlib.sha256(
                    (PYTHON / name).read_bytes()).hexdigest(), digest)
        text = (PYTHON / "LICENSE.txt").read_text(encoding="utf-8")
        self.assertIn("Mozilla Public License Version 2.0", text)
        self.assertIn("PYTHON SOFTWARE FOUNDATION LICENSE", text)

    def test_the_share_that_has_come_is_a_share_of_all(self):
        text = (ROOT / "docs/site/worker.js").read_text(encoding="utf-8")
        names = re.findall(r"'([\w.-]+)'", text.partition("const PARTS = [")[
            2].partition("]")[0])
        self.assertEqual({*names, "pyodide.mjs"}, set(FILES))
        self.assertEqual(int(re.findall(r"SIZE = (\d+)", text)[0]), sum(
            (PYTHON / n).stat().st_size for n in names))

    def test_the_modules_there_are_todays(self):
        self.assertEqual((PYTHON / "atlas.zip").read_bytes(),
                         build().packed(), "run scripts/build_site.py")

    def test_it_answers_as_the_installed_programs_do(self):
        """In node, which runs WebAssembly as a browser does."""
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not installed")
        version = subprocess.run([node, "--version"], capture_output=True,
                                 text=True).stdout
        if int(re.findall(r"\d+", version)[0]) < 20:
            self.skipTest(f"node {version.strip()} is too old")
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "ask.mjs"
            script.write_text("""
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const [where, asked] = process.argv.slice(2);
const { loadPyodide } = await import(pathToFileURL(where + '/pyodide.mjs'));
const python = await loadPyodide({ indexURL: where + '/' });
python.unpackArchive(readFileSync(where + '/atlas.zip').buffer.slice(0), 'zip');
""".replace("readFileSync(where + '/atlas.zip').buffer.slice(0)",
            "new Uint8Array(readFileSync(where + '/atlas.zip'))") + """
const { answer } = python.pyimport('atlas.systems.in_browser');
console.log(JSON.stringify(JSON.parse(asked).map(([name, one, data]) => answer(
  name, JSON.stringify(one),
  data === null ? undefined : new TextEncoder().encode(data)))));
""", encoding="utf-8")
            done = subprocess.run(
                [node, str(script), str(PYTHON), json.dumps(ASKED)],
                capture_output=True, text=True, encoding="utf-8", timeout=300)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        in_browser._tried.clear()
        self.assertEqual([json.loads(a) for a in json.loads(
            done.stdout.splitlines()[-1])], [ask(*one) for one in ASKED])


class TestTellingItsMaker(unittest.TestCase):
    FORMS = ROOT / ".github" / "ISSUE_TEMPLATE"

    def test_the_forms_are_what_github_takes(self):
        for name in ("was-this-right.yml", "fault.yml"):
            form = yaml.load((self.FORMS / name).read_text(encoding="utf-8"))
            with self.subTest(name):
                self.assertTrue(form["name"] and form["description"])
                fields = [f for f in form["body"] if f["type"] != "markdown"]
                self.assertLessEqual({f["type"] for f in fields}, {
                    "input", "textarea", "dropdown", "checkboxes"})
                ids = [f["id"] for f in fields]
                self.assertEqual(len(ids), len(set(ids)))
                self.assertTrue(all(f["attributes"]["label"]
                                    for f in fields))
                self.assertIn("Everybody can read", form["body"][0][
                    "attributes"]["value"])

    def test_the_page_fills_in_fields_that_are_there(self):
        script = (ROOT / "docs/site/try.js").read_text(encoding="utf-8")
        given = re.findall(r"(\w+):", re.sub(r"`.*?`|'.*?'", "", script.partition(
            "URLSearchParams({")[2].partition("});")[0]))
        self.assertEqual(given, ["template", "title", "page", "said"])
        form = yaml.load((self.FORMS / "was-this-right.yml").read_text(
            encoding="utf-8"))
        kinds = {f.get("id"): f["type"] for f in form["body"]}
        # GitHub fills in these two kinds only
        self.assertEqual([kinds[k] for k in given[2:]],
                         ["input", "textarea"])
        for page in TestNothingLeaves.PAGES:
            self.assertIn('data-tell="https://github.com/MuhammadAiez/'
                          'atlas-orchestrator/issues/new"',
                          (ROOT / "docs" / page).read_text(encoding="utf-8"))

    def test_the_headline_holds_nothing_that_was_pasted(self):
        """The one thing that the link takes along."""
        odd = "zebraquark"
        in_browser._tried.clear()
        for name, asked in (
                ("job", {"text": f"{odd}: pay a deposit of $35 to {odd}"}),
                ("job", {"text": f"We need {odd}. Write to {odd}@gmail.com"}),
                ("app", {"text": json.dumps({"mcpServers": {
                    odd: {"command": "uvx", "args": ["mcp-server-fetch"]},
                    odd + "2": {"command": "npx", "args": [
                        "@modelcontextprotocol/server-filesystem",
                        f"/Users/{odd}"]}}})}),
                ("app", {"text": f"npx {odd}"}),
                ("luck", {"prices": "tides", "hold": "price > 1"})):
            said = ask(name, asked)
            with self.subTest(asked):
                self.assertNotIn(odd, said.get("headline",
                                               said.get("meaning")))
                self.assertEqual(said["version"], __version__)


class TestNothingLeaves(unittest.TestCase):
    PAGES = ("is-this-job-real.html", "was-it-luck.html",
             "what-can-my-ai-do.html")

    def test_the_rule_of_the_pages(self):
        for name in self.PAGES:
            page = (ROOT / "docs" / name).read_text(encoding="utf-8")
            rule = re.findall(r'Content-Security-Policy" content="([^"]+)"',
                              page)
            self.assertEqual(len(rule), 1)
            parts = {p.split()[0]: p.split()[1:] for p in rule[0].split(";")}
            with self.subTest(name):
                self.assertEqual(parts, {
                    "default-src": ["'none'"], "img-src": ["'self'"],
                    "style-src": ["'self'"],
                    "script-src": ["'self'", "'wasm-unsafe-eval'"],
                    "connect-src": ["'self'"], "worker-src": ["blob:"],
                    "font-src": ["'self'"], "base-uri": ["'none'"],
                    "form-action": ["'none'"]})
                self.assertLess(page.index("Content-Security"),
                                page.index("<script"))

    def test_the_scripts_name_no_other_place_and_write_no_html(self):
        for name in ("try.js", "worker.js"):
            text = (ROOT / "docs" / "site" / name).read_text(encoding="utf-8")
            for word in ("http:", "https:", "innerHTML", "outerHTML",
                         "insertAdjacent", "document.write", "eval(",
                         "sendBeacon", "XMLHttpRequest", "WebSocket",
                         "localStorage", "document.cookie"):
                self.assertNotIn(word, text, name)
        # Firefox holds what a module brings along for a worker of its own
        for path in ("site/worker.js", "python/pyodide.mjs"):
            if (ROOT / "docs" / path).is_file():
                self.assertNotRegex((ROOT / "docs" / path).read_text(
                    encoding="utf-8"), r"(?m)(?:^|;)\s*import[\s{*'\"]", path)
        # the worker has to be a blob, or the page's rule is not its rule
        text = (ROOT / "docs/site/try.js").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"new Worker\((\w+)", text), ["link"])
        self.assertIn("const link = URL.createObjectURL(new Blob(", text)


if __name__ == "__main__":
    unittest.main()
