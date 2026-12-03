"""Runnable quickstart. `python examples/quickstart.py`

Shows the whole loop: two workers, a supervisor, a real plan with data flowing
between steps, a high-risk action that needs approval, and a blocked action.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from atlas import Atlas, Budget, Policy, Risk, Step  # noqa: E402


def word_count(text: str) -> dict:
    return {"count": len(text.split())}


def write_note(path: str, text: str, root: Path) -> dict:
    target = (root / path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return {"path": str(target)}


def send_email(to: str, subject: str) -> dict:
    return {"queued": True, "to": to, "subject": subject}


def main() -> int:
    workspace = Path(__file__).resolve().parent.parent / ".quickstart-run"
    workspace.mkdir(parents=True, exist_ok=True)

    approvals: list[str] = []

    def approver(action: str, risk: Risk, args: dict) -> bool:
        approvals.append(f"{action} ({risk.value})")
        return True

    atlas = Atlas(
        workspace=workspace,
        approver=approver,
        budget=Budget(max_steps=10, max_seconds=10.0),
        policy=Policy(
            workspace=workspace,
            risk_ceiling=Risk.HIGH,
            approval_at=Risk.HIGH,
            deny_prefixes=("delete_records",),
        ),
        echo=True,
    )

    atlas.tool("count_words", word_count)
    atlas.tool("write_note", lambda path, text: write_note(path, text, workspace),
               risk=Risk.MEDIUM)
    atlas.tool("send_email", send_email, risk=Risk.HIGH)
    atlas.tool("delete_records", lambda scope: {"deleted": scope},
               risk=Risk.CRITICAL)

    atlas.worker("analyst", capability="analysis")
    atlas.worker("writer", capability="writing")
    atlas.worker("ops", capability="operations")
    atlas.supervisor("research", {"analysis": "analyst"})
    atlas.supervisor("delivery", {"writing": "writer", "operations": "ops"})

    atlas.plan([
        Step("analysis", "count_words", {"text": "${request}"}, label="words"),
        Step("writing", "write_note", {
            "path": "note.md", "text": "words: ${words.count}\n",
        }, label="note"),
        Step("operations", "send_email", {
            "to": "team@example.com", "subject": "note ready",
        }, label="mail"),
    ])

    result = atlas.run(
        "write a note about the release",
        context={"request": "the release is ready for review today"},
    )
    print(f"\nrun ok: {result.ok}  steps: {len(result.results)}  "
          f"seconds: {result.duration:.2f}")
    print(f"approvals requested: {approvals}")
    print(f"note exists: {(workspace / 'note.md').exists()}")

    atlas.plan([Step("operations", "delete_records", {"scope": "all"},
                     label="cleanup")])
    blocked = atlas.run("delete everything")
    print(f"blocked run ok: {blocked.ok}  reason: {blocked.halted_reason}")

    print("\naudit tail:")
    for row in atlas.audit.tail(6):
        print(f"  {row['actor']:<10} {row['decision']:<16} {row['action']}")

    atlas.close()
    return 0 if result.ok and not blocked.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
