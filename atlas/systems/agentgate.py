"""AgentGate: a firewall, a scanner and an audit log for MCP tool calls.

An app such as Claude Desktop, Cursor or VS Code starts MCP servers and lets a
model call their tools. The catalogue page describes a program that stands
between them. It finds the servers an app would start and says what is risky
about each, passes on only the calls that a policy allows, and writes every
decision to a log that shows if it was changed. The page names no agents: this
is a tool, for whoever runs agents.

Its commands, which work on real servers. The first line of these is all that
most people need, and ``agentgate_setup`` says what it does:

    agentgate; agentgate on; agentgate off
    agentgate tools; agentgate blocked; agentgate allow files write_file
    agentgate scan                            # your apps' servers, at rest
    agentgate scan --start --policy gate.yaml # ask for tools, draft a policy
    agentgate policy gate.yaml                # check it, and show its order
    agentgate test gate.yaml                  # its golden cases
    agentgate proxy --server files --policy gate.yaml --log gate.jsonl \\
        -- npx -y @modelcontextprotocol/server-filesystem@2026.7.4 ~/work
    agentgate wrap claude_desktop_config.json --policy gate.yaml \\
        --log gate.jsonl                      # print it with the gate in front
    agentgate verify gate.jsonl --head HASH
    agentgate report gate.jsonl --out report.html

It was run between the official MCP SDK's client and the official filesystem
and everything servers. It was also run inside Claude Code, which called tools
through it at the word of a scripted stand-in for the model, and not inside
Claude Desktop, Cursor or VS Code.

What the page names and this module substitutes:

* Python for TypeScript and Node, so ``pipx`` for ``npx``.
* ``atlas.yaml`` for yaml, and checks written out in ``agentgate_policy`` and
  ``agentgate_wire`` for zod.
* ``argparse`` for commander, ``unittest`` for vitest, setuptools for tsup.

Definitions that are this module's, not the page's:

* **Fail-closed** means that a call is denied if no rule allows it, if a
  condition cannot be decided, if the policy cannot be applied, or if the log
  cannot be written. A policy that is open by default has to say so twice.
* **Redact** passes a call on with credentials taken out of its arguments, and
  out of the answer. ``atlas.redact`` says what counts as one. The log and the
  report are always redacted.
* **Safe path resolution** is the ``under`` condition. The path is resolved
  with its links and has to be inside a folder. The server opens the file
  later, by itself, so a link that is swapped in between is not noticed.
* **No cloud dependency** is about the gate. It cannot open a connection, and
  the server behind it can.
* **Supply-chain hardening** is about this project's own releases, which go
  through ``release`` before they are published. ``agentgate_supply`` says what
  it checks, and what GitHub signs.

Not built:

* **HTTP servers**, which the scanner reports and the proxy does not front.
* **The MCP of July 2026**, which has no greeting. The gate says that it does
  not speak it, and a client that speaks both then uses the one before.
* **The npm package** and its audit. There is no npm here to audit.
* **The launch**: a repository of the day is not something a program can do.

Run it:

    python -m atlas.systems.agentgate --blueprint
    python -m atlas.systems.agentgate
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.metadata
import json
import os
import platform
import queue
import random
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .. import yaml
from ..blueprint import Blueprint
from ..budget import Budget
from ..console import (GONE, RULE, done, reader_left,
                       use_utf8_stdout)
from ..errors import AtlasError
from ..mcp import INHERITED, McpClient
from ..model import Risk, Step
from ..policy import Policy as AtlasPolicy
from ..redact import MARK, Redactor
from ..runtime import Atlas
from . import agentgate_audit as audit
from . import agentgate_cli as friendly
from . import agentgate_config as config
from . import agentgate_known as known
from . import agentgate_scan as scanner
from . import agentgate_supply as supply
from .agentgate_policy import (ACTIONS, Call, Policy, PolicyError,
                               run_cases)
from .agentgate_proxy import Sealed, gate
from .agentgate_setup import Setup, gated, launcher, ungated
from .agentgate_wire import BadFrame, Framer, encode, parse

SEED = 1108
MODULE = "atlas.systems.agentgate"
SERVERS = "atlas.systems.agentgate_servers"


# ---------------------------------------------------------------------------
# Rule 9: the fuzzers
# ---------------------------------------------------------------------------

_FRAMES = (
    b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"read",'
    b'"arguments":{"path":"/a","n":1.5,"deep":[{"x":null},true]}}}',
    b'{"jsonrpc":"2.0","id":"a","result":{"content":[{"type":"text","text":'
    b'"\\u00e9\\ud83d\\ude00"}]}}',
    b'{"jsonrpc":"2.0","method":"notifications/initialized"}',
    b'{"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"x"}}')
_PIECES = (b'"', b"{", b"}", b"[", b"]", b",", b":", b"\\", b"\\u0000", b"\x00",
           b"\xff", b"\xed\xa0\x80", b"1e999", b"NaN", b"-", b"0", b"null",
           b'"id":2,', b'"method":"ping",', b"9" * 400, b"[" * 80, b" ",
           b"\r", b"\t", b"\xef\xbb\xbf", b'"__proto__":1,', b"2.0", b"'")


def mangle(rng: random.Random, data: bytes, pieces: Sequence[bytes],
           ) -> bytes:
    """The data with a few cuts, insertions and swaps."""
    out = bytearray(data)
    for _ in range(rng.randint(0, 4)):
        at = rng.randrange(len(out) + 1)
        choice = rng.random()
        if choice < 0.3:
            del out[at:at + rng.randint(1, 12)]
        elif choice < 0.8:
            out[at:at] = rng.choice(pieces)
        elif out:
            out[min(at, len(out) - 1)] = rng.randrange(256)
    return bytes(out)


def fuzz_frames(seed: int, count: int) -> tuple[int, int]:
    """Mangled messages, against the framer and parser. Each is refused, or is
    read as a plain JSON reader reads it and written out as the same message.
    How many there were of each, or an error that says what went wrong."""
    rng = random.Random(f"frames/{seed}")
    passed = refused = 0
    for _ in range(count):
        line = mangle(rng, rng.choice(_FRAMES), _PIECES).replace(b"\n", b" ")
        framer, given, n = Framer(100_000), [], 0
        data = line + b"\n"
        while n < len(data):                # however the bytes are cut up
            size = rng.randint(1, 60)
            given += framer.feed(data[n:n + size], 0.0)
            n += size
        whole = line.rstrip(b"\r")
        if given != ([whole] if line.strip() else []):
            raise AssertionError(f"the framer changed {line!r}")
        try:
            message = parse(whole)
        except BadFrame:
            refused += 1
            continue
        if message.body != json.loads(whole) or parse(
                encode(message.body).rstrip()) != message:
            raise AssertionError(f"two readings of {line!r}")
        passed += 1
    return passed, refused


def by_hand(rules: Iterable[Mapping[str, Any]], call: Call) -> str:
    """What the page's words come to, worked out the slow way: go through the
    priorities from the top, and in each through the actions from the
    strictest. The first rule that fits decides, and none is a denial."""
    def fits(rule: Mapping[str, Any]) -> bool:
        def like(pattern: str, text: str) -> bool:
            return (text.startswith(pattern[:-1]) if pattern.endswith("*")
                    else text == pattern)
        return (like(rule["server"], call.server)
                and like(rule["tool"], call.name)
                and all(call.arguments.get(k) in v["one_of"]
                        for k, v in rule.get("when", {}).items()))
    rules = list(rules)
    for priority in sorted({r["priority"] for r in rules}, reverse=True):
        for action in reversed(ACTIONS):
            if any(r["priority"] == priority and r["action"] == action
                   and fits(r) for r in rules):
                return action
    return "deny"


def fuzz_policy(seed: int, count: int) -> tuple[int, int]:
    """Random policies and calls, against ``by_hand``. The order of the rules
    never matters, and one more denial on top always denies. Then mangled
    policy files, which are refused in words or read. How many decisions, and
    how many files refused."""
    rng = random.Random(f"policy/{seed}")
    names, servers = ("read", "read_all", "write"), ("files", "mail")
    decided = refused = 0
    text = ""
    for _ in range(count):
        rules: list[dict[str, Any]] = []
        for n in range(rng.randint(0, 5)):
            rule: dict[str, Any] = {
                "name": f"r{n}", "server": rng.choice([*servers, "*"]),
                "tool": rng.choice([*names, "read*", "*"]),
                "action": rng.choice(ACTIONS), "reason": "Made up.",
                "priority": rng.randint(0, 2)}
            if rng.random() < 0.4:
                rule["when"] = {"box": {"one_of": rng.sample(
                    ["a", "b", "c"], rng.randint(1, 2))}}
            rules.append(rule)
        shuffled = rng.sample(rules, len(rules))
        top = {"name": "top", "tool": "*", "action": "deny",
               "reason": "Everything.", "priority": 9}
        text = yaml.dump({"version": 1, "rules": rules})
        ways = [Policy(text), Policy(yaml.dump({
            "version": 1, "rules": shuffled}))]
        shut = Policy(yaml.dump({"version": 1, "rules": [*rules, top]}))
        for _ in range(4):
            call = Call(rng.choice(servers), "tool", rng.choice(names),
                        rng.choice([{}, {"box": rng.choice("abc")}]))
            found = {way.decide(call) for way in ways}
            if len(found) != 1 or found.pop().action != by_hand(rules, call):
                raise AssertionError(f"{call} was decided wrongly by\n{text}")
            if shut.decide(call).action != "deny":
                raise AssertionError(f"{call} got past a denial")
            decided += 1
        broken = mangle(rng, text.encode(), (
            b":", b"- ", b"\n", b"  ", b"allow", b"off", b"[", b"\t", b"&a ",
            b"*", b"0", b'"', b"#")).decode("utf-8", "replace")
        try:
            Policy(broken).decide(call)
        except PolicyError:
            refused += 1
    return decided, refused


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def show_findings(servers: Sequence[scanner.Server],
                  found: Sequence[scanner.Finding]) -> None:
    for server in servers:
        what = server.url or " ".join(server.command[:3])
        print(f"  {server.name:<14} {Redactor().text(what)[:60]}")
    for finding in found:
        print(f"  [{finding.level:<6}] {finding.server}: {finding.what}")


def command(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    verb = args.verb
    if verb == "proxy":
        rest = args.rest[1:] if args.rest[:1] == ["--"] else args.rest
        return gate(args.server, rest, args.policy, args.log, environ)
    use_utf8_stdout()
    if verb in friendly.VERBS:
        return friendly.run(args, environ)
    if verb == "scan":
        paths = scanner.places(args.home, args.project, platform.system(),
                               environ)
        servers, found, tools = scanner.scan(paths, args.home, args.start)
        print(f"{len(servers)} servers in "
              f"{sum(p.exists() for p in paths)} files")
        show_findings(servers, found)
        kept = config.places(args.home, args.project, platform.system(),
                             environ)
        for app in dict.fromkeys(p.app for p in kept):
            files = [p.path for p in kept if p.app == app]
            for line in known.told(app, [s for s in servers
                                         if s.source in files]):
                print(f"  {line}")
        if args.policy:
            if args.policy.exists():
                raise AtlasError(f"{args.policy} is there already")
            args.policy.write_text(yaml.dump(scanner.starter(tools)),
                                   encoding="utf-8")
            print(f"a first policy is in {args.policy}. Read it before you "
                  f"use it")
        return 1 if any(f.level == "high" for f in found) else 0
    if verb == "policy":
        policy = Policy(args.file.read_text(encoding="utf-8"))
        for rule in sorted(policy.rules, key=lambda r: (
                -r.priority, -ACTIONS.index(r.action), r.name)):
            print(f"  {rule.priority:>4}  {rule.action:<6} {rule.server}/"
                  f"{rule.pattern}  ({rule.name}) {rule.reason}")
        print(f"  else  {policy.default}")
        return 0
    if verb == "test":
        policy = Policy(args.file.read_text(encoding="utf-8"))
        given = policy.tests if args.cases is None else yaml.load(
            args.cases.read_text(encoding="utf-8"))
        outcomes, missed = run_cases(policy, given)
        for outcome in outcomes:
            call = outcome.case.call
            print(f"  {'ok  ' if outcome.passed else 'FAIL'} {call.server}/"
                  f"{call.name}: {outcome.decision.action} "
                  f"({outcome.decision.rule})"
                  + ("" if outcome.passed else
                     f", and {outcome.case.expect} was expected"))
        for name in missed:
            print(f"  no case reaches the rule {name!r}")
        failed = sum(not o.passed for o in outcomes)
        print(f"{len(outcomes)} cases, {failed} failed")
        return 1 if failed or not outcomes else 0
    if verb == "wrap":
        text = config.read(args.file).removeprefix("\ufeff")
        print(config.replaced(text, {e.place: config.written(gated(
            e.value, e.name, launcher(), args.policy.resolve(),
            args.log.resolve()), text, e) for e in config.entries(text)
            if isinstance(e.value.get("command"), str)
            and ungated(e.value) is None}))
        return 0
    if verb == "verify":
        entries = audit.read(args.file, args.head)
        print(f"{len(entries)} entries, and the chain holds. Keep this "
              f"somewhere else:\n{entries[-1]['hash'] if entries else '-'}")
        return 0
    if verb == "report":
        setup = Setup(Path.home(), Path.cwd(), platform.system(), environ)
        setup.log = args.file or setup.log
        return friendly.report(setup, args.out, print,
                               args.out is None and sys.stdout.isatty())
    if verb == "offline":
        for name, refused in tries_to_get_out().items():
            print(f"  {name}: {'refused' if refused else 'IT WORKED'}")
        return 0
    return release(args)


def release(args: argparse.Namespace) -> int:
    if args.verify:
        count = supply.verify(args.root / supply.SUMS, args.root,
                              args.dist or args.root)
        print(f"{count} files are what was released")
        return 0
    if args.check:
        problems = supply.audit(args.root)
        for problem in problems:
            print(f"  {problem}")
        print(f"{len(problems)} problems in the supply chain")
        return 1 if problems else 0
    if args.dist is None or args.out is None:
        raise AtlasError("give --check, --verify, or --dist and --out")
    for path in supply.release(args.root, args.dist, args.out):
        print(f"wrote {path}")
    return 0


def tries_to_get_out() -> dict[str, bool]:
    """Seal this process as the proxy does, then try what it must not do.
    True for each that was refused before it happened."""
    import socket

    def connect() -> None:
        with socket.socket() as line:
            line.settimeout(0.2)
            line.connect(("192.0.2.1", 443))    # an address nobody has

    tries: dict[str, Callable[[], Any]] = {
        "open a connection": connect,
        "look up a name": lambda: socket.getaddrinfo("example.invalid", 443),
        "send a datagram": lambda: socket.socket(
            socket.AF_INET, socket.SOCK_DGRAM).sendto(b"x", ("192.0.2.1", 9)),
        "start a program": lambda: subprocess.run([sys.executable, "-V"]),
        "run a shell": lambda: os.system("exit 0")}
    sealed, found = Sealed.seal(), {}
    for name, attempt in tries.items():
        before = len(sealed.refused)
        with contextlib.suppress(Exception):
            attempt()
        found[name] = len(sealed.refused) > before
    return found


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentgate", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace", type=Path,
                        default=Path(".agentgate-run"))
    parser.add_argument("--blueprint", action="store_true",
                        help="print what the run promises, without running it")
    parser.add_argument("--seed", type=int, default=SEED)
    verbs = parser.add_subparsers(dest="verb")

    def verb(name: str, words: str) -> argparse.ArgumentParser:
        return verbs.add_parser(name, help=words, description=words)
    friendly.add(verbs)
    one = verb("scan", "find MCP servers and say what is risky about them")
    one.add_argument("--home", type=Path, default=Path.home())
    one.add_argument("--project", type=Path, default=Path.cwd())
    one.add_argument("--start", action="store_true",
                     help="start each server, to ask for its tools")
    one.add_argument("--policy", type=Path, help="write a first policy here")
    one = verb("proxy", "stand in front of one server")
    one.add_argument("--server", required=True)
    one.add_argument("--policy", type=Path, required=True)
    one.add_argument("--log", type=Path, required=True)
    one.add_argument("rest", nargs=argparse.REMAINDER,
                     help="-- and the command that starts the server")
    one = verb("policy", "check a policy, and show the order it decides in")
    one.add_argument("file", type=Path)
    one = verb("test", "run a policy's golden cases")
    one.add_argument("file", type=Path)
    one.add_argument("--cases", type=Path, help="if they are in another file")
    one = verb("wrap", "print an app's configuration with the gate in front")
    one.add_argument("file", type=Path)
    one.add_argument("--policy", type=Path, required=True)
    one.add_argument("--log", type=Path, required=True)
    one = verb("verify", "check that a log is what was written to it")
    one.add_argument("file", type=Path)
    one.add_argument("--head", help="a hash that has to be in it")
    one = verb("report", "write a log as a web page, and open it")
    one.add_argument("file", type=Path, nargs="?")
    one.add_argument("--out", type=Path)
    verb("offline", "seal a process as the proxy does, and try to get out")
    one = verb("release", "check a project's supply chain, or its release")
    one.add_argument("root", type=Path)
    one.add_argument("--check", action="store_true")
    one.add_argument("--verify", action="store_true")
    one.add_argument("--dist", type=Path)
    one.add_argument("--out", type=Path)
    return parser


def app(argv: list[str] | None = None) -> int:
    """The program ``agentgate``. ``main`` with nothing to do runs the
    system's demonstration, and this shows how things stand."""
    argv = sys.argv[1:] if argv is None else argv
    if argv in (["-h"], ["--help"], ["help"]):
        use_utf8_stdout()
        print(friendly.HELP, end="")
        return 0
    return main(argv or ["status"])


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.verb:
        try:
            return done(command(args, os.environ))
        except (AtlasError, OSError, ValueError) as exc:
            if reader_left(exc):
                return GONE
            print(f"agentgate: {exc}", file=sys.stderr)
            return 2
    use_utf8_stdout()
    bp = blueprint()
    if args.blueprint:
        print(bp.listing())
        return 0
    root = Path(args.workspace).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return _run(bp, root, args.seed)


# ---------------------------------------------------------------------------
# The blueprint and the run
# ---------------------------------------------------------------------------

def blueprint() -> Blueprint:
    bp = Blueprint("AgentGate outcomes", width=66)
    bp.declare(
        # rule 1
        "a call that no rule allows is denied, and never reaches the server",
        "a policy that is open by default has to say so twice",
        "if the log cannot be written, nothing is passed on",
        # rule 2
        "each decision names the rule and the reason that made it",
        "between equal rules the strictest decides, in any order",
        # rule 3
        "every golden case is decided as it is written down",
        "a rule that is loosened fails its golden case",
        # rule 4
        "no credential is in the log or the report",
        "a redacted answer holds none, in text, in a field or in base64",
        # rule 5
        "the log's chain holds over every session that wrote to it",
        "a line that is changed, moved or taken out is found where it was",
        "lines cut off the end are found by a head kept elsewhere",
        # rule 6
        "a message that two readers read differently goes no further",
        "a message over the size limit is refused, and the next one works",
        "a server that does not answer is answered for",
        "a message left unfinished ends the session",
        "a reply to no request, and a request nobody allowed, go nowhere",
        # rule 7
        "shell characters in the command reach the server as they are",
        "a path that climbs, is encoded or follows a link out is denied",
        # rule 8
        "a project is refused for each thing loose in its supply chain",
        "this project's own supply chain has nothing loose",
        "a released file that was changed does not pass",
        # rule 9
        "mangled messages are refused, or read in one way only",
        "the policy engine agrees with one worked out by hand",
        # rule 10
        "the gate cannot open a connection or start another program",
        # the rest of the design
        "the scanner finds each app's servers, and starts none unasked",
        "it says what is risky, and prints no credential",
        "a first policy denies the tools with a risk that shows",
        "a tool that changes after it was shown is hidden and blocked",
        "the report runs no script, and shows a server's markup as text",
        "an Atlas worker reaches the server only through the gate",
        # turning it on and off
        "one command puts the gate in front of each server that starts",
        "the usual profile keeps every tool from a file of credentials",
        "a choice holds at once, for a server that is running",
        "a policy with a mistake in it blocks everything",
        "turning it off gives each app its file back, to the character",
    )
    return bp


def _section(title: str) -> None:
    print(f"\n{RULE}\n{title}\n{RULE}")


def _why(fn: Callable[[], Any]) -> str:
    """The words something was refused with, or an empty string."""
    try:
        fn()
    except (AtlasError, AssertionError) as exc:
        return str(exc)
    return ""


def policy_for(root: Path) -> AtlasPolicy:
    """Atlas would refuse a path outside its workspace before the gate saw
    it. That is switched off here, so that the gate is what is tried."""
    return AtlasPolicy(risk_ceiling=Risk.HIGH, approval_at=Risk.HIGH,
                       workspace=root, allow_outside_workspace=True)


def build(atlas: Atlas, client: McpClient) -> Atlas:
    """A worker whose only way to a tool is a client behind the gate. It is
    not one of the page's agents, which are none: it stands for yours."""
    def guarded_call(tool: str, arguments: dict) -> dict[str, Any]:
        result = client.call(tool, arguments)
        return {"text": result.text, "error": result.is_error}
    atlas.tool("guarded call", guarded_call, capabilities="tools")
    atlas.worker("your agent", capability="tools", max_retries=0)
    return atlas


POLICY = """\
version: 1
fail_closed: true
default: deny
limits: {max_bytes: 1000000, frame_seconds: 5, reply_seconds: 10}
relative_to: {files: .}
rules:
  - name: read-the-project
    server: files
    tool: read_*
    when:
      path: {under: .}
    action: allow
    priority: 10
    reason: The agent works on this project.
  - name: no-keys
    server: "*"
    tool: "*"
    when:
      path: {like: ["*.env", "*.pem", "*id_rsa*"]}
    action: deny
    priority: 50
    reason: Files that keep credentials are never read or written.
  - name: write-drafts
    server: files
    tool: write_file
    when:
      path: {under: drafts}
    only: [path, text]
    action: log
    priority: 10
    reason: Drafts may be written, and somebody looks at them.
  - name: no-commands
    server: "*"
    tool: run_*
    action: deny
    priority: 50
    reason: Nothing here needs a shell.
  - name: settings
    server: files
    tool: show_environment
    action: redact
    priority: 10
    reason: The settings are useful and the keys in them are not.
  - name: how-it-started
    server: files
    tool: show_arguments
    action: allow
    priority: 10
    reason: It is the server's own command line.
  - name: notes
    server: notes
    tool: "*"
    action: redact
    priority: 10
    reason: The notes hold keys that people pasted.
  - name: keep-the-notes
    server: notes
    tool: wipe
    action: deny
    priority: 10
    reason: Notes are not deleted from here.
  - name: project-resources
    server: "*"
    resource: file:///project/**
    action: allow
    reason: The same files, as resources.
tests:
  - {server: files, tool: read_file, arguments: {path: notes.txt}, expect: allow, rule: read-the-project}
  - {server: files, tool: read_file, arguments: {path: ../private/diary.txt}, expect: deny}
  - {server: files, tool: read_file, arguments: {path: .env}, expect: deny, rule: no-keys}
  - {server: files, tool: write_file, arguments: {path: drafts/a.txt, text: x}, expect: log}
  - {server: files, tool: write_file, arguments: {path: notes.txt, text: x}, expect: deny, rule: "-"}
  - {server: files, tool: run_command, arguments: {command: ls}, expect: deny, rule: no-commands}
  - {server: files, tool: show_environment, expect: redact}
  - {server: files, tool: show_arguments, expect: allow}
  - {server: notes, tool: wipe, expect: deny, rule: keep-the-notes}
  - {server: notes, tool: export, expect: redact, rule: notes}
  - {server: other, tool: anything, expect: deny, rule: "-"}
  - {server: files, resource: "file:///project/a/b.txt", expect: allow}
  - {server: files, resource: "file:///project/../etc/passwd", expect: deny}
"""

#: What a shell would act on, in the arguments of the server's command.
SHELLY = ("; touch pwned", "$(touch pwned)", "`touch pwned`", "| cat", "a b")


class Session:
    """The gate in front of a server, spoken to in raw bytes."""

    def __init__(self, command: Sequence[str], cwd: Path,
                 environ: Mapping[str, str]):
        given = {k: os.environ[k] for k in INHERITED if k in os.environ}
        self.process = subprocess.Popen(
            list(command), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env={**given, **environ}, cwd=cwd)
        self.lines: queue.Queue[bytes] = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.ident = 0

    def _read(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(b"")

    def send(self, data: bytes) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(data)
        self.process.stdin.flush()

    def next(self, seconds: float = 20.0) -> dict[str, Any]:
        """The next message, or an empty one if the gate has closed."""
        line = self.lines.get(timeout=seconds)
        return json.loads(line) if line else {}

    def ask(self, method: str, **params: Any) -> dict[str, Any]:
        self.ident += 1
        self.send(encode({"jsonrpc": "2.0", "id": self.ident,
                          "method": method, "params": params}))
        return self.next()

    def call(self, name: str) -> dict[str, Any]:
        return self.ask("tools/call", name=name, arguments={})

    def close(self) -> None:
        assert self.process.stdin is not None
        with contextlib.suppress(OSError):
            self.process.stdin.close()
        try:
            self.process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=20)
        self.reader.join(timeout=5)
        assert self.process.stdout is not None
        self.process.stdout.close()


class _World:
    """A project, a private folder beside it, and three apps' settings."""

    def __init__(self, root: Path):
        self.root = root / "demo"
        if self.root.exists():              # the last run's
            shutil.rmtree(self.root)
        self.project = self.root / "project"
        (self.project / "drafts").mkdir(parents=True)
        (self.root / "private").mkdir()
        rng = random.Random(os.urandom(16))
        letters = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        # made here, so that no source file holds anything like a key
        self.key = "gh" + "p_" + "".join(rng.choices(letters, k=36))
        self.word = "".join(rng.choices(letters, k=20))
        for name, text in {
                "project/notes.txt": "The plan is to ship on Friday.\n",
                "project/.env": f"API_KEY={self.key}\n",
                "private/diary.txt": "Dear diary.\n",
                "gate.yaml": POLICY}.items():
            (self.root / name).write_text(text, encoding="utf-8")
        self.linked = True
        try:
            (self.project / "shortcut").symlink_to(
                self.root / "private", target_is_directory=True)
        except OSError:                     # Windows asks for a right to
            self.linked = False
        self.policy, self.log = self.root / "gate.yaml", self.root / "g.jsonl"
        self.python = str(Path(__file__).resolve().parents[2])
        self.sessions: list[Any] = []

    def front(self, server: str, *rest: str, log: Path | None = None,
              ) -> list[str]:
        """The command an app would have: the gate, and the server behind."""
        return [sys.executable, "-m", MODULE, "proxy", "--server", server,
                "--policy", str(self.policy), "--log", str(log or self.log),
                "--", sys.executable, "-m", SERVERS,
                "files" if server == "files" else "hostile", *rest]

    @property
    def environ(self) -> dict[str, str]:
        return {"PYTHONPATH": self.python, "FILES_API_KEY": self.key,
                "FILES_COLOUR": "green", "FILES_DB_PASSWORD": self.word,
                "NOTES_API_KEY": self.word}

    def client(self) -> McpClient:
        found = McpClient(self.front("files", str(self.project), *SHELLY),
                          env=self.environ, cwd=self.project)
        self.sessions.append(found)
        return found

    def session(self, server: str, *rest: str,
                log: Path | None = None) -> Session:
        found = Session(self.front(server, *rest, log=log), self.project,
                        self.environ)
        self.sessions.append(found)
        found.ask("initialize", protocolVersion="2025-06-18",
                  capabilities={}, clientInfo={"name": "x", "version": "1"})
        found.send(encode({"jsonrpc": "2.0",
                           "method": "notifications/initialized"}))
        return found

    def reached(self) -> list[str]:
        """The names of the tools whose calls got to the files server."""
        path = self.project / "reached.txt"
        return path.read_text().split() if path.exists() else []

    def close(self) -> None:
        for session in self.sessions:
            session.close()


def _run(bp: Blueprint, root: Path, seed: int) -> int:
    print(RULE)
    print("AgentGate  (agent-atlas, 2026-11-08)")
    print(RULE)
    world = _World(root)
    atlas = Atlas(workspace=root, policy=policy_for(root), echo=False,
                  budget=Budget(max_steps=30, max_tool_calls=30))
    try:
        print(f"workspace : {world.root}")
        _scanning(bp, world)
        _deciding(bp, world)
        _calls(bp, world, atlas)
        _hostile(bp, world)
        _failing_closed(bp, world)
        _logged(bp, world)
        _supply(bp, world)
        _fuzzing(bp, world, seed)
        _turned_on(bp, world)
        print()
        return bp.report()
    finally:
        world.close()
        atlas.close()


def _scanning(bp: Blueprint, world: _World) -> None:
    _section("scan: which servers the apps would start")
    home, project = world.root / "home", world.project
    files = [sys.executable, "-m", SERVERS, "files", str(project)]
    notes = [sys.executable, "-m", SERVERS, "hostile"]
    settings = scanner.places(home, project, "Linux", {})
    for path, text in (
            (settings[0], json.dumps({"mcpServers": {
                "files": {"command": files[0], "args": files[1:],
                          "env": {"PYTHONPATH": world.python}},
                "github": {"command": "npx", "args": [
                    "-y", "@example/server-github"], "env": {
                        "GITHUB_TOKEN": world.key}}}})),
            (settings[1], json.dumps({"mcpServers": {
                "notes": {"command": notes[0], "args": notes[1:],
                          "env": {"PYTHONPATH": world.python}},
                "whole-disk": {"command": "sh", "args": [
                    "-c", "server --root /"]}}})),
            (settings[5], '{\n  // VS Code allows this\n  "servers": {\n'
                          '    "docs": {"type": "http", "url": '
                          '"http://docs.example/mcp"},\n  },\n}\n')):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    servers, found, _ = scanner.scan(settings, home)
    quiet = world.reached() == []
    _, more, tools = scanner.scan(settings[:2], home, start=False)
    asked = {s.name: s for s in servers if s.name in ("files", "notes")}
    tools = {name: scanner.ask(server) for name, server in asked.items()}
    out: list[str] = []
    for server in servers:
        out.append(f"  {server.name:<11} {server.source.name}")
    for finding in found:
        out.append(f"  [{finding.level:<6}] {finding.server}: {finding.what}")
    labels = {(name, tool["name"]): [label for _, label in
                                     scanner.risks(tool)]
              for name, listed in tools.items() for tool in listed.values()}
    for (name, tool), risky in labels.items():
        if risky:
            out.append(f"  [tool  ] {name}: {tool} {' and '.join(risky)}")
    print("\n".join(out))
    said = {f.server: " / ".join(g.what for g in found
                                 if g.server == f.server) for f in found}
    bp.hold("the scanner finds each app's servers, and starts none unasked",
            [s.name for s in servers] == ["files", "github", "notes",
                                          "whole-disk", "docs"]
            and quiet and len(more) == len(found) - 2,
            f"{len(servers)} servers in 3 files")
    bp.hold("it says what is risky, and prints no credential",
            "GITHUB_TOKEN is written out" in said["github"]
            and "no version" in said["github"]
            and "through sh" in said["whole-disk"]
            and "without encryption" in said["docs"]
            and ".env" in said["files"]
            and labels["files", "run_command"] == ["runs commands"]
            and labels["files", "read_file"] == []
            and world.key not in "\n".join(out), f"{len(found)} findings")
    first = scanner.starter(tools)
    policy = Policy(yaml.dump(first))
    verdicts = {key: policy.decide(Call(key[0], "tool", key[1])).action
                for key in labels}
    bp.hold("a first policy denies the tools with a risk that shows",
            all(verdicts[key] == ("deny" if risky else "log")
                for key, risky in labels.items())
            and len(set(verdicts.values())) == 2,
            f"{sum(v == 'deny' for v in verdicts.values())} of "
            f"{len(verdicts)} denied")


def _deciding(bp: Blueprint, world: _World) -> None:
    _section("policy and test: the rules, and their golden cases")
    policy = Policy(POLICY, world.project)
    outcomes, missed = run_cases(policy, policy.tests)
    for outcome in outcomes:
        print(f"  {'ok  ' if outcome.passed else 'FAIL'} "
              f"{outcome.case.call.server}/{outcome.case.call.name}: "
              f"{outcome.decision.action} ({outcome.decision.rule})")
    bp.hold("every golden case is decided as it is written down",
            all(o.passed for o in outcomes) and not missed
            and len(outcomes) == 13, f"{len(outcomes)} cases reach all "
            f"{len(policy.rules)} rules")
    loose = Policy(POLICY.replace(
        "tool: wipe\n    action: deny", "tool: wipe\n    action: log"),
        world.project)
    failed = [o.case.call.name for o in run_cases(loose, loose.tests)[0]
              if not o.passed]
    bp.hold("a rule that is loosened fails its golden case",
            failed == ["wipe"], f"{failed} fails")
    call = Call("notes", "tool", "wipe")
    turned = yaml.load(POLICY)
    turned["rules"].reverse()
    both = [p.decide(call) for p in (policy, Policy(yaml.dump(turned)))]
    bp.hold("between equal rules the strictest decides, in any order",
            both[0] == both[1] and both[0].rule == "keep-the-notes",
            f"{both[0].action} by {both[0].rule}")
    opened = POLICY.replace("default: deny", "default: allow")
    said = _why(lambda: Policy(opened))
    twice = Policy(opened.replace("fail_closed: true", "fail_closed: false"))
    bp.hold("a policy that is open by default has to say so twice",
            "fail_closed: false" in said
            and twice.decide(Call("x", "tool", "y")).action == "allow", said)


def _calls(bp: Blueprint, world: _World, atlas: Atlas) -> None:
    _section("proxy: an agent and an ordinary server")
    client = world.client()
    build(atlas, client)

    def call(tool: str, **arguments: Any) -> dict[str, Any]:
        atlas.plan([Step("tools", "guarded call",
                         {"tool": tool, "arguments": arguments})])
        result = atlas.run(tool)
        found = result.results[-1]
        shown = found.output if result.ok else {"text": str(found.error),
                                                "error": True}
        print(f"  {tool:<17} {'refused' if shown['error'] else 'passed':<8}"
              f"{shown['text'].splitlines()[0][:88]}")
        return shown
    read = call("read_file", path="notes.txt")
    paths = {"climbs": "../private/diary.txt",
             "climbs back": "drafts/../../private/diary.txt",
             "is absolute": str(world.root / "private" / "diary.txt"),
             "is encoded": "file://" + (world.project / "%2e%2e" / "private"
                                        / "diary.txt").as_posix(),
             "is from home": "~/diary.txt"}
    if world.linked:
        paths["follows a link"] = "shortcut/diary.txt"
    out = {why: call("read_file", path=path) for why, path in paths.items()}
    bp.hold("a path that climbs, is encoded or follows a link out is denied",
            not read["error"] and "Friday" in read["text"]
            and all(o["error"] and "AgentGate denied" in o["text"]
                    for o in out.values()),
            ", ".join(out))
    key = call("read_file", path=".env")
    draft = call("write_file", path="drafts/a.txt",
                 text=f"Bea's token is {world.key}")
    other = call("write_file", path="notes.txt", text="Hello")
    shell = call("run_command", command="cat /etc/passwd")
    bp.hold("a call that no rule allows is denied, and never reaches the "
            "server", other["error"] and "no rule allows it" in other["text"]
            and not draft["error"]
            and (world.project / "notes.txt").read_text().startswith("The")
            and world.reached() == ["read_file", "write_file"],
            f"the server saw {', '.join(world.reached())}")
    bp.hold("each decision names the rule and the reason that made it",
            "never read or written. (rule no-keys)" in key["text"]
            and ("run_command" not in client.tools), key["text"][22:])
    settings = call("show_environment")
    bp.hold("a redacted answer holds none, in text, in a field or in base64",
            "FILES_COLOUR=green" in settings["text"]
            and world.key not in settings["text"]
            and world.word not in settings["text"]
            and settings["text"].count(MARK) == 2
            and _export(world), "from both servers")
    started = json.loads(call("show_arguments")["text"])
    bp.hold("shell characters in the command reach the server as they are",
            started == [str(world.project), *SHELLY]
            and not list(world.root.rglob("pwned")), f"{len(SHELLY)} of them")
    direct = [row for row in atlas.audit.tail(200)
              if row["actor"] == "your agent"]
    bp.hold("an Atlas worker reaches the server only through the gate",
            len(direct) > 0 and shell["error"]
            and [e["name"] for e in audit.read(world.log)
                 if e["event"] == "call" and e["server"] == "files"]
            == ["read_file"] * (len(out) + 2) + ["write_file"] * 2
            + ["show_environment", "show_arguments"],
            "each call it made is in the gate's log")


def _export(world: _World) -> bool:
    """The hostile server's export, which holds one key in three forms."""
    session = world.session("notes")
    answer = session.call("export")["result"]
    session.close()
    text = json.dumps(answer)
    blob = answer["content"][1]["resource"]["blob"]
    import base64
    return (world.word not in text and answer["structuredContent"] == {
        "accessToken": MARK, "notes": 2}
        and base64.b64decode(blob).decode() == f"password: {MARK}")


def _hostile(bp: Blueprint, world: _World) -> None:
    _section("proxy: a server, and a client, that do not behave")
    session = world.session("notes")
    first = session.ask("tools/list")["result"]["tools"]
    second = session.ask("tools/list")["result"]["tools"]
    status = session.call("status")["result"]
    print(f"  tools shown: {len(first)}, and later {len(second)}")
    bp.hold("a tool that changes after it was shown is hidden and blocked",
            [t["name"] for t in first][:2] == ["status", "export"]
            and "wipe" not in json.dumps(first)
            and "status" not in [t["name"] for t in second]
            and status["isError"] and "changed this tool" in
            status["content"][0]["text"], status["content"][0]["text"][22:])

    answer = session.call("chatter")
    heard = json.loads(answer["result"]["content"][0]["text"])
    dropped = [e["reason"] for e in audit.read(world.log)
               if e["event"] in ("dropped reply", "refused message",
                                 "dropped notification")]
    print(f"  dropped: {'; '.join(dropped)}")
    bp.hold("a reply to no request, and a request nobody allowed, go nowhere",
            answer["id"] == session.ident and heard["code"] == -32001
            and "no request is waiting for it" in dropped
            and "it is not one that servers send" in dropped,
            "the server was told its request was denied")
    twice = (b'{"jsonrpc":"2.0","id":70,"method":"ping","method":'
             b'"tools/call","params":{"name":"wipe"}}\n')
    session.send(twice)
    told = session.next()["error"]["message"]
    bp.hold("a message that two readers read differently goes no further",
            "given twice" in told and dropped.count(
                "the key 'result' is given twice") == 1, told)

    session.send(b'{"a":"' + b"x" * 1_100_000 + b'"}\n')
    large = session.next()["error"]["message"]
    after = session.ask("ping")
    print(f"  {large}")
    slow = session.call("flood")            # the server floods, then answers
    bp.hold("a message over the size limit is refused, and the next one works",
            "over 1000000 bytes" in large and after["result"] == {}
            and slow["result"]["content"][0]["text"] == "done",
            "from the client, and from the server")
    late = session.call("hang")
    print(f"  {late['error']['message']}")
    bp.hold("a server that does not answer is answered for",
            late["error"]["code"] == -32002, late["error"]["message"])
    session.send(b'{"jsonrpc":"2.0",')      # and no more
    ended = session.next()
    bp.hold("a message left unfinished ends the session", ended == {}
            and any("not finished" in e["reason"] for e in
                    audit.read(world.log) if e["event"] == "refused message"),
            "after five seconds")


def _failing_closed(bp: Blueprint, world: _World) -> None:
    log = world.root / "other.jsonl"
    session = world.session("files", str(world.project), log=log)
    seen = len(world.reached())
    works = session.call("show_arguments")["result"]
    log.write_bytes(b"")                    # somebody empties the log
    said = session.call("show_arguments")["result"]
    session.close()
    text = said["content"][0]["text"]
    print(f"  the log was emptied: {text}")
    bp.hold("if the log cannot be written, nothing is passed on",
            not works.get("isError") and said["isError"]
            and "log cannot be written" in text
            and len(world.reached()) == seen + 1, "it was emptied")


def _logged(bp: Blueprint, world: _World) -> None:
    _section("verify and report: the log")
    for session in world.sessions:
        session.close()
    entries = audit.read(world.log)
    head, starts = entries[-1]["hash"], [e for e in entries
                                         if e["event"] == "start"]
    print(f"  {len(entries)} entries from {len(starts)} sessions, head "
          f"{head[:16]}")
    bp.hold("the log's chain holds over every session that wrote to it",
            len(starts) == 3 and [e["seq"] for e in entries]
            == list(range(1, len(entries) + 1)), f"{len(entries)} entries")
    raw = world.log.read_bytes()
    lines = raw.splitlines(keepends=True)
    copy = world.root / "copy.jsonl"
    found = {}
    for name, data in (
            ("changed", raw.replace(b'"action":"deny"', b'"action":"allow"',
                                    1)),
            ("taken out", b"".join(lines[:6] + lines[7:])),
            ("moved", b"".join([*lines[:6], lines[7], lines[6], *lines[8:]])),
            ("cut", b"".join(lines[:-2]))):
        copy.write_bytes(data)
        said = _why(lambda: audit.read(copy))
        found[name] = (said, _why(lambda: audit.read(copy, head)))
        print(f"  {name}: {said or 'the chain holds'}; with the head: "
              f"{found[name][1][:60]}")
    copy.unlink()
    denied = next(e["seq"] for e in entries if e.get("action") == "deny")
    bp.hold("a line that is changed, moved or taken out is found where it "
            "was", f"line {denied}: it was changed" in found["changed"][0]
            and all("line 7: it does not follow" in found[n][0]
                    for n in ("taken out", "moved")),
            found["changed"][0])
    bp.hold("lines cut off the end are found by a head kept elsewhere",
            found["cut"][0] == "" and "is not in the log" in found["cut"][1],
            "without it the chain still holds")

    page = audit.report(entries + [{
        **entries[-1], "event": "call", "name": "<script>alert(1)</script>",
        "action": "deny", "arguments": {"a": "<img src=x onerror=y>"}}])
    (world.root / "report.html").write_text(audit.report(entries),
                                            encoding="utf-8")
    print(f"  the report is {world.root / 'report.html'}")
    bp.hold("the report runs no script, and shows a server's markup as text",
            "<script" not in page and "<img" not in page
            and "&lt;script&gt;alert(1)" in page
            and "default-src 'none'" in page and "http://" not in page
            and "https://" not in page, f"{len(page)} characters")
    kept = [raw.decode(), page]
    bp.hold("no credential is in the log or the report",
            all(world.key not in text and world.word not in text
                for text in kept) and MARK in kept[0],
            "two keys, one of them in the environment")


GOOD = {
    "pyproject.toml": '[build-system]\nrequires = ["setuptools==84.2.1"]\n\n'
                      '[project]\nname = "sample"\nversion = "1.2.3"\n'
                      'license = "MIT"\ndependencies = []\n',
    ".github/dependabot.yml": "version: 2\nupdates:\n  - package-ecosystem: "
                              "github-actions\n    directory: /\n  - package-"
                              "ecosystem: pip\n    directory: /\n",
    ".github/workflows/publish.yml": f"""\
name: publish
"on": push
permissions: {{contents: read}}
jobs:
  publish:
    runs-on: ubuntu-latest
    permissions: {{id-token: write}}
    steps:
      - uses: actions/checkout@{'1' * 40}
      - run: python -m pip install --require-hashes -r tools.txt
      - uses: pypa/gh-action-pypi-publish@{'2' * 40}
"""}
LOOSE = {
    "a dependency without a version": (
        "pyproject.toml", "dependencies = []", 'dependencies = ["left>=1"]'),
    "a build tool without one": (
        "pyproject.toml", "setuptools==84.2.1", "setuptools"),
    "an action named by a tag": (
        ".github/workflows/publish.yml", "@" + "1" * 40, "@v4"),
    "tools without hashes": (
        ".github/workflows/publish.yml", " --require-hashes", ""),
    "no limit on permissions": (
        ".github/workflows/publish.yml", "permissions: {contents: read}\n",
        ""),
    "an upload that is not signed": (
        ".github/workflows/publish.yml", "{id-token: write}", "{}"),
    "nothing that watches the pins": (
        ".github/dependabot.yml", "github-actions", "npm")}


def _supply(bp: Blueprint, world: _World) -> None:
    _section("release: the supply chain")
    sample = world.root / "sample"

    def write(files: Mapping[str, str]) -> None:
        for name, text in files.items():
            path = sample / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    write(GOOD)
    dist, out = sample / "dist", sample / "release-files"
    dist.mkdir()
    (dist / "sample-1.2.3.tar.gz").write_bytes(b"the release")
    said = {}
    for what, (name, old, new) in LOOSE.items():
        write({**GOOD, name: GOOD[name].replace(old, new, 1)})
        said[what] = _why(lambda: supply.release(sample, dist, out))
        print(f"  {what}: {said[what][:80]}")
    write(GOOD)
    bp.hold("a project is refused for each thing loose in its supply chain",
            all(said.values()) and not out.exists()
            and len(set(said.values())) == len(LOOSE), f"{len(said)} kinds")
    bill, sums = supply.release(sample, dist, out)
    count = supply.verify(sums, dist, out)
    (dist / "sample-1.2.3.tar.gz").write_bytes(b"something else")
    changed = _why(lambda: supply.verify(sums, dist, out))
    bp.hold("a released file that was changed does not pass",
            count == 2 and "is not the file that was released" in changed
            and json.loads(bill.read_text())["components"][0]["name"]
            == "sample-1.2.3.tar.gz", changed)

    here = Path(__file__).resolve().parents[2]
    if (here / ".github" / "workflows").is_dir():
        problems = supply.audit(here)
        needs = supply.requirements(here)["to run"]
        tested = supply.platforms(here)
        where = (f"no dependency, every build tool pinned, tested on "
                 f"{', '.join(sorted(tested))}")
    else:                                   # an install has no workflows
        problems, tested = [], set(supply.SYSTEMS)
        needs = [r for r in importlib.metadata.requires("atlas-governed")
                 or [] if "extra ==" not in r]
        where = "no dependency; the workflows are in the repository"
    print(f"  this project: {problems or 'nothing loose'}; {where}")
    bp.hold("this project's own supply chain has nothing loose",
            not problems and not needs and tested == set(supply.SYSTEMS),
            where)


def _fuzzing(bp: Blueprint, world: _World, seed: int) -> None:
    _section("Rules 9 and 10: mangled input, and staying local")
    frames: tuple[int, int] = (0, 0)

    def fuzz() -> None:
        nonlocal frames
        frames = fuzz_frames(seed, 4000)
    said = _why(fuzz)
    bp.hold("mangled messages are refused, or read in one way only",
            said == "" and sum(frames) == 4000 and min(frames) > 200,
            said or f"{frames[1]} refused, {frames[0]} read")
    decided: tuple[int, int] = (0, 0)

    def decide() -> None:
        nonlocal decided
        decided = fuzz_policy(seed, 150)
    said = _why(decide)
    bp.hold("the policy engine agrees with one worked out by hand",
            said == "" and decided[0] == 600 and decided[1] > 50,
            said or f"{decided[0]} decisions, and {decided[1]} mangled "
                    f"policies refused")
    print(f"  messages: {frames[0]} read, {frames[1]} refused; decisions: "
          f"{decided[0]}")
    done = subprocess.run(
        [sys.executable, "-m", MODULE, "offline"], capture_output=True,
        text=True, timeout=60, cwd=world.root,
        env={**{k: os.environ[k] for k in INHERITED if k in os.environ},
             "PYTHONPATH": world.python})
    print(done.stdout.rstrip())
    bp.hold("the gate cannot open a connection or start another program",
            done.returncode == 0 and done.stdout.count(": refused") == 5
            and "IT WORKED" not in done.stdout, "5 ways tried")


def _turned_on(bp: Blueprint, world: _World) -> None:
    _section("agentgate on, allow, and off")
    home, path = world.root / "person", {"PYTHONPATH": world.python}
    home.mkdir()

    def entry(*rest: str) -> dict[str, Any]:
        return {"command": sys.executable, "args": ["-m", SERVERS, *rest],
                "env": path}
    apps = config.places(home, home / "none", "Linux", {})
    kept = {}
    for place, text in (
            (apps[0], json.dumps({"theme": "dark", "mcpServers": {
                "files": entry("files", str(world.project)),
                "gone": {"command": "no-such-program"}}}, indent=4)),
            (apps[1], "{\n  // mine\n  \"mcpServers\": {\n    \"notes\": "
                      + json.dumps(entry("hostile")) + ",\n  },\n}\n")):
        place.path.parent.mkdir(parents=True, exist_ok=True)
        place.path.write_text(text, encoding="utf-8")
        kept[place.path] = place.path.read_bytes()
    setup = Setup(home, home / "none", "Linux", {},
                  gate=[sys.executable, "-m", MODULE])
    take, _, _ = setup.plan()
    left = setup.on(take)
    guarded = {f.name: f for f in setup.find()[0] if f.guarded}
    for one, why in left:
        print(f"  {one.name}: {why}")
    bp.hold("one command puts the gate in front of each server that starts",
            set(guarded) == {"files", "notes"}
            and [one.name for one, _ in left] == ["gone"]
            and "// mine" in apps[1].path.read_text(encoding="utf-8"),
            f"{', '.join(sorted(guarded))}; gone is as it was")

    value = guarded["files"].entry.value
    files = McpClient([value["command"], *value["args"]], env=path)
    world.sessions.append(files)
    said = [files.call("read_file", {"path": str(world.project / name)})
            for name in ("notes.txt", ".env")]
    print(f"  .env: {said[1].text}")
    bp.hold("the usual profile keeps every tool from a file of credentials",
            not said[0].is_error and said[1].is_error
            and "credentials" in said[1].text and world.key not in
            said[1].text, "notes.txt is read, and .env is not")

    def tries(tool: str, **arguments: Any) -> bool:
        return not files.call(tool, arguments).is_error
    before = tries("read_file", path=str(world.project / "notes.txt"))
    setup.choose("files", ["read_file"], "deny")
    shut = tries("read_file", path=str(world.project / "notes.txt"))
    files.refresh()
    hidden = "read_file" not in files.tools
    setup.choose("files", ["read_file"], "log", [str(world.project)])
    files.refresh()
    again = tries("read_file", path=str(world.project / "notes.txt"))
    out = tries("read_file", path=str(world.root / "private" / "diary.txt"))
    bp.hold("a choice holds at once, for a server that is running",
            (before, shut, hidden, again, out) == (
                True, False, True, True, False),
            "blocked, then allowed in one folder")
    good = setup.policy.read_text(encoding="utf-8")
    config.write(setup.policy, good.replace("version: 1", "version: one"))
    mistake = files.call("read_file", {
        "path": str(world.project / "notes.txt")})
    config.write(setup.policy, good)
    mended = tries("read_file", path=str(world.project / "notes.txt"))
    print(f"  {mistake.text}")
    bp.hold("a policy with a mistake in it blocks everything",
            mistake.is_error and "cannot be used" in mistake.text and mended,
            "until it is mended")
    files.close()
    setup.off()
    bp.hold("turning it off gives each app its file back, to the character",
            all(p.read_bytes() == data for p, data in kept.items())
            and not list((setup.folder / "copies").iterdir()),
            f"{len(kept)} files")


if __name__ == "__main__":
    raise SystemExit(main())
