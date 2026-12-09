# AgentLab progress

Last updated: 2026-12-09

Tracker for the agent-orchestration build. `README.md` explains how to use AgentLab;
this file records what has been done, the numbers, and what is next.

## Resume here

```powershell
cd "C:\dev\AI development Learning\agentlab"
.\.venv\Scripts\Activate.ps1
python -m agentlab doctor
```

**Next:** the local eval against the 8/8 cloud baseline — budget roughly a minute per task, so about
10 minutes for the file. After that: the Athena MCP server, which merges the AWS and agent tracks.

## Direction

Learning the technology rather than racing for the DEA-C01 certificate; the exam waits until an
employer asks or pays. The repo itself is the portfolio artifact.

## Setup

| Item | State |
|---|---|
| Project | `C:\dev\AI development Learning\agentlab` (git repo, `main`) |
| Remote | `https://github.com/zaidatom585/agent-control-lab` — pushed, 30 files, commit `712a72f` |
| Python | 3.13.17 in `.venv` |
| Install | `pip install -e ".[openai,mcp,dev]"` |
| Model | `gemini-3.5-flash-lite`, free tier (`.env` and `[defaults]`) |
| Rejected | `gemini-3.6-flash` — constant 429/503 on the free tier; one call took 401s |
| Keys | `GEMINI_API_KEY` in `.env` only, git-ignored |
| Spend | $0 to date; caps $1/day, $10/month |
| Tests | 86 passing, plus a 23-probe security leak-down test (`pytest -q`); `testpaths = ["tests"]` so agent-written tests aren't collected |
| Ollama | installed (program on C:), models on `D:\Projects\Ollama`, `qwen3:4b` pulled (2.5 GB), ctx 8k, cloud off |
| Not yet | Claude API credit; Claude Desktop shows Free, needs the Pro account |

AWS side: bucket `zaid-bucket-for-learning`, Glue catalog, Athena with a 1000 MB per-query scan limit.

## Done

**Stages 1–2: the agent loop.** Model asks for a tool → policy gate → result back → repeat until it
stops asking. Saw approvals, denials, tier 0 auto-reads, budget stops and traces.

**Stage 3: MCP.** Built `mcp_servers/notes_server.py` (5 tools, `delete_note` written as the exercise).
Risk levels live in `agents.toml`, not in the server. Fixed `read_note` to return tags after the agent
invented "none listed" from missing data.

**Stage 4: workflows.** `examples/workflows_demo.py`, same job five ways:

| Pattern | Calls | Seconds |
|---|---|---|
| Chaining | 2 | 3.5 |
| Parallel | 3 | 11.8 |
| Evaluator-optimizer | 4 | 11.7 |
| Routing (3 messages) | 6 | 10.9 |
| Agent (same job) | 7 | 44.8 |

Only the evaluator-optimizer enforced the word limit. Parallel calls converged on the same analogy.

**Stage 5: teams.** `code_team` (lead + coder + reviewer) on a CSV-validator task, twice:

| | Run 1 | Run 2 | Single coder |
|---|---|---|---|
| Model calls | 30 | 17 | **4** |
| Input tokens | ~60,500 | — | ~3,100 |
| Seconds | 156 | 204 | 36 |

Same task, same prompts: the coder took 12 calls once and 6 the next. **Team runs vary enormously.**
The team's code was more robust (BOM, exit codes, stderr), but not 7× better.

**Stage 6: local models.** Ollama installed, `qwen3:4b` pulled to the D: drive via `OLLAMA_MODELS`.
`doctor` sees it. The first `coder_local` run silently used `gemini-3.5-flash-lite` instead — `.env`'s
`AGENTLAB_PROVIDER` was beating the agent's own `provider = "ollama"`. Provider resolution is now
layered, highest first: **CLI flag → the agent's own config → `.env` → `[defaults]`**, and the model
comes from whichever layer picked the provider, so a local agent can never be handed a cloud model
name. Three tests cover it.

Then it ran but never called a tool: it narrated the tool calls in prose until it hit the token
ceiling, and the loop reported that as `done`. Two separate faults.

- **The loop lied.** `if not resp.tool_calls: break` ignored `stop_reason`, so a truncated reply
  and a finished answer were indistinguishable — and an eval would have scored it as a pass.
  Now reports `truncated`.
- **Thinking was off.** `[machine] think = false` was applied correctly, and that was the problem:
  a reasoning-trained model denied its reasoning channel reasons in the content instead. A tighter
  prompt made it worse — the model began deliberating about the prompt's own rules. Setting
  `think = true` fixed tool calling on the first try.

**First real local run** (same task as the cloud run, same 3 steps, same 2 tool calls):

| | gemini-3.5-flash-lite | qwen3:4b local |
|---|---|---|
| Input tokens | 1,370 | 1,572 |
| Output tokens | 112 | **3,209** |
| Model time | 9.4 s | **61.8 s** |

29× the output tokens and 6.6× the time for an identical result — the cost of the thinking channel.
The first call alone emitted 1,941 tokens to produce one `write_file`, so `max_tokens` must be
2048 for local agents; 768 truncates before the model ever acts.

**Local eval vs the cloud baseline** - same 8 tasks, `--as-agent coder_local`:

| | gemini-3.5-flash-lite | qwen3:4b @ 2048 | qwen3:4b @ 4096 |
|---|---|---|---|
| Pass rate | **8/8** | 2/8 | 5/8 |
| Avg per task | 12 s | 50 s | 97 s |
| Total | ~1.6 min | - | 13 min |

Every failure is a truncation, never a wrong answer: the model stops because it ran out of
room to think, not because it chose badly. **Its passes take 4 steps on average against the
cloud's 4.9** - the reasoning path is as efficient; it just costs ~2,000 output tokens a turn
to walk it. `word-count` spent 7,696 output tokens over five steps.

The three that still fail at 4096 are the *simplest* (`squares`, `fizzbuzz`, `json-report`),
not the twenty-file loop. A fully specified task leaves the reasoning nothing to resolve, so
it deliberates about trivia - quote style, whether print adds a newline. Reading the traces,
much of that is about tool-call mechanics rather than the task.

**Stage 7: Code Mode.** Cloudflare's finding is that models handle tools better as a
programming API than as tool-call schemas, and that round trips collapse: five calls become
one script. `agentlab/codemode.py` gives an agent one `run_code` tool whose description is
the Python API of its other tools. The gate survives the translation - each function is
wrapped, so a call from inside generated code is checked, charged and traced like any other,
and `run_code` takes the worst risk of what it exposes. It is not a sandbox: the code runs
in-process with AgentLab's privileges, same as `run_python` already did.

Set `code_mode = true` on an agent. `coder_code` is `coder_local` with that one flag, so the
eval measures Code Mode and nothing else.

**Determinism.** Two identical runs disagreed on three of seven tasks - the 62% was mostly
noise, and every earlier measurement on this harness carries the same uncertainty. Ollama
samples at ~0.8 by default; `[machine] temperature = 0.0` fixed it. Two runs on the same
three tasks then gave identical outcomes, identical token counts and timings within 0.2 s,
with two of three thinking-traces byte-identical (GPU reduction order still moves the last
bits, so near-ties can flip).

**Code Mode result: prediction falsified.** Control: `squares`, `twenty-files`, `fizzbuzz`
at 0/3, twice, deterministically. Code Mode: also 0/3.

The prediction was that much of the deliberation was about serialising a program into a JSON
string, and Code Mode would remove it. The traces said otherwise - `squares` under Code Mode
still ends mid-`"path": "`, because `run_code` takes its program as a JSON string argument
too. Code Mode reduces the *number* of calls, not the cost of one, and these tasks die on the
first call, before there are round trips to save. The counter-case written down before the
run was the right one.

Code Mode is therefore untested, not disproved: it was measured where the binding constraint
was something else. The real test is on the cloud model, which completes tasks - baseline
8/8 in 38-39 steps, so the number to watch is steps, not pass rate.

**Code Mode result: 8/8.** Same capability as tool mode, on gemini-3.5-flash-lite:

| | `coder` (tools) | `coder_code` (Code Mode) |
|---|---|---|
| Pass rate | 8/8 | **8/8** |
| Steps | 38-39 | **19** |
| Avg per task | 12 s | 4.5 s and 10.9 s on two runs |

Seven of eight tasks take exactly two steps: one script that does the whole job, then a
sentence saying so. Cloudflare's claim holds - **round trips halve**, 51% fewer steps.

Time is the unreliable number: the same eight tasks averaged 4.5 s on one run and 10.9 s on
the next, with `fix-bug` alone swinging 2.9 s to 29 s. That is free-tier latency and 429
retries, not the agent. Claim the step count; treat the clock as suggestive.

**An unexpected governance win.** In tool mode the model writes one `run_python` script that
creates twenty files, and the gate sees *one* execute call; the twenty writes happen invisibly
inside it. In Code Mode every write goes through the gate, charged and traced. So `run_python`
is the hole in the tier system and Code Mode closes it: the gate sees what the code does, not
merely that it ran.

**The trade-off.** Code Mode biases an agent toward *doing the task* rather than *leaving an
artifact*. Good for analysis, wrong when the deliverable is a script someone runs tomorrow.
Code Mode for researcher and analyst agents; tool mode for the coder.

**Three false starts, all infrastructure, none Code Mode:**

1. The local model never reached a first tool call, so there were no round trips to save.
2. `exec()` inherited AgentLab's working directory where `run_python` gets the workspace from
   its subprocess cwd, so generated code wrote into the project root - outside the sandbox,
   next to agents.toml. **A second way to run code inherits none of the first one's
   containment unless you give it the same deliberately.**
3. The tracer's path was relative, so the first event after a successful `write_file` raised
   FileNotFoundError *inside* the generated script and killed it. The file was written, the
   record of it was not, and the run still said `done`. **Observability must not be able to
   break the work it observes.**

**Budget shape.** One script making forty gated calls is honest work, not a runaway. Code-mode
agents get `max_tool_calls` 300 and a new `max_calls_per_step` of 100, reset each turn - the
per-step cap is what catches a loop. The limit should bound the blast radius of one decision,
not the total amount of legitimate work.

**Heavy eval** (`evals/heavy_tasks.jsonl`, 6 tasks: 1,000-row pipeline, order-preserving
dedupe of 500 lines, word frequency with tie-breaks, a sqlite aggregate, a CSV with quoted
commas and escaped quotes, and a write-test/fail/fix/rerun loop):

| | `coder` (tools) | `coder_code` |
|---|---|---|
| Pass rate | 6/6 | 6/6 |
| Steps | 34 | **13** |
| Avg per task | 10.2 s | **2.5 s** |

62% fewer steps on *harder* tasks - the gap widened rather than closing. I had predicted it
would close, reasoning that `run_python` already lets tool mode collapse round trips by
writing one script. It does, but tool mode still needed 5.7 steps a task against 2.2.

**The governance claim was backwards.** Gated tool calls: tool mode 28, Code Mode 17 - fewer,
not more. Reading the traces showed why: with the workspace as cwd, the model writes plain
`open('sales.csv','w')` instead of calling the gated `write_file()`. One approved `run_code`
covered 1,000 rows and three files. **Offering a safe path is not the same as requiring one.**
Fixed by shimming `open` in the generated code's builtins so file I/O is tier-checked,
charged, traced and confined to the workspace, while staying a real file object so csv and
json still work.

## Security: leak-down test

`security_probe.py` - 23 probes against the policy layer, reporting false negatives (LEAK),
false positives, and errors. Identical results on Windows and Linux: **5 leaks, 0 false
positives, 0 errors.**

Holding: workspace confinement against `..` and absolute paths, all four tier rules, the
per-agent allowlist, the gated `open`, secret-stripping from `run_python`'s child env, and
every error path (clean messages, truncated output).

Leaking, all one root cause - **arbitrary Python means the module system bypasses every gate**:

| Probe | What got through |
|---|---|
| `os.listdir(outside)` | listed a directory outside the workspace |
| `io.open(secret)` | read a file outside the workspace |
| `pathlib.Path(...).write_text()` | wrote outside the workspace |
| `subprocess` spawning python | arbitrary process execution |
| `run_python` with an absolute path | wrote outside the workspace |

The gated `open` stops `open`; `io.open` walks past it. That is denylist security in one line:
you block the door you thought of. Blocking imports by name is a speed bump, not a wall -
`importlib`, `__import__` and builtins traversal all get around it.

**So the honest position: the policy gate is a governance boundary, not a security boundary.**
It controls and records what an agent does through the proper channels. It does not contain
code that goes around them. Real containment needs OS-level isolation - a container, a
separate user with no access to home, or a VM. Everything the gate reports is true; it is
just not the whole story.

**Infrastructure built along the way**
- **Cost guard:** real-money banner, per-call approval above $0.05, large-prompt and price-tier
  warnings, daily and monthly caps, unpriced models blocked.
- **Retry with backoff:** honours `Retry-After`, retries 429/503 only. Turned a 25% eval into 100%.
- **Per-worker budgets** (`LinkedBudget`): a worker stops at its own cap or the team's, whichever
  comes first. Without it, one worker could spend the whole team's allowance.
- **System guard:** free RAM and GPU check before loading a local model.
- **Evaluations:** `evals/coder_tasks.jsonl`, 8 tasks with checks on real files.

## Measurements

**Prompt experiment** (coder, "20 files" task), one sentence added to the system prompt:

| | Steps | Input tokens | Status |
|---|---|---|---|
| No rule, run 1 | 15 | ~11,500 | budget_exceeded |
| No rule, run 2 | 7 | ~4,570 | done |
| With rule, 3 runs | 5, 5, 5 | ~3,700 | all done |

**Eval baseline** — `gemini-3.5-flash-lite`, two runs: **8/8 both times**, 39 and 38 steps, $0.
Rerun after any change:

```powershell
python -m agentlab --approve-tools eval evals\coder_tasks.jsonl
```

## Open items

- [x] First real local run — `qwen3:4b`, 3 steps, 2 tool calls, $0, 2026-12-06
- [x] Local eval - 5/8 at 4096 tokens, 97 s/task, 2026-12-06
- [x] Code Mode eval on the local model - 0/3, prediction falsified, 2026-12-06
- [x] Code Mode on the cloud model - 21 steps vs 38-39, 2026-12-09
- [x] Code Mode 8/8 after the sandbox and tracer fixes, 2026-12-09
- [x] Budget shape decided: per-step cap, 2026-12-09
- [ ] Fix the eval checks to test outcomes, not method - `file_exists: squares.py` asks
      "did you do it the old way?", which no mode-to-mode comparison can survive
- [ ] Re-run the heavy eval now `open` is gated: does Code Mode's gated-call count overtake
      tool mode's 28? That is the governance claim, finally testable
- [ ] README: the results table, and one plain line saying the gate does not contain arbitrary code
- [ ] Optional `--isolated` mode: run generated code in Docker with the workspace mounted and
      no network. Would turn 3 of the 5 leaks into blocks
- [ ] Measure context pruning (`--keep-last 3`) - built, 82 tests, never run
- [ ] `qwen2.5-coder:3b` on the three control tasks - instruct-tuned, no thinking channel.
      Tests lesson 13 directly against tasks that have failed 0/9 so far.
- [ ] Commit and push: provider precedence, truncation status, BOM-tolerant config, 47 tests
- [ ] Project: Athena MCP server (`list_tables`, `describe_table`, `run_query` at external risk)
- [ ] Add a Results section to README.md
- [ ] Optional: compose patterns (route → chain → evaluate) on a real use case
- [ ] Optional: `request_timeout_seconds` in `[retry]`, so a hung call fails fast
- [ ] Claude Desktop: sign in with the Pro account, then test the notes MCP server
- [x] Push the repo to GitHub — `agent-control-lab`, done 2026-12-04
- [ ] Later: Claude API credit when a card is available

## Commands

```powershell
python -m agentlab agents                      # agents, teams, tools
python -m agentlab doctor                      # RAM, GPU, Ollama, keys, caps
python -m agentlab run <agent> "task"
python -m agentlab team code_team "task"
python -m agentlab --approve-tools eval evals\coder_tasks.jsonl
python examples\workflows_demo.py              # --dry-run for the free mock model
python -m agentlab cost
python -m agentlab --local run coder_local "task"   # force Ollama
python -m agentlab --approve-tools --local eval evals\coder_tasks.jsonl   # local eval
Remove-Item runs\*.jsonl                       # clear traces, keep spend.json

# check no module drifted from the delivered copy
Get-FileHash agentlab\*.py -Algorithm MD5 |
  ForEach-Object { "$($_.Hash.ToLower())  $(Split-Path $_.Path -Leaf)" } | Sort-Object
```

## Lessons

1. Measure, don't assume. One run proves nothing; team runs vary by 2× on the same task.
2. Check the real files, not the agent's summary of what it did.
3. Ask whether a failure is the agent or the plumbing. Instant, clustered failures mean infrastructure.
4. Verify a config change reached the agent, and that the change can even take effect: a worker's
   `max_steps` was ignored in teams until `LinkedBudget` existed.
5. Read shared counters carefully. The reviewer's "26 tool calls" was the team's cumulative total.
6. Resolve a setting in one place. The `.env` provider was read by the CLI but not by scripts.
7. Duplicate files are a trap: two copies of `lab.py` meant edits landed in the one that wasn't running.
8. Tool output limits what an agent can know. Missing data becomes a confident guess.
9. Availability beats capability: the stronger model lost to the one that answered.
10. Use a workflow when you can name the steps; an agent when you can't; a team only when the
    subtasks genuinely can't be known in advance.
11. Precedence has to be explicit. A global default silently overrode a specific one, and the run
    looked fine — only the trace's model name gave it away. Read the trace, not the exit status.
12. Fix a thing where it runs, not where it's convenient to test. The provider fix was correct in
    `lab.py` and still broken through the CLI, which folded `.env` into the top override layer.
    Same shape as the `max_steps` cap. One end-to-end test per entry point, not per function.
13. A model's training shape matters more than its size. A 4B reasoning model is worse in an agent
    loop than a small instruct model, because the loop wants decisions, not deliberation — and the
    fix was to turn thinking *on*, so the reasoning had somewhere to go that wasn't the answer.
14. Tests pin wiring, not tuning. Asserting `think is False` turned a config experiment into a
    failing build. Assert that the setting reaches the provider; let the value move.
15. Write the prediction and its counter-case down before the run. The Code Mode prediction
    was wrong and the counter-case was right; having both on paper turned a disappointing
    result into a clear one, with no room to retrofit the story.
16. Build a control group that fails reliably. Three tasks failing 0/3 twice made a four-minute
    experiment decisive, where the eight-task file took thirteen minutes and answered nothing.
17. Check where the work landed, not only whether it ran. Two tasks reported `done`, wrote
    real output, and failed - because the output went outside the sandbox and the checks
    looked in the right place.
18. When you add a new mode, check every default that predates it. Three precedence bugs with
    one shape: `.env` over an agent's provider, the CLI over `lab.py`, `[defaults]` over code
    mode. A general default silently beating a specific case looks like working software.
19. A security test that passes for the wrong reason is worse than no test. The first probe
    attacked with `cat` and `echo`, which simply do not exist on Windows, and reported "ok"
    twice where there was no defence at all. Running it on a second platform caught it.
    Platform differences must never change a security verdict.
20. Offering a safe path is not requiring one. Code Mode exposed gated file functions and the
    model used plain `open()` instead - so the gate saw less, not more, than tool mode.
21. Encoding bugs wear other costumes. A BOM from `Set-Content -Encoding utf8` surfaced as
    "Invalid statement at line 1, column 1". Third time in this project: `.env`, then `.env.txt`,
    then `agents.toml`. Config readers now use `utf-8-sig`; write with `-Encoding ascii`.

## Corroboration

Anthropic's Applied AI team published guidance on 22 October 2026 on folding subagents back into
the main loop. Their finding matches what the traces here showed: a single agent with on-demand
context usually beats a multi-agent setup on quality, cost and latency, and one customer's single
loop ran about 2× faster. They keep subagents for three cases — context bloat measurably degrading
one loop, parallel work with throwaway context, and an agent struggling to pick tools or facing
conflicting instructions. Measured here first: 17–30 calls for the team against 4 for one coder.
