"""Panel verification: dispute if any attempt disputes."""

from __future__ import annotations

import pytest

from agentlab import cli
from agentlab.agent import AgentResult
from agentlab.lab import Lab


def _panel_lab(tmp_path, verdicts, statuses=None):
    """A Lab whose verify() hands back a scripted sequence, and counts its calls."""
    cfg = tmp_path / "agents.toml"
    cfg.write_text('[defaults]\nprovider = "mock"\nmodel = "mock"\n'
                   '[agents.coder]\ntools = []\nsystem = "s"\n', encoding="utf-8")
    lab = Lab(cfg, workspace=tmp_path / "ws", runs_dir=tmp_path / "runs", echo=False)
    statuses = statuses or ["done"] * len(verdicts)
    calls = []

    def fake_verify(task, report, tracer=None, name="verifier", reviewed=None):
        i = len(calls)
        calls.append(name)
        return AgentResult("verifier", f"checked\nVERDICT: {verdicts[i]}", statuses[i])

    lab.verify = fake_verify
    return lab, calls


def test_panel_stops_at_the_first_dispute(tmp_path):
    """1.7 attempts on average instead of 3 depends on actually stopping."""
    lab, calls = _panel_lab(tmp_path, ["VERIFIED", "DISPUTED", "VERIFIED"])
    out = lab.verify_panel("t", "r", attempts=3)
    assert out.verdict == "DISPUTED"
    assert len(calls) == 2, "it must not keep verifying after a dispute"


def test_one_dispute_outweighs_two_passes(tmp_path):
    """The asymmetry is the whole design: a pass is only the absence of a finding."""
    lab, _ = _panel_lab(tmp_path, ["VERIFIED", "VERIFIED", "DISPUTED"])
    assert lab.verify_panel("t", "r", attempts=3).verdict == "DISPUTED"


def test_panel_passes_only_after_every_attempt_passes(tmp_path):
    lab, calls = _panel_lab(tmp_path, ["VERIFIED"] * 3)
    out = lab.verify_panel("t", "r", attempts=3)
    assert out.verdict == "VERIFIED"
    assert len(calls) == 3, "a pass is only a pass once every attempt has had a go"


def test_panel_records_what_each_attempt_said(tmp_path):
    """A pass that took three tries must be distinguishable from one clean run."""
    lab, _ = _panel_lab(tmp_path, ["UNCLEAR", "VERIFIED"])
    out = lab.verify_panel("t", "r", attempts=2)
    assert "1:UNCLEAR" in out.verification and "2:VERIFIED" in out.verification


def test_panel_marks_a_failed_attempt_with_its_status(tmp_path):
    """13% of real attempts errored; an error must not read as a quiet pass."""
    lab, _ = _panel_lab(tmp_path, ["UNCLEAR", "VERIFIED"], statuses=["error", "done"])
    out = lab.verify_panel("t", "r", attempts=2)
    assert "1:UNCLEAR(error)" in out.verification


def test_panel_prefers_an_attempt_that_reached_a_verdict(tmp_path):
    lab, _ = _panel_lab(tmp_path, ["UNCLEAR", "VERIFIED"], statuses=["error", "done"])
    assert lab.verify_panel("t", "r", attempts=2).status == "done"


def test_a_single_attempt_is_the_old_behaviour(tmp_path):
    lab, calls = _panel_lab(tmp_path, ["VERIFIED"])
    assert lab.verify_panel("t", "r", attempts=1).verdict == "VERIFIED"
    assert len(calls) == 1


def test_zero_attempts_is_refused(tmp_path):
    lab, _ = _panel_lab(tmp_path, ["VERIFIED"])
    with pytest.raises(ValueError, match="at least 1"):
        lab.verify_panel("t", "r", attempts=0)


def test_cli_passes_verify_attempts_through(tmp_path, monkeypatch):
    """The provider-precedence bug was a CLI-path bug my tests never reached. Not again."""
    seen = {}
    cfg = tmp_path / "agents.toml"
    cfg.write_text('[defaults]\nprovider = "mock"\nmodel = "mock"\n'
                   '[agents.coder]\ntools = []\nsystem = "s"\n', encoding="utf-8")

    def fake_run_agent(self, name, task, verify=False, verify_attempts=1):
        seen.update(verify=verify, attempts=verify_attempts)
        return AgentResult(name, "ok", "done")

    monkeypatch.setattr(Lab, "run_agent", fake_run_agent)
    cli.main(["--config", str(cfg), "run", "coder", "task",
              "--verify", "--verify-attempts", "3"])
    assert seen == {"verify": True, "attempts": 3}
