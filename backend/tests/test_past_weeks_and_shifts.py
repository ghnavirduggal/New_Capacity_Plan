"""Regression tests for review round 5: RB5-3 (channel shift into a week/month row moved
contacts into past days), RB5-10 (risk band averaged past weeks), RB5-11 (workspace card
netted surplus weeks against short weeks), RB5-2 (Preview Rebalance counted past weeks)
and a 0-hour roster row counted as a full-timer."""

from __future__ import annotations

import datetime as dt
import math
import uuid
from types import SimpleNamespace

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute
from app.routers.planning import _gap_next_weeks
from tests.test_pool_cache import PLANNER, env  # noqa: F401 - module fixture (own database)
from tests.test_review3_ux import make_plan


# ------------------------------------------------------------------ RB5-3

def test_channel_shift_into_a_monthly_row_stays_on_its_own_days(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2026, 12, 9))          # current week starts Mon 7 Dec
    plan = {"plan_type": "Volume Based", "start_week": "2026-11-30", "end_week": "2026-12-28", "channel": "Chat",
            "ft_weekly_hours": 40, "business_area": "R", "sub_business_area": "S"}
    chat = [{"month": "2026-12-01", "volume": 2300, "aht_sec": 600, "_grain": "month"}]   # 23 weekdays: 100 a day
    days = [dt.date(2026, 12, 1) + dt.timedelta(days=i) for i in range(31)]
    voice = [{"date": d.isoformat(), "volume": 1000, "aht_sec": 300, "_grain": "day"} for d in days if d.weekday() < 5]
    init = {"id": "a", "name": "bot", "channel": "Voice", "start_date": "2026-12-07", "target_pct": 10, "ramp_weeks": 0,
            "ramp_shape": "linear", "shift_channel": "Chat", "shift_pct": 50, "end_date": None, "sub_business_area": "",
            "site": "", "shift_aht_sec": None}
    s = {"chat_shrinkage_pct": 0.0}
    res = compute(PlanInputs(plan=plan, settings_for=lambda d: s, timeseries={"chat_forecast": chat}, deflection=[init],
                             shift_rows={"Voice": voice}), grain="day")
    fc = next(r for r in res["tables"]["fw"] if r["metric"] == "Forecast")
    assert fc["2026-12-01"] == pytest.approx(100.0) and fc["2026-12-04"] == pytest.approx(100.0)   # was 141.3
    assert fc["2026-12-07"] == pytest.approx(150.0) and fc["2026-12-31"] == pytest.approx(150.0)   # was 141.3
    added = sum(v for k, v in fc.items() if k != "metric" and k >= "2026-12-01") - 2300
    assert added == pytest.approx(19 * 50)                                     # 19 weekdays from 7 Dec x 50
    shift_in = next(r for r in res["tables"]["fw"] if r["metric"] == "Channel Shift In (#)")
    assert shift_in["2026-12-04"] == pytest.approx(0.0) and shift_in["2026-12-07"] == pytest.approx(50.0)


# ------------------------------------------------------------------ roster hours

@pytest.mark.parametrize("hours, status, fte", [(0, "FT", 0.0), ("0", "PT", 0.0), (20, "FT", 0.5), ("", "FT", 1.0),
                                                (None, "PT", 0.5), (-5, "FT", 0.0)])
def test_typed_zero_hours_is_zero_fte(hours, status, fte):
    ctx = SimpleNamespace(ft_hours=40.0, pt_hours=20.0)
    assert engine._fte_weight(ctx, {"ftpt_status": status, "ftpt_hours": hours}) == pytest.approx(fte)


# ------------------------------------------------------------------ RB5-11

def test_workspace_card_flags_a_short_week_even_when_later_weeks_cover_it():
    weeks = [(dt.date(2030, 1, 7) + dt.timedelta(weeks=i)).isoformat() for i in range(4)]
    upper = [{"metric": "FTE Over/Under (#)", **dict(zip(weeks, [-8.0, -8.0, 9.0, 9.0]))},
             {"metric": "FTE Required (#)", **{w: 100.0 for w in weeks}}]
    g = _gap_next_weeks(upper, dt.date(2030, 1, 7))
    assert g["gap"] == 0.5                                                      # the net average, as before
    assert g["short"] is True and g["weeks_short"] == 2 and g["worst"] == -8.0  # was not flagged
    ok = _gap_next_weeks([{"metric": "FTE Over/Under (#)", **{w: 1.0 for w in weeks}}], dt.date(2030, 1, 7))
    assert ok["short"] is False and ok["weeks_short"] == 0 and ok["worst"] == 1.0
    assert _gap_next_weeks([], dt.date(2030, 1, 7))["short"] is False


# ------------------------------------------------------------------ RB5-10 / RB5-2 (API)

@pytest.fixture
def past_plan(env, monkeypatch):
    """An 8-week plan whose first 4 weeks are in the past (today = Wed of week 5). Dates are
    near the real today: uploads refuse dates far from it."""
    real = dt.date.today()
    start = real - dt.timedelta(days=real.weekday(), weeks=4)
    pid = make_plan(env.c, PLANNER, name=f"Past weeks {uuid.uuid4().hex[:12]}", weeks=8, start=start.isoformat(),
                    sub_business_area="PastWk")
    rows = [{"week": (start + dt.timedelta(weeks=i)).isoformat(), "productive_fte": 70} for i in range(8)]
    r = env.c.post("/api/demand", headers=PLANNER, json={"scope": {"business_area": "Retail", "sub_business_area": "PastWk",
                                                                   "channel": "Back Office", "site": "Glasgow"},
                                                         "rows": rows, "default_shrinkage_pct": 30})
    assert r.status_code == 200, r.text
    today = start + dt.timedelta(weeks=4, days=2)
    monkeypatch.setattr(engine, "TODAY", lambda: today)
    return SimpleNamespace(pid=pid, start=start, this_week=(start + dt.timedelta(weeks=4)).isoformat())


def test_risk_band_uses_current_and_future_weeks_only(env, past_plan):
    r = env.c.post("/api/planning/plan/risk-band", headers=PLANNER, json={"plan_id": past_plan.pid, "cv": 0.1,
                                                                          "percentiles": ["p50", "p90"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["from_week"] == past_plan.this_week and body["past_plan"] is False
    p50, p90 = body["percentiles"]
    assert p50["avg"] == pytest.approx(100.0)                                   # 70 productive / 0.7
    # The demand uplift applies from this week on, so the band is the full uplift (was 106.41
    # with the 4 unchanged past weeks averaged in).
    assert p90["avg"] == pytest.approx(100.0 * math.exp(1.2816 * math.sqrt(math.log(1.01))), abs=0.05)   # lognormal, as Monte Carlo


def test_preview_rebalance_starts_this_week(env, past_plan):
    """RE12-3: moves carry no period key, so the old check read an empty set; the rows the
    preview measures are checked instead. Past weeks need 200 FTE (140 / 0.7), the current and
    later weeks 100 (70 / 0.7); with no roster the shortfall equals the requirement."""
    start = past_plan.start
    rows = [{"week": (start + dt.timedelta(weeks=i)).isoformat(), "productive_fte": 140 if i < 4 else 70} for i in range(8)]
    r = env.c.post("/api/demand", headers=PLANNER, json={"scope": {"business_area": "Retail", "sub_business_area": "PastWk",
                                                                   "channel": "Back Office", "site": "Glasgow"},
                                                         "rows": rows, "default_shrinkage_pct": 30})
    assert r.status_code == 200, r.text
    r = env.c.post("/api/planning/plan/rebalancing", headers=PLANNER,
                   json={"plan_id": past_plan.pid, "grain": "week", "start_date": start.isoformat()})
    assert r.status_code == 200, r.text
    body = r.json()
    wf = body["workforce"]
    assert body["first_period"] == past_plan.this_week
    assert [b["plan_id"] for b in wf["scope_balance"]] == [past_plan.pid]
    oh = wf["org_hiring"]
    assert oh["periods"] == 4                                                    # 8 if past weeks counted
    assert oh["estimated_shortfall_fte"] == pytest.approx(100.0, abs=0.01)       # 150 if past weeks counted
    assert oh["peak_shortfall_fte"] == pytest.approx(100.0, abs=0.01)            # 200 if past weeks counted
