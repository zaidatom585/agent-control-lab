"""Race several models over the same eval file and print one comparison table.

Same tasks, same checks, same workspace rules - only the model changes. That is the whole
point: a number you can compare. Runs are sequential, because two local models at once will
not fit on a 6 GB card.

    python examples\\model_race.py --models ollama:qwen3:4b ollama:llama3.2:3b
    python examples\\model_race.py --models gemini:gemini-3.5-flash-lite ollama:llama3.2:3b --pause 5

Each entry is provider:model. Everything after the first colon is the model name, so
`ollama:qwen3:4b` works. Cloud models cost real money unless they are priced at 0 in
[prices]; the cost guard still applies, and --approve-spend is NOT set here on purpose.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentlab.evals import run_evals  # noqa: E402
from agentlab.lab import Lab, Overrides, load_dotenv  # noqa: E402
from agentlab.policy import allow_all  # noqa: E402
from agentlab.providers import ollama_loaded_models, ollama_unload_all  # noqa: E402
from agentlab.sysguard import memory_info  # noqa: E402


def free_the_gpu(need_gb: float, timeout: float = 60.0) -> None:
    """Unload resident models and wait for the driver to hand the memory back.

    Ollama's keep_alive holds a model in VRAM after the last call, which is what you want
    during a run and exactly what breaks the next one on a 6 GB card.
    """
    dropped = ollama_unload_all()
    if not dropped:
        return
    print(f"  unloaded {', '.join(dropped)}; waiting for VRAM", end="", flush=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(2)
        free = memory_info().vram_free_gb
        if free is None or free >= need_gb:
            print(f" - free {free:.1f} GB" if free is not None else " - ok")
            return
        if not ollama_loaded_models():
            print(f" - free {free:.1f} GB (nothing loaded)")
            return
        print(".", end="", flush=True)
    print(" - timed out; the next model may not fit")


def race(models: list[str], task_file: str, config: str, pause: float,
         only_agent: str | None, need_gb: float = 4.0):
    results = []
    for entry in models:
        if ":" not in entry:
            print(f"Skipping {entry!r}: expected provider:model, e.g. ollama:llama3.2:3b")
            continue
        provider, model = entry.split(":", 1)
        print(f"\n{'=' * 70}\n{provider} / {model}\n{'=' * 70}")
        if provider == "ollama":
            free_the_gpu(need_gb)

        def factory(ws, provider=provider, model=model):
            return Lab(config, workspace=ws, approver=allow_all,
                       spend_approver=lambda q: False,      # never silently spend during a race
                       overrides=Overrides(provider=provider, model=model), echo=True)

        t0 = time.monotonic()
        try:
            report = run_evals(task_file, factory, only_agent, pause_seconds=pause)
        except Exception as e:                               # a model that will not load is a result
            print(f"  failed to run: {type(e).__name__}: {e}")
            results.append({"model": entry, "error": f"{type(e).__name__}: {e}"})
            continue
        s = report["summary"]
        s.update(model=entry, wall_seconds=round(time.monotonic() - t0, 1),
                 steps=sum(r["steps"] for r in report["rows"]),
                 failed=[r["id"] for r in report["rows"] if not r["passed"]])
        results.append(s)
        if provider == "ollama":
            ollama_unload_all()
    return results


def print_table(results: list[dict]) -> None:
    print(f"\n{'=' * 78}\nRACE RESULT\n{'=' * 78}")
    print(f"{'model':<34}{'pass':>7}{'steps':>7}{'avg s':>8}{'total $':>10}{'wall s':>9}")
    for r in results:
        if "error" in r:
            print(f"{r['model']:<34}{'  -':>7}{'  -':>7}{'  -':>8}{'  -':>10}{'  -':>9}")
            continue
        print(f"{r['model']:<34}{r['pass_rate']:>6.0%}{r['steps']:>7}{r['avg_seconds']:>8}"
              f"{r['total_cost_usd']:>10.5f}{r['wall_seconds']:>9}")
    for r in results:
        if r.get("error"):
            print(f"  {r['model']}: {r['error']}")
        elif r.get("failed"):
            print(f"  {r['model']} failed: {', '.join(r['failed'])}")
    print("\nSteps is the honest capability number: a model that needs more turns to reach the "
          "same result\nis working harder for it. Pass rate alone hides that.")


def main() -> int:
    load_dotenv()
    p = argparse.ArgumentParser(description="Race models over one eval file")
    p.add_argument("--models", nargs="+", required=True, help="provider:model, e.g. ollama:llama3.2:3b")
    p.add_argument("--file", default="evals/coder_tasks.jsonl")
    p.add_argument("--config", default="agents.toml")
    p.add_argument("--agent", help="only tasks for this agent")
    p.add_argument("--pause", type=float, default=0.0, help="seconds between tasks (free tiers: use 5)")
    p.add_argument("--need-gb", type=float, default=4.0,
                   help="free VRAM to wait for before loading the next local model")
    p.add_argument("--out", help="write the results as JSON here")
    args = p.parse_args()

    results = race(args.models, args.file, args.config, args.pause, args.agent, args.need_gb)
    print_table(results)
    if args.out:
        Path(args.out).write_text(json.dumps(results, indent=2), encoding="utf-8")
        print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
