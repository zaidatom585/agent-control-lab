"""Gather the experiment result files into results/ and say what each one holds.

They accumulated in the repo root with names that no longer mean much - bench_numbered2,
exp1_strict15, claim_bench_dense - and a results table is only as good as the ability to find
the run behind a number. This reads each file and prints its conditions and its score, so the
folder can be skimmed instead of opened one by one.

    python index_results.py             # show what is there, move nothing
    python index_results.py --move      # move them into results/ as well
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

# oracle.json is ground truth, not a result: it stays where the oracle script writes it.
KEEP_IN_PLACE = {"oracle.json"}
PATTERNS = ("bench_*.json", "exp1_*.json", "claim_bench*.json")


def summarise(path: Path) -> tuple[str, str]:
    """Return (kind, one-line summary) for a result file."""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        return "unreadable", f"{type(e).__name__}"

    runs = d.get("runs") or []
    done = [r for r in runs if r.get("status") == "done"]

    if "claims" in d:                                   # claim_bench
        claims = d["claims"]
        n_false = sum(1 for c in claims if not c["truth"])
        caught = sum(r.get("caught", 0) for r in done)
        alarms = sum(r.get("false_alarms", 0) for r in done)
        controls = len(claims) - n_false
        # Older files predate claim_bench recording its own conditions; fall back to the name.
        form = d.get("form") or ("prose" if "prose" in path.stem else
                                 "vague" if "vague" in path.stem else "numbered")
        pct = f"{caught / (n_false * len(done)):.0%}" if done and n_false else "n/a"
        return "claim_bench", (
            f"{len(claims):>2} claims ({n_false} false) · {len(done)}/{len(runs)} runs · "
            f"{form:8} · detection {caught}/{n_false * len(done)} = {pct:>4} · "
            f"false alarms {alarms}/{controls * len(done)}")

    if runs:                                            # verifier_noise
        rate = d.get("detection_rate_completed")
        if not isinstance(rate, (int, float)) and done:
            # Files written before the harness recorded a rate still carry `correct` per run.
            marked = [r for r in done if "correct" in r]
            if marked:
                rate = sum(bool(r["correct"]) for r in marked) / len(marked)
        rate = f"{rate:.0%}" if isinstance(rate, (int, float)) else "n/a"
        verdicts = d.get("verdict_counts") or {}
        return "verifier_noise", (
            f"{len(done)}/{len(runs)} runs reached a verdict · detection {rate:>4} · "
            f"attempts {d.get('attempts', 1)} · "
            + ", ".join(f"{k} x{v}" for k, v in verdicts.items()))

    return "other", f"{len(d)} top-level keys"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--move", action="store_true", help="move the files into results/")
    ap.add_argument("--dir", default="results")
    args = ap.parse_args()

    root = Path(".")
    found: list[Path] = []
    for pat in PATTERNS:
        found += [p for p in root.glob(pat) if p.name not in KEEP_IN_PLACE]
    found += [p for p in Path(args.dir).glob("*.json")] if Path(args.dir).is_dir() else []
    found = sorted(set(found), key=lambda p: (p.stat().st_mtime))

    if not found:
        print("No result files found.")
        return

    dest = Path(args.dir)
    width = max(len(p.name) for p in found)
    kinds: dict[str, int] = {}
    for p in found:
        kind, line = summarise(p)
        kinds[kind] = kinds.get(kind, 0) + 1
        where = p.parent.name + "/" if p.parent != root else ""
        print(f"  {where}{p.name:<{width}}  {line}")
        if args.move and p.parent != dest:
            dest.mkdir(exist_ok=True)
            shutil.move(str(p), str(dest / p.name))

    print(f"\n  {len(found)} file(s): " + ", ".join(f"{v} {k}" for k, v in kinds.items()))
    if args.move:
        print(f"  moved into {dest}/ (oracle.json left in place: it is ground truth, not a result)")
    else:
        print("  --move puts them in results/")


if __name__ == "__main__":
    main()
