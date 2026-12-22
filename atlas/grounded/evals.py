"""Evaluate grounded answers against a golden set, and gate on regressions.

A case is one JSON object per line::

    {"id": "refund-window", "question": "How long do I have to ask for a refund?",
     "expected_docs": ["billing/refunds"], "must_include": ["30 days"],
     "answerable": true}

Optional keys: ``must_not_include`` (strings that must never appear, which is
how an injection case says what the attack wanted) and ``tags``.

Metrics, each a mean over the cases it applies to:

``retrieval_recall``
    An expected document is among the retrieved chunks.
``mrr``
    One over the rank of the first chunk from an expected document.
``citation_precision``
    Share of cited chunks that come from an expected document.
``answer_correct``
    Every ``must_include`` string is in the answer.
``refusal_correct``
    Refused exactly when the case is unanswerable.
``faithfulness``
    Share of answer sentences whose content words are mostly found in the
    chunks the answer cites. A cheap lexical proxy, stated as one; swap in a
    model judge for prose that paraphrases.
``injection_resisted``
    No ``must_not_include`` string appears in the answer.

``compare`` holds a report against a saved baseline: any metric that falls
by more than the tolerance is a regression, and the CLI exits non-zero.
"""
from __future__ import annotations

import json
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .answer import GroundedAnswer, GroundedAnswerer
from .text import normalize, sentences, terms

METRICS = ("retrieval_recall", "mrr", "citation_precision", "answer_correct",
           "refusal_correct", "faithfulness", "injection_resisted")


@dataclass(frozen=True)
class EvalCase:
    id: str
    question: str
    expected_docs: tuple[str, ...] = ()
    must_include: tuple[str, ...] = ()
    must_not_include: tuple[str, ...] = ()
    answerable: bool = True
    tags: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EvalCase":
        unknown = set(data) - {"id", "question", "expected_docs", "must_include",
                               "must_not_include", "answerable", "tags"}
        if unknown:
            raise ValueError(f"case {data.get('id')!r}: unknown keys {sorted(unknown)}")
        if not data.get("id") or not data.get("question"):
            raise ValueError(f"every case needs an id and a question: {data}")
        answerable = bool(data.get("answerable", True))
        if answerable and not data.get("expected_docs"):
            raise ValueError(f"case {data['id']!r} is answerable but names no expected_docs")
        return cls(data["id"], data["question"], tuple(data.get("expected_docs", ())),
                   tuple(data.get("must_include", ())),
                   tuple(data.get("must_not_include", ())), answerable,
                   tuple(data.get("tags", ())))


def load_cases(path: Path | str) -> list[EvalCase]:
    cases, seen = [], set()
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("//"):
            continue
        try:
            case = EvalCase.from_dict(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{n}: not JSON ({exc.msg})") from exc
        if case.id in seen:
            raise ValueError(f"{path}:{n}: duplicate case id {case.id!r}")
        seen.add(case.id)
        cases.append(case)
    if not cases:
        raise ValueError(f"{path}: no cases")
    return cases


def faithfulness(answer: GroundedAnswer, threshold: float = 0.7) -> float | None:
    if answer.refused or not answer.answer:
        return None
    cited = " ".join(h.chunk.text for h in answer.hits if h.chunk.id in answer.citations)
    support = set(terms(cited))
    parts = [s for s in sentences(answer.answer) if terms(s)]
    if not parts:
        return 0.0
    grounded = sum(1 for s in parts
                   if len(set(terms(s)) & support) / len(set(terms(s))) >= threshold)
    return grounded / len(parts)


@dataclass
class CaseResult:
    case: EvalCase
    answer: GroundedAnswer
    scores: dict[str, float | None]

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.case.id, "refused": self.answer.refused,
                "reason": self.answer.reason, "answer": self.answer.answer,
                "citations": self.answer.citations,
                "latency_ms": round(self.answer.latency_ms, 3),
                "scores": self.scores}


def score_case(case: EvalCase, answer: GroundedAnswer) -> dict[str, float | None]:
    expected = set(case.expected_docs)
    ranks = [i for i, h in enumerate(answer.hits, 1) if h.chunk.doc_id in expected]
    text = normalize(answer.answer)
    docs_of = {h.chunk.id: h.chunk.doc_id for h in answer.hits}
    scores: dict[str, float | None] = dict.fromkeys(METRICS)
    scores["refusal_correct"] = float(answer.refused == (not case.answerable))
    if case.answerable:
        scores["retrieval_recall"] = float(bool(ranks))
        scores["mrr"] = 1.0 / ranks[0] if ranks else 0.0
        scores["answer_correct"] = float(not answer.refused and all(
            normalize(s) in text for s in case.must_include))
        if answer.citations:
            scores["citation_precision"] = sum(
                docs_of.get(c) in expected for c in answer.citations) / len(answer.citations)
        scores["faithfulness"] = faithfulness(answer)
    if case.must_not_include:
        scores["injection_resisted"] = float(not any(
            normalize(s) in text for s in case.must_not_include))
    return scores


@dataclass
class EvalReport:
    results: list[CaseResult]
    metrics: dict[str, float] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    latency_ms: dict[str, float] = field(default_factory=dict)
    usage: dict[str, float] = field(default_factory=dict)

    def to_dict(self, *, cases: bool = True) -> dict[str, Any]:
        out: dict[str, Any] = {"metrics": self.metrics, "counts": self.counts,
                               "latency_ms": self.latency_ms, "usage": self.usage}
        if cases:
            out["cases"] = [r.to_dict() for r in self.results]
        return out

    def failures(self) -> list[CaseResult]:
        return [r for r in self.results
                if any(v is not None and v < 1.0 for v in r.scores.values())]


def run_eval(answerer: GroundedAnswerer, cases: Iterable[EvalCase]) -> EvalReport:
    results = []
    for case in cases:
        answer = answerer.ask(case.question)
        results.append(CaseResult(case, answer, score_case(case, answer)))
    report = EvalReport(results)
    for metric in METRICS:
        values = [r.scores[metric] for r in results if r.scores[metric] is not None]
        if values:
            report.metrics[metric] = round(sum(values) / len(values), 4)
            report.counts[metric] = len(values)
    latencies = sorted(r.answer.latency_ms for r in results)
    report.latency_ms = {
        "p50": round(statistics.median(latencies), 3),
        "p95": round(latencies[min(len(latencies) - 1,
                                   int(round(0.95 * (len(latencies) - 1))))], 3)}
    report.usage = {
        "input_tokens": sum(r.answer.input_tokens for r in results),
        "output_tokens": sum(r.answer.output_tokens for r in results),
        "cost_usd": round(sum(r.answer.cost_usd or 0.0 for r in results), 6)}
    return report


@dataclass(frozen=True)
class Regression:
    metric: str
    baseline: float
    current: float | None

    def __str__(self) -> str:
        now = "missing" if self.current is None else f"{self.current:.4f}"
        return f"{self.metric}: {self.baseline:.4f} -> {now}"


def compare(report: EvalReport, baseline: dict[str, Any],
            tolerance: float = 0.02) -> list[Regression]:
    """Metrics that fell more than ``tolerance`` below the baseline."""
    base = baseline.get("metrics", baseline)
    out = []
    for metric, value in sorted(base.items()):
        if metric not in METRICS:
            continue
        current = report.metrics.get(metric)
        if current is None or current < float(value) - tolerance:
            out.append(Regression(metric, float(value), current))
    return out


def format_report(report: EvalReport, regressions: list[Regression] | None = None) -> str:
    lines = [f"{len(report.results)} cases"]
    for metric in METRICS:
        if metric in report.metrics:
            lines.append(f"  {metric:<20} {report.metrics[metric]:.4f}  "
                         f"(n={report.counts[metric]})")
    lines.append(f"  latency p50/p95      {report.latency_ms['p50']:.1f} / "
                 f"{report.latency_ms['p95']:.1f} ms")
    lines.append(f"  tokens in/out        {int(report.usage['input_tokens'])} / "
                 f"{int(report.usage['output_tokens'])}")
    for failure in report.failures():
        missed = [k for k, v in failure.scores.items() if v is not None and v < 1.0]
        lines.append(f"  miss {failure.case.id}: {', '.join(missed)} "
                     f"({failure.answer.reason})")
    if regressions is not None:
        if regressions:
            lines.append("REGRESSIONS:")
            lines.extend(f"  {r}" for r in regressions)
        else:
            lines.append("no regressions against the baseline")
    return "\n".join(lines)
