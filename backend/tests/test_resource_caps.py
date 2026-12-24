"""Regression tests for review RA5-1 (staffing calculator CPU cost) and RA5-7 (a small
.xlsx whose shared strings expand to hundreds of MB)."""

from __future__ import annotations

import io
import itertools
import math
import time
import zipfile
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app import erlang, fileparse
from app.schemas import IntervalInput, PlanRequest, PlanSettings
from app.staffing import build_plan
from tests.test_api_db import ISSUER
from tests.test_pool_cache import PLANNER, env  # noqa: F401 - module fixture (own database)


# ------------------------------------------------------------------ RA5-1

def _linear_walk(calls, aht, iv, slt, sls, occ):
    """The previous algorithm (a fresh Erlang C at every step), kept as the reference."""
    a = erlang.traffic_intensity(calls, aht, iv)
    n = max(math.floor(a) + 1, math.ceil(a / occ - 1e-9))
    while n <= erlang.MAX_WALK:
        sl = erlang.service_level(n, a, aht, sls)
        if sl >= slt:
            return n, sl, erlang.average_speed_of_answer(n, a, aht), a / n, erlang.erlang_c(n, a)
        n += 1
    return None


@pytest.mark.parametrize("calls, aht, slt, sls, occ", list(itertools.product(
    [1, 9, 120, 700, 4000], [45, 300, 900], [0.5, 0.8, 0.999], [0, 20, 90], [0.7, 0.85, 1.0])))
def test_required_agents_gives_exactly_the_previous_answers(calls, aht, slt, sls, occ):
    r = erlang.required_agents(calls, aht, 1800, slt, sls, occ)
    assert (r.agents, r.service_level, r.asa_seconds, r.occupancy, r.prob_wait) == _linear_walk(calls, aht, 1800, slt, sls, occ)


def test_required_agents_worst_case_is_fast():
    started = time.perf_counter()
    r = erlang.required_agents(57000, 300, 1800, 0.999, 0, 1.0)     # ~9,800 agents, SL 99.9% at 0 s
    assert r.agents > 9000 and time.perf_counter() - started < 0.05
    started = time.perf_counter()     # over 3 million agents: answered as fast (spec 0005)
    r = erlang.required_agents(1_000_000, 3000, 900, 0.8, 20, 1.0)
    assert r.agents > 3_333_333 and time.perf_counter() - started < 0.05


def _plan(n, calls, **settings):
    t0 = datetime(2027, 1, 4)
    return PlanRequest(settings=PlanSettings(**settings),
                       intervals=[IntervalInput(start=t0 + timedelta(minutes=30 * i), calls=calls) for i in range(n)])


def test_a_staffing_request_over_the_work_budget_is_refused_at_once():
    req = _plan(20_000, 57000, sl_target=0.999, sl_seconds=0, max_occupancy=1.0)   # ~41 CPU-minutes before
    started = time.perf_counter()
    with pytest.raises(ValueError, match="too large to calculate"):
        build_plan(req)
    assert time.perf_counter() - started < 1


def test_a_large_realistic_plan_still_calculates():
    # 91 days of 30-minute intervals at ~250 agents each.
    out = build_plan(_plan(91 * 48, 1500, sl_target=0.8, sl_seconds=20, max_occupancy=0.85))
    assert len(out.intervals) == 91 * 48 and out.intervals[0].agents_required > 200


@pytest.mark.parametrize("field, value", [("calls", 1_000_001), ("aht_seconds", 86_401)])
def test_staffing_inputs_are_bounded(field, value):
    with pytest.raises(ValidationError):
        IntervalInput(start=datetime(2027, 1, 4), **{"calls": 1, field: value})


# ------------------------------------------------------------------ RA5-7

def _xlsx(shared_xml: bytes, sheet_xml: bytes = b"<worksheet/>") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", "<workbook/>")
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
        zf.writestr("xl/sharedStrings.xml", shared_xml)
    return buf.getvalue()


def test_oversized_shared_strings_are_refused_before_loading():
    blob = b"<sst>" + b"<si><t>ab</t></si>" * 2_000_000 + b"</sst>"         # ~36 MB unpacked
    data = _xlsx(blob)
    assert len(data) < 1_000_000                                            # tiny on the wire
    started = time.perf_counter()
    with pytest.raises(HTTPException) as e:
        fileparse.parse_table(data, "xlsx")
    assert e.value.status_code == 413 and "expands too much" in e.value.detail
    assert time.perf_counter() - started < 2


def test_too_many_shared_strings_are_counted_and_refused(monkeypatch):
    # ~3.4 MB, so entries straddle the 1 MB read chunks; odd entry sizes move the split point.
    entries = [b"<si><t>%d</t></si>" % i if i % 3 else b'<si ><t xml:space="preserve">%d </t></si>' % i
               for i in range(120_000)]
    blob = b"<sst>" + b"".join(entries) + b"</sst>"
    assert len(blob) > 3 * 1024 * 1024
    monkeypatch.setattr(fileparse, "MAX_CELLS", len(entries) - 1)
    with pytest.raises(HTTPException) as e:
        fileparse.parse_table(_xlsx(blob), "xlsx")
    assert e.value.status_code == 413 and "shared strings" in e.value.detail
    monkeypatch.setattr(fileparse, "MAX_CELLS", len(entries))     # exactly at the limit: the count
    with pytest.raises(HTTPException) as e:                        # passes, then the bare test
        fileparse.parse_table(_xlsx(blob), "xlsx")                 # workbook fails to load
    assert e.value.status_code == 422


def test_oversized_sheet_part_is_refused(monkeypatch):
    monkeypatch.setattr(fileparse, "XLSX_MAX_SHEET", 1000)
    with pytest.raises(HTTPException) as e:
        fileparse.parse_table(_xlsx(b"<sst/>", b"<worksheet>" + b" " * 2000 + b"</worksheet>"), "xlsx")
    assert e.value.status_code == 413


def test_a_normal_workbook_with_text_still_parses():
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["Week", "Channel", "Volume"])
    for i in range(500):
        ws.append([f"2027-W{i % 52 + 1:02d}", f"Voice {i % 7}", i])
    buf = io.BytesIO()
    wb.save(buf)
    rows = fileparse.parse_table(buf.getvalue(), "xlsx")
    assert len(rows) == 500 and rows[3]["Channel"] == "Voice 3"


def test_one_upload_parse_at_a_time_per_person(env, monkeypatch):
    data = fileparse   # the guard lives with the parser (shared with API-key pushes, RA6-1)

    who = "org-a|" + ISSUER + "|pool-alice"
    monkeypatch.setattr(data, "_PARSING", {who})
    csv = ("Week,Volume\n2027-01-04,10\n").encode()
    r = env.c.post("/api/forecast/ingest/original", headers=PLANNER, files={"file": ("f.csv", csv, "text/csv")})
    assert r.status_code == 429, r.text
    monkeypatch.setattr(data, "_PARSING", set())
    r = env.c.post("/api/forecast/ingest/original", headers=PLANNER, files={"file": ("f.csv", csv, "text/csv")})
    assert r.status_code == 200 and r.json()["rows"][0]["Volume"] in ("10", 10)
    assert data._PARSING == set()                                  # released after the parse
