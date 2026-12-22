"""Grounded answers: retrieval, cited answers, evaluation, and an HTTP API.

    from atlas.grounded import GroundedAnswerer, demo_index

    answerer = GroundedAnswerer(demo_index())
    result = answerer.ask("How long do I have to ask for a refund?")
    print(result.answer, result.citations)

The pieces, each usable alone:

* ``chunking``  heading-aware chunks with stable ids and injection flags
* ``index``     BM25 plus vectors, fused, reranked, persisted to SQLite
* ``models``    an offline extractive model and two HTTP clients with
                retries, backoff and rate limiting
* ``schema``    a JSON Schema subset that holds a model to a reply shape
* ``answer``    the retrieve, answer, validate and cite-check pipeline
* ``tracing``   spans with tokens and cost, exported as JSONL
* ``evals``     a golden-set harness with a regression gate
* ``server``    POST /ask, GET /healthz, GET /metrics

The demo corpus is the help centre of Quillstack, a note-taking product
that does not exist. It includes one page carrying a prompt injection, so
the evaluation can show the injection being retrieved and not obeyed.
"""
from __future__ import annotations

from pathlib import Path

from .answer import REPLY_SCHEMA, GroundedAnswer, GroundedAnswerer
from .chunking import Chunk, chunk_document, load_directory
from .evals import EvalCase, EvalReport, compare, load_cases, run_eval
from .index import GroundedIndex, HashingEmbedder, Hit
from .models import (
    AnthropicModel,
    Completion,
    ExtractiveModel,
    ModelError,
    ModelRequest,
    OpenAICompatibleModel,
    Pricing,
    RateLimiter,
    build_model,
)
from .schema import SchemaError, parse_json_reply, validate
from .tracing import Span, Tracer

HERE = Path(__file__).resolve().parent
DEMO_CORPUS = HERE / "demo_corpus"
DEMO_CASES = HERE / "demo_cases.jsonl"
DEMO_BASELINE = HERE / "demo_baseline.json"


def demo_index() -> GroundedIndex:
    """The demo corpus, chunked and indexed in memory."""
    index = GroundedIndex()
    index.add(load_directory(DEMO_CORPUS))
    return index


__all__ = [
    "AnthropicModel", "Chunk", "Completion", "DEMO_BASELINE", "DEMO_CASES",
    "DEMO_CORPUS", "EvalCase", "EvalReport", "ExtractiveModel", "GroundedAnswer",
    "GroundedAnswerer", "GroundedIndex", "HashingEmbedder", "Hit", "ModelError",
    "ModelRequest", "OpenAICompatibleModel", "Pricing", "REPLY_SCHEMA",
    "RateLimiter", "SchemaError", "Span", "Tracer", "build_model",
    "chunk_document", "compare", "demo_index", "load_cases", "load_directory",
    "parse_json_reply", "run_eval", "validate",
]
