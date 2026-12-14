"""The verifier must prune like any other agent."""
from __future__ import annotations
from agentlab.agent import AgentResult
from agentlab.lab import Lab


def _lab(tmp_path, cli_flag=None, agent_cfg=""):
    cfg = tmp_path / "agents.toml"
    cfg.write_text('[defaults]\nprovider = "mock"\nmodel = "mock"\nkeep_last = 9\n'
                   '[agents.verifier]\ntools = []\nsystem = "s"\n' + agent_cfg, encoding="utf-8")
    return Lab(cfg, workspace=tmp_path / "ws", runs_dir=tmp_path / "runs", echo=False,
               keep_last=cli_flag)


def test_verify_passes_keep_last_to_its_agent(tmp_path, monkeypatch):
    seen = {}
    import agentlab.lab as lab_mod

    class FakeAgent:
        def __init__(self, **kw):
            seen.update(kw)
        def run(self, brief):
            return AgentResult("verifier", "VERDICT: UNCLEAR", "done")

    monkeypatch.setattr(lab_mod, "Agent", FakeAgent)
    lab = _lab(tmp_path, cli_flag=3)
    lab.verify("task", "report")
    assert seen["keep_last"] == 3, "the CLI flag must reach the verifier, not just build_agent"


def test_verifier_own_setting_beats_defaults(tmp_path, monkeypatch):
    seen = {}
    import agentlab.lab as lab_mod

    class FakeAgent:
        def __init__(self, **kw):
            seen.update(kw)
        def run(self, brief):
            return AgentResult("verifier", "VERDICT: UNCLEAR", "done")

    monkeypatch.setattr(lab_mod, "Agent", FakeAgent)
    lab = _lab(tmp_path, agent_cfg="keep_last = 4\n")
    lab.verify("task", "report", name="verifier")
    assert seen["keep_last"] == 4


def test_no_flag_no_setting_falls_back_to_defaults(tmp_path, monkeypatch):
    seen = {}
    import agentlab.lab as lab_mod

    class FakeAgent:
        def __init__(self, **kw):
            seen.update(kw)
        def run(self, brief):
            return AgentResult("verifier", "VERDICT: UNCLEAR", "done")

    monkeypatch.setattr(lab_mod, "Agent", FakeAgent)
    lab = _lab(tmp_path)
    lab.verify("task", "report")
    assert seen["keep_last"] == 9


# --- request pacing: stay under a per-minute ceiling by construction --------------------

def test_min_interval_spaces_calls(monkeypatch):
    """Gemini's free tier allows 15 requests a minute; a thorough agent fires 12 in 20s."""
    from agentlab.providers import MockProvider, RetryingProvider
    from agentlab.schema import LLMResponse
    import agentlab.providers as prov

    slept = []
    monkeypatch.setattr(prov.time, "sleep", lambda s: slept.append(s))
    clock = {"t": 0.0}
    monkeypatch.setattr(prov.time, "monotonic", lambda: clock["t"])

    inner = MockProvider(script=[LLMResponse(text="a", stop_reason="end"),
                                 LLMResponse(text="b", stop_reason="end")])
    r = RetryingProvider(inner, min_interval=4.5)
    r.chat("s", [], [])             # first call sets the clock, never waits
    assert slept == []
    clock["t"] = 1.0                # one second later: must wait the remaining 3.5
    r.chat("s", [], [])
    assert slept and abs(slept[0] - 3.5) < 1e-6, slept


def test_no_pacing_by_default(monkeypatch):
    from agentlab.providers import MockProvider, RetryingProvider
    from agentlab.schema import LLMResponse
    import agentlab.providers as prov
    slept = []
    monkeypatch.setattr(prov.time, "sleep", lambda s: slept.append(s))
    inner = MockProvider(script=[LLMResponse(text="a", stop_reason="end"),
                                 LLMResponse(text="b", stop_reason="end")])
    r = RetryingProvider(inner)
    r.chat("s", [], []); r.chat("s", [], [])
    assert slept == [], "pacing must be opt-in: it costs wall clock on providers that don't need it"
