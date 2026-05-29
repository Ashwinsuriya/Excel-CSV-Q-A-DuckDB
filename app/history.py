"""Conversation-history store (SQLite, stdlib).

Kept deliberately separate from the analytical DuckDB warehouse. Lives at
``<DATA_DIR>/history.db`` (the same data dir the rest of the app uses). Only a
capped preview of result rows is stored, to keep the file small.
"""

from __future__ import annotations

import datetime
import json
import sqlite3

from app.ingest import DATA_DIR

DB = DATA_DIR / "history.db"
_PREVIEW_ROWS = 20
_PREVIEW_MAXLEN = 8000


def _conn() -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB)
    c.execute(
        """CREATE TABLE IF NOT EXISTS qa(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL, question TEXT NOT NULL,
            sql TEXT, answer TEXT, error TEXT, preview TEXT)"""
    )
    return c


def save(question, sql, answer, error, rows_preview) -> None:
    preview = json.dumps((rows_preview or [])[:_PREVIEW_ROWS])[:_PREVIEW_MAXLEN]
    with _conn() as c:
        c.execute(
            "INSERT INTO qa(ts,question,sql,answer,error,preview) "
            "VALUES(?,?,?,?,?,?)",
            (
                datetime.datetime.now().isoformat(timespec="seconds"),
                question,
                sql,
                answer,
                error,
                preview,
            ),
        )


def _parse_preview(raw):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # Truncated/corrupt preview shouldn't break the history view — surface
        # it loudly but keep serving the rest of the turn.
        print(f"history: could not parse stored preview ({len(raw)} chars)", flush=True)
        return None


def recent(limit: int = 50) -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT ts,question,sql,answer,error,preview FROM qa "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [
        {
            "ts": r[0],
            "question": r[1],
            "sql": r[2],
            "answer": r[3],
            "error": r[4],
            "preview": _parse_preview(r[5]),
        }
        for r in rows
    ]
