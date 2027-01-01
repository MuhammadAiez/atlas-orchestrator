"""AgentGate for somebody who has just heard of it: turn it on, see what it
did, change your mind, turn it off.

``Setup`` finds the servers that your apps start, asks each for its tools,
writes a policy from one of three profiles, and puts the gate in front of each
server in the app's own file. Nothing is put in front of a server until that
server has answered through the gate, so an app is not left with one that does
not start. ``off`` puts back what stood there, to the character.

What it keeps is in one folder, which only you can read: the policy, the log,
a copy of each file as it was, and a note of what was changed. The copies hold
whatever your apps' files hold, credentials included.

The three profiles:

* **watch** blocks nothing and writes everything down.
* **balanced** lets a tool read and save, and blocks what runs commands,
  deletes, moves money, sends something to others, or tries to give the model
  orders.
* **strict** lets a tool read, and blocks all that shows any risk.

``balanced`` and ``strict`` also keep every tool away from files that hold
credentials, and from the files that decide what the gate does. They go by the
names of tools and of files, as the scanner does. A server that means harm can
call a tool anything, and a program that you run can change these files.
"""

from __future__ import annotations

import concurrent.futures
import dataclasses
import difflib
import hashlib
import json
import os
import re
import shlex
import shutil
import sys
import sysconfig
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .. import yaml
from ..errors import AtlasError
from ..mcp import McpError
from . import agentgate_audit as audit
from . import agentgate_config as config
from . import agentgate_scan as scan
from .agentgate_policy import Call, Policy

MODULE = "atlas.systems.agentgate"
PROFILES = ("watch", "balanced", "strict")
#: Rules that hold a person's own choice begin with this.
YOURS = "your-"
ELSEWHERE = " (elsewhere)"
KEEP = "keep-out-"
SAID = {"sends": "sends something to others", "deletes": "deletes things",
        "writes": "changes things"}
ALLOWED = "Nothing in its name or description is blocked."
#: What a tool is kept from, wherever it is. A star is any run of characters.
PRIVATE = ("*.ssh*", "*.aws*", "*.gnupg*", "*.kube*", "*.env", "*.env.*",
           "*.netrc", "*.npmrc", "*.pypirc", "*.git-credentials", "*id_rsa*",
           "*id_ed25519*", "*.pem", "*.p12",
           "*.agentgate*", "*claude_desktop_config.json", "*mcp.json",
           "*.claude.json")
_PATHS = re.compile(r"(?:(?:old|new|source|src|dest|destination|target|from|to"
                    r"|input|output)_?)?(?:path|file|file_?name|file_?path|dir"
                    r"|directory|folder)s?|source|src|destination|dest|target"
                    r"|uri", re.I)
HEADER = """\
# AgentGate's policy. A change to this file takes effect at once.
# The highest priority wins, and between equals the strictest action.
# `agentgate tools` shows what it comes to. `agentgate allow SERVER TOOL` and
# `agentgate block SERVER TOOL` change it for you.
"""


# ---------------------------------------------------------------------------
# The policy
# ---------------------------------------------------------------------------

def objections(tool: Mapping[str, Any], profile: str) -> list[str]:
    """Why a profile blocks a tool, or nothing if it does not."""
    found = scan.risks(tool)
    labels = [label for _, label in found]
    if profile == "watch":
        return []
    if profile == "strict":
        return labels
    if "writes" in labels and "says that it is destructive" in labels:
        labels.remove("says that it is destructive")     # it can overwrite a file
    levels = {label: level for level, label in found}
    return [label for label in labels
            if levels[label] == "high" or label == "sends"]


def paths_of(tool: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """The parameters that name files, and those that have such a name and
    are something else."""
    schema = tool.get("inputSchema")
    given = schema.get("properties") if isinstance(schema, dict) else None
    texts, others = [], []
    for name, kind in (given or {}).items() if isinstance(
            given, dict) else ():
        if not _PATHS.fullmatch(name) or "." in name:
            continue
        inner = kind.get("items") if isinstance(kind, dict) and kind.get(
            "type") == "array" else kind
        (texts if isinstance(inner, dict) and inner.get("type") == "string"
         else others).append(name)
    return texts, others


def rules_for(tools: Mapping[str, Mapping[str, Any]], profile: str,
              ) -> list[dict[str, Any]]:
    """A profile, worked out for the tools that these servers have."""
    if profile == "watch":
        return [{"name": f"watch-{subject}", subject: pattern,
                 "action": "log", "reason": "The gate only watches."}
                for subject, pattern in (("tool", "*"), ("resource", "**"),
                                         ("prompt", "*"), ("request", "*"))]
    rules: list[dict[str, Any]] = []
    for server, advertised in sorted(tools.items()):
        texts: set[str] = set()
        others: set[str] = set()
        for tool in advertised.values():
            some, more = paths_of(tool)
            texts |= set(some)
            others |= set(more)
        for name in sorted(texts - others):
            rules.append({
                "name": f"{KEEP}{server}-{name}", "server": server,
                "tool": "*", "action": "deny", "priority": 90,
                "when": {name: {"like": list(PRIVATE)}},
                "reason": "That file holds credentials, or settings of the "
                          "gate."})
        for name, tool in sorted(advertised.items()):
            found = objections(tool, profile)
            rules.append({
                "name": f"{server}-{name}", "server": server, "tool": name,
                "action": "deny" if found else "log", "priority": 10,
                "reason": f"By its name and description, it "
                          f"{' and '.join(SAID.get(f, f) for f in found)}."
                          if found else ALLOWED})
    rules += [
        {"name": "resources", "resource": "**", "action": "log",
         "reason": "What a server offers to be read."},
        *({"name": f"{KEEP}resource-{n}", "resource": f"**{word}**",
           "action": "deny", "priority": 90,
           "reason": "That address holds credentials, or settings of the "
                     "gate."} for n, word in enumerate(
               (".ssh", ".aws", ".gnupg", ".env", "id_rsa", "id_ed25519",
                ".agentgate"), 1)),
        {"name": "prompts", "prompt": "*", "action": "log",
         "reason": "A prompt that you choose from the app's menu."},
        {"name": "folders", "request": "roots/list", "action": "log",
         "reason": "A server may ask which folders are open."},
        {"name": "questions", "request": "elicitation/create",
         "action": "log" if profile == "balanced" else "deny",
         "reason": "A server may ask you something, through the app."}]
    return rules


def policy_text(rules: Iterable[Mapping[str, Any]]) -> str:
    text = HEADER + yaml.dump({
        "version": 1, "fail_closed": True, "default": "deny",
        "rules": list(rules)})
    Policy(text)                            # it is one that the gate takes
    return text


# ---------------------------------------------------------------------------
# The gate in front of an entry
# ---------------------------------------------------------------------------

def gated(value: Mapping[str, Any], name: str, gate: Sequence[str],
          policy: Path, log: Path) -> dict[str, Any]:
    """An app's entry for a server, with the gate started in its place."""
    return {**value, "command": gate[0], "args": [
        *gate[1:], "proxy", f"--server={name}", "--policy", str(policy),
        "--log", str(log), "--", value["command"],
        *map(str, value.get("args") or [])]}


def ungated(value: Mapping[str, Any]) -> dict[str, Any] | None:
    """The entry that ``gated`` was given, or None if there is no gate."""
    given = value.get("args")
    parts = [str(p) for p in given] if isinstance(given, list) else []
    if "--" not in parts:
        return None
    at = parts.index("--")
    before = [str(value.get("command")), *parts[:at]]
    program = re.split(r"[\\/]", before[0])[-1].lower()
    if not {"proxy", "--policy", "--log"} <= set(before) or not (
            MODULE in before or program in ("agentgate", "agentgate.exe")) \
            or len(parts) <= at + 1:
        return None
    return {**value, "command": parts[at + 1], "args": parts[at + 2:]}


def launcher(program: str = "agentgate", module: str = MODULE) -> list[str]:
    """How an app can start this gate, or another program of this package. The
    installed one is better than ``python -m``, which would also look in the
    folder it is started in."""
    folders = [sysconfig.get_path("scripts"), os.path.dirname(sys.executable)]
    for folder in folders:
        found = shutil.which(program, path=folder) if folder else None
        if found:
            return [os.path.abspath(found)]
    return [sys.executable, "-m", module]


def fleeting(prefix: str) -> bool:
    """Whether this Python is one that a tool such as ``uvx`` made for one
    run, and may delete. An app could not start the gate from there later."""
    return re.search(r"[\\/](?:archive-v\d+|environments-v\d+|builds-v\d+)"
                     r"[\\/]|[\\/]pipx[\\/](?:\.cache|cache)[\\/]"
                     r"|[\\/]\.cache[\\/]pipx[\\/]", prefix + os.sep) is not None


# ---------------------------------------------------------------------------
# Setting up
# ---------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Found:
    """A server in one app's file, and how it stands."""

    app: config.Place
    entry: config.Entry

    @property
    def name(self) -> str:
        return self.entry.name

    @property
    def before(self) -> dict[str, Any]:
        """The entry as it is without the gate."""
        return ungated(self.entry.value) or self.entry.value

    @property
    def guarded(self) -> bool:
        return ungated(self.entry.value) is not None

    @property
    def local(self) -> bool:
        return isinstance(self.before.get("command"), str) \
            and bool(self.before["command"])

    def server(self) -> scan.Server:
        return scan.as_server(dataclasses.replace(
            self.entry, value=self.before), self.app.path)


class Setup:
    """What ``agentgate`` does for one person on one machine."""

    def __init__(self, home: Path, project: Path, system: str,
                 environ: Mapping[str, str],
                 say: Callable[[str], None] = print,
                 gate: Sequence[str] | None = None,
                 extra: Sequence[Path] = (), timeout: float = 60.0):
        self.home, self.say, self.timeout = home, say, timeout
        self.gate = list(gate or launcher())
        self.places = config.places(home, project, system, environ) + [
            config.Place("your file", Path(p).resolve()) for p in extra]
        self.folder = Path(environ.get("AGENTGATE_HOME")
                           or home / ".agentgate").absolute()
        self.policy = self.folder / "policy.yaml"
        self.log = self.folder / "log.jsonl"
        self.report = self.folder / "report.html"
        self.notes = self.folder / "setup.json"
        self._read: tuple[str, Policy] | None = None
        self.known: dict[str, Any] = {
            "version": 1, "profile": "", "policy": "", "files": {},
            "tools": {}}
        if self.notes.exists():
            try:
                self.known.update(json.loads(config.read(self.notes)))
            except (ValueError, TypeError):
                raise AtlasError(f"{self.notes} is damaged. Your apps' files "
                                 f"can still be put back: move it away, and "
                                 f"run agentgate off") from None

    # -- looking ------------------------------------------------------------

    def find(self, shared: bool = True) -> tuple[list[Found], list[str]]:
        """Every server in every file, and the files that cannot be read."""
        found, bad, seen = [], [], set()
        for place in self.places:
            real = os.path.realpath(place.path)
            if real in seen or not place.path.is_file() or (
                    place.shared and not shared):
                continue
            seen.add(real)
            try:
                found += [Found(place, e)
                          for e in config.entries_in(place.path)]
            except AtlasError as exc:
                bad.append(str(exc))
        return found, bad

    def loaded(self) -> Policy | None:
        if not self.policy.exists():
            return None
        text = config.read(self.policy)
        if self._read is None or self._read[0] != text:
            self._read = text, Policy(text, self.folder)
        return self._read[1]

    def trouble(self) -> str:
        """What is wrong with the policy, if it cannot be used."""
        try:
            self.loaded()
        except AtlasError as exc:
            return str(exc)
        return ""

    def _save(self) -> None:
        config.write(self.notes, json.dumps(self.known, indent=1), 0o600)

    def _write_policy(self, text: str) -> None:
        config.write(self.policy, text, 0o600)
        self.known["policy"] = _digest(text)

    def by_hand(self) -> bool:
        """Whether somebody has edited the policy that was written here."""
        return self.policy.exists() and _digest(config.read(
            self.policy)) != self.known["policy"]

    # -- on -----------------------------------------------------------------

    def plan(self, names: Sequence[str] = (), shared: bool = False,
             ) -> tuple[list[Found], list[tuple[Found, str]], list[str]]:
        """What ``on`` would stand in front of, what it would leave alone and
        why, and the files that cannot be read."""
        found, bad = self.find()
        self._known_names(names, {f.name for f in found}, "server")
        take, leave = [], []
        for one in found:
            if (names and one.name not in names) or one.guarded:
                continue
            if not one.local:
                leave.append((one, "it is remote, and the gate only stands "
                                   "in front of programs on this machine"))
            elif one.app.shared and not shared:
                leave.append((one, f"{one.app.path.name} belongs to the "
                                   f"project, which others may share. Add "
                                   f"--project-files to change it"))
            else:
                take.append(one)
        return take, leave, bad

    def on(self, take: Sequence[Found], profile: str | None = None,
           ) -> list[tuple[Found, str]]:
        """Put the gate in front of these. Returns those that were left as
        they are, each with the reason."""
        if profile is not None and profile not in PROFILES:
            raise AtlasError(f"there is no profile {profile!r}; there is "
                             f"{', '.join(PROFILES)}")
        profile = profile or self.known["profile"] or "balanced"
        left: list[tuple[Found, str]] = []
        asked = self._each(take, lambda one: scan.ask(one.server(),
                                                      self.timeout))
        works = []
        for one, answer in zip(take, asked):
            if isinstance(answer, str):
                left.append((one, answer))
            else:
                works.append(one)
                self.known["tools"].setdefault(one.name, {}).update(answer)
        if works or self.policy.exists():
            self._profile(profile)
        ready = []
        for one, answer in zip(works, self._each(works, self._through)):
            if isinstance(answer, str):
                left.append((one, f"it works, and does not through the gate: "
                                  f"{answer}"))
            else:
                ready.append(one)
        for path in dict.fromkeys(one.app.path for one in ready):
            self._change(path, [o for o in ready if o.app.path == path])
        return left

    def look_again(self, names: Sequence[str] = ()) -> list[str]:
        """Ask the servers behind the gate for their tools once more, and
        judge the new ones as the profile does. Which those are."""
        guarded = [f for f in self.find()[0] if f.guarded and (
            not names or f.name in names)]
        now: dict[str, dict[str, Any]] = {}
        for one, answer in zip(guarded, self._each(
                guarded, lambda f: scan.ask(f.server(), self.timeout))):
            if isinstance(answer, str):     # keep what was known of it
                answer = self.known["tools"].get(one.name, {})
            now.setdefault(one.name, {}).update(answer)
        new = [f"{server}/{tool}" for server, tools in now.items()
               for tool in tools
               if tool not in self.known["tools"].get(server, {})]
        self.known["tools"].update(now)
        if now:
            self._profile(self.known["profile"] or "balanced")
        return new

    def _each(self, what: Sequence[Found], do: Callable[[Found], Any],
              ) -> list[Any]:
        """Each one's result, or in words why there is none."""
        def one(found: Found) -> Any:
            try:
                return do(found)
            except (AtlasError, McpError, OSError) as exc:
                said = f"it did not start: {exc}"
                if "${" in json.dumps(found.before):
                    said += (". Its entry has a ${...} that only the app "
                             "fills in")
                return said
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            return list(pool.map(one, what))

    def _entry(self, one: Found) -> dict[str, Any]:
        return gated(one.before, one.name, self.gate, self.policy, self.log)

    def _through(self, one: Found) -> dict[str, Any]:
        value = self._entry(one)
        return scan.ask(scan.as_server(dataclasses.replace(
            one.entry, value=value), one.app.path), self.timeout)

    def _change(self, path: Path, these: Sequence[Found]) -> None:
        text = config.read(path)
        bare = text.removeprefix("\ufeff")
        now = {e.place: e for e in config.entries(bare)}
        note = self.known["files"].setdefault(str(path), {"was": []})
        if not note.get("copy"):
            copy = self.folder / "copies" / (
                f"{_digest(str(path))[:8]}-{path.name}")
            config.write(copy, text, 0o600)
            note["copy"] = str(copy)
        changes = {}
        for one in these:
            entry = now.get(one.entry.place)
            if entry is None or entry.value != one.entry.value:
                raise AtlasError(f"{path} changed while this was running. "
                                 f"Close the app, and try again")
            place = list(entry.place)
            note["was"] = [w for w in note["was"] if w["place"] != place] + [
                {"place": place, "text": bare[entry.start:entry.end]}]
            changes[entry.place] = config.written(self._entry(one), bare,
                                                  entry)
        self._save()                        # what is needed to go back, first
        config.write(path, config.replaced(text, changes))

    # -- off ----------------------------------------------------------------

    def off(self, names: Sequence[str] = ()) -> list[Found]:
        """Take the gate away again. What stood there is put back as it was
        written. If that is not known, it is worked out from the entry."""
        found, bad = self.find()
        guarded = [f for f in found if f.guarded]
        self._known_names(names, {f.name for f in guarded}, "server behind "
                          "the gate")
        done = []
        for path in dict.fromkeys(f.app.path for f in guarded):
            text = config.read(path)
            bare = text.removeprefix("\ufeff")
            note = self.known["files"].get(str(path), {"was": []})
            was = {tuple(w["place"]): w["text"] for w in note["was"]}
            changes = {}
            for one in guarded:
                if one.app.path != path or (names and one.name not in names):
                    continue
                before, old = one.before, was.pop(one.entry.place, None)
                changes[one.entry.place] = old if old is not None and _same(
                    old, before) else config.written(before, bare, one.entry)
                done.append(one)
            config.write(path, config.replaced(text, changes))
            still = [f for f in guarded if f.app.path == path
                     and names and f.name not in names]
            if still:
                note["was"] = [{"place": list(p), "text": t}
                               for p, t in was.items()]
            elif str(path) in self.known["files"]:
                copy = self.known["files"].pop(str(path)).get("copy")
                if copy and Path(copy).parent == self.folder / "copies":
                    Path(copy).unlink(missing_ok=True)
        if done:
            self._save()
        for words in bad:
            self.say(f"  left alone: {words}")
        return done

    # -- the policy ---------------------------------------------------------

    def _choices(self) -> list[dict[str, Any]]:
        if not self.policy.exists():
            return []
        found = yaml.load(config.read(self.policy))
        return [r for r in found["rules"]
                if str(r.get("name", "")).startswith(YOURS)]

    def _profile(self, profile: str) -> None:
        """Write the policy for a profile, and keep what the person chose. A
        policy that was edited by hand only gains rules for new tools."""
        made = rules_for(self.known["tools"], profile)
        if not self.by_hand():
            self._write_policy(policy_text([*self._choices(), *made]))
            self.known["profile"] = profile
        else:
            policy = self.loaded()
            assert policy is not None
            there = {r.name for r in policy.rules}
            new = [r for r in made if r["name"] not in there
                   and r.get("server") and not any(
                       q.server == r["server"] and q.pattern == r["tool"]
                       and q.subject == "tool" for q in policy.rules)]
            if self.known["profile"] not in ("", profile):
                self.say("  You have edited the policy by hand, so its "
                         "profile was not changed.")
            if new:
                config.write(self.policy, _added(config.read(self.policy),
                                                 new), 0o600)
        self._save()

    def reset(self, profile: str | None = None) -> Path | None:
        """Put the policy aside and write a new one, for the same tools. Where
        the old one is."""
        if profile is None:
            profile = self.known["profile"] or "balanced"
        aside = self._aside(self.policy, "policy", ".yaml")
        self._write_policy(policy_text(rules_for(self.known["tools"],
                                                 profile)))
        self.known["profile"] = profile
        self._save()
        return aside

    def choose(self, server: str, tools: Sequence[str], action: str,
               folders: Sequence[str] = ()) -> list[str]:
        """Allow or block some tools, and keep that as the person's choice.
        What the policy now says of each."""
        there = self.known["tools"]
        self._known_names([server], set(there), "server behind the gate")
        self._known_names(tools, set(there[server]), f"tool of {server}")
        policy = self.loaded()
        if policy is None:
            raise AtlasError("there is no policy yet: run agentgate on")
        made = []
        for tool in tools:
            rule: dict[str, Any] = {
                "name": f"{YOURS}{server}-{tool}", "server": server,
                "tool": tool, "action": action, "priority": 50,
                "reason": f"You {'blocked' if action == 'deny' else 'allowed'}"
                          f" it on {datetime.now():%Y-%m-%d}."}
            if folders:
                names, _ = paths_of(there[server][tool])
                if not names:
                    raise AtlasError(f"{tool} names no file, so it cannot be "
                                     f"held to a folder")
                real = [str(Path(f).expanduser().resolve()) for f in folders]
                rule["when"] = {name: {"under": real} for name in names}
                # the profile may allow it everywhere, and this is "only"
                made.append({
                    "name": f"{YOURS}{server}-{tool}{ELSEWHERE}",
                    "server": server, "tool": tool, "action": "deny",
                    "priority": 49, "reason": f"You allowed it only in "
                                              f"{', '.join(real)}."})
            made.append(rule)
        names = {f"{YOURS}{server}-{tool}{end}" for tool in tools
                 for end in ("", ELSEWHERE)}
        if not self.by_hand():
            rules = yaml.load(config.read(self.policy))["rules"]
            self._write_policy(policy_text(
                made + [r for r in rules if r["name"] not in names]))
        else:
            clash = [r.name for r in policy.rules if r.name in names]
            if clash:
                raise AtlasError(f"you have edited the policy by hand, and it "
                                 f"has {clash[0]!r} already. Change it in "
                                 f"{self.policy}")
            config.write(self.policy, _added(config.read(self.policy), made),
                         0o600)
        self._save()
        return [f"{server}/{tool}: {self.standing(server, tool)[1]}"
                for tool in tools]

    def standing(self, server: str, tool: str) -> tuple[bool, str]:
        """Whether a tool can be used at all, and in words how it stands."""
        policy = self.loaded()
        if policy is None:
            return True, "there is no policy"
        call = Call(server, "tool", tool)
        about = sorted((r for r in policy.rules if r.names(call)
                        and not r.name.startswith(KEEP)),
                       key=lambda r: -r.priority)
        if not policy.could_allow(server, "tool", tool):
            return False, about[0].reason if about else (
                "It is new since you turned the gate on. Run agentgate on "
                "again to look at it.")
        rule = about[0] if about else None
        if rule is not None and rule.when and rule.action != "deny":
            folders = sorted({v for _, kind, values in rule.when
                              if kind == "under" for v in values})
            if folders:
                return True, f"only in {', '.join(folders)}"
        return True, rule.reason if rule and rule.reason != ALLOWED else ""

    def shut(self, server: str, tool: str) -> bool:
        """Whether a rule names this tool and never lets it through."""
        policy = self.loaded()
        call = Call(server, "tool", tool)
        return policy is not None and any(
            r.names(call) and not r.name.startswith(KEEP)
            for r in policy.rules) and not policy.could_allow(
                server, "tool", tool)

    # -- the log ------------------------------------------------------------

    def entries(self) -> list[dict[str, Any]]:
        return audit.read(self.log) if self.log.exists() else []

    def start_over(self) -> Path | None:
        """Put the log aside and begin a new one."""
        return self._aside(self.log, "log", ".jsonl")

    def _aside(self, path: Path, stem: str, end: str) -> Path | None:
        if not path.exists():
            return None
        stem = f"{stem}-{datetime.now():%Y-%m-%d}"
        for n in range(1, 10_000):
            aside = self.folder / f"{stem}{f'-{n}' if n > 1 else ''}{end}"
            if not aside.exists():
                os.replace(path, aside)
                return aside
        raise AtlasError(f"there are too many files named {stem}")

    def allowable(self, entry: Mapping[str, Any]) -> str:
        """The command that would allow a blocked call, if there is one."""
        server, tool = str(entry.get("server")), str(entry.get("name"))
        if entry.get("method") != "tools/call" or str(entry.get(
                "rule", "")).startswith(KEEP) or tool not in self.known[
                    "tools"].get(server, {}):
            return ""
        return shlex.join(["agentgate", "allow", server, tool])

    # -- small things -------------------------------------------------------

    @staticmethod
    def _known_names(given: Iterable[str], there: set[str],
                     what: str) -> None:
        for name in given:
            if name not in there:
                near = difflib.get_close_matches(name, there, 1)
                raise AtlasError(
                    f"there is no {what} called {name!r}"
                    + (f". Did you mean {near[0]!r}?" if near else
                       f"; there is {', '.join(sorted(there)[:8])}"
                       if there else ""))


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _same(text: str, value: Mapping[str, Any]) -> bool:
    """Whether an entry's old text says what the entry says without the
    gate. If it does not, somebody has changed the entry since."""
    try:
        old = json.loads(config.plain_json(text))
    except ValueError:
        return False
    return {**old, "args": [str(a) for a in old.get("args") or []]} == {
        **value, "args": list(value.get("args") or [])}


def _added(text: str, rules: Sequence[Mapping[str, Any]]) -> str:
    """A policy written by hand, with rules put at the end and nothing else
    changed. If its rules are not what comes last, it is left alone."""
    lines = yaml.dump({"rules": list(rules)}).split("\n", 1)[1]
    found = text.rstrip("\n") + "\n" + lines
    try:
        before, after = Policy(text), Policy(found)
        fits = len(after.rules) == len(before.rules) + len(rules)
    except AtlasError:
        fits = False
    if not fits:
        raise AtlasError("you have edited the policy by hand, so add this to "
                         "its rules yourself:\n" + lines)
    return found


def local_time(when: str) -> str:
    """A log's time, as a clock here shows it."""
    then = datetime.fromisoformat(when).astimezone()
    today = datetime.now(timezone.utc).astimezone().date()
    return f"{then:%H:%M}" if then.date() == today else f"{then:%d %b %H:%M}"
