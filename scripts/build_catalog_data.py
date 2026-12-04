#!/usr/bin/env python3
"""Turn the agent-atlas markdown catalogue into the data file Atlas ships.

The catalogue lives in a separate repository as prose for people to read.
``atlas.catalog`` needs the same material as data, so this reads a local
checkout of agent-atlas and writes ``atlas/catalog_data/systems.json``.

The generated file records the commit it came from, so the snapshot in a
release can always be traced back to the text it was built from:

    python scripts/build_catalog_data.py --source ../agent-atlas

Run it again after the catalogue changes and commit the result. Nothing at
import time reads the markdown - the shipped wheel carries only the JSON.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
from pathlib import Path

SCHEMA = 1
REPOSITORY = "MuhammadAiez/agent-atlas"


def split_items(cell: str) -> list[str]:
    """Split a table cell on ';' and ',' - but not inside parentheses.

    "Prometheus, Grafana, Loki"                      -> three tools
    "real C++ toolchain (build, test, debug) until"  -> one tool
    """
    items, current, depth = [], [], 0
    for character in cell:
        if character in "([":
            depth += 1
        elif character in ")]":
            depth = max(0, depth - 1)
        if character in ";," and depth == 0:
            items.append("".join(current))
            current = []
        else:
            current.append(character)
    items.append("".join(current))
    return [item.strip(" \t.") for item in items if item.strip(" \t.")]


def table_rows(block: str) -> list[list[str]]:
    rows = []
    for line in block.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if all(set(cell) <= set("-: ") for cell in cells):
            continue
        rows.append(cells)
    return rows


def section(text: str, heading: str) -> str:
    match = re.search(rf"^## {heading}\n(.*?)(?=^## |\n---\n)", text, re.S | re.M)
    return match.group(1).strip() if match else ""


def unspecified(value: str) -> bool:
    return value.strip().lower() in {"", "-", "none", "not specified", "none specified"}


def parse_page(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")

    title = re.search(r"^# (.+)$", text, re.M)
    summary = re.search(r"^> (.+)$", text, re.M)

    meta = {}
    for cells in table_rows(text[: text.find("## Agents")]):
        if len(cells) == 2 and cells[0].startswith("**"):
            meta[cells[0].strip("*").strip().lower()] = cells[1].strip()

    agents = []
    for cells in table_rows(section(text, "Agents")):
        if len(cells) < 3 or cells[0].lower() == "agent":
            continue
        name = cells[0].strip("*").strip()
        if not name:
            continue
        tools_text = cells[2].strip()
        agents.append({
            "name": name,
            "role": cells[1].strip(),
            "tools_text": "" if unspecified(tools_text) else tools_text,
            "tools": [] if unspecified(tools_text) else split_items(tools_text),
        })

    governance = [
        line.strip()[2:].strip()
        for line in section(text, "Governance").splitlines()
        if line.strip().startswith("- ")
    ]

    sources = []
    for cells in table_rows(section(text, "Sources")):
        if len(cells) < 2 or cells[0].lower() == "conversation":
            continue
        sources.append({"conversation": cells[0].strip(), "date": cells[1].strip()})

    implementation = None
    body = section(text, "Implementation")
    if body:
        link = re.search(r"\((https?://[^)]+)\)", body)
        implementation = link.group(1) if link else body.splitlines()[0]

    return {
        "slug": path.stem,
        "name": title.group(1).strip() if title else path.stem,
        "summary": summary.group(1).strip() if summary else "",
        "category": meta.get("category", ""),
        "maturity": meta.get("maturity", ""),
        "confidence": meta.get("confidence", ""),
        "agents": agents,
        "architecture": " ".join(section(text, "Architecture").split()),
        "governance": governance,
        "sources": sources,
        "implementation": implementation,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True,
                        help="path to a checkout of the agent-atlas repository")
    parser.add_argument("--out", default=None,
                        help="defaults to atlas/catalog_data/systems.json")
    args = parser.parse_args(argv)

    source = Path(args.source).resolve()
    pages = sorted((source / "agents").glob("*.md"))
    if not pages:
        print(f"no catalogue pages under {source / 'agents'}", file=sys.stderr)
        return 1

    with (source / "registry" / "CATALOG.csv").open(newline="", encoding="utf-8") as fh:
        declared = {row["slug"]: row for row in csv.DictReader(fh)}

    systems = [parse_page(page) for page in pages]

    # The catalogue's own CSV is the authority on these counts. If the page and
    # the CSV disagree, the data file would quietly publish the disagreement.
    problems = []
    for system in systems:
        row = declared.get(system["slug"])
        if row is None:
            problems.append(f"{system['slug']}: page has no row in CATALOG.csv")
            continue
        if len(system["agents"]) != int(row["agents"]):
            problems.append(
                f"{system['slug']}: page lists {len(system['agents'])} agents, "
                f"CATALOG.csv says {row['agents']}")
        for field in ("category", "maturity", "confidence"):
            if system[field] != row[field]:
                problems.append(
                    f"{system['slug']}: page {field} {system[field]!r} != "
                    f"CATALOG.csv {row[field]!r}")
    for slug in declared.keys() - {s["slug"] for s in systems}:
        problems.append(f"{slug}: in CATALOG.csv but has no page")

    if problems:
        print("refusing to write - catalogue disagrees with itself:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1

    commit = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD"],
                            capture_output=True, text=True, check=True).stdout.strip()

    payload = {
        "schema": SCHEMA,
        "source": {"repository": REPOSITORY, "commit": commit},
        "systems": systems,
    }

    out = Path(args.out) if args.out else (
        Path(__file__).resolve().parent.parent / "atlas" / "catalog_data" / "systems.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=1, sort_keys=False) + "\n",
                   encoding="utf-8")

    agents = sum(len(s["agents"]) for s in systems)
    specified = sum(1 for s in systems for a in s["agents"] if a["tools"])
    print(f"{len(systems)} systems, {agents} agents "
          f"({specified} with tools specified) -> {out}")
    print(f"source {REPOSITORY} @ {commit[:8]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
