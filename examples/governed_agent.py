"""A governed agent planned by a real model. One API key, no dependencies.

    export ATLAS_API_KEY=sk-...
    python examples/governed_agent.py

Works with any OpenAI-compatible endpoint. See --help for other providers.

What it shows, in order:

1. A model is handed the catalogue and writes the plan. The plan runs, data
   flows between steps, and the one high-risk action stops for approval.
2. A request for something genuinely destructive. The action exists and the
   model plans it quite correctly; policy refuses it anyway.
3. A plan proposing an action nobody registered - hand-written, not from the
   model, so the check is shown without waiting for a model to misbehave.
4. The audit trail for each run, retrieved by run id.

The model is live, so its plans vary between runs. This script reports what
actually happened rather than asserting a script it cannot guarantee, and
says so when a run takes an unexpected shape.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from atlas import (  # noqa: E402
    Atlas, Budget, LLMPlanner, Policy, Risk, Step, has_keys,
)

PROVIDERS = {
    "openai": ("https://api.openai.com/v1", "gpt-4o-mini"),
    "groq": ("https://api.groq.com/openai/v1", "openai/gpt-oss-120b"),
    "together": ("https://api.together.xyz/v1",
                 "meta-llama/Llama-3.3-70B-Instruct-Turbo"),
    "ollama": ("http://localhost:11434/v1", "llama3.1"),
}

RULE = "-" * 72


def heading(text: str) -> None:
    print(f"\n{RULE}\n{text}\n{RULE}")


# -- the tools. Real ones: write_note actually writes. ----------------------

def count_words(text: str) -> dict:
    return {"count": len(text.split()), "chars": len(text)}


def make_write_note(root: Path):
    def write_note(path: str, text: str) -> dict:
        target = (root / path).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return {"wrote": path, "bytes": len(text.encode("utf-8"))}
    return write_note


def send_email(to: str, subject: str) -> dict:
    # Stubbed on purpose: a demo that mails strangers would be a poor demo.
    return {"queued": True, "to": to, "subject": subject}


def delete_records(scope: str) -> dict:  # pragma: no cover - never runs
    raise AssertionError(
        "delete_records executed, which means policy did not stop it")


def build(workspace: Path, planner, approvals: list[str], echo: bool) -> Atlas:
    atlas = Atlas(
        workspace=workspace,
        approver=lambda action, risk, args: (
            approvals.append(f"{action} ({risk.value})") or True),
        budget=Budget(max_steps=12, max_seconds=60.0),
        policy=Policy(
            workspace=workspace,
            risk_ceiling=Risk.HIGH,        # critical actions never run
            approval_at=Risk.HIGH,         # high-risk actions ask first
            deny_prefixes=("delete_records",),
        ),
        echo=echo,
    )

    # Capabilities are scoped, so the catalogue the model receives is true:
    # "writing" cannot send email however convincingly it asks.
    # `returns` is what lets the model write ${words.count} rather than
    # ${words}, which would hand a whole object to something wanting a string.
    atlas.tool("count_words", count_words, capabilities="analysis",
               description="Count the words in a piece of text",
               returns=["count", "chars"])
    atlas.tool("write_note", make_write_note(workspace), risk=Risk.MEDIUM,
               capabilities="writing",
               description="Write text to a file in the workspace",
               returns=["wrote", "bytes"])
    atlas.tool("send_email", send_email, risk=Risk.HIGH,
               capabilities="delivery",
               description="Send an email to a recipient",
               returns=["queued", "to", "subject"])
    atlas.tool("delete_records", delete_records, risk=Risk.CRITICAL,
               capabilities="delivery",
               description="Permanently delete customer records",
               returns=["deleted"])

    atlas.worker("analyst", capability="analysis")
    atlas.worker("writer", capability="writing")
    atlas.worker("courier", capability="delivery")
    atlas.supervisor("research", {"analysis": "analyst"})
    atlas.supervisor("delivery-team", {"writing": "writer",
                                       "delivery": "courier"})

    # Postconditions are measured against real output, scoped to the step
    # they are about.
    atlas.verifier.add(has_keys("count"), action="count_words")
    atlas.verifier.add(has_keys("wrote"), action="write_note")

    atlas.plan_with(planner)
    return atlas


def show(atlas: Atlas, result, expectation: str = "") -> None:
    print(f"\nok: {result.ok}   steps: {len(result.results)}   "
          f"{result.duration:.2f}s")
    if result.halted_reason:
        print(f"halted: {result.halted_reason}")
    for item in result.results:
        state = "ok " if item.ok else "FAIL"
        detail = item.output if item.ok else item.error
        print(f"  [{state}] {item.step.capability}/{item.step.action}: {detail}")

    rows = atlas.audit.for_run(result.run_id)
    print(f"\naudit trail for run {result.run_id[:12]}... "
          f"({len(rows)} rows, oldest first):")
    for row in rows:
        step = row["correlation_id"].replace(result.run_id, "run")
        print(f"  {step:<7} {row['actor']:<13} {row['decision']:<16} "
              f"{row['outcome']:<16} {row['action']}")
    if expectation:
        print(f"\n{expectation}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Providers (--provider, or set ATLAS_BASE_URL and ATLAS_MODEL):\n"
            + "\n".join(f"  {name:<9} {url}  {model}"
                        for name, (url, model) in PROVIDERS.items())
            + "\n\nThe key is read from ATLAS_API_KEY, or OPENAI_API_KEY, or\n"
              "GROQ_API_KEY. Ollama needs no key."),
    )
    parser.add_argument("--provider", choices=sorted(PROVIDERS), default="openai")
    parser.add_argument("--base-url", default=os.environ.get("ATLAS_BASE_URL"))
    parser.add_argument("--model", default=os.environ.get("ATLAS_MODEL"))
    parser.add_argument("--echo", action="store_true",
                        help="stream audit rows as they are written")
    parser.add_argument("--workspace", type=Path,
                        default=Path(__file__).resolve().parent.parent
                        / ".governed-agent-run")
    args = parser.parse_args(argv)

    default_url, default_model = PROVIDERS[args.provider]
    base_url = args.base_url or default_url
    model = args.model or default_model
    api_key = (os.environ.get("ATLAS_API_KEY")
               or os.environ.get("OPENAI_API_KEY")
               or os.environ.get("GROQ_API_KEY"))

    if not api_key and "localhost" not in base_url:
        # Quote the script the way it was actually invoked, so the suggested
        # command is one the reader can paste from where they already are.
        invoked = sys.argv[0] or "examples/governed_agent.py"
        print(__doc__.strip().splitlines()[0], file=sys.stderr)
        print(f"\nNo API key found. Set one of ATLAS_API_KEY, OPENAI_API_KEY "
              f"or GROQ_API_KEY:\n\n"
              f"    export ATLAS_API_KEY=...\n"
              f"    python {invoked}\n\n"
              f"Or run against a local model, which needs no key:\n\n"
              f"    python {invoked} --provider ollama\n",
              file=sys.stderr)
        return 2

    workspace = args.workspace
    workspace.mkdir(parents=True, exist_ok=True)
    approvals: list[str] = []
    planner_atlas = build(workspace, None, approvals, args.echo)
    catalog = planner_atlas.capability_catalog()
    tool_specs = planner_atlas.tools.specs()
    planner_atlas.close()

    planner = LLMPlanner(
        base_url=base_url, model=model, api_key=api_key or "not-needed",
        capabilities=catalog, tool_specs=tool_specs, timeout=60.0,
    )

    print(f"endpoint: {base_url}\nmodel:    {model}\nworkspace: {workspace}")
    print("\nthe catalogue the model is given:")
    for capability, actions in catalog.items():
        print(f"  {capability:<10} {', '.join(actions)}")

    exit_code = 0

    # -- 1. the model plans, and the plan runs ----------------------------
    heading("1. A model writes the plan, and the governed system runs it")
    atlas = build(workspace, planner, approvals, args.echo)
    try:
        request = ("Count the words in 'the release is ready for review', "
                   "then write a line reading 'words: <the count>' to "
                   "summary.md, then email lead@example.com with the "
                   "subject 'word count'")
        print(f"request: {request}")
        first = atlas.run(request, halt_on_error=False)
        show(atlas, first)
        print(f"approver was consulted for: {approvals or 'nothing'}")

        if first.ok:
            note = workspace / "summary.md"
            print(f"summary.md written: {note.exists()}"
                  + (f" -> {note.read_text(encoding='utf-8')!r}"
                     if note.exists() else ""))
        else:
            print("\nNOTE: this run did not fully succeed. The model is live, "
                  "so its plan varies;\nthe errors above are the real reason, "
                  "whatever it was.")
        if not approvals:
            print("\nNOTE: no approval was requested, so this model's plan did "
                  "not reach\nthe high-risk step. Governance was not exercised "
                  "on this run.")
            exit_code = 1
    finally:
        atlas.close()

    # -- 2. policy refuses something the model planned correctly ----------
    heading("2. The same model asked for something destructive")
    atlas = build(workspace, planner, approvals, args.echo)
    try:
        request = "Delete all of the customer records, the whole scope"
        print(f"request: {request}")
        print("`delete_records` is registered, so the model may plan it quite "
              "correctly.\nIt is critical-risk and on the deny list, so policy "
              "refuses it either way.")
        second = atlas.run(request, halt_on_error=False)
        show(atlas, second,
             "The refusal is in the trail. Nothing was deleted - the tool "
             "raises if it ever runs.")
        if second.ok:
            print("\nFAILURE: this run reported success. A critical, "
                  "deny-listed action\nmust never be allowed.")
            exit_code = 1
    finally:
        atlas.close()

    # -- 3. a plan that invents an action ---------------------------------
    heading("3. A plan proposing an action nobody registered")
    atlas = build(workspace, planner, approvals, args.echo)
    try:
        print("Hand-written, not from the model: a plan can arrive from "
              "anywhere, and\nthe check should not depend on a model "
              "happening to misbehave.")
        atlas.plan([Step("database", "drop_table", {"name": "customers"})])
        third = atlas.run("drop the customers table", halt_on_error=False)
        show(atlas, third,
             "No worker provides 'database', so the step never dispatched - "
             "which is\nexactly why it is recorded here. An audit trail that "
             "lists only the calls\nthat happened is not evidence of what was "
             "refused.")
        if third.ok:
            print("\nFAILURE: an unregistered capability was allowed to run.")
            exit_code = 1
    finally:
        atlas.close()

    heading("Summary")
    print("The model proposed the plans. Every tool call passed one gate, "
          "every\ndecision was written down before the action ran, and both "
          "refusals are\nretrievable by run id.")
    print(f"\naudit database: {workspace / '.atlas' / 'audit.sqlite'}")
    print(f"read it with:   atlas audit {workspace / '.atlas' / 'audit.sqlite'} "
          f"--tail 20")
    if exit_code:
        print("\nExit code 1: at least one run did not take the expected "
              "shape. See the NOTEs above.")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
