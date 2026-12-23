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


def test_repeats_of_different_sites_are_real_duplicates():
    """Review on #123: two sites each repeating half an hour formed a "clock change"."""
    from app.dq import _clock_change
    keys = [("2030-10-27", "01:00", "A"), ("2030-10-27", "01:30", "B")]
    assert _clock_change(keys) is None
    assert _clock_change([("2030-10-27", "01:00", "A"), ("2030-10-27", "01:30", "A")])


def test_other_amounts_of_the_repeated_hour_are_added_and_missing_aht_not_zero():
    """Review on #123: billable hours of the second copy were dropped; a copy without an AHT
    counted as 0 seconds."""
    from app.domain import sum_repeated_intervals
    rows = [{"date": "2030-10-27", "interval": "01:00", "volume": 10, "aht_sec": 300, "billable_hours": 2.0},
            {"date": "2030-10-27", "interval": "01:00", "volume": 10, "billable_hours": 3.0}]
    out = sum_repeated_intervals(rows)
    assert len(out) == 1 and out[0]["volume"] == 20 and out[0]["aht_sec"] == 300 and out[0]["billable_hours"] == 5.0


def test_only_volume_uploads_add_a_repeated_hour():
    from app.dq import spec_for
    assert spec_for("ts_voice_forecast").sums_repeats and not spec_for("fte_demand").sums_repeats


def test_zero_volume_copies_keep_the_mean_aht():
    from app.domain import sum_repeated_intervals
    out = sum_repeated_intervals([{"date": "2030-10-27", "interval": "01:00", "volume": 0, "aht_sec": 200},
                                  {"date": "2030-10-27", "interval": "01:00", "volume": 0, "aht_sec": 400}])
    assert out[0]["aht_sec"] == 300


def _file(step, repeat):
    rows = [{"date": DAY, "interval": f"{m // 60:02d}:{m % 60:02d}", "volume": 10, "aht_sec": 300} for m in range(0, 24 * 60, step)]
    return rows + [{"date": DAY, "interval": i, "volume": 6, "aht_sec": 200} for i in repeat]


def test_clock_change_step_is_the_files_own_spacing():
    """RC12-10: one repeated slot of a 30- or 15-min file was taken for the repeated hour (and a
    15-min 01:15 repeat read as "01:15-02:14"). The step is the file's spacing that day."""
    spec = dq.spec_for("ts_voice_forecast")
    blocked = lambda rows: any(i["check"] == "duplicates" and i["severity"] == "error" for i in dq.check_raw(spec, rows, CFG))  # noqa: E731
    clock = lambda rows: [i for i in dq.check_raw(spec, rows, CFG) if i["check"] == "clock_change"]  # noqa: E731
    assert blocked(_file(30, ("01:00",)))                                  # half the hour
    assert blocked(_file(15, ("01:15",)))                                  # one quarter, not hour-aligned
    assert blocked(_file(15, ("01:15", "01:30", "01:45", "02:00")))        # a whole hour, but not on the hour
    assert clock(_file(60, ("01:00",)))                                    # hourly file: one row is the hour
    assert clock(_file(30, ("01:00", "01:30")))
    assert "01:00-01:59" in clock(_file(15, ("01:00", "01:15", "01:30", "01:45")))[0]["message"]
