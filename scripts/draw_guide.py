"""Draw the terminal pictures in docs/agentgate.md from what AgentGate says.

    python scripts/draw_guide.py [report.html]

It makes a home for somebody with two servers, runs the real commands there,
and draws what they print. The servers' answers are written down here, so that
nothing is downloaded or started. ``tests/test_guide.py`` draws them again and
fails if a picture is not what the program says now.
"""

from __future__ import annotations

import html
import json
import sys
import tempfile
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from atlas.redact import Redactor  # noqa: E402
from atlas.systems import agentgate  # noqa: E402
from atlas.systems import agentgate_audit as audit  # noqa: E402
from atlas.systems import agentgate_cli as cli  # noqa: E402
from atlas.systems import agentgate_setup as setup  # noqa: E402

FOLDER = ROOT / "docs" / "agentgate"


def _tools(**given: str) -> dict[str, Any]:
    return {name: {"name": name, "inputSchema": {"properties": {
        p: {"type": "string"} for p in names.split()}}}
        for name, names in given.items()}


#: Some of the tools of the official filesystem server, and a made-up server.
ANSWERS = {
    "files": _tools(read_text_file="path", write_file="path content",
                    list_directory="path", move_file="source destination",
                    search_files="path pattern"),
    "notes": _tools(read_notes="", add_note="text", delete_notes="",
                    share_note="address", run_script="script")}


def said(report: Path | None = None) -> dict[str, tuple[str, str]]:
    """Each picture's name, with the command and what it prints. The same log
    as a web page is written to ``report``, for ``report.png``."""
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        (home / "Documents").mkdir()
        (home / "Documents" / ".env").touch()
        app = home / ".config" / "Claude" / "claude_desktop_config.json"
        app.parent.mkdir(parents=True)
        app.write_text(json.dumps({"mcpServers": {
            "files": {"command": "npx", "args": [
                "-y", "@modelcontextprotocol/server-filesystem",
                str(home / "Documents")]},
            "notes": {"command": "notes-server"}}}, indent=2),
            encoding="utf-8")

        def run(*words: str) -> tuple[str, str]:
            lines: list[str] = []
            args = agentgate._parser().parse_args(list(words))
            args.home, args.project = home, home / "nowhere"

            def answer(question: str) -> str:
                lines.append(question + "y")
                return "y"
            cli.run(args, {}, lines.append, answer)
            command = " ".join(["agentgate", *(
                w for w in words if w != "status")])
            return command, "\n".join(lines).strip("\n")
        with mock.patch.object(cli.platform, "system", lambda: "Linux"), \
                mock.patch.object(cli.sys, "prefix", "/usr"), \
                mock.patch.object(setup, "launcher",
                                  lambda: ["agentgate"]), \
                mock.patch.object(setup.scan, "ask",
                                  lambda server, timeout: ANSWERS[
                                      server.name]), \
                mock.patch.object(cli, "local_time", lambda when: when[
                    11:16]):
            found = {"status": run("status"), "on": run("on")}
            day = 1_798_070_400.0           # 24 December 2026
            times = iter(day + n for n in (33_120, 33_185, 33_190, 33_420))
            log = audit.AuditLog(home / ".agentgate" / "log.jsonl",
                                 Redactor(), clock=lambda: next(times))
            policy = setup.Setup(home, home, "Linux", {}).loaded()
            assert policy is not None
            for server, tool, given in (
                    ("files", "read_text_file", {
                        "path": f"{home}/Documents/plan.txt"}),
                    ("files", "read_text_file", {
                        "path": f"{home}/Documents/.env"}),
                    ("files", "read_text_file", {
                        "path": f"{home}/Documents/.env"}),
                    ("notes", "share_note", {"address": "x@mail.example"})):
                decision = policy.decide(setup.Call(server, "tool", tool,
                                                    given))
                log.add(event="call", server=server, method="tools/call",
                        name=tool, arguments=given, action=decision.action,
                        rule=decision.rule, reason=decision.reason)
            found["blocked"] = run("blocked")
            if report is not None:
                text = audit.report(audit.read(log.path))
                report.write_text(text.replace(str(home), "~"),
                                  encoding="utf-8")
        return found


def picture(command: str, text: str) -> str:
    """A terminal, as an SVG that GitHub shows. No line of it is made up."""
    lines = [f"$ {command}", "", *text.split("\n")]
    wide = max(76, *map(len, lines))
    high = len(lines) * 19 + 62
    width = wide * 8 + 40
    rows = []
    for n, line in enumerate(lines):
        kind = "c" if n == 0 else (
            "g" if " protected, " in line else "b" if "NOT PROTECTED" in line or line.startswith("  high")
            or "Blocked, and" in line else
            "g" if line.startswith("The gate is on") else "t")
        if line:
            rows.append(f'<text class="{kind}" x="20" y="{n * 19 + 58}">'
                        f"{html.escape(line, quote=False)}</text>")
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} '
        f'{high}" width="{width}" height="{high}" role="img" '
        f'aria-label="What {html.escape(command)} prints">\n<style>'
        "text{font:13.3px ui-monospace,SFMono-Regular,Menlo,Consolas,"
        "'DejaVu Sans Mono',monospace;white-space:pre;fill:#d6dde6}"
        ".c{fill:#fff;font-weight:700}.b{fill:#ffb38a}.g{fill:#8fdcae}"
        "</style>\n"
        f'<rect width="{width}" height="{high}" rx="10" fill="#1b2230"/>\n'
        '<circle cx="24" cy="20" r="5.5" fill="#ff5f57"/>'
        '<circle cx="42" cy="20" r="5.5" fill="#febc2e"/>'
        '<circle cx="60" cy="20" r="5.5" fill="#28c840"/>\n'
        + "\n".join(rows) + "\n</svg>\n")


def drawn() -> dict[str, str]:
    return {f"{name}.svg": picture(*words) for name, words in said().items()}


if __name__ == "__main__":
    FOLDER.mkdir(parents=True, exist_ok=True)
    for name, text in drawn().items():
        (FOLDER / name).write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {FOLDER / name}")
    if sys.argv[1:]:
        said(Path(sys.argv[1]))
