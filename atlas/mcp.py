"""The Model Context Protocol over stdio: a tool server and a client.

An MCP server advertises tools, each with a JSON schema for its arguments,
and a client discovers and calls them. Six catalogued designs ask for one.
``McpServer`` registers plain typed functions, as FastMCP does, and writes the
same schemas and the same result shapes. ``McpClient`` starts a server as a
child process and speaks JSON-RPC to it, one message to a line:

    server = McpServer("weather")

    @server.tool()
    def forecast(city: str, days: int = 3) -> str:
        '''The forecast for a city.'''
        ...

    server.run()

    with McpClient([sys.executable, "weather.py"]) as client:
        client.tools                       # what was advertised, by name
        client.call("forecast", {"city": "Lahore"})

What is advertised is all there is. A function is registered only if every
parameter has a type a schema can state. The server runs only registered
tools, on arguments that match their schema. The client sends only calls to
tools it was told of, with arguments that match, and raises ``NotAdvertised``
or ``BadArguments`` without sending anything otherwise. That is stricter than
FastMCP in one way: an argument the schema does not name is refused here and
dropped in silence there.

A stray ``print`` in a tool would corrupt the stream, so ``run`` sends
standard output to standard error while tools are running.

This speaks the versions of MCP that open with an ``initialize`` handshake,
up to 2025-11-25. The later versions without one are not implemented. Nor are
resources, prompts, sampling, notifications from the server, or transport
over HTTP.
"""

from __future__ import annotations

import contextlib
import inspect
import json
import os
import queue
import subprocess
import sys
import threading
import types
import typing
from dataclasses import dataclass
from typing import Any, Callable, IO, Mapping, Sequence

from ._version import __version__

#: Newest first. A server answers with the client's version if it knows it.
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
PARSE_ERROR, INVALID_REQUEST = -32700, -32600
METHOD_NOT_FOUND, INVALID_PARAMS = -32601, -32602


class McpError(Exception):
    """The other side answered with an error, or did not answer."""


class NotAdvertised(McpError):
    """A call to a tool the server never listed. Nothing was sent."""


class BadArguments(McpError):
    """Arguments that do not match the tool's schema. Nothing was sent."""


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

_SCALARS = {str: "string", int: "integer", float: "number", bool: "boolean",
            type(None): "null"}


def type_schema(hint: Any) -> dict[str, Any]:
    """The JSON schema of a Python type, or TypeError if it has none here."""
    if hint in _SCALARS:
        return {"type": _SCALARS[hint]}
    if hint is dict:
        return {"additionalProperties": True, "type": "object"}
    if hint is list:
        return {"items": {}, "type": "array"}
    origin, args = typing.get_origin(hint), typing.get_args(hint)
    if origin is list:
        return {"items": type_schema(args[0]), "type": "array"}
    if origin is dict and args[0] is str:
        return {"additionalProperties": (True if args[1] is Any
                                         else type_schema(args[1])),
                "type": "object"}
    if origin is typing.Literal and all(isinstance(a, str) for a in args):
        return ({"const": args[0], "type": "string"} if len(args) == 1
                else {"enum": list(args), "type": "string"})
    if origin in (typing.Union, types.UnionType):
        return {"anyOf": [type_schema(arg) for arg in args]}
    raise TypeError(f"no schema for {hint!r}")


def _title(name: str) -> str:
    return name.replace("_", " ").title()


def input_schema(fn: Callable[..., Any], name: str) -> dict[str, Any]:
    """The schema of a function's parameters, from their types alone."""
    hints = typing.get_type_hints(fn)
    properties: dict[str, Any] = {}
    required = []
    for key, parameter in inspect.signature(fn).parameters.items():
        if parameter.kind not in (parameter.POSITIONAL_OR_KEYWORD,
                                  parameter.KEYWORD_ONLY):
            raise TypeError(f"{name}: {key} cannot be named in a schema")
        if key not in hints:
            raise TypeError(f"{name}: parameter {key!r} has no type, so its "
                            f"schema would say nothing")
        schema: dict[str, Any] = {}
        if parameter.default is not parameter.empty:
            schema["default"] = parameter.default
        else:
            required.append(key)
        properties[key] = {**schema, **type_schema(hints[key]),
                           "title": _title(key)}
    schema = {"properties": properties, "title": f"{name}Arguments",
              "type": "object"}
    if required:
        schema["required"] = required
    return schema


def output_schema(fn: Callable[..., Any], name: str) -> dict[str, Any] | None:
    """The schema of a plain result, wrapped as FastMCP wraps it."""
    hint = typing.get_type_hints(fn).get("return")
    if hint is None or hint is dict or hint is list or hint is Any:
        return None
    try:
        inner = type_schema(hint)
    except TypeError:
        return None
    if inner.get("type") == "object":
        return {**inner, "title": f"{name}DictOutput"}
    return {"properties": {"result": {**inner, "title": "Result"}},
            "required": ["result"], "title": f"{name}Output",
            "type": "object"}


def problems(schema: Mapping[str, Any], value: Any,
             where: str = "") -> list[str]:
    """How ``value`` breaks ``schema``, for the schemas written above."""
    label = where or "the arguments"
    if "anyOf" in schema:
        if any(not problems(option, value, where)
               for option in schema["anyOf"]):
            return []
        return [f"{label} matches none of its types"]
    kind = schema.get("type")
    matches = {
        "string": isinstance(value, str),
        "integer": isinstance(value, int) and not isinstance(value, bool),
        "number": isinstance(value, (int, float))
        and not isinstance(value, bool),
        "boolean": isinstance(value, bool), "null": value is None,
        "array": isinstance(value, list), "object": isinstance(value, dict),
    }
    if kind in matches and not matches[kind]:
        return [f"{label} is not {'an' if kind[0] in 'aeio' else 'a'} {kind}"]
    if "enum" in schema and value not in schema["enum"]:
        return [f"{label} is not one of {', '.join(schema['enum'])}"]
    if "const" in schema and value != schema["const"]:
        return [f"{label} is not {schema['const']}"]
    found = []
    if kind == "array":
        for n, item in enumerate(value):
            found += problems(schema.get("items", {}), item, f"{label}[{n}]")
    if kind == "object":
        known = schema.get("properties", {})
        prefix = f"{where}." if where else ""
        for key in schema.get("required", []):
            if key not in value:
                found.append(f"{prefix}{key} is missing")
        extra = schema.get("additionalProperties", False)
        for key, item in value.items():
            if key in known:
                found += problems(known[key], item, prefix + key)
            elif extra is False:
                found.append(f"{prefix}{key} is not an argument")
            elif isinstance(extra, Mapping):
                found += problems(extra, item, prefix + key)
    return found


# ---------------------------------------------------------------------------
# The server
# ---------------------------------------------------------------------------

@dataclass
class Tool:
    name: str
    description: str
    fn: Callable[..., Any]
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None

    def advertised(self) -> dict[str, Any]:
        entry = {"name": self.name, "description": self.description,
                 "inputSchema": self.input_schema}
        if self.output_schema is not None:
            entry["outputSchema"] = self.output_schema
        return entry


class McpServer:
    """Advertises registered functions as tools, and runs only those."""

    def __init__(self, name: str, version: str = __version__,
                 instructions: str | None = None):
        self.name = name
        self.version = version
        self.instructions = instructions
        self.tools: dict[str, Tool] = {}
        self.ready = False
        self.client = ""        # what the app at the other end calls itself

    def tool(self, name: str | None = None, description: str | None = None,
             ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Register a typed function. One with an untyped parameter is
        refused here, before anybody can call it."""
        def register(fn: Callable[..., Any]) -> Callable[..., Any]:
            called = name or fn.__name__
            if called in self.tools:
                raise ValueError(f"a tool named {called!r} is registered")
            self.tools[called] = Tool(
                called, description or inspect.getdoc(fn) or "", fn,
                input_schema(fn, called), output_schema(fn, called))
            return fn
        return register

    def handle(self, message: Any) -> dict[str, Any] | None:
        """The reply to one message, or None for a notification."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" \
                or not isinstance(message.get("method"), str):
            return self._error(None, INVALID_REQUEST, "Invalid Request")
        method, ident = message["method"], message.get("id")
        params = message.get("params") or {}
        if ident is None:
            if method == "notifications/initialized":
                self.ready = True
            return None
        if method == "initialize":
            wanted = params.get("protocolVersion")
            about = params.get("clientInfo")
            if isinstance(about, dict):
                self.client = str(about.get("name") or "")[:80]
            result: dict[str, Any] = {
                "protocolVersion": (wanted if wanted in PROTOCOLS
                                    else PROTOCOLS[0]),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": self.name, "version": self.version}}
            if self.instructions:
                result["instructions"] = self.instructions
        elif method == "ping":
            result = {}
        elif method not in ("tools/list", "tools/call"):
            return self._error(ident, METHOD_NOT_FOUND, "Method not found")
        elif not self.ready:
            return self._error(ident, INVALID_PARAMS,
                               "the client has not initialized")
        elif method == "tools/list":
            result = {"tools": [t.advertised() for t in self.tools.values()]}
        else:
            result = self.call(params.get("name"),
                               params.get("arguments") or {})
        return {"jsonrpc": "2.0", "id": ident, "result": result}

    @staticmethod
    def _error(ident: Any, code: int, text: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": ident,
                "error": {"code": code, "message": text}}

    def call(self, name: Any, arguments: Any) -> dict[str, Any]:
        """Run a registered tool on arguments that match its schema."""
        def failed(text: str) -> dict[str, Any]:
            return {"content": [{"type": "text", "text": text}],
                    "isError": True}

        tool = self.tools.get(name) if isinstance(name, str) else None
        if tool is None:
            return failed(f"Unknown tool: {name}")
        wrong = problems(tool.input_schema, arguments)
        if wrong:
            return failed(f"Error executing tool {name}: {'; '.join(wrong)}")
        try:
            value = tool.fn(**arguments)
        except Exception as exc:           # noqa: BLE001 - reported, not lost
            return failed(f"Error executing tool {name}: {exc}")
        reply: dict[str, Any] = {"content": [
            {"type": "text", "text": (item if isinstance(item, str)
                                      else json.dumps(item, indent=2))}
            for item in (value if isinstance(value, list) else [value])]}
        if tool.output_schema is not None:
            reply["structuredContent"] = (
                {"result": value} if "result" in tool.output_schema.get(
                    "properties", {}) else value)
        reply["isError"] = False
        return reply

    def serve(self, source: IO[bytes], sink: IO[bytes]) -> None:
        """Answer each line of ``source`` on ``sink`` until it closes."""
        for line in source:
            if not line.strip():
                continue
            try:
                reply = self.handle(json.loads(line))
            except ValueError:
                reply = self._error(None, PARSE_ERROR, "Parse error")
            if reply is not None:
                sink.write(json.dumps(reply).encode() + b"\n")
                sink.flush()

    def run(self) -> None:
        """Serve this process's own standard input and output."""
        sink = sys.stdout.buffer
        with contextlib.redirect_stdout(sys.stderr):
            self.serve(sys.stdin.buffer, sink)


# ---------------------------------------------------------------------------
# The client
# ---------------------------------------------------------------------------

#: What a server's process is given besides ``env``: enough to start Python.
INHERITED = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "TEMP", "TMP",
             "SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC", "USERPROFILE",
             "APPDATA", "LOCALAPPDATA")


@dataclass
class ToolResult:
    text: str
    structured: Any = None
    is_error: bool = False


class McpClient:
    """Starts an MCP server and calls the tools it advertises.

    The server inherits only the variables in ``INHERITED``. Anything else it
    needs, a key included, is given in ``env`` and by name.
    """

    def __init__(self, command: Sequence[str],
                 env: Mapping[str, str] | None = None,
                 cwd: str | os.PathLike[str] | None = None,
                 timeout: float = 30.0, errors: Any = subprocess.DEVNULL,
                 name: str = "atlas"):
        given = {k: os.environ[k] for k in INHERITED if k in os.environ}
        given.update(env or {})
        self.timeout = timeout
        self.tools: dict[str, dict[str, Any]] = {}
        self.sent: list[dict[str, Any]] = []
        self._id = 0
        self._lines: queue.Queue[bytes] = queue.Queue()
        self.process = subprocess.Popen(
            list(command), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=errors, env=given, cwd=cwd)
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        try:
            hello = self.request("initialize", {
                "protocolVersion": PROTOCOLS[0], "capabilities": {},
                "clientInfo": {"name": name, "version": __version__}})
            self.protocol = hello.get("protocolVersion")
            if self.protocol not in PROTOCOLS:
                raise McpError(f"the server speaks MCP {self.protocol}, "
                               f"which this client does not")
            self.server = hello.get("serverInfo", {})
            self._send({"jsonrpc": "2.0",
                        "method": "notifications/initialized"})
            self.refresh()
        except BaseException:
            self.close()
            raise

    def _read(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self._lines.put(line)
        self._lines.put(b"")

    def _send(self, message: dict[str, Any]) -> None:
        assert self.process.stdin is not None
        self.sent.append(message)
        try:
            self.process.stdin.write(json.dumps(message).encode() + b"\n")
            self.process.stdin.flush()
        except OSError as exc:
            raise McpError("the server has gone") from exc

    def request(self, method: str, params: Mapping[str, Any] | None = None,
                ) -> dict[str, Any]:
        """Send a request and wait for the reply that carries its id."""
        self._id += 1
        ident = self._id
        self._send({"jsonrpc": "2.0", "id": ident, "method": method,
                    "params": dict(params or {})})
        while True:
            try:
                line = self._lines.get(timeout=self.timeout)
            except queue.Empty:
                raise McpError(f"no answer to {method} in "
                               f"{self.timeout:g} s") from None
            if not line:
                self._lines.put(b"")
                raise McpError("the server closed the connection")
            try:
                reply = json.loads(line)
            except ValueError:
                raise McpError(f"the server wrote something that is not "
                               f"JSON: {line[:80]!r}") from None
            if reply.get("id") != ident:
                continue                   # a notification, or a late reply
            if "error" in reply:
                raise McpError(reply["error"].get("message", "error"))
            return reply["result"]

    def refresh(self) -> None:
        """Ask again which tools there are."""
        found: dict[str, dict[str, Any]] = {}
        cursor: str | None = None
        while True:
            page = self.request("tools/list",
                                {"cursor": cursor} if cursor else {})
            found.update((tool["name"], tool) for tool in page["tools"])
            cursor = page.get("nextCursor")
            if not cursor:
                self.tools = found
                return

    def call(self, name: str, arguments: Mapping[str, Any]) -> ToolResult:
        """Call an advertised tool with arguments that match its schema."""
        tool = self.tools.get(name)
        if tool is None:
            raise NotAdvertised(f"{name!r} is not a tool this server "
                                f"advertises")
        wrong = problems(tool["inputSchema"], dict(arguments))
        if wrong:
            raise BadArguments(f"{name}: {'; '.join(wrong)}")
        reply = self.request("tools/call", {"name": name,
                                            "arguments": dict(arguments)})
        text = "\n".join(part["text"] for part in reply.get("content", [])
                         if part.get("type") == "text")
        return ToolResult(text, reply.get("structuredContent"),
                          bool(reply.get("isError")))

    def close(self) -> None:
        """Close the server's input, and stop it if it does not leave."""
        assert self.process.stdin is not None
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=20)
        self._reader.join(timeout=5)
        assert self.process.stdout is not None
        self.process.stdout.close()

    def __enter__(self) -> McpClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
