"""Offline tests (mock provider, no API calls, $0)."""

from __future__ import annotations

import argparse
import json

import pytest

from agentlab import cli, pricing
from agentlab.agent import Agent
from agentlab.costguard import CostConfig, CostGuard, SpendRefused
from agentlab.lab import Lab, Overrides
from agentlab.orchestrator import delegation_tools
from agentlab.policy import Budget, PolicyGate, allow_all, deny_all
from agentlab.providers import AnthropicProvider, MockProvider
from agentlab.schema import LLMResponse, ToolCall, Usage
from agentlab.tools import Workspace, build_default_registry
from agentlab.tracing import Tracer
from agentlab.workflows import LLM, chain, evaluate_optimize, route


def call(name, **args):
    return LLMResponse(text="", tool_calls=[ToolCall(id=f"t-{name}", name=name, args=args)], stop_reason="tool_use")


@pytest.fixture
def env(tmp_path):
    ws = Workspace(tmp_path / "ws")
    reg = build_default_registry(ws)
    tracer = Tracer(tmp_path / "runs", echo=False)
    return ws, reg, tracer, tmp_path


def make_agent(env, script, tools, tier, approver=allow_all, budget=None, guard=None, model="mock"):
    ws, reg, tracer, _ = env
    return Agent("tester", MockProvider(model=model, script=script), "test", reg.subset(tools), tier,
                 PolicyGate(approver), budget or Budget(), tracer, guard=guard)


# ----------------------------------------------------------------- agent + policy
def test_agent_writes_and_runs_file(env):
    ws = env[0]
    script = [call("write_file", path="hi.py", content="print('hello')"),
              call("run_python", path="hi.py"),
              LLMResponse(text="Built hi.py; it prints hello.")]
    res = make_agent(env, script, ["write_file", "run_python"], tier=3).run("make hi.py")
    assert res.status == "done"
    assert (ws.root / "hi.py").exists()
    tool_msgs = [m for m in res.messages if m["role"] == "tool"]
    assert "hello" in tool_msgs[1]["content"]


def test_tier1_write_denied_by_human(env):
    ws = env[0]
    script = [call("write_file", path="x.txt", content="x"), LLMResponse(text="Could not write.")]
    res = make_agent(env, script, ["write_file"], tier=1, approver=deny_all).run("write x")
    assert not (ws.root / "x.txt").exists()
    tool_msg = next(m for m in res.messages if m["role"] == "tool")
    assert tool_msg["is_error"] and "denied" in tool_msg["content"]


def test_tier0_blocks_write_without_asking(env):
    asked = []
    script = [call("write_file", path="x.txt", content="x"), LLMResponse(text="ok")]
    make_agent(env, script, ["write_file"], tier=0,
               approver=lambda *a: asked.append(a) or True).run("write x")
    assert asked == []
    assert not (env[0].root / "x.txt").exists()


def test_tool_not_on_allowlist(env):
    script = [call("run_python", path="a.py"), LLMResponse(text="ok")]
    res = make_agent(env, script, ["read_file"], tier=3).run("run")
    assert "allowlist" in next(m for m in res.messages if m["role"] == "tool")["content"]


def test_sandbox_blocks_path_escape(env):
    script = [call("read_file", path="../../etc/passwd"), LLMResponse(text="ok")]
    res = make_agent(env, script, ["read_file"], tier=3).run("read")
    msg = next(m for m in res.messages if m["role"] == "tool")
    assert msg["is_error"] and "outside the workspace" in msg["content"]


def test_budget_stops_endless_loop(env):
    script = [call("list_files") for _ in range(50)]
    res = make_agent(env, script, ["list_files"], tier=3, budget=Budget(max_steps=3)).run("loop")
    assert res.status == "budget_exceeded"
    assert sum(1 for m in res.messages if m["role"] == "assistant") == 3


def test_trace_file_records_events(env):
    tracer = env[2]
    make_agent(env, [LLMResponse(text="hi")], [], tier=1).run("say hi")
    kinds = [json.loads(l)["kind"] for l in tracer.path.read_text().splitlines()]
    assert kinds == ["run_start", "llm_call", "run_end"]


# ----------------------------------------------------------------- orchestrator
def test_lead_delegates_to_worker(env):
    ws, reg, tracer, _ = env
    budget = Budget(max_steps=10)

    def make_worker(name):
        return Agent(name, MockProvider(script=[LLMResponse(text=f"{name} result: 42")]), "worker",
                     [], 1, PolicyGate(allow_all), budget, tracer)

    tools = delegation_tools(["researcher"], make_worker)
    lead = Agent("lead", MockProvider(script=[call("delegate", worker="researcher", task="find x"),
                                              LLMResponse(text="Final: 42")]),
                 "lead", tools, 1, PolicyGate(allow_all), budget, tracer)
    res = lead.run("team task")
    assert res.text == "Final: 42"
    tool_msg = next(m for m in res.messages if m["role"] == "tool")
    assert "researcher result: 42" in tool_msg["content"] and "untrusted_content" in tool_msg["content"]
    assert budget.steps == 3  # lead x2 + worker x1 share one budget


def test_delegate_parallel(env):
    ws, reg, tracer, _ = env
    budget = Budget()
    make_worker = lambda n: Agent(n, MockProvider(script=[LLMResponse(text=f"from {n}")]), "w", [], 1,
                                  PolicyGate(allow_all), budget, tracer)
    tools = {t.name: t for t in delegation_tools(["a", "b"], make_worker)}
    out = tools["delegate_parallel"].fn(tasks=[{"worker": "a", "task": "1"}, {"worker": "b", "task": "2"}])
    assert "from a" in out and "from b" in out


# ----------------------------------------------------------------- cost guard
@pytest.fixture
def paid_model(monkeypatch):
    monkeypatch.setitem(pricing.PRICES, "test-paid", pricing.Price(1.0, 2.0))
    monkeypatch.setitem(pricing.PRICES, "test-tiered",
                        pricing.Price(1.0, 1.0, long_threshold=1000, long_input=5.0, long_output=5.0))
    monkeypatch.setitem(pricing.PRICES, "test-expensive", pricing.Price(50.0, 100.0))
    return "test-paid"


def guard_for(tmp_path, approver=lambda q: False, **cfg):
    return CostGuard(CostConfig(**cfg), runs_dir=tmp_path / "runs", approver=approver, echo=False)


def test_unpriced_model_blocked(env):
    g = guard_for(env[3])
    res = make_agent(env, [LLMResponse(text="hi")], [], 1, guard=g, model="mystery-model").run("x")
    assert res.status == "spend_refused" and "no price" in res.text


def test_expensive_model_needs_flag(env, paid_model):
    g = guard_for(env[3], expensive_models=["test-expensive"])
    res = make_agent(env, [LLMResponse(text="hi")], [], 1, guard=g, model="test-expensive").run("x")
    assert res.status == "spend_refused" and "--allow-expensive" in res.text


def test_paid_call_is_announced_and_recorded(env, paid_model):
    g = guard_for(env[3], confirm_call_usd=1.0)
    script = [LLMResponse(text="hi", usage=Usage(input_tokens=1000, output_tokens=500))]
    make_agent(env, script, [], 1, guard=g, model="test-paid").run("x")
    assert g.spent_today() == pytest.approx((1000 * 1 + 500 * 2) / 1e6)
    log = (env[3] / "runs" / "alerts.log").read_text()
    assert "REAL MONEY" in log and "test-paid" in log


def test_daily_cap_stops_spending(env, paid_model):
    g = guard_for(env[3], daily_cap_usd=0.001, confirm_call_usd=1.0)
    script = [LLMResponse(text="", tool_calls=[ToolCall("1", "list_files", {})],
                          usage=Usage(input_tokens=2000, output_tokens=0)),
              LLMResponse(text="second call should never happen")]
    res = make_agent(env, script, ["list_files"], 3, guard=g, model="test-paid").run("x")
    assert res.status == "spend_refused" and "daily cap" in res.text
    assert "reached 100%" in (env[3] / "runs" / "alerts.log").read_text()


def test_expensive_call_asks_and_refusal_stops(env, paid_model):
    questions = []
    g = guard_for(env[3], approver=lambda q: questions.append(q) or False, confirm_call_usd=0.001)
    res = make_agent(env, [LLMResponse(text="hi")], [], 1, guard=g, model="test-paid").run("x")
    assert questions and "could cost up to" in questions[0]
    assert res.status == "spend_refused"


def test_always_approval_is_remembered(env, paid_model):
    questions = []
    g = guard_for(env[3], approver=lambda q: questions.append(q) or "always", confirm_call_usd=0.001)
    script = [call("list_files"), call("list_files"), LLMResponse(text="done")]
    res = make_agent(env, script, ["list_files"], 3, guard=g, model="test-paid").run("x")
    assert res.status == "done" and len(questions) == 1


def test_large_prompt_and_long_tier_ask(env, paid_model):
    questions = []
    g = guard_for(env[3], approver=lambda q: questions.append(q) or False, large_input_tokens=100)
    big = "word " * 2000  # ~2,500 tokens
    make_agent(env, [LLMResponse(text="hi")], [], 1, guard=g, model="test-paid").run(big)
    make_agent(env, [LLMResponse(text="hi")], [], 1, guard=g, model="test-tiered").run(big)
    assert "large prompt" in questions[0]
    assert "higher rate" in questions[1]


def test_free_models_never_prompt(env):
    g = guard_for(env[3], approver=lambda q: pytest.fail("should not ask"), confirm_call_usd=0.0)
    res = make_agent(env, [LLMResponse(text="hi")], [], 1, guard=g, model="mock").run("x")
    assert res.status == "done" and g.spent_today() == 0


# ----------------------------------------------------------------- providers
def test_anthropic_groups_tool_results_into_one_user_message():
    msgs = [{"role": "user", "content": "go"},
            {"role": "assistant", "content": "", "tool_calls": [ToolCall("a", "x", {}), ToolCall("b", "y", {})]},
            {"role": "tool", "tool_call_id": "a", "name": "x", "content": "1", "is_error": False},
            {"role": "tool", "tool_call_id": "b", "name": "y", "content": "2", "is_error": False}]
    native = AnthropicProvider._to_native(msgs)
    assert [m["role"] for m in native] == ["user", "assistant", "user"]
    assert [b["tool_use_id"] for b in native[2]["content"]] == ["a", "b"]


# ----------------------------------------------------------------- workflows
def test_workflows(env):
    tracer = env[2]
    llm = LLM(MockProvider(script=[LLMResponse(text="outline"), LLMResponse(text="doc")]), tracer, Budget())
    assert chain(llm, ["make outline", "write doc"], "topic") == "doc"
    llm = LLM(MockProvider(script=[LLMResponse(text="billing"), LLMResponse(text="refund steps")]),
              tracer, Budget())
    assert route(llm, {"technical": "tech", "billing": "bill"}, "charged twice") == ("billing", "refund steps")
    llm = LLM(MockProvider(script=[LLMResponse(text="v1"), LLMResponse(text="too short"),
                                   LLMResponse(text="v2"), LLMResponse(text="PASS")]), tracer, Budget())
    draft, log = evaluate_optimize(llm, "write", "be long")
    assert draft == "v2" and log[-1] == "PASS"


# ----------------------------------------------------------------- lab + config
def test_lab_loads_config_and_runs_dry(tmp_path, monkeypatch):
    from pathlib import Path
    cfg = Path(__file__).resolve().parents[1] / "agents.toml"
    monkeypatch.chdir(tmp_path)
    lab = Lab(cfg, workspace=tmp_path / "ws", runs_dir=tmp_path / "runs",
              approver=deny_all, overrides=Overrides(provider="mock", model="mock"), echo=False)
    assert {"researcher", "writer", "coder", "reviewer", "lead"} <= set(lab.agents_cfg)
    assert lab.run_agent("coder", "hello").status == "done"
    assert lab.run_team("research_team", "hello").status == "done"


# ----------------------------------------------------------------- local models (Ollama) and machine
def test_ollama_provider_parses_tool_calls(monkeypatch):
    from agentlab.providers import OllamaProvider
    sent = {}

    def fake_post(self, payload):
        sent.update(payload)
        return {"message": {"content": "", "tool_calls": [{"function": {"name": "read_file",
                                                                      "arguments": {"path": "a.txt"}}}]},
                "prompt_eval_count": 120, "eval_count": 15, "done_reason": "stop"}

    monkeypatch.setattr(OllamaProvider, "_post", fake_post)
    prov = OllamaProvider("qwen3:4b", num_ctx=8192, keep_alive="5m", think=False)
    resp = prov.chat("sys", [{"role": "user", "content": "read a.txt"}],
                     [{"name": "read_file", "description": "d", "parameters": {"type": "object"}}], max_tokens=500)
    assert resp.tool_calls[0].name == "read_file" and resp.tool_calls[0].args == {"path": "a.txt"}
    assert resp.usage.input_tokens == 120 and resp.stop_reason == "tool_use"
    assert sent["options"] == {"num_ctx": 8192, "num_predict": 500}
    assert sent["keep_alive"] == "5m" and sent["think"] is False and sent["stream"] is False


def test_ollama_history_includes_tool_results():
    from agentlab.providers import OllamaProvider
    msgs = [{"role": "user", "content": "go"},
            {"role": "assistant", "content": "", "tool_calls": [ToolCall("1", "list_files", {})]},
            {"role": "tool", "tool_call_id": "1", "name": "list_files", "content": "a.txt", "is_error": False}]
    native = OllamaProvider._to_native("sys", msgs)
    assert [m["role"] for m in native] == ["system", "user", "assistant", "tool"]
    assert native[2]["tool_calls"][0]["function"]["name"] == "list_files"
    assert native[3]["tool_name"] == "list_files"


def test_local_models_are_free_and_never_prompt(env):
    g = guard_for(env[3], approver=lambda q: pytest.fail("should not ask"), confirm_call_usd=0.0)
    prov = MockProvider(model="qwen3:4b", script=[LLMResponse(text="hi", usage=Usage(5000, 500))])
    ws, reg, tracer, _ = env
    Agent("t", prov, "s", [], 1, PolicyGate(allow_all), Budget(), tracer, guard=g).run("x")
    assert g.spent_today() == 0


def test_low_memory_asks_before_loading(monkeypatch):
    from agentlab import sysguard
    monkeypatch.setattr(sysguard, "memory_info", lambda: sysguard.MemoryInfo(2.0, 16.0, 1.0, 6.0))
    questions = []
    ok = sysguard.check_local_model("qwen3:4b", 4, lambda q: questions.append(q) or False, lambda m: None)
    assert not ok and "RAM" in questions[0] and "GPU" in questions[0]
    monkeypatch.setattr(sysguard, "memory_info", lambda: sysguard.MemoryInfo(8.0, 16.0, 5.5, 6.0))
    assert sysguard.check_local_model("qwen3:4b", 4, lambda q: pytest.fail("no ask"), lambda m: None)


def test_lab_local_mode_settings(tmp_path, monkeypatch):
    from pathlib import Path
    from agentlab import sysguard
    monkeypatch.setattr(sysguard, "memory_info", lambda: sysguard.MemoryInfo(8.0, 16.0, 5.5, 6.0))
    cfg = Path(__file__).resolve().parents[1] / "agents.toml"
    lab = Lab(cfg, workspace=tmp_path / "ws", runs_dir=tmp_path / "runs", approver=deny_all,
              overrides=Overrides(provider="ollama"), echo=False)
    prov = lab.provider_for(lab.agents_cfg["coder"])
    assert prov.model == "qwen3:4b" and prov.num_ctx == 8192 and prov.think is False
    assert lab.budget_for(lab.agents_cfg["coder"], local=True).max_seconds == 900
    assert lab.preflight(["coder", "lead"])


def test_prices_from_config_and_env_defaults(tmp_path, monkeypatch):
    from agentlab import cli
    cfg = tmp_path / "agents.toml"
    cfg.write_text('[defaults]\nprovider = "mock"\nmodel = "mock"\n[prices]\n"free-model-x" = [0.0, 0.0]\n'
                   '[agents.a]\ntools = []\nsystem = "s"\n', encoding="utf-8")
    Lab(cfg, workspace=tmp_path / "ws", runs_dir=tmp_path / "runs", echo=False)
    assert pricing.get_price("free-model-x").is_free
    monkeypatch.setenv("AGENTLAB_PROVIDER", "mock")
    monkeypatch.setenv("AGENTLAB_MODEL", "free-model-x")
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--quiet", "run", "a", "hi"]) == 0


def test_openai_compat_echoes_extra_fields_like_gemini_thought_signatures():
    from agentlab.providers import OpenAICompatProvider
    tc = ToolCall("c1", "write_file", {"path": "a"}, extra={"extra_content": {"google": {"thought_signature": "sig=="}}})
    msgs = [{"role": "user", "content": "go"}, {"role": "assistant", "content": "", "tool_calls": [tc]},
            {"role": "tool", "tool_call_id": "c1", "name": "write_file", "content": "ok", "is_error": False}]
    native = OpenAICompatProvider._to_native("sys", msgs)
    sent = native[2]["tool_calls"][0]
    assert sent["extra_content"]["google"]["thought_signature"] == "sig=="
    assert sent["id"] == "c1" and sent["function"]["name"] == "write_file"


def test_dotenv_handles_bom_and_txt_extension(tmp_path, monkeypatch):
    from agentlab.lab import load_dotenv
    monkeypatch.delenv("BOM_KEY", raising=False)
    (tmp_path / ".env.txt").write_bytes("﻿BOM_KEY=abc\n".encode("utf-8"))
    load_dotenv(tmp_path / ".env")
    import os
    assert os.environ["BOM_KEY"] == "abc"


# ----------------------------------------------------------------- MCP (needs: pip install -e ".[mcp]")
def test_mcp_notes_server_through_policy_gate(tmp_path):
    pytest.importorskip("mcp.server.mcpserver")
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    cfg = tmp_path / "agents.toml"
    cfg.write_text(f'''[defaults]
provider = "mock"
model = "mock"
[mcp_servers.notes]
command = ["python", "{(root / "mcp_servers" / "notes_server.py").as_posix()}"]
env = {{ NOTES_FILE = "{{workspace}}/notes_db.json" }}
[mcp_servers.notes.risks]
list_notes = "read"
add_note = "write"
[agents.n]
tools = ["notes_add_note", "notes_list_notes"]
tier = 1
system = "s"
''', encoding="utf-8")
    asked = []
    lab = Lab(cfg, workspace=tmp_path / "ws", runs_dir=tmp_path / "runs", echo=False,
              approver=lambda *a: asked.append(a[1]) or True)
    tracer = Tracer(tmp_path / "runs", echo=False)
    agent = lab.build_agent("n", Budget(), tracer)
    agent.provider = MockProvider(script=[call("notes_add_note", title="glue", text="serverless spark", tags="aws"),
                                          call("notes_list_notes"), LLMResponse(text="ok")])
    res = agent.run("save a note")
    tool_msgs = [m for m in res.messages if m["role"] == "tool"]
    assert "Saved note 'glue'" in tool_msgs[0]["content"] and "untrusted_content" in tool_msgs[0]["content"]
    assert "- glue  [aws]" in tool_msgs[1]["content"]
    assert asked == ["notes_add_note"]            # write asked, read was automatic
    assert (tmp_path / "ws" / "notes_db.json").exists()
    for conn in lab.mcp_connections.values():
        conn.close()


# ----------------------------------------------------------------- retry on transient failures
class FakeHTTPError(Exception):
    def __init__(self, status, message="boom", retry_after=None):
        super().__init__(f"Error code: {status} - {message}")
        self.status_code = status
        if retry_after is not None:
            self.response = type("R", (), {"status_code": status, "headers": {"retry-after": str(retry_after)}})()


def test_is_transient_classification():
    from agentlab.providers import is_transient
    assert is_transient(FakeHTTPError(429)) and is_transient(FakeHTTPError(503))
    assert not is_transient(FakeHTTPError(400)) and not is_transient(FakeHTTPError(401))
    assert is_transient(Exception("RESOURCE_EXHAUSTED: quota exceeded"))
    assert not is_transient(ValueError("bad schema"))


def test_retrying_provider_recovers(monkeypatch):
    from agentlab.providers import RetryingProvider
    monkeypatch.setattr("agentlab.providers.time.sleep", lambda s: None)
    calls, waits = [], []

    class Flaky:
        model = "mock"

        def chat(self, system, messages, tools, max_tokens=2048):
            calls.append(1)
            if len(calls) < 3:
                raise FakeHTTPError(429)
            return LLMResponse(text="ok")

    p = RetryingProvider(Flaky(), max_attempts=4, base_delay=2,
                         on_retry=lambda a, w, e: waits.append(w))
    assert p.chat("s", [], []).text == "ok"
    assert len(calls) == 3 and len(waits) == 2
    assert 2 <= waits[0] < 3 and 4 <= waits[1] < 5          # 2s then 4s, plus jitter


def test_retry_gives_up_and_respects_retry_after(monkeypatch):
    from agentlab.providers import RetryingProvider
    monkeypatch.setattr("agentlab.providers.time.sleep", lambda s: None)
    waits = []

    class Always:
        model = "mock"

        def chat(self, *a, **k):
            raise FakeHTTPError(429, retry_after=30)

    p = RetryingProvider(Always(), max_attempts=3, base_delay=2, on_retry=lambda a, w, e: waits.append(w))
    with pytest.raises(FakeHTTPError):
        p.chat("s", [], [])
    assert len(waits) == 2 and all(30 <= w < 31 for w in waits)   # header wins over backoff


def test_bad_request_is_not_retried(monkeypatch):
    from agentlab.providers import RetryingProvider
    monkeypatch.setattr("agentlab.providers.time.sleep", lambda s: None)
    calls = []

    class Bad:
        model = "mock"

        def chat(self, *a, **k):
            calls.append(1)
            raise FakeHTTPError(400)

    with pytest.raises(FakeHTTPError):
        RetryingProvider(Bad(), max_attempts=4).chat("s", [], [])
    assert len(calls) == 1


def test_lab_wraps_providers_with_retry(tmp_path):
    from pathlib import Path
    from agentlab.providers import RetryingProvider
    cfg = Path(__file__).resolve().parents[1] / "agents.toml"
    lab = Lab(cfg, workspace=tmp_path / "ws", runs_dir=tmp_path / "runs", echo=False,
              overrides=Overrides("mock", "mock"))
    p = lab.provider_for(lab.agents_cfg["coder"])
    assert isinstance(p, RetryingProvider) and p.max_attempts == 4 and p.model == "mock"


# ----------------------------------------------------------------- per-worker budgets in a team
def test_worker_budget_caps_one_worker_without_stopping_the_team(env):
    from agentlab.policy import LinkedBudget
    ws, reg, tracer, _ = env
    shared = Budget(max_steps=40)
    worker_budget = LinkedBudget(shared, max_steps=2)

    def make_worker(name):
        return Agent(name, MockProvider(script=[call("list_files") for _ in range(20)]), "w",
                     reg.subset(["list_files"]), 1, PolicyGate(allow_all), worker_budget, tracer)

    tools = delegation_tools(["wanderer"], make_worker)
    lead = Agent("lead", MockProvider(script=[call("delegate", worker="wanderer", task="go"),
                                              LLMResponse(text="worker stopped early; here is my answer")]),
                 "lead", tools, 1, PolicyGate(allow_all), shared, tracer)
    res = lead.run("team task")
    assert res.status == "done"                      # the lead survives a capped worker
    tool_msg = next(m for m in res.messages if m["role"] == "tool")
    assert "worker limit" in tool_msg["content"]     # the worker hit its own cap, not the team's
    assert shared.steps == 4                         # lead 2 + worker 2, all on the shared pool


def test_lab_gives_each_worker_its_own_budget(tmp_path):
    from pathlib import Path
    from agentlab.policy import LinkedBudget
    cfg = Path(__file__).resolve().parents[1] / "agents.toml"
    lab = Lab(cfg, workspace=tmp_path / "ws", runs_dir=tmp_path / "runs", echo=False,
              overrides=Overrides("mock", "mock"))
    shared = Budget(max_steps=40)
    wb = lab._worker_budget("reviewer", shared)
    assert isinstance(wb, LinkedBudget) and wb.parent is shared
    assert wb.max_steps == lab.agents_cfg["reviewer"].get("max_steps", 15)


# ----------------------------------------------------------------- provider/model precedence
@pytest.fixture
def precedence_lab(tmp_path, monkeypatch):
    cfg = tmp_path / "agents.toml"
    cfg.write_text('''[defaults]
provider = "gemini"
model = "gemini-flash"
[machine]
local_model = "qwen3:4b"
[agents.cloud]
tools = []
system = "s"
[agents.local]
provider = "ollama"
model = "qwen3:4b"
tools = []
system = "s"
[agents.pinned_model]
model = "claude-sonnet-5-5"
tools = []
system = "s"
''', encoding="utf-8")

    def make(**kw):
        return Lab(cfg, workspace=tmp_path / "ws", runs_dir=tmp_path / "runs", echo=False, **kw)
    make.config = cfg       # so a test can go through the CLI, which takes a config path
    make.tmp_path = tmp_path
    monkeypatch.delenv("AGENTLAB_PROVIDER", raising=False)
    monkeypatch.delenv("AGENTLAB_MODEL", raising=False)
    return make


def test_env_does_not_override_an_agents_own_provider(precedence_lab, monkeypatch):
    monkeypatch.setenv("AGENTLAB_PROVIDER", "gemini")
    monkeypatch.setenv("AGENTLAB_MODEL", "gemini-flash-lite")
    lab = precedence_lab()
    # the local agent keeps Ollama even though .env names a cloud provider
    assert lab.provider_name_model(lab.agents_cfg["local"]) == ("ollama", "qwen3:4b")
    # an agent with no provider of its own follows .env
    assert lab.provider_name_model(lab.agents_cfg["cloud"]) == ("gemini", "gemini-flash-lite")
    # a model pinned for another provider is not carried across
    assert lab.provider_name_model(lab.agents_cfg["pinned_model"]) == ("gemini", "gemini-flash-lite")


def test_explicit_flags_beat_everything(precedence_lab, monkeypatch):
    monkeypatch.setenv("AGENTLAB_PROVIDER", "gemini")
    lab = precedence_lab(overrides=Overrides(provider="ollama"))
    assert lab.provider_name_model(lab.agents_cfg["cloud"]) == ("ollama", "qwen3:4b")
    lab = precedence_lab(overrides=Overrides(model="gemini-3.6-flash"))
    assert lab.provider_name_model(lab.agents_cfg["cloud"])[1] == "gemini-3.6-flash"


def test_falls_back_to_toml_defaults_with_no_env(precedence_lab):
    lab = precedence_lab()
    assert lab.provider_name_model(lab.agents_cfg["cloud"]) == ("gemini", "gemini-flash")
    assert lab.provider_name_model(lab.agents_cfg["local"]) == ("ollama", "qwen3:4b")


def _cli_args(config, **kw):
    """The fields cli._lab reads. Mirrors what argparse hands it."""
    fields = dict(config=str(config), provider=None, model=None, dry_run=False, local=False,
                  allow_expensive=False, approve_tools=True, approve_spend=True, quiet=True)
    fields.update(kw)
    return argparse.Namespace(**fields)


def test_cli_does_not_pass_env_in_as_a_flag(precedence_lab, monkeypatch):
    """.env must arrive at the .env layer, not disguised as a --provider flag.

    This is the bug that made `run coder_local` sit on Gemini: cli._lab folded
    AGENTLAB_PROVIDER into Overrides, the top layer, so a global default beat the agent's
    own provider. The lab-level tests passed throughout, because they build Lab directly.
    """
    monkeypatch.setenv("AGENTLAB_PROVIDER", "gemini")
    monkeypatch.setenv("AGENTLAB_MODEL", "gemini-flash-lite")
    lab = cli._lab(_cli_args(precedence_lab.config), workspace=precedence_lab.tmp_path / "ws")

    assert lab.overrides.provider is None, "only a real flag may occupy the override layer"
    assert lab.provider_name_model(lab.agents_cfg["local"]) == ("ollama", "qwen3:4b")
    assert lab.provider_name_model(lab.agents_cfg["cloud"]) == ("gemini", "gemini-flash-lite")


def test_cli_flags_and_local_still_win(precedence_lab, monkeypatch):
    monkeypatch.setenv("AGENTLAB_PROVIDER", "gemini")
    args = _cli_args(precedence_lab.config, provider="anthropic", model="claude-haiku-5-5")
    lab = cli._lab(args, workspace=precedence_lab.tmp_path / "ws")
    assert lab.provider_name_model(lab.agents_cfg["local"]) == ("anthropic", "claude-haiku-5-5")

    lab = cli._lab(_cli_args(precedence_lab.config, local=True), workspace=precedence_lab.tmp_path / "ws")
    assert lab.provider_name_model(lab.agents_cfg["cloud"]) == ("ollama", "qwen3:4b")

    lab = cli._lab(_cli_args(precedence_lab.config, dry_run=True), workspace=precedence_lab.tmp_path / "ws")
    assert lab.provider_name_model(lab.agents_cfg["local"]) == ("mock", "mock")


def test_a_truncated_reply_is_not_reported_as_done(env):
    """qwen3:4b narrated its plan for 2048 tokens and never called a tool; the run said 'done'.

    Without this, an eval scores a model that ran out of room mid-sentence as a pass.
    """
    cut_off = LLMResponse(text="Okay, the user wants me to write hello.py. Let me think about how",
                          stop_reason="max_tokens")
    agent = make_agent(env, [cut_off], ["write_file"], tier=1)
    result = agent.run("write hello.py")

    assert result.status == "truncated"
    assert "without calling a tool" in result.text


def test_a_normal_final_reply_is_still_done(env):
    agent = make_agent(env, [LLMResponse(text="All finished.", stop_reason="end")], ["write_file"], tier=1)
    result = agent.run("say you are finished")
    assert result.status == "done"
    assert result.text == "All finished."


def test_config_with_a_bom_still_loads(tmp_path):
    """PowerShell 5.1's Set-Content -Encoding utf8 writes a BOM; tomllib chokes on it.

    The error says 'Invalid statement at line 1, column 1' and never mentions encoding,
    which cost an afternoon once already.
    """
    cfg = tmp_path / "agents.toml"
    body = '[defaults]\nprovider = "mock"\nmodel = "mock"\n[agents.a]\ntools = []\nsystem = "s"\n'
    cfg.write_bytes(b"\xef\xbb\xbf" + body.encode("utf-8"))

    lab = Lab(cfg, workspace=tmp_path / "ws", runs_dir=tmp_path / "runs", echo=False)
    assert lab.defaults["provider"] == "mock"
    assert "a" in lab.agents_cfg


def test_broken_config_says_what_is_wrong(tmp_path):
    cfg = tmp_path / "agents.toml"
    cfg.write_text("this is not toml\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not valid TOML"):
        Lab(cfg, workspace=tmp_path / "ws", runs_dir=tmp_path / "runs", echo=False)


def test_missing_config_says_where_it_looked(tmp_path):
    with pytest.raises(FileNotFoundError, match="No config at"):
        Lab(tmp_path / "nope.toml", workspace=tmp_path / "ws", runs_dir=tmp_path / "runs", echo=False)
