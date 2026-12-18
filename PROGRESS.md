## Stage 12 - asking the question is the hard part

Stage 11 measured checking: one verifier, nine claims, 100% detection on crisply stated claims
and 46% on the same facts written impressionistically. This stage measures the other half -
what an agent *produces* - against a dataset with computed ground truth.

**Setup.** 3.48M NYC taxi trips (`yellow_tripdata_2025-01.parquet`, 56.4 MB). Seven questions,
each with the SQL that settles it, computed by `make_oracle.py` before any agent ran. Two
analyst agents over a read-only DuckDB tool:

- `analyst_free` - told only to answer the questions
- `analyst_strict` - must write `findings.json`: id, claim, value, unit, sql, rewritten as each
  question settles

Scored per answer: **decidable** (a number could be read off), **correct** (matches the oracle
within tolerance), **sourced** (a query was given).

### Sourcing is not volunteered

| Agent | Runs | Decidable | Correct | Sourced |
|---|---|---|---|---|
| `analyst_free` | 6 | 42/42 | 42/42 | **0/42** |
| `analyst_strict` | 3 | 21/21 | 21/21 | 21/21 |

Six runs, forty-two correct numbers, not one query shown. Steps were never the constraint - one
free run finished in nine of a budget of thirty-six. The agent does not withhold its working;
it simply never offers it. Asking costs nothing in accuracy.

This matters because of Stage 11: a correct answer with no query attached is not checkable. The
verifier that scored 28/28 on crisp claims would have had nothing to grade.

### Two words, five wrong answers

The strict condition initially scored 19/21. Both misses carried their own SQL, so both were
readable in one line - and neither was a reasoning failure:

- **q4, "charged a fare above zero."** The dataset has `fare_amount` and `total_amount`. The
  oracle means the first. One run used the second and returned 86,105. Its own claim field read
  *"zero distance and positive fare/total"* - it had seen the ambiguity and recorded it.
- **q6, "no value for the CBD congestion fee."** Null only, or zero as well? The oracle means
  null, so the answer is 0%. One run read it as both and returned 35.1683%.

q7 had been given exactly this treatment by hand earlier, after a run burned eighteen of
twenty-five steps circling the same kind of ambiguity. q4 and q6 had not, and nothing in the
harness knew that two of its seven questions admitted a second reading.

So the wording was tightened - name the column, say whether zero counts - and the loose
wordings kept as a condition (`questions_vague.json`). The SQL, values and tolerances did not
move: all seven oracle answers are byte-identical before and after.

| Condition | Runs | Correct | q4 | q6 | Decidable | Sourced |
|---|---|---|---|---|---|---|
| Vague wording | 6 | 37/42 (88%) | 3/6 | 4/6 | 100% | 100% |
| Tight wording | 3 | 21/21 (100%) | 3/3 | 3/3 | 100% | 100% |

Every error falls in q4 or q6. The five questions whose wording never changed are **45/45**
across all nine strict runs. And the wrong answers repeat exactly - 86,105 on every q4 miss,
35.1683 on every q6 miss - so this is a stable second reading, not variance.

The prediction was recorded before the data: tightened would reach 21/21, vague would reproduce
the misses at roughly one run in three. Both held.

### Why this is worse than the Stage 11 result

Stage 11: vague claims made the checker **miss** things. False alarms stayed near zero.
Vagueness degraded into silence - the verifier failed to notice, and said nothing.

Stage 12: vague questions make the producer **answer a different question, confidently, with a
correct query attached.** `decidable` is 100% in both conditions. `sourced` is 100% in both. The
SQL behind 86,105 is valid SQL that any reviewer would accept; it answers a question nobody
asked. Only the oracle separates the two conditions.

**Sourcing proves a number came from somewhere. It does not prove it answers the question you
asked.** An audit that checks whether the agent showed its work passes both conditions
identically. The failure is invisible to every check except ground truth.

### Changes this stage forced

- **Query memoisation.** A stalled run re-issued one identical query three times out of
  twenty-five steps. `query_data` now answers a repeat from a per-run cache and tells the agent
  it has already asked. Keywords fold for the cache key; quoted text does not, because
  `Airport_fee` has a load-bearing capital A and `'Alice'` is not `'alice'`.
- **Incremental findings.** A run that hit the step limit with five of seven answers correct
  scored zero, because it wrote `findings.json` only at the end. The contract now rewrites it as
  each question settles, so a stopped run leaves its work behind. Both analysts moved 25 to 36
  steps so the budget is not the variable: writing after every question costs about seven steps.
- **Traces read back.** Runs recorded `budget_exceeded` and nothing else; diagnosing one meant
  reading 52 trace rows by hand. Step, tool-call and repeat-query counts are now in the result.
- **Scoped approval.** Seven writes a run is twenty-one approvals a benchmark. The harness
  approves `write_file` to `findings.json` and nothing else - a write to any other path, or any
  other tool, still stops and waits.

### Limits

Nine strict runs, one model, one dataset, three runs a condition. The effect is localised
exactly to the two manipulated questions, which is strong, but the sample is small. The free
condition answered q4 and q6 correctly six times out of six on the same vague wording - whether
the write-it-down contract makes an agent *engage* with an ambiguity a prose answer glides past,
or that is luck, three runs a side cannot say.

### Open

- Strict with `findings.json` written once at the end, to test whether the incremental contract
  itself causes early commitment.
- The free condition under vague wording, at enough runs to tell 6/6 from luck.
