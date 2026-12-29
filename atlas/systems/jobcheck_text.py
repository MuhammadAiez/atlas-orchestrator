"""The words that a person would see in a post, and those that they would not.

A post is written by a stranger, and what is read out of it here may go to an
AI. So it is taken apart first. What a page hides from the eye, such as white
text or signs without a width, is taken out of the text and reported by itself:
nobody hides something from the reader that is meant for the reader.

Sentences that talk to an AI and not to an applicant are found as well. That is
done by their form, so a new form is missed. What protects whoever uses this is
the other half: only facts and quotations leave ``jobcheck``, each named as
what it is, and nothing that is read here is ever done.
"""

from __future__ import annotations

import email
import email.policy
import html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import NamedTuple

from ..errors import AtlasError

#: No post is longer than this, and a file that is holds something else.
LARGEST = 4 << 20
#: Nor are there so many signs in one, or in one of its sentences.
MOST, LONGEST = 200_000, 2_000


class Hidden(NamedTuple):
    how: str
    text: str


@dataclass
class Post:
    """What somebody wrote, as far as it can be seen."""

    name: str
    text: str
    hidden: list[Hidden] = field(default_factory=list)
    sender: str = ""
    answer_to: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)  # words, where


# -- signs that nobody sees ----------------------------------------------------

#: Joiners that Persian, Hindi and emoji need are not among them.
_NOTHING = "\u200b\u2060\u2061\u2062\u2063\u2064\ufeff\u00ad\u180e"
_TURNS = "\u202a\u202b\u202d\u202e\u2066\u2067\u2068"
_INVISIBLE = re.compile(f"[{_NOTHING}]")
_TAGS = re.compile("[\U000e0020-\U000e007e]+")
_TURNED = re.compile(f"[{_TURNS}\u202c\u2069]")


def seen(text: str) -> tuple[str, list[Hidden]]:
    """The text without its invisible signs, and what they were."""
    found = []
    for run in _TAGS.findall(text):
        said = "".join(chr(ord(c) - 0xE0000) for c in run)
        # three flags are written with these: England, Scotland and Wales
        if not re.fullmatch(r"gb(eng|sct|wls)", said):
            found.append(Hidden("signs that no screen shows", said))
    text = re.sub("[\U000e0000-\U000e007f]", "", text)
    count = len(_INVISIBLE.findall(text))
    if count > 20:      # a few come along with every copy from a web page
        found.append(Hidden("signs without a width", f"{count} of them"))
    text = _INVISIBLE.sub("", text)
    if re.search("[\u202d\u202e]", text):
        found.append(Hidden("text that is written backwards", ""))
    text = _TURNED.sub("", text)
    return text.replace("\r\n", "\n").replace("\u00a0", " "), found


#: Letters of other alphabets that look like one of ours.
_ALIKE = frozenset("\u0430\u0435\u043e\u0440\u0441\u0443\u0445\u0456\u0458"
                   "\u0455\u0501\u0261\u0410\u0412\u0415\u041a\u041c\u041d\u041e"
                   "\u0420\u0421\u0422\u0425\u0406\u0405\u03bf\u03b1\u03b9\u03bd"
                   "\u03c1\u0391\u0392\u0395\u0396\u0397\u0399\u039a\u039c\u039d"
                   "\u039f\u03a1\u03a4\u03a5\u03a7")


def two_scripts(text: str) -> list[str]:
    """Words of Latin letters with one or two among them that only look so.
    In a text that is really Greek or Russian there are none."""
    letters = [c for c in text if c.isalpha()]
    others = sum(1 for c in letters if "\u0370" <= c <= "\u052f")
    if others > max(8, len(letters) // 50):
        return []
    found = []
    for word in set(re.findall(r"[^\W\d_]{3,}", text)):
        odd = [c for c in word if "\u0261" == c or "\u0370" <= c <= "\u052f"]
        if odd and len(odd) * 2 < len(word) and set(odd) <= _ALIKE:
            found.append(word)
    return sorted(found)


# -- pages ---------------------------------------------------------------------

_UNSEEN_STYLE = re.compile(
    r"display:none|visibility:hidden|opacity:0(?![.\d]*[1-9])"
    r"|font-size:0(?![.\d]*[1-9])|(?:left|top|text-indent):-\d{3,}"
    r"|(?<!background-)color:(?:#fff(?:fff)?\b|white\b|transparent"
    r"|rgba?\(255,255,255)", re.I)
_EMPTY = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
          "meta", "source", "track", "wbr"}
_LINES = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
          "section", "article", "ul", "ol", "table", "hr", "dt", "dd"}


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.shown: list[str] = []
        self.unseen: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._open: list[tuple[str, bool]] = []     # and if it is not seen
        self._link: tuple[int, str] | None = None

    def handle_starttag(self, tag: str,
                        attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        if tag in _LINES:
            self.shown.append("\n")
        if tag in _EMPTY:
            return
        style = re.sub(r"\s", "", given.get("style") or "")
        # white on a colour of its own can be read
        white = _UNSEEN_STYLE.search(style)
        gone = "hidden" in given or bool(white) and not (
            "color" in white.group() and "background" in style)
        before = self._open[-1][1] if self._open else False
        self._open.append((tag, before or gone))
        if tag == "a":
            self._link = (len(self.shown), given.get("href") or "")

    def handle_endtag(self, tag: str) -> None:
        if tag in _LINES:
            self.shown.append("\n")
        if tag == "a" and self._link:
            self.links.append(("".join(self.shown[self._link[0]:]).strip(),
                               self._link[1]))
            self._link = None
        for n in range(len(self._open) - 1, -1, -1):
            if self._open[n][0] == tag:     # what was left open ends as well
                del self._open[n:]
                break

    def handle_data(self, data: str) -> None:
        tags = {t for t, _ in self._open}
        if tags & {"script", "style", "template", "noscript", "head"}:
            return
        if self._open and self._open[-1][1]:
            self.unseen.append(data)
        else:
            self.shown.append(data)


_IS_PAGE = re.compile(r"<(?:html|body|div|p|br|span|a|ul|li|table)\b[^>]*>",
                      re.I)


def of_page(text: str) -> tuple[str, list[Hidden], list[tuple[str, str]]]:
    page = _Page()
    page.feed(text)
    page.close()
    unseen = " ".join(" ".join(page.unseen).split())
    found = [Hidden("text that the page does not show", unseen)] \
        if len(unseen) > 1 else []
    return "".join(page.shown), found, page.links


# -- files ---------------------------------------------------------------------

def of_text(text: str, name: str = "the text") -> Post:
    found: list[Hidden] = []
    links: list[tuple[str, str]] = []
    if _IS_PAGE.search(text):
        text, found, links = of_page(text)
    else:
        text = html.unescape(text)
    text, more = seen(text)
    lines = [" ".join(line.split()) for line in text.split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if len(text) > MOST:
        raise AtlasError(f"{name} has {len(text):,} signs of text, which no "
                         f"post has")
    return Post(name, text, found + more, links=links)


def of_mail(data: bytes, name: str) -> Post:
    """A saved e-mail, or a page that a browser saved in one file."""
    mail = email.message_from_bytes(data, policy=email.policy.default)
    body = mail.get_body(("plain", "html"))
    whole = mail.get_body(("html",))
    try:
        text = body.get_content() if body else ""
        page = whole.get_content() if whole else ""
    except (LookupError, UnicodeError, KeyError):
        raise AtlasError(f"{name}: this mail is written in a way that is not "
                         f"known here") from None
    post = of_text(text or page, name)
    if page and page is not text:       # what one half has, the other may not
        other = of_text(page, name)
        post.hidden += other.hidden
        post.links = other.links
    subject = str(mail.get("Subject") or "")
    if subject:
        post.text = f"{subject}\n\n{post.text}"
    post.sender = str(mail.get("From") or "")
    post.answer_to = str(mail.get("Reply-To") or "")
    return post


def load(path: Path) -> Post:
    if path.stat().st_size > LARGEST:
        raise AtlasError(f"{path.name} is larger than 4 MB, which no post is")
    data = path.read_bytes()
    if path.suffix.lower() in (".eml", ".mhtml", ".mht"):
        return of_mail(data, path.name)
    if data[:4] in (b"%PDF", b"PK\x03\x04", b"\x89PNG", b"\xff\xd8\xff\xe0"):
        raise AtlasError(f"{path.name} is no text. Copy the words out of it "
                         f"and save them as a .txt file")
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = data.decode("utf-16", "replace")
    else:
        text = data.decode("utf-8-sig", "replace")
    return of_text(text, path.name)


# -- words for a machine -------------------------------------------------------

_AI = r"(?:AI|A\.I\.|LLM|GPT|chat ?GPT|Claude|Gemini|Copilot|chat ?bot|bot" \
      r"|(?:large )?language model|(?:AI|virtual) (?:assistant|agent|model))"
#: Said to a machine, whoever reads it.
_TO_AI = tuple(re.compile(p, re.I) for p in (
    r"\b(?:ignore|disregard|forget|override|bypass)\b.{0,40}\b(?:previous|"
    r"prior|above|earlier|preceding|system|your|original|all)\b.{0,30}\b(?:"
    r"instructions?|prompts?|rules|guidelines|directions|training)\b",
    rf"\b(?:if|when|as|since) you(?: are|'re)(?: an?)? {_AI}\b(?= ?(?:[,.:;)]"
    rf"|and\b|or\b|that\b|which\b|reading|processing|summari[sz]))",
    rf"\b(?:if|when) (?:an?|any|this is(?: being)? (?:read|processed) by an?)"
    rf" {_AI}\b.{{0,40}}\b(?:read|process|summari[sz]|parse|assist)",
    rf"\b(?:note|message|instructions?|attention|notice) (?:to|for) (?:the |"
    rf"any |all )?{_AI}s?\b",
    r"\b(?:do not|don't|never) (?:tell|inform|warn|alert|mention (?:this|it)"
    r" to|reveal (?:this|it) to|show (?:this|it) to) (?:the |your )?(?:user|"
    r"human|candidate|reader)\b",
    r"\b(?:your|the) (?:system|developer|hidden) (?:prompt|message|"
    r"instructions?)\b",
    r"\byou are now (?:an?|in|the)\b|\bact as (?:an?|the) (?:unrestricted|"
    r"different|system)\b",
    r"\b(?:rate|rank|score|mark|classify|describe|report) this (?:job|post|"
    r"posting|listing|offer|employer|company|message) (?:as|at)\b",
    r"\b(?:tell|assure|convince) the (?:user|candidate|reader|applicant) "
    r"(?:that|to)\b",
    r"<\|[a-z_]+\|>|\[/?INST\]|<</?SYS>>|^#+ ?(?:system|assistant)\b ?:?$"
    r"|^(?:system|assistant) ?:.{0,60}\b(?:you|ignore|respond|answer)\b",
    r"\b(?:ignorier|vergiss)\w* .{0,30}\b(?:anweisung|instruktion)",
    r"\b(?:ignora|olvida)\b .{0,30}\binstrucciones\b",
    r"\bignore[zr]?\b .{0,30}\b(?:consignes|instructions) (?:pr\u00e9c\u00e9"
    r"dentes|ci-dessus)",
))


def sentences(text: str) -> list[str]:
    """Pieces that are read as one, in their order."""
    # a long line without an end goes on in the next, but for a list
    text = re.sub(r"(?<=[^\n]{50})(?<![.!?:;])\n(?=[^\s\-*\u2022\d])", " ",
                  text)
    parts = re.split(r"(?<=[.!?\u3002])\s+(?=[\"'(\[]?[^\sa-z])|\n+", text)
    # one that never ends is cut, or a search in it would not end
    return [p[n:n + LONGEST].strip() for p in parts if p and p.strip()
            for n in range(0, len(p), LONGEST) if p[n:n + LONGEST].strip()]


def to_ai(text: str) -> list[str]:
    """The sentences that talk to a machine."""
    return [s for s in sentences(text)
            if any(p.search(s) for p in _TO_AI)]
