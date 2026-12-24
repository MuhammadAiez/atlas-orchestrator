"""AgentGate's policy: YAML rules, and one decision for each call.

A policy file looks like this:

    version: 1
    fail_closed: true
    default: deny
    rules:
      - name: read-the-project
        server: files
        tool: read_*
        when:
          path: {under: [/home/ada/project]}
        action: allow
        priority: 10
        reason: The agent works on this project.

A decision depends on the call and the file and nothing else. Of the rules
that match, the one with the highest ``priority`` decides. Between equals the
strictest does, and then the first by name, so the order of the file never
matters. A call that no rule matches gets ``default``, and with ``fail_closed``
that has to be ``deny``. Anything that goes wrong while deciding is a denial.

``under`` is the check for paths. The path has to be plain: no ``..``, no
``~``, nothing percent-encoded. It is then resolved, symbolic links and all,
and has to be inside one of the folders, which are resolved as well. Servers
do not agree on where a relative path starts: some take the folder they were
started in, and the official filesystem server takes its own first folder. So
one is unclear, unless ``relative_to: {files: /home/ada/project}`` says it.

A condition that cannot be decided denies the call. If a path that is not
plain only failed to match, a rule that denies a folder would miss it, and a
wider rule could let it through. For the same reason a list matches a rule
that denies if any of its items does, and one that allows if all of them do.
"""

from __future__ import annotations

import os
import re
import unicodedata
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .. import yaml
from ..errors import AtlasError

ACTIONS = ("allow", "log", "redact", "deny")        # from loose to strict
SUBJECTS = ("tool", "resource", "prompt", "request")
CONDITIONS = ("under", "one_of", "like", "hosts")
LONGEST = 100_000


class PolicyError(AtlasError):
    """The policy file says something that cannot be meant."""


class Unclear(Exception):
    """An argument that could be read in two ways. The call is denied."""


@dataclass(frozen=True)
class Call:
    """What is asked of a server: a tool, a resource, a prompt, or for the
    other methods the request itself."""

    server: str
    subject: str
    name: str
    arguments: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Decision:
    action: str
    rule: str                               # "-" where no rule matched
    reason: str

    @property
    def allowed(self) -> bool:
        return self.action != "deny"


@dataclass(frozen=True)
class Rule:
    name: str
    server: str
    subject: str
    pattern: str
    action: str
    priority: int
    reason: str
    when: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    only: tuple[str, ...] | None = None

    def names(self, call: Call) -> bool:
        """Whether the rule is about this server and subject at all."""
        crosses = self.subject != "resource"
        return (self.subject == call.subject
                and glob(self.server, call.server)
                and glob(self.pattern, call.name, crosses))

    def matches(self, call: Call, base: str | None) -> bool:
        if not self.names(call):
            return False
        if self.only is not None and not set(call.arguments) <= set(
                self.only):
            return False
        held = [self._holds(where, kind, values, _at(call.arguments, where),
                            base) for where, kind, values in self.when]
        return all(held)

    def _holds(self, where: str, kind: str, wanted: tuple[str, ...],
               found: Any, base: str | None) -> bool:
        """Whether an argument meets a condition. One that is absent does
        not, and one of a kind the condition is not about is unclear."""
        if found is None:
            return False
        items = found if isinstance(found, list) else [found]
        met = []
        #: macOS and Windows open /Keys for /keys. A rule that denies takes
        #: them as one everywhere, and one that allows never does.
        same = _folded if self.action == "deny" else str
        for item in items:
            if isinstance(item, bool) or not isinstance(item, (str, int)):
                raise Unclear(f"{where} is not text")
            if isinstance(item, str) and len(item) > LONGEST:
                raise Unclear(f"{where} is too long to check")
            text = str(item)
            if kind == "one_of":
                met.append(text in wanted)
            elif kind == "under":
                met.append(inside(text, wanted, base, same))
            elif kind == "hosts":
                met.append(_host(text) in wanted)
            else:
                if any("/" in w for w in wanted):
                    _no_climbing(text, where)
                met.append(any(glob(same(w), same(text)) for w in wanted))
        if self.action == "deny":
            return any(met)
        if any(met) and not all(met) and self.action != "allow":
            raise Unclear(f"only some of {where} is under {self.name}")
        return bool(met) and all(met)


def _folded(text: str) -> str:
    """The text without the difference between cases, or between the two ways
    in which an accented letter can be written."""
    return unicodedata.normalize("NFC", unicodedata.normalize(
        "NFC", text).casefold())


def _no_climbing(text: str, where: str) -> None:
    """``/work/../etc`` looks like something under /work, and is not."""
    if re.search(r"(?:^|[\\/])\.\.(?:[\\/]|$)|%(?:2e|2f|5c|25)", text, re.I):
        raise Unclear(f"{where} holds .. or an encoded character")


def _at(arguments: Mapping[str, Any], where: str) -> Any:
    found: Any = arguments
    for part in where.split("."):
        if not isinstance(found, Mapping) or part not in found:
            return None
        found = found[part]
    return found


def _host(url: str) -> str:
    """The host of an http or https address."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").rstrip(".").lower()
    except ValueError:
        host = ""
    if (not host or re.search(r"[\s\\\x00-\x1f]", url) or "@" in parts.netloc
            or parts.scheme not in ("http", "https")
            or not re.fullmatch(r"[a-z0-9.:-]+", host)):
        raise Unclear("an address is not a plain http or https one")
    return host


def glob(pattern: str, text: str, crosses: bool = True) -> bool:
    """``*`` is any run of characters and ``?`` is one. Unless it
    ``crosses``, ``*`` stops at a slash and ``**`` does not. Takes time in
    proportion to the lengths multiplied, whatever the pattern."""
    if crosses and "?" not in pattern:      # the usual kind, and quicker
        first, *rest = pattern.split("*")
        if not rest:
            return text == pattern
        *middle, last = rest
        if len(text) < len(first) + len(last) or not (
                text.startswith(first) and text.endswith(last)):
            return False
        at, end = len(first), len(text) - len(last)
        for part in middle:                 # the earliest place is as good
            at = text.find(part, at, end)
            if at < 0:
                return False
            at += len(part)
        return True
    parts: list[str] = re.findall(r"\*\*|\*|\?|[^*?]", pattern)
    reached = [True] + [False] * len(text)
    for part in parts:
        if part in ("*", "**"):
            wide = crosses or part == "**"
            now = list(reached)
            for n, char in enumerate(text):
                if now[n] and (wide or char != "/"):
                    now[n + 1] = True
        else:
            now = [False] * (len(text) + 1)
            for n, char in enumerate(text):
                if reached[n] and (char == part or part == "?" and (
                        crosses or char != "/")):
                    now[n + 1] = True
        if not any(now):
            return False
        reached = now
    return reached[-1]


#: On Windows these are other ways to name a file: a stream, a device, a
#: share, a short name. A colon may stand after the drive letter alone.
_WINDOWS = re.compile(r"^(?![A-Za-z]:[\\/])[^:]*:|^.+:.*:|^[\\/]{2}|~\d"
                      r"|[. ](?:[\\/]|$)|[<>|\"*?]")


def inside(path: str, roots: Iterable[str], base: str | None,
           same: Callable[[str], str] = str) -> bool:
    """Whether a path is within one of the folders. One that a server might
    read differently is unclear."""
    if not path or re.search(r"[\x00-\x1f\x7f]", path):
        raise Unclear("a path is empty or holds a control character")
    if path.lower().startswith("file:"):
        parts = urllib.parse.urlsplit(path)
        if parts.netloc not in ("", "localhost") or parts.query \
                or parts.fragment:
            raise Unclear("a file: address names a host or a fragment")
        path = parts.path
        if os.name == "nt":
            path = path.lstrip("/")
    if (re.search(r"%[0-9A-Fa-f]{2}", path) or path.startswith("~")
            or ".." in re.split(r"[\\/]", path)):
        raise Unclear("a path holds .., ~ or a percent-encoded character")
    if os.name == "nt" and _WINDOWS.search(path):
        raise Unclear("a path is written in a way only Windows has")
    folders = [os.path.expanduser(root) for root in roots]
    if base is None and not all(map(os.path.isabs, [path, *folders])):
        raise Unclear("a path is relative, and relative_to does not say to "
                      "what")
    try:
        real = Path(same(os.path.realpath(os.path.join(base or "", path))))
        for folder in folders:
            root = Path(same(os.path.realpath(os.path.join(
                base or "", folder))))
            if real == root or root in real.parents:
                return True
    except (OSError, ValueError):
        raise Unclear("a path cannot be resolved") from None
    return False


class Policy:
    """A policy file, held to its shape when it is loaded."""

    def __init__(self, text: str, cwd: str | os.PathLike[str] = "."):
        self.cwd = os.path.abspath(cwd)
        try:
            found = yaml.load(text)
        except yaml.YamlError as exc:
            raise PolicyError(f"the policy {exc}") from None
        _keys("the policy", found, {"version", "rules"},
              {"fail_closed", "default", "limits", "relative_to", "tests"})
        if found["version"] != 1:
            raise PolicyError("the policy: version should be 1")
        self.fail_closed = found.get("fail_closed", True)
        self.default = found.get("default", "deny")
        if not isinstance(self.fail_closed, bool):
            raise PolicyError("the policy: fail_closed should be true or "
                              "false")
        if self.default not in ("deny", "allow"):
            raise PolicyError("the policy: default should be deny or allow")
        if self.fail_closed and self.default != "deny":
            raise PolicyError("the policy: default is allow, which fails "
                              "open. Say fail_closed: false as well, if that "
                              "is meant")
        self.limits = {"max_bytes": 4 * 1024 * 1024, "frame_seconds": 10,
                       "reply_seconds": 120}
        given = found.get("limits") or {}
        _keys("limits", given, set(), set(self.limits))
        for name, value in given.items():
            if not isinstance(value, int) or isinstance(value, bool) \
                    or value < 1:
                raise PolicyError(f"limits: {name} should be a whole number "
                                  f"above 0")
        self.limits.update(given)
        given = found.get("relative_to") or {}
        if not isinstance(given, dict) or not all(
                isinstance(v, str) for v in given.values()):
            raise PolicyError("the policy: relative_to should name a folder "
                              "for each server")
        self.relative_to = {
            str(server): os.path.join(self.cwd, os.path.expanduser(folder))
            for server, folder in given.items()}
        if not isinstance(found["rules"], list):
            raise PolicyError("the policy: rules should be a list")
        self.rules = tuple(_rule(n, r) for n, r in enumerate(
            found["rules"], 1))
        names = [r.name for r in self.rules]
        for name in names:
            if names.count(name) > 1:
                raise PolicyError(f"two rules are named {name!r}")
        self.tests = found.get("tests") or []

    def decide(self, call: Call) -> Decision:
        """The one decision for a call. It never raises."""
        try:
            if call.subject == "resource":
                _no_climbing(call.name, "the address")
            base = self.relative_to.get(call.server)
            found = [r for r in self.rules if r.matches(call, base)]
            if not found:
                return Decision(self.default, "-", "no rule allows it"
                                if self.default == "deny" else
                                "no rule is about it, and the policy is open")
            rule = min(found, key=lambda r: (
                -r.priority, -ACTIONS.index(r.action), r.name))
            return Decision(rule.action, rule.name, rule.reason)
        except Unclear as exc:
            return Decision("deny", "-", f"it is unclear: {exc}")
        except Exception as exc:  # noqa: BLE001 - in doubt, deny
            return Decision("deny", "-", f"the policy could not be applied: "
                                         f"{type(exc).__name__}")

    def could_allow(self, server: str, subject: str, name: str) -> bool:
        """Whether some arguments exist that might be let through. A tool for
        which there are none need not be shown."""
        call = Call(server, subject, name)
        about = [r for r in self.rules if r.names(call)]
        sure = [r.priority for r in about if r.action == "deny"
                and not r.when and r.only is None]
        least = max(sure, default=None)
        if any(r.action != "deny" and (least is None or r.priority > least)
               for r in about):
            return True
        return self.default == "allow" and least is None


def _keys(where: str, given: Any, needed: set[str],
          optional: set[str]) -> None:
    if not isinstance(given, dict):
        raise PolicyError(f"{where} should be a mapping")
    for key in given:
        if key not in needed | optional:
            raise PolicyError(f"{where} has an unknown key {key!r}; it takes "
                              f"{', '.join(sorted(needed | optional))}")
    for key in sorted(needed):
        if key not in given:
            raise PolicyError(f"{where} needs {key!r}")


def _rule(n: int, given: Any) -> Rule:
    where = f"rule {n}"
    _keys(where, given, {"name", "action", "reason"},
          {"server", "priority", "when", "only", *SUBJECTS})
    for key in ("name", "action", "reason"):
        if not isinstance(given[key], str) or not given[key].strip():
            raise PolicyError(f"{where}: {key} should be text")
    where = f"rule {given['name']!r}"
    if given["action"] not in ACTIONS:
        raise PolicyError(f"{where}: action should be one of "
                          f"{', '.join(ACTIONS)}")
    subjects = [s for s in SUBJECTS if s in given]
    if len(subjects) != 1:
        raise PolicyError(f"{where} should name one of "
                          f"{', '.join(SUBJECTS)}")
    server, pattern = given.get("server", "*"), given[subjects[0]]
    for value in (server, pattern):
        if not isinstance(value, str) or not value:
            raise PolicyError(f"{where}: server and {subjects[0]} should be "
                              f"text")
    priority = given.get("priority", 0)
    if not isinstance(priority, int) or isinstance(priority, bool):
        raise PolicyError(f"{where}: priority should be a whole number")
    only = given.get("only")
    if only is not None and (not isinstance(only, list) or not all(
            isinstance(o, str) for o in only)):
        raise PolicyError(f"{where}: only should be a list of argument names")
    conditions = []
    when = given.get("when") or {}
    if not isinstance(when, dict):
        raise PolicyError(f"{where}: when should be a mapping")
    for argument, wanted in when.items():
        if not isinstance(wanted, dict) or not wanted:
            raise PolicyError(f"{where}: {argument} should have one of "
                              f"{', '.join(CONDITIONS)}")
        for kind, values in wanted.items():
            if kind not in CONDITIONS:
                raise PolicyError(f"{where}: there is no condition {kind!r}; "
                                  f"there is {', '.join(CONDITIONS)}")
            values = values if isinstance(values, list) else [values]
            if not values or not all(isinstance(v, (str, int)) and not
                                     isinstance(v, bool) for v in values):
                raise PolicyError(f"{where}: {argument} {kind} should be "
                                  f"text, or a list of it")
            texts = tuple(str(v) for v in values)
            conditions.append((str(argument), kind, tuple(
                t.rstrip(".").lower() for t in texts)
                if kind == "hosts" else texts))
    return Rule(given["name"], server, subjects[0], pattern, given["action"],
                priority, given["reason"], tuple(conditions),
                tuple(only) if only is not None else None)


# ---------------------------------------------------------------------------
# Golden cases
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Case:
    """One call whose decision is written down."""

    call: Call
    expect: str
    rule: str | None


def cases(given: Any) -> list[Case]:
    found = []
    if not isinstance(given, list):
        raise PolicyError("tests should be a list")
    for n, entry in enumerate(given, 1):
        where = f"test {n}"
        _keys(where, entry, {"server", "expect"},
              {"arguments", "rule", *SUBJECTS})
        subjects = [s for s in SUBJECTS if s in entry]
        if len(subjects) != 1:
            raise PolicyError(f"{where} should name one of "
                              f"{', '.join(SUBJECTS)}")
        if entry["expect"] not in ACTIONS:
            raise PolicyError(f"{where}: expect should be one of "
                              f"{', '.join(ACTIONS)}")
        found.append(Case(Call(str(entry["server"]), subjects[0],
                               str(entry[subjects[0]]),
                               entry.get("arguments") or {}),
                          entry["expect"], entry.get("rule")))
    return found


@dataclass(frozen=True)
class Outcome:
    case: Case
    decision: Decision
    passed: bool


def run_cases(policy: Policy, given: Any) -> tuple[list[Outcome], list[str]]:
    """Each case's outcome, and the rules that no case reached.

    Each is decided again with the rules in reverse, so that a decision which
    hangs on their order cannot be written down as right.
    """
    turned = object.__new__(Policy)
    turned.__dict__.update(policy.__dict__, rules=policy.rules[::-1])
    outcomes, reached = [], set()
    for case in cases(given):
        decision = policy.decide(case.call)
        reached.add(decision.rule)
        outcomes.append(Outcome(case, decision, (
            decision.action == case.expect
            and case.rule in (None, decision.rule)
            and turned.decide(case.call) == decision)))
    return outcomes, [r.name for r in policy.rules if r.name not in reached]
