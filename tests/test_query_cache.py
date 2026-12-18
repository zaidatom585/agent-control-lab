"""The query tool answers an identical query from memory, and says so.

A stalled analyst run spent three of its twenty-five steps re-issuing one query verbatim while
circling an ambiguity. The step is spent either way - that is the agent loop, not this tool -
but the scan is not repeated, and the reply now tells the agent it is going in a circle.

duckdb is stubbed: what is under test is whether the database is reached at all, which a real
connection would hide.
"""

from __future__ import annotations

import sys
import types

import pytest

from agentlab.datatools import add_query_tool
from agentlab.tools import ToolRegistry


class _Cursor:
    description = [("c",)]

    def fetchall(self):
        return [(7,)]


@pytest.fixture
def counted(monkeypatch, tmp_path):
    """A query tool over a stub connection, plus a counter of statements that reached it."""
    hits = {"n": 0}

    class _Con:
        def execute(self, sql):
            if "from (" in sql:
                hits["n"] += 1
            return _Cursor()

        def close(self):
            pass

    module = types.ModuleType("duckdb")
    module.connect = lambda *a, **k: _Con()
    monkeypatch.setitem(sys.modules, "duckdb", module)

    data = tmp_path / "t.parquet"
    data.write_bytes(b"stub")
    registry = ToolRegistry()
    add_query_tool(registry, data, table="trips")
    return registry.get("query_data").fn, hits


def test_identical_query_is_not_run_twice(counted):
    query, hits = counted
    first = query(sql="select count(*) from trips")
    after_first = hits["n"]
    second = query(sql="select   COUNT(*)  from trips")      # same statement, respaced

    assert hits["n"] == after_first, "the repeat reached the database"
    assert "already ran this exact query" in second
    assert first.split("\n\n(You already")[0] in second, "the cached result was not returned"


def test_keywords_fold_but_quoted_text_does_not(counted):
    """`Airport_fee` in this dataset has a load-bearing capital A, and 'Alice' is not 'alice'."""
    query, hits = counted
    query(sql='select "Airport_fee" from trips')
    before = hits["n"]
    query(sql='select "airport_fee" from trips')     # a different column: must run
    assert hits["n"] > before

    query(sql="select * from trips where n = 'Alice'")
    before = hits["n"]
    query(sql="select * from trips where n = 'alice'")
    assert hits["n"] > before, "a string literal was folded"


def test_a_different_query_still_runs(counted):
    query, hits = counted
    query(sql="select count(*) from trips where fee = 0")
    before = hits["n"]
    query(sql="select count(*) from trips where fee = 0.0")  # not the same question
    assert hits["n"] > before


def test_refusals_are_cached_and_still_refuse(counted):
    query, _ = counted
    assert query(sql="drop table trips").startswith("Refused:")
    again = query(sql="drop table trips")
    assert again.startswith("Refused:") and "already ran" in again


def test_the_notice_sits_outside_the_untrusted_wrapper(counted):
    """It is the harness speaking, so it must not land where the model treats text as data."""
    query, _ = counted
    query(sql="select count(*) from trips")
    repeat = query(sql="select count(*) from trips")
    assert repeat.index("</untrusted_content>") < repeat.index("already ran this exact query")


def test_each_registration_gets_its_own_cache(counted, monkeypatch, tmp_path):
    query, hits = counted
    query(sql="select count(*) from trips")
    before = hits["n"]

    data = tmp_path / "t.parquet"
    fresh = ToolRegistry()
    add_query_tool(fresh, data, table="trips")
    fresh.get("query_data").fn(sql="select count(*) from trips")
    assert hits["n"] > before, "a cache outlived its run"
