"""RB10-8: uploads read slash dates value by value, day first, so a US file (01/13/2027) was
scrambled without a word: 132 days of a year landed on other dates. A file's numeric dates are
now read in ONE order, decided by the file, else by the organisation's setting."""

from __future__ import annotations

import datetime as dt

from app.calc.util import detect_date_order, localize_dates
from tests.test_api_db import ALICE, DAVE, client  # noqa: F401


def _us(d: dt.date) -> str:
    return f"{d.month:02d}/{d.day:02d}/{d.year}"


def test_detect_date_order():
    assert detect_date_order(["13/01/2027", "02/01/2027"]) == "dmy"
    assert detect_date_order(["01/13/2027", "02/01/2027"]) == "mdy"
    assert detect_date_order(["03/04/2027"]) is None
    assert detect_date_order(["13/01/2027", "01/13/2027"]) == "conflict"


def test_a_full_us_year_lands_on_its_own_days():
    days = [dt.date(2027, 1, 1) + dt.timedelta(days=i) for i in range(365)]
    rows = [{"date": _us(d), "volume": str(d.timetuple().tm_yday)} for d in days]
    out = localize_dates(rows)
    assert out == {"order": "mdy", "conflict": None, "assumed": False}
    assert [r["date"] for r in rows] == [d.isoformat() for d in days]


def test_numbers_are_never_taken_for_dates():
    rows = [{"date": "13/01/2027", "rate": "1.12.50"}, {"date": "14/01/2027", "rate": "7"}]
    localize_dates(rows)
    assert rows[0]["rate"] == "1.12.50"           # the column is not all dates
    assert rows[0]["date"] == "2027-01-13"


def test_mixed_order_file_refused_and_setting_decides_ambiguous_files(client):  # noqa: F811
    base = {"kind": "voice_forecast", "scope_key": "Retail|R10dates|Voice"}
    mixed = {**base, "rows": [{"date": "13/01/2027", "volume": 5}, {"date": "01/14/2027", "volume": 6}]}
    r = client.post("/api/uploads/timeseries", headers=ALICE, json=mixed)
    assert r.status_code == 422 and "both day-first and month-first" in r.text
    assert client.post("/api/uploads/timeseries/preview", headers=ALICE, json=mixed).status_code == 422

    amb = {**base, "rows": [{"date": "03/04/2027", "volume": 5}], "mode": "replace"}
    prev = client.post("/api/uploads/timeseries/preview", headers=ALICE, json=amb).json()["rows"]
    assert prev[0]["date"] == "2027-04-03"                                # day/month by default
    r = client.post("/api/forecast/settings", headers=DAVE, json={"scope": {"scope_type": "global"},
                                                                  "settings": {"upload_date_order": "mdy"}})
    assert r.status_code == 200, r.text
    prev = client.post("/api/uploads/timeseries/preview", headers=ALICE, json=amb).json()["rows"]
    assert prev[0]["date"] == "2027-03-04"                                # the organisation reads month/day
    saved = client.post("/api/uploads/timeseries", headers=ALICE, json=amb)
    assert saved.status_code == 200, saved.text
    assert "could be day/month or month/day" in saved.text                # said, not silent
    bad = client.post("/api/forecast/settings", headers=DAVE, json={"scope": {"scope_type": "global"},
                                                                    "settings": {"upload_date_order": "ymd"}})
    assert bad.status_code == 422
    client.post("/api/forecast/settings", headers=DAVE, json={"scope": {"scope_type": "global"},
                                                              "settings": {"upload_date_order": "dmy"}})


def test_upload_previews_are_for_planners(client):  # noqa: F811
    """RA10-2 (decision): viewers never save uploads, so they do not get the previews either."""
    from tests.test_api_db import BOB
    body = {"kind": "voice_forecast", "rows": [{"date": "2027-01-04", "volume": 5}]}
    assert client.post("/api/uploads/timeseries/preview", headers=BOB, json=body).status_code == 403
    assert client.post("/api/demand/preview", headers=BOB, json={"scope": {}, "rows": []}).status_code == 403
    assert client.post("/api/uploads/timeseries/preview", headers=ALICE, json=body).status_code == 200


def test_padded_cells_and_two_digit_years():
    """Review on #116: spaces around a date, and 19xx two-digit years."""
    rows = [{"date": "  01/13/27 "}, {"date": "02/01/95"}]
    assert localize_dates(rows)["order"] == "mdy"
    assert [r["date"] for r in rows] == ["2027-01-13", "1995-02-01"]
