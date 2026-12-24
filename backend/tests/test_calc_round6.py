"""Regression tests for round-6 calculation findings:
RB6-7 classes/joiners in training before a future plan start erode from production only;
RB6-1 monthly rows use each day's shrinkage and occupancy;
RB6-2 Outbound (Erlang) service level ignores time on unconnected dials;
RB6-8 the budget alert compares projected supply with Budgeted FTE;
RB6-6 holidays saved under a differently cased scope apply (see test_holidays_scope_case)."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute
from tests.test_api_db import ALICE, MON, client, new_plan, upper  # noqa: F401

iso = dt.date.isoformat


@pytest.fixture
def today_2030(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def _plan(start, weeks, channel="Back Office", ptype="FTE Demand Based"):
    s = dt.date.fromisoformat(start)
    return {"plan_type": ptype, "start_week": start, "end_week": iso(s + dt.timedelta(weeks=weeks - 1)), "channel": channel,
            "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}


def _inp(p, settings=None, **kw):
    s = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, **(settings or {})}
    return PlanInputs(plan=p, settings_for=lambda d: s, **kw)


def _row(res, metric, table="upper"):
    rows = res["upper"] if table == "upper" else res["tables"][table]
    return next(r for r in rows if r["metric"] == metric)


def _roster_fte(x):
    n = int(x)
    r = [{"brid": f"A{i}", "role": "Agent", "ftpt_status": "FT", "hire_date": "2020-01-01"} for i in range(n)]
    if x - n > 1e-9:
        r.append({"brid": "P", "role": "Agent", "ftpt_hours": (x - n) * 40, "hire_date": "2020-01-01"})
    return r


# ------------------------------------------------------------------------- RB6-7

@pytest.mark.parametrize("start", ["2030-02-25", "2030-03-04", "2030-03-11", "2030-04-01"])
def test_class_supply_does_not_depend_on_the_plan_start(today_2030, start):
    # 100 graduates, production 4 Mar, 1 % a week: 4 Mondays after production -> 100 x 0.99^4.
    cls = {"class_reference": "C1", "grads_needed": 100, "emp_type": "full-time", "status": "confirmed",
           "training_start": "2030-01-07", "training_weeks": 8, "nesting_weeks": 0}
    res = compute(_inp(_plan(start, 6), {"planned_attrition_annual_pct": 52}, classes=[cls]))
    assert _row(res, "Projected Supply HC")["2030-04-01"] == pytest.approx(100 * 0.99 ** 4, abs=0.01)


@pytest.mark.parametrize("start", ["2030-02-25", "2030-04-01"])
def test_roster_joiner_supply_does_not_depend_on_the_plan_start(today_2030, start):
    ros = [{"brid": f"N{i}", "role": "Agent", "ftpt_status": "FT", "hire_date": "2030-01-07", "training_start": "2030-01-07",
            "training_end": "2030-03-03", "production_start": "2030-03-04"} for i in range(100)]
    res = compute(_inp(_plan(start, 6), {"planned_attrition_annual_pct": 52}, roster=ros))
    assert _row(res, "Projected Supply HC")["2030-04-01"] == pytest.approx(96.06, abs=0.01)


# ------------------------------------------------------------------------- RB6-1

def test_monthly_row_uses_each_weeks_shrinkage(today_2030):
    p = _plan("2030-01-28", 6, channel="Voice", ptype="Volume Based")
    s = {"daily_volume_sizing": "linear", "occupancy_cap_voice": 0.85}
    typed = {"shr": {"Planned Shrinkage %": {"2030-02-11": 50}}}
    monthly = compute(_inp(p, s, timeseries={"voice_forecast": [{"month": "2030-02-01", "volume": 40000, "aht_sec": 300}]},
                           overrides=typed))
    weekly = compute(_inp(p, s, timeseries={"voice_forecast": [{"week": w, "volume": 10000, "aht_sec": 300} for w in
                                                               ("2030-02-04", "2030-02-11", "2030-02-18", "2030-02-25")]},
                          overrides=typed))
    m, w = _row(monthly, "FTE Required @ Forecast Volume"), _row(weekly, "FTE Required @ Forecast Volume")
    assert m["2030-02-11"] == pytest.approx(w["2030-02-11"], abs=0.05) == pytest.approx(49.02, abs=0.05)
    assert m["2030-02-04"] == pytest.approx(35.01, abs=0.05)


def test_monthly_fte_demand_derives_total_with_each_weeks_shrinkage(today_2030):
    p = _plan("2030-01-28", 6)
    typed = {"shr": {"Planned Shrinkage %": {"2030-02-11": 50}}}
    res = compute(_inp(p, demand_rows=[{"month": "2030-02-01", "productive_fte": 35, "_given": "productive"}], overrides=typed))
    req = _row(res, "FTE Required (#)")
    assert req["2030-02-11"] == pytest.approx(70.0, abs=0.1)       # 35 / (1 - 0.5)
    assert req["2030-02-18"] == pytest.approx(50.0, abs=0.1)       # 35 / (1 - 0.3)


# ------------------------------------------------------------------------- RB6-2

def _ob(today_2030, attempt_sec, cr):
    p = _plan("2030-01-07", 1, channel="Outbound", ptype="Volume Based")
    s = {"ob_capacity_model": "erlang", "ob_connect_rate": cr, "ob_attempt_sec": attempt_sec, "ob_abandon_rate": 0.03,
         "ob_hours_per_day": 8, "interval_minutes": 30, "shrinkage_pct": 0.2, "ob_shrinkage_pct": 0.2, "util_ob": 0.85}
    from app.calc.util import channel_kind
    ts = {f"{channel_kind('Outbound')}_forecast": [{"date": iso(dt.date(2030, 1, 7) + dt.timedelta(days=i)), "attempts": 2000,
                                                    "aht_sec": 300, "_grain": "day"} for i in range(5)]}
    req = next(v for k, v in _row(compute(_inp(p, s, timeseries=ts)), "FTE Required @ Forecast Volume").items() if k != "metric")
    def sl(supply):
        r = compute(_inp(p, s, timeseries=ts, roster=_roster_fte(supply)))
        return next(v for k, v in _row(r, "Projected Service Level").items() if k != "metric")
    return req, sl


@pytest.mark.parametrize("attempt_sec, cr", [(0, 0.5), (30, 0.5), (40, 0.3)])
def test_ob_sl_at_requirement_meets_target(today_2030, attempt_sec, cr):
    req, sl = _ob(today_2030, attempt_sec, cr)
    assert 96.5 <= sl(req) <= 98.5          # target 97 % (3 % abandons)


def test_ob_sl_falls_when_short(today_2030):
    req, sl = _ob(today_2030, 40, 0.3)
    assert sl(req * 0.84) < 90               # was 97.13 % with 16 % too few agents


# ------------------------------------------------------------------------- RB6-8

def test_budget_alert_compares_supply_with_budgeted_fte(monkeypatch):
    from app.routers import alerts, planning

    mon = dt.date.today() - dt.timedelta(days=dt.date.today().weekday())
    p = {**_plan(iso(mon), 2, channel="Voice", ptype="Volume Based"), "id": 1, "plan_name": "Budget plan"}
    days = [mon + dt.timedelta(days=i) for i in range(14)]
    ts = {"voice_forecast": [{"date": iso(d), "volume": 2000, "aht_sec": 300, "_grain": "day"} for d in days if d.weekday() < 5]}
    budget = [{"week": iso(mon + dt.timedelta(weeks=i)), "budget_headcount": 100, "budget_aht_sec": 240} for i in range(2)]
    inputs = _inp(p, {"daily_volume_sizing": "linear", "shrinkage_pct": 0.2}, timeseries=ts, budget_rows=budget,
                  roster=_roster_fte(100))
    monkeypatch.setattr(alerts, "_filtered_plans", lambda db, f: [p])
    monkeypatch.setattr(alerts, "thresholds_for", lambda db, p_, c: dict(alerts.DEFAULTS))
    monkeypatch.setattr(alerts, "load_inputs", lambda db, p_: inputs)
    monkeypatch.setattr(planning, "dataflow_for", lambda db, p_, inp: {"sources": {"fte_demand": {}, "shrinkage": {}}})
    from app.routers import hiring
    monkeypatch.setattr(hiring, "cadence", lambda db, f: {"classes": []})
    monkeypatch.setattr(alerts, "data_quality_alerts", lambda db, f: [])
    got = [a for a in alerts.compute_alerts(SimpleNamespace(), {}) if a.get("kind") == "budget_variance"]
    assert got == []                          # supply 100 = Budgeted FTE 100 (was "75% above budget")


# ------------------------------------------------------------------------- RB6-6

def test_holidays_scope_case(client):
    w1 = dt.date.fromisoformat(MON) + dt.timedelta(weeks=1)
    made = new_plan(client, ALICE, name="Holiday case plan")
    assert made.status_code == 200, made.text
    pid = made.json()["id"]
    d = client.post("/api/demand", headers=ALICE, json={
        "scope": {"business_area": "Retail", "sub_business_area": "Cards", "channel": "Back Office", "site": "Glasgow"},
        "rows": [{"week": iso(dt.date.fromisoformat(MON) + dt.timedelta(weeks=i)), "productive_fte": 35} for i in range(8)],
        "default_shrinkage_pct": 30})
    assert d.status_code == 200, d.text

    def required():
        r = client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"})
        assert r.status_code == 200, r.text
        return upper(r.json(), "FTE Required (#)")[iso(w1)]

    base = required()
    h = client.post("/api/forecast/holidays", headers=ALICE, json={
        "scope": {"scope_type": "hier", "business_area": "retail", "sub_business_area": "cards", "channel": "back office"},
        "rows": [{"date": iso(w1 + dt.timedelta(days=2)), "name": "Test day"}]})
    assert h.status_code == 200, h.text
    assert required() == pytest.approx(base * 5 / 4, abs=0.1)     # a closed day: the week's work in 4 days


# ------------------------------------------------------- file-by-file review, December 2026

def _agents(n, **dates):
    return [{"brid": f"N{i}", "role": "Agent", "ftpt_status": "FT", **dates} for i in range(n)]


def _values(res, metric, table="upper"):
    return [v for k, v in _row(res, metric, table).items() if k != "metric"]


@pytest.mark.parametrize("bands", [None, [{"from_months": 0, "to_months": None, "rate_pct": 0, "basis": "weekly"}]])
def test_training_ends_at_the_production_start_without_a_training_end(today_2030, bands):
    """The agents stayed In Training for ever, in both supply loops (flat rate and tenure bands)."""
    ros = _agents(10, training_start="2029-11-08", production_start="2029-12-18")
    res = compute(_inp(_plan("2030-01-07", 2), {"tenure_attrition_bands": bands}, roster=ros))
    assert _values(res, "Projected Supply HC") == [10, 10]
    assert not any(_values(res, "In Training (#)", "train"))


def test_tenure_joiner_with_only_a_production_start_erodes_from_it(today_2030):
    bands = [{"from_months": 0, "to_months": None, "rate_pct": 10, "basis": "weekly"}]
    ros = _agents(100, hire_date="2030-01-07", production_start="2030-01-21")
    res = compute(_inp(_plan("2030-01-07", 4), {"tenure_attrition_bands": bands}, roster=ros))
    assert _values(res, "Projected Supply HC") == pytest.approx([0, 0, 100, 90])       # was 81, 72.9


def test_no_planned_leavers_before_anyone_is_in_production(today_2030):
    """A class reaching production in week 3 showed leavers that week, though nobody had left."""
    cls = {"class_reference": "C1", "grads_needed": 100, "emp_type": "full-time", "status": "confirmed",
           "training_start": "2030-01-07", "training_weeks": 2, "nesting_weeks": 0}
    p = _plan("2030-01-07", 4)
    res = compute(_inp(p, {"planned_attrition_annual_pct": 52}, classes=[cls]))
    assert _values(res, "Projected Supply HC") == pytest.approx([0, 0, 100, 99])
    assert _values(res, "Planned Attrition HC (#)", "attr") == pytest.approx([0, 0, 0, 1])
    # A typed figure that nobody can meet is 0 and says so (RC11-5); it read 5.26.
    res = compute(_inp(p, classes=[cls], overrides={"attr": {"Planned Attrition HC (#)": {"2030-01-21": 5}}}))
    assert _values(res, "Projected Supply HC")[2:] == [100, 100]
    assert not any(_values(res, "Planned Attrition HC (#)", "attr"))
    assert any("5 leavers typed, but only 0.0 people" in w for w in res["meta"]["warnings"])


def _by_date(cut, before, after):
    return lambda d: before if d < dt.date.fromisoformat(cut) else after


@pytest.mark.parametrize("cut", ["2030-01-07", "2030-01-21"])     # from the plan's first day; mid-month
def test_month_handling_capacity_is_the_sum_of_its_days(today_2030, cut):
    """The month used the 1st's shrinkage throughout: January read 62,016 when it changed to 50 %."""
    s = {"shrinkage_pct": 0.2, "daily_volume_sizing": "linear", "occupancy_cap_voice": 0.85}
    vol = [{"date": iso(dt.date(2030, 1, 7) + dt.timedelta(days=i)), "volume": 2000, "aht_sec": 300, "_grain": "day"}
           for i in range(28) if i % 7 < 5]
    inp = PlanInputs(plan=_plan("2030-01-07", 4, "Voice", "Volume Based"), timeseries={"voice_forecast": vol},
                     settings_for=_by_date(cut, s, {**s, "shrinkage_pct": 0.5}), roster=_agents(50))
    total = {g: sum(v or 0 for v in _values(compute(inp, g), "Projected Handling Capacity (#)")) for g in ("day", "week", "month")}
    # 50 agents x 40 h x 0.85 x 12 calls an hour = 20,400 a week before shrinkage.
    want = 20400 * (4 * 0.5 if cut == "2030-01-07" else 2 * 0.8 + 2 * 0.5)
    assert total == {g: pytest.approx(want, abs=1) for g in total}


def test_month_fte_demand_net_of_deflection_matches_the_total(today_2030):
    """Gross and Net used the 1st's shrinkage, the total each day's: Total 128.42, Net 100."""
    bot = {"id": "1", "name": "Bot", "channel": "Voice", "start_date": "2029-01-01", "target_pct": 20, "ramp_weeks": 0,
           "status": "active"}
    inp = PlanInputs(plan=_plan("2030-01-07", 4, "Voice"), deflection=[bot],
                     settings_for=_by_date("2030-01-21", {"shrinkage_pct": 0.2}, {"shrinkage_pct": 0.5}),
                     demand_rows=[{"month": "2030-01-01", "productive_fte": 100, "_given": "productive"}])
    res = compute(inp, "month")
    jan = {m: _row(res, m, "fw")["2030-01-01"] for m in ("Total FTE Demand (#)", "Gross FTE Demand (#)", "Net FTE Demand (#)")}
    assert jan["Total FTE Demand (#)"] == jan["Net FTE Demand (#)"] == pytest.approx(jan["Gross FTE Demand (#)"] * 0.8, abs=0.01)
    assert jan["Net FTE Demand (#)"] > 110
