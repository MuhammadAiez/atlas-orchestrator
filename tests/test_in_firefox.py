"""The pages in a real Firefox, which takes their rule more strictly than the
others: once it started none of the programs, and nobody had looked.

It needs Firefox and geckodriver, which the Linux machines of GitHub have.
"""

from __future__ import annotations

import functools
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DOCS = Path(__file__).resolve().parent.parent / "docs"
#: GitHub's Ubuntu keeps it in a folder that this variable names.
DRIVER = shutil.which("geckodriver") or shutil.which(
    "geckodriver", path=os.environ.get("GECKOWEBDRIVER", ""))
BROWSER = shutil.which("firefox")
PAGES = (("is-this-job-real", '[data-sample="message.txt"]', "STOP."),
         ("was-it-luck", "button[type=submit]", "NO. It earned less"),
         ("what-can-my-ai-do", '[data-sample="files"]', "One web page"))


class Files(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                      ".mjs": "text/javascript", ".js": "text/javascript",
                      ".wasm": "application/wasm"}

    def log_message(self, *args: Any) -> None:
        pass


class Outside(http.server.BaseHTTPRequestHandler):
    """Another computer, which should never hear from a page."""

    def do_GET(self) -> None:
        self.server.heard.append(self.path)     # type: ignore[attr-defined]
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        pass


@unittest.skipUnless(sys.platform == "linux" and DRIVER and BROWSER,
                     "Firefox and geckodriver are not here")
@unittest.skipUnless((DOCS / "python").is_dir(), "the source archive has no "
                                                 "Python for the browser")
class TestInFirefox(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.servers = []
        for handler in (functools.partial(Files, directory=str(DOCS)),
                        Outside):
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0),
                                                     handler)
            server.heard = []                   # type: ignore[attr-defined]
            threading.Thread(target=server.serve_forever,
                             daemon=True).start()
            cls.addClassCleanup(server.server_close)
            cls.addClassCleanup(server.shutdown)
            cls.servers.append(server)
        home = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(home.cleanup)
        cls.driver = subprocess.Popen(
            [DRIVER, "--port", "0", "--binary", BROWSER],
            env={**{k: v for k, v in os.environ.items()
                    if "proxy" not in k.lower()}, "HOME": home.name},
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        assert cls.driver.stdout
        cls.addClassCleanup(cls.driver.stdout.close)
        cls.addClassCleanup(cls.driver.wait, 30)
        cls.addClassCleanup(cls.driver.terminate)
        cls.open = urllib.request.build_opener(
            urllib.request.ProxyHandler({})).open
        for line in cls.driver.stdout:          # it chooses a port that is free
            if found := re.search(r"Listening on \S+:(\d+)", line):
                cls.at = f"http://127.0.0.1:{found[1]}"
                break
        else:
            raise AssertionError("geckodriver did not start")
        threading.Thread(target=cls.driver.stdout.read, daemon=True).start()
        made = cls.call("POST", "/session", {"capabilities": {"alwaysMatch": {
            "moz:firefoxOptions": {"args": ["-headless"]}}}})
        cls.session = f"/session/{made['sessionId']}"
        cls.addClassCleanup(cls.call, "DELETE", cls.session)

    @classmethod
    def call(cls, method: str, path: str, body: Any = None) -> Any:
        asked = urllib.request.Request(
            cls.at + path, None if body is None else json.dumps(
                body).encode(), {"Content-Type": "application/json"},
            method=method)
        try:
            with cls.open(asked, timeout=120) as answer:
                return json.load(answer)["value"]
        except urllib.error.HTTPError as error:
            with error:
                raise AssertionError(error.read().decode()[:500]) from None

    def script(self, text: str, *given: Any, wait: bool = False) -> Any:
        return self.call("POST", f"{self.session}/execute/"
                         f"{'async' if wait else 'sync'}",
                         {"script": text, "args": list(given)})

    def go(self, page: str) -> None:
        port = self.servers[0].server_address[1]
        self.call("POST", f"{self.session}/url",
                  {"url": f"http://127.0.0.1:{port}/{page}.html"})

    def test_every_page_answers(self):
        for page, button, words in PAGES:
            with self.subTest(page):
                self.go(page)
                self.script("document.querySelector(arguments[0]).click()",
                            button)
                end = time.monotonic() + 100
                while time.monotonic() < end:
                    found = self.script(
                        "return [document.querySelector('#answer h2')"
                        "?.textContent ?? '', document.querySelector("
                        "'#state').textContent]")
                    if found[0] or "could not start" in found[1]:
                        break
                    time.sleep(.2)
                self.assertTrue(found[0].startswith(words), found)
                link = self.script("return document.querySelector("
                                   "'.tell a').href")
                self.assertIn("template=was-this-right.yml", link)

    def test_nothing_gets_out(self):
        port = self.servers[1].server_address[1]
        self.go(PAGES[0][0])
        for kind in ("page", "worker"):
            said = self.script("""
const done = arguments[2], text = `fetch('http://127.0.0.1:${arguments[0]}/x',
  { mode: 'no-cors' }).then(() => postMessage('out'), () => postMessage('no'))`;
if (arguments[1] === 'page') {
  fetch(`http://127.0.0.1:${arguments[0]}/x`, { mode: 'no-cors' }).then(
    () => done('out'), () => done('no'));
} else {
  const hand = new Worker(URL.createObjectURL(new Blob([text])));
  hand.onmessage = (event) => done(event.data);
  hand.onerror = () => done('not started');
}""", port, kind, wait=True)
            with self.subTest(kind):
                self.assertEqual(said, "no")
        self.assertEqual(self.servers[1].heard, [])


if __name__ == "__main__":
    unittest.main()
