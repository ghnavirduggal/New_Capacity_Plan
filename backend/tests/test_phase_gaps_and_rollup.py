"""docs/specs/0004: days between training, nesting and production count as the ramp-up, and an
upload's intervals, days, weeks and months roll up instead of adding up."""
import datetime as dt

import pytest

from app import dq
from app.calc import engine
from app.calc.engine import PlanInputs, compute

MON = dt.date(2030, 1, 7)
S = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, "nesting_weeks": 1, "nesting_productivity_pct": [40, 60]}


def day(n):
    return (MON + dt.timedelta(days=n)).isoformat()


@pytest.fixture(autouse=True, params=[False, True], ids=["fast loop", "reference loop"])
def _today(monkeypatch, request):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))
    monkeypatch.setattr(engine, "USE_REFERENCE_ROSTER_LOOP", request.param)


def _compute(ptype="FTE Demand Based", channel="Back Office", weeks=4, grain="day", settings=None, **kw):
    p = {"plan_type": ptype, "start_week": day(0), "end_week": day(7 * (weeks - 1)), "channel": channel,
         "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    return compute(PlanInputs(plan=p, settings_for=lambda d: {**S, **(settings or {})}, **kw), grain=grain)


def _row(res, metric, table="upper"):
    rows = res["upper"] if table == "upper" else res["tables"][table]
    return {k: v for k, v in next(r for r in rows if r["metric"] == metric).items() if k != "metric"}


def _supply(**kw):
    return [round(v or 0, 2) for v in list(_row(_compute(**kw), "Projected Supply HC").values())]


NESTING = {"training_start": day(0), "training_end": day(4), "nesting_start": day(7), "nesting_end": day(13), "production_start": day(18)}
NO_NESTING = {"training_start": day(0), "training_end": day(4), "production_start": day(14)}


@pytest.mark.parametrize("dates, expected", [
    # Training to Fri 11 Jan; the weekend and the first nesting week at 40 %; the wait for production
    # (Mon 21 to Thu 24, the second week from nesting) at 60 %; then full.
    (NESTING, {0: 0, 4: 0, 5: 4, 7: 4, 13: 4, 14: 6, 17: 6, 18: 10}),
    (NO_NESTING, {0: 0, 4: 0, 5: 0, 13: 0, 14: 10}),
])
def test_days_between_phases_use_the_scopes_ramp_up(dates, expected):
    own = _supply(roster=[{"brid": f"b{i}", "role": "Agent", **dates} for i in range(10)])
    klass = {"class_reference": "C1", "grads_needed": 10, "status": "confirmed", **dates}
    if "nesting_end" not in dates:
        klass["nesting_weeks"] = 0
    linked = _supply(classes=[klass], roster=[{"brid": f"b{i}", "role": "Agent", "class_ref": "C1"} for i in range(10)])
    assert {i: own[i] for i in expected} == expected
    assert own == linked == _supply(classes=[klass])


def test_the_wait_for_production_keeps_the_class_throughput():
    klass = {"class_reference": "C1", "grads_needed": 10, "status": "confirmed", **NESTING}
    got = _supply(classes=[klass], settings={"throughput_train_pct": 80, "throughput_nest_pct": 50})
    # 8 pass training (40 %), 4 pass nesting (60 % while they wait).
    assert (got[7], got[14], got[18]) == (3.2, 2.4, 4)


def _forecast(rows, channel="Voice", grain="day", **kw):
    kind = {"Voice": "voice", "Back Office": "bo"}[channel]
    return _row(_compute("Volume Based", channel, weeks=8, grain=grain, timeseries={f"{kind}_forecast": rows}, **kw), "Forecast", "fw")


IVL = [{"date": day(0), "interval": f"{h:02d}:00", "volume": 10, "aht_sec": 300, "_grain": "interval"} for h in range(8, 18)]


def test_viewers_see_the_transfer_dates():
    from app.access import ROSTER_SAFE_FIELDS
    assert {"transferdate", "transferreturndate", "promotiondate", "promotionstopdate"} <= ROSTER_SAFE_FIELDS


def test_interval_rows_replace_their_daily_total():
    total = {"date": day(0), "volume": 120, "aht_sec": 300, "_grain": "day"}
    both, alone = (_compute("Volume Based", "Voice", timeseries={"voice_forecast": r}) for r in (IVL + [total], IVL))
    assert _row(both, "Forecast", "fw") == _row(alone, "Forecast", "fw") and _row(both, "Forecast", "fw")[day(0)] == 100
    assert both["upper"] == alone["upper"]
    # A day with no interval rows still uses its total.
    assert _forecast(IVL + [total, {**total, "date": day(1)}])[day(1)] == 120


def test_a_week_or_month_total_fills_only_the_days_without_daily_rows():
    days = [{"date": day(i), "items": 100, "sut_sec": 360, "_grain": "day"} for i in range(5)]
    week = {"date": day(0), "items": 1000, "sut_sec": 360, "_grain": "week"}
    assert _forecast(days + [week], "Back Office", "week")[day(0)] == 500
    assert _forecast(days[:2] + [week], "Back Office", "week")[day(0)] == 800          # 2 x 100 + 3 x 200
    month = {"date": "2030-02-01", "items": 20000, "sut_sec": 360, "_grain": "month"}   # 20 working days
    feb4 = {"date": "2030-02-04", "items": 300, "sut_sec": 360, "_grain": "day"}
    got = _forecast([month, feb4], "Back Office")
    assert (got["2030-02-01"], got["2030-02-04"], got["2030-02-05"]) == (1000, 300, 1000)


def test_billable_day_figures_beside_interval_volumes_are_still_used():
    rows = IVL + [{"date": day(0), "billable_hours": 80, "_grain": "day"}]
    res = _compute("Billable Hours Based", "Voice", timeseries={"voice_forecast": rows})
    assert _row(res, "Billable Hours", "fw")[day(0)] == 80


def test_a_total_added_beside_saved_detail_is_reported():
    total = {"date": day(0), "volume": 500, "_grain": "day"}
    (issue,) = dq.covered_issues([total, {**total, "date": day(1)}], IVL)
    assert issue["check"] == "covered" and issue["details"] == [f"{day(0)} (day total)"]
    month = {"date": "2030-01-01", "volume": 500, "_grain": "month"}
    assert dq.covered_issues([month], IVL)[0]["details"] == ["2030-01-01 (month total)"]
    # Detail over a total, another measure, or the same grain again: nothing to report.
    assert dq.covered_issues(IVL, [total]) == dq.covered_issues([total], [total]) == []
    assert dq.covered_issues([{"date": day(0), "billable_hours": 8, "_grain": "day"}], IVL) == []


def test_fte_demand_intervals_replace_their_daily_total():
    ivl = [{"date": day(0), "interval": f"{h:02d}:00", "productive_fte": 10, "_grain": "interval"} for h in range(8, 16)]
    res = [_compute(channel="Voice", demand_rows=r) for r in (ivl, ivl + [{"date": day(0), "productive_fte": 10, "_grain": "interval"}])]
    assert res[0]["upper"] == res[1]["upper"]


def test_a_daily_total_beside_intervals_is_no_outlier_and_fte_is_not_summed():
    cfg, today = dict(dq.DEFAULTS), MON + dt.timedelta(days=70)
    old = [{**r, "date": day(7 * w)} for w in range(10) for r in IVL]
    new = old[-10:] + [{"date": day(63), "volume": 100, "_grain": "day"}]
    assert "outlier" not in {i["check"] for i in dq.check_loaded(dq.spec_for("ts_voice_forecast"), new, old[:-10] + new, cfg, today)}
    fte = [{"date": day(63), "interval": f"{h:02d}:00", "total_fte": 10} for h in range(8, 16)] + [{"date": day(63), "total_fte": 10}]
    assert "reconcile" not in {i["check"] for i in dq.check_loaded(dq.spec_for("fte_demand"), fte, fte, cfg, today)}
