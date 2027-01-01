"""What the helpers of an app can do together, and how somebody's settings are
read. Nothing here starts a helper."""

from __future__ import annotations

import itertools
import json
import random
import sys
import unittest
from pathlib import Path

from atlas.errors import AtlasError
from atlas.systems import agentgate_known as kn
from atlas.systems.agentgate_scan import Server

FILES = "npx -y @modelcontextprotocol/server-filesystem@1.0.0 /srv/x"
FETCH = "uvx mcp-server-fetch==2026.1.1"
NOTES = "npx -y mcp-obsidian@1.0.0 /srv/notes"
CLOCK = "uvx mcp-server-time==2026.1.1"


def server(line: str, name: str = "x", **more) -> Server:
    return Server(name, kn.HERE, tuple(line.split()), **more)


def looked(code: bool = False, **lines: str) -> dict:
    return kn.look([server(line, name) for name, line in lines.items()], code)


class TestTheTable(unittest.TestCase):
    def test_every_claim_has_words_and_a_tool(self):
        for one in kn.KNOWN:
            with self.subTest(one.names):
                self.assertTrue(one.names and one.what)
                self.assertLessEqual(set(one.can), set(kn.ABILITIES))
                for words, tools in one.can.values():
                    self.assertTrue(words)
                    self.assertTrue(tools)
                for gone in one.less.values():
                    self.assertLessEqual(set(gone), set(one.can))
        names = [n for k in kn.KNOWN for n in k.names]
        self.assertEqual(len(names), len(set(names)))

    def test_what_others_wrote_is_one_thing(self):
        """The headline says ``One web page``."""
        for one in kn.KNOWN:
            if kn.OTHERS in one.can:
                self.assertRegex(one.can[kn.OTHERS][0], r"^(an? |something )")


    def test_the_guide_counts_them(self):
        text = (Path(__file__).resolve().parent.parent / "docs"
                / "agentgate.md").read_text(encoding="utf-8")
        self.assertIn(f"{len(kn.KNOWN)} common servers", text)


class TestWhichHelperItIs(unittest.TestCase):
    def test_the_ways_to_start_one(self):
        files = "npm:@modelcontextprotocol/server-filesystem"
        for line, name in (
                (FILES, files),
                ("npx.cmd @modelcontextprotocol/server-filesystem C:\\", files),
                ("C:\\n\\npx.cmd -y @modelcontextprotocol/server-filesystem",
                 files),
                ("cmd /c npx -y @modelcontextprotocol/server-filesystem ~",
                 files),
                ("env A=b npx -y @modelcontextprotocol/server-filesystem",
                 files),
                ("npx --registry https://r.example -y "
                 "@modelcontextprotocol/server-filesystem", files),
                ("npx -y --package=@playwright/mcp@latest playwright-mcp",
                 "npm:@playwright/mcp"),
                ("npx -p @playwright/mcp playwright-mcp",
                 "npm:@playwright/mcp"),
                ("npm exec -y @playwright/mcp", "npm:@playwright/mcp"),
                ("pnpm dlx @playwright/mcp@0.0.1", "npm:@playwright/mcp"),
                ("bunx firecrawl-mcp", "npm:firecrawl-mcp"),
                ("node /a/node_modules/@playwright/mcp/cli.js",
                 "npm:@playwright/mcp"),
                ("node C:\\a\\node_modules\\firecrawl-mcp\\x.js",
                 "npm:firecrawl-mcp"),
                (FETCH, "pypi:mcp-server-fetch"),
                ("uvx mcp_server_fetch", "pypi:mcp-server-fetch"),
                ("uvx mcp-server-fetch[all]@latest", "pypi:mcp-server-fetch"),
                ("uvx --from serena-agent serena", "pypi:serena-agent"),
                ("uv tool run mcp-server-git", "pypi:mcp-server-git"),
                ("pipx run mcp-server-git", "pypi:mcp-server-git"),
                ("uv --directory /a run mcp-server-git", ""),
                ("uv run --with mcp mcp-server-git", "pypi:mcp-server-git"),
                ("python3.12 -m mcp_server_git -r .", "pypi:mcp-server-git"),
                ("/home/a/.venv/bin/mcp-server-git", "pypi:mcp-server-git"),
                ("docker run -i --rm -e TOKEN -v /a:/b "
                 "ghcr.io/github/github-mcp-server:1.2",
                 "ghcr.io/github/github-mcp-server"),
                ("npx -y mcp-remote https://mcp.notion.com/mcp",
                 "mcp.notion.com"),
                ("npx -y some-other-thing@2", "npm:some-other-thing"),
                ("node server.js", ""), ("python", ""), ("npx", ""),
                ("uvx ;rm", ""), ("", "")):
            with self.subTest(line):
                self.assertEqual(kn.package(server(line)), name)
        self.assertEqual(kn.package(Server("x", kn.HERE, url="https://a:b@"
                                           "mcp.notion.com:443/mcp?k=v")),
                         "mcp.notion.com")

    def test_a_flag_takes_away_what_it_says(self):
        for line, gone in (
                ("uvx postgres-mcp --access-mode=restricted", True),
                ("uvx postgres-mcp --access-mode restricted", True),
                ("uvx postgres-mcp --access-mode=unrestricted", False),
                ("uvx postgres-mcp", False),
                ("npx mongodb-mcp-server --readOnly", True),
                ("npx mongodb-mcp-server --readOnly --x", True),
                ("npx mongodb-mcp-server --readOnly=false", False),
                ("npx mongodb-mcp-server --readOnly false", False),
                ("npx mongodb-mcp-server --readOnlyNot", False)):
            with self.subTest(line):
                self.assertEqual(kn.helper(server(line)).has(kn.CHANGES),
                                 not gone)
        for query, gone in (("?read_only=true", True), ("", False),
                            ("?read_only=false", False)):
            self.assertEqual(kn.helper(Server("x", kn.HERE, url=(
                "https://mcp.supabase.com/mcp" + query))).has(kn.OUT),
                not gone)


class TestTogether(unittest.TestCase):
    def test_two_are_fine_and_three_are_not(self):
        for code, lines, kind, words in (
                (False, {"files": FILES}, "fine", "Nothing"),
                (False, {"web": FETCH}, "fine", "Nothing"),
                (False, {"files": FILES, "notes": NOTES}, "fine", "Nothing"),
                (False, {"files": FILES, "web": FETCH}, "leak",
                 "One web page could make it give away your files."),
                (True, {"files": FILES}, "fine", "Nothing"),
                (True, {"web": FETCH}, "leak",
                 "One web page could make it give away your project."),
                (True, {}, "fine", "Nothing"),
                (False, {"s": "npx -y mcp-server-commands@1.0.0",
                         "f": "npx -y @brave/brave-search-mcp-server@1.0.0"},
                 "leak", "One web page could make it give away your files."),
                (False, {"o": "npx -y unheard-of@1.0.0"}, "unknown", "Not"),
                (False, {"files": FILES, "o": "bash -c x"}, "look",
                 "Change")):
            with self.subTest(lines):
                found = looked(code, **lines)
                self.assertEqual(found["verdict"], kind)
                self.assertTrue(found["headline"].startswith(words),
                                found["headline"])
                self.assertEqual(len(found["steps"]), 3 * (kind == "leak"))

    def test_the_way_is_told_by_their_names(self):
        steps = looked(files=FILES, web=FETCH)["steps"]
        self.assertIn("web (its tool fetch) reads a web page", steps[0])
        self.assertIn("files (its tool read_text_file) read your files",
                      steps[1])
        self.assertIn("web (its tool fetch) gives away what was read, by",
                      steps[2])
        one = looked(gh="docker run ghcr.io/github/github-mcp-server")
        self.assertNotIn("its tool", " ".join(one["steps"]))
        self.assertIn("gh can do all three by itself", one["advice"][1])

    def test_it_is_right_about_any_set_of_helpers(self):
        """Against the definition, written out again, for made-up helpers."""
        rng = random.Random(40)
        kinds = [set(s) for n in range(6) for s in itertools.combinations(
            kn.ABILITIES, n)]
        for _ in range(3000):
            sets = [rng.choice(kinds) for _ in range(rng.randrange(5))]
            helpers = [kn.Helper(str(n), "", None, {a: ("w", ()) for a in s})
                       for n, s in enumerate(sets)]

            def open_(those) -> bool:
                able = set().union(*those) if those else set()
                return "others" in able and bool(
                    able & {"yours", "runs"}) and bool(able & {"out", "runs"})
            way = kn.together(helpers)
            self.assertEqual(way is not None, open_(sets), sets)
            if way:
                for one, ability in ((way.yours, kn.YOURS),
                                     (way.others, kn.OTHERS),
                                     (way.out, kn.OUT)):
                    self.assertTrue(one.has(ability))
                    self.assertTrue(one.words(ability))
                self.assertEqual(set(way.enough), {
                    str(n) for n in range(len(sets))
                    if not open_(sets[:n] + sets[n + 1:])})

    def test_the_advice_closes_the_way(self):
        found = looked(files=FILES, web=FETCH, clock=CLOCK)
        self.assertIn("Take out files or web when", found["advice"][0])
        for name in ("files", "web"):
            self.assertEqual(looked(**{k: v for k, v in (
                ("files", FILES), ("web", FETCH), ("clock", CLOCK))
                if k != name})["verdict"], "fine")
        # two that read files: taking out one of them changes nothing
        said = looked(files=FILES, notes=NOTES, web=FETCH)["advice"][0]
        self.assertIn("Take out web when", said)
        self.assertIn("Without it,", said)
        # the app cannot be taken out of itself
        self.assertIn("Take out web when", looked(
            True, web=FETCH)["advice"][0])

    def test_a_tool_that_is_shut_does_not_count(self):
        mail = server("npx -y @gongrzhe/server-gmail-autoauth-mcp", "mail")
        self.assertTrue(kn.together([kn.helper(mail)]))
        self.assertIsNone(kn.together([kn.helper(
            mail, lambda name, tool: (name, tool) != ("mail",
                                                      "send_email"))]))
        # one of several ways to read is not all of them
        self.assertTrue(kn.together([kn.helper(
            mail, lambda name, tool: tool != "read_email")]))


class TestWhatSomebodyPastes(unittest.TestCase):
    def names(self, text: str) -> dict[str, str]:
        return {s.name: kn.package(s) for s in kn.pasted(text)}

    def test_every_form_of_settings(self):
        entry = '{"command": "uvx", "args": ["mcp-server-fetch"]}'
        for text in (
                '{"mcpServers": {"a": %s}}', '{"servers": {"a": %s}}',
                '\ufeff{"mcp": {"servers": {"a": %s}}}',
                '{"projects": {"/x": {"mcpServers": {"a": %s}}}}',
                '```json\n{"mcpServers": {"a": %s}}\n```',
                '// mine\n{"mcpServers": {"a": %s,},}',
                '"mcpServers": {"a": %s}', '"a": %s,', '{"a": %s}',
                '  "a": %s  ', '{"name": "a", "command": "uvx", '
                '"args": ["mcp-server-fetch"]}'):
            with self.subTest(text):
                self.assertEqual(self.names(text.replace("%s", entry)),
                                 {"a": "pypi:mcp-server-fetch"})

    def test_every_form_of_a_line(self):
        for text, want in (
                ("claude mcp add a -- uvx mcp-server-fetch",
                 {"a": "pypi:mcp-server-fetch"}),
                ("claude mcp add a uvx mcp-server-fetch --x",
                 {"a": "pypi:mcp-server-fetch"}),
                ("$ claude mcp add -s user -e KEY=v a -- uvx \\\n"
                 "  mcp-server-fetch", {"a": "pypi:mcp-server-fetch"}),
                ("claude mcp add --transport http n https://mcp.notion.com/m "
                 "--header 'X-Key: v'", {"n": "mcp.notion.com"}),
                ("codex mcp add a -- npx -y firecrawl-mcp",
                 {"a": "npm:firecrawl-mcp"}),
                ("npx -y @playwright/mcp@latest\nuvx mcp-server-fetch",
                 {"playwright": "npm:@playwright/mcp",
                  "mcp-server-fetch": "pypi:mcp-server-fetch"}),
                ("https://mcp.linear.app/mcp",
                 {"mcp.linear.app": "mcp.linear.app"}),
                ("firecrawl-mcp", {"firecrawl-mcp": "npm:firecrawl-mcp"}),
                ("mcp-server-git", {"mcp-server-git":
                                    "pypi:mcp-server-git"})):
            with self.subTest(text):
                self.assertEqual(self.names(text), want)
        [one] = kn.pasted("claude mcp add a -e K=v=w -- uvx mcp-server-fetch")
        self.assertEqual(one.env, {"K": "v=w"})

    def test_the_settings_of_codex(self):
        text = ('[mcp_servers.a]\ncommand = "uvx"\n'
                'args = ["mcp-server-fetch"]\n[mcp_servers.n]\n'
                'url = "https://mcp.notion.com/mcp"\n')
        if sys.version_info < (3, 11):
            with self.assertRaisesRegex(AtlasError, "3.11"):
                kn.pasted(text)
            return
        self.assertEqual(self.names(text), {"a": "pypi:mcp-server-fetch",
                                            "n": "mcp.notion.com"})
        with self.assertRaisesRegex(AtlasError, "not complete TOML"):
            kn.pasted("[mcp_servers.a]\ncommand = ")

    def test_what_is_no_settings_is_a_sentence(self):
        for text, words in (("", "nothing to read"), ("```\n```", "nothing"),
                            ("hello there", "no helper"), ("{", "complete"),
                            ('{"mcpServers": {"a": {"comm', "not complete"),
                            ("{}", "no helper"), ("[1]", "no helper"),
                            ('{"a": 3}', "no helper"), ("it's", "no helper"),
                            ("npx", "no helper"), ("claude mcp add",
                                                   "no helper"),
                            ('{"a":' * 5000, "not complete")):
            with self.subTest(text[:20]):
                with self.assertRaisesRegex(AtlasError, words):
                    kn.pasted(text)

    def test_anything_at_all_is_read_or_refused(self):
        rng, read = random.Random(41), 0
        good = [*kn.SAMPLE.values(), "claude mcp add -e A=b x -- " + FILES,
                "docker run -i x/y", "https://a.example/b?c=d"]
        for _ in range(1500):
            text = rng.choice(good)
            for _ in range(rng.randrange(1, 6)):
                at = rng.randrange(len(text) + 1)
                text = text[:at] + rng.choice(
                    ['"', "{", "}", "-", " ", "\n", "[", "]", ":", "\\", "é",
                     "", "'", "@", "null"]) + text[at + rng.randrange(4):]
            try:
                json.dumps(kn.look(kn.pasted(text), rng.random() < .5))
                read += 1
            except AtlasError:
                pass
        self.assertGreater(read, 200)

    def test_no_secret_comes_back(self):
        secret = "hunter" + "2" * 12 + "zz"
        for text in (
                '{"mcpServers": {"a": {"command": "npx", "args": ["-y", '
                '"firecrawl-mcp", "--api-key", "%s"], "env": {"API_KEY": '
                '"%s", "X": "%s"}}}}',
                '{"a": {"url": "https://u:%s@mcp.exa.ai/mcp?exaApiKey=%s", '
                '"headers": {"Authorization": "Bearer %s"}}}',
                'npx --token %s firecrawl-mcp %s', 'uvx x --password=%s',
                'docker run -e TOKEN=%s x/y', 'claude mcp add -e K=%s a b',
                'npx -y mcp-remote https://x.example/%s?token=%s'):
            with self.subTest(text):
                found = json.dumps(kn.look(kn.pasted(
                    text.replace("%s", secret))))
                self.assertNotIn(secret, found)
        token = "ghp_" + "a1B2" * 9             # in the place of a name
        self.assertNotIn(token, json.dumps(kn.look([server(
            f"npx -y {token}")])))
        found = kn.look(kn.pasted("https://mcp.exa.ai/mcp?exaApiKey="
                                  + secret))
        self.assertIn("its address has a credential in it",
                      found["findings"][0]["what"])


class TestOnWindows(unittest.TestCase):
    def test_what_npx_needs_is_no_warning(self):
        for line, count in (("cmd /c npx -y a@1.0.0", 0),
                            ("C:\\x\\cmd.exe /C uvx a==1.0.0", 0),
                            ("cmd /c npx -y a", 1), ("cmd /c a&b", 1),
                            ("cmd /k npx -y a@1.0.0", 1)):
            with self.subTest(line):
                self.assertEqual(len(kn.look([server(line)])["findings"]),
                                 count)


class TestTheSamples(unittest.TestCase):
    def test_what_each_shows(self):
        self.assertEqual({k: kn.look(kn.pasted(text), k == "code")["verdict"]
                          for k, text in kn.SAMPLE.items()},
                         {"files": "leak", "code": "leak", "calm": "fine"})

    def test_a_folder_that_holds_everything(self):
        for folder, wide in (
                ("/", 1), ("~", 1), ("~/", 1), ("$HOME", 1), ("${HOME}/", 1),
                ("/Users/sam", 1), ("/home/sam/", 1), ("C:\\", 1), ("D:/", 1),
                ("C:\\Users\\sam", 1), ("c:/users", 1), ("%USERPROFILE%", 1),
                ("~/work", 0), ("/Users/sam/Notes", 0), ("C:\\Users\\a\\b", 0),
                ("/srv", 0), ("C:", 1), (".", 0)):
            with self.subTest(folder):
                found = kn.look([Server("f", kn.HERE, (
                    "npx", "a@1.0.0", folder))])["findings"]
                self.assertEqual(len(found), wide)


if __name__ == "__main__":
    unittest.main()
