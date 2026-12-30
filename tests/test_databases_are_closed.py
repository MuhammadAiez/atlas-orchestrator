"""A database that is closed while another thread writes to it ends the whole
program, without an exception and without a word. A run on Windows vanished
like that in the middle of a test."""

from __future__ import annotations

import ast
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

HAMMER = """
import sqlite3, sys, tempfile, threading, time
from pathlib import Path
sys.setswitchinterval(1e-5)
{imports}
for _ in range(60):
    with tempfile.TemporaryDirectory() as folder:
        log = {make}
        def write():
            while True:
                try:
                    {write}
                except sqlite3.ProgrammingError:    # closed, and said so
                    return
        failed = []
        threading.excepthook = lambda a: failed.append(str(a.exc_value))
        threads = [threading.Thread(target=write) for _ in range(4)]
        for t in threads:
            t.start()
        time.sleep(.004)
        log.close()
        for t in threads:
            t.join()
        assert not failed, failed
print("alive")
"""


def _calls(node: ast.AST, name: str) -> list[ast.Call]:
    return [n for n in ast.walk(node) if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute) and n.func.attr == name]


class TestEveryDatabase(unittest.TestCase):
    def test_one_that_threads_share_is_closed_under_its_lock(self):
        shared = 0
        for path in sorted((ROOT / "atlas").rglob("*.py")):
            for klass in ast.walk(ast.parse(path.read_text("utf-8"))):
                if not isinstance(klass, ast.ClassDef):
                    continue
                names = {
                    target.attr for node in ast.walk(klass)
                    if isinstance(node, ast.Assign)
                    and isinstance(node.value, ast.Call)
                    and ast.unparse(node.value.func) == "sqlite3.connect"
                    and any(k.arg == "check_same_thread"
                            for k in node.value.keywords)
                    for target in node.targets
                    if isinstance(target, ast.Attribute)}
                locked = {
                    id(call) for node in ast.walk(klass)
                    if isinstance(node, ast.With) and "lock" in ast.unparse(
                        node.items[0].context_expr)
                    for call in _calls(node, "close")}
                for name in names:
                    closing = [c for c in _calls(klass, "close")
                               if ast.unparse(c.func) == f"self.{name}.close"]
                    shared += 1
                    with self.subTest(path.name, klass=klass.name):
                        self.assertTrue(closing, "nobody closes it")
                        self.assertTrue(all(id(c) in locked for c in closing))
        self.assertGreaterEqual(shared, 7)

    def test_closing_one_that_is_written_to_ends_nobody(self):
        for imports, make, write in (
                ("from atlas.systems.digital_housing_enterprise_agent_system "
                 "import PermanentLog", "PermanentLog(Path(folder) / 'x.db')",
                 "log.record('a', 'b', 'c', 'd' * 500)"),
                ("from atlas.memory import MemoryStore",
                 "MemoryStore(Path(folder) / 'x.db')",
                 "log.remember('k', 'v' * 500)")):
            with self.subTest(make):
                ended = subprocess.run(
                    [sys.executable, "-c", HAMMER.format(
                        imports=imports, make=make, write=write)],
                    cwd=ROOT, capture_output=True, text=True, timeout=240)
                self.assertEqual((ended.returncode, ended.stdout.strip()),
                                 (0, "alive"), ended.stderr[-1500:])


if __name__ == "__main__":
    unittest.main()
