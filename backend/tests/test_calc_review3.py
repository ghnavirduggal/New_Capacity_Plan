"""Regression tests for the round-3 calculation review (findings RB-1 … RB-17).

Every expectation is worked by hand in the comments. Engine tests call
``compute(PlanInputs(...))`` directly; router helpers are exercised as pure functions.
"""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute
from app.routers import planning

MON = dt.date(2030, 1, 7)   # a Monday, safely in the future
DAY = dt.timedelta(days=1)
W = [MON + dt.timedelta(weeks=i) for i in range(16)]
iso = lambda d: d.isoformat()  # noqa: E731


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def plan(ptype="FTE Demand Based", weeks=4, channel="Back Office", **kw):
    p = {"plan_type": ptype, "start_week": iso(MON), "end_week": iso(MON + dt.timedelta(weeks=weeks - 1)),
         "channel": channel, "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    p.update(kw)
    return p


def inputs(p, settings=None, **kw):
    s = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, **(settings or {})}
    return PlanInputs(plan=p, settings_for=lambda d: s, **kw)


def row(res, table, metric):
    rows = res["upper"] if table == "upper" else res["tables"][table]
    return next(r for r in rows if r["metric"] == metric)


def agents(n, **extra):
    return [{"employee_id": f"e{i}", "role": "Agent", "production_start": "2029-01-01", **extra} for i in range(n)]


# ---- RB-9: Monte Carlo per week ----------------------------------------------------------

def test_rb9_monte_carlo_every_week_must_be_covered():
    # 12 weeks: 10 FTE required in W0-W5, 30 FTE in W6-W11; supply 25 every week; CV 10 %.
    # Lognormal multiplier m: sigma = sqrt(ln(1 + 0.1^2)) = 0.09975, mu = -sigma^2 / 2 = -0.004975.
    # The plan is covered only when m <= 25 / 30 = 0.8333 (the 30-FTE weeks bind):
    #   z = (ln 0.8333 - mu) / sigma = (-0.18232 + 0.004975) / 0.09975 = -1.778 -> P = 0.0377.
    # (The old horizon-average method said 0.99.) Peak-week P90 = 30 x exp(mu + 1.2816 sigma)
    #   = 30 x exp(0.12286) = 30 x 1.1307 = 33.92 FTE (old: 22.6).
    req = {iso(w): (10.0 if i < 6 else 30.0) for i, w in enumerate(W[:12])}
    sup = {iso(w): 25.0 for w in W[:12]}
    sim = planning.coverage_simulation(req, sup, 0.10, 4000, 7, MON)
    assert sim["coverage_prob"] == pytest.approx(0.0377, abs=0.012)
    assert sim["shortfall_prob"] == pytest.approx(1 - sim["coverage_prob"])
    assert sim["required_p90"] == pytest.approx(33.92, abs=0.5)
    assert sim["peak_week"] == iso(W[6]) and sim["supply"] == 25.0
    by = {x["week"]: x["coverage_prob"] for x in sim["coverage_by_week"]}
    assert by[iso(W[0])] == 1.0                                   # 25 / 10 = 2.5: never short
    assert by[iso(W[11])] == pytest.approx(sim["coverage_prob"])  # the binding weeks
    # Expected short weeks = 6 x (1 - 0.0377) = 5.77.
    assert sim["expected_short_weeks"] == pytest.approx(6 * (1 - sim["coverage_prob"]), abs=0.01)


def test_rb9_monte_carlo_skips_past_weeks_and_well_covered_plan_is_safe():
    # Supply 1.3 x requirement every week: short only if m > 1.3, z = (ln 1.3 + 0.004975) / 0.09975 = 2.68
    # -> P(short) = 0.0037, so coverage > 0.99. Past weeks (before the current week) are ignored, even short ones.
    req = {iso(w): 20.0 for w in W[:8]}
    sup = {iso(w): 26.0 for w in W[:8]}
    sup[iso(W[0])] = 0.0                       # a past week, hopelessly short
    sim = planning.coverage_simulation(req, sup, 0.10, 4000, 3, W[1])
    assert sim["weeks_considered"] == 7 and sim["first_week"] == iso(W[1])
    assert sim["coverage_prob"] > 0.99


def test_rb10_blank_cv_is_ten_percent_and_fraction_convention():
    assert planning._cv(None, {}) == (0.10, "default (10%)")
    assert planning._cv(None, {"cv": 0.12})[0] == pytest.approx(0.12)
    assert planning._cv(None, {"cv": 12})[0] == pytest.approx(0.12)   # > 1 read as a percentage
