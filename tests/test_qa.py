"""Tests for the spreadsheet Q&A app.

Covered (per acceptance criteria):
- detect_header skips junk preamble rows.
- the question-answering connection is read-only (DROP/DELETE fail).
- end-to-end: ingest a fixture and run engine.answer with a stubbed model.
"""

from pathlib import Path

import duckdb
import pytest

from app import engine
from app.engine import connect_ro
from app.ingest import detect_header, ingest_files


def test_detect_header_skips_junk_preamble():
    rows = [
        ["Quarterly Sales Report", None, None, None],
        [None, None, None, None],
        ["region", "product", "units", "revenue"],
        ["West", "Widget", 10, 100.0],
        ["East", "Gadget", 2, 40.0],
    ]
    # The real header is row 2 — a title row and a blank row precede it.
    assert detect_header(rows) == 2


def test_detect_header_first_row():
    rows = [["a", "b", "c"], [1, 2, 3]]
    assert detect_header(rows) == 0


def test_query_connection_is_read_only(products_csv: Path):
    ingest_files([products_csv])
    con = connect_ro()
    try:
        # Confirm the view is queryable through the read-only connection.
        assert con.execute('SELECT count(*) FROM "products__data"').fetchone()[0] == 2

        # DDL/DML must be physically rejected by the read-only connection,
        # not merely by string filtering.
        with pytest.raises(duckdb.Error):
            con.execute('DROP VIEW "products__data"')
        with pytest.raises(duckdb.Error):
            con.execute('DELETE FROM "products__data"')
        with pytest.raises(duckdb.Error):
            con.execute(
                'CREATE TABLE evil AS SELECT * FROM "products__data"'
            )
    finally:
        con.close()


# The SQL-generation call carries the schema in its system prompt; the synthesis
# call does not. Tests branch on that to return the right canned text.
def _is_sql_call(system: str) -> bool:
    return "Schema:" in system


def test_complete_requires_api_key(monkeypatch):
    # The app uses the Anthropic API; a missing key must fail loud, not degrade.
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        engine._complete("sys", "prompt")


def test_end_to_end_answer(monkeypatch, sales_xlsx: Path):
    ingest_files([sales_xlsx])

    sql = 'SELECT sum(revenue) AS total FROM "sales__q1"'

    def fake_complete(system, prompt):
        return sql if _is_sql_call(system) else "Total revenue is 190."

    monkeypatch.setattr(engine, "_complete", fake_complete)

    result = engine.answer("What is the total revenue in q1?")

    assert result["error"] is None
    assert result["sql"] == sql
    assert result["rows"] == [{"total": 190}]
    assert "190" in result["answer"]


def test_repair_loop_recovers_from_bad_sql(monkeypatch, products_csv: Path):
    ingest_files([products_csv])

    bad = 'SELECT * FROM "does_not_exist"'
    good = 'SELECT count(*) AS n FROM "products__data"'
    calls = {"sql": 0}

    def fake_complete(system, prompt):
        if _is_sql_call(system):
            calls["sql"] += 1
            return bad if calls["sql"] == 1 else good
        return "There are 2 products."

    monkeypatch.setattr(engine, "_complete", fake_complete)

    result = engine.answer("How many products are there?")

    assert result["error"] is None
    assert result["sql"] == good
    assert result["rows"] == [{"n": 2}]


def test_mixed_string_nan_column_ingests_as_string(mixed_id_xlsx: Path):
    # Previously failed loud at the Parquet write: a column of string IDs with a
    # NaN stays object after convert_dtypes and pyarrow can't write mixed types.
    ingest_files([mixed_id_xlsx])

    con = connect_ro()
    try:
        dtype = con.execute(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_name = 'submissions__analysis_view_part1' "
            "AND column_name = 'submission_id'"
        ).fetchone()[0]
        assert dtype == "VARCHAR"
        ids = con.execute(
            'SELECT submission_id FROM "submissions__analysis_view_part1" '
            "ORDER BY score"
        ).fetchall()
        assert ids == [("abc123",), (None,), ("def456",)]
    finally:
        con.close()


def test_catalog_reports_row_count(sales_xlsx: Path):
    from app.catalog import build_catalog

    ingest_files([sales_xlsx])
    con = connect_ro()
    try:
        catalog = build_catalog(con)
    finally:
        con.close()

    by_name = {t["name"]: t for t in catalog}
    # q1 has exactly 3 data rows under the header; q2 has 1.
    assert by_name["sales__q1"]["row_count"] == 3
    assert by_name["sales__q2"]["row_count"] == 1


def test_history_roundtrip():
    from app import history

    q = "unique-roundtrip-question-42"
    history.save(
        q,
        'SELECT 42 AS n',
        "The answer is 42.",
        None,
        [{"n": 42}],
    )
    turn = history.recent()[0]
    assert turn["question"] == q
    assert turn["sql"] == "SELECT 42 AS n"
    assert turn["answer"] == "The answer is 42."
    assert turn["error"] is None
    assert turn["preview"] == [{"n": 42}]
    assert turn["ts"]  # a timestamp was recorded


def test_rehydration_after_restart(sales_xlsx: Path):
    from fastapi.testclient import TestClient

    from app.app import app

    # Data is ingested into the persisted warehouse...
    ingest_files([sales_xlsx])

    # ...then a "fresh" server (new TestClient → startup) sees it without upload.
    with TestClient(app) as client:
        data = client.get("/catalog").json()

    assert "sales__q1" in data["tables"]
    assert any(t["name"] == "sales__q1" for t in data["catalog"])
