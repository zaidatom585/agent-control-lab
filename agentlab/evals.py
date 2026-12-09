"""Evaluation runner: same task file, any agent or provider, comparable numbers.

Task file (JSONL), one task per line:
  {"id": "fizzbuzz", "agent": "coder", "task": "...",
   "checks": [{"type": "file_exists", "path": "fizzbuzz.py"},
              {"type": "file_contains", "path": "out.txt", "value": "FizzBuzz"},
              {"type": "answer_contains", "value": "15"}]}
Use "team" instead of "agent" to evaluate a team.
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any

from .lab import Lab


def _check(lab: Lab, answer: str, check: dict[str, Any]) -> bool:
    kind = check["type"]
    if kind == "answer_contains":
        return check["value"].lower() in answer.lower()
    path = lab.workspace.resolve(check["path"])
    if kind == "file_exists":
        return path.is_file()
    if kind == "file_contains":
        return path.is_file() and check["value"] in path.read_text(encoding="utf-8", errors="replace")
    raise ValueError(f"Unknown check type: {kind}")


def run_evals(task_file: str | Path, lab_factory, only_agent: str | None = None,
              pause_seconds: float = 0.0, as_agent: str | None = None) -> dict[str, Any]:
    """lab_factory(workspace_path) -> Lab. Each task gets a fresh, empty workspace.

    pause_seconds waits between tasks: free API tiers limit requests per minute, and a
    batch of tasks back to back is exactly what trips those limits.

    as_agent runs every task on one agent instead of the one named in the file, so the same
    tasks can be put to a differently-prompted agent without editing the task file or
    disturbing a baseline already recorded against the original."""
    tasks = [json.loads(l) for l in Path(task_file).read_text(encoding="utf-8").splitlines() if l.strip()]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    rows = []
    for i, t in enumerate(tasks):
        if only_agent and t.get("agent") != only_agent:
            continue
        if as_agent:
            t = {**t, "agent": as_agent}
            t.pop("team", None)
        if i and pause_seconds:
            time.sleep(pause_seconds)
        ws = Path("eval_workspaces") / stamp / t["id"]
        if ws.exists():
            shutil.rmtree(ws)
        lab: Lab = lab_factory(ws)
        before = lab.guard.spent_today()
        t0 = time.monotonic()
        result = lab.run_team(t["team"], t["task"]) if "team" in t else lab.run_agent(t["agent"], t["task"])
        seconds = time.monotonic() - t0
        passed = result.status == "done" and all(_check(lab, result.text, c) for c in t.get("checks", []))
        steps = sum(1 for m in result.messages if m["role"] == "assistant")
        rows.append({"id": t["id"], "target": t.get("team") or t.get("agent"), "passed": passed,
                     "status": result.status, "cost_usd": round(lab.guard.spent_today() - before, 6),
                     "seconds": round(seconds, 1), "steps": steps,
                     "note": "" if result.status == "done" else result.text.strip().split("\n")[-1][:90]})
        if result.status == "stopped":
            # Ctrl-C. The agent catches it so the trace is still written, which means the eval
            # would otherwise carry on to the next task - eight tasks, eight interrupts.
            print(f"\nStopped by you after {len(rows)} of {len(tasks)} tasks.")
            break
    n = len(rows) or 1
    summary = {"tasks": len(rows), "pass_rate": round(sum(r["passed"] for r in rows) / n, 3),
               "total_cost_usd": round(sum(r["cost_usd"] for r in rows), 6),
               "avg_cost_per_task": round(sum(r["cost_usd"] for r in rows) / n, 6),
               "avg_seconds": round(sum(r["seconds"] for r in rows) / n, 1)}
    passed = [r for r in rows if r["passed"]]
    summary["cost_per_passed_task"] = (round(summary["total_cost_usd"] / len(passed), 6) if passed else None)
    return {"rows": rows, "summary": summary}


def print_report(report: dict[str, Any]) -> None:
    print(f"\n{'id':<24}{'target':<16}{'pass':<6}{'status':<16}{'cost $':>10}{'secs':>8}{'steps':>7}")
    for r in report["rows"]:
        print(f"{r['id']:<24}{r['target']:<16}{'yes' if r['passed'] else 'no':<6}{r['status']:<16}"
              f"{r['cost_usd']:>10.5f}{r['seconds']:>8}{r['steps']:>7}")
    for r in report["rows"]:
        if r.get("note"):
            print(f"  {r['id']}: {r['note']}")
    s = report["summary"]
    print(f"\npass rate {s['pass_rate']:.0%} | total ${s['total_cost_usd']:.5f} | "
          f"per task ${s['avg_cost_per_task']:.5f} | per passed task "
          f"{'$%.5f' % s['cost_per_passed_task'] if s['cost_per_passed_task'] is not None else 'n/a'} | "
          f"avg {s['avg_seconds']}s")
