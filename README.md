# AgentLab

A small, readable multi-agent platform for learning agent orchestration, control and cost discipline.
Claude-first; OpenAI, Gemini and local Ollama models plug in through one config line.

- **Agents and teams** defined in `agents.toml` (no code changes to add one)
- **Policy gate**: autonomy tiers, tool allowlists, your y/n approval for risky actions
- **Cost guard**: real-money alerts, approval for expensive or large calls, daily and monthly caps
- **Sandbox**: file tools confined to `workspace/`; scripts run with a timeout and without API keys
- **Tracing**: every model call, tool call, decision and cost in `runs/*.jsonl`
- **Evals**: pass rate, cost per task and time, so provider comparisons are fair

## Quickstart (Windows 10, PowerShell)

Keep the project on **C: (your SSD)**, not D: (the hard drive): traces, venv and model loading are much faster.

```powershell
cd C:\dev\agentlab                                   # unzip here
py -m venv .venv
.\.venv\Scripts\Activate.ps1                         # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -e ".[anthropic,dev]"
pytest -q                                              # 26 offline tests, $0

python -m agentlab doctor                              # checks RAM, GPU, Ollama, API key, caps

# 1. Free dry run (mock model, no API calls)
python -m agentlab --dry-run run coder "write hello.py that prints hello"

# 2. Free real run on your RTX 2060 (install Ollama from ollama.com first)
ollama pull qwen3:4b
python -m agentlab run coder_local "write hello.py that prints hello, run it"
python -m agentlab --local run coder "same task, any agent, on the local model"

# 3. Paid run on Claude Haiku 5.5 (about $0.001-0.01)
copy .env.example .env                                 # paste ANTHROPIC_API_KEY into .env
python -m agentlab run coder "write hello.py that prints hello, run it"

# 4. Teams, evals, spending
python -m agentlab team research_team "summarise what MCP and A2A each do, with sources"
python -m agentlab eval evals\starter_tasks.jsonl --approve-tools
python -m agentlab cost
```

## Running on your laptop (RTX 2060 6 GB, 16 GB RAM)

AgentLab is tuned for this machine in the `[machine]` section of `agents.toml`:

| Setting | Value | Why |
| --- | --- | --- |
| `local_model` | `qwen3:4b` | About 3.5 GB with an 8K context: fits the 6 GB GPU and supports tool calling |
| `num_ctx` | 8192 | Enough for agent loops; 16384 needs about 1 GB more GPU memory |
| `keep_alive` | 5m | Model unloads 5 minutes after the last call, giving RAM and GPU back to Windows |
| `think` | false | Qwen3's thinking mode is slow on a laptop GPU; turn on for hard tasks |
| `min_free_ram_gb` | 4 | Warns before loading a local model when RAM is low |
| local teams | 1 worker at a time | One GPU: parallel local requests only queue and use more memory |
| `local_max_seconds` | 900 | Local runs are slower than the API |

**Before a local session:** close browsers, Spotify, WhatsApp, games and anything else heavy.
Your laptop already uses about 9 GB of RAM when idle, and the model plus Python needs about 4 GB more.
Run `python -m agentlab doctor` to see free RAM and GPU memory. Keep the 16-32 GB page file on C:
you set up earlier; it stops crashes if memory runs out.

**Which model for what**

| Model | Size | Use for |
| --- | --- | --- |
| `qwen3:4b` (default) | ~3.5 GB | Agent loops with tools; best fit for 6 GB |
| `qwen2.5-coder:3b` | ~2.7 GB | Quick coding tasks |
| `qwen3:8b` | ~6 GB | Better answers, but spills past 6 GB onto the CPU: noticeably slower |
| Claude Haiku 5.5 (API) | cloud | When local results aren't good enough; still cheap |
| Claude Sonnet 5.5 (API) | cloud | Team lead, hard coding tasks, final evals |

**How to split the work to save money:** develop and debug on `--local` (free), check behaviour
on Haiku (cents), and use Sonnet only for the lead agent and final comparisons. Small local models
make more tool-calling mistakes; that's useful to see, because it's exactly what evals measure.

## Keeping costs low (read this first)

Your Claude Pro plan covers the Claude app and Claude Code (use them to read, write and debug
AgentLab). **The agents themselves call the API, which is billed separately from prepaid Console
credits.** AgentLab's own guard plus two Console settings keep that small:

**In the Claude Console (do this before your first real run)**
1. Buy a small amount of credit (e.g. $10) and **leave auto-reload off**.
2. Set a monthly spend limit for your API key's workspace.
3. Keep `ANTHROPIC_API_KEY` only in this project's `.env`, never in your system environment;
   otherwise Claude Code will bill the API instead of your Pro plan. Check with `/status` in Claude Code.

**Built into AgentLab** (`[cost]` in `agents.toml`)

| Guard | Default | What happens |
| --- | --- | --- |
| Real-money banner | on | First paid call per model in a run prints `REAL MONEY` with the model's prices |
| Running total | every $0.05 | Prints how much this run has spent and today's total |
| Per-call approval | > $0.05 worst case | Asks `[y]es / [a]lways this session / [N]o` before the call |
| Large prompt | > 50,000 tokens | Asks before sending |
| Price-tier jump | Haiku 5.5 > 100K tokens | Asks, because that call is billed at 5x |
| Large reply | > 8,000 tokens | Warns after the call |
| Daily cap | $1.00 | Warns at 50% and 80%; hard stop at 100% |
| Monthly cap | $10.00 | Hard stop |
| Expensive models | Opus, Fable | Blocked unless `--allow-expensive` |
| Unpriced models | blocked | Can't spend what can't be tracked; add a price to `pricing.py` (0 for local) |
| Per-run budget | $0.25 agent, $1 team | Stops the run (plus step, tool-call and time limits) |

Alerts go to the terminal (with a bell), to `runs/alerts.log`, and to desktop notifications if you
set `desktop_notifications = true`. Spending is recorded per day in `runs/spend.json`.

More savings:
- Use `--dry-run` while you change code; switch to a real model only to test behaviour.
- Haiku 5.5 is the default for every worker; only `lead` uses Sonnet 5.5.
- Prompt caching is on for Claude (repeated system prompts bill at the cache-read rate).
- Compare providers on **cost per passed task** from `agentlab eval`, not price per token.
- Local models on your RTX 2060 (`--local`) and Gemini's free tier cost $0: use them for heavy debugging loops.

## Layout

```
agentlab/
  agents.toml          agents, teams, budgets, cost guard settings
  agentlab/
    schema.py          neutral message types
    providers.py       Anthropic, OpenAI-compatible (OpenAI/Gemini/Ollama), Mock
    tools.py           tool registry, risk levels, sandboxed built-in tools
    policy.py          autonomy tiers, approval gate, budgets
    costguard.py       spending alerts, approvals and caps
    sysguard.py        free RAM / GPU checks before loading local models
    pricing.py         price table (update when prices change)
    agent.py           the agent loop
    orchestrator.py    delegate / delegate_parallel for teams
    workflows.py       chain, route, parallel, evaluator-optimizer
    tracing.py         JSONL traces and cost summaries
    evals.py           evaluation runner
    lab.py             builds everything from agents.toml
    cli.py             command line
    mcp_tools.py       phase 3 exercise: MCP tools in the same registry
  evals/starter_tasks.jsonl
  tests/test_agentlab.py
```

## Comparing providers

```toml
# agents.toml
[agents.coder_gemini]
provider = "gemini"
model = "gemini-..."      # add its price to agentlab/pricing.py first
tools = ["list_files", "read_file", "write_file", "run_python"]
system = "...same as coder..."
```

Or override everything for one run: `python -m agentlab --local --model qwen2.5-coder:3b run coder "..."`
(any new local model needs a `Price(0.0, 0.0)` line in `pricing.py`).

## Safety notes

- Tier 1 agents ask before writing, running code or fetching URLs. Read what they want to do.
- `--approve-tools` skips those questions; use it only for evals in a throwaway workspace.
- Fetched pages and worker replies are labelled as untrusted data, which reduces prompt
  injection but does not eliminate it. Keep approvals on for anything that matters.
