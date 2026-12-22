"""The MCP server and client in the library, on their own terms.

The reference shapes here were read off the wire from FastMCP 1.30.0 with the
same functions registered. Where an MCP SDK is installed, the last class runs
the two against each other.
"""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import textwrap
import unittest
import unittest.mock
from pathlib import Path
from typing import Any, Literal, Optional

from atlas.mcp import (PROTOCOLS, BadArguments, McpClient, McpError,
                       McpServer, NotAdvertised, input_schema, problems)

from . import helpers

ROOT = Path(__file__).resolve().parent.parent
SERVER = '''
import sys
sys.path.insert(0, {root!r})
from atlas.mcp import McpServer
server = McpServer("demo")

@server.tool()
def shout(text: str, times: int = 1) -> str:
    """Say it louder."""
    print("a stray line", flush=True)
    if text == "boom":
        raise ValueError("no good")
    return text.upper() * times

@server.tool()
def environment() -> dict:
    """The names of the variables this process has."""
    import os
    return {{"names": sorted(os.environ)}}

def hidden(path: str) -> str:
    return "reached"

server.run()
'''


def shaped(text: str, audience: str, tone: str = "plain", limit: int = 3,
           loud: bool = False, share: float = 0.5,
           tags: list[str] = [],  # noqa: B006 - it is the schema under test
           level: Literal["low", "high"] = "low",
           note: Optional[str] = None,
           extra: dict[str, int] = {}) -> str:  # noqa: B006
    """Rewrite text."""
    return text


class TestSchemas(unittest.TestCase):
    def test_a_signature_becomes_the_schema_fastmcp_writes(self):
        self.assertEqual(input_schema(shaped, "rewrite"), {
            "properties": {
                "text": {"title": "Text", "type": "string"},
                "audience": {"title": "Audience", "type": "string"},
                "tone": {"default": "plain", "title": "Tone",
                         "type": "string"},
                "limit": {"default": 3, "title": "Limit", "type": "integer"},
                "loud": {"default": False, "title": "Loud",
                         "type": "boolean"},
                "share": {"default": 0.5, "title": "Share", "type": "number"},
                "tags": {"default": [], "items": {"type": "string"},
                         "title": "Tags", "type": "array"},
                "level": {"default": "low", "enum": ["low", "high"],
                          "title": "Level", "type": "string"},
                "note": {"anyOf": [{"type": "string"}, {"type": "null"}],
                         "default": None, "title": "Note"},
                "extra": {"additionalProperties": {"type": "integer"},
                          "default": {}, "title": "Extra", "type": "object"}},
            "required": ["text", "audience"], "title": "rewriteArguments",
            "type": "object"})

    def test_what_a_schema_cannot_state_is_refused(self):
        def untyped(path):  # type: ignore[no-untyped-def]
            return path

        def spread(*paths: str) -> str:
            return ""

        def named(**options: str) -> str:
            return ""

        def odd(where: Path) -> str:
            return ""

        server = McpServer("x")
        for fn in (untyped, spread, named, odd):
            with self.subTest(fn.__name__), self.assertRaises(TypeError):
                server.tool()(fn)
        self.assertEqual(server.tools, {})

    def test_a_name_is_registered_once(self):
        server = McpServer("x")
        server.tool()(shaped)
        with self.assertRaisesRegex(ValueError, "is registered"):
            server.tool()(shaped)

    def test_arguments_are_held_to_the_schema(self):
        schema = input_schema(shaped, "rewrite")
        good = {"text": "a", "audience": "b"}
        self.assertEqual(problems(schema, good), [])
        self.assertEqual(problems(schema, {
            **good, "limit": 2, "share": 1, "tags": ["x"], "note": None,
            "extra": {"k": 1}}), [])
        for change, words in (
                ({"text": 5}, "text is not a string"),
                ({"limit": "3"}, "limit is not an integer"),
                ({"limit": True}, "limit is not an integer"),
                ({"limit": 1.5}, "limit is not an integer"),
                ({"share": True}, "share is not a number"),
                ({"loud": 1}, "loud is not a boolean"),
                ({"tags": "x"}, "tags is not an array"),
                ({"tags": ["x", 1]}, "tags[1] is not a string"),
                ({"level": "mid"}, "level is not one of low, high"),
                ({"note": 4}, "note matches none of its types"),
                ({"extra": {"k": "v"}}, "extra.k is not an integer"),
                ({"other": 1}, "other is not an argument")):
            with self.subTest(change):
                self.assertEqual(problems(schema, {**good, **change}),
                                 [words])
        self.assertEqual(problems(schema, {"text": "a"}),
                         ["audience is missing"])
        self.assertEqual(problems(schema, [1]),
                         ["the arguments is not an object"])


class TestTheServer(unittest.TestCase):
    def setUp(self) -> None:
        self.server = McpServer("demo", version="1")
        self.ran: list[str] = []

        @self.server.tool()
        def shout(text: str) -> str:
            """Say it louder."""
            self.ran.append(text)
            if text == "boom":
                raise ValueError("no good")
            return text.upper()

        @self.server.tool()
        def table() -> dict:
            return {"a": 1}

        @self.server.tool()
        def count(n: int) -> list[int]:
            return list(range(n))

    def ask(self, method: str, **params: Any) -> dict[str, Any]:
        reply = self.server.handle({"jsonrpc": "2.0", "id": 1,
                                    "method": method, "params": params})
        assert reply is not None
        return reply

    def ready(self) -> None:
        self.ask("initialize", protocolVersion=PROTOCOLS[0])
        self.assertIsNone(self.server.handle(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_it_answers_with_a_version_it_knows(self):
        for asked, answered in ((PROTOCOLS[-1], PROTOCOLS[-1]),
                                ("1999-01-01", PROTOCOLS[0]),
                                (None, PROTOCOLS[0])):
            with self.subTest(asked):
                self.assertEqual(self.ask(
                    "initialize", protocolVersion=asked)["result"][
                        "protocolVersion"], answered)

    def test_nothing_is_listed_or_called_before_the_handshake(self):
        for method in ("tools/list", "tools/call"):
            self.assertIn("error", self.ask(method, name="shout",
                                            arguments={"text": "a"}))
        self.assertEqual(self.ran, [])
        self.ready()
        self.assertEqual([t["name"] for t in self.ask(
            "tools/list")["result"]["tools"]], ["shout", "table", "count"])

    def test_results_have_the_shapes_fastmcp_gives(self):
        self.ready()
        for name, arguments, expected in (
                ("shout", {"text": "hi"}, {
                    "content": [{"type": "text", "text": "HI"}],
                    "structuredContent": {"result": "HI"},
                    "isError": False}),
                ("table", {}, {
                    "content": [{"type": "text", "text": '{\n  "a": 1\n}'}],
                    "isError": False}),
                ("count", {"n": 2}, {
                    "content": [{"type": "text", "text": "0"},
                                {"type": "text", "text": "1"}],
                    "structuredContent": {"result": [0, 1]},
                    "isError": False}),
                ("shout", {"text": "boom"}, {
                    "content": [{"type": "text", "text":
                                 "Error executing tool shout: no good"}],
                    "isError": True}),
                ("nope", {}, {
                    "content": [{"type": "text",
                                 "text": "Unknown tool: nope"}],
                    "isError": True})):
            with self.subTest(name, arguments=arguments):
                self.assertEqual(self.ask("tools/call", name=name,
                                          arguments=arguments)["result"],
                                 expected)

    def test_a_tool_is_not_run_on_arguments_that_break_its_schema(self):
        self.ready()
        for arguments in ({}, {"text": 1}, {"text": "a", "b": 1}, "text"):
            with self.subTest(arguments):
                self.assertTrue(self.ask("tools/call", name="shout",
                                         arguments=arguments)["result"][
                                             "isError"])
        self.assertEqual(self.ran, [])

    def test_bad_messages_get_the_protocols_errors(self):
        out = io.BytesIO()
        self.server.serve(io.BytesIO(
            b'{bad\n\n[]\n{"jsonrpc":"2.0","id":3,"method":"x/y"}\n'
            b'{"jsonrpc":"2.0","id":4,"method":"ping"}\n'), out)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([r.get("error", {}).get("code") for r in replies],
                         [-32700, -32600, -32601, None])
        self.assertEqual(replies[-1], {"jsonrpc": "2.0", "id": 4,
                                       "result": {}})


class TestTheClient(unittest.TestCase):
    def start(self, source: str = SERVER, **options: Any) -> McpClient:
        with helpers.temp_workspace() as folder:
            path = Path(folder) / "server.py"
            path.write_text(source.format(root=str(ROOT)), encoding="utf-8")
            client = McpClient([sys.executable, str(path)], **options)
        self.addCleanup(client.close)
        return client

    def sent(self, client: McpClient) -> list[str]:
        return [m["params"]["name"] for m in client.sent
                if m["method"] == "tools/call"]

    def test_it_discovers_and_calls_the_tools(self):
        client = self.start()
        self.assertEqual(client.protocol, PROTOCOLS[0])
        self.assertEqual(list(client.tools), ["shout", "environment"])
        result = client.call("shout", {"text": "hi", "times": 2})
        self.assertEqual((result.text, result.structured, result.is_error),
                         ("HIHI", {"result": "HIHI"}, False))
        self.assertTrue(client.call("shout", {"text": "boom"}).is_error)
        client.close()
        self.assertEqual(client.process.returncode, 0)

    def test_a_call_that_was_not_advertised_is_never_sent(self):
        client = self.start()
        with self.assertRaises(NotAdvertised):
            client.call("hidden", {"path": "/"})
        for arguments in ({}, {"text": 1}, {"text": "a", "volume": 9}):
            with self.assertRaises(BadArguments):
                client.call("shout", arguments)
        self.assertEqual(self.sent(client), [])
        self.assertIn("Unknown tool", client.request("tools/call", {
            "name": "hidden", "arguments": {"path": "/"}})["content"][0][
                "text"])

    def test_the_server_gets_only_what_it_is_given(self):
        with unittest.mock.patch.dict("os.environ", {"HOST_SECRET": "x"}):
            client = self.start(env={"GIVEN": "y"})
        names = json.loads(client.call("environment", {}).text)["names"]
        self.assertIn("GIVEN", names)
        self.assertNotIn("HOST_SECRET", names)

    def test_a_server_that_is_no_server_is_reported(self):
        for source, words in (
                ("print('hello', flush=True)\ninput()", "not JSON"),
                ("raise SystemExit(3)", "closed the connection|has gone"),
                ("import time\ntime.sleep(30)", "no answer to initialize"),
                ("import json\nask = json.loads(input())\nprint(json.dumps("
                 "{{'jsonrpc': '2.0', 'id': ask['id'], 'result': "
                 "{{'protocolVersion': '2031-01-01'}}}}), flush=True)\n"
                 "input()", "speaks MCP 2031-01-01")):
            with self.subTest(words), self.assertRaisesRegex(McpError, words):
                self.start(source, timeout=2.0 if "sleep" in source else 30)


def sdk() -> bool:
    return importlib.util.find_spec("mcp") is not None


@unittest.skipUnless(sdk(), "no MCP SDK is installed")
class TestTheRealSdk(unittest.TestCase):
    """The official client on our server, and ours on the official one."""

    def test_the_sdks_client_uses_our_server(self):
        with helpers.temp_workspace() as folder:
            path = Path(folder) / "server.py"
            path.write_text(SERVER.format(root=str(ROOT)), encoding="utf-8")
            program = textwrap.dedent(f'''
                import asyncio
                from mcp import ClientSession, StdioServerParameters
                from mcp.client.stdio import stdio_client
                async def go():
                    where = StdioServerParameters(
                        command={sys.executable!r}, args=[{str(path)!r}])
                    async with stdio_client(where) as (read, write):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            tools = await session.list_tools()
                            said = await session.call_tool(
                                "shout", {{"text": "hi"}})
                            print([t.name for t in tools.tools],
                                  said.content[0].text)
                asyncio.run(go())
            ''')
            done = subprocess.run([sys.executable, "-c", program], text=True,
                                  capture_output=True, timeout=60)
        self.assertIn("['shout', 'environment'] HI", done.stdout, done.stderr)

    def test_our_client_uses_the_sdks_server(self):
        source = textwrap.dedent('''
            try:
                from mcp.server.fastmcp import FastMCP as Server
            except ImportError:
                from mcp.server.mcpserver import MCPServer as Server
            server = Server("theirs")
            @server.tool()
            def shout(text: str) -> str:
                return text.upper()
            server.run()
        ''')
        with helpers.temp_workspace() as folder:
            path = Path(folder) / "server.py"
            path.write_text(source, encoding="utf-8")
            with McpClient([sys.executable, str(path)], timeout=60) as client:
                self.assertEqual(client.call("shout", {"text": "hi"}).text,
                                 "HI")


if __name__ == "__main__":
    unittest.main()
