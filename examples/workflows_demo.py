"""Stage 4: the four fixed workflow patterns, side by side with an agent.

Run:  python examples/workflows_demo.py
      python examples/workflows_demo.py --dry-run        (free mock model)

A workflow is plain code calling the model at fixed points. An agent decides its own
steps. Workflows are cheaper and more predictable; agents handle the unpredictable.
This script runs the same small job four ways and prints what each one cost.

Read workflows.py alongside this: each pattern is ~10 lines.
"""

from __future__ import annotations

import argparse
import sys
import time

from agentlab.lab import Lab, Overrides, load_dotenv
from agentlab.policy import allow_all
from agentlab.workflows import chain, evaluate_optimize, parallel, route

TOPIC = "Explain what a data lake is to someone who only knows spreadsheets."

SUPPORT_MESSAGES = [
    "I was charged twice for last month's subscription.",
    "The app crashes every time I open the settings page.",
    "Do you offer a student discount?",
]


def banner(title: str) -> None:
    print(f"\n{'=' * 70}\n{title}\n{'=' * 70}")


def main() -> int:
    load_dotenv()
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true", help="use the free mock provider")
    p.add_argument("--config", default="agents.toml")
    args = p.parse_args()

    overrides = Overrides("mock", "mock") if args.dry_run else Overrides()
    lab = Lab(args.config, overrides=overrides, approver=allow_all, echo=False)
    rows = []

    def run_pattern(label: str, fn):
        """Each pattern gets its own LLM helper, so its budget counts only its own calls."""
        llm, tracer = lab.workflow_llm(name=label)
        t0 = time.monotonic()
        try:
            output = fn(llm)
        except Exception as e:
            output = f"[failed: {type(e).__name__}: {e}]"
        rows.append({"pattern": label, "calls": llm.budget.steps,
                     "cost": llm.budget.cost_usd, "seconds": round(time.monotonic() - t0, 1)})
        print(f"\n--- {label}: {llm.budget.steps} model calls, {rows[-1]['seconds']}s ---")
        print(output if isinstance(output, str) else output)
        return output

    # ---------------------------------------------------------------- 1. ROUTING
    # Classify the input once, then send it to a prompt written for that category.
    # Cheaper and more reliable than one prompt that must handle everything.
    banner("1. ROUTING - classify, then use the right specialist prompt")
    routes = {
        "billing": "You are a billing specialist. Answer in 2 sentences and say what you will check.",
        "technical": "You are a support engineer. Ask for the 2 most useful diagnostic details.",
        "sales": "You are a sales rep. Answer in 2 sentences and mention how to apply.",
    }

    def do_routing(llm):
        out = []
        for msg in SUPPORT_MESSAGES:
            label, reply = route(llm, routes, msg)
            out.append(f"[{label}] {msg}\n  -> {reply.strip()[:200]}")
        return "\n".join(out)

    run_pattern("routing", do_routing)

    # ---------------------------------------------------------------- 2. CHAINING
    # Fixed steps, each feeding the next, with a gate that stops bad work early.
    banner("2. PROMPT CHAINING - outline, then draft, with a quality gate between")

    def do_chain(llm):
        def gate(step: int, text: str) -> bool:
            ok = len(text.strip()) > 40
            print(f"    gate after step {step}: {'pass' if ok else 'FAIL'} ({len(text)} chars)")
            return ok

        return chain(llm, [
            "Write a 4-bullet outline for the topic. Bullets only, no prose.",
            "Expand this outline into a short explanation of about 120 words. Plain English.",
        ], TOPIC, gate=gate)

    run_pattern("chaining", do_chain)

    # ---------------------------------------------------------------- 3. PARALLEL
    # Independent prompts on the same input, run at the same time.
    banner("3. PARALLELIZATION - three angles at once, then combined")

    def do_parallel(llm):
        angles = [
            "In one sentence, say what problem this topic solves.",
            "In one sentence, give a concrete everyday analogy for this topic.",
            "In one sentence, name the most common mistake beginners make with it.",
        ]
        parts = parallel(llm, angles, TOPIC)
        return "\n".join(f"  {i + 1}. {t.strip()}" for i, t in enumerate(parts))

    run_pattern("parallel", do_parallel)

    # ---------------------------------------------------------------- 4. EVALUATOR-OPTIMIZER
    # Draft, critique against criteria, revise. Loops until PASS or the round limit.
    banner("4. EVALUATOR-OPTIMIZER - draft, critique, revise until it passes")

    def do_evaluate(llm):
        criteria = ("Under 100 words. No jargon beyond 'data lake'. "
                    "Includes one concrete example. Mentions one trade-off.")
        draft, feedback = evaluate_optimize(llm, TOPIC, criteria, max_rounds=3)
        for i, f in enumerate(feedback, 1):
            print(f"    review {i}: {f.strip()[:120]}")
        return draft

    run_pattern("evaluator-optimizer", do_evaluate)

    # ---------------------------------------------------------------- 5. AGENT
    # Same job, but the model decides its own steps and uses tools.
    banner("5. AGENT - same job, but it chooses its own steps and writes a file")
    t0 = time.monotonic()
    result = lab.run_agent("writer", f"{TOPIC} Save the final version to drafts/datalake.md.")
    rows.append({"pattern": "agent (writer)", "calls": sum(1 for m in result.messages if m["role"] == "assistant"),
                 "cost": 0.0, "seconds": round(time.monotonic() - t0, 1)})
    print(f"\n--- agent: {rows[-1]['calls']} model calls, {rows[-1]['seconds']}s, status {result.status} ---")
    print(result.text[:400])

    # ---------------------------------------------------------------- comparison
    banner("COMPARISON")
    print(f"{'pattern':<22}{'model calls':>12}{'seconds':>10}{'cost $':>10}")
    for r in rows:
        print(f"{r['pattern']:<22}{r['calls']:>12}{r['seconds']:>10}{r['cost']:>10.5f}")
    print("\nFixed workflows use a known number of calls every time.")
    print("The agent's count changes with the task, and it can use tools.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
