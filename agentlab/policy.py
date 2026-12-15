"""Policy gate and budgets: the control layer every tool call passes through."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

# What each autonomy tier does with each risk level: "auto", "ask" or "block".
TIER_RULES: dict[int, dict[str, str]] = {
    0: {"read": "auto", "write": "block", "execute": "block", "external": "block"},
    1: {"read": "auto", "write": "ask",   "execute": "ask",   "external": "ask"},
    2: {"read": "auto", "write": "auto",  "execute": "ask",   "external": "ask"},
    3: {"read": "auto", "write": "auto",  "execute": "auto",  "external": "auto"},
}

# Approver: (agent_name, tool_name, args, risk) -> True to allow
Approver = Callable[[str, str, dict, str], bool]


def cli_approver(agent: str, tool: str, args: dict, risk: str) -> bool:
    preview = ", ".join(f"{k}={str(v)[:120]!r}" for k, v in args.items())
    answer = input(f"\n[approval] {agent} wants {tool}({preview}) [risk: {risk}]. Allow? [y/N] ")
    return answer.strip().lower() in {"y", "yes"}


def deny_all(agent: str, tool: str, args: dict, risk: str) -> bool:
    return False


def allow_all(agent: str, tool: str, args: dict, risk: str) -> bool:
    return True


@dataclass
class Decision:
    allowed: bool
    how: str  # "auto" | "approved" | "denied" | "blocked" | "not_allowlisted"
    reason: str = ""


class PolicyGate:
    def __init__(self, approver: Approver = cli_approver):
        self.approver = approver
        self._lock = threading.Lock()  # one approval prompt at a time

    def check(self, agent: str, tier: int, allowlist: list[str], tool: str, risk: str,
              args: dict) -> Decision:
        if tool not in allowlist:
            return Decision(False, "not_allowlisted", f"'{tool}' is not in {agent}'s tool allowlist")
        rule = TIER_RULES[tier][risk]
        if rule == "auto":
            return Decision(True, "auto")
        if rule == "block":
            return Decision(False, "blocked", f"tier {tier} agents may not use {risk} tools")
        with self._lock:
            ok = self.approver(agent, tool, args, risk)
        return Decision(ok, "approved" if ok else "denied",
                        "" if ok else "the human reviewer denied this action")


class BudgetExceeded(Exception):
    pass


@dataclass
class Budget:
    """Shared, thread-safe limits. One Budget can be shared by a whole team."""
    max_steps: int = 15
    max_tool_calls: int = 30
    max_calls_per_step: int | None = None   # None = no per-step cap
    max_cost_usd: float = 0.25
    max_seconds: float = 300
    steps: int = 0
    tool_calls: int = 0
    step_tool_calls: int = 0
    cost_usd: float = 0.0
    started: float = field(default_factory=time.monotonic)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def charge(self, *, steps: int = 0, tool_calls: int = 0, cost: float = 0.0) -> None:
        with self._lock:
            self.steps += steps
            self.tool_calls += tool_calls
            self.step_tool_calls += tool_calls
            self.cost_usd += cost

    def start_step(self) -> None:
        """Begin a turn. Resets the per-step tool-call count.

        In Code Mode a single step can make dozens of calls - a loop writing twenty files is
        twenty gated writes - so a total cap sized for one-call-per-step stops honest work.
        The per-step cap is what actually catches a runaway loop.
        """
        with self._lock:
            self.step_tool_calls = 0

    def reserve(self, *, steps: int = 0, tool_calls: int = 0, cost: float = 0.0) -> None:
        """Check and charge as one atomic act. Raises instead of charging if it would exceed.

        check() and charge() each took the lock separately, so between one worker's check and
        its charge every other worker in flight could also pass. Measured on a 20-call shared
        cap with a realistic gap: 21 calls with 2 workers, 23 with 4, 27 with 8 - one extra
        call per worker in flight. The same structure guards max_cost_usd, so on a paid model
        that is money spent past the limit.

        The cost: a reservation is taken before the work, so a call that then fails has still
        been charged for. That is the right direction for a budget - over-counting is a smaller
        error than over-spending - but it does mean the ledger reads slightly high after
        failures. refund() exists for callers that want to undo one.
        """
        with self._lock:
            self._raise_if_over(steps, tool_calls, cost)
            self.steps += steps
            self.tool_calls += tool_calls
            self.step_tool_calls += tool_calls
            self.cost_usd += cost

    def refund(self, *, steps: int = 0, tool_calls: int = 0, cost: float = 0.0) -> None:
        """Give back a reservation whose work never happened."""
        with self._lock:
            self.steps -= steps
            self.tool_calls -= tool_calls
            self.step_tool_calls -= tool_calls
            self.cost_usd -= cost

    def _raise_if_over(self, steps: int = 0, tool_calls: int = 0, cost: float = 0.0) -> None:
        """The limit rules. Call with the lock held; the increments are included, so this
        answers 'would this put us over?' rather than 'are we over already?'."""
        if self.steps + steps > self.max_steps:
            raise BudgetExceeded(f"step limit {self.max_steps} reached")
        if self.tool_calls + tool_calls > self.max_tool_calls:
            raise BudgetExceeded(f"tool-call limit {self.max_tool_calls} reached")
        if (self.max_calls_per_step is not None
                and self.step_tool_calls + tool_calls > self.max_calls_per_step):
            raise BudgetExceeded(f"per-step tool-call limit {self.max_calls_per_step} reached "
                                 f"(a runaway loop in generated code?)")
        if self.cost_usd + cost > self.max_cost_usd:
            raise BudgetExceeded(f"cost limit ${self.max_cost_usd:.2f} reached (${self.cost_usd:.4f})")
        if time.monotonic() - self.started >= self.max_seconds:
            raise BudgetExceeded(f"time limit {self.max_seconds:.0f}s reached")

    def check(self) -> None:
        with self._lock:
            if self.steps >= self.max_steps:
                raise BudgetExceeded(f"step limit {self.max_steps} reached")
            if self.tool_calls >= self.max_tool_calls:
                raise BudgetExceeded(f"tool-call limit {self.max_tool_calls} reached")
            if self.max_calls_per_step is not None and self.step_tool_calls >= self.max_calls_per_step:
                raise BudgetExceeded(f"per-step tool-call limit {self.max_calls_per_step} reached "
                                     f"(a runaway loop in generated code?)")
            if self.cost_usd >= self.max_cost_usd:
                raise BudgetExceeded(f"cost limit ${self.max_cost_usd:.2f} reached (${self.cost_usd:.4f})")
            if time.monotonic() - self.started >= self.max_seconds:
                raise BudgetExceeded(f"time limit {self.max_seconds:.0f}s reached")

    def summary(self) -> dict:
        return {"steps": self.steps, "tool_calls": self.tool_calls, "cost_usd": round(self.cost_usd, 6),
                "seconds": round(time.monotonic() - self.started, 2)}


class LinkedBudget(Budget):
    """A worker's own budget that also draws from the team's shared pool.

    Without this, one wandering worker can spend the whole team's allowance (we watched a
    reviewer use 26 of 27 tool calls). The worker stops at whichever limit it reaches first:
    its own, or the team's.
    """

    def __init__(self, parent: Budget, **limits: Any):
        super().__init__(**limits)
        self.parent = parent

    def charge(self, **kwargs: Any) -> None:
        super().charge(**kwargs)
        self.parent.charge(**kwargs)

    def reserve(self, **kwargs: Any) -> None:
        """Reserve from the worker's own budget, then from the team's.

        Two locks cannot be held as one, so the worker's share is taken first and handed back
        if the team pool refuses. Always child then parent, never the other way, or two workers
        could wait on each other.
        """
        try:
            super().reserve(**kwargs)
        except BudgetExceeded as e:
            raise BudgetExceeded(f"worker limit: {e}") from None   # whose limit it was matters
        try:
            self.parent.reserve(**kwargs)
        except BudgetExceeded as e:
            self.refund(**kwargs)
            raise BudgetExceeded(f"team limit: {e}") from None

    def check(self) -> None:
        try:
            super().check()
        except BudgetExceeded as e:
            raise BudgetExceeded(f"worker limit: {e}") from None
        self.parent.check()
