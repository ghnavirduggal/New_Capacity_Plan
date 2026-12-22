"""RB11-2: an interval upload in local time that covers the autumn clock change lists the
repeated hour twice; the whole upload (and every run of a rolling feed) was refused as
duplicates. Decision: a warning, and the two copies are added together into one slot."""

from __future__ import annotations

from app import domain, dq
from tests.test_api_db import ALICE, client  # noqa: F401

DAY = "2027-10-31"
CFG = {"dq_max_years_back": 10, "dq_max_years_ahead": 3}


def _day(repeat=("01:00", "01:15", "01:30", "01:45")):
    rows = [{"date": DAY, "interval": f"{m // 60:02d}:{m % 60:02d}", "volume": 10, "aht_sec": 300} for m in range(0, 24 * 60, 15)]
    rows += [{"date": DAY, "interval": i, "volume": 6, "aht_sec": 200} for i in repeat]
    return rows


def test_the_repeated_hour_is_a_warning_and_summed(client):  # noqa: F811
    r = client.post("/api/uploads/timeseries", headers=ALICE,
                    json={"kind": "voice_forecast", "scope_key": "Retail|Dst|Voice", "rows": _day(), "mode": "replace"})
    assert r.status_code == 200, r.text
    q = r.json()["data_quality"]
    assert q["status"] == "warning" and [i["check"] for i in q["issues"]] == ["clock_change"], q
    assert "01:00-01:59" in q["issues"][0]["message"]
    rows = domain.sum_repeated_intervals(domain.normalize_timeseries("voice_forecast", _day()))
    one = next(x for x in rows if x["interval"] == "01:00")
    assert one["volume"] == 16 and one["aht_sec"] == (10 * 300 + 6 * 200) / 16
    assert len([x for x in rows if x["interval"] == "01:00"]) == 1 and len(rows) == 96


def test_other_repeats_still_block():
    spec = dq.spec_for("ts_voice_forecast")
    for repeat in (("01:00", "01:15", "01:30"),            # not a whole hour
                   ("01:00", "02:15", "01:30", "01:45"),   # not one block
                   ("01:00", "01:00", "01:15", "01:30", "01:45")):   # a row three times
        issues = dq.check_raw(spec, _day(repeat), CFG)
        assert any(i["check"] == "duplicates" and i["severity"] == "error" for i in issues), repeat
    midday = [{"date": DAY, "interval": "09:00", "volume": 1}] * 2          # not the small hours
    assert any(i["check"] == "duplicates" for i in dq.check_raw(spec, midday, CFG))
    two_days = _day() + [{"date": "2027-11-01", "interval": "09:00", "volume": 1}] * 2
    assert any(i["check"] == "duplicates" for i in dq.check_raw(spec, two_days, CFG))
