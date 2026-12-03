"""The policy: plain rules, evaluated in a fixed order, deny-by-default."""
from __future__ import annotations

import json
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
    6. approval threshold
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
    ) -> tuple[Decision, str]:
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
        root = workspace.resolve()
        for value in _walk_strings(args):
            if not _looks_like_path(value):
                continue
            try:
                candidate = Path(value)
                if not candidate.is_absolute():
                    candidate = root / candidate
                candidate.resolve().relative_to(root)
            except (ValueError, OSError):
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


def _looks_like_path(value: str) -> bool:
    if "\x00" in value:
        return True
    if value.startswith(("/", "\\", "~", "./", "../")):
        return True
    return bool(re.match(r"^[A-Za-z]:[\\/]", value))


def _flatten(value: Any) -> str:
    try:
        return json.dumps(value, default=str, sort_keys=True)
    except (TypeError, ValueError):
        return str(value)
