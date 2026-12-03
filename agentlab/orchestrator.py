"""Orchestrator-workers: give a lead agent tools that run worker agents.

Workers share the team's budget, tracer and policy gate, so delegation can't
escape the limits or the approval rules.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from .agent import Agent
from .tools import Tool, wrap_untrusted

MAX_PARALLEL = 4

# Builds a fresh worker Agent by name (supplied by Lab so config stays in one place).
WorkerFactory = Callable[[str], Agent]


def delegation_tools(workers: list[str], make_worker: WorkerFactory, max_parallel: int = MAX_PARALLEL) -> list[Tool]:
    max_parallel = max(1, max_parallel)

    def run_one(worker: str, task: str) -> str:
        if worker not in workers:
            return f"Unknown worker '{worker}'. Available: {', '.join(workers)}"
        result = make_worker(worker).run(task)
        note = "" if result.status == "done" else f" (status: {result.status})"
        return wrap_untrusted(f"agent:{worker}{note}", result.text)

    def delegate(worker: str, task: str) -> str:
        return run_one(worker, task)

    def delegate_parallel(tasks: list) -> str:
        jobs = [(t.get("worker", ""), t.get("task", "")) for t in tasks][:max_parallel * 2 + 2]
        with ThreadPoolExecutor(max_workers=max_parallel) as pool:
            outputs = list(pool.map(lambda j: run_one(*j), jobs))
        return "\n\n".join(f"### Result {i + 1} ({w})\n{out}" for i, ((w, _), out) in enumerate(zip(jobs, outputs)))

    task_desc = ("A complete, self-contained brief: the goal, what to return, the format, "
                 "and any limits. Workers cannot see your conversation.")
    return [
        Tool("delegate", f"Give one task to a worker agent and get its answer. Workers: {', '.join(workers)}.",
             {"type": "object",
              "properties": {"worker": {"type": "string", "enum": workers},
                             "task": {"type": "string", "description": task_desc}},
              "required": ["worker", "task"]},
             risk="read", fn=delegate),
        Tool("delegate_parallel", f"Run several worker tasks at the same time (max {max_parallel} in parallel). "
             "Use for independent subtasks.",
             {"type": "object",
              "properties": {"tasks": {"type": "array", "items": {
                  "type": "object",
                  "properties": {"worker": {"type": "string", "enum": workers},
                                 "task": {"type": "string", "description": task_desc}},
                  "required": ["worker", "task"]}}},
              "required": ["tasks"]},
             risk="read", fn=delegate_parallel),
    ]
