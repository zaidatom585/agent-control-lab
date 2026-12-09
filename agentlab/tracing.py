"""Run traces: one JSONL file per run, one line per event."""

from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any


class Tracer:
    def __init__(self, runs_dir: str | Path = "runs", run_id: str | None = None, echo: bool = True):
        self.run_id = run_id or time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        # Absolute, so writing a trace never depends on the working directory. Code Mode runs
        # generated code with the workspace as cwd; a relative path here meant the first event
        # after a successful write_file raised FileNotFoundError and killed the agent's script.
        self.path = (Path(runs_dir) / f"{self.run_id}.jsonl").resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.echo = echo
        self._lock = threading.Lock()

    def event(self, kind: str, agent: str, **data: Any) -> None:
        record = {"ts": time.time(), "run_id": self.run_id, "kind": kind, "agent": agent, **data}
        with self._lock:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, default=str) + "\n")
        if self.echo:
            self._print(record)

    @staticmethod
    def _print(r: dict[str, Any]) -> None:
        k, a = r["kind"], r["agent"]
        if k == "llm_call":
            print(f"  [{a}] model {r['model']}: {r['input_tokens']} in / {r['output_tokens']} out, "
                  f"${r['cost_usd']:.5f}, {r['latency_s']}s")
        elif k == "tool_call":
            print(f"  [{a}] tool {r['tool']} ({r['risk']}) -> {r['decision']}")
        elif k == "run_end":
            print(f"  [{a}] finished: {r.get('status')} | {r.get('budget')}")


def summarize_runs(runs_dir: str | Path = "runs") -> dict[str, Any]:
    """Total cost and tokens across all traces, by model."""
    by_model: dict[str, dict[str, float]] = {}
    runs = 0
    for path in sorted(Path(runs_dir).glob("*.jsonl")):
        runs += 1
        for line in path.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if r["kind"] != "llm_call":
                continue
            m = by_model.setdefault(r["model"], {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0})
            m["calls"] += 1
            m["input_tokens"] += r["input_tokens"]
            m["output_tokens"] += r["output_tokens"]
            m["cost_usd"] += r["cost_usd"]
    total = sum(m["cost_usd"] for m in by_model.values())
    return {"runs": runs, "total_cost_usd": round(total, 4), "by_model": by_model}
