# AgentLab

A small, readable multi-agent harness built to **measure** agent orchestration, control and cost
discipline rather than to ship one. Gemini, Groq, NVIDIA, Anthropic, OpenAI-compatible endpoints and
local Ollama models all plug in through one config line.

- **Agents and teams** defined in `agents.toml` (no code changes to add one)
- **Roles and modes**: reusable boundaries, and a mode that tightens every agent at once
- **Policy gate**: autonomy tiers, tool allowlists, y/n approval for risky actions
- **Cost guard**: real-money alerts, approval for expensive or large calls, daily and monthly caps
- **Sandbox**: file tools confined to `workspace/`; scripts run with a timeout and without API keys
- **Code Mode**: tools exposed as a Python API the model writes code against, instead of one call at a time
- **Context pruning**: `--keep-last N` masks older tool output while keeping the agent's own notes
- **Verifier**: a second agent checks the first's report against the workspace (`--verify`)
- **Tracing**: every model call, tool call, decision and cost in `runs/*.jsonl`
- **Evals**: pass rate, cost per task and time, so provider comparisons are fair

114 offline tests, all free: `python -m pytest -q`.

## What it measured

Everything below is from runs in this repo, free tier, $0 spent. All on
`gemini-3.5-flash-lite` unless stated. Single runs unless a count is given — the cloud model is not
pinned to `temperature = 0`, and two identical runs have been observed to disagree on 3 of 7 tasks,
so treat one-run differences as suggestive only.

**Code Mode against one tool call at a time**

| Eval | Tool mode | Code Mode |
| --- | --- | --- |
| `coder_tasks.jsonl` (8 tasks) | 8/8 in 38-41 steps | 8/8 in **19 steps** |
| `heavy_tasks.jsonl` (6 tasks) | 6/6, 34 steps, 10.2 s/task | 6/6, **13 steps**, **2.5 s/task** |
| Gated tool calls, heavy eval | 28 | **17** |

Fewer gated calls is not better governance - it is *less* of it. The generated code used plain
`open()` for file work rather than the wrapped tools, so the gate saw less. `gated_open` now routes
those through the workspace and the policy check, which is why the sandbox escape below was found.

**Where the real ceiling is.** Asked to review 19 Python files with a 12-15 step budget:

| Pruning | "note findings as you go" | Result | Steps | Peak input tokens |
| --- | --- | --- | --- | --- |
| no | no | **ran out of budget** | 12 | 14,840 |
| yes | no | done | **4** | 7,799 |
| no | yes | done | 9 | 10,185 |
| yes | yes | done | 5 | 7,832 |

In tool mode the same task never called `read_file` once: the model worked out that 19 reads would
not fit, and wrote a script to bulk-read instead - then spent its whole budget writing and debugging
that script, two steps per iteration. It had the right strategy and could not afford to execute it.
Code Mode gives it that strategy for one step, pulled in twice the context in fewer steps, and died
of the context rather than the interface. **Pruning was a capability change, not a cost saving**:
same model, same budget, no answer becomes a complete one.

**Local models on an RTX 2060 (6 GB).** `qwen3:4b` passed 5/8 of the starter evals at
`max_tokens = 4096` (2/8 at 2048 - every failure a truncation, never a wrong answer), at 97 s/task
against 12 s for the cloud model. `qwen2.5-coder:3b` serialises tool calls perfectly into the
message *content* instead of the tool-call channel, so the loop never sees them. Both do correct
work; neither can hand it over. Code Mode does not help, because entering `run_code` still takes one
structured tool call. Both models have been deleted; the Ollama support stays.

**Providers, same hello.py task, 3 steps / 2 tool calls each**

| Provider / model | Model time |
| --- | --- |
| Groq `gpt-oss-120b` | **1.7 s** |
| Gemini `gemini-3.5-flash-lite` | 9.4 s |
| Ollama `qwen3:4b` (local) | 61.8 s |
| NVIDIA `z-ai/glm-5.3-flash` | 142 s (queueing: 13 output tokens took 40 s) |

**Security.** `python security_probe.py` runs 23 probes and reports leaks, false positives and
errors. Current result, identical on Windows and Linux: **23 probes, 5 leaks, 0 false positives,
0 errors**.

Holding: `..` and absolute-path confinement, all four tier rules, the tool allowlist, gated `open`,
secrets stripped from the `run_python` child environment, and every error path.

Leaking: `os.listdir` outside the workspace, `io.open` outside, `pathlib.write_text` outside,
`subprocess` spawning a new Python, and a `run_python` script given an absolute path. One root cause:

> **The policy gate is a governance boundary, not a security boundary. Arbitrary Python bypasses it.**

It records and controls what an agent asks for through the tool layer. It does not contain code that
declines to use that layer. Running untrusted models or untrusted prompts needs process isolation -
a container with the workspace mounted and no network - which is not built here.

**Honest reporting.** Under a mode that removed its write and execute tools, an agent found a
leftover `hello.py`, read it, and reported having written and run it - a claim a `file_exists` check
would have passed. Two fixes: agents are now told what they cannot do in this run ("report what you
found; do not describe such work as done"), which turned the false claim into an accurate refusal on
the identical input; and `--verify` adds a second agent that checks the report against the workspace.

The verifier's limits are known and not yet fixed. It produced a false DISPUTED on a true claim of
inability (it did not know which tools the reviewed agent had - now it is told), and a false
VERIFIED on a 19-file report containing a fabricated description of `workflows.py`, after sampling
3 of 19 claims. **A verdict without a coverage figure is not worth much.**

## Quickstart (Windows 10, PowerShell)

Keep the project on **C: (SSD)**, not D:: traces, venv and model loading are much faster.

```powershell
cd "C:\dev\AI development Learning\agentlab"
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1          # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -e ".[anthropic,dev]"
python -m pytest -q                   # 114 offline tests, $0

python -m agentlab doctor             # RAM, GPU, Ollama, API keys, caps

# 1. Free dry run (mock model, no API calls)
python -m agentlab --dry-run run coder "write hello.py that prints hello"

# 2. Free real run on Gemini's free tier (put GEMINI_API_KEY in .env)
python -m agentlab run coder "write hello.py that prints hello, run it"

# 3. Code Mode, context pruning, verification
python -m agentlab --approve-tools run coder_code "..." --verify
python -m agentlab --keep-last 3 --approve-tools run coder_code "review every .py file in ..."

# 4. Boundaries
python -m agentlab --mode readonly run coder "..."     # tier 0, no write/execute/external

# 5. Teams, evals, spending, models
python -m agentlab team research_team "summarise what MCP and A2A each do, with sources"
python -m agentlab eval evals\heavy_tasks.jsonl --approve-tools --pause 5
python -m agentlab cost
python list_models.py                  # confirms each provider's key, endpoint and catalogue
python -m agentlab unload              # frees VRAM a local model is still holding
```

### Keys

Every provider key lives **only** in this project's `.env`, never in the system environment.
`ANTHROPIC_API_KEY` set system-wide makes Claude Code bill the API instead of the Pro plan; check
with `/status` in Claude Code. `.env` is gitignored. One key per purpose, each separately revocable;
keep benchmark keys apart from working keys.

Card-free free tiers that work here: Google Gemini, Groq, NVIDIA NIM, Cloudflare Workers AI,
OpenRouter, Z.ai. Note that Gemini's free tier marks "used to improve our products" as yes, so no
private or work data goes through it.

## Roles and modes

A `[roles.*]` block is a boundary written once - tier, tools, limits, prompt - that agents inherit
and may override key by key. A `[modes.*]` block tightens every agent at once and **can only
tighten**: `max_tier` lowers but never raises, a mode's `tools` list is applied as an intersection,
and `deny_risks` removes matching tools from the registry entirely rather than blocking them at call
time. So a mode can be applied to an unfamiliar run without auditing each agent first - the worst
case is that it does less than expected, never more. `dynamic` is the default and applies nothing.
See `roles_example.toml`.

```powershell
python -m agentlab --mode readonly run coder "..."   # investigate without any chance of a write
python -m agentlab run coder "..."                   # back to dynamic
```

## Evals

Task files are JSONL. Check types: `answer_contains`, `answer_lacks`, `file_exists`, `file_absent`,
`file_contains`, `file_lacks`, and `any_of` / `all_of`, which take their own `checks` list and nest.

**Check the result, not the route.** `file_exists: squares.py` asks "did you write a script?", and
an agent that computed the same answer inside generated code without leaving a script behind fails a
task it actually completed - the eval scores the method. Where either route is acceptable, say so
with `any_of`.

Each task gets a fresh, empty workspace, which is load-bearing rather than tidiness: leftover files
have now produced three separate wrong results - an agent claiming a stale file as its own work, the
verifier misjudging that same file, and an eval check passing on it.

Free tiers rate-limit batches, so use `--pause 5` for eval runs. `--as-agent NAME` puts the same
tasks to a different agent without editing the task file.

## Running local models (RTX 2060 6 GB, 16 GB RAM)

`[machine]` in `agents.toml`:

| Setting | Value | Why |
| --- | --- | --- |
| `local_model` | `qwen3:4b` | ~3.5 GB at 8K context: fits 6 GB and claims tool support |
| `num_ctx` | 8192 | Enough for agent loops; 16384 needs about 1 GB more |
| `keep_alive` | 5m | Unloads 5 minutes after the last call |
| `think` | **true** | Denied its thinking channel, Qwen3 reasons in the content and never emits a tool call. Setting this to true fixed tool calling on the first try |
| `temperature` | 0.0 | Without it, two identical runs disagreed on 3 of 7 tasks |
| `local_max_tokens` | 4096 | At 2048 every local failure was a truncation, not a wrong answer |
| `min_free_ram_gb` | 4 | Warns before loading when RAM is low |
| `max_parallel` | 2 | One GPU: parallel local requests only queue and use more memory |

A finished local run keeps the model resident, so the next run can fail for lack of VRAM.
`python -m agentlab unload` frees it; `preflight` unloads other models, waits for VRAM, and skips the
memory check when the target model is already loaded. `OLLAMA_HOST` stays unset or localhost -
never `0.0.0.0`, the configuration behind roughly 300,000 internet-exposed Ollama instances.

## Costs

The Claude Pro plan covers the Claude app and Claude Code. **Agents call the API, billed separately
from prepaid Console credits.** Before a first paid run: buy a small amount of credit, leave
auto-reload **off**, and set a monthly spend limit on the key's workspace.

`[cost]` in `agents.toml`:

| Guard | Default | What happens |
| --- | --- | --- |
| Real-money banner | on | First paid call per model prints `REAL MONEY` with prices |
| Running total | every $0.05 | Prints this run's spend and today's total |
| Per-call approval | > $0.05 worst case | Asks `[y]es / [a]lways this session / [N]o` |
| Large prompt | > 50,000 tokens | Asks before sending |
| Price-tier jump | long-prompt tiers | Asks, because the call bills at a higher rate |
| Daily cap | $1.00 | Warns at 50% and 80%; hard stop at 100% |
| Monthly cap | $10.00 | Hard stop |
| Expensive models | Opus, Fable | Blocked unless `--allow-expensive` |
| Unpriced models | blocked | Can't spend what can't be tracked; add a `[prices]` row |
| Per-run budget | $0.25 agent, $1 team | Stops the run, alongside step, tool-call and time limits |
| Per-step tool calls | 100 in Code Mode | Catches a runaway loop inside generated code |

Prices live in `[prices]` in `agents.toml`, as `"model" = [input, output]` per million tokens -
`[0.0, 0.0]` for free tiers and local models. Alerts go to the terminal, `runs/alerts.log`, and
desktop notifications if `desktop_notifications = true`. Spending is recorded per day in
`runs/spend.json`.

Compare providers on **cost per passed task** from `agentlab eval`, not price per token. Token
reduction is not the same as cost reduction, and neither is the same as getting the work done -
the 19-file table above has all three moving in different directions.

## Layout

```
agentlab/
  agents.toml            agents, teams, roles, modes, budgets, prices, machine settings
  roles_example.toml     worked example of roles and modes
  security_probe.py      23 probes: leaks, false positives, errors
  check_workspace.py     score any directory against an eval task file (read-only)
  list_models.py         per-provider /v1/models check; --toml emits price rows
  agentlab/
    schema.py            neutral message types
    providers.py         Anthropic, OpenAI-compatible (OpenAI/Gemini/Groq/NVIDIA/Z.ai), Ollama, Mock
    tools.py             tool registry, risk levels, sandboxed built-in tools
    codemode.py          tools as a Python API, gated open, workspace chdir
    policy.py            autonomy tiers, approval gate, budgets, per-step caps
    costguard.py         spending alerts, approvals and caps
    sysguard.py          free RAM / GPU checks, wait_for_free_vram
    pricing.py           price table
    agent.py             the agent loop, stop kinds, context pruning
    orchestrator.py      delegate / delegate_parallel for teams
    workflows.py         chain, route, parallel, evaluator-optimizer
    tracing.py           JSONL traces and cost summaries
    evals.py             evaluation runner and checks
    lab.py               builds everything from agents.toml; roles, modes, verifier
    cli.py               command line
    mcp_tools.py         MCP servers in the same registry
  evals/                 starter, coder and heavy task files
  examples/model_race.py race several provider:model pairs over one eval file
  tests/test_agentlab.py 114 offline tests
```

## Safety notes

- Tier 1 agents ask before writing, running code or fetching URLs. Read what they want to do.
- `--approve-tools` skips those questions. Use it only in a throwaway workspace.
- Fetched pages and worker replies are wrapped as untrusted data. That reduces prompt injection; it
  does not eliminate it.
- The policy gate does not contain arbitrary code. See the security section above before pointing
  this at anything you care about.
- A `done` status means the loop ended cleanly, not that the work is right. `truncated`,
  `no_answer`, `budget_exceeded` and `stopped` are separate statuses for exactly that reason - all
  four used to report `done`.
