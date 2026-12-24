"""RB11-6: month roll-ups added each plan's full month level, even for a plan covering a few
days of the month. A (7 Jan - 3 Mar) and B (28 Jan - 3 Mar), 10 FTE each every week: January
read 20 FTE. Decision: a level across plans is averaged over the days any plan covers:
(10 x 25 + 10 x 4) / 25 = 11.6 FTE (calendar days, as each plan's own month average)."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute
from app.routers.planning import _weight_levels, combine_plan_results

iso = dt.date.isoformat
A0, B0, END = dt.date(2030, 1, 7), dt.date(2030, 1, 28), dt.date(2030, 2, 25)


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2029, 12, 1))


def _plan(start):
    p = {"plan_type": "FTE Demand Based", "start_week": iso(start), "end_week": iso(END), "channel": "Back Office",
         "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    weeks = [start + dt.timedelta(weeks=i) for i in range((END - start).days // 7 + 1)]
    s = {"bo_shrinkage_pct": 0.0, "shrinkage_pct": 0.0, "hours_per_fte": 8}
    return compute(PlanInputs(plan=p, settings_for=lambda d: s,
                              demand_rows=[{"week": iso(w), "productive_fte": 10} for w in weeks]), grain="month")


def _upper(res, metric):
    return next(r for r in res["upper"] if r["metric"] == metric)


def test_month_level_is_averaged_over_the_days_covered():
    a, b = _plan(A0), _plan(B0)
    jan = "2030-01-01"
    assert _upper(a, "FTE Required (#)")[jan] == pytest.approx(10) and _upper(b, "FTE Required (#)")[jan] == pytest.approx(10)
    both = combine_plan_results([a, b])
    assert _upper(both, "FTE Required (#)")[jan] == pytest.approx((10 * 25 + 10 * 4) / 25, abs=0.01)   # not 20
    assert _upper(both, "FTE Required (#)")["2030-02-01"] == pytest.approx(20)                         # same days: a sum


def test_mixed_plan_types_average_the_total_over_the_days_covered_too():
    """The total requirement of plans that name it differently was still a plain sum (21.76)."""
    fte = _plan(A0)
    vol = compute(PlanInputs(plan={**_plan_record(B0), "plan_type": "Volume Based"},
                             settings_for=lambda d: {"bo_shrinkage_pct": 0.0, "shrinkage_pct": 0.0, "hours_per_fte": 8},
                             timeseries={"bo_forecast": [{"date": iso(B0 + dt.timedelta(weeks=i)), "volume": 4000, "sut_sec": 360}
                                                         for i in range(5)]}), grain="month")
    jan = "2030-01-01"
    a, b = _upper(fte, "FTE Required (#)")[jan], _upper(vol, "FTE Required @ Forecast Volume")[jan]
    assert a > 0 and b > 0
    both = combine_plan_results([fte, vol])
    assert _upper(both, "FTE Required (#)")[jan] == pytest.approx((a * 25 + b * 4) / 25, abs=0.02)
    assert _upper(both, "FTE Over/Under (#)")[jan] == pytest.approx(-(a * 25 + b * 4) / 25, abs=0.02)   # no supply


def test_week_grain_is_still_a_plain_sum():
    a = compute(PlanInputs(plan={**_plan_record(A0)}, settings_for=lambda d: {"bo_shrinkage_pct": 0.0, "hours_per_fte": 8},
                           demand_rows=[{"week": iso(A0 + dt.timedelta(weeks=i)), "productive_fte": 10} for i in range(8)]))
    b = compute(PlanInputs(plan={**_plan_record(B0)}, settings_for=lambda d: {"bo_shrinkage_pct": 0.0, "hours_per_fte": 8},
                           demand_rows=[{"week": iso(B0 + dt.timedelta(weeks=i)), "productive_fte": 10} for i in range(5)]))
    both = combine_plan_results([a, b])
    assert _upper(both, "FTE Required (#)")[iso(B0)] == pytest.approx(20)


def _plan_record(start):
    return {"plan_type": "FTE Demand Based", "start_week": iso(start), "end_week": iso(END), "channel": "Back Office",
            "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}


def test_portfolio_rows_are_weighted_so_period_sums_are_levels():
    rows = [{"date": "2030-01-01", "required_fte": 10.0, "supply_fte": 8.0, "productive_fte": None,
             "covered": ["2030-01-07", "2030-01-31"]},
            {"date": "2030-01-01", "required_fte": 10.0, "supply_fte": 0.0, "productive_fte": 10.0,
             "covered": ["2030-01-28", "2030-01-31"]}]
    _weight_levels(rows)
    assert sum(r["required_fte"] for r in rows) == pytest.approx(11.6)
    assert rows[0]["supply_fte"] == pytest.approx(8.0) and rows[1]["productive_fte"] == pytest.approx(1.6)


def test_a_period_with_a_row_of_unknown_coverage_is_left_whole():
    """Review on #126: weighting only the covered rows mixed weighted and unweighted levels."""
    rows = [{"date": "2030-01-01", "required_fte": 10.0, "covered": ["2030-01-28", "2030-01-31"]},
            {"date": "2030-01-01", "required_fte": 10.0}]
    _weight_levels(rows)
    assert [r["required_fte"] for r in rows] == [10.0, 10.0] and "level_weight" not in rows[0]


def test_billable_training_hours_add_up_at_month_grain():
    """Review on #126: training hours (a flow) went through the level path and were under-counted."""
    def res(start, hours):
        return {"meta": {"plan_type": "Billable Hours Based", "periods": ["2030-01-01"],
                         "period_days": {"2030-01-01": [iso(start), "2030-01-31"]}},
                "upper": [{"metric": "Training", "2030-01-01": hours}], "tables": {}}
    both = combine_plan_results([res(A0, 100.0), res(B0, 40.0)])
    assert _upper(both, "Training")["2030-01-01"] == pytest.approx(140.0)


def test_month_tl_ratio_is_the_average_of_its_days():
    """The month showed the 1st's ratio, even when the 1st was before the plan's own first day."""
    def ratio(cut):
        res = compute(PlanInputs(plan=_plan_record(A0), settings_for=lambda d: {"tl_agent_ratio": 10 if d < cut else 20}), "month")
        return next(r for r in res["tables"]["ratio"] if r["metric"] == "Planned TL/Agent Ratio")["2030-01-01"]
    assert ratio(A0) == pytest.approx(20)
    assert ratio(dt.date(2030, 1, 21)) == pytest.approx((10 * 14 + 20 * 11) / 25)      # 7-20 January, then 21-31
