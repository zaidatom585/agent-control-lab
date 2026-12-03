"""Fixed workflow patterns (no agent loop): cheaper and more predictable.

Orchestrator-workers lives in orchestrator.py. These four cover the rest of
Anthropic's "Building effective agents" patterns.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from .costguard import CostGuard
from .policy import Budget
from .pricing import cost_usd
from .providers import Provider
from .tracing import Tracer


class LLM:
    """One-shot model calls with cost tracking and tracing."""

    def __init__(self, provider: Provider, tracer: Tracer, budget: Budget, name: str = "workflow",
                 guard: CostGuard | None = None):
        self.provider, self.tracer, self.budget, self.name = provider, tracer, budget, name
        self.guard = guard

    def __call__(self, system: str, prompt: str, max_tokens: int = 2048) -> str:
        self.budget.check()
        messages = [{"role": "user", "content": prompt}]
        if self.guard:
            self.guard.before_call(self.name, self.provider.model, system, messages, [], max_tokens)
        t0 = time.monotonic()
        resp = self.provider.chat(system, messages, [], max_tokens=max_tokens)
        cost = cost_usd(resp.model or self.provider.model, resp.usage)
        self.budget.charge(steps=1, cost=cost)
        if self.guard:
            self.guard.after_call(self.name, resp.model or self.provider.model, resp.usage, cost)
        self.tracer.event("llm_call", self.name, model=resp.model or self.provider.model,
                          input_tokens=resp.usage.input_tokens, output_tokens=resp.usage.output_tokens,
                          cache_read_tokens=resp.usage.cache_read_tokens, cost_usd=cost,
                          latency_s=round(time.monotonic() - t0, 2), stop_reason=resp.stop_reason,
                          text=resp.text[:2000])
        return resp.text


def chain(llm: LLM, steps: list[str], text: str,
          gate: Callable[[int, str], bool] | None = None) -> str:
    """Prompt chaining: each step's system prompt transforms the previous output.
    `gate(step_index, output)` can stop the chain if a check fails."""
    for i, step in enumerate(steps):
        text = llm(step, text)
        if gate and not gate(i, text):
            raise ValueError(f"Gate failed after step {i}: {text[:200]}")
    return text


def route(llm: LLM, routes: dict[str, str], text: str) -> tuple[str, str]:
    """Routing: classify the input into one label, then run that route's system prompt."""
    labels = ", ".join(routes)
    label = llm(f"Classify the user's input. Reply with exactly one label from: {labels}. No other words.",
                text, max_tokens=20).strip().lower()
    label = label if label in routes else next(iter(routes))
    return label, llm(routes[label], text)


def parallel(llm: LLM, systems: list[str], text: str, max_workers: int = 4) -> list[str]:
    """Parallelization (sectioning or voting): run several prompts on the same input at once."""
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        return list(pool.map(lambda s: llm(s, text), systems))


def evaluate_optimize(llm: LLM, task: str, criteria: str, max_rounds: int = 3) -> tuple[str, list[str]]:
    """Evaluator-optimizer: draft, critique against criteria, revise until PASS or max_rounds."""
    draft = llm("You are a careful writer. Complete the task.", task)
    feedback_log: list[str] = []
    for _ in range(max_rounds):
        verdict = llm("You are a strict reviewer. If the draft fully meets the criteria reply exactly PASS. "
                      "Otherwise list the specific problems.",
                      f"Criteria:\n{criteria}\n\nDraft:\n{draft}")
        feedback_log.append(verdict)
        if verdict.strip().upper().startswith("PASS"):
            break
        draft = llm("Revise the draft to fix every problem listed. Return only the revised draft.",
                    f"Task:\n{task}\n\nDraft:\n{draft}\n\nProblems:\n{verdict}")
    return draft, feedback_log
