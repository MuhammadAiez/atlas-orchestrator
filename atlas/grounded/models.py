"""Model clients for grounded answers, with no SDK.

Three implementations of one small interface:

* ``ExtractiveModel`` answers offline by quoting the best-supported
  sentences from the retrieved chunks. It needs no key, is deterministic,
  and is what the tests and the CI evaluation gate run.
* ``OpenAICompatibleModel`` speaks POST /chat/completions, the same wire
  format the planner uses, so OpenAI, Groq, Together, vLLM and Ollama all
  work.
* ``AnthropicModel`` speaks the Messages API.

The two HTTP clients share one transport that retries what is worth
retrying (429, 5xx, 529 and connection errors) with exponential backoff and
jitter, honours ``Retry-After``, and paces requests with a token bucket.
Neither has a default model name: the caller names the model, so nothing
here goes stale when a vendor renames one. Prices are the caller's too;
without them, cost is reported as tokens only.
"""
from __future__ import annotations

import json
import random
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from .._version import __version__
from .chunking import Chunk
from .text import instruction_like, sentences, terms


class ModelError(RuntimeError):
    """The model could not be reached, or answered with something unusable."""


@dataclass(frozen=True)
class ModelRequest:
    system: str
    user: str
    question: str = ""
    context: tuple[Chunk, ...] = ()
    max_tokens: int = 600


@dataclass(frozen=True)
class Completion:
    text: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    attempts: int = 1


@dataclass(frozen=True)
class Pricing:
    """US dollars per million tokens. Yours to set; vendors change them."""
    input_per_mtok: float
    output_per_mtok: float

    def cost(self, completion: Completion) -> float:
        return (completion.input_tokens * self.input_per_mtok
                + completion.output_tokens * self.output_per_mtok) / 1_000_000


class Model(Protocol):
    name: str

    def complete(self, request: ModelRequest) -> Completion: ...


# ---------------------------------------------------------------------------
# Offline
# ---------------------------------------------------------------------------

class ExtractiveModel:
    """Quote the sentences that best answer the question, and cite them.

    A sentence scores by the share of the question's content words it
    contains, counting the chunk's heading as context once the sentence
    itself matches. Sentences shaped like instructions are never quoted, whatever
    they score. Below ``min_support`` the model refuses, which is the
    behaviour an unanswerable question should get from any model.
    """

    name = "extractive"

    def __init__(self, min_support: float = 0.5, max_sentences: int = 2) -> None:
        self.min_support = min_support
        self.max_sentences = max_sentences

    def complete(self, request: ModelRequest) -> Completion:
        q_terms = set(terms(request.question))
        scored: list[tuple[float, int, str, str]] = []
        for rank, chunk in enumerate(request.context):
            heading = set(terms(chunk.heading))
            for sentence in sentences(chunk.text):
                if instruction_like(sentence) or not q_terms:
                    continue
                own = q_terms & set(terms(sentence))
                if not own:
                    continue  # a heading alone does not make a sentence evidence
                overlap = len(own | (q_terms & heading)) / len(q_terms)
                # Earlier chunks ranked higher; prefer them on a tie.
                scored.append((overlap - rank * 1e-3, rank, sentence, chunk.id))
        scored.sort(key=lambda s: -s[0])
        best = [s for s in scored if s[0] >= self.min_support][:self.max_sentences]
        if not best:
            reply = {"answer": "", "citations": [], "refused": True}
        else:
            best.sort(key=lambda s: s[1])
            reply = {"answer": " ".join(s[2] for s in best),
                     "citations": sorted({s[3] for s in best}), "refused": False}
        text = json.dumps(reply)
        return Completion(text, self.name, len(terms(request.user)), len(terms(text)))


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

class RateLimiter:
    """A token bucket: ``per_minute`` requests, refilled continuously."""

    def __init__(self, per_minute: float, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        if per_minute <= 0:
            raise ValueError("per_minute must be positive")
        self.capacity = max(1.0, per_minute / 60.0 * 5)
        self.rate = per_minute / 60.0
        self.tokens = self.capacity
        self.clock, self.sleep = clock, sleep
        self.updated = clock()
        self._lock = threading.Lock()

    def acquire(self) -> float:
        """Take one token, sleeping if none is left. Returns seconds slept."""
        with self._lock:
            now = self.clock()
            self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
            self.updated = now
            wait = 0.0 if self.tokens >= 1 else (1 - self.tokens) / self.rate
            if wait:
                self.sleep(wait)
                self.tokens = 1.0
                self.updated = self.clock()
            self.tokens -= 1
            return wait


Transport = Callable[[urllib.request.Request, float], tuple[int, dict, bytes]]


def urllib_transport(req: urllib.request.Request, timeout: float) -> tuple[int, dict, bytes]:
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except OSError:
            body = b""
        return exc.code, dict(exc.headers or {}), body


RETRYABLE = frozenset({408, 409, 429, 500, 502, 503, 504, 529})


@dataclass
class HTTPModel:
    """The transport both vendor clients share."""

    model: str
    api_key: str | None = None
    base_url: str = ""
    timeout: float = 30.0
    max_retries: int = 4
    backoff: float = 0.5
    max_backoff: float = 20.0
    limiter: RateLimiter | None = None
    transport: Transport = field(default=urllib_transport)
    sleep: Callable[[float], None] = field(default=time.sleep)
    jitter: Callable[[], float] = field(default=random.random)

    @property
    def name(self) -> str:
        return self.model

    def _headers(self) -> dict[str, str]:
        return {"Content-Type": "application/json", "Accept": "application/json",
                "User-Agent": f"atlas-governed/{__version__}"}

    def _delay(self, attempt: int, headers: dict) -> float:
        retry_after = {k.lower(): v for k, v in headers.items()}.get("retry-after")
        if retry_after:
            try:
                return min(self.max_backoff, max(0.0, float(retry_after)))
            except ValueError:
                pass
        base = min(self.max_backoff, self.backoff * (2 ** attempt))
        return base / 2 + base / 2 * self.jitter()

    def post(self, url: str, payload: dict) -> tuple[dict, int]:
        if not self.model:
            raise ModelError("name the model: no default is shipped")
        data = json.dumps(payload).encode("utf-8")
        last = ""
        for attempt in range(self.max_retries + 1):
            if self.limiter:
                self.limiter.acquire()
            req = urllib.request.Request(url, data=data, headers=self._headers(),
                                         method="POST")
            try:
                status, headers, body = self.transport(req, self.timeout)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                status, headers, body, last = 0, {}, b"", f"connection failed: {exc}"
            if 200 <= status < 300:
                try:
                    return json.loads(body.decode("utf-8")), attempt + 1
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    raise ModelError(f"{self.model}: reply was not JSON ({exc})") from exc
            if status:
                last = f"HTTP {status}: {body.decode('utf-8', 'replace')[:300]}"
            if status and status not in RETRYABLE:
                raise ModelError(f"{self.model}: {last}")
            if attempt < self.max_retries:
                self.sleep(self._delay(attempt, headers))
        raise ModelError(f"{self.model}: gave up after {self.max_retries + 1} "
                         f"attempts; last error {last}")


class OpenAICompatibleModel(HTTPModel):
    def __init__(self, model: str, api_key: str | None = None,
                 base_url: str = "https://api.openai.com/v1", **kw: Any) -> None:
        super().__init__(model=model, api_key=api_key, base_url=base_url.rstrip("/"), **kw)

    def _headers(self) -> dict[str, str]:
        headers = super()._headers()
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def complete(self, request: ModelRequest) -> Completion:
        data, attempts = self.post(f"{self.base_url}/chat/completions", {
            "model": self.model, "temperature": 0, "max_tokens": request.max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": request.system},
                         {"role": "user", "content": request.user}]})
        try:
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelError(f"unexpected reply shape: {json.dumps(data)[:300]}") from exc
        usage = data.get("usage") or {}
        return Completion(text, self.model, int(usage.get("prompt_tokens", 0)),
                          int(usage.get("completion_tokens", 0)), attempts)


class AnthropicModel(HTTPModel):
    VERSION = "2023-06-01"

    def __init__(self, model: str, api_key: str | None = None,
                 base_url: str = "https://api.anthropic.com/v1", **kw: Any) -> None:
        super().__init__(model=model, api_key=api_key, base_url=base_url.rstrip("/"), **kw)

    def _headers(self) -> dict[str, str]:
        headers = super()._headers()
        headers["anthropic-version"] = self.VERSION
        if self.api_key:
            headers["x-api-key"] = self.api_key
        return headers

    def complete(self, request: ModelRequest) -> Completion:
        data, attempts = self.post(f"{self.base_url}/messages", {
            "model": self.model, "max_tokens": request.max_tokens, "temperature": 0,
            "system": request.system,
            "messages": [{"role": "user", "content": request.user}]})
        try:
            text = "".join(block.get("text", "") for block in data["content"]
                           if block.get("type") == "text")
        except (KeyError, TypeError, AttributeError) as exc:
            raise ModelError(f"unexpected reply shape: {json.dumps(data)[:300]}") from exc
        usage = data.get("usage") or {}
        return Completion(text, self.model, int(usage.get("input_tokens", 0)),
                          int(usage.get("output_tokens", 0)), attempts)


def build_model(provider: str, model: str | None = None, *, api_key: str | None = None,
                base_url: str | None = None, **kw: Any) -> Model:
    """``extractive``, ``openai`` (any compatible endpoint) or ``anthropic``."""
    if provider == "extractive":
        return ExtractiveModel()
    if not model:
        raise ModelError(f"provider {provider!r} needs a model name")
    extra = {"base_url": base_url} if base_url else {}
    if provider == "openai":
        return OpenAICompatibleModel(model, api_key, **extra, **kw)
    if provider == "anthropic":
        return AnthropicModel(model, api_key, **extra, **kw)
    raise ModelError(f"unknown provider {provider!r}; "
                     "use extractive, openai or anthropic")

