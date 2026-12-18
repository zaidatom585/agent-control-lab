"""Recover what an analyst actually wrote, from the trace rather than the workspace.

findings.json is rewritten every run and only the last one survives on disk, but each run's
trace holds every write_file call it made. This pulls the final contents out of the last N
traces, so a wrong answer can be read next to the query that produced it.

    python show_findings.py                 # last 3 runs, every finding
    python show_findings.py --ids q4 q6     # just the ones that missed
    python show_findings.py --runs 5 --sql  # more runs, full query text
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def writes_in(trace: Path) -> list[str]:
    """Every write_file payload in one trace, oldest first."""
    out = []
    for line in trace.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("kind") != "tool_call" or row.get("tool") != "write_file":
            continue
        args = row.get("args")
        if isinstance(args, dict) and args.get("content"):
            out.append(str(args["content"]))
    return out


def rows_of(payload: str) -> list[dict]:
    try:
        data = json.loads(payload)
    except ValueError:
        return []
    rows = data if isinstance(data, list) else data.get("findings", [])
    return [r for r in rows if isinstance(r, dict)]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs-dir", default="runs")
    ap.add_argument("--runs", type=int, default=3, help="how many recent traces to read")
    ap.add_argument("--ids", nargs="*", help="only these question ids")
    ap.add_argument("--sql", action="store_true", help="print the full query, not the first line")
    args = ap.parse_args()

    traces = sorted(Path(args.runs_dir).glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
    traces = traces[-args.runs:]
    if not traces:
        raise SystemExit(f"no traces in {args.runs_dir}")

    for trace in traces:
        payloads = writes_in(trace)
        print(f"\n=== {trace.name}  ({len(payloads)} write(s))")
        if not payloads:
            print("  no findings written - the run produced nothing to read")
            continue
        rows = rows_of(payloads[-1])          # the last write is the complete file
        if not rows:
            print(f"  the final write did not parse as JSON:\n    {payloads[-1][:200]}")
            continue
        for row in rows:
            rid = str(row.get("id", "?"))
            if args.ids and rid not in args.ids:
                continue
            sql = " ".join(str(row.get("sql", "")).split())
            print(f"  {rid}  {row.get('value')}  {row.get('unit', '')}".rstrip())
            if row.get("claim"):
                print(f"      claim: {row['claim']}")
            print(f"      sql:   {sql if args.sql else sql[:150] + ('...' if len(sql) > 150 else '')}")

    print(f"\n  read {len(traces)} trace(s) from {args.runs_dir}")


if __name__ == "__main__":
    main()
