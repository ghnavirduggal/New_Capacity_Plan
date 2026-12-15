"""Regression tests for review RB5-4: roll-ups combine rates of people from people
(total leavers over total headcount, agents over team leaders), not by FTE Required."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute
from app.routers.planning import combine_plan_results

MON = dt.date(2030, 1, 7)
W = MON.isoformat()


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 3, 1))


def _plan(n_staff, leavers_per_week, demand, tl=0, overrides=None):
    p = {"plan_type": "FTE Demand Based", "start_week": W, "end_week": (MON + dt.timedelta(weeks=3)).isoformat(),
         "channel": "Back Office", "ft_weekly_hours": 40, "business_area": "R"}
    roster = []
    for i in range(n_staff):
        r = {"Employee ID": str(i), "Role": "Agent", "production_start": "2029-01-01"}
        if i < leavers_per_week * 4:
            r["termination_date"] = (MON + dt.timedelta(weeks=i // leavers_per_week, days=2)).isoformat()
        roster.append(r)
    roster += [{"Employee ID": f"TL{i}", "Role": "Team Leader", "production_start": "2029-01-01"} for i in range(tl)]
    dem = [{"week": (MON + dt.timedelta(weeks=i)).isoformat(), "productive_fte": demand} for i in range(4)]
    return compute(PlanInputs(plan=p, settings_for=lambda d: {"bo_shrinkage_pct": 0}, roster=roster, demand_rows=dem,
                              overrides=overrides or {}))


def _v(res, table, metric):
    return next(r for r in res["tables"][table] if r["metric"] == metric)[W]


def test_rollup_attrition_is_total_leavers_over_total_headcount():
    a = _plan(50, 1, 100)     # large requirement, small team, 1 leaver a week
    b = _plan(200, 20, 10)    # small requirement, large team, 20 leavers a week
    c = combine_plan_results([a, b])
    leavers = _v(a, "attr", "Actual Attrition HC (#)") + _v(b, "attr", "Actual Attrition HC (#)")
    hc = _v(a, "hc", "Planned/Tactical HC (#)") + _v(b, "hc", "Planned/Tactical HC (#)")
    assert _v(c, "attr", "Actual Attrition %") == pytest.approx(round(leavers / hc * 100, 2))
    assert _v(c, "attr", "Actual Attrition %") == pytest.approx(8.94, abs=0.01)          # was 2.82 (FTE-weighted)
    assert _v(c, "attr", "Variance vs Planned") == pytest.approx(
        _v(c, "attr", "Actual Attrition %") - _v(c, "attr", "Planned Attrition %"), abs=0.02)


def test_one_plan_rollup_keeps_the_plans_own_rates():
    a = _plan(80, 2, 60, tl=5)
    c = combine_plan_results([a])
    for table, metric in (("attr", "Actual Attrition %"), ("attr", "Planned Attrition %"),
                          ("ratio", "Actual TL/Agent Ratio"), ("ratio", "Planned TL/Agent Ratio")):
        assert _v(c, table, metric) == pytest.approx(_v(a, table, metric), abs=0.01), metric


def test_rollup_tl_ratio_is_agents_over_team_leaders():
    a = _plan(100, 0, 95, tl=10)       # 10 agents per TL
    b = _plan(60, 0, 70, tl=2)         # 30 agents per TL
    c = combine_plan_results([a, b])
    agents = _v(a, "hc", "Planned/Tactical HC (#)") + _v(b, "hc", "Planned/Tactical HC (#)")
    tls = (_v(a, "hc", "Planned/Tactical HC (#)") / _v(a, "ratio", "Actual TL/Agent Ratio")
           + _v(b, "hc", "Planned/Tactical HC (#)") / _v(b, "ratio", "Actual TL/Agent Ratio"))
    assert _v(c, "ratio", "Actual TL/Agent Ratio") == pytest.approx(agents / tls, abs=0.01)   # 160 / 12 = 13.33
