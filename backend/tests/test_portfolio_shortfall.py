"""RB9-5: a business-area leadership pack (and the Ops "worst / top shortfalls") added required
and supply across plans first, so a Voice team 10 FTE short and a Back Office team 10 FTE over
read "0 weeks short, no risks". Each plan's own shortfall is added up instead, as on the
Roll-up page: staff are not banked across teams."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc.periods import portfolio_shortfall
from app.routers import governance as g

MON = dt.date(2030, 1, 7)
W = [(MON + dt.timedelta(weeks=i)).isoformat() for i in range(4)]
TODAY = dt.date(2030, 1, 1)


def _res(req: float, sup: float) -> dict:
    return {"upper": [{"metric": "FTE Required (#)", **{w: req for w in W}},
                      {"metric": "Projected Supply HC", **{w: sup for w in W}}], "tables": {}, "meta": {"periods": W}}


def test_portfolio_shortfall_adds_each_plans_own_shortfall():
    rows = [{"date": W[0], "required_fte": 50, "supply_fte": 40}, {"date": W[0], "required_fte": 30, "supply_fte": 40}]
    assert portfolio_shortfall(rows) == {W[0]: 10.0}


def test_rollup_pdf_does_not_net_teams():
    voice, bo = _res(50, 40), _res(30, 40)              # 10 short, 10 over, every week
    week = {"upper": g._total_rows(g.combine_plan_results([voice, bo])["upper"])}
    short = g._plans_shortfall([voice, bo])
    k = g._kpis(week["upper"], TODAY, short)
    assert k["weeks_short"] == 4 and k["peak_shortfall"] == pytest.approx(10)
    assert k["avg_over_under"] == pytest.approx(0)       # the net average is still shown, as a net figure
    risks = g._risks(week["upper"], TODAY, short=short)
    assert len(risks) == 4 and all(r["gap"] == pytest.approx(-10) for r in risks)
    # Without the per-plan shortfall the old pack said "0 weeks short, no risks".
    assert g._kpis(week["upper"], TODAY)["weeks_short"] == 0 and g._risks(week["upper"], TODAY) == []
