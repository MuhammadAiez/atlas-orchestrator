"""``atlas rag``: index a corpus, ask it, evaluate it, serve it."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from ..audit import AuditSink
from . import DEMO_BASELINE, DEMO_CASES, demo_index
from .answer import GroundedAnswerer
from .chunking import load_directory
from .evals import compare, format_report, load_cases, run_eval
from .index import GroundedIndex
from .models import ModelError, Pricing, RateLimiter, build_model
from .tracing import Tracer


def _index(args: argparse.Namespace) -> GroundedIndex:
    if getattr(args, "db", None):
        return GroundedIndex.load(args.db)
    if getattr(args, "corpus", None):
        index = GroundedIndex()
        index.add(load_directory(args.corpus))
        return index
    return demo_index()


def _answerer(args: argparse.Namespace) -> GroundedAnswerer:
    provider = args.provider or os.environ.get("ATLAS_RAG_PROVIDER", "extractive")
    model_name = args.model or os.environ.get("ATLAS_RAG_MODEL")
    key_var = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}.get(provider)
    extra = {}
    if provider != "extractive" and args.rpm:
        extra["limiter"] = RateLimiter(args.rpm)
    model = build_model(provider, model_name,
                        api_key=os.environ.get(key_var) if key_var else None,
                        base_url=args.base_url, **extra)
    pricing = (Pricing(args.price_in, args.price_out)
               if args.price_in is not None and args.price_out is not None else None)
    audit = AuditSink(sqlite_path=args.audit) if getattr(args, "audit", None) else None
    return GroundedAnswerer(_index(args), model, k=args.k,
                            tracer=Tracer(getattr(args, "trace", None)),
                            audit=audit, pricing=pricing)


def cmd_index(args: argparse.Namespace) -> int:
    chunks = load_directory(args.corpus, max_words=args.max_words, overlap=args.overlap)
    index = GroundedIndex()
    index.add(chunks)
    index.save(args.db)
    flagged = [c.id for c in chunks if c.flagged]
    print(f"indexed {len(chunks)} chunks from "
          f"{len({c.doc_id for c in chunks})} documents into {args.db}")
    for chunk_id in flagged:
        print(f"  flagged: {chunk_id} holds instruction-like text")
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    result = _answerer(args).ask(args.question)
    if args.json:
        print(json.dumps(result.to_dict(include_sources=args.sources), indent=2))
    elif result.refused:
        print(f"(refused: {result.reason})")
    else:
        print(result.answer)
        for cid in result.citations:
            print(f"  [{cid}]")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    answerer = _answerer(args)
    report = run_eval(answerer, load_cases(args.cases or DEMO_CASES))
    baseline_path = args.baseline or (DEMO_BASELINE if not (args.cases or args.corpus
                                                            or args.db) else None)
    regressions = None
    if baseline_path and not args.write_baseline:
        regressions = compare(report, json.loads(Path(baseline_path).read_text("utf-8")),
                              args.tolerance)
    if args.json:
        out = report.to_dict()
        if regressions is not None:
            out["regressions"] = [str(r) for r in regressions]
        print(json.dumps(out, indent=2))
    else:
        print(format_report(report, regressions))
    if args.write_baseline:
        Path(args.write_baseline).write_text(
            json.dumps({"metrics": report.metrics}, indent=2) + "\n", encoding="utf-8")
        print(f"wrote baseline to {args.write_baseline}", file=sys.stderr)
    return 1 if regressions else 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .server import make_server
    server = make_server(_answerer(args), args.host, args.port)
    host, port = server.server_address[:2]
    print(f"serving grounded answers on http://{host}:{port} (POST /ask)")
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


def _reporting(func):
    """Turn the errors a user can fix into one line and exit code 2."""
    def run(args: argparse.Namespace) -> int:
        try:
            return func(args)
        except (ModelError, FileNotFoundError, ValueError) as exc:
            print(f"atlas rag: {exc}", file=sys.stderr)
            return 2
    run.__name__ = func.__name__
    run.__doc__ = func.__doc__
    return run


def add_parser(sub: argparse._SubParsersAction) -> None:
    rag = sub.add_parser("rag", help="grounded answers: index, ask, eval, serve")
    rag_sub = rag.add_subparsers(dest="rag_command", required=True)

    def answering(p: argparse.ArgumentParser) -> None:
        p.add_argument("--db", help="a SQLite index from `atlas rag index`")
        p.add_argument("--corpus", help="index this directory in memory instead")
        p.add_argument("--provider", choices=["extractive", "openai", "anthropic"],
                       help="default extractive (offline), or $ATLAS_RAG_PROVIDER")
        p.add_argument("--model", help="model name, or $ATLAS_RAG_MODEL")
        p.add_argument("--base-url", help="an OpenAI-compatible endpoint")
        p.add_argument("--k", type=int, default=4, help="chunks to retrieve")
        p.add_argument("--rpm", type=float, default=50.0,
                       help="request ceiling per minute for HTTP models")
        p.add_argument("--price-in", type=float, help="USD per million input tokens")
        p.add_argument("--price-out", type=float, help="USD per million output tokens")
        p.add_argument("--trace", help="append spans to this JSONL file")
        p.add_argument("--audit", help="record each answer in this audit SQLite")

    idx = rag_sub.add_parser("index", help="chunk and embed a directory of .md/.txt")
    idx.add_argument("corpus")
    idx.add_argument("--db", required=True)
    idx.add_argument("--max-words", type=int, default=120)
    idx.add_argument("--overlap", type=int, default=20)
    idx.set_defaults(func=_reporting(cmd_index))

    ask = rag_sub.add_parser("ask", help="answer one question with citations")
    ask.add_argument("question")
    answering(ask)
    ask.add_argument("--json", action="store_true")
    ask.add_argument("--sources", action="store_true",
                     help="with --json, include the retrieved chunks")
    ask.set_defaults(func=_reporting(cmd_ask))

    ev = rag_sub.add_parser("eval", help="score a golden set; fail on regressions")
    answering(ev)
    ev.add_argument("--cases", help="JSONL cases (default: the demo set)")
    ev.add_argument("--baseline", help="fail if a metric falls below this file's")
    ev.add_argument("--tolerance", type=float, default=0.02)
    ev.add_argument("--write-baseline", help="save this run's metrics here")
    ev.add_argument("--json", action="store_true")
    ev.set_defaults(func=_reporting(cmd_eval))

    srv = rag_sub.add_parser("serve", help="POST /ask, GET /healthz, GET /metrics")
    answering(srv)
    srv.add_argument("--host", default="127.0.0.1")
    srv.add_argument("--port", type=int, default=8000)
    srv.set_defaults(func=_reporting(cmd_serve))

