"""A read-only SQL tool over a local dataset, with the row cap in the tool rather than the prompt.

Context is the ceiling on this harness: a 19-file review ran out of budget at 14,840 input
tokens. Applied to data, the dangerous query is not the naive one - nobody selects three million
rows twice - it is the reasonable-looking GROUP BY that returns 3,180 and reads as aggregated.
So the cap is mechanical, and the true row count comes back beside the sample, because an agent
that cannot tell it was truncated will reason over a slice and call it the answer.

The dataset is exposed as a named table, so the model never types a file path and path traversal
is not a thing it can attempt.

Identical queries are answered from a per-run cache. An analyst run that stalled on an
ambiguous question re-issued the same SQL three times out of twenty-five steps; the repeat
costs a step either way, but it no longer costs a scan, and the agent is told it has already
asked, which is information it did not previously have.

What this is not: a sandbox. The statement form is checked and a list of verbs is refused, which
stops an agent wandering into writes by accident. It is the same kind of boundary as the policy
gate - governance, not security - and a determined attempt to break out of it through SQL would
be its own exercise.
"""

from __future__ import annotations

import re
from pathlib import Path

from .tools import Tool, truncate, wrap_untrusted

MAX_ROWS = 50

# Anything that writes, attaches, loads, or reaches outside the query. DuckDB can COPY ... TO a
# file and INSTALL extensions, so a read-only intent has to be stated, not assumed.
FORBIDDEN = ("copy", "attach", "detach", "install", "load", "export", "import", "create",
             "insert", "update", "delete", "drop", "alter", "pragma", "call", "set", "reset",
             "checkpoint", "begin", "commit", "rollback", "vacuum", "analyze")

_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)


def _refuse(sql: str) -> str | None:
    """Return a reason to refuse, or None. Checked on the statement with comments stripped."""
    bare = _COMMENT.sub(" ", sql).strip().rstrip(";").strip()
    if not bare:
        return "empty query"
    if ";" in bare:
        return "one statement at a time; remove the ';' and send a single SELECT"
    if not re.match(r"^\s*(select|with)\b", bare, re.I):
        return "only SELECT (or WITH ... SELECT) is allowed here"
    words = set(re.findall(r"[a-z_]+", bare.lower()))
    hit = sorted(words & set(FORBIDDEN))
    if hit:
        return f"this tool is read-only, so it will not run: {', '.join(hit)}"
    return None


def _render(columns: list[str], rows: list[tuple], total: int, cap: int) -> str:
    widths = [max(len(c), *(len(_fmt(r[i])) for r in rows)) if rows else len(c)
              for i, c in enumerate(columns)]
    head = "  ".join(c.ljust(w) for c, w in zip(columns, widths))
    body = "\n".join("  ".join(_fmt(v).ljust(w) for v, w in zip(r, widths)) for r in rows)
    note = (f"\n\n{total} row(s) in the result; showing the first {cap}. "
            f"Aggregate further if you need all of them - the rest were not read."
            if total > cap else f"\n\n{total} row(s).")
    return f"{head}\n{'-' * len(head)}\n{body}{note}"


def _fmt(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, float):
        return f"{v:.6g}"
    return str(v)


def _view_sql(table: str, path: Path) -> str:
    """DDL creating the dataset view.

    The path cannot be a bound parameter: DuckDB refuses to prepare a CREATE VIEW, which fails
    at query time with "Unexpected prepared parameter" rather than at startup. It comes from
    agents.toml, not from the model, so interpolating it is safe - but the quote is doubled
    anyway, because a path containing an apostrophe is a perfectly ordinary thing.
    """
    return f"create view {table} as select * from read_parquet('{str(path).replace(chr(39), chr(39) * 2)}')"


# Odd positions are quoted runs: '...' literals and "..." identifiers, kept verbatim. Everything
# outside them is folded to lower case, because SQL keywords are case-insensitive and the same
# model writes `select` on one step and `SELECT` on the next. The quoted parts cannot be folded:
# this dataset has an Airport_fee column whose capital A is load-bearing, and 'Alice' is not
# 'alice'.
_QUOTED = re.compile(r"""('(?:[^']|'')*'|"(?:[^"]|"")*")""")


def _key(bare: str) -> str:
    parts = _QUOTED.split(bare)
    folded = [p if i % 2 else p.lower() for i, p in enumerate(parts)]
    return re.sub(r"\s+", " ", "".join(folded)).strip()


def _remember(cache: dict[str, str], key: str, out: str) -> str:
    """Store a result and return it. Bounded, because a long run should not grow without end."""
    if len(cache) < 256:
        cache[key] = out
    return out

def add_query_tool(registry, parquet: str | Path, table: str = "trips",
                   max_rows: int = MAX_ROWS) -> None:
    """Register `query_data` against one parquet file, exposed as a named table."""
    path = Path(parquet)
    # One cache per registration, so it lives exactly as long as the run does. Keyed on the
    # statement with comments stripped and whitespace collapsed: `= 0` and `= 0.0` are
    # different questions and stay separate, but a query retyped verbatim is recognised.
    cache: dict[str, str] = {}
    # Deliberately not checked here. A dataset that is configured but absent should not stop
    # the lab loading - most agents never touch it - so the tool reports the problem when it
    # is used, naming the path it looked for.

    @registry.tool(
        risk="read",
        description=(
            f"Run one read-only SQL SELECT over the dataset, which is available as the table "
            f"`{table}`. DuckDB syntax. At most {max_rows} rows come back, and the true row "
            f"count of the result is reported alongside, so aggregate rather than paging. "
            f"Example: select payment_type, count(*) from {table} group by 1 order by 2 desc"),
    )
    def query_data(sql: str) -> str:
        if not path.is_file():
            return (f"Refused: the dataset is missing. Expected it at {path.resolve()} - "
                    f"check [data].parquet in agents.toml, or download the file.")

        bare = _COMMENT.sub(" ", sql).strip().rstrip(";").strip()
        key = _key(bare)
        if key in cache:
            return (f"{cache[key]}\n\n(You already ran this exact query earlier in this run. "
                    f"The result is unchanged and the data was not read again. If it did not "
                    f"settle the question, a different query is needed, not this one.)")

        reason = _refuse(sql)
        if reason:
            return _remember(cache, key, f"Refused: {reason}")
        try:
            import duckdb
        except ImportError:
            return "Refused: duckdb is not installed in this environment."

        con = duckdb.connect()
        try:
            con.execute(_view_sql(table, path))
            # The true size first: a sample without it lets an agent mistake a slice for the
            # whole answer, which is the failure this tool exists to prevent.
            total = con.execute(f"select count(*) from ({bare}) t").fetchall()[0][0]
            cur = con.execute(f"select * from ({bare}) t limit {max_rows}")
            columns = [d[0] for d in cur.description]
            rows = cur.fetchall()
        except Exception as e:
            return _remember(cache, key, f"SQL error: {type(e).__name__}: {e}")
        finally:
            con.close()
        return _remember(cache, key, wrap_untrusted(
            f"query:{table}", truncate(_render(columns, rows, total, max_rows))))
