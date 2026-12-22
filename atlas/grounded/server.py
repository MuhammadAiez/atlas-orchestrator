"""A small HTTP API over one answerer, on the standard library alone.

    POST /ask      {"question": "...", "k": 4, "sources": false}
    GET  /healthz  liveness, and how many chunks are indexed
    GET  /metrics  answers, refusals, errors, tokens and cost since start

Bodies are capped, non-JSON is refused with 400, and every error is JSON.
``ThreadingHTTPServer`` is fine for a demo and a container behind a proxy;
put a real ASGI server in front if it needs to take load.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .answer import GroundedAnswerer

MAX_BODY = 64 * 1024


class _Counters:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.values = {"answered": 0, "refused": 0, "errors": 0,
                       "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}

    def add(self, **kw: float) -> None:
        with self.lock:
            for key, value in kw.items():
                self.values[key] += value

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return dict(self.values)


def make_server(answerer: GroundedAnswerer, host: str = "127.0.0.1",
                port: int = 8000) -> ThreadingHTTPServer:
    counters = _Counters()

    class Handler(BaseHTTPRequestHandler):
        server_version = "atlas-grounded"

        def log_message(self, fmt: str, *args: Any) -> None:  # quiet by default
            return

        def _send(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/healthz":
                self._send(200, {"ok": True, "chunks": len(answerer.index),
                                 "model": answerer.model.name})
            elif self.path == "/metrics":
                self._send(200, counters.snapshot())
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self) -> None:
            if self.path != "/ask":
                self._send(404, {"error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                self._send(413 if length > MAX_BODY else 400,
                           {"error": f"body must be 0 to {MAX_BODY} bytes"})
                return
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send(400, {"error": "body is not JSON"})
                return
            question = payload.get("question") if isinstance(payload, dict) else None
            k = payload.get("k", answerer.k) if isinstance(payload, dict) else None
            if not isinstance(question, str) or not question.strip():
                self._send(400, {"error": "'question' must be a non-empty string"})
                return
            if not isinstance(k, int) or isinstance(k, bool) or not 1 <= k <= 20:
                self._send(400, {"error": "'k' must be an integer from 1 to 20"})
                return
            try:
                result = answerer.ask(question, k=k)
            except Exception as exc:  # the API reports; it does not crash
                counters.add(errors=1)
                self._send(502, {"error": f"{type(exc).__name__}: {exc}"})
                return
            counters.add(answered=int(not result.refused), refused=int(result.refused),
                         input_tokens=result.input_tokens,
                         output_tokens=result.output_tokens,
                         cost_usd=result.cost_usd or 0.0)
            self._send(200, result.to_dict(include_sources=bool(payload.get("sources"))))

    return ThreadingHTTPServer((host, port), Handler)
