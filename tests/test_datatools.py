"""The row cap and the read-only boundary are in the tool, not in a prompt."""

from __future__ import annotations

import pytest

from agentlab.datatools import _refuse, _render


@pytest.mark.parametrize("sql", [
    "copy (select 1) to 'out.csv'",
    "create table t as select 1",
    "select 1; drop table trips",
    "install httpfs",
    "update trips set fare_amount = 0",
    "attach 'other.db'",
    "pragma database_list",
])
def test_writes_and_side_effects_are_refused(sql):
    assert _refuse(sql), f"should have been refused: {sql}"


@pytest.mark.parametrize("sql", [
    "select count(*) from trips",
    "  SELECT payment_type, count(*) FROM trips GROUP BY 1  ",
    "with x as (select 1 as a) select a from x",
    "select 1;",                      # a single trailing semicolon is fine
])
def test_plain_selects_are_allowed(sql):
    assert _refuse(sql) is None, f"should have been allowed: {sql}"


def test_a_comment_cannot_smuggle_a_second_statement():
    """Stripping comments before the check, not after, is the point."""
    assert _refuse("select 1 -- ; drop table trips") is None
    assert _refuse("/* hi */ drop table trips")


def test_the_true_row_count_is_reported_even_when_truncated():
    """An agent that cannot tell it saw a slice will reason over the slice and call it done."""
    out = _render(["a"], [(i,) for i in range(50)], total=3180, cap=50)
    assert "3180 row(s)" in out
    assert "showing the first 50" in out
    assert "the rest were not read" in out


def test_a_short_result_says_so_plainly():
    out = _render(["a", "b"], [(1, 2.5)], total=1, cap=50)
    assert "1 row(s)." in out and "showing" not in out
    assert "2.5" in out


def test_nulls_are_visible_rather_than_blank():
    assert "NULL" in _render(["a"], [(None,)], total=1, cap=50)


def test_the_view_is_built_without_a_bound_parameter(tmp_path):
    """DuckDB refuses to prepare a CREATE VIEW, and it fails at query time, not at startup.

    The first version passed the path as a parameter and every query came back with
    "Binder Error: Unexpected prepared parameter" - caught only by running the agent, because
    nothing here exercised the DuckDB path.
    """
    from agentlab.datatools import _view_sql
    sql = _view_sql("trips", tmp_path / "yellow.parquet")
    assert "?" not in sql, "a prepared parameter here fails at query time"
    assert sql.startswith("create view trips as select * from read_parquet('")
    assert "yellow.parquet" in sql


def test_an_apostrophe_in_the_path_is_escaped(tmp_path):
    from agentlab.datatools import _view_sql
    sql = _view_sql("trips", tmp_path / "it's data.parquet")
    assert "it''s data.parquet" in sql, "a lone quote would end the string literal early"


def test_a_missing_dataset_does_not_stop_the_lab_loading(tmp_path, monkeypatch):
    """A configured-but-absent dataset is a tool-level problem, not a startup failure.

    Raising at construction made every agent unusable - including the ones that never touch
    the data - and broke any test that changed directory.
    """
    from agentlab.lab import Lab
    cfg = tmp_path / "agents.toml"
    cfg.write_text('[defaults]\nprovider = "mock"\nmodel = "mock"\n'
                   '[data]\nparquet = "data/nope.parquet"\n'
                   '[agents.analyst]\ntools = ["query_data"]\nsystem = "s"\n', encoding="utf-8")
    lab = Lab(cfg, workspace=tmp_path / "ws", runs_dir=tmp_path / "runs", echo=False)
    out = lab.registry.get("query_data").fn(sql="select 1")
    assert "dataset is missing" in out and "nope.parquet" in out


def test_the_dataset_path_is_relative_to_the_config_not_the_cwd(tmp_path, monkeypatch):
    from agentlab.lab import Lab
    home = tmp_path / "repo"
    (home / "data").mkdir(parents=True)
    (home / "data" / "d.parquet").write_bytes(b"not really parquet")
    cfg = home / "agents.toml"
    cfg.write_text('[defaults]\nprovider = "mock"\nmodel = "mock"\n'
                   '[data]\nparquet = "data/d.parquet"\n'
                   '[agents.analyst]\ntools = ["query_data"]\nsystem = "s"\n', encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)              # the condition that broke it
    lab = Lab(cfg, workspace=tmp_path / "ws", runs_dir=tmp_path / "runs", echo=False)
    out = lab.registry.get("query_data").fn(sql="select 1")
    assert "dataset is missing" not in out, "it should have found the file beside agents.toml"
