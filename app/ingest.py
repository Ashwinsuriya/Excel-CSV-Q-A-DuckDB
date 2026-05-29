"""Ingest spreadsheet files into Parquet + DuckDB views.

Each sheet of each file becomes one Parquet file and one DuckDB view named
``{filestem}__{sheet}``. Header rows are detected heuristically (they are rarely
row 0). Anything that cannot be parsed fails loud with a clear error — sheets are
never skipped silently.
"""

from __future__ import annotations

import csv
import os
import re
from pathlib import Path

import duckdb
import pandas as pd
from python_calamine import CalamineWorkbook

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("EXCEL_QA_DATA", str(APP_DIR / "data")))
PARQUET_DIR = DATA_DIR / "parquet"
WAREHOUSE_PATH = DATA_DIR / "warehouse.duckdb"

EXCEL_SUFFIXES = {".xlsx", ".xls", ".xlsm"}
CSV_SUFFIXES = {".csv"}
_HEADER_SCAN_ROWS = 25


class IngestError(Exception):
    """Raised when a file or sheet cannot be parsed. Fail loud, never skip."""


def connect_rw() -> duckdb.DuckDBPyConnection:
    """Writable connection used only for ingestion (creating views)."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return duckdb.connect(str(WAREHOUSE_PATH))


def _is_blank(cell: object) -> bool:
    return cell is None or (isinstance(cell, str) and cell.strip() == "")


def detect_header(rows: list[list[object]]) -> int:
    """Return the index of the most likely header row.

    Heuristic: scan the first rows, find the one that (a) has close to the
    maximum number of non-blank cells, (b) is predominantly text, and (c) is
    followed by at least one row containing data. Junk preamble rows (titles,
    notes) have few non-blank cells and are skipped. Falls back to 0.
    """
    if not rows:
        return 0

    scan = rows[:_HEADER_SCAN_ROWS]
    nonblank_counts = [sum(1 for c in r if not _is_blank(c)) for r in scan]
    max_nonblank = max(nonblank_counts) if nonblank_counts else 0
    if max_nonblank == 0:
        return 0

    for i, row in enumerate(scan):
        nonblank = [c for c in row if not _is_blank(c)]
        if len(nonblank) < max(2, 0.5 * max_nonblank):
            continue
        string_cells = sum(1 for c in nonblank if isinstance(c, str))
        if string_cells / len(nonblank) < 0.5:
            continue
        has_data_below = any(
            any(not _is_blank(c) for c in r) for r in rows[i + 1 : i + 1 + 5]
        )
        if not has_data_below:
            continue
        return i

    return 0


def _dedupe_columns(raw: list[object]) -> list[str]:
    names: list[str] = []
    seen: dict[str, int] = {}
    for idx, cell in enumerate(raw):
        base = str(cell).strip() if not _is_blank(cell) else ""
        if base == "":
            base = f"column_{idx}"
        if base in seen:
            seen[base] += 1
            base = f"{base}_{seen[base]}"
        else:
            seen[base] = 0
        names.append(base)
    return names


def _frame_from_rows(rows: list[list[object]]) -> pd.DataFrame:
    """Build a typed DataFrame from raw Excel rows (calamine returns typed cells)."""
    header_idx = detect_header(rows)
    header = rows[header_idx]
    data = rows[header_idx + 1 :]
    columns = _dedupe_columns(header)

    width = len(columns)
    norm = []
    for r in data:
        r = list(r[:width]) + [None] * (width - len(r))
        norm.append([None if _is_blank(c) else c for c in r])

    df = pd.DataFrame(norm, columns=columns)
    df = df.dropna(how="all")
    return _coerce_dtypes(df)


def _coerce_dtypes(df: pd.DataFrame) -> pd.DataFrame:
    df = df.convert_dtypes()
    # Columns still object after convert_dtypes are mixed-type (e.g. string IDs
    # plus NaN). pyarrow can't write a mixed str/float column, so cast them to a
    # uniform nullable string — IDs stay exact, with no float-precision loss.
    for c in df.columns[df.dtypes.eq("object")]:
        df[c] = df[c].astype("string")
    return df


def _frame_from_csv(path: Path) -> pd.DataFrame:
    """Read a CSV: detect the header on raw rows, then let pandas infer types."""
    with path.open("r", newline="", encoding="utf-8-sig") as fh:
        raw_rows = list(csv.reader(fh))
    if not raw_rows:
        raise IngestError(f"{path.name}: file is empty")
    header_idx = detect_header(raw_rows)
    df = pd.read_csv(path, skiprows=header_idx, encoding="utf-8-sig")
    df.columns = _dedupe_columns(list(df.columns))
    df = df.dropna(how="all")
    return _coerce_dtypes(df)


def _read_sheets(path: Path) -> dict[str, pd.DataFrame]:
    """Return {sheet_name: DataFrame} for one file. Fail loud on any error."""
    suffix = path.suffix.lower()
    if suffix in CSV_SUFFIXES:
        return {"data": _frame_from_csv(path)}

    if suffix in EXCEL_SUFFIXES:
        try:
            wb = CalamineWorkbook.from_path(str(path))
        except Exception as exc:  # noqa: BLE001 - re-raise loud with context
            raise IngestError(f"{path.name}: cannot open workbook: {exc}") from exc

        sheets: dict[str, pd.DataFrame] = {}
        for sheet_name in wb.sheet_names:
            try:
                rows = wb.get_sheet_by_name(sheet_name).to_python()
            except Exception as exc:  # noqa: BLE001
                raise IngestError(
                    f"{path.name} / sheet '{sheet_name}': cannot read: {exc}"
                ) from exc
            if not rows or all(all(_is_blank(c) for c in r) for r in rows):
                continue  # genuinely empty sheet — nothing to register
            sheets[sheet_name] = _frame_from_rows(rows)
        if not sheets:
            raise IngestError(f"{path.name}: no non-empty sheets found")
        return sheets

    raise IngestError(
        f"{path.name}: unsupported file type '{suffix}' "
        f"(expected .csv / .xlsx / .xls / .xlsm)"
    )


def _sanitize(name: str) -> str:
    name = name.strip().lower().replace(" ", "_")
    name = re.sub(r"[^a-z0-9_]", "_", name)
    name = re.sub(r"_+", "_", name).strip("_")
    return name or "unnamed"


def view_name(path: Path, sheet: str) -> str:
    return f"{_sanitize(path.stem)}__{_sanitize(sheet)}"


def ingest_files(paths: list[str | Path]) -> list[str]:
    """Ingest files into Parquet + DuckDB views. Returns the view names created."""
    PARQUET_DIR.mkdir(parents=True, exist_ok=True)
    con = connect_rw()
    created: list[str] = []
    try:
        for raw_path in paths:
            path = Path(raw_path)
            if not path.exists():
                raise IngestError(f"{path}: file not found")
            sheets = _read_sheets(path)
            for sheet_name, df in sheets.items():
                view = view_name(path, sheet_name)
                pq_path = PARQUET_DIR / f"{view}.parquet"
                try:
                    df.to_parquet(pq_path, engine="pyarrow", index=False)
                except Exception as exc:  # noqa: BLE001
                    raise IngestError(
                        f"{path.name} / sheet '{sheet_name}': "
                        f"could not write Parquet: {exc}"
                    ) from exc
                literal = str(pq_path).replace("'", "''")
                con.execute(
                    f'CREATE OR REPLACE VIEW "{view}" AS '
                    f"SELECT * FROM read_parquet('{literal}')"
                )
                created.append(view)
    finally:
        con.close()
    return created


def _main(argv: list[str]) -> int:
    from app.catalog import build_catalog, format_catalog

    if not argv:
        print("usage: python -m app.ingest <file> [<file> ...]")
        return 2

    created = ingest_files(argv)
    print(f"Ingested {len(created)} table(s): {', '.join(created)}\n")

    con = duckdb.connect(str(WAREHOUSE_PATH), read_only=True)
    try:
        print(format_catalog(build_catalog(con)))
        print("\nRow counts:")
        for view in created:
            n = con.execute(f'SELECT count(*) FROM "{view}"').fetchone()[0]
            print(f"  {view}: {n} rows")
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    import sys

    raise SystemExit(_main(sys.argv[1:]))
