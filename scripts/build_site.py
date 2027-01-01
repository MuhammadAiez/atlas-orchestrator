"""Build the website in docs/ from what the programs say.

    python scripts/build_site.py

The requests at the counter, the two tables, the odds and the times of the calls
are not written down here: AgentGate, sqlguard, critpath, wellcheck, recollect,
jobcheck, orchestra and luckcheck are asked, on the same made-up examples as in their
guides. The guides themselves become pages. The templates are in
``scripts/site``, and the styles, the script and the fonts in ``docs/site``.
``tests/test_site.py`` builds it all again and fails if a page is out of date.
"""

from __future__ import annotations

import html
import io
import json
import re
import sys
import tempfile
import textwrap
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import draw_guide  # noqa: E402
from atlas import catalog, systems  # noqa: E402
from atlas.pii import Personal  # noqa: E402
from atlas.redact import MARK as TAKEN  # noqa: E402
from atlas.systems import agentgate_setup, critpath, sqlguard  # noqa: E402
from atlas.systems import critpath_files, critpath_show  # noqa: E402
from atlas.systems import jobcheck  # noqa: E402
from atlas.systems import agentgate_known  # noqa: E402
from atlas.systems import jobcheck_show, jobcheck_signs  # noqa: E402
from atlas.systems import jobcheck_text  # noqa: E402
from atlas.systems import luckcheck_rules, luckcheck_show  # noqa: E402
from atlas.systems import orchestra_boss, orchestra_plan  # noqa: E402
from atlas.systems import recollect, recollect_files  # noqa: E402
from atlas.systems import recollect_show, recollect_store  # noqa: E402
from atlas.systems.critpath_plan import DAY, Network, moment  # noqa: E402
from atlas.systems.sqlguard_check import QueryRefused  # noqa: E402
from atlas.systems.wellcheck_rhythm import (  # noqa: E402
    ANSWER, MINUTE, SLOTS, STEP)

DOCS = ROOT / "docs"
TEMPLATES = ROOT / "scripts" / "site"
HOME = "https://muhammadaiez.github.io/atlas-orchestrator/"
GITHUB = "https://github.com/MuhammadAiez/atlas-orchestrator"
CATALOGUE = "https://github.com/MuhammadAiez/agent-atlas"
#: Each guide and the colour of its paper.
GUIDES = {"agentgate": ("AgentGate", "pink"), "sqlguard": ("sqlguard",
          "canary"), "critpath": ("critpath", "white"),
          "wellcheck": ("wellcheck", "mint"),
          "recollect": ("recollect", "buff"),
          "jobcheck": ("jobcheck", "sky"),
          "orchestra": ("orchestra", "lilac"),
          "luckcheck": ("luckcheck", "news")}
RUNS = 2000
#: Nothing may be loaded from another place, and no style or script may be in
#: the page itself.
POLICY = ('<meta http-equiv="Content-Security-Policy" content="default-src '
          "'none'; img-src 'self'; style-src 'self'; script-src 'self'; "
          "font-src 'self'; base-uri 'none'; form-action 'none'\">")
esc = html.escape


# ---------------------------------------------------------------------------
# What the programs say
# ---------------------------------------------------------------------------

def gated() -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Three requests to AgentGate, and what it makes of every tool."""
    asked, tools = [], []
    with draw_guide.person() as (home, run):
        run("on")
        policy = draw_guide.chosen(home)
        for name, server, tool, given in (
                ("Open a file of passwords", "files", "read_text_file",
                 {"path": f"{home}/Documents/.env"}),
                ("Read the project plan", "files", "read_text_file",
                 {"path": f"{home}/Documents/plan.txt"}),
                ("Share my notes", "notes", "share_note",
                 {"address": "x@mail.example"})):
            made = policy.decide(agentgate_setup.Call(server, "tool", tool,
                                                      given))
            text = " ".join([tool, *given.values()]).replace(str(home), "~")
            asked.append({
                "name": name, "tool": "AgentGate", "text": text,
                "passed": "yes" if made.allowed else "",
                "why": made.reason + (" It is written down in the log."
                                      if made.action == "log" else "")})
        for server, found in draw_guide.ANSWERS.items():
            for tool, about in found.items():
                given = {name: "x" for name in about["inputSchema"][
                    "properties"]}
                made = policy.decide(agentgate_setup.Call(
                    server, "tool", tool, given))
                tools.append({"name": f"{server} / {tool}",
                              "passed": "yes" if made.allowed else "",
                              "why": "" if made.allowed else made.reason})
    return asked, tools


def guarded() -> tuple[list[dict[str, str]], list[list[Any]],
                       dict[str, Any]]:
    """Three questions to sqlguard; what is in the database, and what of it
    a model is given."""
    with tempfile.TemporaryDirectory() as folder:
        shop = Path(folder) / "shop.db"
        draw_guide.write_shop(shop)
        look = "SELECT id, name, email, city FROM customers"
        guard = sqlguard.Guard(sqlguard.SQLite(shop), people=Personal())
        bare = sqlguard.Guard(sqlguard.SQLite(shop))
        asked = []
        for name, sql in (("Delete a table", "DROP TABLE orders"),
                          ("Look up customers", look),
                          ("Add up every order",
                           "SELECT sum(total) FROM orders")):
            try:
                rows = guard.ask(sql)["rows"]
                why, passed = "It is given: " + "; ".join(
                    ", ".join(map(str, row)) for row in rows) + ".", "yes"
            except QueryRefused as exc:
                why = exc.reason[0].upper() + exc.reason[1:] + "."
                passed = ""
            asked.append({"name": name, "tool": "sqlguard", "text": sql,
                          "passed": passed, "why": why})
        return asked, bare.ask(look)["rows"], guard.ask(look)


def played() -> dict[str, Any]:
    """The odds of critpath's sample: as planned, and in the two ways that it
    suggests itself."""
    with tempfile.TemporaryDirectory() as folder:
        found = critpath_show.write_sample(Path(folder))
        plan = critpath_files.load(found[0]).plan
        habits = critpath.Habits([plan, *(critpath_files.load(p).plan
                                          for p in found[1:3])])
    free = ["Electrical", "Plumbing", "Drywall", "Painting"]
    ideas = critpath.suggest(plan, habits, free)
    ways = [("As planned", plan)]
    for idea in ideas:
        areas = [re.sub(r"^(Do|Bring a second crew for) (.*?)( before .*|,"
                        r" which .*)$", r"\2", m.text) for m in idea.moves]
        ways.append((" and ".join(areas) + " first" if idea.moves[0].kind
                     == "swap" else "A second crew for " + " and ".join(
                         areas), idea.plan))
    made = [(name, critpath.forecast(p, habits, RUNS), p)
            for name, p in ways]
    first = int(min(plan.target or 0, *(f.ends[0] for _, f, _ in made))
                // DAY) - 3
    last = int(max(f.ends[-1] for _, f, _ in made) // DAY) + 1
    return {
        "first": f"{moment(first * DAY):%Y-%m-%d}",
        "promised": int((plan.target or 0) // DAY) - first, "runs": RUNS,
        "project": plan.name, "target": critpath.shown(plan.target or 0),
        "plans": [{
            "name": name,
            "days": [Counter(int(e // DAY) - first for e in f.ends)[n]
                     for n in range(last - first + 1)],
            "planned": int(max(Network(p).forward()[1]) // DAY) - first,
            "blame": [[r.task.name, round(r.days, 1)] for r in f.risks[:3]]}
            for name, f, p in made]}


def quiet() -> dict[str, Any]:
    """After how many minutes of quiet wellcheck asks, for each five minutes
    of the day, and what one limit for the whole day would be."""
    home = draw_guide.rhythm()
    midnight = home.clock.at(datetime(2026, 11, 20), 0)
    best = next(r for r in home.results if r.margin == home.margin)
    return {"limits": [round(home.limit(midnight + n * STEP) / MINUTE)
                       for n in range(SLOTS)],
            "plain": round(home.plain(best.calls).margin / MINUTE),
            "answer": ANSWER // MINUTE, "days": home.days}


#: What somebody might ask, and the words that they type for it.
QUESTIONS = (("Which nights is the cabin ours?", "red cabin"),
             ("How did I save my sourdough?", "sourdough oven light"),
             ("What did I promise myself about work?", "promised myself"),
             ("What stopped the knee pain?", "knee shoes"),
             ("Where did I use my cloud key?", "cloud key"))


def looked_up() -> list[dict[str, Any]]:
    """What recollect finds first in the sample for each question."""
    with tempfile.TemporaryDirectory() as folder:
        store = recollect_store.Store(Path(folder) / "memory.db")
        for path in recollect_show.write_sample(Path(folder) / "sample"):
            for chat in recollect_files.Reading(path):
                store.add(chat, keep=True)
        found = []
        for asked, words in QUESTIONS:
            one = store.find(words, 1)[0]
            found.append({
                "asked": asked, "words": words, "title": one.title,
                "from": recollect.NAMES[one.source],
                "date": recollect._date(one.began),
                "said": [("Ada" if me else "AI", recollect.snippet(
                    text, words, 230)) for _, me, _, text in one.turns[:2]]})
        store.close()
        return found


def _marked(text: str, words: str) -> str:
    """The text with what was searched for underlined, and what recollect
    left out as a black bar."""
    stems = "|".join(re.escape(w[:max(4, len(w) - 2)])
                     for w in recollect_store.words_of(words))
    text = re.sub(rf"\b((?:{stems})\w*)", r"<b>\1</b>", esc(text), flags=re.I)
    return text.replace(esc(TAKEN), f"<mark>{esc(TAKEN)}</mark>")


#: Which of jobcheck's made-up posts are shown, and as what.
POSTS = (("message.txt", "A message from Laura"),
         ("assistant.html", "A page with a secret"),
         ("designer.txt", "A short post"), ("data.txt", "An honest one"))
VERDICT = {"stop": ("Stop", "refused"), "careful": ("Ask first", "asked"),
           "nothing found": ("No proof", "asked")}


def judged() -> list[dict[str, Any]]:
    """What jobcheck says of four posts, with its quotations marked in them."""
    found = []
    for file, name in POSTS:
        said = jobcheck_signs.check(jobcheck_text.of_text(
            jobcheck_show.SAMPLE[file]))
        text = esc(said.post.text, False)
        for sign in said.signs:
            words = r"\s+".join(map(re.escape, esc(
                sign.words, False).split()))
            text = re.sub(rf"(?<!<b>)({words})", r"<b>\1</b>", text, count=1)
        found.append({
            "name": name, "text": text, "verdict": said.verdict,
            "hidden": [h.text for h in said.hidden],
            "signs": [s.title for s in said.signs],
            "missing": [jobcheck_signs.QUESTIONS[m] for m in said.missing]})
    return found


def spoken(text: str) -> str:
    """What orchestra's boss says back to a sentence."""
    known = orchestra_plan.Known(("Holiday 2024", "Garden"), ("Kitchen",))
    steps = orchestra_plan.understand(text, known)
    if not steps:
        return orchestra_plan.FAILED
    said = orchestra_boss.words(steps, 0)
    return f"{said[0].upper()}{said[1:]}."


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

def _filled(template: str, **parts: str) -> str:
    """A template with every ``{name}`` in it replaced, and none left."""
    text = (TEMPLATES / template).read_text(encoding="utf-8")
    wanted = set(re.findall(r"\{(\w+)\}", text))
    if wanted != set(parts):
        raise SystemExit(f"{template}: {sorted(wanted ^ set(parts))}")
    return re.sub(r"\{(\w+)\}", lambda m: parts[m[1]], text)


def _table(columns: list[str], rows: list[list[Any]]) -> str:
    head = "".join(f'<th scope="col">{esc(c)}</th>' for c in columns)

    def cell(value: Any) -> str:
        text = esc(str(value))
        return f"<mark>{text}</mark>" if text.startswith("[") else text
    body = "\n".join("<tr>" + "".join(
        f"<td>{cell(v)}</td>" for v in row) + "</tr>" for row in rows)
    return f"<thead><tr>{head}</tr></thead>\n<tbody>\n{body}\n</tbody>"


def _stamp(passed: str, size: str = "stamp") -> str:
    word = "Passed" if passed else "Refused"
    return f'<strong class="{size} {word.lower()}">{word}</strong>'


def _letter(number: int, post: dict[str, Any]) -> str:
    word, kind = VERDICT[post["verdict"]]
    lines = "".join(f"<p>{' '.join(part.split())}</p>"
                    for part in re.split(r"\n{2,}", post["text"]))
    hidden = "".join(f'<p class="secret">{esc(h, False)}<small>This is not '
                     f"shown on the page.</small></p>" for h in post["hidden"])
    says = post["signs"] or ["Nothing wrong was found in the words"]
    asks = post["missing"][:3]
    return (
        f'<article class="letter" id="letter{number}">\n<div class="post">'
        f"{lines}{hidden}</div>\n<div class=\"found\">\n"
        f'<h3>What jobcheck finds</h3>\n<ul>' + "".join(
            f"<li>{esc(s)}</li>" for s in says) + "</ul>\n"
        + ("<h3>What to ask</h3>\n<ul>" + "".join(
            f"<li>{esc(a)}</li>" for a in asks) + "</ul>\n"
           if asks and post["verdict"] != "stop" else "")
        + f'<strong class="stamp {kind}">{word}</strong>\n</div>\n</article>')


#: What is stamped on an idea, and in which colour.
LUCK = {"no": ("No", "refused"), "maybe luck": ("Maybe luck", "asked"),
        "more than luck": ("More than luck", "passed"),
        "not to be believed": ("Impossible", "refused")}


def _ticket(number: int, name: str, said: Any) -> str:
    word, kind = LUCK[said.verdict]
    chance = said.chance
    often = "fewer than 1 in 100" if chance < .01 else \
        f"{chance * 100:.0f} in 100"
    return (
        f'<article class="ticket" id="ticket{number}">\n'
        + luckcheck_show.drawing(said, name, 400, 290) + "\n"
        f"<dl><dt>The idea</dt><dd>{said.idea.end:,.0f}</dd>\n"
        f"<dt>Holding</dt><dd>{said.hold.end:,.0f}</dd>\n"
        f"<dt>As good by luck</dt><dd>{often}</dd></dl>\n"
        f'<strong class="stamp {kind}">{word}</strong>\n</article>')


def index() -> str:
    gate, tools = gated()
    guard, rows, given = guarded()
    odds = played()
    home = quiet()
    asked = [guard[0], gate[0], guard[1], gate[1], guard[2], gate[2]]
    slips = "\n".join(
        f'<input type="radio" name="slip" id="ask{n}"'
        f'{" checked" if n == 1 else ""}><label for="ask{n}">'
        f'{esc(a["name"])}</label>' for n, a in enumerate(asked, 1))
    sheets = "\n".join(
        f'<article class="sheet" id="sheet{n}">\n<h2>{esc(a["name"])}</h2>\n'
        f'<dl><dt>Request</dt><dd><code>{esc(a["text"])}</code></dd>\n'
        f'<dt>Checked by</dt><dd>{a["tool"]}</dd>\n'
        f'<dt>Answer</dt><dd>{esc(a["why"])}</dd></dl>\n'
        f'{_stamp(a["passed"])}\n</article>'
        for n, a in enumerate(asked, 1))
    helpers = "\n".join(
        f'<tr><td><code>{esc(t["name"])}</code>'
        + (f'<small>{esc(t["why"])}</small>' if t["why"] else "")
        + f'</td><td>{_stamp(t["passed"], "tick")}</td></tr>' for t in tools)
    ways = "\n".join(
        f'<input type="radio" name="plan" id="plan{n}" value="{n}"'
        f'{"" if n else " checked"}><label for="plan{n}">{esc(p["name"])}'
        f"</label>" for n, p in enumerate(odds["plans"]))
    memories = looked_up()
    questions = "\n".join(
        f'<input type="radio" name="card" id="card{n}"'
        f'{" checked" if n == 1 else ""}><label for="card{n}">'
        f'{esc(m["asked"])}</label>' for n, m in enumerate(memories, 1))
    cards = "\n".join(
        f'<article class="card" id="found{n}">\n<h3>{esc(m["title"])}</h3>\n'
        f'<p class="from">{m["from"]}, {m["date"]}</p>\n<dl>' + "".join(
            f'<dt>{who}</dt><dd>{_marked(text, m["words"])}</dd>'
            for who, text in m["said"])
        + f'</dl>\n<p class="typed"><code>recollect find {esc(m["words"])}'
          f'</code></p>\n</article>' for n, m in enumerate(memories, 1))
    posts = judged()
    offers = "\n".join(
        f'<input type="radio" name="offer" id="offer{n}"'
        f'{" checked" if n == 1 else ""}><label for="offer{n}">'
        f'{esc(p["name"])}</label>' for n, p in enumerate(posts, 1))
    letters = "\n".join(_letter(n, p) for n, p in enumerate(posts, 1))
    counts = systems.coverage()
    music = "\n".join(
        f'<figure class="score" id="music{n}">{draw_guide.score(learned)[0]}'
        "</figure>" for n, learned in enumerate((False, True), 1))
    ideas = draw_guide.ideas()
    bets = "\n".join(
        f'<input type="radio" name="bet" id="bet{n}"'
        f'{" checked" if n == 1 else ""}><label for="bet{n}">{esc(name)}'
        "</label>" for n, (name, _) in enumerate(ideas, 1))
    tickets = "\n".join(_ticket(n, name, said)
                        for n, (name, said) in enumerate(ideas, 1))
    sentences = "\n".join(f"<dt>{esc(text)}</dt><dd>{esc(spoken(text))}</dd>"
                          for text in draw_guide.SENTENCES)
    kept = {s.slug: s for s in systems.runnable()}
    lines = []
    for one in sorted(catalog.systems(), key=lambda s: (
            s.slug not in kept, s.name.lower())):
        runs = kept.get(one.slug)
        said = (f"{len(runs.enforced)} of {len(runs.rules)} rules kept"
                if runs else "a design")
        lines.append(
            f'<li{"" if runs else " class=design"}><a href="{CATALOGUE}/blob/'
            f'main/agents/{one.slug}.md">{esc(one.name)}</a> <span>{said}'
            f"</span></li>")
    return _filled(
        "index.html", policy=POLICY, home=HOME, github=GITHUB,
        catalogue=CATALOGUE, slips=slips, sheets=sheets, helpers=helpers,
        before=_table(given["columns"], rows),
        after=_table(given["columns"], given["rows"]), plans=ways,
        project=esc(odds["project"]), promised=odds["target"],
        questions=questions, cards=cards, offers=offers, letters=letters,
        music=music, sentences=sentences,
        bets=bets, tickets=tickets,
        days=str(home["days"]), runs=f"{odds['runs']:,}", all=str(counts["systems_catalogued"]),
        running=str(counts["systems_runnable"]),
        enforced=str(counts["rules_enforced"]),
        rules=str(counts["rules_catalogued"]), systems="\n".join(lines),
        data=json.dumps({**odds, "quiet": home}, separators=(",", ":")).replace("<", "\\u003c"))


def _where(link: str) -> str:
    """Another guide is a page here, and a file of the project is on GitHub."""
    if link.startswith("../"):
        return f"{GITHUB}/blob/main/{link[3:]}"
    return re.sub(r"^(\w+)\.md\b", r"\1.html", link)


def _inline(text: str) -> str:
    """Links, code and bold in one line of Markdown."""
    parts = re.split(r"(`[^`]+`|(?<!!)\[(?:`[^`]+`|[^\]`])+\]\([^)]+\))", text)
    for n, part in enumerate(parts):
        if n % 2 and part[0] == "`":
            parts[n] = f"<code>{esc(part[1:-1], False)}</code>"
        elif n % 2:
            words, _, link = part[1:-1].rpartition("](")
            parts[n] = f'<a href="{_where(link)}">{_inline(words)}</a>'
        else:
            parts[n] = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>",
                              esc(part, False))
    return "".join(parts)


def _picture(alt: str, where: str) -> str:
    size = ""
    if where.endswith(".svg"):
        found = re.search(r'width="(\d+)" height="(\d+)"', (
            DOCS / where).read_text(encoding="utf-8"))
        if found:
            size = f' width="{found[1]}" height="{found[2]}"'
    return (f'<p class="picture"><img src="{where}"{size} loading="lazy" '
            f'alt="{esc(alt)}"></p>')


def markdown(text: str) -> str:
    """The Markdown that the guides are written in, as HTML."""
    out: list[str] = []
    blocks = re.split(r"\n{2,}(?![^\n]*\n?```\Z)", text.strip() + "\n")
    # a fence may have empty lines in it
    joined: list[str] = []
    for block in blocks:
        if joined and joined[-1].count("```") % 2:
            joined[-1] += "\n\n" + block
        else:
            joined.append(block)
    for block in joined:
        block = block.strip("\n")
        if block.startswith("```"):
            code = block.split("\n", 1)[1].rsplit("```", 1)[0].rstrip("\n")
            out.append(f'<pre tabindex="0"><code>{esc(code, False)}'
                       f"</code></pre>")
        elif found := re.match(r"(#+) (.*)", block):
            level = len(found[1])
            ident = re.sub(r"\W+", "-", found[2].lower()).strip("-")
            out.append(f'<h{level} id="{ident}">{_inline(found[2])}'
                       f"</h{level}>")
        elif found := re.fullmatch(r"!\[([^\]]*)\]\(([^)]+)\)", block):
            out.append(_picture(found[1], found[2]))
        elif re.match(r"(-|\d+\.) ", block):
            tag = "ul" if block[0] == "-" else "ol"
            items = re.split(r"\n(?=(?:-|\d+\.) )", block)
            out.append(f"<{tag}>\n" + "\n".join(
                "<li>" + _inline(" ".join(re.sub(
                    r"^(-|\d+\.) ", "", i).split())) + "</li>"
                for i in items) + f"\n</{tag}>")
        elif block.startswith("|"):
            rows = [[_inline(c.strip()) for c in re.split(
                r"(?<!\\)\|", line.strip("|"))] for line in block.split("\n")]
            head = "".join(f'<th scope="col">{c}</th>' if c else "<td></td>"
                           for c in rows[0])
            body = "\n".join("<tr>" + "".join(f"<td>{c}</td>" for c in row)
                             + "</tr>" for row in rows[2:])
            out.append(
                '<table class="ledger">'
                + (f"<thead><tr>{head}</tr></thead>" if any(rows[0]) else "")
                + f"\n<tbody>\n{body}\n</tbody></table>")
        else:
            out.append(f"<p>{_inline(' '.join(block.split()))}</p>")
    return "\n".join(out)


#: The pages on which the programs run. Python itself is in docs/python, and
#: WebAssembly needs a word of its own in the rule. The worker is a blob, since
#: only then does the rule hold for it, too.
ALIVE = POLICY.replace("script-src 'self'", (
    "script-src 'self' 'wasm-unsafe-eval'; connect-src 'self'; "
    "worker-src blob:"))
#: What the browser is given of this project: these modules, as they are.
MODULES = ("_version", "console", "errors", "mcp", "redact", "secrets",
           "systems/in_browser", "systems/agentgate_config",
           "systems/agentgate_known", "systems/agentgate_scan",
           "systems/jobcheck", "systems/jobcheck_show",
           "systems/jobcheck_signs", "systems/jobcheck_text",
           "systems/luckcheck", "systems/luckcheck_prices",
           "systems/luckcheck_rules", "systems/luckcheck_show",
           "systems/luckcheck_test")


def packed() -> bytes:
    """The modules as one file, the same to the byte wherever it is made."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as made:
        def add(name: str, text: str) -> None:
            entry = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            entry.create_system, entry.external_attr = 3, 0o644 << 16
            made.writestr(entry, text.encode())
        # the package's own __init__ would bring the whole of it along
        for package in ("atlas", "atlas/systems"):
            add(f"{package}/__init__.py",
                '"""Only what the pages of the website need."""\n')
        for name in MODULES:
            add(f"atlas/{name}.py", (ROOT / "atlas" / f"{name}.py").read_text(
                encoding="utf-8"))
    return out.getvalue()


def alive() -> dict[str, str]:
    """The pages on which somebody can try it with something real."""
    front = (TEMPLATES / "index.html").read_text(encoding="utf-8")
    worn = re.search(r'<svg class="defs".*?</svg>', front, re.S)
    assert worn
    given = {"policy": ALIVE, "home": HOME, "github": GITHUB,
             "worn": worn[0]}
    never = "\n".join(
        f"<li><b>{esc(title)}.</b> {esc(why)}</li>"
        for level, _, title, why, *_ in jobcheck_signs._RULES
        if level == jobcheck_signs.STOP)
    shown = {k: jobcheck_show.SAMPLE[k] for k in (
        "message.txt", "designer.txt", "data.txt")}
    words = (luckcheck_rules.__doc__ or "").partition(
        "What there is::\n\n")[2]
    return {
        "is-this-job-real.html": _filled(
            "is-this-job-real.html", **given, never=never, sure="\n".join(
                f"<li>{esc(s)}</li>" for s in jobcheck.SURE),
            data=json.dumps(shown).replace("<", "\\u003c")),
        "was-it-luck.html": _filled(
            "was-it-luck.html", **given, words=esc(textwrap.dedent(
                words).rstrip())),
        "what-can-my-ai-do.html": _filled(
            "what-can-my-ai-do.html", **given,
            count=str(len(agentgate_known.KNOWN)),
            data=json.dumps(agentgate_known.SAMPLE).replace("<", "\\u003c"))}


def guide(name: str) -> str:
    text = (DOCS / f"{name}.md").read_text(encoding="utf-8")
    title = text.partition("\n")[0].lstrip("# ")
    about = " ".join(re.sub(r"[`*]", "", text.split("\n\n")[1]).split())
    links = "\n".join(
        f'<a href="{n}.html"{" aria-current=page" if n == name else ""}>'
        f"{shown}</a>" for n, (shown, _) in GUIDES.items())
    return _filled("guide.html", policy=POLICY, home=HOME, github=GITHUB,
                   name=name, title=esc(title), about=esc(about[:300]),
                   colour=GUIDES[name][1], guides=links, body=markdown(text))


def built() -> dict[str, str]:
    """Every page, by its name in docs/."""
    pages = {"index.html": index(), **alive(), **{
        f"{name}.html": guide(name) for name in GUIDES}}
    places = "".join(f"<url><loc>{HOME}{'' if n == 'index.html' else n}"
                     f"</loc></url>\n" for n in pages)
    return {**pages, ".nojekyll": "", "sitemap.xml": (
        '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.'
        f'sitemaps.org/schemas/sitemap/0.9">\n{places}</urlset>\n')}


if __name__ == "__main__":
    (DOCS / "python" / "atlas.zip").write_bytes(packed())
    print("wrote docs/python/atlas.zip")
    for name, text in built().items():
        (DOCS / name).write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote docs/{name}")
