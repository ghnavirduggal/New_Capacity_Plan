"""Regression tests for review RA6-1 (the RA5-7 .xlsx caps are applied to the parts openpyxl
actually loads, and every way of writing a shared string is counted), RC6-2 (an .xlsx with
too many rows is refused, never cut short) and the parse limits per caller and per process."""

from __future__ import annotations

import io
import threading
import zipfile

import pytest
from fastapi import HTTPException

from app import fileparse
from tests.test_integrations import SCOPE, env, make_key  # noqa: F401 - module fixture (own database)

CT = ('<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
      '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
      '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
      '<Override PartName="/{ss}" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
      '</Types>')


def _book(shared_xml: bytes, part: str = "xl/sharedStrings.xml") -> bytes:
    """A stub workbook; part="" declares the usual shared-strings part but leaves it out."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CT.format(ss=part or "xl/sharedStrings.xml"))
        zf.writestr("xl/workbook.xml", "<workbook/>")
        zf.writestr("xl/worksheets/sheet1.xml", "<worksheet/>")
        if part:
            zf.writestr(part, shared_xml)
    return buf.getvalue()


def _code(data: bytes) -> tuple[int, str]:
    with pytest.raises(HTTPException) as e:
        fileparse.parse_table(data, "xlsx")
    return e.value.status_code, str(e.value.detail)


def test_renamed_shared_strings_part_is_capped(monkeypatch):
    import os

    monkeypatch.setattr(fileparse, "XLSX_MAX_SHARED_STRINGS", 10_000)
    # ~44 KB of random strings: under the zip-bomb ratio, so only the part cap can refuse it.
    blob = b"<sst>" + b"".join(b"<si><t>" + os.urandom(8).hex().encode() + b"</t></si>" for _ in range(1_300)) + b"</sst>"
    code, detail = _code(_book(blob, part="xl/s.dat"))                  # declared by content type
    assert code == 413 and "expands too much" in detail


def test_renamed_shared_strings_part_is_counted(monkeypatch):
    blob = b"<sst>" + b"<si><t>ab</t></si>" * 500 + b"</sst>"
    monkeypatch.setattr(fileparse, "MAX_CELLS", 499)
    code, detail = _code(_book(blob, part="xl/strings/s.dat"))
    assert code == 413 and "shared strings" in detail


@pytest.mark.parametrize("form", [b"<si/>", b"<si\t/>", b"<si\n/>", b"<si\r/>", b'<si\txml:space="preserve"/>',
                                  b"<x:si/>", b"<x:si><x:t>1</x:t></x:si>", b"<si><t>1</t></si>", b"<si ><t>1</t></si>"])
def test_every_form_of_shared_string_is_counted(monkeypatch, form):
    import os

    n = 150_000                                       # several 1 MB chunks, so forms straddle chunk edges
    # Random hex comments between the strings keep it from compressing like a zip bomb.
    blob = b"<sst>" + b"".join(form + b"<!--" + os.urandom(4).hex().encode() + b"-->" for _ in range(n)) + b"</sst>"
    assert len(blob) > 2 * 1024 * 1024
    monkeypatch.setattr(fileparse, "XLSX_MAX_SHARED_STRINGS", 1 << 30)
    monkeypatch.setattr(fileparse, "MAX_CELLS", n - 1)
    zf = zipfile.ZipFile(io.BytesIO(_book(blob)))
    with pytest.raises(HTTPException) as e:
        fileparse._check_xlsx_parts(zf)
    assert e.value.status_code == 413
    monkeypatch.setattr(fileparse, "MAX_CELLS", n)   # exactly at the limit: counted once each
    fileparse._check_xlsx_parts(zipfile.ZipFile(io.BytesIO(_book(blob))))


def test_tags_that_only_look_like_si_are_not_counted(monkeypatch):
    blob = b"<sst>" + b"<sig/><six>1</six><t>si</t>" * 1000 + b"<si/>" + b"</sst>"
    monkeypatch.setattr(fileparse, "MAX_CELLS", 1)
    fileparse._check_xlsx_parts(zipfile.ZipFile(io.BytesIO(_book(blob))))


def test_declared_shared_strings_part_missing_is_refused():
    # The check itself: openpyxl also refuses this stub, with the same 422.
    with pytest.raises(HTTPException) as e:
        fileparse._check_xlsx_parts(zipfile.ZipFile(io.BytesIO(_book(b"", part=""))))
    assert e.value.status_code == 422


def test_large_undeclared_part_is_refused(monkeypatch):
    monkeypatch.setattr(fileparse, "XLSX_MAX_SHARED_STRINGS", 10_000)
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(_book(b"<sst/>"))) as src, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for i in src.infolist():
            zf.writestr(i, src.read(i))
        zf.writestr("xl/media/blob.bin", b"<x>" + b"q" * 20_000 + b"</x>")
    assert _code(buf.getvalue())[0] == 413


def test_xlsx_with_too_many_rows_is_refused_not_cut(monkeypatch):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["Week", "Volume"])
    for i in range(30):
        ws.append([f"2027-01-{i % 28 + 1:02d}", i])
    buf = io.BytesIO()
    wb.save(buf)
    monkeypatch.setattr(fileparse, "MAX_ROWS", 30)
    assert len(fileparse.parse_table(buf.getvalue(), "xlsx")) == 30          # exactly at the limit
    monkeypatch.setattr(fileparse, "MAX_ROWS", 29)
    code, detail = _code(buf.getvalue())
    assert code == 413 and "Too many rows" in detail


def test_parse_upload_one_at_a_time_per_caller(monkeypatch):
    monkeypatch.setattr(fileparse, "_PARSING", {"apikey:7"})
    with pytest.raises(HTTPException) as e:
        fileparse.parse_upload("apikey:7", b"a\n1\n", "csv")
    assert e.value.status_code == 429
    assert fileparse.parse_upload("apikey:8", b"a\n1\n", "csv") == [{"a": "1"}]
    assert fileparse._PARSING == {"apikey:7"}


def test_spreadsheet_parses_are_limited_per_process(monkeypatch):
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(fileparse, "_XLSX_SLOTS", slots)
    monkeypatch.setattr(fileparse, "XLSX_PARSE_WAIT_SECONDS", 0.1)
    slots.acquire()                                         # another spreadsheet is being read
    try:
        with pytest.raises(HTTPException) as e:
            fileparse.parse_table(_book(b"<sst/>"), "xlsx")
        assert e.value.status_code == 503 and e.value.headers.get("Retry-After")
        assert fileparse.parse_table(b"a\n1\n", "csv") == [{"a": "1"}]     # CSV is not limited
    finally:
        slots.release()


def test_api_key_push_is_one_parse_at_a_time(env, monkeypatch):
    r = make_key(env, ["fte_demand"], ["Retail"], name="xlsx guard")
    assert r.status_code == 200, r.text
    secret, kid = r.json()["secret"], r.json()["key"]["id"]
    monkeypatch.setattr(fileparse, "_PARSING", {f"apikey:{kid}"})
    q = "&".join(f"{k}={v}" for k, v in SCOPE.items())
    res = env.c.post(f"/api/feeds/push/fte_demand?format=csv&{q}", headers={"X-API-Key": secret, "Content-Type": "text/csv"},
                     content=b"week,productive_fte\n2030-01-07,5\n")
    assert res.status_code == 429, res.text


# ------------------------------------------------------------------ files that cannot be read

def test_corrupt_part_is_not_a_valid_workbook():
    """A styles part with a corrupt deflate stream or an encrypted flag was a 500."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CT.format(ss="xl/sharedStrings.xml"))
        zf.writestr("xl/workbook.xml", "<workbook/>")
        zf.writestr("xl/worksheets/sheet1.xml", "<worksheet/>")
        zf.writestr("xl/sharedStrings.xml", "<sst/>")
        zf.writestr("xl/styles.xml", "<styleSheet>" + "x" * 500 + "</styleSheet>")
    data = buf.getvalue()
    at = data.index(b"xl/styles.xml") + len(b"xl/styles.xml")
    assert _code(data[:at] + b"\xff" * 8 + data[at + 8:]) == (422, "Not a valid .xlsx file")
    entry = data.rindex(b"PK\x01\x02", 0, data.rindex(b"xl/styles.xml"))
    encrypted = data[:entry + 8] + b"\x01" + data[entry + 9:]
    assert _code(encrypted) == (422, "Not a valid .xlsx file")


def _csv(data: bytes):
    return fileparse.parse_table(data, "csv")


def test_csv_line_ends():
    want = [{"week": "2030-01-07", "fte": "5"}, {"week": "2030-01-14", "fte": "6"}]
    for end in (b"\n", b"\r\n", b"\r"):
        assert _csv(end.join([b"week,fte", b"2030-01-07,5", b"2030-01-14,6", b""])) == want
    # A semicolon file with CR line ends: the delimiter comes from its header line only.
    assert _csv(b"a;b\r1,2,3,4;5\r") == [{"a": "1,2,3,4", "b": "5"}]
    assert _csv(b'name,ba\n"John\nSmith",Retail\n') == [{"name": "John\nSmith", "ba": "Retail"}]


@pytest.mark.parametrize("data, says", [
    # Never split into two rows: headcount has no other check that would notice.
    (b"brid,name,ba\nB1,John\rSmith,Retail\n", "could not be read near line"),
    (b"a,b\n1," + b"x" * 140_000 + b"\n", "could not be read near line"),
    (b"date,volume\n2030-01-07,5,\n", "Line 2 has more cells than the header line."),
])
def test_unreadable_csv_is_a_clear_422(data, says):
    with pytest.raises(HTTPException) as e:
        _csv(data)
    assert e.value.status_code == 422 and says in e.value.detail and "Smith" not in e.value.detail
