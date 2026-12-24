"""Spec 0006: completed weeks are judged on actual volume, AHT and shrinkage."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute
from app.calc.util import monday
from tests.test_api_db import as_, client, new_plan  # noqa: F401  (module-scoped fixture)

W1, W2, W3 = (dt.date(2030, 1, 7) + dt.timedelta(weeks=k) for k in range(3))
ROW = "FTE Over/Under vs Actual"
S = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, "util_bo": 0.8, "occupancy_cap_voice": 0.8, "daily_volume_sizing": "linear"}


@pytest.fixture(autouse=True)
def _today(request, monkeypatch):
    if "client" in request.fixturenames:        # the API tests run on the real date
        return
    monkeypatch.setattr(engine, "TODAY", lambda: W3 + dt.timedelta(days=2))     # W1 and W2 are over, W3 is in progress


def _run(forecast, actual, shrinkage=(), grain="week", ptype="Volume Based", channel="Back Office", settings=S, **more):
    plan = {"plan_type": ptype, "start_week": W1.isoformat(), "end_week": W3.isoformat(), "channel": channel, "ft_weekly_hours": 40,
            "pt_weekly_hours": 20, "business_area": "Retail", "sub_business_area": "Cards"}
    ts = {"bo_forecast": forecast, "bo_actual": actual} if forecast is not None else {}
    res = compute(PlanInputs(plan=plan, settings_for=lambda d: settings, timeseries={**ts, **more.pop("timeseries", {})},
                             shrinkage_weekly=list(shrinkage), **more), grain)
    return {r["metric"]: r for r in res["upper"]}, res["meta"]["planned_used"]


def _wk(w, items, sut=360, **more):
    return {"date": w.isoformat(), "_grain": "week", "items": items, **({"sut_sec": sut} if sut else {}), **more}


def _shr(w, pct, **more):
    return {"week": w.isoformat(), "program": "Retail", "overall_pct": pct, "ooo_pct": pct, "ino_pct": 0, **more}


def test_the_worked_example():
    """Plan: 2,240 items x 360 s / 80 % / 40 h = 7 productive FTE, / 70 % = 10 FTE every week.
    Week 1 really had 2,560 items x 400 s at 20 % shrinkage: 8.89 / 0.8 = 11.11 FTE."""
    up, planned = _run([_wk(w, 2240) for w in (W1, W2, W3)], [_wk(W1, 2560, 400)], [_shr(W1, 20)])
    week = lambda m: [up[m][w.isoformat()] for w in (W1, W2, W3)]  # noqa: E731
    assert week("FTE Required @ Forecast Volume") == [10, 10, 10]               # the forecast rows stay
    assert week("FTE Over/Under vs MTP") == [-10, -10, -10]
    assert week("FTE Required @ Actual Volume") == [11.11, 10, 0]
    assert week(ROW) == [-11.11, -10, None]                                     # nobody on the roster; week 3 is not over
    assert planned == {W2.isoformat(): ["shrinkage", "volume"]}


@pytest.mark.parametrize("actual,shr,need,planned", [
    ([], [_shr(W1, 20)], 8.75, ["volume"]),                     # 7 productive FTE / 80 %
    ([_wk(W1, 2560, 400)], [], 12.70, ["shrinkage"]),           # 8.89 / 70 %
    ([_wk(W1, 2560, None)], [_shr(W1, 20)], 10.0, ["AHT"]),     # 8 (planned 360 s) / 80 %
    ([_wk(W1, 0)], [_shr(W1, 20)], 0.0, []),                    # an uploaded 0 is an actual
    ([_wk(W1, 2560, 400)], [_shr(W1, 0)], 8.89, []),            # an uploaded 0 % too
    ([], [], 10.0, ["shrinkage", "volume"]),
])
def test_a_figure_that_was_not_uploaded_is_the_planned_one_and_is_named(actual, shr, need, planned):
    up, used = _run([_wk(w, 2240) for w in (W1, W2, W3)], actual, shr)
    assert up[ROW][W1.isoformat()] == pytest.approx(-need, abs=0.01)
    assert used.get(W1.isoformat(), []) == planned


def test_a_billable_only_actual_file_is_no_actual_volume():
    row = {"date": W1.isoformat(), "_grain": "week", "billable_hours": 100}
    up, used = _run([_wk(w, 2240) for w in (W1, W2, W3)], [row], [_shr(W1, 20)])
    assert up[ROW][W1.isoformat()] == -8.75 and used[W1.isoformat()] == ["volume"]


def test_a_month_in_progress_is_its_past_on_actuals_and_the_rest_as_planned():
    fc = [_wk(w, 2240) for w in (W1, W2, W3)]
    up, used = _run(fc, [_wk(W1, 2560, 400)], [_shr(W1, 20)], grain="month")
    hours = 11.1111 * 40 + 400 + 400                                    # weeks 1, 2 (planned) and 3 (in progress)
    paid = 10 * 40 * 3 / up["FTE Required @ Forecast Volume"]["2030-01-01"]
    assert up[ROW]["2030-01-01"] == pytest.approx(-hours / paid, abs=0.01)
    assert used == {"2030-01-01": ["shrinkage", "volume"]}
    day, _ = _run(fc, [_wk(W1, 2560, 400)], [_shr(W1, 20)], grain="day")
    assert day[ROW][W1.isoformat()] == pytest.approx(-11.11, abs=0.01) and day[ROW][W3.isoformat()] is None


def test_every_channel_uses_its_own_actuals():
    rows = [_wk(w, 2240) for w in (W1, W2, W3)]
    voice = [{"date": w.isoformat(), "_grain": "week", "volume": 2240, "aht_sec": 360} for w in (W1, W2, W3)]
    up, used = _run(rows, [_wk(W1, 2560, 400)], [_shr(W1, 20, channel="Back Office"), _shr(W1, 50, channel="Voice")],
                    channel="Back Office, Voice", timeseries={"voice_forecast": voice})
    # Back Office 8.89 / 0.8 = 11.11 on actuals; Voice 7 planned productive FTE / 0.5 = 14.
    assert up[ROW][W1.isoformat()] == pytest.approx(-25.11, abs=0.01)
    assert used[W1.isoformat()] == ["volume"]


def test_a_plan_without_volume_uses_the_actual_shrinkage():
    demand = [{"date": w.isoformat(), "_grain": "week", "productive_fte": 7, "total_fte": 10, "_given": "both"} for w in (W1, W2, W3)]
    up, used = _run(None, [], [_shr(W1, 20)], ptype="FTE Demand Based", demand_rows=demand)
    assert [up[ROW][w.isoformat()] for w in (W1, W2, W3)] == [-8.75, -10, None]
    assert up["FTE Required (#)"][W1.isoformat()] == 10 and used == {W2.isoformat(): ["shrinkage"]}


def test_a_plan_with_no_completed_week_has_no_actual_figure(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: W1)
    up, used = _run([_wk(w, 2240) for w in (W1, W2, W3)], [_wk(W1, 9999)], [_shr(W1, 20)])
    assert all(v is None for k, v in up[ROW].items() if k != "metric") and used == {}


# --------------------------------------------------------------- the dataset and the lists (API)

def test_the_dataset_series(client):  # noqa: F811
    boss, sba = as_("spec6-admin", ["capacity.admin"], tid="org-b"), "Series6"
    this = monday(dt.date.today())
    last, nxt = this - dt.timedelta(weeks=1), this + dt.timedelta(weeks=1)
    r = client.post("/api/planning/plan", headers=boss, json={
        "business_area": "Spec6", "sub_business_area": sba, "channel": "Back Office", "site": "Leeds", "location": "UK",
        "plan_name": "series", "plan_type": "Volume Based", "start_week": last.isoformat(), "end_week": nxt.isoformat()})
    assert r.status_code == 200, r.text
    plan = r.json()["plan"] if "plan" in r.json() else r.json()
    key = f"Spec6|{sba}|Back Office|Leeds"
    for kind, rows in (("bo_forecast", [(last, 2240), (this, 2240), (nxt, 2240)]), ("bo_actual", [(last, 1120)])):
        body = {"kind": kind, "scope_key": key, "mode": "append", "rows": [{"week": w.isoformat(), "items": v, "sut_sec": 360} for w, v in rows]}
        r = client.post("/api/uploads/timeseries", headers=boss, json=body)
        assert r.status_code == 200, r.text
    f = {"start_date": last.isoformat(), "end_date": (nxt + dt.timedelta(days=6)).isoformat(), "ba": ["Spec6"]}

    def get(series):
        r = client.post("/api/forecast/dataset", headers=boss, json={**f, "series": series})
        assert r.status_code == 200, r.text
        return {row["date"]: row for row in r.json()["rows"]}
    forecast, actual, auto = get("forecast"), get("actual"), get("auto")
    assert len(forecast) == len(auto) == 21 and sorted(actual) == [(last + dt.timedelta(days=i)).isoformat() for i in range(7)]
    d0, d7 = last.isoformat(), this.isoformat()
    assert (forecast[d0]["volume"], actual[d0]["volume"], auto[d0]["volume"]) == (448, 224, 224)
    assert actual[d0]["total_req_fte"] == pytest.approx(forecast[d0]["total_req_fte"] / 2, abs=0.01)
    assert actual[d0]["planned_used"] == "shrinkage" and forecast[d0]["planned_used"] == ""
    assert auto[d7] == forecast[d7]
    assert client.post("/api/forecast/dataset", headers=boss, json={**f, "series": "x"}).status_code == 422
    assert plan


def test_a_planner_is_offered_their_own_empty_area(client):  # noqa: F811
    one = as_("spec6-new", ["capacity.planner@Brand New Area"], tid="org-b")
    assert client.get("/api/planning/business-areas", headers=one).json()["business_areas"] == ["Brand New Area"]
    assert "Brand New Area" in client.get("/api/forecast/headcount/options", headers=one).json()["business_areas"]
    viewer = as_("spec6-view", ["capacity.viewer@Brand New Area"], tid="org-b")
    assert client.get("/api/planning/business-areas", headers=viewer).json()["business_areas"] == []


def test_a_site_without_a_business_area_is_not_offered():
    from types import SimpleNamespace as NS

    from app.routers import data
    rows = [{"ba": "Retail", "site": "Leeds"}, {"ba": "", "site": "Nowhere"}]
    db, keep = NS(principal=NS(roles=frozenset())), data._hierarchy
    data._hierarchy = lambda _db: rows
    try:
        assert data.headcount_options("Retail", None, None, db)["sites"] == ["Leeds"]
        assert data.headcount_options(None, None, None, db)["sites"] == []
    finally:
        data._hierarchy = keep


def test_a_roll_up_adds_the_row_and_the_marks():
    from app.routers.planning import combine_plan_results
    fc = [_wk(w, 2240) for w in (W1, W2, W3)]

    def full(actual, shr):
        plan = {"plan_type": "Volume Based", "start_week": W1.isoformat(), "end_week": W3.isoformat(), "channel": "Back Office",
                "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
        return compute(PlanInputs(plan=plan, settings_for=lambda d: S, timeseries={"bo_forecast": fc, "bo_actual": actual},
                                  shrinkage_weekly=shr), "week")
    out = combine_plan_results([full([_wk(W1, 2560, 400)], [_shr(W1, 20)]), full([_wk(W1, 2240)], [])])
    row = next(r for r in out["upper"] if r["metric"] == ROW)
    assert row[W1.isoformat()] == pytest.approx(-21.11, abs=0.01) and row.get(W3.isoformat()) is None
    assert out["planned_used"] == {W1.isoformat(): ["shrinkage"], W2.isoformat(): ["shrinkage", "volume"]}
