"""Text-to-SQL engine: generate DuckDB SQL from a question, execute it against a
read-only connection, repair on error, and synthesize a natural-language answer.

The raw data never reaches the model. Only the schema catalog goes into context,
and only the (small) result set comes back for phrasing.
"""

from __future__ import annotations

import os
import re

import duckdb

from app.catalog import build_catalog, format_catalog
from app.ingest import WAREHOUSE_PATH

MODEL = os.getenv("MODEL", "claude-sonnet-4-6")  # full Anthropic model string
_MAX_ATTEMPTS = 3
_RESULT_ROWS_FOR_MODEL = 100

_SQL_SYSTEM = """You are a DuckDB SQL expert. Given a database schema and a \
question, return a SINGLE DuckDB SQL query that answers it.

Rules:
- Output ONLY the SQL query. No prose, no explanation, no markdown fences.
- Use only the tables and columns listed in the schema.
- Table and column names that contain special characters must be double-quoted.
- This is a read-only connection: never write DDL or DML (no INSERT/UPDATE/\
DELETE/CREATE/DROP/ATTACH/COPY/PRAGMA).
- Prefer explicit column lists over SELECT * for aggregations.
- When a question spans multiple tables, JOIN them on the obvious shared keys."""

_ANSWER_SYSTEM = """You answer questions about tabular data. You are given the \
user's question, the SQL that was run, and the result set. Write a concise, \
direct natural-language answer based ONLY on the result set. Do not invent \
numbers. If the result set is empty, say no matching data was found."""


def _complete(system: str, prompt: str) -> str:
    """Run one completion through the Anthropic API (bring your own API key).

    Reads ANTHROPIC_API_KEY from the environment. Fails loud if it is unset
    rather than silently degrading.
    """
    import anthropic

    if not os.getenv("ANTHROPIC_API_KEY"):
        raise RuntimeError(
            "ANTHROPIC_API_KEY is not set. This app uses the Anthropic API — "
            "set your API key before asking questions."
        )
    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
    msg = client.messages.create(
        model=MODEL,
        max_tokens=1024,
        system=system,
        messages=[{"role": "user", "content": prompt}],
    )
    return msg.content[0].text.strip()


def connect_ro() -> duckdb.DuckDBPyConnection:
    """Read-only connection for question-answering. Generated SQL physically
    cannot run DDL/DML through this connection."""
    if not WAREHOUSE_PATH.exists():
        raise FileNotFoundError(
            "No data has been uploaded yet — upload a file before asking questions."
        )
    return duckdb.connect(str(WAREHOUSE_PATH), read_only=True)


def _route(question: str) -> str:
    """Decide how to handle a question.

    v1 always routes to the text-to-SQL path. Extension seam: a future version
    could detect fuzzy/free-text questions ("find reviews that mention X") and
    route them to a semantic/embedding path instead of SQL.
    """
    return "sql"


def _strip_sql(text: str) -> str:
    text = text.strip()
    fence = re.match(r"^```(?:sql)?\s*(.*?)\s*```$", text, re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    return text


def _generate_sql(catalog_text: str, question: str, prior: dict | None) -> str:
    system = f"{_SQL_SYSTEM}\n\nSchema:\n{catalog_text}"
    prompt = f"Question: {question}"
    if prior is not None:
        prompt += (
            f"\n\nYour previous query:\n{prior['sql']}\n\n"
            f"failed with this DuckDB error:\n{prior['error']}\n"
            "Return a corrected SQL query."
        )
    return _strip_sql(_complete(system, prompt))


def _rows_to_markdown(columns: list[str], rows: list[tuple], limit: int) -> str:
    if not rows:
        return "(no rows)"
    shown = rows[:limit]
    head = "| " + " | ".join(columns) + " |"
    sep = "| " + " | ".join("---" for _ in columns) + " |"
    body = [
        "| " + " | ".join("" if v is None else str(v) for v in r) + " |"
        for r in shown
    ]
    out = "\n".join([head, sep, *body])
    if len(rows) > limit:
        out += f"\n\n(showing {limit} of {len(rows)} rows)"
    return out


def _synthesize(question: str, sql: str, result_md: str) -> str:
    prompt = f"Question: {question}\n\nSQL:\n{sql}\n\nResult:\n{result_md}"
    return _complete(_ANSWER_SYSTEM, prompt).strip()


def answer(question: str) -> dict:
    """Answer a question. Returns {answer, sql, rows, error}.

    On execution error, the SQL is regenerated with the error fed back, up to
    _MAX_ATTEMPTS times. If all attempts fail, error is populated and answer/rows
    are empty — failures are surfaced, never hidden.
    """
    result = {"answer": "", "sql": "", "rows": [], "error": None}

    if _route(question) != "sql":  # pragma: no cover - reserved extension path
        result["error"] = "Non-SQL routing is not implemented in v1."
        return result

    con = connect_ro()
    try:
        catalog_text = format_catalog(build_catalog(con))
        prior = None
        last_error = None

        for _ in range(_MAX_ATTEMPTS):
            sql = _generate_sql(catalog_text, question, prior)
            result["sql"] = sql
            try:
                cur = con.execute(sql)
                columns = [d[0] for d in cur.description]
                data = cur.fetchall()
            except Exception as exc:  # noqa: BLE001 - feed back to the model
                last_error = str(exc)
                prior = {"sql": sql, "error": last_error}
                continue

            rows = [dict(zip(columns, r)) for r in data]
            result["rows"] = rows
            result_md = _rows_to_markdown(columns, data, _RESULT_ROWS_FOR_MODEL)
            result["answer"] = _synthesize(question, sql, result_md)
            return result

        result["error"] = f"SQL failed after {_MAX_ATTEMPTS} attempts: {last_error}"
        return result
    finally:
        con.close()
