"""Command line: run the demo, inspect the audit trail, print capabilities."""
from __future__ import annotations

import argparse
import errno
import json
import os
import sys
from pathlib import Path

from . import __version__
from .audit import AuditSink
from .console import use_utf8_stdout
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



def cmd_secrets(args: argparse.Namespace) -> int:
    """Scan Python source for embedded credentials.

    Exposed on the command line because this is the one mechanism here that
    is worth running against code this project did not write: five
    catalogued systems state the rule, and anyone adopting a sixth will want
    to check their own implementation before publishing it.
    """
    from . import secrets

    findings = (secrets.scan_package() if args.path is None
                else secrets.scan_path(args.path))
    target = "the installed atlas package" if args.path is None else args.path
    if not findings:
        print(f"no embedded credentials found in {target}")
        return 0

    print(f"{len(findings)} embedded credential(s) in {target}:\n")
    for finding in findings:
        print(f"  {finding}")
    print("\nValues are never printed. Read each key from the environment "
          "instead,\nand treat any key that has been committed as exposed: "
          "rotate it.")
    return 1


def cmd_info(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace or "atlas-demo").resolve()
    atlas = build_demo(workspace)
    print(json.dumps(atlas.summary(), indent=2, default=str))
    atlas.close()
    return 0


def cmd_catalog(args: argparse.Namespace) -> int:
    """Browse the 40 catalogued systems, or turn one into a starting point."""
    from . import catalog
    from .errors import UnknownSystem

    if args.next:
        ranked = catalog.candidates()
        print("Catalogued systems that do not run yet, in the order worth "
              "taking them on.\n")
        print(f"  {'weight':>6}  {'slug':<48} {'rules':>5} {'tools':>5} "
              f"{'built':>5}  maturity")
        for candidate in ranked:
            print(f"  {candidate.weight:>6.2f}  {candidate.slug:<48} "
                  f"{candidate.rules:>5} {candidate.tools_named:>5} "
                  f"{candidate.tools_shared:>5.2f}  "
                  f"{candidate.system.maturity}")
        rules = sum(c.rules for c in ranked)
        toolless = sum(1 for c in ranked if not c.tools_named)
        ruleless = [c.slug for c in ranked if not c.rules]
        print(f"\n{len(ranked)} systems, {rules} governance rules between "
              f"them. {toolless} name no tools.")
        if ruleless:
            print(f"{len(ruleless)} state no governance rules at all, so "
                  f"adopting them adjudicates nothing:")
            for slug in ruleless:
                print(f"  - {slug}")
        print("\nWeight is rules carried, discounted for tooling that has "
              "to be invented\nand for maturity the catalogue is unsure "
              "of. It orders the list; it does not\nrank the work. A "
              "smaller first contribution is further down on purpose.")
        print("\nTo start one:  atlas catalog <slug> --scaffold")
        print("               atlas catalog <slug> --registration")
        return 0

    if args.slug is None:
        found = catalog.find(args.match, category=args.category,
                             maturity=args.maturity, with_tools=args.with_tools)
        totals = catalog.totals()
        for system in found:
            mark = "*" if system.is_implemented else " "
            print(f"{mark} {system.slug:<52} {len(system.agents):>3} agents  "
                  f"{system.tools_specified:>3} with tools  {system.category}")
        print(f"\n{len(found)} of {totals['systems']} systems"
              f"   (* = has a runnable implementation: "
              f"{totals['systems_implemented']})")
        print(f"{totals['agents']} agents catalogued, "
              f"{totals['agents_with_tools_specified']} with tools named")
        source = catalog.source()
        print(f"source: {source['repository']} @ {source['commit'][:8]}")
        return 0

    try:
        system = catalog.get(args.slug)
    except UnknownSystem as exc:
        print(exc, file=sys.stderr)
        return 1

    if args.scaffold:
        print(system.scaffold(), end="")
        return 0

    if getattr(args, "registration", False):
        print(system.registration(), end="")
        return 0

    print(f"{system.name}  ({system.slug})")
    print(f"  category {system.category}   maturity {system.maturity}"
          f"   confidence {system.confidence}")
    print(f"\n{system.summary}\n")
    print(f"Agents ({len(system.agents)}, "
          f"{system.tools_specified} with tools named)")
    for agent in system.agents:
        tools = agent.tools_text or "not specified"
        print(f"  {agent.name:<34} {tools[:60]}")
    if system.governance:
        print(f"\nGovernance ({len(system.governance)} rules, as written)")
        for rule in system.governance:
            print(f"  - {rule}")
    print("\nSources")
    for entry in system.sources:
        print(f"  {entry.date}  {entry.conversation}")
    if system.is_implemented:
        print(f"\nImplementation: {system.implementation}")
    else:
        print("\nNo implementation: this system was designed, never run.")
    return 0


def cmd_systems(args: argparse.Namespace) -> int:
    """The catalogued systems that run, and how much of their governance holds."""
    from . import systems
    from .errors import UnknownSystem

    if args.slug is None:
        numbers = systems.coverage()
        for system in systems.runnable():
            print(f"  {system.slug}")
            print(f"    {system.summary}")
            print(f"    governance: {len(system.enforced)}/"
                  f"{len(system.rules)} rules enforced")
        print(f"\n{numbers['systems_runnable']} of "
              f"{numbers['systems_catalogued']} catalogued systems run.")
        print(f"{numbers['rules_enforced']} of {numbers['rules_catalogued']} "
              f"catalogued governance rules are enforced in code")
        print(f"({numbers['rules_declared_unmet']} stated by a running "
              f"system's design and declared unmet).")
        print("\natlas systems <slug>              what holds and what does not")
        print("atlas systems <slug> --blueprint  what its run promises")
        print("atlas systems <slug> --run        execute it")
        return 0

    try:
        system = systems.get(args.slug)
    except UnknownSystem as exc:
        print(exc, file=sys.stderr)
        print("runnable: " + ", ".join(systems.slugs()), file=sys.stderr)
        return 1

    if getattr(args, "blueprint", False):
        bp = system.blueprint()
        print(f"{system.slug}")
        print(bp.listing())
        print(f"\nRun it with --run; it exits non-zero unless every one of "
              f"these {len(bp.declared)} outcomes is answered and holds.")
        return 0

    if args.run:
        return int(system.run(list(getattr(args, "passthrough", []))))

    page = system.catalogued
    print(f"{page.name}  ({system.slug})")
    print(f"  {system.summary}")
    print(f"  designed {page.sources[0].date}, "
          f"{len(page.agents)} agents, maturity {page.maturity}")
    print(f"\nStands in for:")
    for item in system.substitutions:
        print(f"  {item}")
    if system.not_implemented:
        print(f"\nNot implemented:")
        for item in system.not_implemented:
            print(f"  {item}")
    print(f"\nGovernance ({len(system.enforced)}/{len(system.rules)} "
          f"enforced), rules verbatim from the catalogue:")
    for rule in system.rules:
        print(f"\n  [{'enforced' if rule.implemented else '  NOT   '}] "
              f"{rule.rule}")
        if rule.implemented:
            print(f"      -> {rule.mechanism}")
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

    catalog_cmd = sub.add_parser(
        "catalog", help="browse the 40 catalogued agent systems")
    catalog_cmd.add_argument("slug", nargs="?",
                             help="show one system instead of listing all")
    catalog_cmd.add_argument("--match", help="filter the list by text")
    catalog_cmd.add_argument("--category", help="filter the list by category")
    catalog_cmd.add_argument("--maturity", help="concept, partial or specified")
    catalog_cmd.add_argument("--with-tools", action="store_true",
                             help="only systems whose agents have named tools")
    catalog_cmd.add_argument("--next", action="store_true",
                             help="rank the systems that do not run yet, "
                                  "hardest-carrying first")
    catalog_cmd.add_argument("--scaffold", action="store_true",
                             help="print Python for the system's structure")
    catalog_cmd.add_argument("--registration", action="store_true",
                             help="print the RunnableSystem entry to paste "
                                  "into atlas/systems/__init__.py")
    catalog_cmd.set_defaults(func=cmd_catalog)

    systems_cmd = sub.add_parser(
        "systems", help="catalogued systems that run, and their governance")
    systems_cmd.add_argument("slug", nargs="?",
                             help="show one runnable system")
    systems_cmd.add_argument("--run", action="store_true",
                             help="execute the system")
    systems_cmd.add_argument("--blueprint", action="store_true",
                             help="list the outcomes its run promises, "
                                  "without running it")
    systems_cmd.set_defaults(func=cmd_systems)

    secrets_cmd = sub.add_parser(
        "secrets",
        help="scan Python source for embedded API keys and credentials")
    secrets_cmd.add_argument(
        "path", nargs="?", default=None,
        help="a .py file or a directory to scan; omit to scan the installed "
             "atlas package")
    secrets_cmd.set_defaults(func=cmd_secrets)

    info = sub.add_parser("info", help="print runtime configuration as JSON")
    info.add_argument("--workspace", default=None)
    info.set_defaults(func=cmd_info)

    from .grounded.cli import add_parser as add_rag_parser
    add_rag_parser(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    # Every subcommand prints something, and some of it is outside ASCII: a
    # system's Urdu output, or a file path in a `secrets` finding. Windows
    # defaults stdout to cp1252, which cannot encode either.
    use_utf8_stdout()
    parser = build_parser()
    # `atlas systems <slug> --run` forwards whatever follows to the system
    # itself, which has its own flags. Everywhere else an unknown argument is
    # still an error, so a typo is not silently swallowed.
    args, extra = parser.parse_known_args(argv)
    if extra and not (getattr(args, "command", None) == "systems"
                      and getattr(args, "run", False)):
        parser.error(f"unrecognized arguments: {' '.join(extra)}")
    args.passthrough = extra
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        return 130
    except OSError as exc:
        # The reader left early, as `atlas catalog --next | head` does.
        # POSIX reports that as BrokenPipeError; Windows reports EINVAL,
        # which other faults raise too, so it counts only if stdout itself
        # can no longer be written.
        if not (isinstance(exc, BrokenPipeError) or _stdout_is_gone(exc)):
            raise
        # Point stdout at devnull, or the interpreter's last flush raises
        # the same error again as a traceback. 141 is 128 + SIGPIPE.
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (AttributeError, OSError, ValueError):
            pass
        return 141


def _stdout_is_gone(exc):
    """True when an EINVAL came from a stdout whose reader has closed."""
    if exc.errno != errno.EINVAL:
        return False
    try:
        sys.stdout.write("\n")
        sys.stdout.flush()
    except OSError:
        return True
    return False


if __name__ == "__main__":
    raise SystemExit(main())
