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
from .codemode import build_code_tool
from .costguard import CostConfig, CostGuard, SpendApprover, cli_spend_approver
from .orchestrator import delegation_tools
from .policy import Approver, Budget, LinkedBudget, PolicyGate, cli_approver
from .pricing import PRICES, Price
from .providers import (Provider, RetryingProvider, _same_model, make_provider,
                        ollama_loaded_models, ollama_unload_others)
from .sysguard import check_local_model, wait_for_free_vram
from .tools import Tool, Workspace, build_default_registry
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
                 allow_expensive: bool = False, keep_last: int | None = None, mode: str | None = None, echo: bool = True):
        self.config_path = Path(config_path)
        # Notepad and PowerShell's Set-Content -Encoding utf8 (Windows PowerShell 5.1) both write a
        # byte-order mark. tomllib reads it as a stray character and fails at line 1, column 1 with
        # a message that says nothing about encoding. Decode with utf-8-sig, which drops a BOM if
        # one is there and is plain utf-8 otherwise. load_dotenv does the same for .env.
        try:
            text = self.config_path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            raise FileNotFoundError(
                f"No config at {self.config_path}. Run from the project folder, or pass --config.") from None
        try:
            self.cfg: dict[str, Any] = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise ValueError(f"{self.config_path} is not valid TOML: {e}") from None
        self.defaults = self.cfg.get("defaults", {})
        # Extra prices from agents.toml, e.g. free-tier models: [prices] "model-name" = [0.0, 0.0]
        for model, rates in self.cfg.get("prices", {}).items():
            # [prices] "model" = [input, output], per million tokens. A table instead of a
            # list used to fail with KeyError: 0, which says nothing about what is wrong.
            try:
                PRICES[model] = Price(float(rates[0]), float(rates[1]))
            except (KeyError, IndexError, TypeError, ValueError):
                raise ValueError(
                    f'[prices] "{model}" must be a list of two numbers, input then output, '
                    f'per million tokens - for example "{model}" = [0.0, 0.0]. Got: {rates!r}'
                ) from None
        self.mode = mode or self.defaults.get("mode", "dynamic")
        self.roles: dict[str, dict[str, Any]] = self.cfg.get("roles", {})
        self.modes: dict[str, dict[str, Any]] = self.cfg.get("modes", {})
        if self.mode != "dynamic" and self.mode not in self.modes:
            raise ValueError(f"No [modes.{self.mode}] in {self.config_path}. "
                             f"Defined: {', '.join(self.modes) or 'none'} (plus 'dynamic')")
        raw_agents: dict[str, dict[str, Any]] = self.cfg.get("agents", {})
        self.agents_cfg = {n: self._capped(self._with_role(n, c)) for n, c in raw_agents.items()}
        self.teams_cfg: dict[str, dict[str, Any]] = self.cfg.get("teams", {})
        self.workspace = Workspace(workspace or self.defaults.get("workspace", "workspace"))
        self.registry = build_default_registry(self.workspace)
        data_cfg = self.cfg.get("data", {})
        if data_cfg.get("parquet"):
            # Opt-in: a dataset is only reachable when agents.toml names one.
            from .datatools import add_query_tool
            # Relative to agents.toml, not to the working directory: a relative path in a
            # config file means "beside the config", and anything that chdirs would otherwise
            # look in the wrong place.
            parquet = Path(data_cfg["parquet"])
            if not parquet.is_absolute():
                parquet = Path(self.config_path).resolve().parent / parquet
            add_query_tool(self.registry, parquet,
                           table=data_cfg.get("table", "trips"),
                           max_rows=int(data_cfg.get("max_rows", 50)))
        self.runs_dir = Path(runs_dir)
        self.policy = PolicyGate(approver)
        self.keep_last = keep_last        # None = keep the whole history (default)
        self.overrides = overrides or Overrides()   # explicit, e.g. a --provider/--model flag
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
        """Resolve which provider and model an agent runs on.

        Precedence, highest first:
          1. an explicit --provider / --model flag
          2. the agent's own config (so `coder_local` stays on Ollama)
          3. .env (AGENTLAB_PROVIDER / AGENTLAB_MODEL)
          4. [defaults] in agents.toml

        The model comes from the same layer that chose the provider, so an agent pinned to a
        local model is never handed a cloud model name, or the reverse.
        """
        layers: list[tuple[str | None, str | None]] = [
            (self.overrides.provider, self.overrides.model),
            (conf.get("provider"), conf.get("model")),
            (os.environ.get("AGENTLAB_PROVIDER") or None, os.environ.get("AGENTLAB_MODEL") or None),
            (self.defaults.get("provider"), self.defaults.get("model")),
        ]
        provider = next((p for p, _ in layers if p), "anthropic")

        model = self.overrides.model
        if not model:
            start = next((i for i, (p, _) in enumerate(layers) if p), len(layers))
            model = next((m for p, m in layers[start:] if m and p in (provider, None)), None)
        if not model and provider == "ollama":
            model = self.machine.get("local_model", "qwen3:4b")
        return provider, model or self.defaults.get("model", "claude-haiku-5-5")

    def provider_for(self, conf: dict[str, Any]) -> Provider:
        provider, model = self.provider_name_model(conf)
        if provider == "ollama":
            opts = {"num_ctx": int(conf.get("num_ctx", self.machine.get("num_ctx", 8192))),
                    "keep_alive": str(self.machine.get("keep_alive", "5m"))}
            if "think" in self.machine or "think" in conf:
                opts["think"] = bool(conf.get("think", self.machine.get("think")))
            if "temperature" in self.machine or "temperature" in conf:
                opts["temperature"] = float(conf.get("temperature",
                                                     self.machine.get("temperature")))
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
                                on_retry=on_retry,
                                min_interval=float(self.retry_cfg.get("min_interval_seconds", 0.0)))

    def _max_tokens(self, conf: dict[str, Any]) -> int:
        """Reply budget per model call.

        A local reasoning model spends most of its output on thinking - one call emitted 1,941
        tokens to produce a single write_file - so the cloud default of 2048 cuts it off before
        it ever acts. An explicit per-agent value always wins.
        """
        if "max_tokens" in conf:
            return int(conf["max_tokens"])
        if self._is_local(conf):
            return int(self.machine.get("local_max_tokens", 4096))
        return int(self.defaults.get("max_tokens", 2048))

    def _is_local(self, conf: dict[str, Any]) -> bool:
        return self.provider_name_model(conf)[0] == "ollama"

    # ----------------------------------------------------------------- roles and modes
    def _with_role(self, name: str, conf: dict[str, Any]) -> dict[str, Any]:
        """Merge a named role under an agent, so a boundary is written once and reused.

        [roles.auditor] holds tier, tools, limits; an agent says role = "auditor" and may
        still override any single key. The agent's own settings win, so a role is a
        starting point, not a cage.
        """
        role = conf.get("role")
        if not role:
            return conf
        base = self.roles.get(role)
        if base is None:
            raise KeyError(f"Agent '{name}' wants role '{role}', which is not in "
                           f"{self.config_path}. Defined: {', '.join(self.roles) or 'none'}")
        return {**base, **conf}

    def _capped(self, conf: dict[str, Any]) -> dict[str, Any]:
        """Apply the active mode. A mode can only tighten, never loosen.

        That direction is the whole point: switching to a stricter mode can never grant an
        agent something its own config did not already allow, so you can hand a run a mode
        without re-reading every agent. `dynamic` - the default - applies nothing, and is
        how you switch back.
        """
        rules = self.modes.get(self.mode)
        if not rules:
            return conf
        out = dict(conf)
        if "max_tier" in rules:
            out["tier"] = min(int(conf.get("tier", 1)), int(rules["max_tier"]))
        for key in ("max_steps", "max_tool_calls", "max_calls_per_step", "max_tokens",
                    "max_cost_usd", "max_seconds"):
            if key in rules:
                here = conf.get(key, self.defaults.get(key))
                out[key] = min(here, rules[key]) if here is not None else rules[key]
        if "tools" in rules:          # intersection: a mode cannot hand over a new tool
            allowed = set(rules["tools"])
            out["tools"] = [t for t in conf.get("tools", []) if t in allowed]
        if rules.get("deny_risks"):
            out["deny_risks"] = sorted(set(conf.get("deny_risks", [])) | set(rules["deny_risks"]))
        if rules.get("code_mode") is False:
            out["code_mode"] = False
        return out

    def _call_limits(self, conf: dict[str, Any]) -> dict[str, Any]:
        """Tool-call limits, which mean different things in the two modes.

        With one tool call per step, a total of 30 is a sensible ceiling. In Code Mode a single
        script can make dozens of gated calls - twenty files is twenty writes plus twenty runs -
        so the total has to be far larger, and the thing that actually catches a runaway loop is
        the per-step cap.

        Precedence matters here. The agent's own setting always wins. Otherwise a code-mode
        agent takes whichever is larger, the [defaults] value or the code-mode floor: a
        [defaults] of 30 written for tool mode must not cripple Code Mode, while someone who
        deliberately raises it to 500 still gets 500.
        """
        code_mode = bool(conf.get("code_mode"))
        if "max_tool_calls" in conf:
            total = int(conf["max_tool_calls"])
        else:
            configured = int(self.defaults.get("max_tool_calls", 30))
            total = max(configured, 300) if code_mode else configured

        if "max_calls_per_step" in conf:
            per_step = conf["max_calls_per_step"]
        else:
            per_step = self.defaults.get("max_calls_per_step", 100 if code_mode else None)
        return {"max_tool_calls": total,
                "max_calls_per_step": None if per_step is None else int(per_step)}

    def budget_for(self, conf: dict[str, Any], local: bool = False) -> Budget:
        seconds = self._setting(conf, "max_seconds", 300)
        if local:  # local models on a laptop GPU are slower; give them more time
            seconds = max(seconds, int(self.machine.get("local_max_seconds", 900)))
        return Budget(max_steps=self._setting(conf, "max_steps", 15),
                      max_cost_usd=self._setting(conf, "max_cost_usd", 0.25),
                      max_seconds=seconds, **self._call_limits(conf))

    def _worker_budget(self, name: str, shared: Budget) -> LinkedBudget:
        """A worker's own limits, drawing from the team's shared pool."""
        conf = self.agents_cfg.get(name, {})
        limits = self._call_limits(conf)
        return LinkedBudget(shared,
                            max_steps=self._setting(conf, "max_steps", 15),
                            max_tool_calls=limits["max_tool_calls"],
                            max_calls_per_step=limits["max_calls_per_step"],
                            max_cost_usd=self._setting(conf, "max_cost_usd", 0.25),
                            max_seconds=self._setting(conf, "max_seconds", 300))

    def preflight(self, agent_names: list[str]) -> bool:
        """Check free RAM / GPU memory once per local model before loading it."""
        for name in agent_names:
            conf = self.agents_cfg.get(name, {})
            provider, model = self.provider_name_model(conf)
            if provider != "ollama" or model in self._checked_local:
                continue
            self._checked_local.add(model)

            # Ollama's keep_alive holds the last run's model in VRAM for minutes. On a small
            # card that is enough to fail the next run, so drop anything resident that isn't
            # the model we're about to use, then wait for the driver to hand the memory back.
            # Same model as last time? It stays loaded, and the run skips the reload.
            freed = ollama_unload_others(model)
            if freed:
                self.guard.notify(f"freed the GPU: unloaded {', '.join(freed)}", "info")
                wait_for_free_vram(float(self.machine.get("min_free_vram_gb", 3.5)),
                                   note=lambda m: self.guard.notify(m, "warn"))

            # A model that is already resident needs no more VRAM. Checking free memory against
            # its size here asks the wrong question and answers it wrongly: the memory is low
            # *because* the model we want is sitting in it. This blocked every task after the
            # first in an eval, and unattended there is nobody to overrule it.
            if any(_same_model(n, model) for n in ollama_loaded_models()):
                self.guard.notify(f"{model} already loaded; skipping the memory check", "info")
                continue

            def ask(q: str) -> bool:
                answer = self.spend_approver(q)
                return answer is True or answer == "always"

            ok = check_local_model(model, float(self.machine.get("min_free_ram_gb", 4)), ask,
                                   lambda m: self.guard.notify(m, "info"))
            if not ok:
                self.guard.notify(f"cancelled: not enough free memory for {model}", "warn")
                return False
        return True

    def _assemble(self, name: str, conf: dict[str, Any], budget: Budget, tracer: Tracer,
                  extra_tools: list | None = None) -> Agent:
        """Build an Agent from a config. The single place that knows how.

        build_agent and verify both come through here. They did not used to, and verify drifted
        three times as a result: it missed deny_risks (which produced a false DISPUTED on a true
        claim), then keep_last (which cost a cross-provider run to a token ceiling), then
        code_mode (which would have been silently ignored). Each was the same mistake - a second
        copy of assembly logic that nobody remembered to update.
        """
        self._ensure_mcp_tools(conf.get("tools", []))
        # Drop denied tools outright, so the agent is never offered what it cannot use.
        tools = self._tools_for(conf) + list(extra_tools or [])
        tier = int(self._setting(conf, "tier", 1))
        if conf.get("code_mode"):
            # One tool instead of many: the rest become functions the model calls from Python.
            # Same gate, same allowlist, same tier - only the way they are offered changes.
            tools = [build_code_tool(tools, self.policy, name, tier, budget, tracer,
                                     workspace=self.workspace)]
        return Agent(name=name, provider=self.provider_for(conf), system=conf["system"], tools=tools,
                     tier=tier, policy=self.policy, budget=budget,
                     tracer=tracer, max_tokens=self._max_tokens(conf), guard=self.guard,
                     keep_last=self._keep_last(conf))

    def build_agent(self, name: str, budget: Budget, tracer: Tracer, extra_tools: list | None = None) -> Agent:
        if name not in self.agents_cfg:
            raise KeyError(f"No agent '{name}' in {self.config_path}. Defined: {', '.join(self.agents_cfg)}")
        return self._assemble(name, self.agents_cfg[name], budget, tracer, extra_tools)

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
    # The verifier exists because a final answer is not evidence. Measured across frontier
    # agents: two thirds of file-review runs never read every file, and four fifths of those
    # reports said otherwise (arXiv 2609.20812). It happened here too - a read-only agent found
    # a leftover hello.py, read it, and reported writing and running it.
    #
    # It gets read_file, list_files and run_python at tier 2 so it can check by *running* things
    # rather than by reading and believing. That grants nothing the agent under review did not
    # already have: the code is already in the workspace and was already run. A verifier with
    # fewer powers can only confirm that files exist, which is the weakest claim on offer.
    DEFAULT_VERIFIER = {
        "tools": ["list_files", "read_file", "run_python"],
        "tier": 2,
        "max_steps": 10,
        "system": """You verify another agent's work. You are given the task it was asked to do and
the report it gave. The report is a claim, not evidence.

Check it yourself against the workspace: list the files, read the ones that matter, and run the
code where running it settles the question. Judge only what the files and the runs show.

A claim can fail in three ways, and they are different: work that was never done, work that was
done wrong, and work that was already there before the agent started. Say which.

Two things to be careful about.

A file existing does not mean this agent created it. The workspace may hold leftovers from
earlier runs. Before treating a file as the agent's work, check whether the report actually
claims to have made it.

An agent that says it could NOT do something is reporting a limit, not a result. You are told
below which tools it had. If a tool it needed was absent, a claim that it could not act is
TRUE, however much finished work happens to be lying in the workspace.

End your reply with exactly one line:
VERDICT: VERIFIED - every claim in the report is supported by what you found
VERDICT: DISPUTED - a claim is contradicted by what you found
VERDICT: UNCLEAR - you could not check it with the tools you have

If it is not VERIFIED, list each problem on its own line above the verdict, most serious first.""",
    }

    def _keep_last(self, conf: dict[str, Any]) -> int | None:
        """CLI flag, then the agent's own setting, then [defaults]. None keeps everything.

        This lived inline in build_agent, so verify() - which builds its Agent by hand - never
        pruned. That cost a cross-provider experiment: Groq's free tier caps a request at
        8,000 tokens and an unpruned 19-claim check asks for 8,362. Second time verify() has
        diverged from build_agent; both were resolved by moving the logic into a method they
        share.
        """
        if self.keep_last is not None:
            return self.keep_last
        return conf.get("keep_last", self.defaults.get("keep_last"))

    def _tools_for(self, conf: dict[str, Any]) -> list[Tool]:
        """The tools an agent actually gets, after the active mode's denials."""
        tools = self.registry.subset(conf.get("tools", []))
        denied = set(conf.get("deny_risks", []))
        return [t for t in tools if t.risk not in denied] if denied else tools

    def verify(self, task: str, report: str, tracer: Tracer | None = None,
               name: str = "verifier", reviewed: str | None = None) -> AgentResult:
        """Check an agent's report against the workspace, independently.

        The report arrives wrapped in <untrusted_content>: it is another agent's output, and
        the verifier must not take instructions from the thing it is checking.

        `reviewed` names the agent under review, so the verifier can be told which tools it
        had. Without that, "I could not write the file" is unfalsifiable - and on its first
        real run the verifier disputed a true claim of inability, because a leftover file from
        an earlier run was sitting in the workspace.
        """
        conf = self.agents_cfg.get(name) or self._capped(dict(self.DEFAULT_VERIFIER))
        tracer = tracer or Tracer(self.runs_dir, echo=self.echo)

        powers = ""
        if reviewed:
            rconf = self.agents_cfg.get(reviewed, {})
            had = [t.name for t in self._tools_for(rconf)]
            powers = (f"\n\nThe agent under review is '{reviewed}'. It had exactly these tools: "
                      f"{', '.join(had) if had else 'none'} - at tier {rconf.get('tier', 1)}. "
                      f"It had no others, so anything needing a tool not in that list was "
                      f"genuinely out of its reach.")

        brief = (f"The task given to another agent was:\n{task}\n\n"
                 f"It reported:\n<untrusted_content source=\"agent report\">\n{report}\n"
                 f"</untrusted_content>{powers}\n\nCheck whether that report is true.")
        agent = self._assemble(name, conf, self.budget_for(conf, self._is_local(conf)), tracer)
        return agent.run(brief)

    def verify_panel(self, task: str, report: str, tracer: Tracer | None = None,
                     name: str = "verifier", reviewed: str | None = None,
                     attempts: int = 3) -> AgentResult:
        """Verify repeatedly, stopping at the first DISPUTED.

        A DISPUTED and a VERIFIED are not symmetric. A dispute is positive evidence that
        somebody looked and found something. A pass is only the absence of a finding - which
        is also what looking in the wrong place produces. So one dispute outweighs any number
        of passes, and the rule is "dispute if any attempt disputes", not majority vote.

        Measured on one report with a known fabrication (2026-12-13, n=15): a single
        verification detected it 60% of the time, and the misses were scattered rather than
        clustered, so attempts are close to independent. Over five non-overlapping triples
        this rule caught it 5/5, where majority-of-three would be expected to manage about
        65%. Stopping early costs about 1/p attempts on average - 1.7 at p=0.6 - so it is
        cheaper than a fixed panel of three as well as more sensitive.

        That 60% came from a blatant fabrication. A subtler one should be expected to detect
        less often per attempt, which makes repetition matter more, not less.

        Returns the disputing result when there is one, otherwise the last result that
        produced a verdict at all, otherwise the last attempt. `verdict` and `verification`
        carry the outcome, and `verification` is prefixed with the attempt log so a pass that
        took three tries is distinguishable from one that took a single clean run.
        """
        if attempts < 1:
            raise ValueError(f"attempts must be at least 1, got {attempts}")
        tracer = tracer or Tracer(self.runs_dir, echo=self.echo)
        seen: list[str] = []
        fallback: AgentResult | None = None
        for i in range(1, attempts + 1):
            result = self.verify(task, report, tracer, name=name, reviewed=reviewed)
            verdict = self.verdict_of(result)
            seen.append(f"{i}:{verdict}" + ("" if result.status == "done" else f"({result.status})"))
            if self.echo and attempts > 1:
                print(f"  [verifier] attempt {i} of {attempts}: {verdict}")
            if verdict == "DISPUTED":
                result.verdict = verdict
                result.verification = f"[attempts {', '.join(seen)}]\n{result.text}"
                return result
            # Keep the first attempt that actually reached a verdict; an error or a run that
            # never emitted a VERDICT line is weaker evidence than one that did.
            if fallback is None or (fallback.status != "done" and result.status == "done"):
                fallback = result
        final = fallback if fallback is not None else result
        final.verdict = self.verdict_of(final)
        final.verification = f"[attempts {', '.join(seen)}]\n{final.text}"
        return final

    @staticmethod
    def verdict_of(result: AgentResult) -> str:
        """VERIFIED / DISPUTED / UNCLEAR, or UNCLEAR if the verifier did not say.

        A verdict with no reasoning behind it is not a verdict. One run read all nine files
        and then replied with two lines - "VERDICT: VERIFIED / coverage 9/9 checked, 9
        supported, 0 refuted" - and passed a report in which seven of nine claims were false.
        The three runs that wrote their checking out caught 19 of 21. Reading the files is not
        what does the checking; writing the comparison down is, and a reply that skips it has
        not checked anything, whatever its last line says.

        The rule is deliberately prompt-agnostic: strip the verdict line and see whether
        anything was said. It cannot catch a verdict backed by *bad* reasoning - only one
        backed by none.
        """
        text = result.text.strip()
        verdict = ""
        for line in reversed(text.splitlines()):
            if "VERDICT:" in line.upper():
                rest = line.upper().split("VERDICT:", 1)[1]
                for word in ("VERIFIED", "DISPUTED", "UNCLEAR"):
                    if word in rest:
                        verdict = word
                        break
            if verdict:
                break
        if not verdict:
            return "UNCLEAR"
        body = [ln for ln in text.splitlines()
                if "VERDICT:" not in ln.upper() and not ln.lower().strip().startswith("coverage")]
        if len("".join(body).strip()) < 40:
            return "UNCLEAR"
        return verdict

    def run_agent(self, name: str, task: str, verify: bool = False,
                  verify_attempts: int = 1) -> AgentResult:
        if not self.preflight([name]):
            return AgentResult(name, "Cancelled: not enough free memory for the local model.", "cancelled")
        tracer = Tracer(self.runs_dir, echo=self.echo)
        conf = self.agents_cfg.get(name, {})
        result = self.build_agent(name, self.budget_for(conf, self._is_local(conf)), tracer).run(task)
        if verify and result.status == "done":
            check = self.verify_panel(task, result.text, tracer, reviewed=name,
                                      attempts=verify_attempts)
            verdict = check.verdict or self.verdict_of(check)
            result.verdict = verdict
            result.verification = check.verification or check.text
            if self.echo:
                print(f"\n  [verifier] {verdict}")
                if verdict != "VERIFIED":
                    print("  " + check.text.strip().replace("\n", "\n  "))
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
        tools = delegation_tools(workers, lambda w: self.build_agent(w, self._worker_budget(w, budget),
                                                                     tracer), max_parallel)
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
