"""Test setup: route the warehouse to a throwaway temp dir before app imports."""

import os
import tempfile
from pathlib import Path

# Must run before any `app.*` import so DATA_DIR picks up the temp location.
os.environ["EXCEL_QA_DATA"] = tempfile.mkdtemp(prefix="excel_qa_test_")

import openpyxl  # noqa: E402
import pytest  # noqa: E402


@pytest.fixture
def sales_xlsx(tmp_path: Path) -> Path:
    """An .xlsx with a junk preamble before the header and two sheets."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "q1"
    ws.append(["Quarterly Sales Report"])
    ws.append([])
    ws.append(["region", "product", "units", "revenue"])
    ws.append(["West", "Widget", 10, 100])
    ws.append(["East", "Widget", 5, 50])
    ws.append(["West", "Gadget", 2, 40])
    ws2 = wb.create_sheet("q2")
    ws2.append(["region", "product", "units", "revenue"])
    ws2.append(["West", "Widget", 7, 70])
    path = tmp_path / "sales.xlsx"
    wb.save(path)
    return path


@pytest.fixture
def products_csv(tmp_path: Path) -> Path:
    path = tmp_path / "products.csv"
    path.write_text(
        "Generated 2026\nproduct,category,price\nWidget,Tools,10\nGadget,Tools,20\n"
    )
    return path


@pytest.fixture
def mixed_id_xlsx(tmp_path: Path) -> Path:
    """A sheet whose submission_id mixes string IDs with a missing (NaN) value —
    the case that previously broke the Parquet write."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "analysis_view_part1"
    ws.append(["submission_id", "score"])
    ws.append(["abc123", 1])
    ws.append([None, 2])  # missing id -> NaN in an otherwise-string column
    ws.append(["def456", 3])
    path = tmp_path / "submissions.xlsx"
    wb.save(path)
    return path
