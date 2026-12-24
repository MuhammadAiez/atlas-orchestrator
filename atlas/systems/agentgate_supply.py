"""AgentGate's own supply chain: what a release has to pass.

``audit`` reads a Python project's build files and says what is loose in
them: a dependency or a build tool without an exact version, a GitHub Action
named by a tag that its owner can move, a workflow with more rights than it
needs, no Dependabot to propose updates to all of that, or an upload that is
not signed. ``release`` refuses to go on from any of them. It writes an SBOM
and the SHA-256 of each file, and ``verify`` checks files against those.

This project's publish workflow runs it before each upload. The signature on
the checksums is made there, by GitHub and PyPI for that workflow and with no
key to keep, and ``gh attestation verify`` or ``pypi-attestations`` checks it.
This module does not check signatures.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import uuid
from pathlib import Path
from typing import Any, Iterator

from .. import yaml
from ..errors import AtlasError, Refusal

SYSTEMS = ("ubuntu", "windows", "macos")
SUMS = "SHA256SUMS"
SBOM = "sbom.cdx.json"


class Loose(Refusal):
    """The project is not fit to release."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("; ".join(problems))


# ---------------------------------------------------------------------------
# pyproject.toml. Python 3.10 has no TOML reader, so this reads what it needs.
# ---------------------------------------------------------------------------

def _table(text: str, header: str) -> str:
    found = re.search(rf"(?ms)^\[{re.escape(header)}\]\s*$(.*?)(?=^\[|\Z)",
                      text)
    return found.group(1) if found else ""


def _lists(table: str, only: str = "") -> dict[str, list[str]]:
    """Each ``name = ["...", ...]`` in a table, or the one that is asked
    for."""
    found = {}
    for match in re.finditer(r"(?m)^([\w-]+)\s*=\s*(\[)", table):
        if only and match.group(1) != only:
            continue
        depth, end = 0, match.start(2)
        for token in re.finditer(r'"(?:[^"\\]|\\.)*"|\'[^\']*\'|#[^\n]*|[\[\]]',
                                 table[end:]):
            depth += {"[": 1, "]": -1}.get(token.group(), 0)
            if depth == 0:
                body = re.sub(r"(?m)#[^\n\"']*$", "",
                              table[end:end + token.end()])
                try:
                    value = ast.literal_eval(body)
                except (ValueError, SyntaxError):
                    raise AtlasError(f"pyproject.toml: cannot read "
                                     f"{match.group(1)}") from None
                if all(isinstance(v, str) for v in value):
                    found[match.group(1)] = value
                break
    return found


def _field(table: str, name: str) -> str:
    found = re.search(rf'(?m)^{name}\s*=\s*"([^"]*)"', table)
    return found.group(1) if found else ""


def requirements(root: Path) -> dict[str, list[str]]:
    """Everything the project installs: to run, to build, and as extras."""
    text = (root / "pyproject.toml").read_text(encoding="utf-8")
    project = _table(text, "project")
    if "dependencies" in _lists(project, "dynamic").get("dynamic", []):
        raise AtlasError("pyproject.toml: its dependencies are worked out "
                         "when it is built, so they cannot be read")
    found = {"to build": _lists(_table(text, "build-system"),
                                "requires").get("requires", []),
             "to run": _lists(project, "dependencies").get("dependencies",
                                                           [])}
    for name, wanted in _lists(_table(
            text, "project.optional-dependencies")).items():
        found[f"for {name}"] = wanted
    return found


# ---------------------------------------------------------------------------
# The audit
# ---------------------------------------------------------------------------

def _workflows(root: Path) -> dict[str, dict[str, Any]]:
    folder = root / ".github" / "workflows"
    found = {}
    for path in sorted([*folder.glob("*.yml"), *folder.glob("*.yaml")]):
        try:
            value = yaml.load(path.read_text(encoding="utf-8"))
        except yaml.YamlError as exc:
            raise AtlasError(f"{path.name} {exc}") from None
        found[path.name] = value if isinstance(value, dict) else {}
    return found


def _steps(workflow: dict[str, Any]) -> Iterator[tuple[dict[str, Any],
                                                       dict[str, Any]]]:
    for job in (workflow.get("jobs") or {}).values():
        for step in job.get("steps") or []:
            yield job, step


def _signs(job: dict[str, Any], step: dict[str, Any]) -> bool:
    """Whether a step puts a signature on what it is given."""
    uses, given = str(step.get("uses", "")), step.get("with") or {}
    rights = job.get("permissions") or {}
    if not isinstance(rights, dict) or rights.get("id-token") != "write":
        return False
    if uses.startswith("pypa/gh-action-pypi-publish@"):
        return given.get("attestations", True) is True
    return uses.startswith("actions/attest")


def platforms(root: Path) -> set[str]:
    """The systems whose name is in a job that runs the tests."""
    found: set[str] = set()
    for workflow in _workflows(root).values():
        for job, step in _steps(workflow):
            if "unittest" not in str(step.get("run", "")):
                continue
            matrix = (job.get("strategy") or {}).get("matrix") or {}
            for runner in [job.get("runs-on"), *(matrix.get("os") or [])]:
                found |= {s for s in SYSTEMS if str(runner).startswith(s)}
    return found


def audit(root: Path) -> list[str]:
    """What is loose in a project's supply chain. Empty means nothing."""
    found = []
    for purpose, wanted in requirements(root).items():
        for requirement in wanted:
            if not re.fullmatch(r"[\w.-]+(\[[\w,.-]+\])?==[\w.!+]+(\s*;.*)?",
                                requirement):
                found.append(f"{requirement!r}, {purpose}, has no exact "
                             f"version")
    workflows = _workflows(root)
    if not workflows:
        found.append("there is no workflow, so nothing is tested or signed")
    signed = False
    for name, workflow in workflows.items():
        if "permissions" not in workflow:
            found.append(f"{name} does not limit its permissions")
        for job, step in _steps(workflow):
            uses, run = str(step.get("uses", "")), str(step.get("run", ""))
            if uses and not uses.startswith("./") and not re.search(
                    r"@[0-9a-f]{40}$", uses):
                found.append(f"{name} uses {uses}, which can be moved; name "
                             f"a commit")
            for line in run.splitlines():
                if re.search(r"\bpip3? install\b", line) \
                        and "--require-hashes" not in line \
                        and not re.search(r"install (-e )?\.($|\s)", line):
                    found.append(f"{name} installs without hashes: "
                                 f"{line.strip()[:60]}")
                if re.search(r"(curl|wget)[^|]*\|\s*(ba|z)?sh", line):
                    found.append(f"{name} runs what it downloads")
            signed = signed or _signs(job, step)
    if workflows and not signed:
        found.append("no workflow signs what it releases")
    try:
        updates = yaml.load((root / ".github" / "dependabot.yml").read_text(
            encoding="utf-8")).get("updates") or []
    except FileNotFoundError:
        updates = []
    watched = {u.get("package-ecosystem") for u in updates}
    for ecosystem in ("github-actions", "pip"):
        if ecosystem not in watched:
            found.append(f"Dependabot does not watch {ecosystem}")
    return found


# ---------------------------------------------------------------------------
# The release
# ---------------------------------------------------------------------------

def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sbom(root: Path, dist: Path) -> dict[str, Any]:
    """The bill of materials, as CycloneDX 1.5: the release's files, and what
    it needs to run. The same files give the same document."""
    text = (root / "pyproject.toml").read_text(encoding="utf-8")
    project = _table(text, "project")
    name, version = _field(project, "name"), _field(project, "version")
    ref = f"pkg:pypi/{name}@{version}"
    files = [p for p in sorted(dist.iterdir()) if p.is_file()]
    needs = [r.split("==") for r in requirements(root)["to run"]]
    components = [{"type": "file", "bom-ref": p.name, "name": p.name,
                   "hashes": [{"alg": "SHA-256", "content": digest(p)}]}
                  for p in files]
    components += [{"type": "library", "bom-ref": f"pkg:pypi/{n}@{v}",
                    "name": n, "version": v, "purl": f"pkg:pypi/{n}@{v}"}
                   for n, v in needs]
    seed = json.dumps([ref, components], sort_keys=True)
    return {
        "$schema": "http://cyclonedx.org/schema/bom-1.5.schema.json",
        "bomFormat": "CycloneDX", "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, seed)}",
        "version": 1,
        "metadata": {"component": {
            "type": "library", "bom-ref": ref, "name": name,
            "version": version, "purl": ref,
            "licenses": [{"license": {"id": _field(project, "license")}}]}},
        "components": components,
        "dependencies": [{"ref": ref, "dependsOn": [
            f"pkg:pypi/{n}@{v}" for n, v in needs]}]}


def release(root: Path, dist: Path, out: Path) -> list[Path]:
    """Write the SBOM and checksums of a release that passes the audit."""
    problems = audit(root)
    if problems:
        raise Loose(problems)
    files = [p for p in sorted(dist.iterdir()) if p.is_file()]
    if not files:
        raise AtlasError(f"there is nothing to release in {dist}")
    out.mkdir(parents=True, exist_ok=True)
    bill = out / SBOM
    bill.write_text(json.dumps(sbom(root, dist), indent=2) + "\n",
                    encoding="utf-8", newline="\n")
    sums = out / SUMS
    sums.write_text("".join(f"{digest(p)}  {p.name}\n"
                            for p in [*files, bill]),
                    encoding="utf-8", newline="\n")
    return [bill, sums]


def verify(sums: Path, *folders: Path) -> int:
    """Check every file named in SHA256SUMS. How many there were."""
    count = 0
    for line in sums.read_text(encoding="utf-8").splitlines():
        found = re.fullmatch(r"([0-9a-f]{64})  ([^/\\]+)", line)
        if found is None:
            raise Refusal(f"{sums.name} has a line that is not a checksum")
        path = next((f / found.group(2) for f in folders
                     if (f / found.group(2)).is_file()), None)
        if path is None:
            raise Refusal(f"{found.group(2)} is missing")
        if digest(path) != found.group(1):
            raise Refusal(f"{found.group(2)} is not the file that was "
                          f"released")
        count += 1
    if not count:
        raise Refusal(f"{sums.name} names no file")
    return count
