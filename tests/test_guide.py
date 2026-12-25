"""The guide to AgentGate, held to what the program does."""

from __future__ import annotations

import importlib.util
import os
import re
import unittest
from pathlib import Path

from atlas.systems import agentgate as ag
from atlas.systems import agentgate_setup as setup

ROOT = Path(__file__).resolve().parent.parent
GUIDE = ROOT / "docs" / "agentgate.md"


def draw():
    spec = importlib.util.spec_from_file_location(
        "draw_guide", ROOT / "scripts" / "draw_guide.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestTheGuide(unittest.TestCase):
    def setUp(self) -> None:
        self.text = GUIDE.read_text(encoding="utf-8")

    @unittest.skipIf(os.name == "nt", "the pictures are of another system")
    def test_the_pictures_are_what_it_prints(self):
        for name, text in draw().drawn().items():
            with self.subTest(name):
                self.assertEqual(
                    (GUIDE.parent / "agentgate" / name).read_text(
                        encoding="utf-8"), text,
                    "run: python scripts/draw_guide.py")

    def test_every_picture_and_link_is_there(self):
        links = re.findall(r"\]\((?!https?:)([^)#]+)\)", self.text)
        self.assertEqual(len(links), 6)
        for link in links:
            self.assertTrue((GUIDE.parent / link).is_file(), link)
        used = {Path(link).name for link in links}
        self.assertEqual({p.name for p in (
            GUIDE.parent / "agentgate").iterdir()} - used, set())
        for alt in re.findall(r"!\[([^\]]*)\]", self.text):
            self.assertGreater(len(alt), 15, "say what the picture shows")

    def test_every_command_is_one_that_it_takes(self):
        found = re.findall(r"`(agentgate(?: [^`]+)?)`", self.text)
        found += re.findall(r"(?m)^(agentgate.*)$", self.text)
        self.assertGreater(len(found), 15)
        for command in found:
            words = command.split()[1:]
            with self.subTest(command):
                if words:
                    ag._parser().parse_args(words)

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
                            self.text).group(1).split(" | ")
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
