"""Policy gate and budgets: the control layer every tool call passes through."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable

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
    max_cost_usd: float = 0.25
    max_seconds: float = 300
    steps: int = 0
    tool_calls: int = 0
    cost_usd: float = 0.0
    started: float = field(default_factory=time.monotonic)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def charge(self, *, steps: int = 0, tool_calls: int = 0, cost: float = 0.0) -> None:
        with self._lock:
            self.steps += steps
            self.tool_calls += tool_calls
            self.cost_usd += cost

    def check(self) -> None:
        with self._lock:
            if self.steps >= self.max_steps:
                raise BudgetExceeded(f"step limit {self.max_steps} reached")
            if self.tool_calls >= self.max_tool_calls:
                raise BudgetExceeded(f"tool-call limit {self.max_tool_calls} reached")
            if self.cost_usd >= self.max_cost_usd:
                raise BudgetExceeded(f"cost limit ${self.max_cost_usd:.2f} reached (${self.cost_usd:.4f})")
            if time.monotonic() - self.started >= self.max_seconds:
                raise BudgetExceeded(f"time limit {self.max_seconds:.0f}s reached")

    def summary(self) -> dict:
        return {"steps": self.steps, "tool_calls": self.tool_calls, "cost_usd": round(self.cost_usd, 6),
                "seconds": round(time.monotonic() - self.started, 2)}
