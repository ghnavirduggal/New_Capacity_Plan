"""Turn CSV / JSON / XLSX bytes into rows (list of dicts), with the same guards
as the manual upload endpoint: UTF-8 only, row cap, zip-bomb guard for .xlsx."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from typing import Any

from fastapi import HTTPException

from .store import MAX_ROWS, as_rows

FORMATS = ("csv", "json", "xlsx")


def parse_table(data: bytes, fmt: str) -> list[dict]:
    fmt = (fmt or "").lower()
    if fmt == "csv":
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise HTTPException(422, "CSV must be UTF-8") from None
        sample = text[:4096]
        delim = "\t" if sample.split("\n", 1)[0].count("\t") > sample.split("\n", 1)[0].count(",") else ","
        return as_rows([dict(r) for r in csv.DictReader(io.StringIO(text), delimiter=delim)])
    if fmt == "json":
        try:
            doc: Any = json.loads(data.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            raise HTTPException(422, "Not valid UTF-8 JSON") from None
        if isinstance(doc, dict):
            doc = doc.get("rows", doc.get("data"))
        if not isinstance(doc, list):
            raise HTTPException(422, "JSON must be a list of objects, or an object with a 'rows' list")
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

        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            ws = wb.worksheets[0]
            it = ws.iter_rows(values_only=True)
            header = [str(h).strip() if h is not None else f"col{i}" for i, h in enumerate(next(it, []) or [])]
            rows = []
            for values in it:
                if len(rows) >= MAX_ROWS:
                    break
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
