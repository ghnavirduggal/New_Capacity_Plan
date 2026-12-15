"""Turn CSV / JSON / XLSX bytes into rows (list of dicts), with the same guards
as the manual upload endpoint: UTF-8 only, row cap, zip-bomb guard for .xlsx,
and a cap on columns and on total cells so the work per file is bounded
(round-3 review RA-7). Parsing is CPU-bound: async callers must run it in a
worker thread (``run_in_threadpool``), never on the event loop."""

from __future__ import annotations

import csv
import io
import json
import re
import threading
import zipfile
from typing import Any

from fastapi import HTTPException

from .store import MAX_ROWS, as_rows

FORMATS = ("csv", "json", "xlsx")
MAX_COLUMNS = 1000
MAX_CELLS = 2_000_000
# Uncompressed size limits per .xlsx part (review RA5-7). openpyxl reads the whole
# shared-string table into memory before the first row, so a 7 MB file whose strings
# expand to 200 MB used to cost ~1.5 GB of RAM and a minute of CPU.
XLSX_MAX_TOTAL = 100 * 1024 * 1024
XLSX_MAX_SHARED_STRINGS = 32 * 1024 * 1024
XLSX_MAX_SHEET = 64 * 1024 * 1024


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


def _expands_too_much() -> HTTPException:
    return HTTPException(413, "Spreadsheet expands too much when unpacked (possible zip bomb); "
                              "save it as CSV or split it into smaller files")


# A shared-string element, as an XML parser sees it: <si>, <si/>, <si attr>, <si\t...>,
# and namespace-prefixed <x:si> (review RA6-1: counting only b"<si>" and b"<si " missed
# the others).
_SI = re.compile(rb"<(?:[A-Za-z_][\w.-]*:)?si[\s/>]")
_SI_TAIL = 64   # bytes kept between chunks: longer than any match, so none is lost


def _declared_parts(zf: zipfile.ZipFile) -> tuple[str | None, set[str]]:
    """The shared-string part and the worksheet parts, found exactly as openpyxl finds
    them: by content type in [Content_Types].xml, NOT by file name (review RA6-1: a
    renamed shared-string part skipped the size and count caps)."""
    from openpyxl.packaging.manifest import Manifest
    from openpyxl.xml.constants import ARC_CONTENT_TYPES, SHARED_STRINGS, WORKSHEET_TYPE
    from openpyxl.xml.functions import fromstring

    try:
        info = zf.getinfo(ARC_CONTENT_TYPES)
    except KeyError:
        raise HTTPException(422, "Not a valid .xlsx file") from None
    if info.file_size > 4 * 1024 * 1024:
        raise _expands_too_much()
    try:
        manifest = Manifest.from_tree(fromstring(zf.read(info)))
    except Exception:  # noqa: BLE001 - an unreadable manifest is not a workbook
        raise HTTPException(422, "Not a valid .xlsx file") from None
    shared = manifest.find(SHARED_STRINGS)
    sheets = {t.PartName.lstrip("/") for t in manifest.findall(WORKSHEET_TYPE)}
    return (shared.PartName.lstrip("/") if shared is not None else None), sheets


def _check_xlsx_parts(zf: zipfile.ZipFile) -> None:
    """Refuse a workbook whose parts unpack too large, and count shared strings by
    streaming through them (stops at the limit) before openpyxl loads them all."""
    infos = zf.infolist()
    if sum(i.file_size for i in infos) > XLSX_MAX_TOTAL:
        raise _expands_too_much()
    shared_name, sheets = _declared_parts(zf)
    shared: list[zipfile.ZipInfo] = []
    for i in infos:
        if i.file_size > 100 * i.compress_size + 1024 * 1024:
            raise _expands_too_much()
        # The declared part (what openpyxl loads) and, for safety, any part with the usual name.
        if i.filename == shared_name or i.filename.lower().endswith("sharedstrings.xml"):
            if i.file_size > XLSX_MAX_SHARED_STRINGS:
                raise _expands_too_much()
            shared.append(i)
        elif i.filename in sheets or "/worksheets/" in i.filename.lower():
            if i.file_size > XLSX_MAX_SHEET:
                raise _expands_too_much()
        elif i.file_size > XLSX_MAX_SHARED_STRINGS:
            # No styles, theme or relationship part is anywhere near this: whatever a
            # future reader might load from it, it is refused (belt and braces).
            raise _expands_too_much()
    if shared_name is not None and shared_name not in {i.filename for i in shared}:
        raise HTTPException(422, "Not a valid .xlsx file")
    for part in shared:
        _count_shared_strings(zf, part)


def _count_shared_strings(zf: zipfile.ZipFile, part: zipfile.ZipInfo) -> None:
    count, tail = 0, b""
    with zf.open(part) as fh:   # the declared size is checked by zipfile while reading
        while chunk := fh.read(1024 * 1024):
            buf = tail + chunk
            # A match ending inside the kept tail was counted with the previous chunk.
            count += sum(1 for m in _SI.finditer(buf) if m.end() > len(tail))
            tail = buf[-_SI_TAIL:]
            if count > MAX_CELLS:
                raise _too_big("more shared strings than the cell limit")


# Spreadsheet parsing is memory-heavy (openpyxl holds the shared strings): at most this
# many at once in one process, whoever sends them (review RA6-1), and one at a time per
# person or API key.
XLSX_PARSE_CONCURRENCY = 2
XLSX_PARSE_WAIT_SECONDS = 30
_XLSX_SLOTS = threading.BoundedSemaphore(XLSX_PARSE_CONCURRENCY)
_PARSING: set[str] = set()
_PARSING_LOCK = threading.Lock()


def parse_upload(who: str, data: bytes, fmt: str) -> list[dict]:
    """parse_table for one caller (a person or an API key): refuses a second file from
    the same caller while one is being read (429). Blocking: run it in a worker thread."""
    with _PARSING_LOCK:
        if who in _PARSING:
            raise HTTPException(429, "Another of your files is still being read; wait for it to finish.")
        _PARSING.add(who)
    try:
        return parse_table(data, fmt)
    finally:
        with _PARSING_LOCK:
            _PARSING.discard(who)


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
                _check_xlsx_parts(zf)
        except zipfile.BadZipFile:
            raise HTTPException(422, "Not a valid .xlsx file") from None
        if not _XLSX_SLOTS.acquire(timeout=XLSX_PARSE_WAIT_SECONDS):
            raise HTTPException(503, "The server is busy reading other spreadsheets; try again in a minute.",
                                headers={"Retry-After": "30"})
        try:
            return _read_xlsx(data)
        finally:
            _XLSX_SLOTS.release()
    raise HTTPException(422, f"format must be one of {', '.join(FORMATS)}")


def _read_xlsx(data: bytes) -> list[dict]:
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
                cells += max(len(values or ()), 1)
                if cells > MAX_CELLS:
                    raise _too_big("more than the cell limit")
                if values and any(v not in (None, "") for v in values):
                    if len(rows) >= MAX_ROWS:
                        # Refused like an over-long CSV or JSON file, never cut short (RC6-2).
                        raise HTTPException(413, f"Too many rows (max {MAX_ROWS:,}); split the file")
                    rows.append(dict(zip(header, values)))
        finally:
            wb.close()
        return as_rows(rows)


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
