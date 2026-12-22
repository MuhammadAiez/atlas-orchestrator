"""Spans for one answer: what ran, for how long, and what it cost.

The field names follow OpenTelemetry's span model (trace id, span id,
parent, name, start, end, attributes), so a JSONL export can be shipped to
a collector with a thin adapter. Nothing here talks to a collector.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator


@dataclass
class Span:
    trace_id: str
    span_id: str
    parent_id: str | None
    name: str
    start_ns: int
    end_ns: int = 0
    attributes: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"

    @property
    def duration_ms(self) -> float:
        return (self.end_ns - self.start_ns) / 1e6

    def to_dict(self) -> dict[str, Any]:
        return {"trace_id": self.trace_id, "span_id": self.span_id,
                "parent_id": self.parent_id, "name": self.name,
                "start_ns": self.start_ns, "end_ns": self.end_ns,
                "duration_ms": round(self.duration_ms, 3),
                "status": self.status, "attributes": self.attributes}


class Tracer:
    """Collects spans. Thread-safe; nesting is tracked per thread."""

    def __init__(self, export_path: Path | str | None = None) -> None:
        self.export_path = Path(export_path) if export_path else None
        self.spans: list[Span] = []
        self._lock = threading.Lock()
        self._local = threading.local()

    @contextmanager
    def span(self, name: str, trace_id: str | None = None,
             **attributes: Any) -> Iterator[Span]:
        stack: list[Span] = getattr(self._local, "stack", [])
        self._local.stack = stack
        parent = stack[-1] if stack else None
        current = Span(trace_id or (parent.trace_id if parent else secrets.token_hex(16)),
                       secrets.token_hex(8), parent.span_id if parent else None,
                       name, time.perf_counter_ns(), attributes=dict(attributes))
        stack.append(current)
        try:
            yield current
        except BaseException as exc:
            current.status = f"error: {type(exc).__name__}"
            raise
        finally:
            current.end_ns = time.perf_counter_ns()
            stack.pop()
            with self._lock:
                self.spans.append(current)
                if self.export_path:
                    self.export_path.parent.mkdir(parents=True, exist_ok=True)
                    with self.export_path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(current.to_dict()) + "\n")

    def for_trace(self, trace_id: str) -> list[Span]:
        with self._lock:
            return [s for s in self.spans if s.trace_id == trace_id]

    def totals(self) -> dict[str, float]:
        """Token and cost totals across every span that recorded them."""
        out = {"input_tokens": 0.0, "output_tokens": 0.0, "cost_usd": 0.0}
        with self._lock:
            for span in self.spans:
                for key in out:
                    out[key] += float(span.attributes.get(key, 0) or 0)
        return out
