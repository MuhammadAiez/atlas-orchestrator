"""Hard resource limits and failure containment.

Budgets are enforced by the runtime, not requested in a prompt. A model that
decides to loop forever should hit a wall made of code.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .errors import BudgetExceeded, CircuitOpen


@dataclass
class Budget:
    """A spending limit for one run."""

    max_steps: int = 50
    max_tool_calls: int = 100
    max_seconds: float = 60.0
    steps: int = 0
    tool_calls: int = 0
    started_at: float = field(default_factory=time.monotonic)

    def reset(self) -> None:
        self.steps = 0
        self.tool_calls = 0
        self.started_at = time.monotonic()

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started_at

    @property
    def remaining_seconds(self) -> float:
        return max(0.0, self.max_seconds - self.elapsed)

    def check_time(self) -> None:
        if self.elapsed > self.max_seconds:
            raise BudgetExceeded(
                f"run exceeded {self.max_seconds:.1f}s (elapsed {self.elapsed:.1f}s)")

    def spend_step(self) -> None:
        self.check_time()
        self.steps += 1
        if self.steps > self.max_steps:
            raise BudgetExceeded(f"step budget exhausted ({self.max_steps})")

    def spend_tool_call(self) -> None:
        self.check_time()
        self.tool_calls += 1
        if self.tool_calls > self.max_tool_calls:
            raise BudgetExceeded(f"tool-call budget exhausted ({self.max_tool_calls})")

    def snapshot(self) -> dict[str, float | int]:
        return {
            "steps": self.steps,
            "tool_calls": self.tool_calls,
            "elapsed": round(self.elapsed, 3),
            "max_steps": self.max_steps,
            "max_tool_calls": self.max_tool_calls,
            "max_seconds": self.max_seconds,
        }


@dataclass
class CircuitBreaker:
    """Quarantine a component after repeated failures, then let it retry."""

    threshold: int = 3
    cooldown: float = 5.0
    failures: int = 0
    opened_at: float | None = None

    def record_success(self) -> None:
        self.failures = 0
        self.opened_at = None

    def record_failure(self) -> None:
        self.failures += 1
        if self.failures >= self.threshold and self.opened_at is None:
            self.opened_at = time.monotonic()

    def is_open(self) -> bool:
        if self.opened_at is None:
            return False
        if time.monotonic() - self.opened_at >= self.cooldown:
            # Half-open: allow one attempt through.
            self.opened_at = None
            self.failures = 0
            return False
        return True

    def trip(self) -> None:
        """Open the circuit deliberately, without waiting for the threshold.

        A supervisor that has decided an agent cannot be trusted should be
        able to say so once. Counting synthetic failures until the threshold
        happens to be crossed reports a number that never occurred.
        """
        self.failures = max(self.failures, self.threshold)
        if self.opened_at is None:
            self.opened_at = time.monotonic()

    def guard(self, component: str) -> None:
        if self.is_open():
            raise CircuitOpen(f"{component} is quarantined after {self.failures} failures")
