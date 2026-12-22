"""Confinement, tried from inside: every test is a process of its own.

An audit hook cannot be taken off again, so none of this can run in the
suite's own process.
"""

from __future__ import annotations

import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from atlas import confine as confinement


class TestConfinement(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)

    def confined(self, body: str, allowed: str = "[]") -> str:
        """What ``body`` prints from a process confined to a workspace."""
        workspace = self.folder / "work"
        image = self.folder / "image"
        workspace.mkdir(exist_ok=True)
        image.mkdir(exist_ok=True)
        (image / "confine.py").write_bytes(
            Path(confinement.__file__).read_bytes())
        (self.folder / "secret.txt").write_text("secret", encoding="utf-8")
        program = image / "try.py"
        program.write_text(
            "import os, sys, socket\n"
            "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
            "import confine\n"
            "sys.path.pop(0)\n"
            f"confine.confine(os.getcwd(), os.path.dirname("
            f"os.path.abspath(__file__)), {allowed})\n"
            f"HOST = {str(self.folder)!r}\n"
            "try:\n"
            + "".join(f"    {line}\n" for line in body.splitlines())
            + "    print('allowed')\n"
            "except Exception as exc:\n"
            "    print(type(exc).__name__, exc)\n", encoding="utf-8")
        done = subprocess.run(
            [sys.executable, "-I", "-S", "-B", str(program)], cwd=workspace,
            capture_output=True, text=True, timeout=60)
        return done.stdout.strip() + done.stderr[-300:]

    def test_the_workspace_is_its_own(self):
        self.assertEqual(self.confined(
            "open('a.txt', 'w').write('x')\nos.mkdir('d')\n"
            "os.rename('a.txt', 'd/b.txt')\nos.listdir('.')\n"
            "assert open('d/b.txt').read() == 'x'\nos.remove('d/b.txt')\n"
            "import http.client"), "allowed")

    def test_every_way_out_is_refused(self):
        (self.folder / "work.txt").write_text("beside", encoding="utf-8")
        ways = {
            "read": "open(HOST + '/secret.txt')",
            "read low": "os.open(HOST + '/secret.txt', os.O_RDONLY)",
            "dots": "open('../secret.txt')",
            "write": "open(HOST + '/new.txt', 'w')",
            "write low": "os.open('../new.txt', os.O_WRONLY | os.O_CREAT)",
            "write image": "open(confine.__file__, 'a')",
            "write image low": "os.open(confine.__file__, os.O_WRONLY)",
            "sibling": "open('../work.txt')",
            "write sibling": "open('../work.txt', 'w')",
            "list": "os.listdir(HOST)", "scan": "os.scandir('..')",
            "delete": "os.remove(HOST + '/secret.txt')",
            "move out": "open('m', 'w').close()\nos.rename('m', '../m')",
            "folder": "os.mkdir('../made')",
            "shell": "os.system('echo hi')",
            "process": "import subprocess\n"
                       "subprocess.run([sys.executable, '-c', '1'])",
            "native": "import ctypes", "database":
                "import sqlite3\nsqlite3.connect(HOST + '/x.db')",
            "listen": "socket.socket().bind(('127.0.0.1', 0))",
            "datagram": "socket.socket(socket.AF_INET, socket.SOCK_DGRAM)"
                        ".sendto(b'x', ('127.0.0.1', 9))",
            "connect": "socket.create_connection(('127.0.0.1', 9))"}
        for name, body in ways.items():
            with self.subTest(name):
                self.assertRegex(self.confined(body),
                                 r"^PermissionError container: .*refused$")
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()),
                         ["image", "secret.txt", "work", "work.txt"])
        self.assertEqual((self.folder / "work.txt").read_text(), "beside")

    @unittest.skipIf(sys.platform == "win32", "links need a privilege there")
    def test_a_link_out_of_the_workspace_is_followed_and_refused(self):
        (self.folder / "work").mkdir()
        (self.folder / "work" / "link").symlink_to(self.folder / "secret.txt")
        self.assertIn("read outside", self.confined("open('link')"))

    def test_only_a_named_address_can_be_reached(self):
        with socket.create_server(("127.0.0.1", 0)) as one, \
                socket.create_server(("127.0.0.1", 0)) as two:
            allowed = f"[('127.0.0.1', {one.getsockname()[1]})]"
            for server, expected in ((one, "allowed"),
                                     (two, "PermissionError container: "
                                      "connection outside its network "
                                      "refused")):
                self.assertEqual(self.confined(
                    f"socket.create_connection(('127.0.0.1', "
                    f"{server.getsockname()[1]})).close()", allowed), expected)

    def test_it_needs_nothing_from_the_package(self):
        """It is copied beside other programs, so it must stand alone."""
        source = Path(confinement.__file__).read_text(encoding="utf-8")
        imports = [line for line in source.splitlines()
                   if line.startswith(("import ", "from "))]
        self.assertEqual(imports, [
            "from __future__ import annotations", "import os", "import sys",
            "from typing import Any, Iterable"])


if __name__ == "__main__":
    unittest.main()
