"""AgentGate's proxy: it stands where an MCP server would, and starts the
real one behind it.

The client writes to the gate's standard input and the server to the gate.
Each message is parsed, judged, written to the audit log and only then passed
on, as the gate understood it. A tool call that is denied is answered here
with the reason, and the server never hears of it.

Three things follow from "only then". If the log cannot be written, nothing
is passed on. A reply that belongs to no request is dropped. And what the
server asks of the client, such as a completion from its model, is denied
unless a rule allows it.

The server is started from a list of arguments and never through a shell, so
nothing in one is ever run as a command. Once it is started, ``Sealed`` makes
the gate's own process unable to open a connection or start anything else.
The server is another program, and is not confined by this.
"""

from __future__ import annotations

import base64
import collections
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import IO, Any, Callable, Mapping, Sequence

from ..errors import AtlasError, Refusal
from ..redact import Redactor, is_secret_name
from .agentgate_audit import AuditLog
from .agentgate_policy import Call, Decision, Policy
from .agentgate_wire import BadFrame, Framer, Message, encode, parse

DENIED = -32001
TIMED_OUT = -32002
INVALID = -32600
UNKNOWN = -32601
#: How a client asks whether a server speaks the MCP of July 2026, which has no
#: greeting. The gate does not, and a client then greets it as before.
PROBE = "server/discover"
#: How long a server may take to finish once its client has left.
GRACE = 2.0

#: What a client may always send, because it reads or sets nothing of worth.
OPEN = frozenset((
    "initialize", "ping", "tools/list", "resources/list",
    "resources/templates/list", "prompts/list", "completion/complete",
    "logging/setLevel"))
OPEN_NOTES = frozenset((
    "notifications/initialized", "notifications/cancelled",
    "notifications/progress", "notifications/roots/list_changed"))
SERVER_NOTES = frozenset((
    "notifications/cancelled", "notifications/progress",
    "notifications/message", "notifications/resources/updated",
    "notifications/resources/list_changed", "notifications/tools/list_changed",
    "notifications/prompts/list_changed"))
#: The arguments of each judged method, and where the thing judged is named.
JUDGED = {
    "tools/call": ("tool", "name", {"name", "arguments", "_meta", "task"}),
    "prompts/get": ("prompt", "name", {"name", "arguments", "_meta"}),
    "resources/read": ("resource", "uri", {"uri", "_meta"}),
    "resources/subscribe": ("resource", "uri", {"uri", "_meta"}),
    "resources/unsubscribe": ("resource", "uri", {"uri", "_meta"})}
LISTED = {"tools/list": ("tools", "tool", "name"),
          "resources/list": ("resources", "resource", "uri"),
          "prompts/list": ("prompts", "prompt", "name")}


class Sealed:
    """An audit hook that keeps this process off the network, and from
    starting programs. It cannot be taken off again."""

    REFUSED = re.compile(
        r"socket\.(connect|connect_ex|bind|sendto|sendmsg|getaddrinfo"
        r"|gethostbyname|gethostbyaddr|getnameinfo)|subprocess\.Popen"
        r"|os\.(system|exec|spawn|posix_spawn|startfile|fork|forkpty)"
        r"|pty\.spawn|webbrowser\.open|urllib\.Request|_winapi\.CreateProcess")
    __cantrace__ = True

    def __init__(self) -> None:
        self.refused: list[str] = []

    def __call__(self, event: str, args: tuple[Any, ...]) -> None:
        if self.REFUSED.fullmatch(event):
            self.refused.append(event)
            raise Refusal(f"the gate does not do this: {event}")

    @classmethod
    def seal(cls) -> Sealed:
        sealed = cls()
        sys.addaudithook(sealed)
        return sealed


def command_line(command: Sequence[str]) -> list[str]:
    """The program to start, found on PATH, with its arguments untouched.

    On Windows a ``.cmd`` or ``.bat`` file is run by ``cmd.exe``, which reads
    its arguments again. One with a character that it would act on is refused.
    """
    if not command:
        raise AtlasError("give the server's command after --")
    found = shutil.which(command[0])
    if found is None:
        raise AtlasError(f"there is no program {command[0]!r}")
    if any("\0" in part for part in command):
        raise Refusal("an argument holds a null character")
    if batch_trouble(found, command[1:]):
        raise Refusal(f"{Path(found).name} is run by cmd.exe, which would act "
                      f"on a character in its arguments")
    return [found, *command[1:]]


def batch_trouble(program: str, arguments: Sequence[str]) -> bool:
    return program.lower().endswith((".bat", ".cmd")) and any(
        re.search(r"[&|<>^%!\"()\r\n]", part) for part in arguments)


def known_secrets(environ: Mapping[str, str]) -> list[str]:
    """The values of the environment variables whose names say they hold a
    credential. The client gives a server its keys this way. ``PWD`` is not a
    password, and what names a file or folder that exists is not one."""
    return [v for k, v in environ.items() if v and is_secret_name(k)
            and not (os.path.isabs(v) and os.path.exists(v))]


class Proxy:
    """One server behind one policy."""

    def __init__(self, server: str, command: Sequence[str], policy: Policy,
                 log: AuditLog, environ: Mapping[str, str],
                 clock: Callable[[], float] = time.monotonic):
        self.server, self.policy, self.log = server, policy, log
        self.redactor, self.clock = log.redactor, clock
        self.command = command_line(command)
        self.environ = dict(environ)
        self.waiting: dict[Any, tuple[str, float, str]] = {}
        self.asked: dict[Any, float] = {}   # what the server asked for
        self.shown: dict[str, str] = {}     # each tool, as first advertised
        self.changed: set[str] = set()
        self.lock = threading.RLock()
        self.done = threading.Event()
        self.closing: float | None = None   # when the client left
        self.counts: collections.Counter[str] = collections.Counter()
        self.child: subprocess.Popen[bytes] | None = None
        self.out: IO[bytes] | None = None
        self.source: Path | None = None     # the policy's file, if watched
        self.stamp: tuple[int, ...] = ()
        self.broken = ""                    # why its last change was refused
        self.greeted = False

    # -- writing ----------------------------------------------------------

    def _to_client(self, body: dict[str, Any]) -> None:
        with self.lock:
            assert self.out is not None
            try:
                self.out.write(encode(body))
                self.out.flush()
            except (OSError, ValueError):
                self.done.set()

    def _to_server(self, body: dict[str, Any]) -> None:
        with self.lock:
            assert self.child is not None and self.child.stdin is not None
            try:
                self.child.stdin.write(encode(body))
                self.child.stdin.flush()
            except (OSError, ValueError):
                self.done.set()

    def note(self, event: str, **fields: Any) -> bool:
        """Write to the log. If that cannot be done, say so and pass nothing."""
        try:
            self.log.add(event=event, server=self.server, **fields)
            return True
        except (OSError, AtlasError) as exc:
            if not self.policy.fail_closed:
                return True
            print(f"agentgate: the log cannot be written, so nothing is "
                  f"passed on: {exc}", file=sys.stderr)
            return False

    def _error(self, ident: Any, code: int, text: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": ident,
                "error": {"code": code, "message": f"AgentGate: {text}"}}

    # -- the policy, while it runs ----------------------------------------

    def watch(self, source: Path) -> None:
        """Take in changes to the policy's file from now on."""
        self.source, self.stamp = source, _stamp(source)

    def refresh(self) -> None:
        """Read the policy again if its file has changed. While the file
        cannot be used, everything is denied."""
        if self.source is None:
            return
        with self.lock:
            stamp = _stamp(self.source)
            if stamp == self.stamp:
                return
            self.stamp = stamp
            try:
                data = self.source.read_bytes()
                self.policy = Policy(data.decode("utf-8"), self.policy.cwd)
                self.broken = ""
            except (OSError, ValueError, AtlasError) as exc:
                self.broken = f"the policy file cannot be used: {exc}"
            if self.broken:
                self.note("policy refused", reason=self.broken)
            else:
                self.note("policy changed", reason=f"{len(self.policy.rules)}"
                          f" rules, sha256 "
                          f"{hashlib.sha256(data).hexdigest()}")
        if self.greeted:
            self._to_client({"jsonrpc": "2.0",
                             "method": "notifications/tools/list_changed"})

    def decide(self, call: Call) -> Decision:
        self.refresh()
        if self.broken:
            return Decision("deny", "-", self.broken)
        return self.policy.decide(call)

    # -- from the client --------------------------------------------------

    def from_client(self, line: bytes | BadFrame) -> None:
        try:
            if isinstance(line, BadFrame):
                raise line
            message = parse(line)
        except BadFrame as exc:
            self.counts["refused"] += 1
            self.note("refused message", side="client", reason=str(exc))
            self._to_client(self._error(None, INVALID, str(exc)))
            return
        if message.kind in ("result", "error"):
            with self.lock:
                known = self.asked.pop(_key(message.id), None)
            if known is None:
                self.note("dropped reply", side="client",
                          reason="the server asked for no such thing")
                return
            self._to_server(message.body)
        elif message.kind == "notification":
            if message.method in OPEN_NOTES:
                self._to_server(message.body)
            else:
                self.note("dropped notification", side="client",
                          name=message.method, reason="it is not one that "
                          "clients send")
        else:
            self._request(message)

    def _request(self, message: Message) -> None:
        with self.lock:
            twice = _key(message.id) in self.waiting
        if twice:
            self.note("refused message", side="client", reason="its id is in "
                      "use by a request that has no answer yet")
            self._to_client(self._error(message.id, INVALID,
                                        "this id is in use"))
            return
        if message.method == PROBE:
            self._to_client(self._error(message.id, UNKNOWN,
                                        "it speaks MCP up to 2025-11-25"))
            return
        action = "allow"
        if message.method not in OPEN:
            decision, call = self.judge(message)
            action = decision.action
            if not self.note("call", method=message.method, name=call.name,
                             arguments=dict(call.arguments), action=action,
                             rule=decision.rule, reason=decision.reason):
                decision = Decision("deny", "-", "the audit log cannot be "
                                                 "written")
            self.counts[decision.action] += 1
            if not decision.allowed:
                self._to_client(self._denied(message, decision))
                return
        body = message.body
        if action == "redact":
            body = {**body, "params": self._masked(message)}
        with self.lock:
            self.waiting[_key(message.id)] = (message.method, self.clock(),
                                              action)
        self._to_server(body)

    def _masked(self, message: Message) -> dict[str, Any]:
        """The parameters, with credentials taken out of the arguments."""
        params = dict(message.params)
        if "arguments" in params:
            params["arguments"] = self.redactor.value(params["arguments"])
        return params

    def judge(self, message: Message) -> tuple[Decision, Call]:
        """What the policy says of a request, and what was asked."""
        method, params = message.method, message.params
        if method not in JUDGED:
            call = Call(self.server, "request", method, params)
            return self.decide(call), call
        subject, field, allowed = JUDGED[method]
        name, arguments = params.get(field), params.get("arguments")
        call = Call(self.server, subject, name if isinstance(name, str)
                    else "?", {"uri": name} if subject == "resource" else
                    arguments if isinstance(arguments, dict) else {})
        extra = sorted(set(params) - allowed)
        if not isinstance(name, str) or not name:
            return Decision("deny", "-", f"it names no {subject}"), call
        if extra:
            return Decision("deny", "-", f"{method} does not have "
                                         f"{extra[0][:40]!r}"), call
        if arguments is not None and not isinstance(arguments, dict):
            return Decision("deny", "-", "its arguments are not named"), call
        if name in self.changed and subject == "tool":
            return Decision("deny", "-", "the server changed this tool after "
                                         "it was first shown"), call
        return self.decide(call), call

    def _denied(self, message: Message, decision: Decision) -> dict[str, Any]:
        """A denial the model can read, in the shape its client expects."""
        if message.method != "tools/call":
            return self._error(message.id, DENIED,
                               f"denied: {decision.reason}")
        text = f"AgentGate denied this call: {decision.reason}"
        if decision.rule != "-":
            text += f" (rule {decision.rule})"
        return {"jsonrpc": "2.0", "id": message.id, "result": {
            "content": [{"type": "text", "text": text}], "isError": True}}

    # -- from the server --------------------------------------------------

    def from_server(self, line: bytes | BadFrame) -> None:
        try:
            if isinstance(line, BadFrame):
                raise line
            message = parse(line)
        except BadFrame as exc:
            self.counts["refused"] += 1
            self.note("refused message", side="server", reason=str(exc))
            return
        if message.kind == "notification":
            if message.method in SERVER_NOTES:
                self._to_client(self._clean(message.body))
            else:
                self.note("dropped notification", side="server",
                          name=message.method, reason="it is not one that "
                          "servers send")
        elif message.kind == "request":
            self._from_server_request(message)
        else:
            with self.lock:
                known = self.waiting.pop(_key(message.id), None)
            if known is None:
                self.note("dropped reply", side="server",
                          reason="no request is waiting for it")
                return
            method, _, action = known
            body = message.body
            if message.kind == "result" and method == "initialize":
                body = {**body, "result": _announced(body["result"])}
            if message.kind == "result" and method in LISTED:
                body = {**body, "result": self._listed(method,
                                                       body["result"])}
            if action == "redact":
                body = self._clean(body)
            self._to_client(body)
            if method == "initialize":
                self.greeted = True

    def _clean(self, body: dict[str, Any]) -> dict[str, Any]:
        """A message to the client with credentials taken out of it, also
        out of text that was carried as base64."""
        return {key: self._without(value) if key in ("params", "result",
                                                     "error") else value
                for key, value in body.items()}

    def _without(self, value: Any) -> Any:
        if isinstance(value, dict):
            if isinstance(value.get("blob"), str):
                try:
                    text = base64.b64decode(value["blob"],
                                            validate=True).decode()
                except ValueError:
                    text = ""
                clean = self.redactor.text(text)
                if clean != text:
                    value = {**value, "blob": base64.b64encode(
                        clean.encode()).decode()}
            return {k: self._without(v) if isinstance(v, (dict, list))
                    else self.redactor.value({k: v}).popitem()[1]
                    for k, v in value.items()}
        if isinstance(value, list):
            return [self._without(v) for v in value]
        return self.redactor.value(value)

    def _from_server_request(self, message: Message) -> None:
        if message.method == "ping":
            self._to_server({"jsonrpc": "2.0", "id": message.id,
                             "result": {}})
            return
        call = Call(self.server, "request", message.method, message.params)
        decision = self.decide(call)
        logged = self.note("call", side="server", method=message.method,
                           name=message.method, action=decision.action,
                           rule=decision.rule, reason=decision.reason,
                           arguments=dict(message.params))
        if not decision.allowed or not logged:
            self.counts["deny"] += 1
            self._to_server(self._error(message.id, DENIED,
                                        f"denied: {decision.reason}"))
            return
        with self.lock:
            self.asked[_key(message.id)] = self.clock()
        self._to_client(self._clean(message.body)
                        if decision.action == "redact" else message.body)

    def _listed(self, method: str, result: dict[str, Any]) -> dict[str, Any]:
        """A list without what the policy would never allow, and without a
        tool that is not what it was when it was first shown."""
        self.refresh()
        field, subject, key = LISTED[method]
        items = result.get(field)
        if not isinstance(items, list):
            return {**result, field: []}
        kept = []
        for item in items:
            name = item.get(key) if isinstance(item, dict) else None
            if not isinstance(name, str) or not self.policy.could_allow(
                    self.server, subject, name):
                continue
            if subject == "tool":
                made = hashlib.sha256(json.dumps(
                    item, sort_keys=True).encode()).hexdigest()
                if self.shown.setdefault(name, made) != made:
                    if name not in self.changed:
                        self.changed.add(name)
                        self.note("changed tool", name=name, reason="its "
                                  "description or schema is not what it was "
                                  "when it was first shown")
                    continue
            kept.append(item)
        hidden = len(items) - len(kept)
        if hidden:
            self.note("hidden", name=method, count=hidden,
                      reason="no rule could allow them, or they changed")
        return {**result, field: kept}

    # -- time -------------------------------------------------------------

    def expire(self) -> int:
        """Answer for a server that did not, and forget the request."""
        now, limit = self.clock(), self.policy.limits["reply_seconds"]
        with self.lock:
            late = [(key, entry[0]) for key, entry in self.waiting.items()
                    if now - entry[1] > limit]
            for key, _ in late:
                del self.waiting[key]
            for key in [k for k, when in self.asked.items()
                        if now - when > limit]:
                del self.asked[key]
        for (_, ident), method in late:
            self.note("timed out", name=method,
                      reason=f"no answer in {limit} s")
            self._to_server({"jsonrpc": "2.0",
                             "method": "notifications/cancelled",
                             "params": {"requestId": ident,
                                        "reason": "timed out"}})
            self._to_client(self._error(ident, TIMED_OUT,
                                        f"the server gave no answer in "
                                        f"{limit} s"))
        return len(late)

    # -- running ----------------------------------------------------------

    def _pump(self, stream: int, take: Callable[[bytes | BadFrame], None],
              side: str) -> None:
        """Read one side until it closes, or leaves a message unfinished."""
        framer = Framer(self.policy.limits["max_bytes"],
                        self.policy.limits["frame_seconds"])
        chunks: collections.deque[bytes] = collections.deque()
        ready = threading.Condition()

        def read() -> None:
            while True:
                try:
                    data = os.read(stream, 65536)
                except OSError:
                    data = b""
                with ready:
                    while len(chunks) > 64:     # do not outrun the judge
                        ready.wait()
                    chunks.append(data)
                    ready.notify_all()
                if not data:
                    return
        threading.Thread(target=read, daemon=True).start()
        while not self.done.is_set():
            with ready:
                if not chunks:
                    ready.wait(timeout=0.2)
                data = chunks.popleft() if chunks else None
                ready.notify_all()
            if data == b"":
                break
            if data is not None:
                for line in framer.feed(data, self.clock()):
                    take(line)
            elif framer.stale(self.clock()):
                self.note("refused message", side=side,
                          reason=f"it was not finished in "
                                 f"{framer.seconds:g} s")
                break
        if side == "client" and not self.done.is_set():
            self.closing = self.clock()     # let the last answers through
            self._hang_up()
        else:
            self.done.set()

    def _hang_up(self) -> None:
        """Close the server's input, which tells it to finish."""
        assert self.child is not None and self.child.stdin is not None
        with self.lock:
            try:
                self.child.stdin.close()
            except OSError:
                pass

    def run(self, source: int, sink: IO[bytes],
            seal: Callable[[], Any] = Sealed.seal) -> int:
        """Serve until either side closes. The server's exit code."""
        self.out = sink
        if not self.note("start", command=self.command,
                         reason=f"{len(self.policy.rules)} rules, default "
                                f"{self.policy.default}"):
            return 3
        self.child = subprocess.Popen(
            self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=self.environ, shell=False)
        child = self.child
        seal()
        assert child.stdout is not None and child.stderr is not None
        threads = [threading.Thread(target=fn, args=args, daemon=True)
                   for fn, args in (
                       (self._pump, (source, self.from_client, "client")),
                       (self._pump, (child.stdout.fileno(), self.from_server,
                                     "server")),
                       (self._errors, (child.stderr,)))]
        for thread in threads:
            thread.start()
        while not self.done.wait(timeout=0.1):
            self.expire()
            self.refresh()
            if self.closing is not None and self.clock() - self.closing > GRACE:
                break
        self.done.set()
        self._hang_up()
        try:
            code = child.wait(timeout=GRACE)
        except subprocess.TimeoutExpired:
            child.kill()
            code = child.wait(timeout=20)
        threads[2].join(timeout=5)
        self.note("stop", reason=f"the server left with {code}",
                  counts=dict(self.counts))
        return 0

    def _errors(self, stream: IO[bytes]) -> None:
        """The server's standard error, with credentials taken out."""
        for line in iter(lambda: stream.readline(65536), b""):
            text = self.redactor.text(line.decode("utf-8", "replace"))
            sys.stderr.write(text)
            sys.stderr.flush()


def _key(ident: Any) -> tuple[str, Any]:
    """An id with its type: 1 and "1" are two ids."""
    return type(ident).__name__, ident


def _announced(result: dict[str, Any]) -> dict[str, Any]:
    """A server's greeting, which now says that its tools may change: they do
    when the policy does."""
    can = result.get("capabilities")
    if not isinstance(can, dict) or not isinstance(can.get("tools"), dict):
        return result
    return {**result, "capabilities": {
        **can, "tools": {**can["tools"], "listChanged": True}}}


def _stamp(path: Path) -> tuple[int, ...]:
    try:
        found = path.stat()
    except OSError:
        return (0,)
    return found.st_mtime_ns, found.st_size, found.st_ino


def gate(server: str, command: Sequence[str], policy_path: Path,
         log_path: Path, environ: Mapping[str, str]) -> int:
    """What ``agentgate proxy`` does, on this process's input and output."""
    stamp = _stamp(policy_path)
    policy = Policy(policy_path.read_text(encoding="utf-8"))
    log = AuditLog(log_path, Redactor(known_secrets(environ)))
    sink = sys.stdout.buffer
    sys.stdout = sys.stderr                 # nothing else may write there
    proxy = Proxy(server, command, policy, log, environ)
    proxy.watch(policy_path)
    proxy.stamp = stamp                     # it may have changed since
    return proxy.run(sys.stdin.fileno(), sink)
