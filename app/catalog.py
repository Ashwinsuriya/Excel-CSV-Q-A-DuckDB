"""Build the schema catalog the LLM sees.

This is the *only* data-derived information sent to the model: table names,
columns with their DuckDB types, and a few sample values per column. Raw rows
are never included.
"""

from __future__ import annotations

import duckdb

_SAMPLES_PER_COLUMN = 5
_SAMPLE_MAXLEN = 40


def _list_views(con: duckdb.DuckDBPyConnection) -> list[str]:
    rows = con.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'main' AND table_type = 'VIEW' "
        "ORDER BY table_name"
    ).fetchall()
    return [r[0] for r in rows]


def _columns(con: duckdb.DuckDBPyConnection, view: str) -> list[tuple[str, str]]:
    rows = con.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = 'main' AND table_name = ? "
        "ORDER BY ordinal_position",
        [view],
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


def _samples(con: duckdb.DuckDBPyConnection, view: str, column: str) -> list[str]:
    rows = con.execute(
        f'SELECT DISTINCT "{column}" FROM "{view}" '
        f'WHERE "{column}" IS NOT NULL LIMIT {_SAMPLES_PER_COLUMN}'
    ).fetchall()
    out = []
    for (val,) in rows:
        s = str(val)
        if len(s) > _SAMPLE_MAXLEN:
            s = s[:_SAMPLE_MAXLEN] + "…"
        out.append(s)
    return out


def _row_count(con: duckdb.DuckDBPyConnection, view: str) -> int:
    return con.execute(f'SELECT count(*) FROM "{view}"').fetchone()[0]


def build_catalog(con: duckdb.DuckDBPyConnection) -> list[dict]:
    """Return [{name, row_count, columns: [{name, dtype, samples}]}] per view."""
    catalog = []
    for view in _list_views(con):
        cols = [
            {"name": name, "dtype": dtype, "samples": _samples(con, view, name)}
            for name, dtype in _columns(con, view)
        ]
        catalog.append(
            {"name": view, "row_count": _row_count(con, view), "columns": cols}
        )
    return catalog


def format_catalog(catalog: list[dict]) -> str:
    """Render the catalog as compact text for the LLM prompt."""
    if not catalog:
        return "(no tables loaded)"
    blocks = []
    for table in catalog:
        lines = [f"Table: {table['name']}"]
        for col in table["columns"]:
            samples = ", ".join(col["samples"]) if col["samples"] else "(no values)"
            lines.append(f"  - {col['name']} ({col['dtype']}) e.g. {samples}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
