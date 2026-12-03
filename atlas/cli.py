"""Command line: run the demo, inspect the audit trail, print capabilities."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .audit import AuditSink
from .demo import build_demo, cleanup_plan, brief_plan, run_demo
from .model import Risk


def _print_result(name: str, result) -> None:  # noqa: ANN001
    status = "OK" if result.ok else "HALTED"
    print(f"\n{name}: {status}  ({len(result.results)} steps, "
          f"{result.duration:.2f}s, run {result.run_id[:8]})")
    for item in result.results:
        mark = "ok  " if item.ok else "FAIL"
        detail = item.error if not item.ok else _preview(item.output)
        print(f"  [{mark}] {item.step.describe():<28} {detail}")
    if result.halted_reason:
        print(f"  halted: {result.halted_reason}")


def _preview(value, limit: int = 70) -> str:  # noqa: ANN001
    text = json.dumps(value, default=str) if not isinstance(value, str) else value
    text = text.replace("\n", " ")
    return text[:limit] + ("..." if len(text) > limit else "")


def cmd_demo(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace or "atlas-demo").resolve()
    print(f"Atlas {__version__} demo")
    print(f"workspace: {workspace}")
    print("policy:    deny delete_records, approval required at high risk, "
          "risk ceiling high")

    bundle = run_demo(workspace, approve=not args.deny_approval, echo=args.echo)
    atlas = bundle["atlas"]

    _print_result("governed brief", bundle["happy"])
    _print_result("blocked cleanup", bundle["blocked"])

    trail = atlas.audit.tail(12)
    print("\naudit trail (last 12):")
    for row in trail:
        print(f"  {row['actor']:<12} {row['decision']:<16} {row['action']:<18} "
              f"{row['reason']}")
    print(f"\naudit database: {atlas.audit.sqlite_path}")
    print(f"report written: {workspace / 'reports' / 'brief.md'}")
    atlas.close()
    return 0 if bundle["happy"].ok and not bundle["blocked"].ok else 1


def cmd_audit(args: argparse.Namespace) -> int:
    path = Path(args.db).expanduser()
    if not path.exists():
        print(f"no audit database at {path}", file=sys.stderr)
        return 2
    sink = AuditSink(sqlite_path=path)
    for row in sink.tail(args.tail):
        print(f"{row['actor']:<12} {row['decision']:<16} {row['action']:<20} "
              f"{row['reason']}")
    sink.close()
    return 0


def cmd_tools(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace or "atlas-demo").resolve()
    atlas = build_demo(workspace)
    for spec in atlas.tools.specs():
        flag = " (needs approval)" if spec["needs_approval"] else ""
        print(f"{spec['name']:<18} {spec['risk']:<8} {spec['description']}{flag}")
    print(f"\nroutes: {json.dumps(atlas.summary()['routes'], indent=2)}")
    atlas.close()
    return 0


def cmd_info(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace or "atlas-demo").resolve()
    atlas = build_demo(workspace)
    print(json.dumps(atlas.summary(), indent=2, default=str))
    atlas.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas", description="Governed agent orchestration")
    parser.add_argument("--version", action="version", version=f"atlas {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="run the demonstration system")
    demo.add_argument("--workspace", default=None)
    demo.add_argument("--deny-approval", action="store_true",
                      help="make the approver reject the high-risk action")
    demo.add_argument("--echo", action="store_true", help="stream audit rows")
    demo.set_defaults(func=cmd_demo)

    audit = sub.add_parser("audit", help="print the tail of an audit database")
    audit.add_argument("db", help="path to audit.sqlite")
    audit.add_argument("--tail", type=int, default=20)
    audit.set_defaults(func=cmd_audit)

    tools = sub.add_parser("tools", help="list registered tools and routes")
    tools.add_argument("--workspace", default=None)
    tools.set_defaults(func=cmd_tools)

    info = sub.add_parser("info", help="print runtime configuration as JSON")
    info.add_argument("--workspace", default=None)
    info.set_defaults(func=cmd_info)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
