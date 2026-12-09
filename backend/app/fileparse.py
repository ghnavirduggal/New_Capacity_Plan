"""Turn CSV / JSON / XLSX bytes into rows (list of dicts), with the same guards
as the manual upload endpoint: UTF-8 only, row cap, zip-bomb guard for .xlsx,
and a cap on columns and on total cells so the work per file is bounded
(round-3 review RA-7). Parsing is CPU-bound: async callers must run it in a
worker thread (``run_in_threadpool``), never on the event loop."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from typing import Any

from fastapi import HTTPException

from .store import MAX_ROWS, as_rows

FORMATS = ("csv", "json", "xlsx")
MAX_COLUMNS = 1000
MAX_CELLS = 2_000_000


def _too_big(what: str) -> HTTPException:
    return HTTPException(413, f"File is too large to process: {what} (at most {MAX_COLUMNS:,} columns and "
                              f"{MAX_CELLS:,} cells; split it into smaller files)")


def _check_cells(rows: list[dict]) -> list[dict]:
    cells = 0
    for r in rows:
        n = len(r)
        if n > MAX_COLUMNS:
            raise _too_big(f"{n:,} columns")
        cells += n
        if cells > MAX_CELLS:
            raise _too_big("more than the cell limit")
    return rows


def parse_table(data: bytes, fmt: str) -> list[dict]:
    fmt = (fmt or "").lower()
    if fmt == "csv":
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise HTTPException(422, "CSV must be UTF-8") from None
        sample = text[:4096]
        delim = "\t" if sample.split("\n", 1)[0].count("\t") > sample.split("\n", 1)[0].count(",") else ","
        reader = csv.DictReader(io.StringIO(text), delimiter=delim)
        if len(reader.fieldnames or []) > MAX_COLUMNS:
            raise _too_big(f"{len(reader.fieldnames or []):,} columns")
        out, cells, width = [], 0, max(len(reader.fieldnames or []), 1)
        for r in reader:
            cells += width
            if cells > MAX_CELLS:
                raise _too_big("more than the cell limit")
            out.append(dict(r))
        return as_rows(out)
    if fmt == "json":
        try:
            doc: Any = json.loads(data.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            raise HTTPException(422, "Not valid UTF-8 JSON") from None
        if isinstance(doc, dict):
            doc = doc.get("rows", doc.get("data"))
        if not isinstance(doc, list):
            raise HTTPException(422, "JSON must be a list of objects, or an object with a 'rows' list")
        _check_cells([r for r in doc if isinstance(r, dict)])
        return as_rows(doc)
    if fmt == "xlsx":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                total = sum(i.file_size for i in zf.infolist())
                if total > 200 * 1024 * 1024 or any(i.file_size > 100 * i.compress_size + 1024 * 1024 for i in zf.infolist()):
                    raise HTTPException(413, "Spreadsheet expands too much (possible zip bomb)")
        except zipfile.BadZipFile:
            raise HTTPException(422, "Not a valid .xlsx file") from None
        from openpyxl import load_workbook

        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            ws = wb.worksheets[0]
        except Exception:  # noqa: BLE001 - any openpyxl failure means "not a workbook" (RC5-1)
            raise HTTPException(422, "Not a valid .xlsx file") from None
        try:
            it = ws.iter_rows(values_only=True)
            header = [str(h).strip() if h is not None else f"col{i}" for i, h in enumerate(next(it, []) or [])]
            if len(header) > MAX_COLUMNS:
                raise _too_big(f"{len(header):,} columns")
            rows = []
            cells = 0
            for values in it:
                if len(rows) >= MAX_ROWS:
                    break
                cells += max(len(values or ()), 1)
                if cells > MAX_CELLS:
                    raise _too_big("more than the cell limit")
                if values and any(v not in (None, "") for v in values):
                    rows.append(dict(zip(header, values)))
        finally:
            wb.close()
        return as_rows(rows)
    raise HTTPException(422, f"format must be one of {', '.join(FORMATS)}")


def apply_mapping(rows: list[dict], mapping: dict[str, str] | None) -> list[dict]:
    """Rename source columns to the field names the upload expects (case-insensitive
    on the source name). Unmapped columns are kept, so the usual aliases still work."""
    if not mapping:
        return rows
    low = {str(k).strip().lower(): str(v).strip() for k, v in mapping.items() if str(k).strip() and str(v).strip()}
    out = []
    for r in rows:
        rec: dict = {}
        for k, v in r.items():
            target = low.get(str(k).strip().lower())
            if target:
                rec[target] = v
            elif k not in rec:
                rec[k] = v
        out.append(rec)
    return out
