"""Chats, read from the files that ChatGPT, Claude and DeepSeek give people of
their own account, and notes from a folder.

Each of them calls the same things by other names, and all have changed their
files at least once. Here everything becomes a ``Chat`` with its ``Turn``s, and
what could not be read, or was left out on purpose, is said in ``flags``: a
search that finds nothing has to be told apart from a file that was half read.

A chat in which a question was asked again has several branches. The one that
its owner last saw is taken, and how many turns the others hold is said.
"""

from __future__ import annotations

import json
import math
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, NamedTuple

from ..errors import AtlasError

#: No entry of an archive is read beyond this.
LARGEST = 2 << 30
NOTES = {".md", ".txt", ".markdown"}
#: Before this no chat was had with any of them; 2010 for notes.
EARLIEST = 1_262_304_000.0


class NotReadable(AtlasError):
    """The file is not one that is known here, or is damaged."""


class Turn(NamedTuple):
    me: bool                # by the person, and not by an AI
    text: str
    at: float               # seconds, or 0 if the file does not say


@dataclass
class Chat:
    source: str             # chatgpt, claude, deepseek or note
    ident: str              # as the source has it
    title: str
    turns: list[Turn]
    flags: list[str] = field(default_factory=list)
    untitled: bool = False  # so its first words stand for a title

    @property
    def began(self) -> float:
        return min((t.at for t in self.turns if t.at), default=0.0)

    @property
    def confidence(self) -> float:
        """How well it was read: 1 is all of it, with its times. For what
        works with it, to leave out what is poor."""
        timed = sum(1 for t in self.turns if t.at) / max(1, len(self.turns))
        faults = sum(1 for f in self.flags if not f.startswith("other "))
        return round(max(0.1, (.6 + .4 * timed) * .85 ** faults), 2)


def when(value: Any) -> float:
    """A time in seconds, whichever way it was written, or 0."""
    if isinstance(value, bool) or value is None:
        return 0.0
    if isinstance(value, (int, float)):
        found = float(value)
        if found > 1e11:                    # in milliseconds
            found /= 1000
    else:
        text = str(value).strip().replace("Z", "+00:00")
        # Python 3.10 reads three or six digits of a second, and no others
        text = re.sub(r"\.(\d+)", lambda m: "." + m[1][:6].ljust(6, "0"),
                      text, count=1)
        try:
            found = datetime.fromisoformat(text).timestamp()
        except (ValueError, OverflowError, OSError):
            return 0.0
    return found if math.isfinite(found) and EARLIEST < found < 4e9 else 0.0


# -- one for each source -------------------------------------------------------

def _branch(nodes: Mapping[Any, Any], last: Any,
            parent: Callable[[Any], Any]) -> list[Any]:
    """The way from the first node to ``last``."""
    way: list[Any] = []
    seen = set()
    while last in nodes and last not in seen:
        seen.add(last)
        way.append(last)
        last = parent(nodes[last])
    return way[::-1]


#: What ChatGPT files under a message without anybody having said it.
_UNSAID = {"user_editable_context", "model_editable_context", "thoughts",
           "reasoning_recap", "system_error", "tether_browsing_display",
           "tether_quote", "execution_output", "code"}


#: Where ChatGPT puts a source, between signs that nobody sees.
_CITED = re.compile("\ue200[^\ue201]{0,400}\ue201|[\ue200-\ue206]")


def _said_chatgpt(message: Any) -> Turn | None:
    if not isinstance(message, dict):
        return None
    role = (message.get("author") or {}).get("role")
    more = message.get("metadata") or {}
    content = message.get("content") or {}
    if role not in ("user", "assistant") or message.get("weight") == 0 \
            or more.get("is_visually_hidden_from_conversation") \
            or message.get("recipient") not in (None, "all"):
        return None
    if isinstance(content, str):
        content = {"parts": [content]}
    if content.get("content_type") in _UNSAID:
        return None
    parts = []
    for part in content.get("parts") or [content.get("text")]:
        if isinstance(part, dict):          # a picture, or what was spoken
            part = part.get("text")
        if isinstance(part, str) and part.strip():
            parts.append(_CITED.sub("", part).strip())
    parts += [f"[{f['name']}]" for f in more.get("attachments") or []
              if isinstance(f, dict) and f.get("name")]
    return Turn(role == "user", "\n\n".join(parts),
                when(message.get("create_time")))


def _chatgpt(item: Mapping[str, Any]) -> Chat:
    nodes = item["mapping"]
    last = item.get("current_node")
    if last not in nodes:                   # the newest that leads nowhere
        ends = [i for i, n in nodes.items() if not n.get("children")]
        last = max(ends or nodes, key=lambda i: when((nodes[i].get(
            "message") or {}).get("create_time")))
    way = _branch(nodes, last, lambda n: n.get("parent"))
    turns = [t for i in way if (t := _said_chatgpt(nodes[i].get("message")))]
    chat = Chat("chatgpt", str(item.get("conversation_id") or item.get("id")
                               or last), str(item.get("title") or ""), turns)
    return _others(chat, sum(1 for i, n in nodes.items() if i not in set(way)
                             and (t := _said_chatgpt(n.get("message")))
                             and t.text))


def _claude(item: Mapping[str, Any]) -> Chat:
    turns, flags = [], []
    for message in item["chat_messages"]:
        blocks = message.get("content")
        texts = [b.get("text") or "" for b in blocks
                 if isinstance(b, dict) and b.get("type") == "text"] \
            if isinstance(blocks, list) else []
        text = "\n\n".join(t.strip() for t in texts if t.strip()) \
            or str(message.get("text") or "").strip()
        for file in message.get("attachments") or []:
            held = file.get("extracted_content")
            text += f"\n\n[{file.get('file_name') or 'a file'}]" + (
                f"\n{held}" if held else "")
        turns.append(Turn(message.get("sender") == "human", text.strip(),
                          when(message.get("created_at"))))
    return Chat("claude", str(item.get("uuid") or ""),
                str(item.get("name") or ""), turns, flags)


def _fragments(message: Mapping[str, Any], me: bool | None = None) -> Turn:
    texts = []
    for piece in message.get("fragments") or []:
        kind = piece.get("type")
        if kind in ("REQUEST", "RESPONSE", "TEMPLATE_RESPONSE"):
            texts.append(str(piece.get("content") or "").strip())
            me = kind == "REQUEST" if me is None else me
        elif kind == "FILE":
            texts += [f"[{f.get('file_name')}]"
                      for f in piece.get("files") or []]
    if not texts and message.get("content"):    # before there were fragments
        texts = [str(message["content"]).strip()]
    if me is None:
        me = str(message.get("role", "")).upper() == "USER"
    return Turn(me, "\n\n".join(t for t in texts if t),
                when(message.get("inserted_at")))


def _deepseek(item: Mapping[str, Any]) -> Chat:
    """One conversation of ``export_format_version`` 3."""
    nodes = {m["id"]: m for m in item["messages"]}
    last = item.get("current_message_id")
    if last not in nodes and nodes:
        last = max(nodes)
    way = _branch(nodes, last, lambda m: m.get("parent_id"))
    chat = Chat("deepseek", str(item["id"]), str(item.get("title") or ""),
                [_fragments(nodes[i], nodes[i].get("role") == "USER")
                 for i in way])
    return _others(chat, len(nodes) - len(way))


def _deepseek_before(item: Mapping[str, Any]) -> Chat:
    """One of the older ``conversations.json``."""
    nodes = item["mapping"]
    ends = [i for i, n in nodes.items() if not n.get("children")]
    last = max(ends or nodes, key=lambda i: when((nodes[i].get(
        "message") or {}).get("inserted_at")))
    way = _branch(nodes, last, lambda n: n.get("parent"))
    chat = Chat("deepseek", str(item.get("id") or last),
                str(item.get("title") or ""),
                [_fragments(nodes[i]["message"]) for i in way
                 if nodes[i].get("message")])
    return _others(chat, sum(1 for i, n in nodes.items()
                             if i not in set(way) and n.get("message")))


def _others(chat: Chat, count: int) -> Chat:
    if count:
        chat.flags.append(f"other branches hold {count} more turns")
    return chat


def _plain(rows: list[Any], ident: str) -> Chat:
    """What many small tools write: a list of role and content."""
    return Chat("other", ident, "", [
        Turn(row.get("role") in ("user", "human"), str(row["content"]),
             when(row.get("timestamp") or row.get("created_at")))
        for row in rows if row.get("role") != "system"])


def _kind(item: Any) -> Callable[[Any], Chat] | None:
    if not isinstance(item, dict):
        return None
    if isinstance(item.get("chat_messages"), list):
        return _claude
    if isinstance(item.get("messages"), list) and "current_message_id" in \
            item or "fragments" in str(item.get("messages"))[:2000]:
        return _deepseek
    if isinstance(item.get("mapping"), dict):
        first = next((n["message"] for n in item["mapping"].values()
                      if n.get("message")), {})
        return _deepseek_before if "inserted_at" in first else _chatgpt
    return None


# -- files ---------------------------------------------------------------------

def first_words(text: str) -> str:
    return " ".join(text.split()[:9])[:80]


def _checked(chat: Chat) -> Chat | None:
    """Turns with something in them, and what is to be said of the rest."""
    said = [t for t in chat.turns if t.text]
    if not said:
        return None
    if len(said) < len(chat.turns):
        chat.flags.append(f"{len(chat.turns) - len(said)} turns are empty")
    untimed = sum(1 for t in said if not t.at)
    if untimed:
        chat.flags.append(f"{untimed} turns have no time")
        # it was between those that have one
        last = next((t.at for t in said if t.at), 0.0)
        for n, turn in enumerate(said):
            last = turn.at or last
            said[n] = turn._replace(at=last)
    chat.untitled = not chat.title
    chat.turns = said
    return chat


class Reading:
    """The chats in a file or folder, and what could not be read of it."""

    def __init__(self, path: Path):
        self.path = path
        self.faults: list[str] = []
        self.empty = 0

    def __iter__(self) -> Iterator[Chat]:
        for item, name in self._items():
            if isinstance(item, Chat):
                chat: Chat | None = item
            else:
                try:
                    read = _kind(item)
                    if read is None:
                        self.faults.append(f"{name}: not a chat that is "
                                           f"known here")
                        continue
                    chat = read(item)
                except (KeyError, TypeError, ValueError, AttributeError
                        ) as error:
                    self.faults.append(f"{name}: a chat could not be read "
                                       f"({type(error).__name__})")
                    continue
            chat = _checked(chat)
            if chat is None:
                self.empty += 1
            else:
                yield chat

    def _items(self) -> Iterator[tuple[Any, str]]:
        path = self.path
        if not path.exists():
            raise NotReadable(f"there is no {path}")
        if path.is_dir():
            yield from self._folder(path)
        elif zipfile.is_zipfile(path):
            yield from self._zip(path)
        elif path.suffix.lower() in NOTES:
            yield self._note(path, path.name), path.name
        else:
            yield from self._json(path.read_bytes(), path.name)

    def _folder(self, folder: Path) -> Iterator[tuple[Any, str]]:
        files = sorted(p for p in folder.rglob("*") if p.is_file()
                       and not any(part.startswith(".") for part in
                                   p.relative_to(folder).parts))
        wanted = _wanted([p.relative_to(folder).as_posix() for p in files])
        some = False
        for path in files:
            name = path.relative_to(folder).as_posix()
            if name in wanted:
                some = True
                yield from self._json(path.read_bytes(), name)
            elif path.suffix.lower() in NOTES and not wanted:
                some = True
                yield self._note(path, name), name
        if not some:
            raise NotReadable(f"{folder} holds no chats and no notes")

    def _zip(self, path: Path) -> Iterator[tuple[Any, str]]:
        with zipfile.ZipFile(path) as archive:
            wanted = _wanted(archive.namelist())
            if not wanted:
                raise NotReadable(f"{path.name} holds no chats that are "
                                  f"known here")
            for name in wanted:
                info = archive.getinfo(name)
                if info.file_size > LARGEST:
                    self.faults.append(f"{name}: larger than 2 GB")
                    continue
                with archive.open(info) as entry:
                    data = entry.read(LARGEST + 1)
                yield from self._json(data, name)

    def _json(self, data: bytes, name: str) -> Iterator[tuple[Any, str]]:
        try:
            found = json.loads(data)
        except (ValueError, RecursionError):
            self.faults.append(f"{name}: not finished, or not JSON")
            return
        if isinstance(found, list) and found and all(
                isinstance(r, dict) and "role" in r and "content" in r
                for r in found):
            yield _plain(found, name), name
        elif isinstance(found, list):
            for item in found:
                yield item, name
        else:
            yield found, name

    @staticmethod
    def _note(path: Path, name: str) -> Chat:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
        head = re.match(r"#+ (.+)", text)
        return Chat("note", name, head[1].strip() if head else name,
                    [Turn(True, text, path.stat().st_mtime)])


def _wanted(names: Iterable[str]) -> list[str]:
    """The files of an export that hold chats, in the order to read them."""
    return sorted(n for n in names if re.search(
        r"(^|/)(conversations(-\d+)?|chat_sessions/[^/]+)\.json$", n))
