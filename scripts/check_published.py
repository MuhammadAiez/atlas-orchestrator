#!/usr/bin/env python3
"""Check CHANGELOG.md against PyPI - the one claim no unit test can make.

Every figure test in ``tests/`` compares the repository with itself. That is
the right comparison for a claim about the code and the wrong one for a
claim about ``pip install``, and the gap let two codebases share the version
string 0.6.0: the published one ran six systems, the repository ran seven,
and the README advertised the repository's figures under a ``pip install``
heading.

This script closes that gap from the outside. It asks PyPI what exists and
holds CHANGELOG.md to the answer:

  1. every version the changelog calls released is on PyPI;
  2. every version on PyPI is in the changelog;
  3. the version in this tree is NOT on PyPI - two codebases must never
     share one version string;
  4. with ``--install``, the newest published version is installed into a
     throwaway virtualenv and asked what it runs, and the answer must be
     the figures the changelog records for it; with ``--all`` as well,
     every released version is checked that way.

Only (4) needs more than one HTTP request, which is why it is opt-in: CI
passes ``--install``, a contributor checking their own work need not.

The division of labour between this script and the offline tests was
measured rather than assumed. Breaking the newest release's figures is
missed offline and caught here; breaking an *older* release's figures is
caught offline, by the test that coverage never goes backwards, and missed
here unless ``--all`` is passed. Neither subsumes the other, and the
monotonic chain is the weaker of the two - it cannot see a wrong figure
that happens to keep the order. That is what ``--all`` is for.

Exit status: 0 if every check holds, 1 if one failed, and 2 if PyPI could
not be reached at all. CI distinguishes the last from the others, because a
third-party index being slow is not this project having a defect, and a
check that reddens the build for someone else's outage gets ignored.

Standard library only, like the rest of this package.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHANGELOG = ROOT / "CHANGELOG.md"
PACKAGE = "atlas-governed"
INDEX = f"https://pypi.org/pypi/{PACKAGE}/json"

RELEASE = re.compile(
    r"^## (\d+\.\d+(?:\.\d+)?)\s+[-—]\s+(\d{4}-\d{2}-\d{2})\s*$", re.M)
SYSTEMS_LINE = re.compile(r"^- systems running: (\d+) of (\d+)\s*$", re.M)
RULES_LINE = re.compile(r"^- governance rules enforced: (\d+) of (\d+)\s*$", re.M)


class Report:
    def __init__(self) -> None:
        self.failures: list[str] = []
        self.checks = 0

    def check(self, label: str, ok: bool, detail: str = "") -> bool:
        self.checks += 1
        print(f"  {'ok  ' if ok else 'FAIL'}  {label}")
        if not ok:
            if detail:
                print(f"          {detail}")
            self.failures.append(f"{label}: {detail}" if detail else label)
        return ok


def current_version() -> str:
    """Read the version without importing atlas, so this runs anywhere."""
    found = re.search(r'^__version__ = "([^"]+)"',
                      (ROOT / "atlas" / "_version.py").read_text(encoding="utf-8"),
                      re.M)
    if found is None:
        sys.exit("could not read atlas/_version.py")
    return found.group(1)


def changelog_releases() -> dict[str, dict[str, object]]:
    text = CHANGELOG.read_text(encoding="utf-8")
    out: dict[str, dict[str, object]] = {}
    for part in re.split(r"^## ", text, flags=re.M)[1:]:
        head = part.splitlines()[0].strip()
        match = RELEASE.match(f"## {head}")
        if match is None:
            continue
        systems = SYSTEMS_LINE.search(part)
        rules = RULES_LINE.search(part)
        out[match.group(1)] = {
            "date": match.group(2),
            "systems": int(systems.group(1)) if systems else None,
            "rules": int(rules.group(1)) if rules else None,
        }
    return out


def pypi_versions() -> set[str]:
    try:
        with urllib.request.urlopen(INDEX, timeout=60) as response:
            data = json.load(response)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"could not reach PyPI ({exc}). This script needs the network; "
              f"the offline checks are in tests/test_release_claims.py.",
              file=sys.stderr)
        raise SystemExit(2)
    # Skip versions whose every file is yanked: they are not installable,
    # so holding the changelog to them would be wrong.
    return {version for version, files in data["releases"].items()
            if files and not all(f.get("yanked") for f in files)}


def installed_figures(version: str) -> tuple[int | None, int | None, str]:
    """Install ``version`` in a throwaway venv and ask what it runs."""
    with tempfile.TemporaryDirectory() as tmp:
        venv = Path(tmp) / "venv"
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True,
                       capture_output=True)
        pip = venv / "bin" / "pip"
        atlas = venv / "bin" / "atlas"
        if not pip.exists():                        # Windows layout
            pip = venv / "Scripts" / "pip.exe"
            atlas = venv / "Scripts" / "atlas.exe"
        got = subprocess.run([str(pip), "install", "-q",
                              f"{PACKAGE}=={version}"], capture_output=True,
                             text=True)
        if got.returncode:
            return None, None, got.stderr.strip()[:300]
        listing = subprocess.run([str(atlas), "systems"], capture_output=True,
                                 text=True)
        text = listing.stdout + listing.stderr
        systems = re.search(r"(\d+) of \d+ catalogued systems run", text)
        rules = re.search(r"(\d+) of \d+ catalogued governance rules", text)
        return (int(systems.group(1)) if systems else None,
                int(rules.group(1)) if rules else None, text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--install", action="store_true",
                        help="also install the newest release and check its "
                             "figures against the changelog")
    parser.add_argument("--all", action="store_true",
                        help="with --install, check every released version "
                             "and not only the newest (one virtualenv each, "
                             "so it is slow by design)")
    args = parser.parse_args(argv)

    report = Report()
    here = current_version()
    recorded = changelog_releases()
    published = pypi_versions()

    print(f"{PACKAGE}: this tree says {here}; "
          f"PyPI has {', '.join(sorted(published))}")

    print("\nThe changelog against PyPI")
    missing = sorted(set(recorded) - published)
    report.check("every version the changelog calls released is on PyPI",
                 not missing,
                 f"recorded but not published: {missing}. A version that was "
                 f"bumped and never released is how 0.3.0 happened.")

    undocumented = sorted(published - set(recorded))
    report.check("every version on PyPI is in the changelog",
                 not undocumented,
                 f"published but not recorded: {undocumented}")

    print("\nThis tree against PyPI")
    report.check("this tree's version is not already published",
                 here not in published,
                 f"{here} is on PyPI already. Either this tree is that "
                 f"release unchanged, or it needs a version bump: two "
                 f"codebases must never share one version string.")

    if args.install:
        def order(v: str) -> tuple[int, ...]:
            return tuple(int(part) for part in v.split("."))

        newest = max(published, key=order)
        targets = (sorted(published, key=order, reverse=True) if args.all
                   else [newest])
        print(f"\n{'Every release' if args.all else 'The newest release'}, "
              f"installed")
        for version in targets:
            entry = recorded.get(version, {})
            systems, rules, detail = installed_figures(version)

            # 0.1.0 had no `atlas systems` command at all, and the changelog
            # records that with prose instead of a number. The check for such
            # a version is the opposite one - it must NOT answer - so it has
            # to come before the one that demands an answer, or a correctly
            # recorded absence reads as a failure. It did, on the first run.
            if entry.get("systems") is None and entry.get("rules") is None:
                report.check(f"{version} predates the figures, as recorded",
                             systems is None and rules is None,
                             f"the changelog records no figures for "
                             f"{version}, but installing it reports "
                             f"systems={systems} rules={rules}")
                continue

            if not report.check(f"{version} installs and answers "
                                f"`atlas systems`", systems is not None,
                                detail):
                continue
            report.check(f"{version} runs the {entry.get('systems')} systems "
                         f"the changelog records",
                         systems == entry.get("systems"),
                         f"installed {version} reports {systems}, changelog "
                         f"says {entry.get('systems')}")
            report.check(f"{version} enforces the {entry.get('rules')} rules "
                         f"the changelog records",
                         rules == entry.get("rules"),
                         f"installed {version} reports {rules}, changelog "
                         f"says {entry.get('rules')}")

    print(f"\n{report.checks} checks, {len(report.failures)} failed")
    if report.failures:
        print("\nfailures:")
        for failure in report.failures:
            print(f"  - {failure}")
        return 1
    print("the changelog matches what is published")
    return 0


if __name__ == "__main__":
    sys.exit(main())
