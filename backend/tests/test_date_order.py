"""RB10-8: uploads read slash dates value by value, day first, so a US file (01/13/2027) was
scrambled without a word: 132 days of a year landed on other dates. A file's numeric dates are
now read in ONE order, decided by the file, else by the organisation's setting."""

from __future__ import annotations

import datetime as dt
import json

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
    assert client.post("/api/forecast/settings", headers=DAVE, json={"scope": {"scope_type": "global"},
                                                              "settings": {"upload_date_order": "dmy"}}).status_code == 200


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


# ---------------------------------------------------------------------------- RB11-10

def test_shift_schedule_date_headers_follow_the_file_order(client):  # noqa: F811
    """A US schedule: headers 01/01..01/14 used to land on the 1st of February..December."""
    days = [dt.date(2030, 1, 1) + dt.timedelta(days=i) for i in range(14)]
    wide = [{"BRID": "P1", "Business Area": "Retail", **{_us(d): "09:00-17:00" for d in days}}]
    assert client.post("/api/forecast/roster", headers=DAVE, json={"wide": wide}).status_code == 200
    long = client.post("/api/forecast/roster/normalize", headers=ALICE, json={"rows": wide}).json()["rows"]
    assert sorted({r["date"] for r in long}) == [d.isoformat() for d in days]
    saved = client.get("/api/forecast/roster", headers=DAVE).json()["wide"][0]
    assert {k for k in saved if k[:4] == "2030"} == {d.isoformat() for d in days}


def test_ambiguous_schedule_headers_use_the_setting(client):  # noqa: F811
    assert client.post("/api/forecast/settings", headers=DAVE,
                       json={"scope": {}, "settings": {"upload_date_order": "mdy"}}).status_code == 200
    try:
        wide = [{"BRID": "P1", "Business Area": "Retail", "03/04/2030": "09:00-17:00"}]
        r = client.post("/api/forecast/roster", headers=DAVE, json={"wide": wide})
        assert r.status_code == 200 and any(i["check"] == "date_order" for i in r.json()["data_quality"]["issues"])
        assert "2030-03-04" in client.get("/api/forecast/roster", headers=DAVE).json()["wide"][0]
    finally:
        assert client.post("/api/forecast/settings", headers=DAVE, json={"scope": {}, "settings": {"upload_date_order": None}}).status_code == 200


def test_mixed_order_schedule_is_refused(client):  # noqa: F811
    wide = [{"BRID": "P1", "Business Area": "Retail", "13/01/2030": "09:00-17:00", "01/14/2030": "09:00-17:00"}]
    r = client.post("/api/forecast/roster", headers=DAVE, json={"wide": wide})
    assert r.status_code == 422, r.text


def test_us_holidays_land_on_their_own_day(client):  # noqa: F811
    rows = [{"date": "07/04/2030", "name": "Independence Day"}, {"date": "07/13/2030", "name": "Other"}]
    r = client.post("/api/forecast/holidays", headers=DAVE, json={"scope": {}, "rows": rows})
    assert r.status_code == 200, r.text
    assert [x["date"] for x in r.json()["rows"]] == ["2030-07-04", "2030-07-13"]


def test_raw_shrinkage_and_leaver_files_read_one_order(client):  # noqa: F811
    raw = [{"date": "01/02/2030", "activity": "Training", "hours": "2", "business area": "Retail"},
           {"date": "01/13/2030", "activity": "Training", "hours": "1", "business area": "Retail"}]
    r = client.post("/api/forecast/shrinkage/raw", headers=DAVE, json={"kind": "voice", "rows": raw})
    assert r.status_code == 200, r.text
    assert [x["date"] for x in r.json()["raw"]] == ["2030-01-02", "2030-01-13"]     # not 1 Feb
    leavers = [{"termination date": "01/02/2030", "business area": "Retail"}, {"termination date": "01/31/2030", "business area": "Retail"}]
    r = client.post("/api/forecast/attrition/raw", headers=DAVE, json={"rows": leavers, "scope": {}})
    assert r.status_code == 200, r.text
    body = json.dumps(r.json())
    assert "2029-12-31" in body and "2030-01-28" in body      # 2 Jan and 31 Jan, not 1 Feb


def test_dry_run_and_save_agree_on_a_mixed_order_file(client):  # noqa: F811
    rows = [{"date": "13/01/2030", "volume": 10, "aht_sec": 300}, {"date": "01/14/2030", "volume": 10, "aht_sec": 300}]
    scope = {"business_area": "Retail", "sub_business_area": "Cards", "channel": "Voice"}
    pv = client.post("/api/dq/check", headers=ALICE, json={"kind": "volume_forecast", "scope": scope, "rows": rows}).json()
    assert pv["status"] == "blocked" and any(i["check"] == "date_order" for i in pv["issues"]), pv
    saved = client.post("/api/uploads/timeseries", headers=ALICE,
                        json={"kind": "voice_forecast", "scope_key": "Retail|Cards|Voice", "rows": rows})
    assert saved.status_code == 422 and "both day-first and month-first" in saved.text


def test_plan_roster_dates_are_read_in_one_order(client):  # noqa: F811
    from tests.test_api_db import new_plan
    pid = new_plan(client, ALICE, name="rb11-10 roster").json()["id"]
    emp = [{"brid": "A1", "role": "Agent", "hire_date": "03/04/2030"}, {"brid": "A2", "role": "Agent", "hire_date": "03/14/2030"}]
    assert client.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, "name": "emp", "rows": emp}).status_code == 200
    rows = client.get(f"/api/planning/plan/table?plan_id={pid}&name=emp", headers=ALICE).json()["rows"]
    assert [r["hire_date"] for r in rows] == ["2030-03-04", "2030-03-14"]


def test_two_headers_for_the_same_day_are_refused(client):  # noqa: F811
    """Review on #123: "04/01/2030" next to "4/1/2030" (or its yyyy-mm-dd twin) kept one column."""
    rows = [{"BRID": "P1", "04/01/2030": "09:00-17:00", "4/1/2030": "10:00-18:00"}]
    out = localize_dates([dict(r) for r in rows], headers=True)
    assert out.get("same_day")
    r = client.post("/api/forecast/roster", headers=DAVE, json={"wide": rows})
    assert r.status_code == 422 and "same day" in r.text
    # One of the two blank in every row: merged, nothing lost.
    ok = [{"BRID": "P1", "04/01/2030": "09:00-17:00", "2030-01-04": ""}]
    assert not localize_dates(ok, headers=True).get("same_day")


def test_12_hour_intervals_are_stored_at_their_own_time(client):  # noqa: F811
    """B03-10/11: "1:30 PM" was stored as 01:30, and AM and PM rows clashed as duplicates."""
    def send(*intervals):
        body = {"kind": "voice_forecast", "scope_key": "Retail|B03times|Voice", "mode": "replace",
                "rows": [{"date": "2027-01-05", "interval": i, "volume": 10 + n, "aht": 300} for n, i in enumerate(intervals)]}
        return client.post("/api/uploads/timeseries", headers=ALICE, json=body), \
            client.post("/api/uploads/timeseries/preview", headers=ALICE, json=body)

    saved, prev = send("1:30 AM", "1:30 PM", "2:00 PM")
    assert saved.status_code == 200, saved.text
    assert [r["interval"] for r in prev.json()["rows"]] == ["01:30", "13:30", "14:00"]
    for ok in ("08:00-08:30", "09:00 GMT"):
        assert send(ok)[0].status_code == 200
    for bad in ("2027-01-05 25:99", 0.9999, "1:00-1:30 PM"):
        r = send(bad)[0]
        assert r.status_code == 422 and "is not a time" in r.text, (bad, r.text)
