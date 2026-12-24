"""Operational Dashboard hub tabs: numbers combine plans with the documented rules."""

from __future__ import annotations

import datetime as dt

import pytest

from tests.test_api_db import client  # noqa: F401  (module-scoped fixture)
from tests.test_flows import BOSS, WEEKS, W0, LAST_DAY, agents, demand, plan

F = {"start_date": WEEKS[0], "end_date": LAST_DAY, "ba": "HubBA", "grain": "W"}


def hub(c, tab, **extra):
    r = c.post("/api/ops/hub", headers=BOSS, json={"tab": tab, "filters": {**F, **extra}})
    assert r.status_code == 200, r.text
    return r.json()["data"]


@pytest.fixture(scope="module")
def hub_plans(client):  # noqa: F811
    a = plan(client, "HubBA", "Cards", "Back Office", "Leeds")
    b = plan(client, "HubBA", "Loans", "Voice", "Glasgow")
    demand(client, "HubBA", "Cards", "Back Office", "Leeds", [{"week": w, "total_fte": 30} for w in WEEKS])
    demand(client, "HubBA", "Loans", "Voice", "Glasgow", [{"week": w, "total_fte": 20} for w in WEEKS])
    agents(client, a, 35)
    agents(client, b, 10)
    for sba, ch, hc in (("Cards", "Back Office", 32), ("Loans", "Voice", 12)):
        r = client.post("/api/forecast/budget", headers=BOSS, json={"scope": {"business_area": "HubBA", "sub_business_area": sba,
                        "channel": ch, "site": "Leeds" if sba == "Cards" else "Glasgow"},
                        "rows": [{"week": w, "budget_headcount": hc} for w in WEEKS]})
        assert r.status_code == 200, r.text
    return a, b


def test_capacity_tab(client, hub_plans):  # noqa: F811
    d = hub(client, "capacity")
    assert d["kpis"]["required_fte"] == pytest.approx(50, abs=0.01)
    plans = {p["sub_business_area"]: p for p in d["plans"]}
    assert plans["Loans"]["avg_over_under"] == pytest.approx(-10, abs=0.01) and plans["Loans"]["peak_hiring_need"] == pytest.approx(10, abs=0.01)
    assert plans["Cards"]["avg_over_under"] == pytest.approx(5, abs=0.01)
    sba = {x["name"]: x for x in d["breakdowns"]["sba"]}
    assert sba["Cards"]["required"] == pytest.approx(30, abs=0.01) and sba["Loans"]["supply"] == pytest.approx(10, abs=0.01)
    # Cross-filter: clicking "Loans" narrows every number to that sub business area.
    only = hub(client, "capacity", sba="Loans")
    assert only["kpis"]["required_fte"] == pytest.approx(20, abs=0.01) and len(only["plans"]) == 1
    assert hub(client, "capacity", plan_type="Volume Based")["plans"] == []


def test_budget_tab_sums_budgets(client, hub_plans):  # noqa: F811
    d = hub(client, "budget")
    bud = {k: v for k, v in next(r for r in d["tables"]["bva"] if r["metric"] == "Budgeted FTE (#)").items() if k != "metric"}
    assert bud[WEEKS[0]] == pytest.approx(44, abs=0.01)          # 32 + 12
    rows = {r["name"]: r for r in d["breakdown"]}
    assert rows["HubBA"]["budgeted_fte"] == pytest.approx(44, abs=0.01)


def test_attrition_shrinkage_tab_weights_percentages(client, hub_plans):  # noqa: F811
    d = hub(client, "attrition_shrinkage", by="sba")
    planned = {k: v for k, v in next(r for r in d["tables"]["shr"] if r["metric"] == "Planned Shrinkage %").items() if k != "metric"}
    # Both plans default to 30% planned shrinkage: a weighted average stays 30, a sum would be 60.
    assert planned[WEEKS[0]] == pytest.approx(30, abs=0.01)
    assert {r["name"] for r in d["breakdown"]} == {"Cards", "Loans"}


def test_freshness_alerts(client, hub_plans):  # noqa: F811
    plan(client, "HubBA", "Mortgages", "Back Office", "Leeds")   # no demand uploaded
    d = hub(client, "freshness")
    kinds = [(a["kind"], a["level"]) for a in d["alerts"]]
    assert ("stale_demand", "red") in kinds                     # plan without demand
    # Demand for the two plans runs ~8 weeks ahead: no "runs out" warning (that fires inside 4 weeks).
    assert not any(k == "stale_demand" and lvl == "amber" for k, lvl in kinds)
    cover = {p["plan_name"]: p["demand_to"] for p in d["plans"]}
    assert cover["HubBA-Cards-Back Office-Leeds-FTE"] == WEEKS[-1]
    texts = " ".join(a["text"] for a in d["alerts"] if a["kind"] == "shortfall")
    assert "short by 10.0 FTE" in texts                          # Voice plan: 20 required, 10 agents (> 5 threshold)
    assert {p["status"] for p in d["plans"]} >= {"missing"}


def test_unknown_tab(client):  # noqa: F811
    assert client.post("/api/ops/hub", headers=BOSS, json={"tab": "nope"}).status_code == 422


def test_filter_choices_fit_every_other_filter(client, hub_plans):  # noqa: F811
    # The Site list was narrowed by the business area only: with sub business area Loans
    # (Glasgow) chosen it still offered Leeds, and choosing it showed 0 everywhere.
    def opts(**q):
        r = client.get("/api/forecast/ops/options", headers=BOSS, params={"ba": "HubBA", **q})
        assert r.status_code == 200, r.text
        return r.json()
    assert {"Glasgow", "Leeds"} <= set(opts()["sites"])
    assert opts(sba="Loans")["sites"] == ["Glasgow"]
    assert "Glasgow" not in opts(ch="Back Office")["sites"]
    assert "Cards" in opts(site="Leeds")["sub_business_areas"] and "Loans" not in opts(site="Leeds")["sub_business_areas"]
    # A filter's own choice does not narrow its own list (the other sites stay pickable).
    assert {"Glasgow", "Leeds"} <= set(opts(site="Leeds")["sites"])
    # Every offered site gives figures.
    for s in opts(sba="Loans")["sites"]:
        d = hub(client, "capacity", sba="Loans", site=s)
        assert d["plans"] and d["kpis"]["required_fte"] == pytest.approx(20, abs=0.01)
    assert hub(client, "capacity", sba="Cards", site="Leeds")["kpis"]["required_fte"] == pytest.approx(30, abs=0.01)


def test_ops_top_shortfalls_not_netted(client, hub_plans):  # noqa: F811
    """RB9-5: Loans is 10 FTE short and Cards 5 FTE over every week; the worst shortfall is
    Loans' 10, not the net 5 (Cards' surplus cannot staff a Voice team)."""
    ins = hub(client, "capacity")["insights"]
    assert ins["worst_gap"]["value"] == pytest.approx(10, abs=0.01)
    assert ins["top_shortfalls"] and all(t["gap_fte"] == pytest.approx(10, abs=0.01) for t in ins["top_shortfalls"])


@pytest.mark.parametrize("grain", ["D", "W", "M", "Q", "Y"])
@pytest.mark.parametrize("tab", ["budget", "attrition_shrinkage"])
def test_combined_tabs_work_at_every_grain(client, hub_plans, tab, grain):  # noqa: F811
    """Review on #109: the Cost tab's day/quarter/year grains must not leak into the Budget and
    Attrition & Shrinkage tabs (their engine grain is week, or month for M/Q/Y)."""
    d = hub(client, tab, grain=grain)
    assert d["breakdown"], (tab, grain)


def test_plan_type_choices_are_faceted(client, hub_plans):  # noqa: F811
    """RC10-5: Plan type offered every type, so one no matching plan had showed 0 FTE as data."""
    def types(**q):
        r = client.get("/api/forecast/ops/options", headers=BOSS, params=q)
        assert r.status_code == 200, r.text
        return r.json()["plan_types"]
    assert types(ba="HubBA") == ["FTE Demand Based"] and types(ba="No such area") == []
    plan(client, "TypesBA", "Cards", "Back Office", "Leeds")
    plan(client, "TypesBA", "Loans", "Voice", "Glasgow", ptype="Volume Based")
    assert types(ba="TypesBA") == types(ba="TypesBA", plan_type="Volume Based") == ["FTE Demand Based", "Volume Based"]
    for q in ({"sba": "Loans"}, {"ch": "Voice"}, {"site": "Glasgow"}):
        assert types(ba="TypesBA", **q) == ["Volume Based"], q


def test_demand_runs_out_on_the_last_day_it_covers(client):  # noqa: F811
    # The start of the last row is not the end of the demand: a month runs to its last day, a week to Sunday.
    today = dt.date.today()
    month = today.replace(day=1)
    monday = today - dt.timedelta(days=today.weekday())
    month_end = (month + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)
    # Two days: a file whose only date is a Monday is read as weekly.
    days = [{"date": (today - dt.timedelta(days=i)).isoformat()} for i in (1, 0)]
    for ba, rows, last in (("RunsOutM", [{"month": month.isoformat()}], month_end),
                           ("RunsOutW", [{"week": monday.isoformat()}], monday + dt.timedelta(days=6)),
                           ("RunsOutD", days, today)):
        plan(client, ba, "Cards", "Back Office", "Leeds")
        demand(client, ba, "Cards", "Back Office", "Leeds", [{**r, "total_fte": 5} for r in rows])
        if last >= today + dt.timedelta(weeks=4):
            continue                  # early in a month its last day is over 4 weeks away
        d = hub(client, "freshness", ba=ba)
        texts = [a["text"] for a in d["alerts"] if a["kind"] == "stale_demand"]
        assert len(texts) == 1 and texts[0].endswith(f"runs out on {last.isoformat()}"), (ba, texts)
        assert [p["status"] for p in d["plans"]] == ["stale"]


def test_filters_take_names_with_commas(client):  # noqa: F811
    """B15-V1: a name may contain a comma, so a filter string is one name; it was split, and
    "Cards, UK" matched no plan while "Leeds, North" also matched "Leeds"."""
    plan(client, "Comma, UK", "Loans, B", "Voice", "Leeds, North")
    plan(client, "Comma, UK", "Cards", "Voice, Chat", "Leeds")

    def sites(**q):
        return sorted(p["site"] for p in hub(client, "capacity", **{"ba": "Comma, UK", **q})["plans"])
    assert sites() == ["Leeds", "Leeds, North"]
    assert sites(site="Leeds, North") == sites(sba="Loans, B") == ["Leeds, North"]
    assert sites(site="Leeds") == ["Leeds"]
    # Several names are sent as a list; LOBs, whose names have no commas, also as "Voice, Chat".
    assert sites(site=["Leeds", "Leeds, North"]) == sites(ba=["Comma, UK"]) == ["Leeds", "Leeds, North"]
    assert sites(ch="Voice, Email") == sites(ch=["Voice"]) == ["Leeds", "Leeds, North"]
    assert sites(ch="Chat") == ["Leeds"]
    r = client.get("/api/forecast/ops/options", headers=BOSS, params={"ba": "Comma, UK"})
    assert r.json()["sites"] == ["Leeds", "Leeds, North"] and r.json()["channels"] == ["Chat", "Voice"]
