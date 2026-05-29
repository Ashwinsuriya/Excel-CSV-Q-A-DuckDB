# Spreadsheet Q&A — DuckDB + text-to-SQL

Upload one or more spreadsheets (`.xlsx` / `.xls` / `.csv`) and ask natural-language
questions about them. Questions are answered by generating DuckDB SQL against the
uploaded data, executing it on a read-only connection, and synthesizing a reply.
The raw data never goes to the model — only the schema, and only the small result
set comes back for phrasing.

## LLM — bring your own API key

This app calls the Anthropic API, so you supply your own key:

```bash
export ANTHROPIC_API_KEY=sk-ant-...
```

`MODEL` (default `claude-sonnet-4-6`) selects the model; set it to any full
Anthropic model string. If `ANTHROPIC_API_KEY` is unset, the app fails loud
rather than silently degrading.

## Run

```bash
uv run uvicorn app.app:app --port 8000
# open http://localhost:8000
```

## Batch questions

Put one question per line in `questions.txt` (blank lines and `#` comments are
skipped), then `uv run python scripts/run_questions.py` to answer them all and
write `answers.md` (full result tables) + `answers.json`.

## Tests

```bash
uv run pytest -q
```
