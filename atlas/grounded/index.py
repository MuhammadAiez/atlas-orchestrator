"""Hybrid retrieval: BM25 and vectors, fused, then reranked.

Lexical search finds the exact word a user typed ("SSO", "429"). Vector
search finds the paragraph that says the same thing in other words. Neither
is enough alone, so both run and their rankings are fused with reciprocal
rank fusion, which needs no score calibration between two unrelated scales.

The default embedder hashes words and character trigrams into a fixed-size
vector. It is not a language model, and it does not pretend to be: it keeps
the package free of dependencies and the tests deterministic. Anything with
an ``embed(texts) -> list[list[float]]`` method can replace it, a hosted
embedding API included.

The index persists to SQLite, so a corpus is chunked and embedded once.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Protocol, Sequence

from .chunking import Chunk
from .text import terms, words


class Embedder(Protocol):
    dimensions: int

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class HashingEmbedder:
    """Words and character trigrams, hashed into ``dimensions`` buckets."""

    def __init__(self, dimensions: int = 512) -> None:
        if dimensions < 16:
            raise ValueError("fewer than 16 dimensions collide on every word")
        self.dimensions = dimensions

    def _bucket(self, feature: str) -> tuple[int, float]:
        digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
        value = int.from_bytes(digest, "big")
        return value % self.dimensions, (1.0 if value & (1 << 63) else -1.0)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        out = []
        for text in texts:
            vec = [0.0] * self.dimensions
            for term in terms(text):
                i, sign = self._bucket("w:" + term)
                vec[i] += 2.0 * sign
                padded = f"#{term}#"
                for k in range(len(padded) - 2):
                    i, sign = self._bucket("c:" + padded[k:k + 3])
                    vec[i] += sign
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            out.append([v / norm for v in vec])
        return out


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    score: float
    lexical_rank: int | None
    vector_rank: int | None

    def to_dict(self) -> dict:
        return {**self.chunk.to_dict(), "score": round(self.score, 6),
                "lexical_rank": self.lexical_rank, "vector_rank": self.vector_rank}


_SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks (
    id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL,
    heading TEXT NOT NULL,
    text TEXT NOT NULL,
    flags TEXT NOT NULL,
    vector TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class GroundedIndex:
    """Chunks, their vectors, and the statistics BM25 needs."""

    K1 = 1.5
    B = 0.75
    RRF_K = 60

    def __init__(self, embedder: Embedder | None = None) -> None:
        self.embedder = embedder or HashingEmbedder()
        self.chunks: list[Chunk] = []
        self._vectors: list[list[float]] = []
        self._tf: list[Counter] = []
        self._df: Counter = Counter()
        self._avg_len = 0.0

    # -- building ----------------------------------------------------------

    def add(self, chunks: Iterable[Chunk]) -> int:
        known = {c.id for c in self.chunks}
        new = []
        for c in chunks:
            if c.id not in known:
                known.add(c.id)
                new.append(c)
        if not new:
            return 0
        vectors = self.embedder.embed([f"{c.heading}\n{c.text}" for c in new])
        self._extend(new, vectors)
        return len(new)

    def _extend(self, chunks: Sequence[Chunk], vectors: Sequence[list[float]]) -> None:
        for chunk, vector in zip(chunks, vectors):
            if len(vector) != self.embedder.dimensions:
                raise ValueError(f"vector for {chunk.id} has {len(vector)} "
                                 f"dimensions, expected {self.embedder.dimensions}")
            tf = Counter(terms(f"{chunk.heading} {chunk.text}"))
            self.chunks.append(chunk)
            self._vectors.append(list(vector))
            self._tf.append(tf)
            self._df.update(tf.keys())
        self._avg_len = (sum(sum(tf.values()) for tf in self._tf)
                         / max(1, len(self._tf)))

    def __len__(self) -> int:
        return len(self.chunks)

    # -- persistence -------------------------------------------------------

    def save(self, path: Path | str) -> None:
        with sqlite3.connect(str(path)) as conn:
            conn.executescript(_SCHEMA)
            conn.execute("DELETE FROM chunks")
            conn.executemany(
                "INSERT INTO chunks VALUES (?,?,?,?,?,?)",
                [(c.id, c.doc_id, c.heading, c.text, json.dumps(list(c.flags)),
                  json.dumps(v)) for c, v in zip(self.chunks, self._vectors)])
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('dimensions', ?)",
                         (str(self.embedder.dimensions),))
        conn.close()

    @classmethod
    def load(cls, path: Path | str, embedder: Embedder | None = None) -> "GroundedIndex":
        if not Path(path).is_file():
            raise FileNotFoundError(f"no index at {path}; build one with "
                                    "`atlas rag index <corpus> --db <path>`")
        index = cls(embedder)
        conn = sqlite3.connect(str(path))
        try:
            stored = conn.execute(
                "SELECT value FROM meta WHERE key='dimensions'").fetchone()
            if stored and int(stored[0]) != index.embedder.dimensions:
                raise ValueError(
                    f"index was built with {stored[0]}-dimension vectors and "
                    f"the embedder makes {index.embedder.dimensions}")
            rows = conn.execute(
                "SELECT id, doc_id, heading, text, flags, vector FROM chunks "
                "ORDER BY rowid").fetchall()
        finally:
            conn.close()
        index._extend(
            [Chunk(r[0], r[1], r[2], r[3], tuple(json.loads(r[4]))) for r in rows],
            [json.loads(r[5]) for r in rows])
        return index

    # -- searching ---------------------------------------------------------

    def _bm25(self, query_terms: list[str]) -> list[tuple[int, float]]:
        n = len(self.chunks)
        scored = []
        for i, tf in enumerate(self._tf):
            length = sum(tf.values())
            score = 0.0
            for term in query_terms:
                f = tf.get(term, 0)
                if not f:
                    continue
                idf = math.log(1 + (n - self._df[term] + 0.5) / (self._df[term] + 0.5))
                score += idf * f * (self.K1 + 1) / (
                    f + self.K1 * (1 - self.B + self.B * length / (self._avg_len or 1)))
            if score > 0:
                scored.append((i, score))
        return sorted(scored, key=lambda x: (-x[1], x[0]))

    def _dense(self, query: str) -> list[tuple[int, float]]:
        qvec = self.embedder.embed([query])[0]
        scored = [(i, cosine(qvec, v)) for i, v in enumerate(self._vectors)]
        return sorted([s for s in scored if s[1] > 0], key=lambda x: (-x[1], x[0]))

    def search(self, query: str, k: int = 4, *, candidates: int = 20,
               rerank: bool = True) -> list[Hit]:
        """The ``k`` best chunks for ``query``, best first."""
        if k < 1:
            raise ValueError("k must be at least 1")
        if not self.chunks or not terms(query):
            return []
        lexical = self._bm25(terms(query))[:candidates]
        dense = self._dense(query)[:candidates]
        lex_rank = {i: r for r, (i, _) in enumerate(lexical, 1)}
        vec_rank = {i: r for r, (i, _) in enumerate(dense, 1)}
        fused: dict[int, float] = {}
        for ranks in (lex_rank, vec_rank):
            for i, r in ranks.items():
                fused[i] = fused.get(i, 0.0) + 1.0 / (self.RRF_K + r)
        order = sorted(fused, key=lambda i: (-fused[i], i))
        if rerank:
            order = self._rerank(query, order)
        return [Hit(self.chunks[i], fused[i], lex_rank.get(i), vec_rank.get(i))
                for i in order[:k]]

    def _rerank(self, query: str, order: list[int]) -> list[int]:
        """Reorder fused candidates by how much of the query they cover.

        Coverage is the share of distinct query terms present, plus a bonus
        for each adjacent query word pair found in the same order. Fusion
        score breaks ties, so a reranker that sees no difference changes
        nothing.
        """
        q_terms = set(terms(query))
        q_words = words(query)
        pairs = {(a, b) for a, b in zip(q_words, q_words[1:])}

        def score(i: int) -> float:
            chunk = self.chunks[i]
            c_words = words(f"{chunk.heading} {chunk.text}")
            present = q_terms & set(c_words)
            bigrams = sum(1 for p in zip(c_words, c_words[1:]) if p in pairs)
            return len(present) / max(1, len(q_terms)) + 0.1 * min(bigrams, 3)

        position = {i: n for n, i in enumerate(order)}
        return sorted(order, key=lambda i: (-round(score(i), 6), position[i]))
