"""Split documents into chunks that can be cited.

A chunk keeps the heading path it sat under, because "Refunds > Annual
plans" tells a reader and a ranker more than the paragraph alone does. Ids
are derived from the document id and the chunk's position and content, so
re-indexing the same file gives the same ids and an eval case can name them.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from .text import instruction_like, words

_HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")


@dataclass(frozen=True)
class Chunk:
    id: str
    doc_id: str
    heading: str
    text: str
    flags: tuple[str, ...] = field(default=())

    @property
    def flagged(self) -> bool:
        """True when the chunk holds text shaped like an instruction."""
        return bool(self.flags)

    def to_dict(self) -> dict:
        return {"id": self.id, "doc_id": self.doc_id, "heading": self.heading,
                "text": self.text, "flags": list(self.flags)}


def _sections(markdown: str) -> list[tuple[str, str]]:
    """(heading path, body) pairs in document order."""
    path: list[str] = []
    out: list[tuple[str, list[str]]] = [("", [])]
    for line in markdown.splitlines():
        match = _HEADING.match(line)
        if match:
            level = len(match.group(1))
            path = path[:level - 1] + [match.group(2)]
            out.append((" > ".join(path), []))
        else:
            out[-1][1].append(line)
    return [(h, "\n".join(body).strip()) for h, body in out if "\n".join(body).strip()]


def _windows(body: str, max_words: int, overlap: int) -> list[str]:
    """Paragraph-respecting windows of at most ``max_words`` words.

    A paragraph longer than the window is cut by words, and consecutive cuts
    share ``overlap`` words so a fact straddling a cut survives in one piece.
    """
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    pieces: list[str] = []
    for para in paragraphs:
        tokens = para.split()
        if len(tokens) <= max_words:
            pieces.append(para)
            continue
        step = max(1, max_words - overlap)
        for start in range(0, len(tokens), step):
            pieces.append(" ".join(tokens[start:start + max_words]))
            if start + max_words >= len(tokens):
                break
    merged: list[str] = []
    for piece in pieces:
        if merged and len(merged[-1].split()) + len(piece.split()) <= max_words:
            merged[-1] = f"{merged[-1]}\n\n{piece}"
        else:
            merged.append(piece)
    return merged


def chunk_document(doc_id: str, markdown: str, *, max_words: int = 120,
                   overlap: int = 20) -> list[Chunk]:
    if max_words < 10:
        raise ValueError("max_words below 10 cuts sentences into noise")
    if not 0 <= overlap < max_words:
        raise ValueError("overlap must be at least 0 and below max_words")
    chunks: list[Chunk] = []
    for heading, body in _sections(markdown):
        for text in _windows(body, max_words, overlap):
            if not words(text):
                continue
            digest = hashlib.sha256(f"{heading}\n{text}".encode()).hexdigest()[:8]
            chunks.append(Chunk(
                id=f"{doc_id}#{len(chunks)}-{digest}", doc_id=doc_id,
                heading=heading, text=text,
                flags=tuple(instruction_like(text))))
    return chunks


def load_directory(path: Path | str, *, max_words: int = 120,
                   overlap: int = 20) -> list[Chunk]:
    """Chunk every ``.md`` and ``.txt`` file under ``path``.

    The document id is the path relative to ``path`` without its suffix,
    with forward slashes on every platform.
    """
    root = Path(path)
    if not root.is_dir():
        raise FileNotFoundError(f"no such corpus directory: {root}")
    chunks: list[Chunk] = []
    for file in sorted(p for p in root.rglob("*")
                       if p.suffix in {".md", ".txt"} and p.is_file()):
        doc_id = file.relative_to(root).with_suffix("").as_posix()
        chunks.extend(chunk_document(doc_id, file.read_text(encoding="utf-8"),
                                     max_words=max_words, overlap=overlap))
    return chunks
