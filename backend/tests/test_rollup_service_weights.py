"""RB7-12: roll-ups weight service measures (SL, ASA, abandon) by each plan's contacts, the
same rule a plan uses from interval to month, not by FTE Required: a 10,000-call team at
90.9 % and a 750-call team at 61.9 % roll up to 88.8 %, not 87.2 %."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute
from app.routers.planning import combine_plan_results

iso = dt.date.isoformat
MON = dt.date(2030, 1, 7)


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def _res(vol, agents):
    days = [MON + dt.timedelta(days=i) for i in range(7)]
    ts = {"voice_forecast": [{"date": iso(d), "volume": vol if d.weekday() < 5 else 0, "aht_sec": 300, "_grain": "day"}
                             for d in days]}
    roster = [{"brid": f"A{i}", "role": "Agent", "ftpt_status": "FT", "hire_date": "2020-01-01"} for i in range(agents)]
    plan = {"plan_type": "Volume Based", "start_week": iso(MON), "end_week": iso(MON), "channel": "Voice",
            "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    return compute(PlanInputs(plan=plan, settings_for=lambda d: {"shrinkage_pct": 0.3}, timeseries=ts, roster=roster))


def _v(res, table, metric):
    rows = res["upper"] if table == "upper" else res["tables"][table]
    return next(r for r in rows if r["metric"] == metric)[iso(MON)]


def test_rollup_sl_and_asa_are_contact_weighted():
    a, b = _res(2000, 40), _res(150, 4)
    va, vb = _v(a, "fw", "Forecast"), _v(b, "fw", "Forecast")
    c = combine_plan_results([a, b])
    for m in ("Projected Service Level", "Projected ASA (s)"):
        sa, sb = _v(a, "upper", m), _v(b, "upper", m)
        assert sa != pytest.approx(sb, abs=1)                        # the two teams differ
        assert _v(c, "upper", m) == pytest.approx((va * sa + vb * sb) / (va + vb), abs=0.02), m
    # The red team's figures: 88.8 % / 17.3 s (FTE weighting gave 87.2 % / 25.3 s).
    assert _v(c, "upper", "Projected Service Level") == pytest.approx(88.83, abs=0.3)
    assert _v(c, "upper", "Projected ASA (s)") == pytest.approx(17.28, abs=0.5)
