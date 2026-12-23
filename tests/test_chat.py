"""The chat client, against a server that answers wrongly on request."""

from __future__ import annotations

import contextlib
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from atlas.chat import Chat, ChatError, ChatServer
from atlas.facts import compare_facts, invented_facts

ASK = [{"role": "user", "content": "Hello"}]


@contextlib.contextmanager
def raw_server(status: int, body: bytes):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler's name
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass
    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever,
                              kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class TestChat(unittest.TestCase):
    def test_what_is_sent_and_what_comes_back(self):
        seen = []

        def respond(body):
            seen.append(body)
            return {"role": "assistant", "content": "Hi"}
        server = ChatServer(respond, "sesame")
        try:
            chat = Chat(server.url + "/", "sesame", "m1")
            tool = {"type": "function", "function": {"name": "t"}}
            # a proxy in the environment must not be sent a loopback address
            with mock.patch.dict("os.environ", {
                    "http_proxy": "http://127.0.0.1:1", "no_proxy": "",
                    "NO_PROXY": ""}):
                self.assertEqual(Chat(server.url, "sesame", "m1").complete(
                    ASK)["content"], "Hi")
            chat.complete(ASK, [tool])
            self.assertEqual(seen, [
                {"model": "m1", "temperature": 0, "messages": ASK},
                {"model": "m1", "temperature": 0, "messages": ASK,
                 "tools": [tool]}])
            with self.assertRaisesRegex(ChatError, "HTTP 401"):
                Chat(server.url, "guess").complete(ASK)
            with self.assertRaisesRegex(ChatError, "HTTP 404"):
                Chat(server.url + "/other", "sesame").complete(ASK)
            self.assertEqual((server.turned_away, len(seen)), (1, 2))
        finally:
            server.stop()
        with self.assertRaisesRegex(ChatError, "cannot be reached"):
            chat.complete(ASK)
        self.assertNotIn("sesame", repr(chat))

    def test_an_answer_that_is_not_one(self):
        for body in (b"<html>", b"[]", b"{}", b'{"choices": []}',
                     json.dumps({"choices": [{"message": "Hi"}]}).encode()):
            with self.subTest(body), raw_server(200, body) as url:
                with self.assertRaisesRegex(ChatError, "did not answer"):
                    Chat(url).complete(ASK)


class TestInventedFacts(unittest.TestCase):
    SOURCE = ("The review moved to 14:30 on 13 August 2026. Q3 2026 sales "
              "were $1.25 million, up 4%.")

    def test_a_summary_may_say_less(self):
        for summary in ("", "It moved.", "It is on 13 August.",
                        "It is in August 2026, at 2:30pm.",
                        "Q3 sales were $1,250,000."):
            with self.subTest(summary):
                self.assertEqual(invented_facts(self.SOURCE, summary), [])
        self.assertTrue(compare_facts(self.SOURCE, "It moved."))

    def test_and_not_something_else(self):
        for summary, words in (("At 15:30.", "15:30"),
                               ("On 14 August.", "14 August"),
                               ("On 13 August 2027.", "13 August 2027"),
                               ("Q2 sales rose.", "Q2"),
                               ("Up 5%.", "5%"), ("Up 4.", "4"),
                               ("Sales doubled.", "doubled")):
            with self.subTest(summary):
                self.assertEqual(invented_facts(self.SOURCE, summary),
                                 [words])

    def test_a_year_that_was_not_given_is_invented(self):
        self.assertEqual(invented_facts("On 13 August.",
                                        "On 13 August 2026."),
                         ["13 August 2026"])


if __name__ == "__main__":
    unittest.main()
