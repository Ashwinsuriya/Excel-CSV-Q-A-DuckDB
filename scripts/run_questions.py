#!/usr/bin/env python
"""Batch-run a list of questions against the already-ingested warehouse.

Reads ``questions.txt`` (one question per line; blank lines and lines starting
with ``#`` are skipped), calls the existing ``engine.answer()`` for each question
sequentially — the same path the app uses (SQL gen -> read-only execute -> repair
loop -> synthesize) — and writes results INCREMENTALLY to ``answers.md`` and
``answers.json`` so a crash midway never loses completed work.

A single question's failure is recorded and the batch continues; it never aborts
the whole run. If the warehouse has no tables, it exits loud rather than emitting
a pile of "no data" answers.

Run:  uv run python scripts/run_questions.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# Make the project root importable when invoked directly as a script.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import engine  # noqa: E402
from app.catalog import build_catalog  # noqa: E402

QUESTIONS = ROOT / "questions.txt"
MD = ROOT / "answers.md"
JSON = ROOT / "answers.json"


def load_questions(path: Path) -> list[str]:
    if not path.exists():
        sys.exit(
            f"ERROR: questions file not found: {path}\n"
            "Create it (one question per line; blank lines and # comments are "
            "skipped) and re-run."
        )
    questions = []
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        questions.append(s)
    if not questions:
        sys.exit(f"ERROR: no questions found in {path} (all blank or comments).")
    return questions


def ensure_tables() -> list[dict]:
    """Fail loud if there's nothing to query, instead of answering "no data" N times."""
    try:
        con = engine.connect_ro()
    except FileNotFoundError as exc:
        sys.exit(f"ERROR: {exc}\nUpload your files in the app first, then re-run.")
    try:
        catalog = build_catalog(con)
    finally:
        con.close()
    if not catalog:
        sys.exit(
            "ERROR: the warehouse has no tables. Upload your files in the app "
            "first, then re-run."
        )
    return catalog


def _cell(v) -> str:
    if v is None:
        return ""
    return str(v).replace("|", "\\|").replace("\n", " ")


def md_table(rows: list[dict]) -> str:
    """Render the FULL result set as a Markdown table (all rows, no preview)."""
    if not rows:
        return "_(no rows returned)_"
    cols = list(rows[0].keys())
    head = "| " + " | ".join(cols) + " |"
    sep = "| " + " | ".join("---" for _ in cols) + " |"
    body = ["| " + " | ".join(_cell(r.get(c)) for c in cols) + " |" for r in rows]
    return "\n".join([head, sep, *body])


def _append_md(idx: int, total: int, rec: dict) -> None:
    rows = rec["rows"]
    parts = [
        f"## [{idx}/{total}] {rec['question']}",
        "",
        "**SQL**",
        "",
        "```sql",
        rec["sql"] or "(none generated)",
        "```",
        "",
        "**Answer**",
        "",
        rec["answer"] or "_(no answer)_",
        "",
        f"**Result ({len(rows)} rows)**",
        "",
        md_table(rows),
        "",
    ]
    if rec["error"]:
        parts += ["**Error**", "", f"```\n{rec['error']}\n```", ""]
    parts += ["---", ""]
    with open(MD, "a", encoding="utf-8") as f:
        f.write("\n".join(parts) + "\n")
        f.flush()


def main() -> None:
    questions = load_questions(QUESTIONS)
    catalog = ensure_tables()
    total = len(questions)
    print(
        f"Loaded {total} question(s); warehouse has {len(catalog)} table(s).",
        flush=True,
    )

    # Start answers.md fresh with a header; questions are appended incrementally.
    with open(MD, "w", encoding="utf-8") as f:
        table_names = ", ".join(t["name"] for t in catalog)
        f.write(
            f"# Batch answers\n\n{total} questions over {len(catalog)} "
            f"tables ({table_names}).\n\n"
        )

    results: list[dict] = []
    answered = errored = 0
    for idx, q in enumerate(questions, 1):
        print(f"[{idx}/{total}] {q[:80]}", flush=True)
        try:
            res = engine.answer(q)
        except Exception as exc:  # noqa: BLE001 - record and keep going
            res = {
                "answer": "",
                "sql": "",
                "rows": [],
                "error": f"engine.answer raised: {exc}",
            }
        rec = {
            "question": q,
            "sql": res.get("sql"),
            "answer": res.get("answer"),
            "rows": res.get("rows") or [],
            "error": res.get("error"),
        }
        results.append(rec)
        if rec["error"]:
            errored += 1
            print(f"    ERROR: {str(rec['error'])[:120]}", flush=True)
        else:
            answered += 1

        # Persist after every question so a crash never loses prior work.
        _append_md(idx, total, rec)
        with open(JSON, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2, default=str)
            f.flush()

    print(
        f"\nDone. answered={answered}, errored={errored}, total={total}",
        flush=True,
    )
    print(f"  -> {MD}\n  -> {JSON}", flush=True)


if __name__ == "__main__":
    main()
