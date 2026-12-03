"""A small, real demonstration system.

It exercises the parts that matter: a plan, data flowing between steps, an
action that needs approval, an action that is denied, and a full audit trail.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

from .budget import Budget
from .model import Risk, Step
from .policy import Policy
from .runtime import Atlas

STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "is", "are", "was", "were",
    "for", "on", "with", "that", "this", "it", "as", "at", "by", "from", "be",
}


def count_words(text: str) -> dict[str, Any]:
    words = re.findall(r"[A-Za-z']+", text)
    return {"count": len(words), "characters": len(text)}


def extract_keywords(text: str, limit: int = 5) -> list[str]:
    words = [w.lower() for w in re.findall(r"[A-Za-z']+", text)]
    ranked = Counter(w for w in words if w not in STOPWORDS and len(w) > 2)
    return [word for word, _ in ranked.most_common(int(limit))]


def write_report(path: str, content: str, root: Path) -> dict[str, Any]:
    target = (root / path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return {"path": str(target), "bytes": len(content.encode("utf-8"))}


def send_email(to: str, subject: str) -> dict[str, Any]:
    # Simulated. The point is the approval gate in front of it, not SMTP.
    return {"sent": False, "to": to, "subject": subject,
            "note": "simulated send - wire your own transport here"}


def delete_records(scope: str) -> dict[str, Any]:
    # Simulated, and denied by policy before it can ever run.
    return {"deleted": scope}


def build_demo(
    workspace: str | Path,
    approve: bool = True,
    echo: bool = False,
) -> Atlas:
    """A three-worker system behind two supervisors, with policy wired up."""
    root = Path(workspace).resolve()

    def approver(action: str, risk: Risk, args: Any) -> bool:  # noqa: ANN401
        if echo:
            print(f"[approver] asked about {action} ({risk.value}) -> {approve}")
        return approve

    atlas = Atlas(
        workspace=root,
        echo=echo,
        budget=Budget(max_seconds=30.0),
        approver=approver,
        policy=Policy(
            workspace=root,
            risk_ceiling=Risk.HIGH,
            approval_at=Risk.HIGH,
            deny_prefixes=("delete_records",),
        ),
    )

    atlas.tool("count_words", count_words,
               description="Count words and characters in a text")
    atlas.tool("extract_keywords", extract_keywords,
               description="Rank the most frequent meaningful words")
    atlas.tool("write_report",
               lambda path, content: write_report(path, content, root),
               risk="medium", description="Write a report inside the workspace")
    atlas.tool("send_email", send_email, risk="high",
               description="Send an email (requires approval)")
    atlas.tool("delete_records", delete_records, risk="critical",
               description="Delete records (blocked by policy)")

    atlas.worker("analyst", capability="analysis", max_retries=1)
    atlas.worker("writer", capability="writing")
    atlas.worker("ops", capability="operations")

    atlas.supervisor("research_sup", {"analysis": "analyst"})
    atlas.supervisor("delivery_sup", {"writing": "writer", "operations": "ops"})
    return atlas


def brief_plan() -> list[Step]:
    return [
        Step("analysis", "count_words", {"text": "${request}"}, label="words"),
        Step("analysis", "extract_keywords", {"text": "${request}", "limit": 4},
             label="keywords"),
        Step("writing", "write_report", {
            "path": "reports/brief.md",
            "content": "Words: ${words.count}\nKeywords: ${keywords}\n",
        }, label="report"),
        Step("operations", "send_email", {
            "to": "team@example.com",
            "subject": "Brief ready (${words.count} words)",
        }, label="notify"),
    ]


def cleanup_plan() -> list[Step]:
    return [Step("operations", "delete_records", {"scope": "all"}, label="cleanup")]


def run_demo(
    workspace: str | Path,
    approve: bool = True,
    echo: bool = False,
) -> dict[str, Any]:
    """Run the happy path, then a blocked one, on one governed runtime."""
    atlas = build_demo(workspace, approve=approve, echo=echo)

    request = ("Draft a short brief on agent governance for the team. Count the "
               "words, pull the keywords, write the report, and email it over.")
    atlas.plan(brief_plan())
    happy = atlas.run(request, context={"request": request})

    atlas.plan(cleanup_plan())
    blocked = atlas.run("Delete all records", context={"request": ""})

    return {"atlas": atlas, "happy": happy, "blocked": blocked}
