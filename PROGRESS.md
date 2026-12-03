# AgentLab progress

Last updated: 2026-12-03

Tracker for the agent-orchestration build. `README.md` explains how to use AgentLab;
this file records what has been done, the numbers, and what is next.

## Resume here

```powershell
cd "C:\dev\AI development Learning\agentlab"
.\.venv\Scripts\Activate.ps1
python -m agentlab doctor
```

**Next:** Athena MCP server — agents that query the S3/Glue/Athena setup. Merges the AWS and agent tracks.

## Direction

Learning the technology rather than racing for the DEA-C01 certificate; the exam waits until an
employer asks or pays. The repo itself is the portfolio artifact.

## Setup

| Item | State |
|---|---|
| Project | `C:\dev\AI development Learning\agentlab` (git repo, master) |
| Python | 3.13.17 in `.venv` |
| Install | `pip install -e ".[openai,mcp,dev]"` |
| Model | `gemini-3.5-flash-lite`, free tier (`.env` and `[defaults]`) |
| Rejected | `gemini-3.6-flash` — constant 429/503 on the free tier; one call took 401s |
| Keys | `GEMINI_API_KEY` in `.env` only, git-ignored |
| Spend | $0 to date; caps $1/day, $10/month |
| Tests | all passing (`pytest -q`) |
| Not yet | Ollama local models; Claude API credit; Claude Desktop shows Free, needs the Pro account |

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

- [ ] Project: Athena MCP server (`list_tables`, `describe_table`, `run_query` at external risk)
- [ ] Push the repo to GitHub; add a Results section to README.md
- [ ] Optional: compose patterns (route → chain → evaluate) on a real use case
- [ ] Optional: `request_timeout_seconds` in `[retry]`, so a hung call fails fast
- [ ] Claude Desktop: sign in with the Pro account, then test the notes MCP server
- [ ] Later: Ollama + `qwen3:4b`; Claude API credit when a card is available

## Commands

```powershell
python -m agentlab agents                      # agents, teams, tools
python -m agentlab doctor                      # RAM, GPU, Ollama, keys, caps
python -m agentlab run <agent> "task"
python -m agentlab team code_team "task"
python -m agentlab --approve-tools eval evals\coder_tasks.jsonl
python examples\workflows_demo.py              # --dry-run for the free mock model
python -m agentlab cost
Remove-Item runs\*.jsonl                       # clear traces, keep spend.json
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
