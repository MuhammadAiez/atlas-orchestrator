"""The policy: plain rules, evaluated in a fixed order, deny-by-default."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from .model import Decision, Risk


@dataclass(frozen=True)
class Policy:
    """Rules about what may run, and what needs a human first.

    Evaluation order matters and is deliberate:

    1. explicit deny prefixes
    2. explicit deny patterns (regex over the arguments)
    3. risk ceiling
    4. filesystem containment
    5. allow list (if set, everything else is denied)
    6. approval threshold, or an action that asks for approval outright

    Approval is last on purpose: a human cannot approve past the denylist, the
    ceiling, or the workspace boundary. Those are refusals, not questions.
    """

    risk_ceiling: Risk = Risk.HIGH
    approval_at: Risk = Risk.HIGH
    allow_prefixes: tuple[str, ...] = ()
    deny_prefixes: tuple[str, ...] = ()
    deny_patterns: tuple[str, ...] = ()
    workspace: Path | None = None
    allow_outside_workspace: bool = False
    _compiled: tuple[re.Pattern[str], ...] = field(default=(), repr=False, compare=False)

    def __post_init__(self) -> None:
        compiled = tuple(re.compile(p, re.IGNORECASE) for p in self.deny_patterns)
        object.__setattr__(self, "_compiled", compiled)
        # Accept a string for the workspace, which is what callers naturally
        # write. Without this, containment raised AttributeError on the first
        # path-shaped argument it saw.
        if self.workspace is not None and not isinstance(self.workspace, Path):
            object.__setattr__(self, "workspace", Path(self.workspace))

    @classmethod
    def permissive(cls) -> "Policy":
        """Only for local experiments. Deny-by-default is the real default."""
        return cls(risk_ceiling=Risk.CRITICAL, approval_at=Risk.CRITICAL)

    def evaluate(
        self,
        action: str,
        risk: Risk,
        args: Mapping[str, Any] | None = None,
        workspace: Path | None = None,
        requires_approval: bool = False,
    ) -> tuple[Decision, str]:
        """Judge one action.

        ``requires_approval`` is the action saying "ask a human whatever my risk
        level is" - a tool registered with ``needs_approval=True``. It is a
        separate axis from ``risk``: risk says how dangerous the action is and
        is measured against the ceiling, approval says who must agree to it.
        Folding the second into the first would make a tool that wants a prompt
        indistinguishable from one that is too dangerous to run at all.
        """
        args = args or {}

        for prefix in self.deny_prefixes:
            if _matches(action, prefix):
                return Decision.DENY, f"action {action!r} is on the deny list"

        blob = _flatten(args)
        for rx in self._compiled:
            if rx.search(blob):
                return Decision.DENY, f"arguments matched denied pattern {rx.pattern!r}"

        if risk > self.risk_ceiling:
            return (
                Decision.DENY,
                f"risk {risk.value} exceeds ceiling {self.risk_ceiling.value}",
            )

        outside = self._paths_outside_workspace(args, workspace or self.workspace)
        if outside and not self.allow_outside_workspace:
            return Decision.DENY, f"path outside workspace: {outside}"

        if self.allow_prefixes:
            allowed = any(_matches(action, p) for p in self.allow_prefixes)
            if not allowed:
                return Decision.DENY, f"action {action!r} is not in the allow list"

        if requires_approval:
            return (
                Decision.REQUIRE_APPROVAL,
                f"action {action!r} always requires approval",
            )

        if risk >= self.approval_at:
            return (
                Decision.REQUIRE_APPROVAL,
                f"risk {risk.value} requires approval",
            )

        return Decision.ALLOW, "within policy"

    @staticmethod
    def _paths_outside_workspace(
        args: Mapping[str, Any], workspace: Path | None
    ) -> str | None:
        if workspace is None:
            return None
        root = _root_of(workspace)
        for value in _walk_strings(args):
            if not _looks_like_path(value):
                continue
            if _escapes(root, value):
                return value
        return None


def _matches(action: str, prefix: str) -> bool:
    """Prefix match on namespace or name boundaries, not raw substrings.

    So "count" matches "count", "count.words" and "count_words" - but never
    "counterfeit".
    """
    if action == prefix:
        return True
    return any(action.startswith(prefix + sep) for sep in (".", "_", "-", "/"))


def _walk_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _walk_strings(item)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            yield from _walk_strings(item)


def _root_of(workspace: Path | str) -> Path:
    """The containment root, as an absolute path, resolving symlinks if it exists."""
    root = Path(workspace).expanduser()
    try:
        return root.resolve()
    except OSError:  # pragma: no cover - unresolvable root
        return Path(os.path.normpath(str(root.absolute())))


def _looks_like_path(value: str) -> bool:
    """True when a string could denote a filesystem location.

    Deliberately wider than it needs to be: anything that *could* reach outside
    the root must be examined. A string with no separator and no parent segment
    cannot escape a root it is joined to, so ordinary prose is skipped.
    """
    if not value:
        return False
    if "\x00" in value:
        return True
    if value.startswith(("/", "\\", "~")):
        return True
    if re.match(r"^[A-Za-z]:[\\/]", value):
        return True
    if any(sep in value for sep in ("/", "\\")):
        return True
    return any(part == ".." for part in re.split(r"[\\/]", value))


def _escapes(root: Path, value: str) -> bool:
    """Whether ``value``, read as a path, lands outside ``root``.

    The verdict is lexical first - ``..`` segments are collapsed with
    ``normpath`` rather than trusted to a prefix test - so traversal buried
    inside an otherwise relative path (``notes/../../../etc/passwd``) is caught
    whether or not the path exists. Symlinks are then followed where the path is
    real, since a link inside the root may still point out of it.
    """
    if "\x00" in value:
        return True

    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate

    lexical = Path(os.path.normpath(str(candidate)))
    if not lexical.is_relative_to(root):
        return True

    try:
        real = lexical.resolve()
    except (OSError, ValueError):
        # Lexically contained and we cannot learn more (an over-long or
        # otherwise unresolvable name). Do not manufacture a denial.
        return False
    return not real.is_relative_to(root)


def _flatten(value: Any) -> str:
    try:
        return json.dumps(value, default=str, sort_keys=True)
    except (TypeError, ValueError):
        return str(value)
