"""Metrics, alerts, traces and logs, in the formats the usual tools speak.

Four catalogued designs ask for Prometheus and Grafana, and four for
OpenTelemetry. This is the part of them a system needs to prove that it can be
watched, without a dependency:

* ``Registry`` holds counters, gauges and histograms and writes them in
  Prometheus's text format, and ``MetricsServer`` serves them at
  ``/metrics``.
* ``Monitor`` scrapes, keeps the samples, answers queries and evaluates
  ``AlertRule`` as Prometheus would. ``rules_file`` writes the same rules for a
  real Prometheus, and ``dashboard`` a dashboard for Grafana.
* ``Tracer`` makes spans, carries them across calls in a W3C ``traceparent``,
  and writes log records that name the span they belong to. It sends both to
  any OpenTelemetry collector as OTLP over HTTP in JSON.
* ``Collector`` is a small one of those, which finds spans and the logs that
  belong to them.

``Monitor.query`` reads a subset of PromQL: selectors with ``=`` matchers,
``rate``, ``increase`` and ``max_over_time`` over a range,
``histogram_quantile``, ``sum`` and ``max`` with or without ``by``,
arithmetic, and comparisons with a number. ``rate`` extrapolates to the edges
of its window as Prometheus 2 does. Anything else raises ``QueryError``.
"""

from __future__ import annotations

import contextlib
import json
import math
import re
import secrets
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

Labels = tuple[tuple[str, str], ...]
Sample = tuple[str, Labels]

_NAME = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
_LABEL = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")


class QueryError(ValueError):
    """An expression outside the PromQL this understands."""


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def _number(value: float) -> str:
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    if math.isnan(value):
        return "NaN"
    return repr(float(value))


def _escape(text: str) -> str:
    return text.replace("\\", r"\\").replace("\n", r"\n").replace('"', r'\"')


def _labels(pairs: Iterable[tuple[str, str]]) -> str:
    text = ",".join(f'{k}="{_escape(v)}"' for k, v in pairs)
    return "{" + text + "}" if text else ""


class Metric:
    """One family of time series, a series to each set of label values."""

    kind = ""

    def __init__(self, name: str, text: str, labels: Sequence[str] = ()):
        if not _NAME.fullmatch(name):
            raise ValueError(f"{name!r} is not a metric name")
        for label in labels:
            if not _LABEL.fullmatch(label) or label in ("le", "quantile"):
                raise ValueError(f"{label!r} cannot be a label here")
        self.name, self.text, self.labels = name, text, tuple(labels)
        self.lock = threading.Lock()
        self.values: dict[tuple[str, ...], Any] = {}

    def _key(self, labels: Mapping[str, str]) -> tuple[str, ...]:
        if set(labels) != set(self.labels):
            raise ValueError(f"{self.name} has the labels "
                             f"{', '.join(self.labels) or 'none'}")
        return tuple(str(labels[name]) for name in self.labels)

    def samples(self) -> Iterator[tuple[str, Labels, float]]:
        with self.lock:
            items = sorted(self.values.items())
        for key, value in items:
            yield self.name, tuple(zip(self.labels, key)), value


class Counter(Metric):
    kind = "counter"

    def __init__(self, name: str, text: str, labels: Sequence[str] = ()):
        if not name.endswith("_total"):
            raise ValueError("a counter's name ends in _total")
        super().__init__(name, text, labels)
        if not labels:
            self.values[()] = 0.0

    def inc(self, amount: float = 1.0, **labels: str) -> None:
        if amount < 0:
            raise ValueError("a counter only goes up")
        key = self._key(labels)
        with self.lock:
            self.values[key] = self.values.get(key, 0.0) + amount


class Gauge(Metric):
    kind = "gauge"

    def set(self, value: float, **labels: str) -> None:
        with self.lock:
            self.values[self._key(labels)] = float(value)


class Histogram(Metric):
    kind = "histogram"

    def __init__(self, name: str, text: str, buckets: Sequence[float],
                 labels: Sequence[str] = ()):
        super().__init__(name, text, labels)
        if not buckets or list(buckets) != sorted(set(buckets)):
            raise ValueError("buckets are given once each, in order")
        self.buckets = tuple(b for b in buckets if not math.isinf(b))

    def observe(self, value: float, **labels: str) -> None:
        key = self._key(labels)
        with self.lock:
            counts, total = self.values.get(
                key, ([0] * (len(self.buckets) + 1), 0.0))
            place = next((n for n, edge in enumerate(self.buckets)
                          if value <= edge), len(self.buckets))
            counts[place] += 1
            self.values[key] = (counts, total + value)

    def samples(self) -> Iterator[tuple[str, Labels, float]]:
        with self.lock:
            items = [(k, list(c), t) for k, (c, t) in
                     sorted(self.values.items())]
        for key, counts, total in items:
            labels = tuple(zip(self.labels, key))
            running = 0
            for edge, count in zip((*self.buckets, math.inf), counts):
                running += count
                yield (f"{self.name}_bucket",
                       (*labels, ("le", _number(edge))), running)
            yield f"{self.name}_sum", labels, total
            yield f"{self.name}_count", labels, running


class Registry:
    """The metrics one service exposes."""

    def __init__(self) -> None:
        self.metrics: dict[str, Metric] = {}

    def _add(self, metric: Any) -> Any:
        if metric.name in self.metrics:
            raise ValueError(f"{metric.name} is registered")
        self.metrics[metric.name] = metric
        return metric

    def counter(self, name: str, text: str,
                labels: Sequence[str] = ()) -> Counter:
        return self._add(Counter(name, text, labels))

    def gauge(self, name: str, text: str,
              labels: Sequence[str] = ()) -> Gauge:
        return self._add(Gauge(name, text, labels))

    def histogram(self, name: str, text: str, buckets: Sequence[float],
                  labels: Sequence[str] = ()) -> Histogram:
        return self._add(Histogram(name, text, buckets, labels))

    def expose(self) -> str:
        """Every metric in Prometheus's text format, version 0.0.4."""
        lines = []
        for metric in self.metrics.values():
            text = metric.text.replace("\\", r"\\").replace("\n", r"\n")
            lines += [f"# HELP {metric.name} {text}",
                      f"# TYPE {metric.name} {metric.kind}"]
            lines += [f"{name}{_labels(labels)} {_number(value)}"
                      for name, labels, value in metric.samples()]
        return "\n".join(lines) + "\n"


_SAMPLE = re.compile(r"([a-zA-Z_:][\w:]*)(?:\{(.*)\})?\s+(\S+)(?:\s+-?\d+)?")
_PAIR = re.compile(r'\s*([a-zA-Z_]\w*)\s*=\s*"((?:[^"\\]|\\.)*)"\s*(?:,|$)')


def parse_exposition(text: str) -> dict[Sample, float]:
    """The samples in Prometheus's text format, or ValueError."""
    found = {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        match = _SAMPLE.fullmatch(line.strip())
        if match is None:
            raise ValueError(f"not a sample: {line!r}")
        name, inside, value = match.groups()
        labels, at = [], 0
        while inside and at < len(inside):
            pair = _PAIR.match(inside, at)
            if pair is None:
                raise ValueError(f"not labels: {inside!r}")
            labels.append((pair[1], re.sub(
                r"\\(.)", lambda m: {"n": "\n"}.get(m[1], m[1]), pair[2])))
            at = pair.end()
        found[name, tuple(sorted(labels))] = float(value)
    return found


# ---------------------------------------------------------------------------
# Scraping, querying and alerting
# ---------------------------------------------------------------------------

_UNITS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400}
_WORDS = re.compile(r"\s*(?:([0-9]+(?:ms|[smhd]))(?![\w.])|"
                    r"([0-9]*\.?[0-9]+(?:[eE][+-]?[0-9]+)?)|"
                    r"([a-zA-Z_:][\w:]*)|(\"(?:[^\"\\]|\\.)*\")|"
                    r"([<>=!]=|[-+*/<>=(){}\[\],]))")
_RANGED = ("rate", "increase", "max_over_time")
#: A sample older than this is no longer the current value.
STALE = 300.0

Vector = dict[Labels, float]


class _Query:
    """Parses and evaluates one expression at one moment."""

    def __init__(self, text: str, monitor: Monitor, at: float):
        self.text, self.monitor, self.now = text, monitor, at
        self.words: list[tuple[str, str]] = []
        place = 0
        while text[place:].strip():
            match = _WORDS.match(text, place)
            if match is None:
                raise QueryError(f"cannot read {text[place:]!r}")
            kinds = ("range", "number", "name", "string", "mark")
            self.words += [(k, g) for k, g in zip(kinds, match.groups())
                           if g is not None]
            place = match.end()
        self.at = 0

    def peek(self) -> str:
        return self.words[self.at][1] if self.at < len(self.words) else ""

    def take(self, *texts: str) -> str | None:
        if self.peek() in texts and self.peek():
            self.at += 1
            return self.words[self.at - 1][1]
        return None

    def word(self, *kinds: str) -> str:
        """The next word, which must be of one of these kinds."""
        if self.at >= len(self.words):
            raise QueryError(f"{self.text!r} ends too soon")
        kind, word = self.words[self.at]
        if kind not in kinds:
            raise QueryError(f"did not expect {word!r} in {self.text!r}")
        self.at += 1
        return word

    def series_of(self, value: Any) -> Vector:
        if not isinstance(value, dict):
            raise QueryError(f"{self.text!r} has a number where series are "
                             f"needed")
        return value

    def need(self, text: str) -> None:
        if self.take(text) is None:
            raise QueryError(f"expected {text!r} at {self.peek()!r} in "
                             f"{self.text!r}")

    def run(self) -> Any:
        value = self.compare()
        if self.at < len(self.words):
            raise QueryError(f"did not expect {self.peek()!r} in "
                             f"{self.text!r}")
        return value

    def compare(self) -> Any:
        left = self.sum_()
        op = self.take("<", ">", "<=", ">=", "==", "!=")
        if op is None:
            return left
        right = self.sum_()
        if not isinstance(left, dict) or isinstance(right, dict):
            raise QueryError("only a comparison of series with a number is "
                             "understood")
        return {k: v for k, v in left.items() if _COMPARE[op](v, right)}

    def sum_(self) -> Any:
        left = self.product()
        while op := self.take("+", "-"):
            left = self._arithmetic(op, left, self.product())
        return left

    def product(self) -> Any:
        left = self.unit()
        while op := self.take("*", "/"):
            left = self._arithmetic(op, left, self.unit())
        return left

    @staticmethod
    def _arithmetic(op: str, a: Any, b: Any) -> Any:
        def one(x: float, y: float) -> float:
            if op == "/":
                return x / y if y else (math.nan if x == 0 or x != x else
                                        math.copysign(math.inf, x))
            return x + y if op == "+" else x - y if op == "-" else x * y
        if isinstance(a, dict) and isinstance(b, dict):
            return {_unnamed(k): one(v, b2) for k, v in a.items()
                    for k2, b2 in b.items() if _unnamed(k) == _unnamed(k2)}
        if isinstance(a, dict):
            return {_unnamed(k): one(v, b) for k, v in a.items()}
        if isinstance(b, dict):
            return {_unnamed(k): one(a, v) for k, v in b.items()}
        return one(a, b)

    def unit(self) -> Any:
        if self.take("("):
            inner = self.compare()
            self.need(")")
            return inner
        if self.take("-"):
            return self._arithmetic("*", self.unit(), -1.0)
        if self.at < len(self.words) and self.words[self.at][0] == "number":
            return float(self.word("number"))
        word = self.word("name")
        if word in _RANGED:
            self.need("(")
            name, matchers = self.selector(self.word("name"))
            self.need("[")
            text = self.word("range")
            self.need("]")
            self.need(")")
            return self.over_time(word, name, matchers, seconds(text))
        if word == "histogram_quantile":
            self.need("(")
            q = self.sum_()
            self.need(",")
            buckets = self.series_of(self.sum_())
            self.need(")")
            return _quantile(q, buckets)
        if word in ("sum", "max"):
            by = self.by()
            self.need("(")
            inner = self.series_of(self.compare())
            self.need(")")
            by = by if by is not None else self.by()
            groups: dict[Labels, list[float]] = {}
            for labels, value in inner.items():
                groups.setdefault(tuple(p for p in labels if p[0] in (
                    by or ())), []).append(value)
            return {k: (sum if word == "sum" else max)(v)
                    for k, v in groups.items()}
        if self.peek() == "(":
            raise QueryError(f"{word}() is not in this subset of PromQL")
        name, matchers = self.selector(word)
        found = {}
        for labels, points in self.monitor.series(name, matchers):
            past = [(t, v) for t, v in points if t <= self.now]
            if past and self.now - past[-1][0] <= STALE:
                found[(("__name__", name), *labels)] = past[-1][1]
        return found

    def by(self) -> list[str] | None:
        if self.take("by") is None:
            return None
        self.need("(")
        names = []
        while not self.take(")"):
            names.append(self.word("name"))
            self.take(",")
        return names

    def selector(self, name: str) -> tuple[str, dict[str, str]]:
        matchers = {}
        if self.take("{"):
            while not self.take("}"):
                label = self.word("name")
                self.need("=")
                matchers[label] = json.loads(self.word("string"))
                self.take(",")
        return name, matchers

    def over_time(self, how: str, name: str, matchers: Mapping[str, str],
                  window: float) -> Vector:
        found = {}
        start = self.now - window
        for labels, points in self.monitor.series(name, matchers):
            inside = [(t, v) for t, v in points if start <= t <= self.now]
            if how == "max_over_time":
                if inside:
                    found[labels] = max(v for _, v in inside)
            elif len(inside) > 1:
                gained = _increase(inside, start, self.now)
                found[labels] = gained / window if how == "rate" else gained
        return found


_COMPARE: dict[str, Callable[[float, float], bool]] = {
    "<": lambda a, b: a < b, ">": lambda a, b: a > b,
    "<=": lambda a, b: a <= b, ">=": lambda a, b: a >= b,
    "==": lambda a, b: a == b, "!=": lambda a, b: a != b}


def _unnamed(labels: Labels) -> Labels:
    return tuple(p for p in labels if p[0] != "__name__")


def seconds(text: str) -> float:
    """A duration such as ``5m``."""
    found = re.fullmatch(r"(\d+)(ms|[smhd])", text)
    if found is None:
        raise QueryError(f"{text!r} is not a duration")
    return int(found[1]) * _UNITS[found[2]]


def _increase(points: list[tuple[float, float]], start: float,
              end: float) -> float:
    """A counter's growth over a window, extrapolated as Prometheus does."""
    gained = points[-1][1] - points[0][1]
    for (_, before), (_, after) in zip(points, points[1:]):
        if after < before:                 # it restarted from zero
            gained += before
    sampled = points[-1][0] - points[0][0]
    step = sampled / (len(points) - 1)
    to_start, to_end = points[0][0] - start, end - points[-1][0]
    if to_start >= step * 1.1:
        to_start = step / 2
    if gained > 0 and points[0][1] >= 0:
        to_start = min(to_start, sampled * points[0][1] / gained)
    if to_end >= step * 1.1:
        to_end = step / 2
    return gained * (sampled + to_start + to_end) / sampled


def _quantile(q: float, buckets: Vector) -> Vector:
    """``histogram_quantile``: linear inside the bucket it falls in."""
    groups: dict[Labels, list[tuple[float, float]]] = {}
    for labels, count in buckets.items():
        edge = dict(labels).get("le")
        if edge is not None:
            groups.setdefault(tuple(
                p for p in _unnamed(labels) if p[0] != "le"), []).append(
                    (float(edge), count))
    found = {}
    for labels, edges in groups.items():
        edges.sort()
        total = edges[-1][1]
        if not math.isinf(edges[-1][0]) or len(edges) < 2 or total == 0:
            found[labels] = math.nan
            continue
        rank = q * total
        place = next(n for n, (_, c) in enumerate(edges) if c >= rank)
        if place == len(edges) - 1:
            found[labels] = edges[-2][0]
            continue
        low, before = edges[place - 1] if place else (0.0, 0.0)
        high, upto = edges[place]
        found[labels] = low + (high - low) * (
            (rank - before) / (upto - before))
    return found


@dataclass(frozen=True)
class AlertRule:
    """An alert that fires when ``expr`` has held for ``lasting``."""

    name: str
    expr: str
    lasting: str = "0s"
    severity: str = "page"
    summary: str = ""


@dataclass
class Alert:
    rule: AlertRule
    labels: Labels
    since: float
    value: float
    state: str = "pending"


class Monitor:
    """Scrapes metrics, and evaluates rules over what it has seen."""

    def __init__(self, rules: Sequence[AlertRule] = ()):
        self.rules = list(rules)
        self.points: dict[Sample, list[tuple[float, float]]] = {}
        self.active: dict[tuple[str, Labels], Alert] = {}
        for rule in self.rules:
            query = _Query(rule.expr, self, 0.0)
            query.series_of(query.run())
            seconds(rule.lasting)

    def scrape(self, url: str, at: float) -> int:
        """Read a ``/metrics`` page as of ``at``; how many samples it had."""
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=10) as reply:
            text = reply.read().decode()
        return self.add(text, at)

    def add(self, text: str, at: float) -> int:
        found = parse_exposition(text)
        for sample, value in found.items():
            self.points.setdefault(sample, []).append((at, value))
        return len(found)

    def series(self, name: str, matchers: Mapping[str, str],
               ) -> Iterator[tuple[Labels, list[tuple[float, float]]]]:
        for (found, labels), points in self.points.items():
            if found == name and all(dict(labels).get(k) == v
                                     for k, v in matchers.items()):
                yield labels, points

    def query(self, expr: str, at: float) -> Any:
        """A number, or a value for each set of labels."""
        return _Query(expr, self, at).run()

    def evaluate(self, at: float) -> list[Alert]:
        """Bring every rule up to date; the alerts that are firing."""
        for rule in self.rules:
            seen = {_unnamed(k): v for k, v in
                    self.query(rule.expr, at).items()}
            for key in [k for k in self.active
                        if k[0] == rule.name and k[1] not in seen]:
                del self.active[key]
            for labels, value in seen.items():
                alert = self.active.setdefault(
                    (rule.name, labels), Alert(rule, labels, at, value))
                alert.value = value
                if at - alert.since >= seconds(rule.lasting):
                    alert.state = "firing"
        return [a for a in self.active.values() if a.state == "firing"]


def rules_file(group: str, rules: Sequence[AlertRule],
               interval: str = "15s") -> str:
    """The rules as a file Prometheus loads. JSON is YAML."""
    return json.dumps({"groups": [{
        "name": group, "interval": interval, "rules": [{
            "alert": r.name, "expr": r.expr, "for": r.lasting,
            "labels": {"severity": r.severity},
            "annotations": {"summary": r.summary}} for r in rules]}]},
        indent=2) + "\n"


def dashboard(title: str, panels: Sequence[tuple[str, str, str]]) -> str:
    """A Grafana dashboard: a graph for each title, expression and unit."""
    return json.dumps({
        "title": title, "schemaVersion": 39, "refresh": "10s",
        "time": {"from": "now-1h", "to": "now"},
        "panels": [{
            "id": n + 1, "type": "timeseries", "title": name,
            "datasource": {"type": "prometheus"},
            "gridPos": {"h": 8, "w": 12, "x": 12 * (n % 2), "y": 8 * (n // 2)},
            "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
            "targets": [{"refId": "A", "expr": expr}]}
            for n, (name, expr, unit) in enumerate(panels)]}, indent=2) + "\n"


# ---------------------------------------------------------------------------
# Traces and logs
# ---------------------------------------------------------------------------

_PARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}")
LEVELS = {"DEBUG": 5, "INFO": 9, "WARN": 13, "ERROR": 17}


def _attributes(values: Mapping[str, Any]) -> list[dict[str, Any]]:
    def one(value: Any) -> dict[str, Any]:
        if isinstance(value, bool):
            return {"boolValue": value}
        if isinstance(value, int):
            return {"intValue": str(value)}
        if isinstance(value, float):
            return {"doubleValue": value}
        return {"stringValue": str(value)}
    return [{"key": k, "value": one(v)} for k, v in values.items()]


def _plain(attributes: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    found = {}
    for item in attributes:
        [(kind, value)] = item["value"].items()
        found[item["key"]] = int(value) if kind == "intValue" else value
    return found


@dataclass
class Span:
    name: str
    trace_id: str
    span_id: str
    parent_id: str = ""
    start: float = 0.0
    end: float = 0.0
    attributes: dict[str, Any] = field(default_factory=dict)
    error: str = ""

    @property
    def traceparent(self) -> str:
        """The header that lets another service continue this trace."""
        return f"00-{self.trace_id}-{self.span_id}-01"


class Tracer:
    """Makes spans and logs for one service, and sends them to a collector.

    ``clock`` gives seconds since the epoch. Nothing is sent until ``flush``.
    """

    def __init__(self, service: str, endpoint: str,
                 clock: Callable[[], float] = time.time):
        self.service, self.endpoint = service, endpoint.rstrip("/")
        self.clock = clock
        self.done: list[Span] = []
        self.logs: list[dict[str, Any]] = []
        self.local = threading.local()

    @property
    def current(self) -> Span | None:
        stack = getattr(self.local, "stack", [])
        return stack[-1] if stack else None

    @contextlib.contextmanager
    def span(self, name: str, traceparent: str | None = None,
             **attributes: Any) -> Iterator[Span]:
        """A span inside the current one, or inside the caller's."""
        inside = self.current
        trace, parent = secrets.token_hex(16), ""
        if traceparent is not None:
            given = _PARENT.fullmatch(traceparent)
            if given is not None:
                trace, parent = given.groups()
        elif inside is not None:
            trace, parent = inside.trace_id, inside.span_id
        span = Span(name, trace, secrets.token_hex(8), parent, self.clock(),
                    attributes=dict(attributes))
        self.local.stack = [*getattr(self.local, "stack", []), span]
        try:
            yield span
        except Exception as exc:
            span.error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            self.local.stack = self.local.stack[:-1]
            span.end = self.clock()
            self.done.append(span)

    def log(self, level: str, message: str, **attributes: Any) -> None:
        """A log record, tied to the span it was written in."""
        span = self.current
        nanos = str(int(self.clock() * 1e9))
        record: dict[str, Any] = {
            "timeUnixNano": nanos, "severityNumber": LEVELS[level],
            "severityText": level, "body": {"stringValue": message},
            "attributes": _attributes(attributes)}
        if span is not None:
            record.update(traceId=span.trace_id, spanId=span.span_id)
        self.logs.append(record)

    def flush(self) -> None:
        """Send what has ended, as OTLP/HTTP in JSON."""
        resource = {"attributes": _attributes({"service.name": self.service})}
        spans, self.done = self.done, []
        logs, self.logs = self.logs, []
        if spans:
            self._post("traces", {"resourceSpans": [{
                "resource": resource, "scopeSpans": [{
                    "scope": {"name": "atlas"}, "spans": [{
                        "traceId": s.trace_id, "spanId": s.span_id,
                        "parentSpanId": s.parent_id, "name": s.name,
                        "kind": 1,
                        "startTimeUnixNano": str(int(s.start * 1e9)),
                        "endTimeUnixNano": str(int(s.end * 1e9)),
                        "attributes": _attributes(s.attributes),
                        "status": ({"code": 2, "message": s.error}
                                   if s.error else {})} for s in spans]}]}]})
        if logs:
            self._post("logs", {"resourceLogs": [{
                "resource": resource, "scopeLogs": [{
                    "scope": {"name": "atlas"}, "logRecords": logs}]}]})

    def _post(self, kind: str, body: Any) -> None:
        request = urllib.request.Request(
            f"{self.endpoint}/v1/{kind}", data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=10) as reply:
            reply.read()


# ---------------------------------------------------------------------------
# Loopback servers
# ---------------------------------------------------------------------------

class _Http(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64


class _Handler(BaseHTTPRequestHandler):
    def reply(self, status: int, body: bytes, kind: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


class _Server:
    def __init__(self, handler: type):
        self.httpd = _Http(("127.0.0.1", 0), handler)
        self.httpd.owner = self  # type: ignore[attr-defined]
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


class _MetricsHandler(_Handler):
    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        owner: MetricsServer = self.server.owner  # type: ignore[attr-defined]
        if self.path != "/metrics":
            self.reply(404, b"not found\n", "text/plain")
            return
        self.reply(200, owner.registry.expose().encode(),
                   "text/plain; version=0.0.4; charset=utf-8")


class MetricsServer(_Server):
    """A registry at ``/metrics`` on loopback."""

    def __init__(self, registry: Registry):
        self.registry = registry
        super().__init__(_MetricsHandler)


class _CollectorHandler(_Handler):
    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        owner: Collector = self.server.owner  # type: ignore[attr-defined]
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            owner.receive(self.path, json.loads(body))
        except (KeyError, ValueError, TypeError) as exc:
            self.reply(400, json.dumps({"message": str(exc)}).encode(),
                       "application/json")
        else:
            self.reply(200, b"{}", "application/json")


class Collector(_Server):
    """Takes OTLP over HTTP in JSON, and keeps spans and logs together."""

    def __init__(self) -> None:
        self.spans: list[Span] = []
        self.records: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        super().__init__(_CollectorHandler)

    def receive(self, path: str, body: Mapping[str, Any]) -> None:
        if path == "/v1/traces":
            for group in body["resourceSpans"]:
                owner = _plain(group["resource"]["attributes"])
                for scope in group["scopeSpans"]:
                    for s in scope["spans"]:
                        span = Span(
                            s["name"], s["traceId"], s["spanId"],
                            s.get("parentSpanId", ""),
                            int(s["startTimeUnixNano"]) / 1e9,
                            int(s["endTimeUnixNano"]) / 1e9,
                            {**owner, **_plain(s.get("attributes", []))},
                            s.get("status", {}).get("message", ""))
                        with self.lock:
                            self.spans.append(span)
        elif path == "/v1/logs":
            for group in body["resourceLogs"]:
                owner = _plain(group["resource"]["attributes"])
                for scope in group["scopeLogs"]:
                    for r in scope["logRecords"]:
                        record = {
                            "at": int(r["timeUnixNano"]) / 1e9,
                            "level": r["severityText"],
                            "message": r["body"]["stringValue"],
                            "trace_id": r.get("traceId", ""),
                            "span_id": r.get("spanId", ""),
                            **owner, **_plain(r.get("attributes", []))}
                        with self.lock:
                            self.records.append(record)
        else:
            raise ValueError(f"no such endpoint: {path}")

    def trace(self, trace_id: str) -> list[Span]:
        """A trace's spans, in the order they started."""
        with self.lock:
            return sorted((s for s in self.spans if s.trace_id == trace_id),
                          key=lambda s: s.start)

    def logs(self, trace_id: str) -> list[dict[str, Any]]:
        """Every log written inside a trace, whichever service wrote it."""
        with self.lock:
            return [r for r in self.records if r["trace_id"] == trace_id]

    def slowest(self, name: str, since: float, until: float) -> Span | None:
        """The longest span of a name that started in a window."""
        with self.lock:
            found = [s for s in self.spans
                     if s.name == name and since <= s.start <= until]
        return max(found, key=lambda s: s.end - s.start, default=None)
