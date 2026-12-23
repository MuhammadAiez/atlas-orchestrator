"""Atlas - a governed, dependency-free agent orchestrator.

    from atlas import Atlas, Step, Budget

    atlas = Atlas(workspace=".", approver=lambda a, r, args: True)
    atlas.tool("word_count", lambda text: len(text.split()))
    atlas.worker("analyst", capability="analysis")
    atlas.plan([Step("analysis", "word_count", {"text": "hi there"}, label="n")])
    result = atlas.run("count words")

Hierarchy: an orchestrator (L0) routes to supervisors (L1) which route to
workers (L2). Every tool call passes a governor that applies policy, resolves
approvals, and writes an audit row before anything executes.
"""

from . import catalog, systems
from .agents import BaseAgent, Supervisor, Worker
from .audit import AuditSink
from .budget import Budget, CircuitBreaker
from .bus import EventBus
from .errors import (
    ApprovalRejected,
    AtlasError,
    BudgetExceeded,
    CircuitOpen,
    PlanError,
    PolicyDenied,
    Refusal,
    Timeout,
    InvalidArguments,
    NameCollision,
    ToolFailed,
    UnknownRecipient,
    UnknownSystem,
    UnknownTool,
    VerificationFailed,
)
from .governor import Approver, Governor
from .memory import Episode, MemoryStore
from .model import (
    AgentMessage,
    AuditEvent,
    Decision,
    Risk,
    RunResult,
    Step,
    StepResult,
    new_id,
)
from .orchestrator import Orchestrator
from .planner import (
    CallablePlanner,
    LLMPlanner,
    Planner,
    StaticPlanner,
    coerce_steps,
    parse_plan_text,
)
from .policy import Policy
from .runtime import Atlas
from .tools import Tool, ToolRegistry
from .verify import ScopedRule, Verifier, has_keys, min_length, not_empty

from ._version import __version__  # noqa: E402

__all__ = [
    "ApprovalRejected",
    "catalog",
    "systems",
    "AgentMessage",
    "Approver",
    "Atlas",
    "AtlasError",
    "AuditEvent",
    "AuditSink",
    "BaseAgent",
    "Budget",
    "BudgetExceeded",
    "CallablePlanner",
    "CircuitBreaker",
    "CircuitOpen",
    "Decision",
    "Episode",
    "EventBus",
    "Governor",
    "LLMPlanner",
    "MemoryStore",
    "Orchestrator",
    "PlanError",
    "Planner",
    "Policy",
    "PolicyDenied",
    "Refusal",
    "Risk",
    "RunResult",
    "StaticPlanner",
    "Step",
    "StepResult",
    "Supervisor",
    "Timeout",
    "Tool",
    "InvalidArguments",
    "NameCollision",
    "ToolFailed",
    "ToolRegistry",
    "UnknownRecipient",
    "UnknownSystem",
    "UnknownTool",
    "VerificationFailed",
    "ScopedRule",
    "Verifier",
    "Worker",
    "__version__",
    "coerce_steps",
    "has_keys",
    "min_length",
    "new_id",
    "not_empty",
    "parse_plan_text",
]
