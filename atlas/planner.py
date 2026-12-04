"""Planners: turn a request into an ordered list of steps.

Atlas does not care how the plan was made. A static list, a Python function, or
an LLM over any OpenAI-compatible endpoint all satisfy the same protocol - which
is what keeps the orchestration independent of the model vendor.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable

from .errors import PlanError
from .model import Step

#: Sent as User-Agent by :class:`LLMPlanner`. Generic on purpose.
from ._version import __version__ as _version

USER_AGENT = (f"atlas-governed/{_version} "
              "(+https://github.com/MuhammadAiez/atlas-orchestrator)")


@runtime_checkable
class Planner(Protocol):
    def plan(self, request: str, context: Mapping[str, Any]) -> list[Step]:
        ...


class StaticPlanner:
    """A fixed plan. Ideal for pipelines whose shape is known."""

    def __init__(self, steps: Sequence[Step]):
        self.steps = list(steps)

    def plan(self, request: str, context: Mapping[str, Any]) -> list[Step]:
        return list(self.steps)


class CallablePlanner:
    """Wrap any function returning steps (or dicts) as a planner."""

    def __init__(self, fn: Callable[[str, Mapping[str, Any]], Any]):
        self.fn = fn

    def plan(self, request: str, context: Mapping[str, Any]) -> list[Step]:
        return coerce_steps(self.fn(request, context))


class LLMPlanner:
    """Ask an OpenAI-compatible chat endpoint for a JSON plan.

    Works with OpenAI, Together, Groq, Ollama, vLLM, or anything else that
    implements POST /chat/completions. No SDK required.
    """

    SYSTEM = (
        "You are a planner for an agent orchestrator. Reply with ONLY a JSON "
        "array of steps. Each step is an object with keys: capability (string), "
        "action (string), args (object), label (string, optional).\n"
        "Rules:\n"
        "1. Use only the capabilities and actions listed by the user. Inventing "
        "either one makes the plan invalid.\n"
        "2. Use exactly the argument names given in each action's signature. Do "
        "not rename or invent arguments.\n"
        "3. To use an earlier step's output, give that step a label and refer to "
        "it as ${label} for the whole value, or ${label.key} for one field. "
        "Those are the only reference forms; {{label}} and $label do not work."
    )

    def __init__(
        self,
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-4o-mini",
        api_key: str | None = None,
        capabilities: Mapping[str, Sequence[str]] | None = None,
        tool_specs: Sequence[Mapping[str, Any]] | None = None,
        timeout: float = 30.0,
        max_tokens: int = 800,
        user_agent: str = USER_AGENT,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.capabilities = dict(capabilities or {})
        self.tool_specs = list(tool_specs or ())
        self.timeout = timeout
        self.max_tokens = max_tokens
        self.user_agent = user_agent

    def plan(self, request: str, context: Mapping[str, Any]) -> list[Step]:
        catalog = "\n".join(
            f"- {cap}: {', '.join(actions)}" for cap, actions in self.capabilities.items()
        ) or "- (none registered)"
        sections = [f"Available capabilities and the actions they may call:\n{catalog}"]
        if self.tool_specs:
            sections.append(
                "Action signatures. Use these argument names exactly. Where "
                "an action shows\n'-> {a, b}' its output is an object with "
                "those fields, so refer to one as\n${label.a}, not ${label}:\n"
                + self._render_signatures())
        if context:
            sections.append("Values already available as ${name}: "
                            + ", ".join(sorted(str(k) for k in context)))
        sections.append(f"Request: {request}\n\nReturn the JSON array.")
        user = "\n\n".join(sections)
        raw = self._complete(user)
        steps = coerce_steps(parse_plan_text(raw))
        self._reject_uncatalogued(steps)
        return steps

    def _render_signatures(self) -> str:
        lines = []
        for spec in self.tool_specs:
            signature = (spec.get("full_signature") or spec.get("signature")
                         or spec.get("name", "?"))
            description = (spec.get("description") or "").strip()
            risk = spec.get("risk")
            notes = []
            if risk and risk != "low":
                notes.append(f"risk: {risk}")
            if spec.get("needs_approval"):
                notes.append("needs human approval")
            suffix = f" [{'; '.join(notes)}]" if notes else ""
            lines.append(
                f"- {signature}{suffix}" + (f" - {description}" if description else ""))
        return "\n".join(lines)

    def _reject_uncatalogued(self, steps: Sequence[Step]) -> None:
        """Refuse a plan that invents capabilities or actions.

        The model is told which capabilities and actions exist and is perfectly
        capable of returning others. That reply is untrusted input, so it is
        checked here, before anything runs, and the offending step is named.

        Without this an invented action surfaced much later as an unroutable
        dispatch - and because it never reached a worker, no policy check ever
        saw it. Refusing early, by name, is the honest failure.

        Skipped when no catalogue was supplied: there is then nothing to check
        against, and inventing a restriction would be worse than none.
        """
        if not self.capabilities:
            return
        problems: list[str] = []
        for index, step in enumerate(steps):
            actions = self.capabilities.get(step.capability)
            if actions is None:
                problems.append(
                    f"step {index} uses unknown capability {step.capability!r}")
            elif step.action not in actions:
                problems.append(
                    f"step {index} uses action {step.action!r}, which "
                    f"{step.capability!r} does not provide")
        if problems:
            raise PlanError(
                "planner proposed steps outside the catalogue: "
                + "; ".join(problems))

    def _complete(self, user: str) -> str:
        body = json.dumps({
            "model": self.model,
            "temperature": 0,
            "max_tokens": self.max_tokens,
            "messages": [
                {"role": "system", "content": self.SYSTEM},
                {"role": "user", "content": user},
            ],
        }).encode("utf-8")
        # Identify the client. Without this urllib sends "Python-urllib/3.x",
        # which Cloudflare-fronted endpoints reject outright: Groq answered
        # 403 "error code: 1010" - a browser-signature block, not an auth
        # failure - so the planner could not reach an endpoint this project
        # claims to support. Deliberately generic: no user or project detail
        # belongs in a header sent to a third party.
        headers = {
            "Content-Type": "application/json",
            "User-Agent": self.user_agent,
            "Accept": "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions", data=body, headers=headers,
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            # HTTPError subclasses URLError, so without this clause a 401 or a
            # 429 was reported as bare "HTTP Error 401: Unauthorized". The
            # vendor's actual complaint - wrong key, unknown model, rate limit,
            # unsupported parameter - is in the body, and it is the difference
            # between a one-minute fix and an hour of guessing.
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace").strip()
            except (OSError, ValueError):  # pragma: no cover - body consumed
                pass
            suffix = f" - {detail[:500]}" if detail else ""
            raise PlanError(
                f"planner request failed: HTTP {exc.code} {exc.reason}{suffix}"
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise PlanError(f"planner request failed: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise PlanError(f"planner returned invalid JSON: {exc}") from exc
        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            preview = json.dumps(data, default=str)[:300]
            raise PlanError(
                f"unexpected planner response shape ({exc}); got {preview}"
            ) from exc


def parse_plan_text(text: str) -> Any:
    """Pull a JSON array out of a model reply, fenced or not."""
    fenced = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    candidate = fenced.group(1) if fenced else text
    candidate = candidate.strip()
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        pass
    start, end = candidate.find("["), candidate.rfind("]")
    if start != -1 and end > start:
        try:
            return json.loads(candidate[start:end + 1])
        except json.JSONDecodeError as exc:
            raise PlanError(f"could not parse plan JSON: {exc}") from exc
    raise PlanError("planner reply contained no JSON array")


def coerce_steps(raw: Any) -> list[Step]:
    if raw is None:
        return []
    if isinstance(raw, Step):
        return [raw]
    if not isinstance(raw, (list, tuple)):
        raise PlanError(f"planner must return a list, got {type(raw).__name__}")

    steps: list[Step] = []
    for index, item in enumerate(raw):
        if isinstance(item, Step):
            steps.append(item)
            continue
        if not isinstance(item, Mapping):
            raise PlanError(f"step {index} is not an object: {item!r}")
        capability = item.get("capability") or item.get("agent") or ""
        action = item.get("action") or item.get("tool") or ""
        if not capability or not action:
            raise PlanError(f"step {index} needs capability and action: {item!r}")
        args = item.get("args") or {}
        if not isinstance(args, Mapping):
            raise PlanError(f"step {index} args must be an object")
        steps.append(Step(capability=str(capability), action=str(action),
                          args=dict(args), label=str(item.get("label") or "")))
    return steps
