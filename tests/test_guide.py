"""The guides, held to what the programs do."""

from __future__ import annotations

import gc
import importlib.util
import os
import re
import shlex
import socket
import unittest
import warnings
from pathlib import Path
from unittest import mock

from atlas.systems import agentgate as ag
from atlas.systems import agentgate_setup as setup
from atlas.systems import (critpath, jobcheck, luckcheck, orchestra,
                           recollect, sqlguard, wellcheck)

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"


def draw():
    spec = importlib.util.spec_from_file_location(
        "draw_guide", ROOT / "scripts" / "draw_guide.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestTheGuides(unittest.TestCase):
    #: Each guide, how many pictures and links it has, and its program.
    GUIDES = {"agentgate": (6, ag._parser), "sqlguard": (4, sqlguard._parser),
              "critpath": (4, critpath._parser),
              "wellcheck": (3, wellcheck._parser),
              "recollect": (3, recollect._parser),
              "jobcheck": (3, jobcheck._parser),
              "orchestra": (2, orchestra._parser),
              "luckcheck": (4, luckcheck._parser)}

    def text(self, name: str) -> str:
        return (DOCS / f"{name}.md").read_text(encoding="utf-8")

    def test_every_guide_is_looked_at(self):
        self.assertEqual({p.stem for p in DOCS.glob("*.md")},
                         set(self.GUIDES))

    @unittest.skipIf(os.name == "nt", "the pictures are of another system")
    def test_the_pictures_are_what_they_print(self):
        for name, text in draw().drawn().items():
            with self.subTest(name):
                self.assertEqual((DOCS / name).read_text(encoding="utf-8"),
                                 text, "run: python scripts/draw_guide.py")

    @unittest.skipIf(os.name == "nt", "the pictures are of another system")
    def test_what_others_left_open_is_in_no_picture(self):
        """Python says so whenever it throws it away, which was once while a
        picture was drawn."""
        class Left:
            pass
        main = critpath.main

        def while_drawing(*args):
            left = Left()
            left.itself, left.open = left, socket.socket()
            del left
            gc.collect()
            return main(*args)
        with warnings.catch_warnings():
            warnings.simplefilter("always")
            with mock.patch.object(critpath, "main", while_drawing):
                found, _ = draw().scheduled()
        self.assertNotIn("Warning", "".join(t for _, t in found.values()))

    def test_every_picture_and_link_is_there(self):
        for name, (count, _) in self.GUIDES.items():
            text = self.text(name)
            links = [link for link in re.findall(
                r"\]\((?!https?:)([^)#]+)\)", text)]
            with self.subTest(name):
                for link in links:
                    self.assertTrue((DOCS / link).is_file(), link)
                used = {Path(link).name for link in links
                        if link.startswith(name + "/")}
                self.assertEqual({p.name for p in (DOCS / name).iterdir()},
                                 used)
                self.assertGreaterEqual(len(used), count - 1)
                for alt in re.findall(r"!\[([^\]]*)\]", text):
                    self.assertGreater(len(alt), 15, "say what it shows")

    def test_every_command_is_one_that_it_takes(self):
        for name, (_, parser) in self.GUIDES.items():
            text = self.text(name)
            found = re.findall(rf"`({name}(?: [^`]+)?)`", text)
            found += re.findall(rf"(?m)^({name}.*)$", text)
            self.assertGreater(len(found), 4)
            for command in found:
                words = shlex.split(command)[1:]
                with self.subTest(command):
                    if words:
                        parser().parse_args(words)

    def test_the_table_of_profiles(self):
        """Each cell is worked out again from the policy itself."""
        def tool(name: str) -> dict:
            return {"name": name, "inputSchema": {"properties": {
                "path": {"type": "string"}}}}
        columns = (["read_file"], ["write_file"], [
            "run_command", "delete_file", "pay", "send_mail"])
        names = [n for column in columns for n in column]
        for profile in setup.PROFILES:
            row = re.search(rf"(?m)^\| \*\*{profile}\*\* \| (.*) \|$",
                            self.text("agentgate")).group(1).split(" | ")
            policy = setup.Policy(setup.policy_text(setup.rules_for(
                {"s": {n: tool(n) for n in names}}, profile)))
            made = [{policy.decide(setup.Call("s", "tool", n)).allowed
                     for n in column} for column in columns]
            made.append({policy.decide(setup.Call(
                "s", "tool", "read_file", {"path": "/w/.env"})).allowed})
            self.assertEqual(row, ["yes" if m == {True} else "blocked"
                                   if m == {False} else str(m)
                                   for m in made], profile)


if __name__ == "__main__":
    unittest.main()
