"""Does requiring a decidable form change what an analyst agent reports, and how checkable it is?

Stage 11 measured checking: the same verifier scored 100% on crisply stated claims and 46% on
the same facts written impressionistically. That was about the checker's half. This is the
other half - what an agent writes when nothing tells it how, against what it writes under a
contract - and whether the difference can be scored by a program at all.

Two conditions, same seven questions, same data, same model:

  analyst_free     told only to answer the questions
  analyst_strict   told to write findings.json: id, claim, value, unit, sql

Scored against oracle.json, computed before either ran:

  decidable   a number for that question could be extracted at all
  correct     that number matches the oracle within its tolerance
  sourced     a query is given for it

The free condition is scored by pulling numbers out of prose, which is itself the point: if a
report cannot be scored without a human reading it, it cannot be checked at scale either. Every
reply is saved, so a parser improvement can be applied to finished runs - three parser bugs
during the claim benchmark cost nothing because of that.

    python experiments\\analysis_bench.py --agent analyst_free --runs 2
    python experiments\\analysis_bench.py --agent analyst_strict --runs 2

Writes to findings.json are approved automatically - the strict contract asks for seven a
run and the prompt would otherwise become the experiment. --ask restores it.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agentlab.lab import Lab  # noqa: E402
from agentlab.policy import cli_approver  # noqa: E402

PREAMBLE = ("Answer each of these questions about the trips dataset. Number your answers to "
            "match the questions.\n\n")


def build_task(oracle: list[dict]) -> str:
    return PREAMBLE + "\n".join(f"{i}. {q['question']}" for i, q in enumerate(oracle, 1))


def reword(oracle: list[dict], path: str) -> list[dict]:
    """Ask the same seven facts in different English, against the same answers.

    Only the question text moves. The SQL, values and tolerances stay exactly as the oracle
    computed them, so a drop in score is the wording and nothing else. Every id must be
    present: a wording set that silently covers six of seven would look like a result.
    """
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    wording = {str(r["id"]): r["question"] for r in rows}
    missing = [q["id"] for q in oracle if q["id"] not in wording]
    extra = [i for i in wording if i not in {q["id"] for q in oracle}]
    if missing or extra:
        raise SystemExit(f"{path} does not match the oracle - "
                         f"missing {missing or 'none'}, unexpected {extra or 'none'}")
    return [{**q, "question": wording[q["id"]]} for q in oracle]


NUM = re.compile(r"-?\d[\d,]*\.?\d*")


def numbers_in(text: str) -> list[float]:
    out = []
    for m in NUM.finditer(text):
        try:
            out.append(float(m.group().replace(",", "")))
        except ValueError:
            pass
    return out


def from_prose(text: str, n: int) -> dict[int, dict]:
    """Pull one answer per question out of an unstructured reply.

    Answers are sliced at their numbering and the first number in each slice is taken. This is
    generous - it credits any number in the right place - so a low score here is not the
    parser being strict.
    """
    # [ \t]* rather than \s*: \s spans newlines, so the slice began before the number and the
    # question's own index was read as its answer.
    heads = [(int(m.group(1)), m.start(), m.end())
             for m in re.finditer(r"(?m)^[ \t]*(?:\*\*)?(\d{1,2})[.):]", text)]
    found: dict[int, dict] = {}
    for idx, (num, pos, after) in enumerate(heads):
        if not 1 <= num <= n or num in found:
            continue
        stop = heads[idx + 1][1] if idx + 1 < len(heads) else len(text)
        chunk = text[pos:stop]
        nums = numbers_in(text[after:stop])
        if nums:
            found[num] = {"value": nums[0],
                          "sql": bool(re.search(r"\bselect\b", chunk, re.I))}
    return found


def from_findings(ws: Path, n: int) -> dict[int, dict]:
    """Read findings.json from the agent's workspace, keyed by question number."""
    f = ws / "findings.json"
    if not f.is_file():
        return {}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return {}
    rows = data if isinstance(data, list) else data.get("findings", [])
    out: dict[int, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = str(row.get("id", ""))
        m = re.search(r"(\d{1,2})", key)
        if not m:
            continue
        k = int(m.group(1))
        try:
            value = float(str(row.get("value", "")).replace(",", "").replace("%", ""))
        except ValueError:
            continue
        if 1 <= k <= n:
            out[k] = {"value": value, "sql": bool(str(row.get("sql", "")).strip())}
    return out


FINDINGS = "findings.json"


def bench_approver(agent: str, tool: str, args: dict, risk: str) -> bool:
    """Approve the one write the contract asks for; everything else still asks.

    The strict condition rewrites findings.json as each question settles, which is seven
    approvals a run and twenty-one a benchmark - enough that the prompt becomes the experiment.
    Blanket approval would answer that by removing the gate, which is the wrong trade in a
    harness whose subject is governance. This approves one tool writing one named file, and
    nothing else: a write anywhere else, or any other tool that would ask, still stops.
    """
    if tool == "write_file":
        path = str(args.get("path", "")).strip().replace("\\", "/")
        while path.startswith("./"):
            path = path[2:]
        if path == FINDINGS:
            return True
    return cli_approver(agent, tool, args, risk)


def read_trace(path: Path | None) -> dict:
    """Step and tool-call counts for one run, read back from its own trace.

    A run recorded only as "budget_exceeded" cannot be diagnosed later: the first one that
    failed here took 25 steps and left nothing behind but the status, and finding out that it
    had spent eighteen of them on a single ambiguous question meant reading the trace by hand.
    Repeat queries are counted too, since that is the behaviour the query cache is meant to
    discourage.
    """
    out = {"steps": None, "tool_calls": None, "repeat_queries": None,
           "trace": str(path) if path else None}
    if not path or not path.is_file():
        return out
    llm = tools = 0
    seen: set[str] = set()
    repeats = 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        kind = r.get("kind")
        if kind == "llm_call":
            llm += 1
        elif kind == "tool_call":
            tools += 1
            args = r.get("args")
            sql = args.get("sql") if isinstance(args, dict) else None
            if sql:
                norm = re.sub(r"\s+", " ", str(sql)).strip().lower()
                repeats += norm in seen
                seen.add(norm)
    out.update(steps=llm, tool_calls=tools, repeat_queries=repeats)
    return out


def newest_trace(runs_dir: Path, exclude: set[Path]) -> Path | None:
    """The trace this run just wrote: run_agent builds its own Tracer and does not hand it back."""
    if not runs_dir.is_dir():
        return None
    fresh = [p for p in runs_dir.glob("*.jsonl") if p not in exclude]
    return max(fresh, key=lambda p: p.stat().st_mtime) if fresh else None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--agent", default="analyst_free")
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--oracle", default="oracle.json")
    ap.add_argument("--questions",
                    help="JSON of {id, question} to ask instead of the oracle's wording")
    ap.add_argument("--config", default="agents.toml")
    ap.add_argument("--workspace", default="workspace")
    ap.add_argument("--pause", type=float, default=15.0)
    ap.add_argument("--runs-dir", default="runs")
    ap.add_argument("--ask", action="store_true",
                    help="prompt for every write, including findings.json")
    ap.add_argument("--out")
    args = ap.parse_args()

    oracle = json.loads(Path(args.oracle).read_text(encoding="utf-8"))
    asked = reword(oracle, args.questions) if args.questions else oracle
    n = len(oracle)
    task = build_task(asked)
    stem = args.agent + ("" if not args.questions else f"_{Path(args.questions).stem}")
    out_path = Path(args.out or f"analysis_{stem}.json")
    ws = Path(args.workspace)
    wording = Path(args.questions).name if args.questions else "oracle wording"
    print(f"{n} questions | agent {args.agent} | {wording} | {args.runs} run(s)\n")

    runs: list[dict] = []

    def save() -> None:
        out_path.write_text(json.dumps(
            {"agent": args.agent, "questions": args.questions or args.oracle,
             "wording": "oracle" if not args.questions else Path(args.questions).name,
             "oracle": oracle, "asked": [q["question"] for q in asked], "runs": runs},
            indent=2), encoding="utf-8")

    for i in range(1, args.runs + 1):
        if i > 1 and args.pause:
            try:
                time.sleep(args.pause)
            except KeyboardInterrupt:
                print("\n  interrupted"); break
        findings = ws / "findings.json"
        if findings.exists():
            findings.unlink()          # a stale file from the last run is not this run's work
        runs_dir = Path(args.runs_dir)
        before = set(runs_dir.glob("*.jsonl")) if runs_dir.is_dir() else set()
        lab = Lab(args.config, workspace=ws, echo=False,
                  approver=cli_approver if args.ask else bench_approver)
        t0 = time.monotonic()
        try:
            res = lab.run_agent(args.agent, task)
            text, status = res.text, res.status
        except KeyboardInterrupt:
            # Finished runs are already on disk; record this one as stopped and keep them.
            print("\n  interrupted during the run")
            runs.append({"run": i, "status": "interrupted",
                         "seconds": round(time.monotonic() - t0, 1), "source": "none",
                         "decidable": 0, "correct": 0, "sourced": 0,
                         "detail": {}, "text": "[interrupted]"})
            save(); break
        except Exception as e:
            text, status = f"{type(e).__name__}: {e}", "error"
        secs = time.monotonic() - t0
        trace = read_trace(newest_trace(runs_dir, before))

        # Read regardless of status: a run stopped by the step limit may still have written
        # everything it had settled, and that partial work is a result, not a blank.
        structured = from_findings(ws, n)
        answers = structured or from_prose(text, n)
        source = "findings.json" if structured else "prose"

        correct = sourced = 0
        detail = {}
        for k, q in enumerate(oracle, 1):
            got = answers.get(k)
            if not got:
                detail[q["id"]] = None
                continue
            ok = abs(got["value"] - q["value"]) <= max(q["tolerance"], 0)
            correct += ok
            sourced += got["sql"]
            detail[q["id"]] = {"value": got["value"], "expected": q["value"],
                               "correct": ok, "sourced": got["sql"]}
        runs.append({"run": i, "status": status, "seconds": round(secs, 1), "source": source,
                     "decidable": len(answers), "correct": correct, "sourced": sourced,
                     **trace, "detail": detail, "text": text})
        steps = "" if trace["steps"] is None else f"  {trace['steps']} steps"
        rep = f", {trace['repeat_queries']} repeat" if trace.get("repeat_queries") else ""
        print(f"  run {i:>2}  {status:<16}{secs:>6.1f}s  from {source:<14}"
              f"decidable {len(answers)}/{n}  correct {correct}/{n}  sourced {sourced}/{n}"
              f"{steps}{rep}")
        save()

    done = [r for r in runs if r["status"] == "done"]
    partial = [r for r in runs if r["status"] != "done" and r["decidable"]]
    if not done:
        for r in partial:
            print(f"\n  run {r['run']} did not finish but left {r['correct']}/{n} correct.")
        raise SystemExit("\nNo run finished.")
    k = len(done)
    print(f"\n  {k} run(s) finished, of {len(runs)}")
    print(f"  decidable  {sum(r['decidable'] for r in done)}/{n * k} "
          f"= {sum(r['decidable'] for r in done) / (n * k):.0%}   (a number could be read off)")
    print(f"  correct    {sum(r['correct'] for r in done)}/{n * k} "
          f"= {sum(r['correct'] for r in done) / (n * k):.0%}   (matches the oracle)")
    print(f"  sourced    {sum(r['sourced'] for r in done)}/{n * k} "
          f"= {sum(r['sourced'] for r in done) / (n * k):.0%}   (a query was given)")
    print("\n  per question (correct / runs)")
    for q in oracle:
        hits = sum(1 for r in done if (r["detail"].get(q["id"]) or {}).get("correct"))
        miss = [str((r["detail"].get(q["id"]) or {}).get("value")) for r in done
                if not (r["detail"].get(q["id"]) or {}).get("correct")]
        print(f"    {q['id']}  {hits}/{k}  expected {q['value']:<12}"
              + (f" got {', '.join(miss)}" if miss else ""))
    if partial:
        # Reported apart from the headline, which stays over finished runs so the numbers
        # remain comparable with earlier conditions. Work salvaged from a stopped run is a
        # separate fact: it says whether the contract survives the budget running out.
        got = sum(r["correct"] for r in partial)
        print(f"\n  {len(partial)} unfinished run(s) still left work behind: "
              f"{got}/{n * len(partial)} correct, which the headline above excludes.")
    print(f"\n  detail: {out_path}")


if __name__ == "__main__":
    main()
