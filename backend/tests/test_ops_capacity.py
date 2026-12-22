"""Round-7 review RB7-6: the Ops dashboard's Capacity tab (plan table and breakdowns).

* At Day grain the range averages come from the week figures, as the KPI cards do (RB6-3
  fixed the cards only): an exactly staffed back office showed Required 35.71 / Supply 50.
* Each plan is averaged over its own periods: a 4-week plan in an 8-week window showed half
  its required and supply."""

from __future__ import annotations

import datetime as dt

import pytest

from tests.test_api_db import DAVE, MON, client  # noqa: F401

START = dt.date.fromisoformat(MON)


def _plan(c, name, sba, weeks, demand, agents):
    body = {"business_area": "OpsCap", "sub_business_area": sba, "channels": ["Back Office"], "plan_name": name,
            "plan_type": "FTE Demand Based", "start_week": MON, "end_week": (START + dt.timedelta(weeks=weeks - 1)).isoformat(),
            "ft_weekly_hours": 40, "is_current": True, "location": "UK", "site": "Glasgow", "confirm_demote": True}
    r = c.post("/api/planning/plan", headers=DAVE, json=body)
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    rows = [{"week": (START + dt.timedelta(weeks=i)).isoformat(), "total_fte": demand} for i in range(weeks)]
    assert c.post("/api/demand", headers=DAVE, json={"scope": {"business_area": "OpsCap", "sub_business_area": sba,
                                                               "channel": "Back Office", "site": "Glasgow"},
                                                     "rows": rows, "default_shrinkage_pct": 30}).status_code == 200
    roster = [{"brid": f"{sba}{i}", "role": "Agent", "ftpt_status": "FT"} for i in range(agents)]
    assert c.post("/api/planning/plan/table", headers=DAVE, json={"plan_id": pid, "name": "emp", "rows": roster}).status_code == 200
    return pid


def _capacity(c, grain, weeks):
    end = (START + dt.timedelta(weeks=weeks - 1, days=6)).isoformat()
    r = c.post("/api/ops/hub", headers=DAVE, json={"tab": "capacity", "filters": {"grain": grain, "start_date": MON,
                                                                                  "end_date": end, "ba": ["OpsCap"]}})
    assert r.status_code == 200, r.text
    return r.json()["data"]


@pytest.fixture(scope="module")
def plans(client):
    return {"long": _plan(client, "Long 8w", "Cards", 8, 50, 50), "short": _plan(client, "Short 4w", "Loans", 4, 50, 40)}


def test_each_plan_is_averaged_over_its_own_periods(client, plans):
    d = _capacity(client, "W", 8)
    got = {p["plan_name"]: (p["avg_required"], p["avg_supply"], p["avg_over_under"]) for p in d["plans"]}
    assert got["Long 8w"] == (50, 50, 0)
    assert got["Short 4w"] == (50, 40, -10)          # was 25 / 20 / -5: divided by the 8-week window
    # The breakdowns stay averages over the whole range (a plan not running counts 0): Loans 4 of 8 weeks.
    loans = next(b for b in d["breakdowns"]["sba"] if b["name"] == "Loans")
    assert (loans["required"], loans["supply"]) == (25, 20)


def test_day_grain_table_and_breakdowns_match_week(client, plans):
    week, day = _capacity(client, "W", 4), _capacity(client, "D", 4)
    as_table = lambda d: sorted((p["plan_name"], p["avg_required"], p["avg_supply"], p["avg_over_under"]) for p in d["plans"])  # noqa: E731
    assert as_table(day) == as_table(week)             # Day used to show 35.71 required for 50 (weekends averaged in)
    assert day["breakdowns"] == week["breakdowns"]
    assert day["kpis"] == week["kpis"]


def test_total_calls_count_only_days_in_range(monkeypatch):
    """RD9-1's rule for flows: at Week grain the whole edge weeks' calls were counted."""
    import datetime as _dt

    from app.routers import insights
    lo, hi = _dt.date(2027, 1, 6), _dt.date(2027, 1, 19)          # Wed .. Tue: 14 days
    days = [{"date": (_dt.date(2027, 1, 4) + _dt.timedelta(days=i)).isoformat(), "ch": "Voice", "volume": 100.0,
             "required_fte": 1.0, "supply_fte": 1.0, "ba": "B", "site": "S", "aht": 300} for i in range(21)]
    weeks = [{"date": d, "ch": "Voice", "volume": 700.0, "required_fte": 1.0, "supply_fte": 1.0, "ba": "B", "site": "S",
              "aht": 300} for d in ("2027-01-04", "2027-01-11", "2027-01-18")]
    monkeypatch.setattr(insights, "_rows", lambda db, f, grain="day": days)
    monkeypatch.setattr(insights, "workforce_preview", lambda *a, **k: {})
    monkeypatch.setattr(insights, "lending_groups", lambda *a, **k: {})
    monkeypatch.setattr(insights, "_filtered_plans", lambda *a, **k: [])
    f = {"start_date": lo.isoformat(), "end_date": hi.isoformat(), "grain": "W"}
    out = insights.ops_summary(None, f, weeks)
    assert out["insights"]["total_calls"] == 1400
