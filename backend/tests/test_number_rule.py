"""RC9-8: typed, pasted and uploaded numbers follow ONE rule on both sides (the frontend's
cleanNumberIn and the backend's parse_user_number). The cases live in one JSON file that the
frontend test suite reads too."""

from __future__ import annotations

import json
import pathlib

import pytest

from tests.test_api_db import client  # noqa: F401
from app.calc.util import AmbiguousNumber, detect_number_locale, parse_user_number, to_float

CASES = json.loads((pathlib.Path(__file__).parent / "fixtures" / "number_cases.json").read_text())["cases"]


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c['raw']}|{c['locale']}")
def test_parse_user_number_matches_the_shared_cases(case):
    if case["want"] is None:
        with pytest.raises(AmbiguousNumber):
            parse_user_number(case["raw"], case["locale"])
    else:
        assert parse_user_number(case["raw"], case["locale"]) == pytest.approx(case["want"])


def test_percent_rows_and_hints():
    assert parse_user_number("12%", percent_unit=True) == 12
    assert parse_user_number("12%") == pytest.approx(0.12)
    with pytest.raises(AmbiguousNumber, match="type 1.1250 for 1.125, or 1125"):
        parse_user_number("1.125")


def test_to_float_no_longer_misreads_decimal_commas():
    """Stored/internal numbers: "12,5" used to become 125 and "0,5" 5."""
    assert to_float("12,5") is None and to_float("0,5") is None and to_float("1.250,5") is None
    assert to_float("1,250") == 1250 and to_float("30%") == pytest.approx(0.3) and to_float("1e3") == 1000


def test_detect_number_locale():
    assert detect_number_locale(["980", "12,5"]) == "comma"
    assert detect_number_locale(["980", "12.5"]) == "point"
    assert detect_number_locale(["980", "1.250"]) is None
    assert detect_number_locale(["12,5", "12.5"]) == "mixed"


def test_upload_rows_read_in_the_files_locale():
    from app.calc.util import localize_numbers
    de = [{"date": "2027-01-04", "volume": "980"}, {"date": "2027-01-11", "volume": "1.250"}, {"date": "2027-01-18", "volume": "12,5"}]
    assert localize_numbers(de) == []
    assert [r["volume"] for r in de] == ["980", 1250.0, 12.5]
    uk = [{"volume": "1,250"}, {"volume": "12.5"}]
    assert localize_numbers(uk) == [] and [r["volume"] for r in uk] == ["1,250", "12.5"]     # to_float reads them
    unclear = [{"volume": "980"}, {"volume": "1.250"}]
    assert localize_numbers(unclear) == ["volume '1.250'"]


def test_timeseries_preview_and_upload_follow_the_rule(client):  # noqa: F811
    """Settings › Data uploads: "12,5" became 125 and "1.250" 1.25 in preview and upload."""
    from tests.test_api_db import DAVE
    rows = [{"date": "2027-01-04", "interval": "09:00", "volume": "12,5", "aht_sec": "312,5"}]
    r = client.post("/api/uploads/timeseries/preview", headers=DAVE, json={"kind": "voice_forecast", "rows": rows})
    assert r.status_code == 200, r.text
    got = r.json()["rows"][0]
    assert got["volume"] == pytest.approx(12.5) and got["aht_sec"] == pytest.approx(312.5)
    r = client.post("/api/uploads/timeseries/preview", headers=DAVE,
                    json={"kind": "voice_forecast", "rows": [{"date": "2027-01-04", "interval": "09:00", "volume": "1.250"}]})
    assert r.status_code == 422 and "read two ways" in r.json()["detail"]



def test_feed_csv_with_semicolons_is_read_and_localised():
    """A continental Excel CSV pushed by a feed: ';'-separated, decimal commas."""
    from app.calc.util import localize_numbers
    from app.fileparse import parse_table
    rows = parse_table("Week Start;Net FTE\n2027-01-04;1.250\n2027-01-11;12,5\n".encode(), "csv")
    assert [r["Net FTE"] for r in rows] == ["1.250", "12,5"]
    assert localize_numbers(rows) == [] and [r["Net FTE"] for r in rows] == [1250.0, 12.5]
    assert [r["a"] for r in parse_table(b"a,b\n1,2\n", "csv")] == ["1"]          # comma files unchanged


def test_comma_locale_percent_cells_keep_their_value():
    """Review on #111: "30,5%" in a comma-locale file was left as text and read as nothing."""
    from app.calc.util import localize_numbers
    rows = [{"shrink": "30,5%"}, {"shrink": "12,5"}]
    assert localize_numbers(rows) == []
    assert rows[0]["shrink"] == "30.5%" and to_float(rows[0]["shrink"]) == pytest.approx(0.305)


def test_percent_rows_are_one_list():
    """RB10-7: the grid's percent rows come from one list, shared with the frontend."""
    from app.calc import engine
    fixture = json.loads((pathlib.Path(__file__).parent / "fixtures" / "percent_rows.json").read_text())
    assert sorted(engine.PERCENT_METRICS) == fixture["percent_rows"]
    # Every input row the engine reads as a percentage is in it (or carries % in its name).
    inputs = set().union(*engine.INPUT_METRICS.values())
    assert {"Shrinkage", "Efficiency"} <= {m for m in inputs if engine.is_percent_metric(m)}
    # A row without "%" in its name is a percent row only through the list (review on #114).
    unnamed = {m for m in inputs if engine.is_percent_metric(m) and "%" not in m}
    assert unnamed <= set(engine.PERCENT_METRICS)


@pytest.mark.parametrize("metric,typed,want", [
    ("Shrinkage", "12%", 12.0), ("Shrinkage", "12", 12.0), ("Efficiency", "85%", 85.0),
    ("Planned Shrinkage %", "12%", 12.0), ("Billable Hours", "400", 400.0)])
def test_typed_percent_reads_in_the_rows_unit(metric, typed, want):
    from app.routers.planning import _grid_number
    assert _grid_number(metric, typed) == pytest.approx(want)


@pytest.mark.parametrize("metric", ["Billable Hours", "AHT/SUT", "Tactical Forecast", "Training"])
def test_percent_sign_refused_outside_percent_rows(metric):
    from app.routers.planning import _grid_number
    with pytest.raises(AmbiguousNumber, match="only for percent rows"):
        _grid_number(metric, "12%")


@pytest.mark.parametrize("field,norm", [("attrition_pct", "normalize_attrition_weekly"), ("ooo_pct", "normalize_shrink_weekly"),
                                        ("ino_pct", "normalize_shrink_weekly"), ("overall_pct", "normalize_shrink_weekly")])
def test_percent_upload_columns_read_12pct_as_12(field, norm):
    """RB10-6: whole-percent upload columns read "12%" as 12, like 12."""
    from app import domain
    rows = getattr(domain, norm)([{"week": "2027-01-04", field: "12%"}, {"week": "2027-01-11", field: "12"}])
    assert [r[field] for r in rows] == [pytest.approx(12.0), pytest.approx(12.0)]

def test_numberish_is_linear_and_personal_cells_are_never_quoted():
    """RA10-2 / RA10-3."""
    import time

    from app.calc.util import localize_numbers, numberish
    for s in ["1" * 100000 + "x", " " * 50000 + "1" * 50000 + " " * 50000 + "x", "1 " * 50000 + "x", "." * 50000 + "1%x"]:
        t0 = time.perf_counter()
        localize_numbers([{"v": s}, {"v": "12,5"}])
        assert time.perf_counter() - t0 < 0.05
    assert numberish("1.250,5") and numberish(" 12,5% ") and not numberish("01.02.1990") and not numberish("a,b")
    assert localize_numbers([{"Rate": "980"}, {"Rate": "1.250"}], quote=False) == ["Rate (row 2)"]
    assert localize_numbers([{"Rate": "980"}, {"Rate": "1.250"}]) == ["Rate '1.250'"]
