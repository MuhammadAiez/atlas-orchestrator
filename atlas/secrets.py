"""Credentials belong in the environment. This checks that they are.

Five catalogued systems state the same rule in nearly the same words -
``aion-end-to-end-ai-system``, ``real-time-agent-source-allocation-pipeline``,
``scalable-economy-ai-agent``, ``spim-agent-hub`` and
``urdu-learning-multi-agent-platform``: the key is read from the environment
or a ``.env.example`` template, never embedded in code. That is the most
repeated governance rule in the whole catalogue, and the only one that is
worth checking against somebody else's repository as well as this one.

    from atlas import secrets

    findings = secrets.scan_path("my_system.py")
    secrets.assert_clean("my_system.py")      # raises on a finding

Two kinds of finding:

``provider``
    A literal carrying a known provider's prefix - an OpenAI ``sk-``, a Slack
    ``xoxb-``, an AWS ``AKIA``, and so on - at a plausible length.

``assignment``
    A name containing *key*, *token*, *secret*, *password* or *credential*
    assigned a long string literal.

Analysis is over the AST, not a regex sweep of the text, because the
interesting distinction is syntactic. ``api_key_env = "OPENAI_API_KEY"``
names a variable; ``api_key = "sk-..."`` carries a value. A regex sees two
strings near the word *key*; the AST sees which one is a secret. Anything
interpolated - an f-string, a ``.format``, a concatenation - is not a literal
and is not reported, because the value is not in the file.

What this does not do: find a credential in a non-Python file, in a committed
``.env``, in git history, or in a base64 blob. A clean result means no
credential is embedded in the Python it read. It is not a certificate that a
repository has never contained one.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

__all__ = ["Finding", "PROVIDER_PREFIXES", "assert_clean", "scan_package",
           "scan_path", "scan_text"]

#: Prefix -> the shortest total length that is plausibly a real key. Short
#: enough to catch a truncated paste, long enough that a mention of the
#: prefix in prose or a test name does not trip it.
PROVIDER_PREFIXES: dict[str, int] = {
    "sk-ant-": 24, "sk-proj-": 24, "sk-": 20,
    "gsk_": 20, "ghp_": 36, "github_pat_": 40, "glpat-": 20,
    "xoxb-": 24, "xoxp-": 24, "xapp-": 24,
    "AKIA": 20, "ASIA": 20, "AIza": 35,
    "hf_": 20, "pplx-": 24, "r8_": 20, "dop_v1_": 24,
    "SG.": 24, "shpat_": 32, "shpss_": 32, "npm_": 36,
}

_SENSITIVE_NAME = re.compile(
    r"(?:^|_)(?:api_?key|key|token|secret|password|passwd|pwd|credential|"
    r"credentials|auth|bearer|access_?key|private_?key)(?:$|_)", re.I)

#: Names that hold the *name* of a variable, not its value.
_NAME_OF_A_NAME = re.compile(r"(?:_env|_envvar|_var|_name|_header|_field|_prefix"
                             r"|_key_env|_setting|_param)$", re.I)

#: A value that is plainly not a credential.
_PLACEHOLDERS = {
    "", "-", "none", "null", "changeme", "change-me", "replace-me", "redacted",
    "proxy-injected", "your-api-key", "your-key-here", "your_api_key",
    "xxx", "xxxx", "xxxxxxxx", "todo", "fixme", "dummy", "fake", "test",
    "example", "placeholder", "secret", "password", "token", "api-key",
    "api_key", "<key>", "...", "***",
}

#: A value that looks like the name of an environment variable rather than a
#: secret: upper snake case, which no provider issues as a key.
_ENV_VAR_SHAPED = re.compile(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*$")

MIN_ASSIGNED_LENGTH = 16


@dataclass(frozen=True)
class Finding:
    """One embedded credential, and enough to find it without quoting it."""

    origin: str
    line: int
    kind: str          # "provider" | "assignment"
    name: str
    detail: str

    def __str__(self) -> str:
        return f"{self.origin}:{self.line}: {self.kind} ({self.name}): {self.detail}"


#: What may precede a prefix without it still counting as the start of a
#: token. Deliberately excludes the dot, so "MSG." is a boundary.
_KEY_CHARS = r"[A-Za-z0-9_\-]"

#: What a key's body is made of after its prefix. Includes the dot, because
#: SendGrid issues "SG.<id>.<secret>" and the middle dot is part of the key.
_KEY_BODY = r"[A-Za-z0-9_\-.]"

#: Longest prefixes first, so ``sk-ant-`` is reported rather than ``sk-``.
_PREFIX_PATTERNS = [
    # The lookbehind is load-bearing. Without it "sk-" matches inside
    # "risk-management-framework-v2" and the scanner cries wolf on ordinary
    # prose. A real key's prefix always starts a token.
    (prefix, minimum,
     re.compile(r"(?<!" + _KEY_CHARS + r")" + re.escape(prefix)
                + _KEY_BODY + r"*"))
    for prefix, minimum in sorted(PROVIDER_PREFIXES.items(),
                                  key=lambda kv: -len(kv[0]))
]


def _provider_hit(value: str) -> str | None:
    """The provider prefix of a key embedded anywhere in ``value``.

    Anywhere, not just at the start: a pasted ``Authorization`` header puts
    the key after ``Bearer ``, and that is exactly the paste worth catching.
    """
    for prefix, minimum, pattern in _PREFIX_PATTERNS:
        for match in pattern.finditer(value):
            if len(match.group(0)) >= minimum:
                return prefix
    return None


def _looks_like_a_secret(value: str) -> bool:
    if len(value) < MIN_ASSIGNED_LENGTH:
        return False
    if value.strip().lower() in _PLACEHOLDERS:
        return False
    if _ENV_VAR_SHAPED.match(value):
        return False
    # A path, a URL or a sentence is not a key.
    if value.startswith(("/", "./", "~/", "http://", "https://")):
        return False
    if " " in value.strip():
        return False
    # A single repeated character is a placeholder however long it is.
    if len(set(value)) <= 2:
        return False
    # A dotted path of identifiers is a module or setting name, not a key:
    # "atlas.secrets.environment.backend". Keys that legitimately contain
    # dots - SendGrid's SG.x.y - are caught by the provider rule regardless
    # of this one, so nothing is lost by excluding them here.
    parts = value.split(".")
    if len(parts) > 1 and all(part.isidentifier() for part in parts):
        return False
    return True


def _targets(node: ast.AST) -> Iterator[str]:
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Name):
                yield target.id
            elif isinstance(target, ast.Attribute):
                yield target.attr
            elif isinstance(target, (ast.Tuple, ast.List)):
                for element in target.elts:
                    if isinstance(element, ast.Name):
                        yield element.id
    elif isinstance(node, ast.AnnAssign):
        if isinstance(node.target, ast.Name):
            yield node.target.id
        elif isinstance(node.target, ast.Attribute):
            yield node.target.attr


def scan_text(text: str, origin: str = "<string>") -> list[Finding]:
    """Findings in one piece of Python source."""
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return [Finding(origin, exc.lineno or 0, "unparsed", "-",
                        f"could not be parsed: {exc.msg}")]

    findings: list[Finding] = []
    seen: set[tuple[int, str]] = set()

    def report(line: int, kind: str, name: str, detail: str) -> None:
        if (line, name) in seen:
            return
        seen.add((line, name))
        findings.append(Finding(origin, line, kind, name, detail))

    # Pass 1: any literal anywhere carrying a provider's prefix. This runs
    # first and claims its line, so a key that is *both* prefixed and
    # assigned to a sensitive name is reported once, as the specific
    # diagnosis. Reporting it twice would mean `assert_clean` announced two
    # credentials where a reader can see one.
    provider_lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            prefix = _provider_hit(node.value)
            if prefix is not None:
                provider_lines.add(node.lineno)
                report(node.lineno, "provider", prefix,
                       f"a string literal carries the {prefix!r} prefix and is "
                       f"{len(node.value)} characters long")

    # Pass 2: a sensitively named target assigned a long literal.
    for node in ast.walk(tree):
        if getattr(node, "lineno", None) in provider_lines:
            continue

        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            value = node.value
            if not (isinstance(value, ast.Constant) and isinstance(value.value, str)):
                continue        # interpolated or computed: the value is not here
            for name in _targets(node):
                if _NAME_OF_A_NAME.search(name):
                    continue    # holds the name of a variable, not a value
                if not _SENSITIVE_NAME.search(name):
                    continue
                if _looks_like_a_secret(value.value):
                    report(node.lineno, "assignment", name,
                           f"assigned a {len(value.value)}-character string "
                           f"literal; read it from the environment instead")

        # ...and a sensitively named keyword argument given a long literal.
        if isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg is None:
                    continue
                if _NAME_OF_A_NAME.search(keyword.arg):
                    continue
                if not _SENSITIVE_NAME.search(keyword.arg):
                    continue
                argument = keyword.value
                if (isinstance(argument, ast.Constant)
                        and isinstance(argument.value, str)
                        and _looks_like_a_secret(argument.value)):
                    report(keyword.value.lineno, "assignment", keyword.arg,
                           f"passed a {len(argument.value)}-character string "
                           f"literal; read it from the environment instead")

    return sorted(findings, key=lambda f: (f.line, f.name))


def scan_path(path: Path | str) -> list[Finding]:
    """Findings in one ``.py`` file, or every ``.py`` file under a directory."""
    root = Path(path)
    if root.is_file():
        return scan_text(root.read_text(encoding="utf-8", errors="replace"), str(root))
    findings: list[Finding] = []
    for file in sorted(root.rglob("*.py")):
        if "__pycache__" in file.parts:
            continue
        findings.extend(
            scan_text(file.read_text(encoding="utf-8", errors="replace"), str(file)))
    return findings


def scan_package() -> list[Finding]:
    """Findings in this installed copy of ``atlas`` itself."""
    return scan_path(Path(__file__).resolve().parent)


def assert_clean(path: Path | str | None = None,
                 ignore: Iterable[str] = ()) -> None:
    """Raise if any credential is embedded. ``None`` scans ``atlas`` itself."""
    findings = scan_package() if path is None else scan_path(path)
    skip = set(ignore)
    remaining = [f for f in findings if f.origin not in skip]
    if remaining:
        listing = "\n  ".join(str(f) for f in remaining)
        raise AssertionError(
            f"{len(remaining)} embedded credential(s) found:\n  {listing}")
