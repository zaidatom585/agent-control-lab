"""Command line: python -m agentlab <command> ..."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

from .evals import print_report, run_evals
from .lab import Lab, Overrides, load_dotenv
from .policy import allow_all, cli_approver, deny_all
from .tracing import summarize_runs


def _lab(args, workspace=None, unattended=False) -> Lab:
    if args.dry_run:
        overrides = Overrides(provider="mock", model="mock")
    elif args.local:
        overrides = Overrides(provider="ollama", model=args.model)  # model None = [machine].local_model
    else:
        # Only real flags go here. Overrides is the top precedence layer, so folding .env into it
        # would let a global default beat an agent's own provider (which is how coder_local
        # silently ran on Gemini). Lab reads AGENTLAB_PROVIDER / AGENTLAB_MODEL at the .env layer,
        # below the agent's config, which is where they belong.
        overrides = Overrides(provider=args.provider or None, model=args.model or None)
    if unattended:
        tool_approver = allow_all if args.approve_tools else deny_all
        spend_approver = (lambda q: True) if args.approve_spend else (lambda q: False)
    else:
        tool_approver = allow_all if args.approve_tools else cli_approver
        spend_approver = (lambda q: True) if args.approve_spend else None
    kwargs = {}
    if spend_approver is not None:
        kwargs["spend_approver"] = spend_approver
    return Lab(args.config, workspace=workspace, approver=tool_approver, overrides=overrides,
               allow_expensive=args.allow_expensive, keep_last=args.keep_last, mode=args.mode,
                   echo=not args.quiet, **kwargs)


def main(argv: list[str] | None = None) -> int:
    # Windows consoles can choke on characters from web pages; never crash on printing.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    load_dotenv()
    p = argparse.ArgumentParser(prog="agentlab", description="Personal multi-agent lab")
    p.add_argument("--config", default="agents.toml")
    p.add_argument("--provider", help="override provider for every agent (anthropic, openai, gemini, ollama, mock)")
    p.add_argument("--model", help="override model for every agent")
    p.add_argument("--dry-run", action="store_true", help="use the free mock provider (no API calls)")
    p.add_argument("--local", action="store_true",
                   help="run every agent on your local GPU via Ollama ($0); model from [machine].local_model")
    p.add_argument("--allow-expensive", action="store_true", help="permit models on the expensive list")
    p.add_argument("--approve-tools", action="store_true", help="auto-approve tool calls that would ask (careful)")
    p.add_argument("--approve-spend", action="store_true", help="auto-approve cost-guard prompts (caps still apply)")
    p.add_argument("--mode", metavar="NAME",
                   help="apply a [modes.NAME] boundary set; 'dynamic' (the default) applies none")
    p.add_argument("--keep-last", type=int, metavar="N",
                   help="mask tool output older than the last N model turns (errors are kept)")
    p.add_argument("--quiet", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run one agent")
    r.add_argument("agent")
    r.add_argument("task")
    r.add_argument("--verify", action="store_true",
                   help="have a second agent check the result against the workspace")
    r.add_argument("--verify-attempts", type=int, default=1, metavar="N",
                   help="verify up to N times, stopping at the first DISPUTED (default 1). "
                        "One verification caught a known fabrication 60%% of the time; three "
                        "attempts under this rule caught it 5/5, at about 1.7 attempts on "
                        "average because it stops early")
    t = sub.add_parser("team", help="run a team (lead + workers)")
    t.add_argument("team")
    t.add_argument("task")
    e = sub.add_parser("eval", help="run an evaluation task file")
    e.add_argument("file")
    e.add_argument("--agent", help="only tasks for this agent")
    e.add_argument("--as-agent", help="run every task on this agent instead of the one in the file")
    e.add_argument("--pause", type=float, default=5.0,
                   help="seconds to wait between tasks (default 5; free tiers limit requests per minute)")
    sub.add_parser("unload", help="free the GPU: drop every model Ollama is holding in memory")
    sub.add_parser("cost", help="spending so far (traces + ledger)")
    sub.add_parser("agents", help="list agents, teams and tools")
    sub.add_parser("doctor", help="check this machine: RAM, GPU, Ollama, API key")

    args = p.parse_args(argv)

    if args.cmd in ("run", "team"):
        lab = _lab(args)
        res = (lab.run_agent(args.agent, args.task, verify=getattr(args, "verify", False),
                             verify_attempts=getattr(args, "verify_attempts", 1))
               if args.cmd == "run" else lab.run_team(args.team, args.task))
        print(f"\n=== {res.agent} ({res.status}) ===\n{res.text}")
        return 0 if res.status == "done" else 1
    if args.cmd == "eval":
        report = run_evals(args.file, lambda ws: _lab(args, workspace=ws, unattended=True), args.agent,
                           pause_seconds=args.pause, as_agent=args.as_agent)
        print_report(report)
        return 0
    if args.cmd == "unload":
        from .providers import ollama_unload_all
        from .sysguard import memory_info
        before = memory_info().vram_free_gb
        dropped = ollama_unload_all()
        if not dropped:
            print("Nothing loaded (or Ollama isn't running).")
            return 0
        time.sleep(2)  # the driver takes a moment to hand the memory back
        after = memory_info().vram_free_gb
        freed = "" if None in (before, after) else f"; GPU free {before:.1f} -> {after:.1f} GB"
        print(f"Unloaded: {', '.join(dropped)}{freed}")
        return 0
    if args.cmd == "cost":
        lab = Lab(args.config, echo=False)
        print(json.dumps(summarize_runs(lab.runs_dir), indent=2))
        print(lab.guard.run_summary().split(" | ", 1)[1])
        return 0
    if args.cmd == "doctor":
        return _doctor(args)
    if args.cmd == "agents":
        lab = Lab(args.config, echo=False)
        for name, c in lab.agents_cfg.items():
            print(f"agent {name:<12} tier {c.get('tier', lab.defaults.get('tier', 1))}  "
                  f"{c.get('model', lab.defaults.get('model'))}  tools: {', '.join(c.get('tools', []))}")
        for name, c in lab.teams_cfg.items():
            print(f"team  {name:<12} lead {c['lead']}  workers: {', '.join(c['workers'])}")
        print(f"tools: {', '.join(lab.registry.names())}")
        return 0
    return 1


def _doctor(args) -> int:
    import urllib.request
    from .sysguard import memory_info
    lab = Lab(args.config, echo=False)
    m = memory_info()
    fmt = lambda v: f"{v:.1f} GB" if v is not None else "unknown"
    print(f"RAM free {fmt(m.ram_free_gb)} of {fmt(m.ram_total_gb)} "
          f"(local models want {lab.machine.get('min_free_ram_gb', 4)}+ GB free)")
    print(f"GPU free {fmt(m.vram_free_gb)} of {fmt(m.vram_total_gb)}"
          + ("" if m.vram_total_gb is not None else "  (nvidia-smi not found)"))
    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
    host = host if host.startswith("http") else "http://" + host
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=3) as r:  # noqa: S310
            models = [x["name"] for x in json.loads(r.read())["models"]]
        print(f"Ollama running; models: {', '.join(models) or 'none (run: ollama pull qwen3:4b)'}")
    except Exception:
        print("Ollama not reachable (install from ollama.com, then: ollama pull qwen3:4b)")
    for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"):
        print(f"{name}: " + ("set" if os.environ.get(name) else "not set"))
    prov, model = os.environ.get("AGENTLAB_PROVIDER"), os.environ.get("AGENTLAB_MODEL")
    print(f"Default provider: {prov or 'from agents.toml'}" + (f", model {model}" if model else ""))
    if model:
        from .pricing import get_price
        price = get_price(model)
        print(f"Price for {model}: " + (f"${price.input}/${price.output} per M" if price else
                                         "MISSING - add it under [prices] in agents.toml or runs will be blocked"))
    print(f"Cost caps: {lab.guard.run_summary().split(' | ', 1)[1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
