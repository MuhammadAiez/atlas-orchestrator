"""One request to a model, over the API that most servers speak.

``Chat`` posts to ``/chat/completions`` on OpenAI's service or on any server
with the same API, such as Ollama, vLLM or llama.cpp. ``ChatServer`` is such a
server on loopback whose replies a program makes up. The runs and tests here
use it in place of a model, so that a reply can be wrong on purpose.

    from atlas.chat import Chat
    chat = Chat("http://localhost:11434/v1", model="llama3")
    chat.complete([{"role": "user", "content": "Hello"}])["content"]

This sends one request and returns one message. What to do with a reply that
is wrong is for the caller, and so is any retry.
"""

from __future__ import annotations

import json
import secrets
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterable, Mapping

from .errors import AtlasError

__all__ = ["Chat", "ChatError", "ChatServer", "is_loopback"]


class ChatError(AtlasError):
    """The model's server could not be reached, or did not answer as one."""


def is_loopback(host: str | None) -> bool:
    return host in ("127.0.0.1", "localhost", "::1")


class Chat:
    """POST /chat/completions, with the key sent to that address alone."""

    def __init__(self, base_url: str, api_key: str = "", model: str = "",
                 timeout: float = 60.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        # A loopback address must not be sent through a proxy.
        self.opener = urllib.request.build_opener(*(
            [urllib.request.ProxyHandler({})]
            if is_loopback(urllib.parse.urlsplit(self.base_url).hostname)
            else []))

    def __repr__(self) -> str:
        return f"Chat({self.base_url!r}, model={self.model!r})"

    def complete(self, messages: Iterable[Mapping[str, Any]],
                 tools: Iterable[Mapping[str, Any]] | None = None,
                 ) -> dict[str, Any]:
        """The model's next message: its ``content``, or ``tool_calls``."""
        body: dict[str, Any] = {"model": self.model, "temperature": 0,
                                "messages": list(messages)}
        if tools:
            body["tools"] = list(tools)
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(body).encode(), headers=headers)
        try:
            with self.opener.open(request, timeout=self.timeout) as reply:
                message = json.loads(reply.read())["choices"][0]["message"]
        except urllib.error.HTTPError as exc:
            exc.close()
            raise ChatError(f"the model's server answered HTTP "
                            f"{exc.code}") from None
        except OSError as exc:
            raise ChatError(f"the model's server cannot be reached: "
                            f"{exc}") from None
        except (ValueError, LookupError, TypeError):
            message = None
        if not isinstance(message, dict):
            raise ChatError("the model's server did not answer with a "
                            "message")
        return message


class _ChatHandler(BaseHTTPRequestHandler):
    disable_nagle_algorithm = True          # headers and body are two writes

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        owner: ChatServer = self.server.owner  # type: ignore[attr-defined]
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        given = self.headers.get("Authorization", "")
        if owner.key and not secrets.compare_digest(
                given.encode(), f"Bearer {owner.key}".encode()):
            owner.turned_away += 1
            self._send(401, {"error": {"message": "Incorrect API key"}})
        elif self.path != "/v1/chat/completions":
            self._send(404, {"error": {"message": "not found"}})
        else:
            message = owner.respond(json.loads(body))
            self._send(200, {"object": "chat.completion", "choices": [
                {"index": 0, "message": message, "finish_reason": "stop"}]})

    def _send(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args: Any) -> None:
        pass


class _HttpServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64


class ChatServer:
    """A stand-in for a model on loopback. It answers only its own key.

    ``respond`` is given the request's JSON and returns the message.
    """

    def __init__(self, respond: Callable[[dict[str, Any]], dict[str, Any]],
                 key: str = ""):
        self.respond = respond
        self.key = key
        self.turned_away = 0
        self.httpd = _HttpServer(("127.0.0.1", 0), _ChatHandler)
        self.httpd.owner = self  # type: ignore[attr-defined]
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
