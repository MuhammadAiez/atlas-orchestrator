"""Every HTTP server in the package reads a request before it answers.

One that answers first and hangs up may do so while the client is still
sending. Windows then drops the connection, and the answer with it: a request
that should have had a 404 raised ConnectionAbortedError, once in many runs.
Here the client is slow on purpose, so it shows every time and on any system.
"""

from __future__ import annotations

import importlib
import pkgutil
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import atlas
from atlas.systems import dockerized_rag_records_agent as rag
from atlas.systems import real_time_agent_source_allocation_pipeline as ap


def handlers() -> list[tuple[type, str]]:
    """Each handler in the package that takes a body, and how it is sent."""
    for module in pkgutil.walk_packages(atlas.__path__, "atlas."):
        if not module.name.endswith("__main__"):
            importlib.import_module(module.name)
    found, look = [], [BaseHTTPRequestHandler]
    while look:
        kind = look.pop()
        look += kind.__subclasses__()
        if kind.__module__.startswith("atlas."):
            found += [(kind, verb) for verb in ("POST", "PUT")
                      if hasattr(kind, f"do_{verb}")]
    return sorted(set(found), key=lambda f: (f[0].__module__,
                                             f[0].__qualname__, f[1]))


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        pass                                # its owner here is a stand-in


def slowly(handler: type, verb: str) -> tuple[bytes, bytes]:
    """What comes back before the body is sent, and after it."""
    server = _Server(("127.0.0.1", 0), handler)
    server.owner = mock.MagicMock()
    thread = threading.Thread(target=server.serve_forever, daemon=True,
                              kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        with socket.create_connection(server.server_address,
                                      timeout=10) as line:
            line.sendall(f"{verb} /nowhere HTTP/1.1\r\nHost: x\r\n"
                         f"Content-Length: 2\r\n\r\n".encode())
            line.settimeout(0.3)
            try:
                early = line.recv(100) or b"it hung up"
            except socket.timeout:
                early = b""
            line.settimeout(10)
            line.sendall(b"{}")
            late = b""
            while part := line.recv(1000):
                late += part
            return early, late
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class TestServers(unittest.TestCase):
    def test_none_answers_before_it_has_read(self):
        found = handlers()
        self.assertGreaterEqual(len(found), 9)
        for handler, verb in found:
            with self.subTest(f"{handler.__module__}.{handler.__name__}"):
                self.assertEqual(slowly(handler, verb)[0], b"")

    def test_the_answer_comes_after(self):
        for handler, status in ((rag._APIHandler, b"404"),
                                (rag._ModelHandler, b"404"),
                                (ap._GatewayHandler, b"405")):
            with self.subTest(handler.__name__):
                self.assertEqual(slowly(handler, "POST")[1].split()[1],
                                 status)


if __name__ == "__main__":
    unittest.main()
