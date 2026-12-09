"""Cost guard: keeps spending small and tells you whenever real money or large token counts are involved.

Checks BEFORE every model call:
  1. Model must have a known price (unpriced models are blocked, so nothing is spent untracked).
  2. Expensive models (Opus, Fable, ...) are blocked unless you pass --allow-expensive.
  3. Daily and monthly spending caps (tracked across all runs in runs/spend.json).
  4. The estimated worst-case cost of the call; above `confirm_call_usd` you must approve it.
  5. Large prompts: above `large_input_tokens` you must approve; prompts that would cross a
     model's long-prompt price tier (e.g. Haiku 5.5 above 100K tokens = 5x price) are flagged.

Notifications AFTER calls:
  - The first paid call of each run prints a "real money" banner with the model's prices.
  - A running total is announced every `alert_every_usd`.
  - Warnings at 50% / 80% / 100% of the daily cap.
  - Every alert goes to the terminal (with a bell), to runs/alerts.log, and optionally
    to a desktop notification.
"""

from __future__ import annotations

import datetime as dt
import json
import platform
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .pricing import Price, cost_usd, estimate_tokens, get_price
from .schema import Message, Usage


class SpendRefused(Exception):
    """Raised before a model call that the cost guard did not allow."""


@dataclass
class CostConfig:
    daily_cap_usd: float = 1.00
    monthly_cap_usd: float = 10.00
    confirm_call_usd: float = 0.05          # ask before any single call that could cost more
    large_input_tokens: int = 50_000         # ask before sending a prompt this big
    large_output_tokens: int = 8_000         # warn if a reply is this big
    alert_every_usd: float = 0.05            # announce the running total at each step
    expensive_models: list[str] = field(default_factory=lambda: ["claude-opus-5-5", "claude-fable-5-2"])
    allow_expensive: bool = False
    block_unpriced_models: bool = True
    desktop_notifications: bool = False

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "CostConfig":
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**known)


# (question) -> True to allow once, "always" to allow this kind of call for the rest of the
# session, False to refuse. Separate from the tool approver so evals can deny spend by default.
SpendApprover = Callable[[str], "bool | str"]


def cli_spend_approver(question: str) -> bool | str:
    answer = input(f"\a\n[cost] {question} Continue? [y]es / [a]lways this session / [N]o ").strip().lower()
    if answer in {"a", "always"}:
        return "always"
    return answer in {"y", "yes"}


class CostGuard:
    def __init__(self, config: CostConfig, runs_dir: str | Path = "runs",
                 approver: SpendApprover = cli_spend_approver, echo: bool = True):
        self.cfg = config
        self.runs_dir = Path(runs_dir).resolve()   # see Tracer: never depend on cwd
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.ledger_path = self.runs_dir / "spend.json"
        self.alert_path = self.runs_dir / "alerts.log"
        self.approver = approver
        self.echo = echo
        self._lock = threading.RLock()
        self._run_spend = 0.0
        self._next_alert = config.alert_every_usd
        self._paid_banner_shown: set[str] = set()
        self._cap_warnings_sent: set[str] = set()
        self._always: set[tuple[str, str, str]] = set()  # (kind, agent, model) approved for the session

    # ------------------------------------------------------------------ ledger
    def _load(self) -> dict[str, float]:
        if self.ledger_path.exists():
            return json.loads(self.ledger_path.read_text(encoding="utf-8"))
        return {}

    def _save(self, ledger: dict[str, float]) -> None:
        self.ledger_path.write_text(json.dumps(ledger, indent=2), encoding="utf-8")

    @staticmethod
    def _today() -> str:
        return dt.date.today().isoformat()

    def spent_today(self) -> float:
        return self._load().get(self._today(), 0.0)

    def spent_this_month(self) -> float:
        month = self._today()[:7]
        return sum(v for k, v in self._load().items() if k.startswith(month))

    # ------------------------------------------------------------------ alerts
    def notify(self, message: str, level: str = "info") -> None:
        line = f"{dt.datetime.now().isoformat(timespec='seconds')} [{level}] {message}"
        with self._lock:
            with self.alert_path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        if self.echo:
            bell = "\a" if level != "info" else ""
            print(f"{bell}  [cost:{level}] {message}", file=sys.stderr)
        if self.cfg.desktop_notifications and level != "info":
            _desktop_notify("AgentLab spending", message)

    def _ask(self, question: str, kind: str, agent: str, model: str) -> bool:
        key = (kind, agent, model)
        with self._lock:
            if key in self._always:
                self.notify(f"auto-approved (session): {question}", "info")
                return True
            answer = self.approver(question)
            if answer == "always":
                self._always.add(key)
        ok = answer is True or answer == "always"
        self.notify(f"{'APPROVED' if ok else 'REFUSED'}: {question}", "warn")
        return ok

    # ------------------------------------------------------------------ checks
    def before_call(self, agent: str, model: str, system: str, messages: list[Message],
                    tools: list[dict[str, Any]], max_tokens: int) -> None:
        price = get_price(model)
        if price is None:
            if self.cfg.block_unpriced_models:
                raise SpendRefused(f"model '{model}' has no price in pricing.py, so its cost can't be "
                                   f"tracked. Add it (use Price(0, 0) for free/local models).")
            self.notify(f"{agent}: model '{model}' is unpriced; its cost is NOT being tracked.", "warn")
            return
        if price.is_free:
            return

        if model in self.cfg.expensive_models and not self.cfg.allow_expensive:
            raise SpendRefused(f"'{model}' is on the expensive-models list. Re-run with "
                               f"--allow-expensive if you really want it.")

        with self._lock:
            today, month = self.spent_today(), self.spent_this_month()
        if today >= self.cfg.daily_cap_usd:
            raise SpendRefused(f"daily cap ${self.cfg.daily_cap_usd:.2f} reached (spent ${today:.4f} today)")
        if month >= self.cfg.monthly_cap_usd:
            raise SpendRefused(f"monthly cap ${self.cfg.monthly_cap_usd:.2f} reached (spent ${month:.4f})")

        prompt_text = system + json.dumps(tools) + "".join(str(m.get("content", "")) for m in messages)
        est_in = estimate_tokens(prompt_text)
        worst = cost_usd(model, Usage(input_tokens=est_in, output_tokens=max_tokens))

        if price.long_threshold and est_in > price.long_threshold:
            hi_in, hi_out = price.rates(est_in)
            if not self._ask(f"{agent}: prompt is ~{est_in:,} tokens, above {model}'s "
                             f"{price.long_threshold:,}-token tier, so it's billed at the higher rate "
                             f"(${hi_in}/${hi_out} per M).", "long_tier", agent, model):
                raise SpendRefused("long-prompt pricing tier not approved")
        elif est_in > self.cfg.large_input_tokens:
            if not self._ask(f"{agent}: large prompt of ~{est_in:,} tokens to {model} "
                             f"(up to ~${worst:.4f} for this call).", "large_prompt", agent, model):
                raise SpendRefused("large prompt not approved")
        elif worst > self.cfg.confirm_call_usd:
            if not self._ask(f"{agent}: next call to {model} could cost up to ~${worst:.4f}.",
                             "call_cost", agent, model):
                raise SpendRefused("call cost not approved")

        if today + worst > self.cfg.daily_cap_usd:
            self.notify(f"{agent}: this call could take today's spend past the "
                        f"${self.cfg.daily_cap_usd:.2f} cap.", "warn")

    def after_call(self, agent: str, model: str, usage: Usage, cost: float) -> None:
        price = get_price(model)
        if not price or price.is_free or cost <= 0:
            return
        with self._lock:
            if model not in self._paid_banner_shown:
                self._paid_banner_shown.add(model)
                self.notify(f"REAL MONEY: {agent} is using {model} "
                            f"(${price.input}/${price.output} per M tokens in/out).", "money")
            ledger = self._load()
            ledger[self._today()] = round(ledger.get(self._today(), 0.0) + cost, 6)
            self._save(ledger)
            self._run_spend += cost
            today = ledger[self._today()]

            if usage.output_tokens >= self.cfg.large_output_tokens:
                self.notify(f"{agent}: large reply of {usage.output_tokens:,} tokens from {model} "
                            f"(${cost:.4f}).", "warn")
            if self._run_spend >= self._next_alert:
                self.notify(f"this run has spent ${self._run_spend:.4f} so far "
                            f"(today ${today:.4f} of ${self.cfg.daily_cap_usd:.2f}).", "money")
                while self._next_alert <= self._run_spend:
                    self._next_alert += self.cfg.alert_every_usd
            for pct in (0.5, 0.8, 1.0):
                key = f"{self._today()}:{pct}"
                if today >= self.cfg.daily_cap_usd * pct and key not in self._cap_warnings_sent:
                    self._cap_warnings_sent.add(key)
                    self.notify(f"today's spend ${today:.4f} has reached {int(pct * 100)}% of the "
                                f"${self.cfg.daily_cap_usd:.2f} daily cap.", "warn")

    def run_summary(self) -> str:
        return (f"run spend ${self._run_spend:.4f} | today ${self.spent_today():.4f} of "
                f"${self.cfg.daily_cap_usd:.2f} | month ${self.spent_this_month():.4f} of "
                f"${self.cfg.monthly_cap_usd:.2f}")


def _desktop_notify(title: str, message: str) -> None:
    try:
        system = platform.system()
        if system == "Darwin":
            subprocess.run(["osascript", "-e", f'display notification {json.dumps(message)} '
                                              f'with title {json.dumps(title)}'], timeout=5)
        elif system == "Linux" and shutil.which("notify-send"):
            subprocess.run(["notify-send", title, message], timeout=5)
        elif system == "Windows":
            ps = ("[reflection.assembly]::loadwithpartialname('System.Windows.Forms') | Out-Null;"
                  "$n=New-Object System.Windows.Forms.NotifyIcon;$n.Icon=[System.Drawing.SystemIcons]::Information;"
                  f"$n.Visible=$true;$n.ShowBalloonTip(5000,{json.dumps(title)},{json.dumps(message)},'Info')")
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], timeout=10)
    except Exception:
        pass  # notifications are best-effort; terminal + alerts.log always work
