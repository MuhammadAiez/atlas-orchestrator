"""Metrics, alerts, traces and logs, against the tools whose formats they use.

``prometheus_answers`` holds what a real Prometheus answered to the same
samples. The OTLP tests read what is sent as a collector would.
"""

from __future__ import annotations

import json
import math
import threading
import unittest
import urllib.error
import urllib.request

from atlas import telemetry
from atlas.telemetry import (AlertRule, Collector, MetricsServer, Monitor,
                             QueryError, Registry, Tracer, parse_exposition)

from . import prometheus_answers as real


class TestExposition(unittest.TestCase):
    def test_the_text_format_exactly(self):
        registry = Registry()
        requests = registry.counter("req_total", "Requests\\ and\nmore",
                                    ("path",))
        requests.inc(3, path='a "q"\\\n')
        registry.gauge("depth", "Depth").set(-1.5)
        lag = registry.histogram("lag_seconds", "Lag", (0.1, 1.0))
        for value in (0.1, 0.5, 7):
            lag.observe(value)
        self.assertEqual(registry.expose(), (
            '# HELP req_total Requests\\\\ and\\nmore\n'
            '# TYPE req_total counter\n'
            'req_total{path="a \\"q\\"\\\\\\n"} 3.0\n'
            '# HELP depth Depth\n# TYPE depth gauge\ndepth -1.5\n'
            '# HELP lag_seconds Lag\n# TYPE lag_seconds histogram\n'
            'lag_seconds_bucket{le="0.1"} 1.0\n'
            'lag_seconds_bucket{le="1.0"} 2.0\n'
            'lag_seconds_bucket{le="+Inf"} 3.0\n'
            'lag_seconds_sum 7.6\nlag_seconds_count 3.0\n'))
        found = parse_exposition(registry.expose())
        self.assertEqual(found["req_total", (("path", 'a "q"\\\n'),)], 3)
        self.assertEqual(len(found), 7)

    def test_a_counter_without_labels_starts_at_zero(self):
        registry = Registry()
        registry.counter("x_total", "X")
        self.assertIn("\nx_total 0.0\n", registry.expose())

    def test_each_set_of_labels_has_its_own_histogram(self):
        registry = Registry()
        lag = registry.histogram("lag", "Lag", (1.0,), ("path",))
        lag.observe(0.5, path="a")
        lag.observe(3, path="b")
        found = parse_exposition(registry.expose())
        self.assertEqual(
            found["lag_bucket", (("le", "1.0"), ("path", "a"))], 1)
        self.assertEqual(
            found["lag_bucket", (("le", "1.0"), ("path", "b"))], 0)

    def test_mistakes_are_refused(self):
        registry = Registry()
        total = registry.counter("a_total", "A", ("path",))
        for wrong in (lambda: total.inc(-1, path="x"),
                      lambda: total.inc(),
                      lambda: total.inc(path="x", code="y"),
                      lambda: registry.gauge("a_total", "again"),
                      lambda: registry.gauge("a-b", "bad name"),
                      lambda: registry.gauge("a", "bad label", ("le",)),
                      lambda: registry.gauge("a", "bad label", ("x-y",)),
                      lambda: registry.counter("a", "no suffix"),
                      lambda: registry.histogram("h", "H", ()),
                      lambda: registry.histogram("h", "H", (2.0, 1.0)),
                      lambda: parse_exposition("a{b=c} 1"),
                      lambda: parse_exposition("a b c d")):
            with self.assertRaises(ValueError):
                wrong()

    def test_threads_lose_no_count(self):
        registry = Registry()
        total = registry.counter("a_total", "A")
        lag = registry.histogram("lag", "Lag", (1.0,))

        def work() -> None:
            for _ in range(2000):
                total.inc()
                lag.observe(0.5)
        threads = [threading.Thread(target=work) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        found = parse_exposition(registry.expose())
        self.assertEqual(found["a_total", ()], 16000)
        self.assertEqual(found["lag_sum", ()], 8000)


class TestQueries(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.monitor = Monitor()
        for n in range(real.SCRAPES):
            cls.monitor.add(real.page(n), n * real.STEP)

    def test_prometheus_gave_the_same_answers(self):
        self.assertEqual(set(real.ANSWERS), set(real.QUERIES))
        for query, answers in real.ANSWERS.items():
            for at, wanted in zip(real.TIMES, answers):
                with self.subTest(query, at=at):
                    found = {tuple(sorted(k)): v for k, v in
                             self.monitor.query(query, at).items()}
                    self.assertEqual(set(found), set(wanted))
                    for labels, value in wanted.items():
                        if math.isnan(value):
                            self.assertTrue(math.isnan(found[labels]))
                        else:
                            self.assertAlmostEqual(found[labels], value, 9)

    def test_prometheus_fired_the_same_alerts(self):
        rules = [AlertRule(*rule) for rule in real.RULES]
        monitor = Monitor(rules)
        fired: dict[str, dict[int, str]] = {rule.name: {} for rule in rules}
        for n in range(real.SCRAPES):
            at = n * real.STEP
            monitor.add(real.page(n), at)
            for alert in monitor.evaluate(at):
                fired[alert.rule.name].setdefault(at, "")
                fired[alert.rule.name][at] += dict(alert.labels).get(
                    "path", "")
        self.assertEqual({name: {at: "".join(sorted(paths))
                                 for at, paths in times.items()}
                          for name, times in fired.items()}, real.FIRING)

    def test_what_is_outside_the_subset_is_refused(self):
        for query in ("avg(pnl)", "pnl >", "rate(pnl)", "pnl pnl", "pnl{",
                      "1 > pnl", "rate(pnl[5])", "pnl $", "",
                      "sum by (path", 'pnl{path!="a"}', "sum(3)", "rate(3[1m])",
                      "histogram_quantile(0.5, 2)", "rate(", "pnl{path=a}"):
            with self.subTest(query):
                with self.assertRaises(QueryError):
                    self.monitor.query(query, 60)

    def test_a_rule_that_cannot_be_read_is_refused_at_once(self):
        with self.assertRaises(QueryError):
            Monitor([AlertRule("A", "median(x) > 1")])
        with self.assertRaises(QueryError):
            Monitor([AlertRule("A", "x > 1", "soon")])
        with self.assertRaises(QueryError):
            Monitor([AlertRule("A", "1 + 1")])


class TestAlertStates(unittest.TestCase):
    def test_pending_then_firing_then_starting_again(self):
        monitor = Monitor([AlertRule("High", "x > 1", "30s")])
        states = []
        for n, value in enumerate((0, 2, 2, 2, 0, 2, 2, 2)):
            monitor.add(f"x {value}\n", n * 15)
            firing = monitor.evaluate(n * 15)
            states.append("F" if firing else "p" if monitor.active else "-")
        self.assertEqual("".join(states), "-ppF-ppF")


class TestFilesForTheRealTools(unittest.TestCase):
    def test_the_rules_file(self):
        rule = AlertRule("High", "x > 1", "30s", "page", "It is high")
        [group] = json.loads(telemetry.rules_file("g", [rule]))["groups"]
        self.assertEqual(group["rules"], [{
            "alert": "High", "expr": "x > 1", "for": "30s",
            "labels": {"severity": "page"},
            "annotations": {"summary": "It is high"}}])

    def test_the_dashboard(self):
        board = json.loads(telemetry.dashboard(
            "D", [("A", "a", "s"), ("B", "b", "reqps"), ("C", "c", "s")]))
        self.assertEqual([p["targets"][0]["expr"] for p in board["panels"]],
                         ["a", "b", "c"])
        places = {(p["gridPos"]["x"], p["gridPos"]["y"])
                  for p in board["panels"]}
        self.assertEqual(places, {(0, 0), (12, 0), (0, 8)})


class TestServers(unittest.TestCase):
    def test_metrics_are_served_and_scraped(self):
        registry = Registry()
        registry.gauge("x", "X").set(4)
        server = MetricsServer(registry)
        self.addCleanup(server.stop)
        with urllib.request.urlopen(server.url + "/metrics") as reply:
            self.assertIn("version=0.0.4", reply.headers["Content-Type"])
        monitor = Monitor()
        self.assertEqual(monitor.scrape(server.url + "/metrics", 10), 1)
        self.assertEqual(list(monitor.query("x", 10).values()), [4])
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(server.url + "/other")
        self.assertEqual(caught.exception.code, 404)
        caught.exception.close()


class TestTraces(unittest.TestCase):
    def setUp(self) -> None:
        self.collector = Collector()
        self.addCleanup(self.collector.stop)
        self.now = 1000.0

    def tracer(self, name: str = "svc") -> Tracer:
        return Tracer(name, self.collector.url, lambda: self.now)

    def test_spans_nest_and_logs_name_their_span(self):
        tracer = self.tracer()
        tracer.log("INFO", "outside")
        with tracer.span("outer", size=3) as outer:
            self.now += 1
            with tracer.span("inner", ratio=0.5, ok=True) as inner:
                tracer.log("WARN", "slow", delay=2)
                self.now += 2
            self.assertIs(tracer.current, outer)
        self.assertIsNone(tracer.current)
        self.assertEqual(self.collector.spans, [])
        tracer.flush()
        first, second = self.collector.trace(outer.trace_id)
        self.assertEqual((first.name, first.parent_id), ("outer", ""))
        self.assertEqual((second.name, second.parent_id),
                         ("inner", outer.span_id))
        self.assertEqual((first.end - first.start, second.end - second.start),
                         (3, 2))
        self.assertEqual(second.attributes, {
            "service.name": "svc", "ratio": 0.5, "ok": True})
        self.assertEqual(first.attributes["size"], 3)
        [log] = self.collector.logs(outer.trace_id)
        self.assertEqual((log["message"], log["level"], log["span_id"],
                          log["delay"], log["service.name"]),
                         ("slow", "WARN", inner.span_id, 2, "svc"))
        self.assertEqual(len(self.collector.records), 2)
        tracer.flush()
        self.assertEqual(len(self.collector.spans), 2)

    def test_a_trace_crosses_services(self):
        caller, server = self.tracer("a"), self.tracer("b")
        with caller.span("call") as call:
            with server.span("serve", call.traceparent) as serve:
                pass
        self.assertEqual((serve.trace_id, serve.parent_id),
                         (call.trace_id, call.span_id))
        with server.span("serve", "not a traceparent") as other:
            pass
        self.assertEqual(other.parent_id, "")
        self.assertNotEqual(other.trace_id, call.trace_id)

    def test_an_error_is_recorded_and_raised(self):
        tracer = self.tracer()
        with self.assertRaises(KeyError):
            with tracer.span("work") as span:
                raise KeyError("gone")
        self.assertIsNone(tracer.current)
        tracer.flush()
        [found] = self.collector.trace(span.trace_id)
        self.assertEqual(found.error, "KeyError: 'gone'")

    def test_threads_have_their_own_spans(self):
        tracer = self.tracer()
        seen = []
        with tracer.span("main"):
            thread = threading.Thread(target=lambda: seen.append(
                tracer.current))
            thread.start()
            thread.join()
        self.assertEqual(seen, [None])

    def test_the_slowest_of_a_window(self):
        tracer = self.tracer()
        for took in (1, 9, 2):
            with tracer.span("work"):
                self.now += took
        with tracer.span("other"):
            self.now += 50
        tracer.flush()
        found = self.collector.slowest("work", 0, 2000)
        assert found is not None
        self.assertEqual(found.end - found.start, 9)
        later = self.collector.slowest("work", 1005, 2000)
        assert later is not None
        self.assertEqual(later.end - later.start, 2)
        self.assertIsNone(self.collector.slowest("none", 0, 2000))

    def test_the_wire_is_otlp_json(self):
        """The field names and encodings the OTLP specification gives."""
        sent = []
        tracer = self.tracer()
        tracer._post = lambda kind, body: sent.append((kind, body))
        with tracer.span("work", n=2):
            tracer.log("ERROR", "bad")
        tracer.flush()
        (kind, traces), (other, logs) = sent
        self.assertEqual((kind, other), ("traces", "logs"))
        [span] = traces["resourceSpans"][0]["scopeSpans"][0]["spans"]
        self.assertRegex(span["traceId"], "^[0-9a-f]{32}$")
        self.assertRegex(span["spanId"], "^[0-9a-f]{16}$")
        self.assertEqual(span["startTimeUnixNano"], "1000000000000")
        self.assertEqual(span["attributes"],
                         [{"key": "n", "value": {"intValue": "2"}}])
        [log] = logs["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
        self.assertEqual((log["severityNumber"], log["severityText"],
                          log["traceId"]), (17, "ERROR", span["traceId"]))

    def test_what_is_not_otlp_is_refused(self):
        for path, body in (("/v1/traces", b"{}"), ("/v1/traces", b"nope"),
                           ("/v2/x", b"{}")):
            request = urllib.request.Request(self.collector.url + path, body)
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request)
            self.assertEqual(caught.exception.code, 400)
            caught.exception.close()


class TestAgainstOpenTelemetry(unittest.TestCase):
    def test_its_own_messages_parse_what_is_sent(self):
        try:
            from google.protobuf import json_format
            from opentelemetry.proto.collector.logs.v1 import (
                logs_service_pb2)
            from opentelemetry.proto.collector.trace.v1 import (
                trace_service_pb2)
        except ImportError:
            self.skipTest("opentelemetry-proto is not installed")
        sent = {}
        tracer = Tracer("svc", "http://127.0.0.1:9")
        tracer._post = sent.__setitem__
        with tracer.span("outer"):
            with tracer.span("inner", a=1, b=0.5, c=True, d="x"):
                tracer.log("WARN", "slow")
        tracer.flush()
        traces = json_format.ParseDict(
            sent["traces"], trace_service_pb2.ExportTraceServiceRequest())
        logs = json_format.ParseDict(
            sent["logs"], logs_service_pb2.ExportLogsServiceRequest())
        self.assertEqual(
            len(traces.resource_spans[0].scope_spans[0].spans), 2)
        self.assertEqual(logs.resource_logs[0].scope_logs[0].log_records[0]
                         .body.string_value, "slow")


if __name__ == "__main__":
    unittest.main()
