"""verify() and build_agent() must assemble agents the same way.

Three bugs came from verify() keeping its own copy of the assembly logic: deny_risks (false
DISPUTED on a true claim), keep_last (a run lost to a token ceiling), code_mode (silently
ignored). These pin the shared path.
"""

from __future__ import annotations

from agentlab.lab import Lab


def _lab(tmp_path, verifier_extra=""):
    cfg = tmp_path / "agents.toml"
    cfg.write_text(
        '[defaults]\nprovider = "mock"\nmodel = "mock"\n'
        '[agents.coder]\ntools = ["read_file"]\nsystem = "s"\n'
        '[agents.verifier]\ntools = ["list_files", "read_file"]\ntier = 1\nsystem = "v"\n'
        + verifier_extra, encoding="utf-8")
    return Lab(cfg, workspace=tmp_path / "ws", runs_dir=tmp_path / "runs", echo=False)


def _tools_of(lab, captured):
    return [t.name for t in captured["tools"]]


def _capture(monkeypatch):
    import agentlab.lab as lab_mod
    from agentlab.agent import AgentResult
    seen = {}

    class FakeAgent:
        def __init__(self, **kw):
            seen.update(kw)
        def run(self, brief):
            seen["brief"] = brief
            return AgentResult("verifier", "VERDICT: UNCLEAR", "done")

    monkeypatch.setattr(lab_mod, "Agent", FakeAgent)
    return seen


def test_verifier_gets_code_mode_when_configured(tmp_path, monkeypatch):
    """code_mode on the verifier used to be read and then silently dropped."""
    seen = _capture(monkeypatch)
    lab = _lab(tmp_path, verifier_extra="code_mode = true\n")
    lab.agents_cfg["verifier"]["code_mode"] = True
    lab.verify("task", "report")
    assert _tools_of(lab, seen) == ["run_code"], \
        "code_mode must collapse the verifier's tools into run_code, as it does for any agent"


def test_verifier_without_code_mode_keeps_its_tools(tmp_path, monkeypatch):
    seen = _capture(monkeypatch)
    lab = _lab(tmp_path)
    lab.verify("task", "report")
    assert _tools_of(lab, seen) == ["list_files", "read_file"]


def test_build_agent_and_verify_agree_on_tools(tmp_path, monkeypatch):
    """The same config must produce the same tools through either entry point."""
    seen = _capture(monkeypatch)
    lab = _lab(tmp_path)
    lab.verify("task", "report", name="verifier")
    via_verify = _tools_of(lab, seen)

    seen.clear()
    from agentlab.policy import Budget
    from agentlab.tracing import Tracer
    lab.build_agent("verifier", Budget(), Tracer(tmp_path / "runs", echo=False))
    assert _tools_of(lab, seen) == via_verify


def test_the_reviewed_agents_powers_still_reach_the_brief(tmp_path, monkeypatch):
    """Refactoring must not drop the context that fixed the first false DISPUTED."""
    seen = _capture(monkeypatch)
    lab = _lab(tmp_path)
    lab.verify("task", "report", reviewed="coder")
    assert "read_file" in seen["brief"] and "coder" in seen["brief"]
