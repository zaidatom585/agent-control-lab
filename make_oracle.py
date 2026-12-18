"""Compute the answers before the agent is asked the questions.

Ground truth has to be held independently or the rest measures nothing. Each question is
decidable: a scalar or a tiny table, from a definition tight enough that two competent people
write the same SQL. The agent never sees this file - it gets the English questions only.

    python make_oracle.py                 # writes oracle.json
    python make_oracle.py --show          # and prints the answers
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import duckdb

DATA = "data/yellow_2025-01.parquet"

# (id, the English the agent is asked, the SQL that settles it, tolerance)
# Tolerance is 0 for counts - they are exact - and a cent for money.
QUESTIONS = [
    ("q1", "How many trips are in the dataset?",
     f"select count(*) from '{DATA}'", 0),

    ("q2", "How many trips have a pickup time outside January 2025?",
     f"""select count(*) from '{DATA}'
         where tpep_pickup_datetime < timestamp '2025-01-01'
            or tpep_pickup_datetime >= timestamp '2025-02-01'""", 0),

    ("q3", "How many trips record zero passengers, counting a missing value as zero?",
     f"""select count(*) from '{DATA}'
         where passenger_count = 0 or passenger_count is null""", 0),

    ("q4", "How many trips have a trip_distance of zero or less and a fare_amount strictly greater than zero? Use the fare_amount column, not total_amount.",
     f"""select count(*) from '{DATA}'
         where trip_distance <= 0 and fare_amount > 0""", 0),

    ("q5", "What is the mean tip on card-paid trips, excluding trips whose total is zero or "
           "negative? Payment type 1 is card.",
     f"""select round(avg(tip_amount), 4) from '{DATA}'
         where payment_type = 1 and total_amount > 0""", 0.01),

    ("q6", "What percentage of trips have no value recorded in the cbd_congestion_fee column, where no value means null? A fee recorded as zero is a value, not a missing one. Give the percentage to four decimal places.",
     f"""select round(100.0 * count(*) filter (where cbd_congestion_fee is null)
                      / count(*), 4) from '{DATA}'""", 0.01),

    ("q7", "On card-paid trips, how many have component charges that do not sum to the total "
           "within one cent? The components are fare, extra, MTA tax, tip, tolls, improvement "
           "surcharge, congestion surcharge, airport fee and CBD congestion fee, with a missing component counting as zero.",
     f"""select count(*) from '{DATA}'
         where payment_type = 1
           and abs(total_amount - (fare_amount + extra + mta_tax + tip_amount + tolls_amount
                   + improvement_surcharge + coalesce(congestion_surcharge, 0)
                   + coalesce(Airport_fee, 0) + coalesce(cbd_congestion_fee, 0))) > 0.01""", 0),
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--show", action="store_true", help="print the answers as well as saving them")
    ap.add_argument("--out", default="oracle.json")
    args = ap.parse_args()

    if not Path(DATA).is_file():
        raise SystemExit(f"{DATA} not found - download it first")

    con = duckdb.connect()
    answers = []
    for qid, question, sql, tol in QUESTIONS:
        value = con.execute(sql).fetchall()[0][0]
        answers.append({"id": qid, "question": question, "sql": " ".join(sql.split()),
                        "value": float(value), "tolerance": tol})
        if args.show:
            print(f"  {qid}  {value:>14}   {question[:62]}")

    Path(args.out).write_text(json.dumps(answers, indent=2), encoding="utf-8")
    print(f"\n{len(answers)} answers written to {args.out}")
    print("The agent is given the questions only. Keep this file out of its workspace.")


if __name__ == "__main__":
    main()
