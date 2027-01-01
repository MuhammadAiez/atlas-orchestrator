"""What AgentGate says to a person, for the commands that need no file names.

``agentgate`` with nothing after it shows how things stand and what to do
next. Each command ends with the one that follows from it.
"""

from __future__ import annotations

import argparse
import collections
import platform
import sys
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ..errors import AtlasError
from ..redact import Redactor
from . import agentgate_audit as audit
from . import agentgate_known as known
from . import agentgate_scan as scan
from .agentgate_setup import PROFILES, Found, Setup, fleeting, local_time

HELP = """\
AgentGate stands between your AI apps and the MCP servers they start. It lets
through what a policy allows, and writes down every call.

  agentgate            how things stand, and what to do next
  agentgate on         put the gate in front of your apps' servers
  agentgate off        take it away again, and put your apps' files back
  agentgate tools      every tool, and whether it can be used
  agentgate blocked    what was blocked, and how to allow it
  agentgate log        the latest calls
  agentgate report     the whole log as a web page
  agentgate allow SERVER TOOL [--in FOLDER]
  agentgate block SERVER TOOL
  agentgate reset      a new policy, if you have lost your way in this one

`agentgate on --profile watch` blocks nothing and only writes down. The others
are balanced, which is the usual one, and strict.

For people who write policies: scan, proxy, policy, test, wrap, verify,
offline and release. `agentgate COMMAND --help` says what each one takes.
"""

VERBS = ("status", "on", "off", "tools", "blocked", "log", "allow", "block",
         "reset")


def add(verbs: Any) -> None:
    """The commands' arguments."""
    def verb(name: str, words: str) -> argparse.ArgumentParser:
        one = verbs.add_parser(name, help=words, description=words)
        one.add_argument("--home", type=Path, default=Path.home(),
                         help=argparse.SUPPRESS)
        one.add_argument("--project", type=Path, default=Path.cwd(),
                         help=argparse.SUPPRESS)
        return one
    verb("status", "how things stand, and what to do next")
    one = verb("on", "put the gate in front of your apps' servers")
    one.add_argument("servers", nargs="*", help="only these")
    one.add_argument("--profile", choices=PROFILES)
    one.add_argument("--yes", "-y", action="store_true",
                     help="do not ask first")
    one.add_argument("--project-files", action="store_true",
                     help="also change this project's own files")
    one.add_argument("--file", type=Path, action="append", default=[],
                     help="another app's file, with its servers in mcpServers "
                          "or servers")
    one = verb("off", "take the gate away again")
    one.add_argument("servers", nargs="*", help="only these")
    one.add_argument("--file", type=Path, action="append", default=[])
    verb("tools", "every tool, and whether it can be used")
    one = verb("blocked", "what was blocked, and how to allow it")
    one.add_argument("-n", type=int, default=10)
    one = verb("log", "the latest calls")
    one.add_argument("-n", type=int, default=20)
    one.add_argument("--start-over", action="store_true",
                     help="put the log aside and begin a new one")
    one = verb("reset", "put the policy aside, and write a new one")
    one.add_argument("--profile", choices=PROFILES)
    for name, words in (("allow", "let a tool be used"),
                        ("block", "keep a tool from being used")):
        one = verb(name, words)
        one.add_argument("server")
        one.add_argument("tools", nargs="+", metavar="tool")
        if name == "allow":
            one.add_argument("--in", dest="folders", action="append",
                             default=[], metavar="FOLDER",
                             help="only for files in this folder")


def run(args: argparse.Namespace, environ: Mapping[str, str],
        say: Callable[[str], None] = print,
        ask: Callable[[str], str] | None = None) -> int:
    setup = Setup(args.home, args.project, platform.system(), environ, say,
                  extra=getattr(args, "file", ()))
    trouble = setup.trouble()
    if trouble and args.verb in ("on", "tools", "allow", "block"):
        raise AtlasError(_mistake(setup, trouble))
    if args.verb == "reset":
        aside = setup.reset(args.profile)
        say(f"There is a new policy, with the {setup.known['profile']} "
            f"profile. It holds at once." + (
                f"\nThe old one is in {_short(aside, setup.home)}"
                if aside else ""))
        return 0
    if args.verb == "on":
        return _on(setup, args, say, ask)
    if args.verb == "off":
        return _off(setup, args, say)
    if args.verb == "tools":
        return _tools(setup, say)
    if args.verb == "blocked":
        return _blocked(setup, args.n, say)
    if args.verb == "log":
        return _log(setup, args, say)
    if args.verb == "status":
        return _status(setup, say)
    say("")
    for line in setup.choose(args.server, args.tools,
                             "deny" if args.verb == "block" else "log",
                             getattr(args, "folders", ())):
        say(f"  {line}")
    say("\nThis holds at once. There is no need to start your app again.")
    return 0


# ---------------------------------------------------------------------------

def _mistake(setup: Setup, trouble: str) -> str:
    return (f"{trouble}\nUntil that is mended, everything behind the gate is "
            f"blocked. The file is\n  {setup.policy}\nOr put it aside, and "
            f"have a new one written:\n  agentgate reset")


def _count(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def _state(setup: Setup, one: Found) -> str:
    if not one.local:
        return "remote, which the gate cannot stand in front of"
    if not one.guarded:
        return "NOT PROTECTED"
    if setup.trouble():
        return "everything is blocked"
    tools = setup.known["tools"].get(one.name, {})
    shut = sum(not setup.standing(one.name, t)[0] for t in tools)
    return (f"protected, {_count(len(tools), 'tool')}"
            + (f", {shut} blocked" if shut else ""))


def _command(one: Found, home: Path) -> str:
    text = Redactor().text(" ".join(one.server().command)).replace(
        str(home), "~")
    return text if len(text) <= 60 else f"{text[:16]} ... {text[-39:]}"


def _again(done: Sequence[Found]) -> str:
    apps = list(dict.fromkeys(one.app.app for one in done))
    if len(apps) == 1:
        return f"quit {apps[0]} and open it again"
    return (f"quit {', '.join(apps[:-1])} and {apps[-1]}, and open them "
            f"again")


def _by_app(found: Sequence[Found]) -> dict[tuple[str, Path], list[Found]]:
    groups: dict[tuple[str, Path], list[Found]] = {}
    for one in found:
        groups.setdefault((one.app.app, one.app.path), []).append(one)
    return groups


def _show(found: Sequence[Found], home: Path, say: Callable[[str], None],
          words: Callable[[Found], str]) -> None:
    for (app, path), these in _by_app(found).items():
        say(f"\n  {app}  ({_short(path, home)})")
        for one in these:
            say(f"    {one.name:<18} {words(one)}")


def _short(path: Path, home: Path) -> str:
    try:
        return "~/" + path.relative_to(home).as_posix()
    except ValueError:
        return str(path)


def _status(setup: Setup, say: Callable[[str], None]) -> int:
    found, bad = setup.find()
    say("AgentGate")
    if not found and not bad:
        say("\nNone of your apps has an MCP server yet. These were looked "
            "at:")
        for app in dict.fromkeys(p.app for p in setup.places):
            say(f"  {app}")
        say("\nIf your app keeps its servers in another file: agentgate on "
            "--file FILE")
        return 0
    _show(found, setup.home, say, lambda one: _state(setup, one))
    for words in bad:
        say(f"\n  left alone: {words}")

    trouble = setup.trouble()
    if trouble:
        say(f"\nTHE POLICY CANNOT BE USED: {_mistake(setup, trouble)}")
        return 1
    findings = []
    for one in found:
        findings += [f for f in scan.examine(one.server(), setup.home)
                     if f.level != "low"]
    findings = sorted(set(findings), key=lambda f: (
        scan.LEVELS.index(f.level), f.server, f.what))
    if findings:
        say("\nWorth a look")
        for finding in findings[:6]:
            say(f"  {finding.level:<7} {finding.server}: {finding.what}")
        if len(findings) > 6:
            say(f"  and {len(findings) - 6} more: agentgate scan")

    for app in dict.fromkeys(f.app.app for f in found):
        these = [f for f in found if f.app.app == app]
        gated = {f.name for f in these if f.guarded}
        for n, line in enumerate(known.told(
                app, [f.server() for f in these], lambda server, tool: not (
                    server in gated and setup.shut(server, tool)))):
            say(line if n else f"\n{line}")
    open_ = [f for f in found if f.local and not f.guarded]
    guarded = [f for f in found if f.guarded]
    try:
        entries = setup.entries()
    except audit.AuditBroken as exc:
        say(f"\nTHE LOG IS DAMAGED at {exc}. Until that is settled, no server "
            f"behind the gate starts. To keep this log and begin another:\n"
            f"  agentgate log --start-over")
        return 1
    if guarded:
        today = [e for e in entries if e.get("event") == "call" and
                 datetime.fromisoformat(e["at"]).astimezone().date()
                 == datetime.now().astimezone().date()]
        shut = sum(e.get("action") == "deny" for e in today)
        say(f"\nToday: {_count(len(today), 'call')}, {shut} blocked. The "
            f"profile is {setup.known['profile'] or 'your own'}"
            + (", with changes by hand." if setup.by_hand() else "."))
    say("")
    if any(not f.app.shared for f in open_):
        say("Next: agentgate on")
    elif open_:
        say("Next: agentgate on --project-files")
    elif guarded:
        say("See what was blocked: agentgate blocked")
    return 0


def _on(setup: Setup, args: argparse.Namespace, say: Callable[[str], None],
        ask: Callable[[str], str] | None) -> int:
    if fleeting(sys.prefix):
        raise AtlasError(
            "this copy was made for one run and may be deleted, so an app "
            "could not start the gate later. Install it first:\n"
            "  pipx install atlas-governed\n  agentgate on")
    take, leave, bad = setup.plan(args.servers, args.project_files)

    def others() -> None:
        for one, why in leave:
            say(f"\n  {one.name}: left alone. {why}")
        for words in bad:
            say(f"\n  left alone: {words}")

    def again() -> None:
        for name in setup.look_again(args.servers):
            server, tool = name.split("/", 1)
            can, why = setup.standing(server, tool)
            say(f"  {name} is new, and is "
                + ("allowed." if can else f"blocked. {why}"))
    if not take:
        again()
        others()
        if args.profile and setup.policy.exists():
            setup.on([], args.profile)
            say(f"The profile is {setup.known['profile']} now. This holds at "
                f"once.")
            return 0
        say("There is no server here that needs the gate put in front of it.")
        return 0
    again()
    say(f"This starts {_count(len(take), 'server')} once, as your apps do, "
        f"to ask what tools there are:")
    _show(take, setup.home, say, lambda one: _command(one, setup.home))
    say("\nThen it puts the gate in front of each, in the files named above. "
        "A copy of\neach file is kept, and `agentgate off` puts everything "
        "back.")
    if not args.yes:
        if ask is None:
            if not sys.stdin.isatty():
                raise AtlasError("nobody is here to say yes. Add --yes")
            ask = input
        if ask("\nGo on? [Y/n] ").strip().lower() not in ("", "y", "yes"):
            say("Nothing was changed.")
            return 1
    left = setup.on(take, args.profile)
    out = {(one.app.path, one.entry.place) for one, _ in left}
    started = {(one.app.path, one.entry.place) for one in take} - out
    done = [one for one in setup.find()[0]
            if (one.app.path, one.entry.place) in started]
    if done:
        say(f"\nThe gate is on, with the {setup.known['profile']} profile.")
        _show(done, setup.home, say, lambda one: _state(setup, one))
        _shut(setup, dict.fromkeys(one.name for one in done), say)
    for one, why in left:
        say(f"\n  {one.name}: left as it was. {why}")
    others()
    if done:
        say(f"\nNow {_again(done)}. After that, changes hold at once.")
    return 0 if done else 1


def _shut(setup: Setup, servers: Any, say: Callable[[str], None]) -> None:
    lines = []
    for server in servers:
        for tool in sorted(setup.known["tools"].get(server, {})):
            can, why = setup.standing(server, tool)
            if not can:
                lines.append((f"{server}/{tool}", why))
    if lines:
        say("\n  Blocked, and hidden from the model:")
        wide = max(len(name) for name, _ in lines)
        for name, why in lines:
            say(f"    {name:<{wide}}  {why}")
        say("\n  If you need one: agentgate allow SERVER TOOL")


def _off(setup: Setup, args: argparse.Namespace,
         say: Callable[[str], None]) -> int:
    done = setup.off(args.servers)
    if not done:
        say("The gate is not in front of any server.")
        return 0
    say("The gate is off. These files are as they were:")
    _show(done, setup.home, say, lambda one: "not protected")
    again = _again(done)
    say(f"\n{again[0].upper()}{again[1:]}. Your policy and the log are still "
        f"in\n{_short(setup.folder, setup.home)}, for the next time.")
    return 0


def _tools(setup: Setup, say: Callable[[str], None]) -> int:
    if not setup.known["tools"]:
        say("The gate is not on yet: agentgate on")
        return 0
    for server, tools in sorted(setup.known["tools"].items()):
        say(f"\n  {server}")
        wide = max(map(len, tools), default=0)
        for tool in sorted(tools):
            can, why = setup.standing(server, tool)
            say(f"    {'yes' if can else 'NO ':<4}{tool:<{wide}}  "
                f"{why}".rstrip())
    say("\nTo change one: agentgate allow SERVER TOOL, or agentgate block "
        "SERVER TOOL")
    return 0


def _blocked(setup: Setup, most: int, say: Callable[[str], None]) -> int:
    counts: collections.Counter[tuple[str, ...]] = collections.Counter()
    last: dict[tuple[str, ...], dict[str, Any]] = {}
    for entry in setup.entries():
        if entry.get("event") == "call" and entry.get("action") == "deny":
            key = tuple(str(entry.get(k)) for k in (
                "server", "name", "rule", "reason"))
            counts[key] += 1
            last[key] = entry
    if not last:
        say("Nothing has been blocked.")
        return 0
    for key, entry in sorted(last.items(), key=lambda e: -e[1]["seq"])[:most]:
        server, name, _, reason = key
        times = f", {counts[key]} times" if counts[key] > 1 else ""
        say(f"\n  {local_time(entry['at'])}  {server}/{name}{times}")
        say(f"    {reason}")
        command = "" if setup.trouble() else setup.allowable(entry)
        if command:
            can = setup.standing(server, name)[0]
            say(f"    to allow it: {command}" if not can else
                "    you have allowed it since, or some uses of it are "
                "allowed")
    return 0


def _log(setup: Setup, args: argparse.Namespace,
         say: Callable[[str], None]) -> int:
    if args.start_over:
        aside = setup.start_over()
        say(f"The log is in {aside} now. Start your apps again, and a new "
            f"one begins." if aside else "There is no log yet.")
        return 0
    calls = [e for e in setup.entries() if e.get("event") == "call"]
    if not calls:
        say("No call has gone through the gate yet.")
        return 0
    for entry in calls[-args.n:] if args.n > 0 else []:
        given = entry.get("arguments") or {}
        shown = ", ".join(f"{k}={v}" for k, v in given.items()) if isinstance(
            given, dict) else ""
        shown = " ".join(shown.split())
        say(f"  {local_time(entry['at'])}  "
            f"{'BLOCKED' if entry.get('action') == 'deny' else 'ok     '}  "
            f"{entry.get('server')}/{entry.get('name')}  "
            f"{shown[:60]}{'...' if len(shown) > 60 else ''}")
    return 0


def report(setup: Setup, out: Path | None, say: Callable[[str], None],
           show: bool) -> int:
    """The log as a page, opened if somebody is here to look at it."""
    page = out or setup.report
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(audit.report(audit.read(setup.log)), encoding="utf-8")
    say(f"wrote {page}")
    if show:
        webbrowser.open(page.resolve().as_uri())
    return 0
