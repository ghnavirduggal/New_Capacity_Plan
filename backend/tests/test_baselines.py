"""Baselines and drift decomposition: hand-checked numbers (no database)."""

import datetime as dt

import pytest

from app import baselines as bl
from app.calc import engine
from app.calc.engine import PlanInputs, compute
from app.calc.loader import resolver_from_versions

MON = dt.date(2030, 1, 7)  # a Monday, safely in the future
W0, W1 = MON, MON + dt.timedelta(weeks=1)
iso = lambda d: d.isoformat()  # noqa: E731


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def plan(ptype="FTE Demand Based", **kw):
    p = {"id": 1, "plan_type": ptype, "start_week": iso(W0), "end_week": iso(W1), "channel": "Back Office",
         "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail", "sub_business_area": "Cards"}
    p.update(kw)
    return p


def inputs(p, settings, **kw):
    versions = {"global": [{"effective_date": "2020-01-01", "settings": settings}]}
    return PlanInputs(plan=p, settings_for=resolver_from_versions(["global"], versions),
                      settings_keys=["global"], settings_versions=versions, **kw)


def agents(n):
    return [{"brid": f"A{i}", "first_name": f"Name{i}", "role": "Agent", "ftpt_status": "FT"} for i in range(n)]


def driver(res, key):
    return next(d for d in res["drivers"] if d["key"] == key)


def test_freeze_thaw_round_trip_and_masks_personal_details():
    inp = inputs(plan(), {"bo_shrinkage_pct": 0.3}, demand_rows=[{"week": iso(W0), "productive_fte": 14}],
                 roster=agents(3), holidays={W1})
    frozen = bl.freeze_inputs(inp)
    assert all(r["brid"] == "" and r["first_name"] == "" for r in frozen["roster"])
    assert frozen["holidays"] == [iso(W1)]
    back = bl.thaw_inputs(frozen)
    # Same numbers from the frozen copy (personal details are never used by the calculation).
    assert compute(back)["upper"] == compute(inp)["upper"]


def test_drift_decomposes_requirement_and_supply_by_driver():
    # Baseline: productive demand 14 FTE, shrinkage 30% -> required 14 / 0.7 = 20; roster 18 -> supply 18;
    # over/under 18 - 20 = -2 per week.
    base = inputs(plan(), {"bo_shrinkage_pct": 0.3}, demand_rows=[{"week": iso(w), "productive_fte": 14} for w in (W0, W1)],
                  roster=agents(18))
    # Now: demand 21, shrinkage 40%, roster 22 -> required 21 / 0.6 = 35; supply 22; over/under -13.
    now = inputs(plan(), {"bo_shrinkage_pct": 0.4}, demand_rows=[{"week": iso(w), "productive_fte": 21} for w in (W0, W1)],
                 roster=agents(22))
    stored = compute(bl.thaw_inputs(bl.freeze_inputs(base)), "week")["upper"]
    res = bl.decompose(bl.thaw_inputs(bl.freeze_inputs(base)), now, stored, "week")
    r0 = res["rows"][0]
    assert (r0["req_base"], r0["req_now"], r0["d_req"]) == (pytest.approx(20), pytest.approx(35), pytest.approx(15))
    assert (r0["sup_base"], r0["sup_now"], r0["d_sup"]) == (pytest.approx(18), pytest.approx(22), pytest.approx(4))
    assert (r0["over_base"], r0["over_now"], r0["d_over"]) == (pytest.approx(-2), pytest.approx(-13), pytest.approx(-11))
    # Sequential substitution in the documented order:
    #   volume at baseline shrinkage: 21 / 0.7 = 30 -> +10
    #   shrinkage 30% -> 40%:        21 / 0.6 = 35 -> +5
    #   roster 18 -> 22 agents:                       supply +4
    assert driver(res, "time")["d_req"][iso(W0)] == pytest.approx(0)
    assert driver(res, "volume")["d_req"][iso(W0)] == pytest.approx(10)
    assert driver(res, "shrinkage")["d_req"][iso(W0)] == pytest.approx(5)
    assert driver(res, "roster")["d_sup"][iso(W0)] == pytest.approx(4)
    assert driver(res, "roster")["d_req"][iso(W0)] == pytest.approx(0)
    for key in ("plan", "aht", "model", "classes", "attrition", "overtime", "other"):
        assert driver(res, key)["d_req"][iso(W0)] == pytest.approx(0)
        assert driver(res, key)["d_sup"][iso(W0)] == pytest.approx(0)
    # The driver effects add up exactly to the total change.
    assert sum(d["d_req"][iso(W1)] for d in res["drivers"]) == pytest.approx(15)
    assert sum(d["d_sup"][iso(W1)] for d in res["drivers"]) == pytest.approx(4)
    assert res["totals"]["avg_d_over"] == pytest.approx(-11)
    assert res["totals"]["periods_short_base"] == 2 and res["totals"]["periods_short_now"] == 2
    assert any("volume / fte demand +10.0" in s for s in res["explanation"])


def test_volume_then_aht_split_for_volume_plans():
    # Back Office linear workload: hours = items x SUT / 3600 / util / (1 - shrinkage), so the
    # (grids are rounded to 0.01 FTE, hence the small tolerance)
    # requirement is k x items x SUT. Baseline 1000 items at 600 s; now 1200 items at 720 s.
    #   volume step (at baseline SUT): k x (1200 - 1000) x 600 = k x 120,000
    #   SUT step (at new volume):      k x 1200 x (720 - 600) = k x 144,000
    #   total                          k x (864,000 - 600,000) = k x 264,000
    def ts(items, sut):
        return {"bo_forecast": [{"date": iso(W0 + dt.timedelta(days=i)), "items": items, "sut_sec": sut} for i in range(5)]}

    s = {"util_bo": 0.85, "bo_shrinkage_pct": 0.3}
    base = inputs(plan("Volume Based"), s, timeseries=ts(1000, 600))
    now = inputs(plan("Volume Based"), s, timeseries=ts(1200, 720))
    stored = compute(base, "week")["upper"]
    res = bl.decompose(base, now, stored, "week")
    total = res["rows"][0]["d_req"]
    k = bl.req_supply(stored)[0][iso(W0)] / 600_000
    assert total == pytest.approx(k * 264_000, abs=0.02)
    assert driver(res, "volume")["d_req"][iso(W0)] == pytest.approx(k * 120_000, abs=0.02)
    assert driver(res, "aht")["d_req"][iso(W0)] == pytest.approx(k * 144_000, abs=0.02)


def test_mix_volume_aht_matches_rows_by_date_and_interval():
    vol = [{"date": "2030-01-07", "interval": "09:00", "volume": 10, "aht_sec": 100},
           {"date": "2030-01-07", "interval": "09:30", "volume": 12, "aht_sec": 100},
           {"date": "2030-01-08", "interval": "09:00", "volume": 5, "aht_sec": 100}]
    aht = [{"date": "2030-01-07", "interval": "09:00", "volume": 1, "AHT": 300},
           {"date": "2030-01-07", "interval": "9:30", "volume": 1, "AHT": 200}]
    out = bl.mix_volume_aht(vol, aht)
    assert out[0] == {"date": "2030-01-07", "interval": "09:00", "volume": 10, "AHT": 300}
    assert out[1]["volume"] == 12 and out[1]["AHT"] == 200
    assert out[2] == vol[2]  # no baseline counterpart: keeps its own AHT (counts as volume)


def test_passage_of_time_is_its_own_driver(monkeypatch):
    # 52% a year planned attrition = 1% a week, applied to future weeks only. Stored when
    # "today" was before the plan; recalculated with "today" inside week 2, the week 1 loss
    # no longer applies, so supply in week 2 rises by 100 x 0.99 x 0.99 -> 100 x 0.99.
    base = inputs(plan(), {"planned_attrition_annual_pct": 52.0}, roster=agents(100))
    stored = compute(base, "week")["upper"]
    assert bl.req_supply(stored)[1][iso(W1)] == pytest.approx(100 * 0.99 * 0.99)
    monkeypatch.setattr(engine, "TODAY", lambda: W1 + dt.timedelta(days=1))
    res = bl.decompose(base, base, stored, "week")
    t = driver(res, "time")
    assert sum(t["d_sup"].values()) == pytest.approx(sum(r["d_sup"] for r in res["rows"]))
    assert all(abs(d["d_sup"][iso(W1)]) < 1e-9 for d in res["drivers"] if d["key"] != "time")


def test_settings_driver_groups():
    assert bl.settings_driver("bo_shrinkage_pct") == "shrinkage"
    assert bl.settings_driver("planned_attrition_annual_pct") == "attrition"
    assert bl.settings_driver("nesting_productivity_pct") == "classes"
    assert bl.settings_driver("occupancy_cap_voice") == "model"
    assert bl.settings_driver("alert_shortfall_fte") == "other"


def test_summary_and_comparison():
    inp = inputs(plan(), {"bo_shrinkage_pct": 0.3}, demand_rows=[{"week": iso(W0), "productive_fte": 14}], roster=agents(18),
                 classes=[{"class_reference": "C1", "grads_needed": 5, "training_start": iso(W1), "training_weeks": 1}])
    s = bl.summarize(inp, compute(inp, "week"))
    assert s["roster"] == {"rows": 18, "agents": 18}
    assert s["classes"] == {"count": 1, "graduates": 5}
    assert s["avg_planned_shrinkage_pct"] == pytest.approx(30)
    assert s["settings_version"]["global"]["latest_effective"] == "2020-01-01"
    s2 = {**s, "roster": {"rows": 20, "agents": 20}}
    cmp = {c["key"]: c for c in bl.compare_summaries(s, s2)}
    assert cmp["roster.agents"]["change"] == 2 and cmp["roster.agents"]["changed"]
    assert not cmp["classes.count"]["changed"]


# ---- Review round 2 -----------------------------------------------------------------

SIX = [MON + dt.timedelta(weeks=i) for i in range(6)]


def _sup_inputs(settings):
    p = plan(end_week=iso(SIX[-1]))
    return inputs(p, {"bo_shrinkage_pct": 0.3, **settings}, demand_rows=[{"week": iso(w), "productive_fte": 14} for w in SIX],
                  roster=[{**a, "hire_date": "2029-12-01"} for a in agents(10)])


@pytest.mark.parametrize("setting,expected", [
    ({"leave_allowance_days": 25}, "shrinkage"),
    ({"training_events": [{"start": iso(SIX[0]), "end": iso(SIX[-1]), "hours_per_week": 4}]}, "shrinkage"),
    ({"tenure_attrition_bands": [{"from_months": 0, "to_months": None, "rate_pct": 5}]}, "attrition"),
])
def test_supply_settings_drift_under_the_right_driver(setting, expected):
    """R2-6: the leave and training calendar moves the requirement through shrinkage, so its
    drift is reported as Shrinkage (not 'model settings' / 'hiring classes')."""
    base, now = _sup_inputs({}), _sup_inputs(setting)
    res = bl.decompose(bl.thaw_inputs(bl.freeze_inputs(base)), now, compute(base, "week")["upper"], "week")
    moved = {d["key"]: abs(d["avg_d_req"] or 0) + abs(d["avg_d_sup"] or 0) for d in res["drivers"]}
    total = sum(moved.values())
    assert total > 0.1
    assert moved[expected] >= 0.99 * total, moved


def test_settings_driver_mapping():
    assert bl.settings_driver("leave_phasing_monthly") == "shrinkage"
    assert bl.settings_driver("training_events") == "shrinkage"
    assert bl.settings_driver("hiring_max_class_size") == "other"
    assert bl.settings_driver("tenure_attrition_bands") == "attrition"
    assert bl.settings_driver("throughput_train_pct") == "classes"     # unchanged
    assert bl.settings_driver("occupancy_voice") == "model"


def test_frozen_inputs_are_clipped_without_changing_numbers():
    """R2-14: three years of daily history are cut to a year before the plan (+ the plan),
    and the frozen copy still gives exactly the same grid."""
    days = [dt.date(2027, 1, 4) + dt.timedelta(days=i) for i in range(3 * 365 + 60)]
    ts = {"bo_actual": [{"date": iso(d), "items": 900 + (i % 7) * 10, "sut_sec": 600} for i, d in enumerate(days)],
          "bo_forecast": [{"date": iso(d), "items": 1000, "sut_sec": 600} for d in days]}
    attr = [{"week": iso(dt.date(2027, 1, 4) + dt.timedelta(weeks=i)), "attrition_pct": 1 + (i % 3)} for i in range(150)]
    inp = inputs(plan("Volume Based"), {"util_bo": 0.85, "bo_shrinkage_pct": 0.3}, timeseries=ts, attrition_weekly=attr,
                 roster=agents(20))
    frozen = bl.freeze_inputs(inp)
    lo = W0 - dt.timedelta(days=bl.LOOKBACK_DAYS)
    assert len(frozen["timeseries"]["bo_actual"]) < len(days) / 2
    assert min(dt.date.fromisoformat(r["date"]) for r in frozen["timeseries"]["bo_actual"]) >= lo
    assert max(dt.date.fromisoformat(r["date"]) for r in frozen["timeseries"]["bo_forecast"]) <= W1 + dt.timedelta(days=6)
    assert frozen["attrition_weekly"][-8:] == attr[-8:]
    for g in ("week", "day", "month"):
        assert compute(bl.thaw_inputs(frozen), g)["upper"] == compute(inp, g)["upper"]
