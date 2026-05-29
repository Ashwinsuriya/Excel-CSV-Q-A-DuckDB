"""FastAPI backend: upload spreadsheets, ask questions, serve the static page."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import duckdb
from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app import engine, history
from app.catalog import build_catalog
from app.ingest import (
    DATA_DIR,
    WAREHOUSE_PATH,
    IngestError,
    _sanitize,
    ingest_files,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
UPLOAD_DIR = DATA_DIR / "uploads"


def _load_catalog() -> list[dict]:
    """Build the catalog from the persisted warehouse, or [] if none exists.

    Reads the existing warehouse — never re-runs ingestion. This is what makes
    previously-uploaded data queryable across restarts.
    """
    if not WAREHOUSE_PATH.exists():
        return []
    con = duckdb.connect(str(WAREHOUSE_PATH), read_only=True)
    try:
        return build_catalog(con)
    finally:
        con.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    cat = _load_catalog()
    if cat:
        print(f"Rehydrated {len(cat)} dataset(s) from {WAREHOUSE_PATH}", flush=True)
    yield


app = FastAPI(title="Excel/CSV Q&A", lifespan=lifespan)


class AskRequest(BaseModel):
    question: str


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/catalog")
def catalog() -> dict:
    cat = _load_catalog()
    return {"tables": [t["name"] for t in cat], "catalog": cat}


@app.post("/upload")
async def upload(files: list[UploadFile]) -> dict:
    if not files:
        raise HTTPException(status_code=400, detail="No files provided.")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

    saved: list[Path] = []
    for f in files:
        name = _sanitize(Path(f.filename or "").stem) + Path(f.filename or "").suffix
        dest = UPLOAD_DIR / name
        dest.write_bytes(await f.read())
        saved.append(dest)

    try:
        created = ingest_files(saved)
    except IngestError as exc:
        # Fail loud: surface the exact parse error to the caller.
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {"tables": created, "catalog": _load_catalog()}


@app.get("/history")
def get_history() -> list[dict]:
    return history.recent()


@app.post("/ask")
def ask(req: AskRequest) -> dict:
    question = req.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question is empty.")
    try:
        result = engine.answer(question)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - surface, don't hide
        result = {"answer": "", "sql": "", "rows": [], "error": str(exc)}

    # Persist the turn — a history failure must not break the answer response.
    try:
        history.save(
            question,
            result.get("sql"),
            result.get("answer"),
            result.get("error"),
            result.get("rows"),
        )
    except Exception as exc:  # noqa: BLE001 - log loudly, still return the answer
        print(f"history.save failed: {exc}", flush=True)

    return result
