"""Lab: loads agents.toml and builds agents, teams and workflow LLMs with all controls attached."""

from __future__ import annotations

import os
import sys

if sys.version_info >= (3, 11):
    import tomllib
else:  # Python 3.9-3.10
    import tomli as tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .agent import Agent, AgentResult
from .costguard import CostConfig, CostGuard, SpendApprover, cli_spend_approver
from .orchestrator import delegation_tools
from .policy import Approver, Budget, PolicyGate, cli_approver
from .pricing import PRICES, Price
from .providers import Provider, RetryingProvider, make_provider
from .sysguard import check_local_model
from .tools import Workspace, build_default_registry
from .tracing import Tracer
from .workflows import LLM


def load_dotenv(path: str | Path = ".env") -> None:
    """Minimal .env loader (KEY=value lines). Keys stay inside this process only."""
    p = Path(path)
    if not p.exists() and Path(f"{path}.txt").exists():  # Notepad often saves ".env.txt"
        p = Path(f"{path}.txt")
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[7:]
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass
class Overrides:
    """Command-line overrides, e.g. run every agent on another provider for a comparison."""
    provider: str | None = None
    model: str | None = None


class Lab:
    def __init__(self, config_path: str | Path = "agents.toml", workspace: str | Path | None = None,
                 runs_dir: str | Path = "runs", approver: Approver = cli_approver,
                 spend_approver: SpendApprover = cli_spend_approver, overrides: Overrides | None = None,
                 allow_expensive: bool = False, echo: bool = True):
        self.config_path = Path(config_path)
        with self.config_path.open("rb") as f:
            self.cfg: dict[str, Any] = tomllib.load(f)
        self.defaults = self.cfg.get("defaults", {})
        # Extra prices from agents.toml, e.g. free-tier models: [prices] "model-name" = [0.0, 0.0]
        for model, rates in self.cfg.get("prices", {}).items():
            PRICES[model] = Price(float(rates[0]), float(rates[1]))
        self.agents_cfg: dict[str, dict[str, Any]] = self.cfg.get("agents", {})
        self.teams_cfg: dict[str, dict[str, Any]] = self.cfg.get("teams", {})
        self.workspace = Workspace(workspace or self.defaults.get("workspace", "workspace"))
        self.registry = build_default_registry(self.workspace)
        self.runs_dir = Path(runs_dir)
        self.policy = PolicyGate(approver)
        self.overrides = overrides or Overrides()
        self.echo = echo
        cost_cfg = CostConfig.from_dict(self.cfg.get("cost", {}))
        cost_cfg.allow_expensive = allow_expensive or cost_cfg.allow_expensive
        self.guard = CostGuard(cost_cfg, runs_dir=self.runs_dir, approver=spend_approver, echo=echo)
        self.spend_approver = spend_approver
        self.machine: dict[str, Any] = self.cfg.get("machine", {})
        self.retry_cfg: dict[str, Any] = self.cfg.get("retry", {})
        self.mcp_cfg: dict[str, dict[str, Any]] = self.cfg.get("mcp_servers", {})
        self.mcp_connections: dict[str, Any] = {}
        self._checked_local: set[str] = set()

    # ------------------------------------------------------------------ builders
    def _setting(self, conf: dict[str, Any], key: str, fallback: Any = None) -> Any:
        return conf.get(key, self.defaults.get(key, fallback))

    def provider_name_model(self, conf: dict[str, Any]) -> tuple[str, str]:
        provider = self.overrides.provider or self._setting(conf, "provider", "anthropic")
        if provider == "ollama":
            agent_model = conf.get("model") if conf.get("provider") == "ollama" else None
            model = self.overrides.model or agent_model or self.machine.get("local_model", "qwen3:4b")
        else:
            model = self.overrides.model or self._setting(conf, "model", "claude-haiku-5-5")
        return provider, model

    def provider_for(self, conf: dict[str, Any]) -> Provider:
        provider, model = self.provider_name_model(conf)
        if provider == "ollama":
            opts = {"num_ctx": int(conf.get("num_ctx", self.machine.get("num_ctx", 8192))),
                    "keep_alive": str(self.machine.get("keep_alive", "5m"))}
            if "think" in self.machine or "think" in conf:
                opts["think"] = bool(conf.get("think", self.machine.get("think")))
            inner = make_provider(provider, model, **opts)
        else:
            inner = make_provider(provider, model)
        attempts = int(self.retry_cfg.get("max_attempts", 4))
        if attempts <= 1:
            return inner

        def on_retry(attempt: int, wait: float, error: Exception) -> None:
            self.guard.notify(f"{model}: {type(error).__name__} ({error}). Retry {attempt} in "
                              f"{wait:.0f}s.", "warn")

        return RetryingProvider(inner, max_attempts=attempts,
                                base_delay=float(self.retry_cfg.get("base_delay_seconds", 2.0)),
                                max_delay=float(self.retry_cfg.get("max_delay_seconds", 60.0)),
                                on_retry=on_retry)

    def _is_local(self, conf: dict[str, Any]) -> bool:
        return self.provider_name_model(conf)[0] == "ollama"

    def budget_for(self, conf: dict[str, Any], local: bool = False) -> Budget:
        seconds = self._setting(conf, "max_seconds", 300)
        if local:  # local models on a laptop GPU are slower; give them more time
            seconds = max(seconds, int(self.machine.get("local_max_seconds", 900)))
        return Budget(max_steps=self._setting(conf, "max_steps", 15),
                      max_tool_calls=self._setting(conf, "max_tool_calls", 30),
                      max_cost_usd=self._setting(conf, "max_cost_usd", 0.25),
                      max_seconds=seconds)

    def preflight(self, agent_names: list[str]) -> bool:
        """Check free RAM / GPU memory once per local model before loading it."""
        for name in agent_names:
            conf = self.agents_cfg.get(name, {})
            provider, model = self.provider_name_model(conf)
            if provider != "ollama" or model in self._checked_local:
                continue
            self._checked_local.add(model)

            def ask(q: str) -> bool:
                answer = self.spend_approver(q)
                return answer is True or answer == "always"

            ok = check_local_model(model, float(self.machine.get("min_free_ram_gb", 4)), ask,
                                   lambda m: self.guard.notify(m, "info"))
            if not ok:
                self.guard.notify(f"cancelled: not enough free memory for {model}", "warn")
                return False
        return True

    def build_agent(self, name: str, budget: Budget, tracer: Tracer, extra_tools: list | None = None) -> Agent:
        if name not in self.agents_cfg:
            raise KeyError(f"No agent '{name}' in {self.config_path}. Defined: {', '.join(self.agents_cfg)}")
        conf = self.agents_cfg[name]
        self._ensure_mcp_tools(conf.get("tools", []))
        tools = self.registry.subset(conf.get("tools", [])) + list(extra_tools or [])
        return Agent(name=name, provider=self.provider_for(conf), system=conf["system"], tools=tools,
                     tier=int(self._setting(conf, "tier", 1)), policy=self.policy, budget=budget,
                     tracer=tracer, max_tokens=int(self._setting(conf, "max_tokens", 2048)), guard=self.guard)

    def _ensure_mcp_tools(self, tool_names: list[str]) -> None:
        """Start any MCP server whose tools an agent uses (once), registering its tools."""
        for server, scfg in self.mcp_cfg.items():
            if server in self.mcp_connections or not any(t.startswith(f"{server}_") for t in tool_names):
                continue
            from .mcp_tools import register_mcp_server
            base = self.config_path.resolve().parent
            env = {k: str(v).replace("{workspace}", str(self.workspace.root)) for k, v in scfg.get("env", {}).items()}
            conn, names = register_mcp_server(
                self.registry, server, list(scfg["command"]), risks=dict(scfg.get("risks", {})),
                default_risk=scfg.get("default_risk", "external"), cwd=base, env=env)
            self.mcp_connections[server] = conn
            if self.echo:
                print(f"  [mcp] started '{server}': {', '.join(names)}")

    # ------------------------------------------------------------------ runners
    def run_agent(self, name: str, task: str) -> AgentResult:
        if not self.preflight([name]):
            return AgentResult(name, "Cancelled: not enough free memory for the local model.", "cancelled")
        tracer = Tracer(self.runs_dir, echo=self.echo)
        conf = self.agents_cfg.get(name, {})
        result = self.build_agent(name, self.budget_for(conf, self._is_local(conf)), tracer).run(task)
        self._footer(tracer)
        return result

    def run_team(self, team: str, task: str) -> AgentResult:
        if team not in self.teams_cfg:
            raise KeyError(f"No team '{team}'. Defined: {', '.join(self.teams_cfg)}")
        tconf = self.teams_cfg[team]
        workers = list(tconf["workers"])
        if not self.preflight([tconf["lead"], *workers]):
            return AgentResult(tconf["lead"], "Cancelled: not enough free memory for the local model.", "cancelled")
        tracer = Tracer(self.runs_dir, echo=self.echo)
        any_local = any(self._is_local(self.agents_cfg.get(n, {})) for n in [tconf["lead"], *workers])
        budget = self.budget_for(tconf, any_local)  # one budget shared by lead and all workers
        # One GPU: local workers run one at a time (parallel requests just queue and use more memory).
        max_parallel = 1 if any_local else int(self.machine.get("max_parallel", 2))
        tools = delegation_tools(workers, lambda w: self.build_agent(w, budget, tracer), max_parallel)
        lead = self.build_agent(tconf["lead"], budget, tracer, extra_tools=tools)
        result = lead.run(task)
        self._footer(tracer)
        return result

    def workflow_llm(self, agent_name: str | None = None, name: str = "workflow") -> tuple[LLM, Tracer]:
        conf = self.agents_cfg.get(agent_name or "", {})
        tracer = Tracer(self.runs_dir, echo=self.echo)
        return LLM(self.provider_for(conf), tracer, self.budget_for(conf), name=name, guard=self.guard), tracer

    def _footer(self, tracer: Tracer) -> None:
        if self.echo:
            print(f"  trace: {tracer.path}\n  {self.guard.run_summary()}")
