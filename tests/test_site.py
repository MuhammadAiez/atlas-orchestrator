"""The website, held to what the programs do and to what it promises."""

from __future__ import annotations

import html
import importlib.util
import json
import os
import re
import struct
import unittest
from html.parser import HTMLParser
from pathlib import Path

from atlas import catalog, systems

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
PAGES = ("index.html", "agentgate.html", "sqlguard.html", "critpath.html",
         "wellcheck.html", "recollect.html", "jobcheck.html",
         "orchestra.html", "luckcheck.html")


def builder():
    spec = importlib.util.spec_from_file_location(
        "build_site", ROOT / "scripts" / "build_site.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Page(HTMLParser):
    """The links, pictures and words of a page."""

    EMPTY = {"meta", "link", "img", "input", "br"}

    def __init__(self, name: str):
        super().__init__()
        self.links: list[str] = []
        self.loads: list[str] = []
        self.ids: list[str] = []
        self.inline: list[str] = []
        self.open: list[str] = []
        self.wrong: list[str] = []
        self.words = ""
        self.text = (DOCS / name).read_text(encoding="utf-8")
        self.feed(self.text)

    def handle_starttag(self, tag, attrs):
        found = dict(attrs)
        if tag not in self.EMPTY:
            self.open.append(tag)
        if "id" in found:
            self.ids.append(found["id"])
        if tag == "a":
            self.links.append(found["href"])
        elif tag == "link" and found["rel"] != "canonical":
            self.loads.append(found["href"])
        elif "src" in found:
            self.loads.append(found["src"])
        if "style" in found or any(k.startswith("on") for k in found) \
                or tag == "style" or tag == "script" and "src" not in found \
                and found.get("type") != "application/json":
            self.inline.append(tag)
        if tag == "img" and len(found.get("alt") or "") < 15:
            self.wrong.append(f"a picture without words: {found}")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.EMPTY:
            self.open.pop()

    def handle_endtag(self, tag):
        optional = {"li", "p", "td", "th", "tr"}
        while self.open and self.open[-1] != tag \
                and self.open[-1] in optional:
            self.open.pop()
        if not self.open or self.open.pop() != tag:
            self.wrong.append(f"</{tag}>")

    def handle_data(self, data):
        self.words += data


class TestTheSite(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.build = builder()
        cls.pages = {name: Page(name) for name in PAGES}
        cls.front = cls.pages["index.html"]
        cls.data = json.loads(re.search(
            r'id="data">(.*?)</script>', cls.front.text, re.S).group(1))

    @unittest.skipIf(os.name == "nt", "the paths are of another system")
    def test_every_page_is_what_the_programs_say_now(self):
        for name, text in self.build.built().items():
            with self.subTest(name):
                self.assertEqual((DOCS / name).read_text(encoding="utf-8"),
                                 text, "run: python scripts/build_site.py")

    def test_every_link_leads_somewhere(self):
        for name, page in self.pages.items():
            self.assertEqual(len(page.ids), len(set(page.ids)), name)
            for link in page.links + page.loads:
                link = link.replace(self.build.HOME, "") or "index.html"
                with self.subTest(name, link=link):
                    where, _, part = link.partition("#")
                    if where.startswith(self.build.GITHUB + "/blob/main/"):
                        where = where[len(self.build.GITHUB) + 11:]
                        self.assertTrue((ROOT / where).is_file())
                    elif where.startswith("https://"):
                        self.assertRegex(where, r"^https://(github\.com/Muhamm"
                                                r"adAiez/|pypi\.org/project/|"
                                                r"arxiv\.org/abs/|"
                                                r"reportfraud\.ftc\.gov$)")
                    else:
                        self.assertTrue((DOCS / (where or name)).is_file())
                    if part:
                        self.assertIn(part, self.pages[where or name].ids)

    def test_nothing_is_loaded_from_anywhere_else(self):
        for name, page in self.pages.items():
            with self.subTest(name):
                self.assertFalse([w for w in page.loads if ":" in w])
                self.assertEqual(page.inline, [], "its own policy forbids it")
                self.assertIn("default-src 'none'", page.text)
        style = (DOCS / "site" / "style.css").read_text(encoding="utf-8")
        script = (DOCS / "site" / "app.js").read_text(encoding="utf-8")
        for name in re.findall(r"url\(([^)]+)\)", style):
            self.assertTrue(name == "#worn" or (
                DOCS / "site" / name).is_file(), name)
        for word in ("http:", "https:", "@import", "fetch(", "import("):
            self.assertFalse(word in script or word in style, word)

    def test_each_question_has_the_card_that_recollect_found(self):
        cards = re.findall(r'<article class="card" id="found(\d)">\s*<h3>(.*?)'
                           r"</h3>", self.front.text)
        self.assertEqual([title for _, title in cards], [
            "Lofoten itinerary", "Sourdough starter not rising",
            "Leaving the job at the harbour", "Knee pain after running",
            "Script to rename holiday photos"])
        self.assertEqual(self.front.text.count('name="card"'), len(cards))
        style = (DOCS / "site" / "style.css").read_text(encoding="utf-8")
        for number, _ in cards:
            self.assertIn(f"#card{number}:checked) #found{number}", style)
        self.assertIn("<mark>[redacted]</mark>", self.front.text)
        self.assertNotIn("sk-", self.front.text)

    def test_each_offer_is_marked_where_jobcheck_found_something(self):
        letters = re.findall(r'<article class="letter" id="letter(\d)">(.*?)'
                             r"</article>", self.front.text, re.S)
        self.assertEqual([re.findall(r'class="stamp \w+">(.*?)<', text)[0]
                          for _, text in letters],
                         ["Stop", "Stop", "Ask first", "No proof"])
        self.assertGreaterEqual(letters[0][1].count("<b>"), 4)
        self.assertIn('class="secret"', letters[1][1])
        self.assertNotIn("<b>", letters[3][1])
        style = (DOCS / "site" / "style.css").read_text(encoding="utf-8")
        for number, _ in letters:
            self.assertIn(f"#offer{number}:checked) #letter{number}", style)

    def test_the_score_shows_both_ways_and_what_a_sentence_means(self):
        ends = [int(n) for n in re.findall(r">Done after (\d+) seconds<",
                                           self.front.text)]
        self.assertEqual(len(ends), 2)
        self.assertLess(ends[1] * 3, ends[0])
        style = (DOCS / "site" / "style.css").read_text(encoding="utf-8")
        for number, part in enumerate(re.findall(
                r'<figure class="score" id="music\d">(.*?)</figure>',
                self.front.text, re.S), 1):
            # a note for each photo; one begun twice would have two
            self.assertGreaterEqual(part.count("<rect"), 24)
            self.assertIn(f"#way{number}:checked) #music{number}", style)
        heard = self.front.text.partition('<dl class="heard">')[2]
        self.assertEqual(heard.partition("</dl>")[0].count("<dt>"), 4)
        self.assertIn("originals</dt><dd>Plan parsing failed.", heard)

    def test_each_idea_has_its_stamp_and_its_cloud(self):
        tickets = re.findall(r'<article class="ticket" id="ticket(\d)">(.*?)'
                             r"</article>", self.front.text, re.S)
        self.assertEqual([re.findall(r'class="stamp \w+">(.*?)<', text)[0]
                          for _, text in tickets],
                         ["No", "Maybe luck", "More than luck", "Impossible"])
        style = (DOCS / "site" / "style.css").read_text(encoding="utf-8")
        for number, text in tickets:
            self.assertIn(f"#bet{number}:checked) #ticket{number}", style)
            self.assertEqual((text.count("<polyline"),
                              text.count("<polygon")), (2, 1))

    def test_the_pages_are_well_made(self):
        for name, page in self.pages.items():
            with self.subTest(name):
                self.assertEqual(page.wrong, [])
                self.assertEqual(page.open, [])
                self.assertEqual(page.text.count("<h1"), 1)
                self.assertRegex(page.text, r'<meta name="description" '
                                            r'content="[^"]{60,}"')

    def test_a_sheet_for_each_request(self):
        style = (DOCS / "site" / "style.css").read_text(encoding="utf-8")
        asked = re.findall(r'id="ask(\d)"', self.front.text)
        self.assertEqual(asked, list("123456"))
        for number in asked:
            self.assertIn(f"sheet{number}", self.front.ids)
            self.assertIn(f"#ask{number}:checked) #sheet{number}", style)
        desk = self.front.text.partition('id="agentgate"')[0]
        self.assertEqual((desk.count('"stamp refused"'),
                          desk.count('"stamp passed"')), (4, 2))
        given = self.front.text.partition("What the AI is given")[2]
        self.assertNotIn("Ada Park", given.partition("</table>")[0])

    def test_the_odds_add_up(self):
        plans = self.data["plans"]
        self.assertEqual(len(plans), 3)
        self.assertEqual(self.front.text.count('name="plan"'), 3)
        for plan in plans:
            self.assertEqual(sum(plan["days"]), self.data["runs"])
            self.assertEqual(len(plan["days"]), len(plans[0]["days"]))
        by = [sum(p["days"][:self.data["promised"] + 1]) for p in plans]
        self.assertEqual(by, sorted(by), "each way is earlier than the last")
        self.assertLess(by[0], self.data["runs"] / 100)

    def test_the_calls_are_the_program_s_own(self):
        home = self.data["quiet"]
        self.assertEqual(len(home["limits"]), 288)
        # by day it asks sooner than one limit for the whole day would
        self.assertLess(max(home["limits"][120:160]), home["plain"])
        self.assertGreater(min(home["limits"][36:96]),
                           max(home["limits"][120:160]))
        self.assertEqual(home["answer"], 10)

    def test_the_figures(self):
        counts = systems.coverage()
        words = " ".join(self.front.words.split())
        self.assertIn(f"{counts['systems_catalogued']} designs", words)
        self.assertIn(f"{counts['systems_runnable']} of them run today, and "
                      f"{counts['rules_enforced']} of "
                      f"{counts['rules_catalogued']} rules", words)
        self.assertEqual(self.front.text.count("<li class=design>"),
                         len(catalog.systems()) - len(systems.runnable()))
        for one in catalog.systems():
            self.assertIn(html.escape(one.name), self.front.text)

    def test_a_guide_loses_nothing_on_its_way_to_a_page(self):
        for name in self.build.GUIDES:
            text = (DOCS / f"{name}.md").read_text(encoding="utf-8")
            text = re.sub(r"!\[[^\]]*\]\([^)]+\)|^```\w*$|^\|[-|]+\|$", "",
                          text, flags=re.M)
            text = re.sub(r"\]\([^)]+\)|^\d+\. ", "", text, flags=re.M)
            words = re.findall(r"[\w@/.:-]{2,}", text)
            page = " ".join(self.pages[f"{name}.html"].words.split())
            at = 0
            for word in words:
                found = page.find(word, at)
                self.assertGreaterEqual(found, 0, f"{name}: {word!r}")
                at = found
            self.assertNotRegex(page, r"\*\*|\]\(|```")

    def test_markdown(self):
        for given, wanted in (
                ("a `b<c` **d** & [e](f.md#g)",
                 '<p>a <code>b&lt;c</code> <strong>d</strong> &amp; '
                 '<a href="f.html#g">e</a></p>'),
                ("[`x.py`](../atlas/x.py)", f'<p><a href="{self.build.GITHUB}'
                 '/blob/main/atlas/x.py"><code>x.py</code></a></p>'),
                ("- a\n  b\n- `**c**`", "<ul>\n<li>a b</li>\n<li><code>**c**"
                 "</code></li>\n</ul>"),
                ("```bash\na\n\nb\n```", '<pre tabindex="0"><code>a\n\nb'
                 "</code></pre>"),
                ("## A b!", '<h2 id="a-b">A b!</h2>')):
            self.assertEqual(self.build.markdown(given), wanted)

    def test_the_picture_that_is_shown_with_a_link(self):
        data = (DOCS / "site" / "share.png").read_bytes()
        self.assertEqual(struct.unpack(">II", data[16:24]), (1200, 630))

    def test_the_site_can_be_found(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(self.build.HOME, readme)
        self.assertIn(self.build.HOME, (ROOT / "pyproject.toml").read_text(
            encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
