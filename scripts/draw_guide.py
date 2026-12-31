"""Draw the terminal pictures in docs/ from what the programs say.

    python scripts/draw_guide.py [report.html]

For AgentGate it makes a home for somebody with two servers, runs the real
commands there, and draws what they print. The servers' answers are written
down here, so that nothing is downloaded or started. For sqlguard it makes a
shop's database, for critpath a made-up building, for wellcheck a home, and for
recollect a year of somebody's chats, and for jobcheck some posts, and for
orchestra a folder, sentences and four phones on a clock that is only counted.
luckcheck is given made-up prices.
``tests/test_guide.py``
draws them again and fails if a picture is not what the program says now.
"""

from __future__ import annotations

import contextlib
import html
import io
import json
import os
import random
import re
import sqlite3
import sys
import tempfile
import textwrap
import warnings
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from atlas.redact import Redactor  # noqa: E402
from atlas.systems import agentgate  # noqa: E402
from atlas.systems import agentgate_audit as audit  # noqa: E402
from atlas.systems import agentgate_cli as cli  # noqa: E402
from atlas.systems import agentgate_setup as setup  # noqa: E402
from atlas.systems import critpath, critpath_show  # noqa: E402
from atlas.systems import jobcheck, jobcheck_show  # noqa: E402
from atlas.systems import luckcheck, luckcheck_show  # noqa: E402
from atlas.systems import orchestra  # noqa: E402
from atlas.systems import luckcheck_prices, luckcheck_rules  # noqa: E402
from atlas.systems import luckcheck_test  # noqa: E402
from atlas.systems.orchestra_share import Learned, Turns  # noqa: E402
from atlas.systems.phone_orchestra_under_laptop_command import (  # noqa: E402
    played)
from atlas.systems import recollect, recollect_show  # noqa: E402
from atlas.systems import wellcheck, wellcheck_show  # noqa: E402
from atlas.systems.agentgate_policy import Policy  # noqa: E402
from atlas.systems import sqlguard  # noqa: E402
from atlas.systems.wellcheck_rhythm import Clock, Rhythm  # noqa: E402

FOLDER = ROOT / "docs"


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


@contextlib.contextmanager
def heard() -> Iterator[io.StringIO]:
    """All that a program says, and nothing that Python says of others: it
    warns at any moment of a file that was left open somewhere else."""
    out = io.StringIO()
    with warnings.catch_warnings(), contextlib.redirect_stdout(out), \
            contextlib.redirect_stderr(out):
        warnings.simplefilter("ignore", ResourceWarning)
        yield out


@contextlib.contextmanager
def person() -> Iterator[tuple[Path, Callable[..., tuple[str, str]]]]:
    """The home of somebody with two servers, and what runs AgentGate there."""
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
            yield home, run


def chosen(home: Path) -> Policy:
    """The policy that AgentGate has made there."""
    policy = setup.Setup(home, home, "Linux", {}).loaded()
    assert policy is not None
    return policy


def said(report: Path | None = None) -> dict[str, tuple[str, str]]:
    """Each picture's name, with the command and what it prints. The same log
    as a web page is written to ``report``, for ``report.png``."""
    with person() as (home, run):
        found = {"status": run("status"), "on": run("on")}
        day = 1_798_070_400.0           # 24 December 2026
        times = iter(day + n for n in (33_120, 33_185, 33_190, 33_420))
        log = audit.AuditLog(home / ".agentgate" / "log.jsonl",
                             Redactor(), clock=lambda: next(times))
        policy = chosen(home)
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


def write_shop(shop: Path) -> None:
    """Two customers, and 250,000 orders."""
    with contextlib.closing(sqlite3.connect(shop)) as line:
        line.executescript(
            "CREATE TABLE customers(id INTEGER PRIMARY KEY, name TEXT, "
            "email TEXT, city TEXT);"
            "CREATE TABLE orders(id INTEGER PRIMARY KEY, customer_id "
            "INTEGER, placed TEXT, total REAL);"
            "CREATE INDEX by_customer ON orders(customer_id);"
            "INSERT INTO customers VALUES (1, 'Ada Park', "
            "'ada@mail.example', 'Oslo'), (2, 'Bo Lind', "
            "'bo@mail.example', 'Lahore');"
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 "
            "FROM n WHERE i < 250000) INSERT INTO orders SELECT i, "
            "i % 2 + 1, '2026-07-01', 10 FROM n;")
        line.commit()


def asked() -> dict[str, tuple[str, str]]:
    """What sqlguard says of a small shop: the pictures' names, commands and
    texts."""
    with tempfile.TemporaryDirectory() as folder:
        shop = Path(folder).resolve() / "shop.db"
        write_shop(shop)

        def run(*words: str) -> tuple[str, str]:
            with heard() as out, mock.patch.dict(os.environ, {
                    "SQLGUARD_LOG": str(shop.with_name("log.jsonl"))}):
                sqlguard.main([words[0], str(shop), *words[1:]])
            shown = [f'"{w}"' if " " in w else w for w in words[1:]]
            return " ".join(["sqlguard", words[0], "shop.db", *shown]), \
                out.getvalue().expandtabs(12).strip("\n")
        return {
            "query": run("query", "SELECT id, name, email, city FROM "
                         "customers"),
            "large": run("check", "SELECT sum(total) FROM orders"),
            "drop": run("check", "DROP TABLE orders")}


def scheduled() -> tuple[dict[str, tuple[str, str]], str]:
    """What critpath says of its sample, and the page it writes."""
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        critpath_show.write_sample(home)
        old = ["--history", "finished-1.xml", "--history", "finished-2.xml"]

        def run(*words: str) -> tuple[str, str]:
            given = [str(home / w) if (home / w).exists() or w.endswith(
                (".html", ".json")) else w for w in words]
            with heard() as out:
                critpath.main(given)
            shown = " ".join(words).replace(" ".join(old), "--history "
                                            "finished-1.xml ...")
            text = out.getvalue().replace(str(home) + "/", "")
            return f"critpath {shown}", text.strip("\n")
        crews = [w for t in ("Electrical", "Plumbing", "Drywall", "Painting")
                 for w in ("--any-order", t)]
        command, text = run("suggest", "plan.xml", *old, *crews, "--save",
                            "proposal.json")
        found = {
            "forecast": run("forecast", "plan.xml", *old),
            "suggest": (command.partition(" --any-order")[0]
                        + " --any-order Electrical ...",
                        text.partition("\n\nNumber")[0])}
        run("forecast", "plan.xml", *old, "--html", "report.html")
        return found, (home / "report.html").read_text("utf-8")


def lived() -> tuple[tuple[str, str], str]:
    """What wellcheck says of its made-up home, and the page it writes."""
    clock = Clock(timezone.utc)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "history.csv"
        with open(path, "w", newline="", encoding="utf-8") as handle:
            wellcheck.write_csv(handle, wellcheck_show.made_up(
                3, date(2026, 9, 20), 60, clock))
        page = Path(folder) / "report.html"
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(
                wellcheck, "Clock", lambda: clock):
            wellcheck.main(["check", str(path), "--door", "front_door",
                            "--html", str(page)])
        return ("wellcheck check history.csv --door front_door",
                out.getvalue().partition("\n\nThe page")[0].strip("\n")), \
            page.read_text("utf-8")


def remembered() -> dict[str, tuple[str, str]]:
    """What recollect says of Ada's year with three AIs, and what an app that
    suggested two things to it has to wait for."""
    with tempfile.TemporaryDirectory() as folder:
        made = recollect_show.write_sample(Path(folder))
        memory = Path(folder) / "memory"

        def run(*words: str, says: tuple[str, ...] = ()) -> str:
            answers = iter(says)

            def ask(question: str) -> str:
                answer = next(answers)
                print(question + answer)
                return answer
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                recollect.main(["--folder", str(memory), *words], ask)
            return out.getvalue().strip("\n")
        read = "\n".join(run("import", "--keep", str(p)) for p in made)
        found = run("find", "red cabin")
        store = recollect.Store(memory / "memory.db", lambda: datetime(
            2026, 11, 2, 10, tzinfo=timezone.utc).timestamp())
        store.suggest("Ada starts at the ferry company on 1 September.",
                      "claude-code")
        store.suggest("Ada likes long answers.", "claude-code")
        store.close()
        return {
            "import": ("recollect import --keep *.zip", read),
            "find": ("recollect find red cabin", found),
            "review": ("recollect review", run("review", says=("yes", "no")))}


def judged() -> dict[str, tuple[str, str]]:
    """What jobcheck says of its made-up posts."""
    with tempfile.TemporaryDirectory() as folder:
        jobcheck_show.write_sample(Path(folder))

        def run(*words: str) -> str:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                jobcheck.main(list(words))
            return out.getvalue().strip("\n")
        return {
            "check": ("jobcheck check message.txt", run(
                "check", f"{folder}/message.txt").partition(
                    "\n\n  [look] You are chosen")[0] + "\n\n  ..."),
            "compare": ("jobcheck compare posts/", run("compare", folder)),
            "ask": ("jobcheck ask designer.txt", run(
                "ask", f"{folder}/designer.txt"))}


def lucky() -> dict[str, tuple[str, str]]:
    """What luckcheck says of three ideas on made-up prices."""
    with tempfile.TemporaryDirectory() as folder:
        luckcheck_show.write_sample(Path(folder))

        def run(verb: str, *said: str) -> str:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                luckcheck.main([verb, f"{folder}/harbour.csv", *said])
            return out.getvalue().strip("\n")
        return {
            "check": ('luckcheck check harbour.csv --hold "price > '
                      'average(200)"', run("check", "--hold",
                                           "price > average(200)")),
            "vary": ("luckcheck check harbour.csv --hold \"average(a) > "
                     "average(b)\" --vary ...", run(
                         "check", "--hold", "average(a) > average(b)",
                         "--vary", "a=5,10,20,50", "--vary",
                         "b=60,100,150,200")),
            "guru": ("luckcheck trades harbour.csv guru.csv", run(
                "trades", f"{folder}/guru.csv"))}


def ideas() -> list[tuple[str, luckcheck_test.Result]]:
    """Four ideas, by the name that they have on the website."""
    with tempfile.TemporaryDirectory() as folder:
        luckcheck_show.write_sample(Path(folder))
        harbour, tides = (luckcheck_prices.load(Path(folder) / f"{n}.csv")
                          for n in ("harbour", "tides"))
        guru = luckcheck.orders((Path(folder) / "guru.csv").read_text())
    rule, terms = luckcheck_rules.rule, luckcheck_test.Terms()
    return [
        ("The 200-day average", luckcheck_test.check(
            harbour, terms, rule("price > average(200)"))),
        ("The best of 16 averages", luckcheck_test.check(
            harbour, terms, rule("average(a) > average(b)"), vary={
                "a": [5, 10, 20, 50], "b": [60, 100, 150, 200]})),
        ("A trend that is there", luckcheck_test.check(
            tides, terms, rule("price > average(50)"))),
        ("A guru's list", luckcheck_test.replay(harbour, guru, terms)[0])]


#: The phones of the score, and the seconds that each needs for a megapixel.
PLAYERS = (("New phone", .25), ("Kitchen phone", .5), ("Old tablet", .9),
           ("Very old phone", 2.2))
SENTENCES = (
    "Make the holiday photos smaller for email",
    "In twenty minutes tell the kitchen to take the pills",
    "Shrink the garden photos and then say that they are ready",
    "Shrink the garden photos and delete the originals")


def understood() -> dict[str, tuple[str, str]]:
    """What orchestra makes of some sentences."""
    with tempfile.TemporaryDirectory() as folder:
        orchestra.sample(Path(folder))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            for text in SENTENCES:
                print(f'"{text}"')
                orchestra.main(["plan", f"{folder}/photos", text, "--phones",
                                "Kitchen"])
                print()
        return {"plan": ('orchestra plan photos/ "..."',
                         out.getvalue().strip("\n"))}


def score(learned: bool) -> tuple[str, float]:
    """24 photos on four phones, as a score, and when it ends. Both ways are
    drawn on one scale."""
    luck = random.Random(5)
    sizes = [luck.choice((8, 12, 12, 16)) for _ in range(24)]
    paces = [pace for _, pace in PLAYERS]
    known = {f"p{n}": {"x": pace} for n, pace in enumerate(paces)}
    ends = played(Turns(), paces, sizes, 5)[0]
    notes: list[tuple[int, float, float]] = []
    end = played(Learned() if learned else Turns(), paces, sizes, 5,
                 known if learned else None, notes)[0]
    wide, left, high = 360, 6, 54
    scale = (wide - 2 * left) / ends
    rows = []
    for n, (name, _) in enumerate(PLAYERS):
        y = n * high + 6
        rows += [f'<path d="M{left} {y + 18 + 5 * k}H{wide - left}" '
                 'stroke="#141a3c" stroke-opacity=".28" stroke-width=".7"/>'
                 for k in range(5)]
        rows += [f'<rect x="{left + a * scale + .6:.1f}" y="{y + 20}" '
                 f'width="{max(1.5, (b - a) * scale - 1.2):.1f}" height="16" '
                 f'rx="2"/>' for who, a, b in sorted(notes) if who == n]
    foot = len(PLAYERS) * high + 2
    x = left + end * scale
    side = ("end", x - 6) if x > wide / 2 else ("start", x + 6)
    rows.append(
        f'<path d="M{x:.1f} 4V{foot + 16}" stroke="#c0142c" '
        f'stroke-width="2.5"/>\n<text class="e" x="{side[1]:.1f}" '
        f'y="{foot + 15}" text-anchor="{side[0]}">Done after {end:.0f} '
        "seconds</text>")
    rows += [f'<text class="n" x="{left}" y="{n * high + 17}">{name}</text>'
             for n, (name, _) in enumerate(PLAYERS)]
    words = "by what each can do" if learned else "one after the other"
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {wide} '
        f'{foot + 22}" role="img" aria-label="24 photos shared '
        f'{words}: done after {end:.0f} seconds">\n' + "\n".join(rows)
        + "\n</svg>", end)


def scores() -> str:
    """Both of them in one picture, for the guide."""
    parts, y = [], 0
    for learned, title in ((False, "One after the other"),
                           (True, "By what each can do")):
        text = score(learned)[0]
        high = int(re.search(r'viewBox="0 0 \d+ (\d+)"', text)[1])
        parts.append(f'<text class="h" x="6" y="{y + 20}">{title}</text>\n'
                     f'<g transform="translate(0 {y + 32})">'
                     + text.partition(">")[2].replace("</svg>", "</g>"))
        y += high + 48
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="-14 -10 388 '
        f'{y + 10}" width="776" height="{2 * y + 20}" role="img" '
        'aria-label="24 photos on four phones, shared in two ways">\n'
        "<style>text{font:11px system-ui,-apple-system,'Segoe UI',"
        "sans-serif;fill:#141a3c}.h{font-weight:700;font-size:15px}"
        ".e{font-weight:700;font-size:13px;fill:#c0142c}"
        ".n{paint-order:stroke;stroke:#fbfbf7;stroke-width:4px}rect{fill:#1f2f9e}"
        "</style>\n"
        f'<path d="M-14 -10h388v{y + 10}h-388z" fill="#fbfbf7"/>\n'
        + "\n".join(parts) + "\n</svg>\n")


def rhythm() -> Rhythm:
    """What is usual in that home."""
    clock = Clock(timezone.utc)
    signs = wellcheck_show.made_up(3, date(2026, 9, 20), 60, clock)
    return Rhythm(signs, signs[-1].at, clock)


def told() -> list[tuple[str, str, str, str]]:
    with tempfile.TemporaryDirectory() as folder:
        return wellcheck_show.story(Path(folder) / "wellcheck")


def messages(found: list[tuple[str, str, str, str]]) -> str:
    """What the phones show, one under the other."""
    wide, y, rows = 720, 20, []
    for at, who, title, text in found:
        lines = textwrap.wrap(text, 78)
        high = 44 + 19 * len(lines)
        esc = html.escape
        rows.append(
            f'<text class="s" x="24" y="{y + 27}">{at}</text>'
            f'<text class="s" x="24" y="{y + 46}">{esc(who)}\'s phone</text>'
            f'<rect x="130" y="{y}" width="{wide - 154}" height="{high}" '
            f'rx="12" fill="#fff" stroke="#d9dee6"/>'
            f'<text class="t" x="148" y="{y + 27}">{esc(title, False)}</text>'
            + "".join(f'<text x="148" y="{y + 48 + 19 * n}">'
                      f'{esc(line, False)}</text>'
                      for n, line in enumerate(lines)))
        y += high + 12
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {wide} '
        f'{y + 8}" width="{wide}" height="{y + 8}" role="img" aria-label="'
        f'What the phones of a family show, one message after the other">\n'
        "<style>text{font:13.5px system-ui,-apple-system,'Segoe UI',"
        "sans-serif;fill:#1c2430}.t{font-weight:700;font-size:15px}"
        ".s{fill:#5d6878}</style>\n"
        f'<rect width="{wide}" height="{y + 8}" rx="10" fill="#f4f6f9"/>\n'
        + "\n".join(rows) + "\n</svg>\n")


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
            or "Blocked, and" in line or line.startswith("Refused") else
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


def charts(page: str, *names: str) -> dict[str, str]:
    """The charts of a page, each as a picture by itself."""
    found = re.findall(r"<svg .*?</svg>", page, re.S)
    colours = dict(re.findall(r"--(\w+):(#\w+)", page.partition("@media")[0]))
    out = {}
    for name, text in zip(names, found):
        text = re.sub(r"var\(--(\w+)\)", lambda m: colours[m[1]], text)
        wide, high = map(int, re.findall(r'viewBox="0 0 (\d+) (\d+)"',
                                         text)[0])
        head, _, rest = text.partition(">")
        head = re.sub(r'viewBox="[^"]*"', (
            f'xmlns="http://www.w3.org/2000/svg" viewBox="-20 -20 '
            f'{wide + 40} {high + 40}" width="{wide + 40}" '
            f'height="{high + 40}"'), head)
        out[f"{name}.svg"] = (
            f"{head}>\n<style>text{{font:12px system-ui,-apple-system,"
            f"'Segoe UI',sans-serif;fill:{colours['soft']}}}</style>\n"
            f'<rect x="-20" y="-20" width="{wide + 40}" height="{high + 40}" '
            f'rx="10" fill="{colours["card"]}" stroke="{colours["line"]}"/>\n'
            + rest.replace("><", ">\n<") + "\n")
    return out


def drawn() -> dict[str, str]:
    texts, page = scheduled()
    check, day = lived()
    return {f"{folder}/{name}.svg": picture(*words) for folder, found in (
        ("agentgate", said()), ("sqlguard", asked()),
        ("critpath", texts), ("wellcheck", {"check": check}),
        ("recollect", remembered()), ("jobcheck", judged()),
        ("orchestra", understood()), ("luckcheck", lucky()))
        for name, words in found.items()} | charts(
            page, "critpath/odds", "critpath/tasks") | charts(
            day, "wellcheck/day") | {
            "wellcheck/calls.svg": messages(told()),
            "orchestra/score.svg": scores(),
            "luckcheck/picture.svg": luckcheck_show.page(ideas()[0][1])}


if __name__ == "__main__":
    for name, text in drawn().items():
        (FOLDER / name).parent.mkdir(parents=True, exist_ok=True)
        (FOLDER / name).write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {FOLDER / name}")
    if sys.argv[1:]:
        said(Path(sys.argv[1]))
