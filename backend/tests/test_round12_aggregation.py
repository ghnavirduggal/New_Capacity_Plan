"""Round-12 aggregation fixes: rows that add up over a month are summed in roll-ups (RB12-5),
and a plan or a group of plans is weighted over its own days (RB12-11, decision 5)."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute
from app.routers import hub
from app.routers.planning import FLOW_METRICS, _combine_kind, combine_plan_results, group_levels, portfolio  # noqa: F401

iso = dt.date.isoformat
BASE = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, "hours_per_fte": 8}


def _plan(ptype="Volume Based", channel="Voice", start=dt.date(2030, 1, 7), weeks=4, **kw):
    p = {"plan_type": ptype, "start_week": iso(start), "end_week": iso(start + dt.timedelta(weeks=weeks - 1)),
         "channel": channel, "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    p.update(kw)
    return p


def _inputs(p, **kw):
    return PlanInputs(plan=p, settings_for=lambda d: dict(BASE), **kw)


def _row(res, table, metric):
    rows = res["upper"] if table == "upper" else res["tables"][table]
    r = next(x for x in rows if x["metric"] == metric)
    return {k: v for k, v in r.items() if k != "metric"}


def test_rollup_sums_billable_hours_across_partial_months(monkeypatch):
    """RB12-5: hours of two plans covering parts of a month were averaged as a level
    (1,571.2 instead of 1,840)."""
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))
    a, b = dt.date(2030, 1, 7), dt.date(2030, 1, 28)
    pa = _plan("Billable Hours Based", "Back Office", a, 8)
    pb = _plan("Billable Hours Based", "Back Office", b, 4)
    ra = compute(_inputs(pa, overrides={"fw": {"Billable Hours": {iso(a + dt.timedelta(weeks=i)): 400 for i in range(8)}}}), grain="month")
    rb = compute(_inputs(pb, overrides={"fw": {"Billable Hours": {iso(b + dt.timedelta(weeks=i)): 400 for i in range(4)}}}), grain="month")
    comb = combine_plan_results([ra, rb])
    for period in ("2030-01-01", "2030-02-01"):
        want = _row(ra, "fw", "Billable Hours").get(period, 0) + _row(rb, "fw", "Billable Hours").get(period, 0)
        assert _row(comb, "fw", "Billable Hours")[period] == pytest.approx(want)


def test_flow_rows_match_engine(monkeypatch):
    """Guard (RB12-5): every row the engine sums over a month (month ≈ 4.3 × week) is in
    FLOW_METRICS, for each plan type, so a new summed row cannot be averaged in roll-ups. (The
    other direction is not checked: one class event in a month looks like a level here.)"""
    start, end = dt.date(2030, 3, 25), dt.date(2030, 5, 6)
    nweeks = (end - start).days // 7 + 1
    weeks = [start + dt.timedelta(weeks=i) for i in range(nweeks)]
    wd = [start + dt.timedelta(days=i) for i in range(nweeks * 7) if (start + dt.timedelta(days=i)).weekday() < 5]
    roster = [{"name": f"A{i}", "role": "Agent"} for i in range(30)]
    classes = [{"class_reference": "C", "training_start": "2030-03-25", "training_weeks": 1, "nesting_weeks": 1, "grads_needed": 5},
               {"class_reference": "D", "training_start": "2030-04-08", "training_weeks": 1, "nesting_weeks": 1, "grads_needed": 5}]
    defl = [{"name": "bot", "business_area": "Retail", "channel": ch, "start_date": "2030-01-01", "target_pct": 20,
             "ramp_weeks": 0, "ramp_shape": "linear", "shift_channel": "Chat" if ch == "Voice" else "",
             "shift_pct": 30 if ch == "Voice" else 0} for ch in ("Voice", "Back Office", "Outbound", "Chat")]

    def ts(items=False):
        k, a = ("items", "sut_sec") if items else ("volume", "aht_sec")
        return [{"date": iso(d), k: 1000, a: 300, "_grain": "day"} for d in wd]

    def P(**kw):
        return _plan(start=start, weeks=nweeks, **kw)

    cases = {
        "Voice": (P(channel="Voice"), dict(timeseries={"voice_forecast": ts(), "voice_actual": ts(), "chat_forecast": ts()},
                                           deflection=defl, shift_rows={"Voice": ts()})),
        "Chat": (P(channel="Chat"), dict(timeseries={"chat_forecast": ts(), "chat_actual": ts()}, deflection=defl, shift_rows={"Voice": ts()})),
        "BackOffice": (P(channel="Back Office"), dict(timeseries={"bo_forecast": ts(True), "bo_actual": ts(True)}, deflection=defl)),
        "Outbound": (P(channel="Outbound"), dict(timeseries={"ob_forecast": ts(), "ob_actual": ts()}, deflection=defl)),
        "BillableHours": (P(ptype="Billable Hours Based", channel="Back Office"),
                          dict(overrides={"fw": {"Billable Hours": {iso(w): 400 for w in weeks}, "Training": {iso(w): 10 for w in weeks}}}, deflection=defl)),
        "FTEBased": (P(ptype="FTE Based", channel="Back Office"),
                     dict(overrides={"fw": {"Billable FTE Required": {iso(w): 10 for w in weeks}}}, deflection=defl)),
        "FTETxn": (P(ptype="FTE Based Billable Transaction", channel="Back Office"),
                   dict(overrides={"fw": {"Billable Txns": {iso(w): 5000 for w in weeks}}}, deflection=defl)),
        "FTEDemand": (P(ptype="FTE Demand Based", channel="Back Office"), dict(demand_rows=[{"week": iso(w), "productive_fte": 10} for w in weeks])),
    }
    ot = {iso(w): 40 for w in weeks}
    wrong: dict[tuple, set] = {}
    for today in (dt.date(2030, 1, 1), dt.date(2030, 6, 1)):
        monkeypatch.setattr(engine, "TODAY", lambda t=today: t)
        for name, (p, kw) in cases.items():
            kw = dict(kw)
            ov = kw.pop("overrides", {})
            ov = {**ov, "fw": {**ov.get("fw", {}), "Overtime Hours (#)": ot}}
            args = dict(roster=roster, classes=classes, overrides=ov, **kw)
            rw, rm = compute(_inputs(p, **args), grain="week"), compute(_inputs(p, **args), grain="month")
            tabs = [("upper", rw["upper"], rm["upper"])] + [(t, rw["tables"][t], rm["tables"].get(t, [])) for t in rw["tables"]]
            for t, wrows, mrows in tabs:
                mm = {r["metric"]: r for r in mrows}
                for r in wrows:
                    m = r["metric"]
                    if _combine_kind(t, m) != "sum" or m not in mm:
                        continue
                    wv, mv = r.get("2030-04-08"), mm[m].get("2030-04-01")
                    if not isinstance(wv, (int, float)) or not isinstance(mv, (int, float)) or abs(wv) < 1e-6:
                        continue
                    flow = mv / wv > 2.0
                    # "Training" is hours only on Billable Hours plans (combine_plan_results handles it).
                    if flow and m not in FLOW_METRICS and m != "Training":
                        wrong.setdefault((t, m), set()).add(name)
    assert not wrong, {f"{t}:{m}": sorted(v) for (t, m), v in wrong.items()}


def _rows(pid, sba, date, covered, req, sup=0.0):
    return {"plan_id": pid, "plan_name": f"P{pid}", "ba": "Retail", "sba": sba, "ch": "Voice", "site": "", "location": "UK",
            "plan_type": "Volume Based", "date": date, "required_fte": req, "supply_fte": sup, "productive_fte": None,
            "volume": 0.0, "aht": None, "covered": covered}


def _weighted(rows):
    from app.routers.planning import _weight_levels
    _weight_levels(rows)
    return rows


def test_group_levels_own_plan_and_own_group():
    """Decision 5 (RB12-11): a plan's level is its own; a group is weighted over its own days."""
    rows = _weighted([
        _rows(1, "A", "2030-03-01", ["2030-03-01", "2030-03-24"], 10.0),     # 24 days
        _rows(2, "B", "2030-03-01", ["2030-03-01", "2030-03-17"], 20.0),     # 17 days
    ])
    assert rows[1]["required_fte"] == pytest.approx(20 * 17 / 24)          # totals keep the all-plans union
    own = {r["plan_id"]: r["required_fte"] for r in group_levels(rows, lambda r: r["plan_id"])}
    assert own == {1: pytest.approx(10.0), 2: pytest.approx(20.0)}
    by_sba = {r["sba"]: r["required_fte"] for r in group_levels(rows, lambda r: r["sba"])}
    assert by_sba == {"A": pytest.approx(10.0), "B": pytest.approx(20.0)}
    assert rows[1]["required_fte"] == pytest.approx(20 * 17 / 24)          # the input rows are not changed


def test_capacity_tab_plan_average_is_own_level(monkeypatch):
    """RB12-11: P2 (20 FTE every week, 21 Jan - 17 Mar) showed 13.75 because P1 covered more
    days of January and March."""
    months = {"2030-01-01": (["2030-01-01", "2030-01-31"], ["2030-01-21", "2030-01-31"]),
              "2030-02-01": (["2030-02-01", "2030-02-28"], ["2030-02-01", "2030-02-28"]),
              "2030-03-01": (["2030-03-01", "2030-03-24"], ["2030-03-01", "2030-03-17"])}
    rows = []
    for m, (c1, c2) in months.items():
        rows += [_rows(1, "A", m, c1, 10.0, 10.0), _rows(2, "B", m, c2, 20.0, 20.0)]
    rows = _weighted(rows)
    monkeypatch.setattr(hub, "_rows", lambda db, f, g: [dict(r) for r in rows])
    monkeypatch.setattr(hub, "ops_summary", lambda db, f, rows: {})
    out = hub.capacity_tab(None, {"grain": "M"})
    p2 = next(p for p in out["plans"] if p["plan_id"] == 2)
    assert p2["avg_required"] == pytest.approx(20.0) and p2["avg_supply"] == pytest.approx(20.0)
    b = {x["name"]: x["required"] for x in out["breakdowns"]["sba"]}
    assert b["B"] == pytest.approx(20.0) and b["A"] == pytest.approx(10.0)


def test_capacity_breakdown_group_averages_its_own_periods(monkeypatch):
    """Review on #139: a group covering fewer periods than the filter was divided by every
    period and read lower than when opened."""
    rows = _weighted([_rows(1, "A", m, [m, m[:8] + "28"], 10.0, 10.0) for m in ("2030-01-01", "2030-02-01", "2030-03-01")]
                     + [_rows(2, "B", "2030-03-01", ["2030-03-01", "2030-03-28"], 20.0, 20.0)])
    monkeypatch.setattr(hub, "_rows", lambda db, f, g: [dict(r) for r in rows])
    monkeypatch.setattr(hub, "ops_summary", lambda db, f, rows: {})
    b = {x["name"]: x["required"] for x in hub.capacity_tab(None, {"grain": "M"})["breakdowns"]["sba"]}
    assert b == {"A": pytest.approx(10.0), "B": pytest.approx(20.0)}
