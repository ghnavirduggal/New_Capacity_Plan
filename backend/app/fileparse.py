"""Turn CSV / JSON / XLSX bytes into rows (list of dicts), with the same guards
as the manual upload endpoint: UTF-8 only, row cap, zip-bomb guard for .xlsx,
and a cap on columns and on total cells so the work per file is bounded
(round-3 review RA-7). Parsing is CPU-bound: async callers must run it in a
worker thread (``run_in_threadpool``), never on the event loop."""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import threading
import zipfile
from typing import Any

from fastapi import HTTPException

from .api_route import decode_json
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
# Every other part openpyxl parses in full before the first row (review RA7-4): the
# stylesheet becomes one Python object per <font>/<xf>/..., so a 3.5 MB upload whose
# styles unpacked to 28 MB cost 0.9 GB. Real workbooks' styles are a few hundred KB and
# Excel itself stops at about 64,000 cell formats.
XLSX_MAX_STYLES = 8 * 1024 * 1024
XLSX_MAX_STYLE_ELEMENTS = {b"xf": 70_000, b"font": 20_000, b"fill": 20_000, b"border": 20_000, b"numFmt": 20_000,
                           b"dxf": 20_000}
XLSX_MAX_WORKBOOK = 2 * 1024 * 1024     # the workbook part, document properties
XLSX_MAX_OTHER_XML = 4 * 1024 * 1024    # any other XML part (theme, relationships, links ...)
_STYLE_EL = re.compile(rb"<(?:[A-Za-z_][\w.-]*:)?(xf|font|fill|border|numFmt|dxf)[\s/>]")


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


def _declared_parts(zf: zipfile.ZipFile) -> tuple[str | None, set[str], set[str], set[str]]:
    """The shared-string part, the worksheet parts, the stylesheet parts and the parts read
    whole as the workbook or its properties, found as openpyxl finds them: by content type
    in [Content_Types].xml or by the fixed name it reads, NOT only by the usual file name
    (review RA6-1: a renamed shared-string part skipped the size and count caps)."""
    from openpyxl.packaging.manifest import Manifest
    from openpyxl.xml.constants import (ARC_CONTENT_TYPES, ARC_CORE, ARC_CUSTOM, ARC_STYLE, ARC_WORKBOOK,
                                        SHARED_STRINGS, STYLES_TYPE, WORKSHEET_TYPE, XLSM, XLSX, XLTM, XLTX)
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
    styles = {ARC_STYLE} | {t.PartName.lstrip("/") for t in manifest.findall(STYLES_TYPE)}
    whole = {ARC_WORKBOOK, ARC_CORE, ARC_CUSTOM} | {
        t.PartName.lstrip("/") for ct in (XLSX, XLSM, XLTX, XLTM) for t in manifest.findall(ct)}
    return (shared.PartName.lstrip("/") if shared is not None else None), sheets, styles, whole


def _check_xlsx_parts(zf: zipfile.ZipFile) -> None:
    """Refuse a workbook whose parts unpack too large, and count shared strings by
    streaming through them (stops at the limit) before openpyxl loads them all."""
    infos = zf.infolist()
    if sum(i.file_size for i in infos) > XLSX_MAX_TOTAL:
        raise _expands_too_much()
    shared_name, sheets, style_names, whole = _declared_parts(zf)
    shared: list[zipfile.ZipInfo] = []
    styles: list[zipfile.ZipInfo] = []
    for i in infos:
        if i.file_size > 100 * i.compress_size + 1024 * 1024:
            raise _expands_too_much()
        name = i.filename.lower()
        # The declared part (what openpyxl loads) and, for safety, any part with the usual name.
        if i.filename == shared_name or name.endswith("sharedstrings.xml"):
            if i.file_size > XLSX_MAX_SHARED_STRINGS:
                raise _expands_too_much()
            shared.append(i)
        elif i.filename in sheets or "/worksheets/" in name:
            if i.file_size > XLSX_MAX_SHEET:
                raise _expands_too_much()
        elif i.filename in style_names or name.endswith("styles.xml"):
            if i.file_size > XLSX_MAX_STYLES:
                raise _expands_too_much()
            styles.append(i)
        elif i.filename in whole:
            if i.file_size > XLSX_MAX_WORKBOOK:
                raise _expands_too_much()
        elif name.endswith((".xml", ".rels", ".vml")) or "." not in name.rsplit("/", 1)[-1]:
            # Theme, relationships, external links ...: nowhere near this in a real file.
            if i.file_size > XLSX_MAX_OTHER_XML:
                raise _expands_too_much()
        elif i.file_size > XLSX_MAX_SHARED_STRINGS:
            # Pictures and other binary parts: openpyxl does not read them in read-only mode.
            raise _expands_too_much()
    if shared_name is not None and shared_name not in {i.filename for i in shared}:
        raise HTTPException(422, "Not a valid .xlsx file")
    for part in styles:
        _count_style_elements(zf, part)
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


def _count_style_elements(zf: zipfile.ZipFile, part: zipfile.ZipInfo) -> None:
    counts: dict[bytes, int] = {}
    tail = b""
    with zf.open(part) as fh:
        while chunk := fh.read(1024 * 1024):
            buf = tail + chunk
            for m in _STYLE_EL.finditer(buf):
                if m.end() > len(tail):
                    tag = m.group(1)
                    counts[tag] = counts.get(tag, 0) + 1
                    if counts[tag] > XLSX_MAX_STYLE_ELEMENTS[tag]:
                        raise HTTPException(413, "Spreadsheet has too many cell styles "
                                                 f"(more than {XLSX_MAX_STYLE_ELEMENTS[tag]:,} {tag.decode()} entries); "
                                                 "save it as CSV, or clear unused formats in Excel")
            tail = buf[-_SI_TAIL:]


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


def _refuse_repeated_headings(header) -> None:
    """Two columns with one heading: the last would win without a word, even when it is blank."""
    names = [str(h or "").strip() for h in header]
    twice = sorted({n for n in names if n and names.count(n) > 1})
    if twice:
        raise HTTPException(422, f"More than one column is called '{twice[0][:60]}'. Rename or remove one of them.")


def parse_table(data: bytes, fmt: str) -> list[dict]:
    fmt = (fmt or "").lower()
    if fmt == "csv":
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise HTTPException(422, "CSV must be UTF-8") from None
        if "\n" not in text:
            text = text.replace("\r", "\n")      # a CR-only file (Excel's "CSV (Macintosh)")
        # Comma, tab or semicolon (continental Excel's CSV, RC9-8): whichever the header line has most of.
        head = text[:4096].split("\n", 1)[0]
        delim = max(("\t", ";", ","), key=lambda d: (head.count(d), d == ","))
        reader = csv.DictReader(io.StringIO(text), delimiter=delim)
        try:
            width = len(reader.fieldnames or [])
            if width > MAX_COLUMNS:
                raise _too_big(f"{width:,} columns")
            _refuse_repeated_headings(reader.fieldnames or [])
            out, cells = [], 0
            for r in reader:
                cells += max(width, 1)
                if cells > MAX_CELLS:
                    raise _too_big("more than the cell limit")
                if None in r:
                    raise HTTPException(422, f"Line {reader.line_num} has more cells than the header line.")
                out.append(dict(r))
        except csv.Error:      # a stray line break inside a cell, an over-long cell
            raise HTTPException(422, f"The CSV file could not be read near line {reader.line_num}: a cell is too long, "
                                     "or has a line break and is not in quotes.") from None
        return as_rows(out)
    if fmt == "json":
        try:
            text_bytes = data.decode("utf-8-sig").encode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(422, "Not valid UTF-8 JSON") from None
        # Same value budget and depth handling as request bodies (RA8-3, RA8-7).
        doc: Any = decode_json(text_bytes)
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
        except HTTPException:
            raise
        except Exception:  # noqa: BLE001 - corrupt, encrypted or unsupported parts raise many types (RC5-1)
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
        # keep_links=False: external-link parts are never read (review RA7-4).
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
        ws = wb.worksheets[0]
    except Exception:  # noqa: BLE001 - any openpyxl failure means "not a workbook" (RC5-1)
        raise HTTPException(422, "Not a valid .xlsx file") from None
    try:
        it = ws.iter_rows(values_only=True)
        header = [str(h).strip() if h is not None else f"col{i}" for i, h in enumerate(next(it, []) or [])]
        if len(header) > MAX_COLUMNS:
            raise _too_big(f"{len(header):,} columns")
        _refuse_repeated_headings(header)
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
                rows.append(dict(zip(header, (_cell(v) for v in values))))
    finally:
        wb.close()
    return as_rows(rows)


def _cell(v):
    """A time-of-day or duration cell as "HH:MM:SS", as the browser's reader gives it (RB12-6: an
    Excel mm:ss AHT cell reached feeds and API pushes as a time object and was refused, while
    the same file uploaded in the browser read as 330 seconds)."""
    if isinstance(v, dt.time):
        return f"{v.hour:02d}:{v.minute:02d}:{v.second:02d}"
    if isinstance(v, dt.timedelta):
        total = int(round(v.total_seconds()))
        sign, total = ("-" if total < 0 else ""), abs(total)    # (review on #143: -330 s read "-1:54:30")
        return f"{sign}{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"
    return v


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
