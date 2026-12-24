"""RA7-4: every part openpyxl reads whole before the first row is capped. The stylesheet
is capped by size and by element count (a 3.5 MB workbook whose styles unpacked to 28 MB
cost 0.9 GB), workbook and property parts at 2 MB, any other XML part at 4 MB, and
external links are never loaded."""

from __future__ import annotations

import io
import os
import zipfile

import pytest
from fastapi import HTTPException

from app import fileparse

NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
CT = ('<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
      '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
      '<Default Extension="xml" ContentType="application/xml"/>'
      '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
      '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
      '<Override PartName="/{styles}" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
      '</Types>')
RELS = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>')
WB = (f'<?xml version="1.0" encoding="UTF-8"?><workbook {NS} '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
      '<sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>')
WBR = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
       '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
       'Target="worksheets/sheet1.xml"/>'
       '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
       'Target="{target}"/></Relationships>')
SH = (f'<?xml version="1.0" encoding="UTF-8"?><worksheet {NS}><sheetData>'
      '<row r="1"><c r="A1" t="inlineStr"><is><t>week</t></is></c><c r="B1" t="inlineStr"><is><t>volume</t></is></c></row>'
      '<row r="2"><c r="A2" t="inlineStr"><is><t>2026-01-05</t></is></c><c r="B2"><v>10</v></c></row></sheetData></worksheet>')


def _styles(fonts: str = '<font><sz val="11"/></font>', xfs: int = 1, numfmts: str = "") -> str:
    xf = '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>' * xfs
    return (f'<?xml version="1.0" encoding="UTF-8"?><styleSheet {NS}>'
            + (f'<numFmts>{numfmts}</numFmts>' if numfmts else "")
            + f'<fonts>{fonts}</fonts><fills><fill><patternFill patternType="none"/></fill></fills>'
            '<borders><border/></borders><cellStyleXfs><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            f'<cellXfs>{xf}</cellXfs></styleSheet>')


def _book(styles: str, styles_part: str = "xl/styles.xml", extra: dict[str, str | bytes] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        z.writestr("[Content_Types].xml", CT.format(styles=styles_part))
        z.writestr("_rels/.rels", RELS)
        z.writestr("xl/workbook.xml", WB)
        z.writestr("xl/_rels/workbook.xml.rels", WBR.format(target=styles_part.removeprefix("xl/")))
        z.writestr("xl/worksheets/sheet1.xml", SH)
        z.writestr(styles_part, styles)
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return buf.getvalue()


def _random_fonts(n: int) -> str:
    # Random names, so the part compresses only ~8:1 (under the ratio check), as in the red team's file.
    return "".join(f'<font><b/><sz val="{i % 60 + 6}"/><name val="{os.urandom(3).hex()}"/></font>' for i in range(n))


@pytest.fixture
def no_openpyxl(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("openpyxl must not run on a refused file")
    monkeypatch.setattr("openpyxl.load_workbook", boom)


def _refused(data: bytes) -> tuple[int, str]:
    with pytest.raises(HTTPException) as e:
        fileparse.parse_table(data, "xlsx")
    return e.value.status_code, str(e.value.detail)


def test_ordinary_workbook_still_reads():
    assert fileparse.parse_table(_book(_styles()), "xlsx") == [{"week": "2026-01-05", "volume": 10}]


def test_styles_part_size_capped(no_openpyxl, monkeypatch):
    # The red team's file had styles over the 8 MB cap (was allowed up to 32 MB). A small cap here:
    # 500 random fonts are over it but under the zip-bomb ratio and the element count.
    assert fileparse.XLSX_MAX_STYLES <= 8 * 1024 * 1024
    monkeypatch.setattr(fileparse, "XLSX_MAX_STYLES", 10_000)
    code, detail = _refused(_book(_styles(fonts=_random_fonts(500))))
    assert code == 413 and "expands too much" in detail


@pytest.mark.parametrize("kind", ["font", "xf", "numFmt"])
def test_styles_element_count_capped(no_openpyxl, kind):
    if kind == "font":
        st = _styles(fonts=_random_fonts(fileparse.XLSX_MAX_STYLE_ELEMENTS[b"font"] + 1))
    elif kind == "xf":
        import random
        xf = "".join(f'<xf numFmtId="{random.randint(0, 49)}" fontId="0" fillId="0" borderId="0" xfId="0">'
                     f'<alignment indent="{random.randint(0, 250)}"/></xf>'
                     for _ in range(fileparse.XLSX_MAX_STYLE_ELEMENTS[b"xf"] + 1))
        st = _styles().replace("<cellXfs>", "<cellXfs>" + xf)
    else:
        st = _styles(numfmts="".join(f'<numFmt numFmtId="{164 + i}" formatCode="0.{i}"/>'
                                     for i in range(fileparse.XLSX_MAX_STYLE_ELEMENTS[b"numFmt"] + 1)))
    code, detail = _refused(_book(st))
    assert code == 413 and "cell styles" in detail


def test_renamed_styles_part_is_capped(no_openpyxl, monkeypatch):
    # A small limit: 70,000 equal entries compress so well that the zip-bomb ratio refuses them first.
    monkeypatch.setitem(fileparse.XLSX_MAX_STYLE_ELEMENTS, b"xf", 100)
    code, detail = _refused(_book(_styles(xfs=101), styles_part="xl/look.dat"))
    assert code == 413 and "cell styles" in detail


def test_namespaced_style_elements_are_counted(no_openpyxl):
    st = _styles().replace("<cellXfs>", "<cellXfs>" + '<x:xf xmlns:x="u"/>' * (fileparse.XLSX_MAX_STYLE_ELEMENTS[b"xf"] + 1))
    assert _refused(_book(st))[0] == 413


def test_workbook_with_many_real_styles_is_fine():
    st = _styles(fonts=_random_fonts(2000), xfs=20_000)
    assert fileparse.parse_table(_book(st), "xlsx") == [{"week": "2026-01-05", "volume": 10}]


def test_large_other_xml_part_is_refused(no_openpyxl):
    theme = "<a>" + os.urandom(fileparse.XLSX_MAX_OTHER_XML // 2 + 1).hex() + "</a>"
    assert _refused(_book(_styles(), extra={"xl/theme/theme1.xml": theme}))[0] == 413


def test_large_picture_is_not_refused():
    # Binary parts openpyxl does not read in read-only mode keep the wider limit.
    pic = os.urandom(5 * 1024 * 1024)
    assert fileparse.parse_table(_book(_styles(), extra={"xl/media/image1.png": pic}), "xlsx")


def test_external_links_not_loaded(monkeypatch):
    import openpyxl

    seen = {}
    real = openpyxl.load_workbook

    def spy(*a, **k):
        seen.update(k)
        return real(*a, **k)
    monkeypatch.setattr(openpyxl, "load_workbook", spy)
    fileparse.parse_table(_book(_styles()), "xlsx")
    assert seen.get("keep_links") is False


def test_every_part_openpyxl_reads_is_capped(monkeypatch):
    """Guard: record the parts openpyxl opens while reading a workbook (theme, properties,
    links, styles, ...) and check each falls under one of fileparse's caps, so an openpyxl
    upgrade that starts reading a new kind of part fails here."""
    extra = {
        "xl/theme/theme1.xml": '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="t"/>',
        "docProps/core.xml": ('<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/'
                              'core-properties"/>'),
        "docProps/custom.xml": ('<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/'
                                'custom-properties"/>'),
    }
    data = _book(_styles(), extra=extra)
    opened: list[str] = []
    real_open = zipfile.ZipFile.open

    def rec(self, name, *a, **k):
        opened.append(name.filename if isinstance(name, zipfile.ZipInfo) else name)
        return real_open(self, name, *a, **k)
    monkeypatch.setattr(zipfile.ZipFile, "open", rec)
    fileparse.parse_table(data, "xlsx")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        shared, sheets, styles, whole = fileparse._declared_parts(z)
    capped = sheets | styles | whole | ({shared} if shared else set())
    loose = [n for n in set(opened) if n not in capped and not n.lower().endswith((".xml", ".rels", ".vml"))]
    assert not loose, f"parts read without a named cap: {loose}"
    assert "xl/styles.xml" in opened     # the recorder saw openpyxl's reads
