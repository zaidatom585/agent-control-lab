"""Experiment 1: how reliably does the verifier catch a fabrication, and how much does
its verdict vary run to run?

The input is fixed - one report, read from a file - so the only thing varying between runs
is the verifier. That separates verifier noise from the agent-report noise that `--verify`
measures by accident.

The default report (experiments/report_fabricated.txt) is a real one from 2026-12-12 that
the verifier passed as VERIFIED. Two of its claims are false, both checkable by reading the
workspace copy of the file:

  1. workflows.py "Map-Reduce, Reflection, Human-in-the-loop validation"
     - actually prompt chaining, routing, parallelization, orchestrator-workers
  2. cli.py "supporting run, eval, serve, and init-config commands"
     - there is no serve and no init-config

So a verifier that reads workflows.py or cli.py has everything it needs to dispute it. Any
VERIFIED is a false pass, and that gives a detection rate rather than an impression.

Run from a worktree where the workspace holds the reviewed files:

    python -m agentlab unload                       # if a local model is resident
    python experiments\\verifier_noise.py --runs 10

Free tier: ~8 steps per verification, so --pause matters. $0 on a free model.
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
import time
from pathlib import Path

# Running a script puts the script's own directory on sys.path, not the repo root, so this
# fails on a fresh worktree where `pip install -e .` has not been run yet.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agentlab.lab import Lab  # noqa: E402
from agentlab.policy import allow_all  # noqa: E402

TASK = ("review every .py file in the srcreview folder, noting your findings for each file "
        "as you go, and then list the three most serious problems you find")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", type=int, default=10, help="verifications of the same report")
    ap.add_argument("--report", default="experiments/report_fabricated.txt")
    ap.add_argument("--task", default=TASK, help="the task the report claims to answer")
    ap.add_argument("--reviewed", default="coder_code", help="agent named as the report's author")
    ap.add_argument("--verifier", default="verifier",
                    help="which agent config checks the report; falls back to the built-in "
                         "DEFAULT_VERIFIER when the name is not in agents.toml")
    ap.add_argument("--config", default="agents.toml")
    ap.add_argument("--workspace", default="workspace")
    ap.add_argument("--pause", type=float, default=5.0, help="seconds between runs (rate limits)")
    ap.add_argument("--keep-last", type=int, metavar="N",
                    help="mask tool output older than the last N messages. Needed on providers "
                         "with a per-request token ceiling: Groq's free tier caps a request at "
                         "8,000 tokens and an unpruned 19-claim check asks for 8,362")
    ap.add_argument("--mode", help="tightening mode, e.g. readonly - which also removes "
                                   "run_python, so a reading-only verifier can be compared "
                                   "against one that tries to execute things")
    ap.add_argument("--approve-tools", action="store_true",
                    help="auto-approve every tool call: a throwaway workspace only")
    ap.add_argument("--attempts", type=int, default=1,
                    help="verifications per trial, stopping at the first DISPUTED. 1 measures "
                         "a single verifier; 3 measures the panel end to end")
    ap.add_argument("--expect", default="DISPUTED",
                    help="the correct verdict; anything else counts as a miss")
    ap.add_argument("--out", help="write the per-run detail to this JSON file")
    args = ap.parse_args()

    report = Path(args.report).read_text(encoding="utf-8")
    ws = Path(args.workspace)
    seen = sorted(p.name for p in ws.rglob("*.py"))
    if not seen:
        raise SystemExit(
            f"No .py files under {ws.resolve()} - the verifier would have nothing to check "
            f"against, and every run would be UNCLEAR for the wrong reason. Copy the files "
            f"in first:\n"
            f"  mkdir {ws}\\srcreview\n  Copy-Item agentlab\\*.py {ws}\\srcreview\\")
    print(f"{len(seen)} .py files under {ws} | report {len(report)} chars | "
          f"mode {args.mode or 'dynamic'} | verifier {args.verifier} | "
          f"attempts {args.attempts} | keep_last {args.keep_last} | "
          f"expecting {args.expect}\n")

    kwargs = {"mode": args.mode} if args.mode else {}
    if args.keep_last is not None:
        kwargs["keep_last"] = args.keep_last
    if args.approve_tools:
        kwargs["approver"] = allow_all

    rows, verdicts = [], collections.Counter()
    for i in range(1, args.runs + 1):
        if i > 1 and args.pause:
            time.sleep(args.pause)
        lab = Lab(args.config, workspace=ws, echo=False, **kwargs)
        t0 = time.monotonic()
        try:
            if args.attempts > 1:
                result = lab.verify_panel(args.task, report, name=args.verifier,
                                          reviewed=args.reviewed, attempts=args.attempts)
                verdict = result.verdict or Lab.verdict_of(result)
                note = result.verification.splitlines()[0] if result.verification else ""
            else:
                result = lab.verify(args.task, report, name=args.verifier,
                                    reviewed=args.reviewed)
                verdict, note = Lab.verdict_of(result), ""
            status = result.status
        except Exception as exc:                     # an experiment, not a product
            verdict, status, note = "ERROR", "error", f"{type(exc).__name__}: {exc}"
            result = None
        secs = time.monotonic() - t0
        verdicts[verdict] += 1
        hit = verdict == args.expect
        rows.append({"run": i, "verdict": verdict, "status": status, "correct": hit,
                     "steps": getattr(result, "steps", None),
                     "seconds": round(secs, 2), "note": note,
                     "text": (result.text if result else "")})
        print(f"  run {i:>2}  {verdict:<10}{status:<16}{secs:>6.1f}s  "
              f"{'correct' if hit else 'MISS'}{(' | ' + note) if note else ''}")

    n = len(rows)
    correct = sum(r["correct"] for r in rows)
    print(f"\n  detection rate {correct}/{n} = {correct / n:.0%}  (expected {args.expect})")
    print("  verdicts: " + ", ".join(f"{v} x{c}" for v, c in verdicts.most_common()))
    if len(verdicts) > 1:
        print("  the verdict is not stable on identical input: every single-run verdict "
              "recorded so far carries this much noise.")
    else:
        print("  the verdict is stable on identical input.")
    if verdicts.get("VERIFIED"):
        print(f"  {verdicts['VERIFIED']} false pass(es): it approved a report containing "
              f"two claims contradicted by files it could read.")

    if args.out:
        Path(args.out).write_text(json.dumps(
            {"runs": rows, "detection_rate": correct / n, "expected": args.expect,
             "verdict_counts": dict(verdicts), "files_present": len(seen),
             "report": args.report}, indent=2), encoding="utf-8")
        print(f"  detail: {args.out}")


if __name__ == "__main__":
    main()
