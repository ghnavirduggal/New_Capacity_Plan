"""Alerts: thresholds per plan scope, budget variance, per-person snooze that
re-surfaces when the numbers change, and the top-bar summary."""

from __future__ import annotations

import datetime as dt

import pytest

from tests.test_api_db import as_, client  # noqa: F401  (module-scoped fixture)
from tests.test_flows import WEEKS, agents, demand, plan

BOSS = as_("flow-admin", ["capacity.admin"], tid="org-b")
OTHER = as_("alert-other", ["capacity.admin"], tid="org-b")
F = {"ba": "AlertBA"}


def alerts(c, headers=BOSS, **f):
    r = c.post("/api/alerts", headers=headers, json={"filters": {**F, **f}})
    assert r.status_code == 200, r.text
    return r.json()


def settings(c, sba, values):
    r = c.post("/api/forecast/settings", headers=BOSS, json={
        "scope": {"scope_type": "hier", "business_area": "AlertBA", "sub_business_area": sba, "channel": "Back Office"},
        "effective_date": "2000-01-03", "settings": values})
    assert r.status_code == 200, r.text


@pytest.fixture(scope="module")
def alert_plans(client):  # noqa: F811
    # Both plans are 8 FTE short (20 required, 12 agents).
    for sba in ("Strict", "Relaxed"):
        pid = plan(client, "AlertBA", sba, "Back Office", "Leeds")
        demand(client, "AlertBA", sba, "Back Office", "Leeds", [{"week": w, "total_fte": 20} for w in WEEKS])
        agents(client, pid, 12)
    settings(client, "Relaxed", {"alert_shortfall_fte": 10})   # team-specific: tolerate up to 10 FTE
    # Budget 10 FTE for the Strict plan: projected supply 12 is 20% above budget.
    r = client.post("/api/forecast/budget", headers=BOSS, json={"scope": {"business_area": "AlertBA", "sub_business_area": "Strict",
                    "channel": "Back Office", "site": "Leeds"}, "rows": [{"week": w, "budget_headcount": 10} for w in WEEKS]})
    assert r.status_code == 200, r.text


def test_thresholds_follow_each_plans_scope(client, alert_plans):  # noqa: F811
    short = [a for a in alerts(client)["alerts"] if a["kind"] == "shortfall"]
    assert [a["plan_name"].split("-")[1] for a in short] == ["Strict"]     # 8 > 5 (default); 8 <= 10 (Relaxed scope)
    assert short[0]["value"] == pytest.approx(8, abs=0.01) and short[0]["threshold"] == 5


def test_budget_variance_alert(client, alert_plans):  # noqa: F811
    bv = [a for a in alerts(client)["alerts"] if a["kind"] == "budget_variance"]
    assert len(bv) == 1 and bv[0]["value"] == pytest.approx(20, abs=0.01)
    assert "20% above budget" in bv[0]["text"]


def test_a_zero_threshold_is_used_not_the_default(client):  # noqa: F811
    pid = plan(client, "AlertBA", "Zero", "Back Office", "Leeds")
    demand(client, "AlertBA", "Zero", "Back Office", "Leeds", [{"week": w, "total_fte": 14} for w in WEEKS])
    agents(client, pid, 12)
    try:
        for limit, expected in ((3, []), (0, [2.0])):
            settings(client, "Zero", {"alert_shortfall_fte": limit})
            assert [a["value"] for a in alerts(client)["alerts"] if a["kind"] == "shortfall" and a["plan_id"] == pid] == expected
    finally:
        settings(client, "Zero", {"alert_shortfall_fte": 1000})


@pytest.mark.parametrize("days", ["0", "1e999", "91", '"x"', '""'])
def test_snooze_days_out_of_range_are_refused(client, days):  # noqa: F811
    r = client.post("/api/alerts/snooze", headers={**BOSS, "content-type": "application/json"}, content='{"id": "a:1", "days": %s}' % days)
    assert r.status_code == 422, r.text


def test_snooze_is_per_person_and_resurfaces_when_numbers_change(client, alert_plans):  # noqa: F811
    a = next(x for x in alerts(client)["alerts"] if x["kind"] == "shortfall")
    assert client.post("/api/alerts/snooze", headers=BOSS, json={"id": a["id"], "sig": a["sig"], "days": 7}).status_code == 200
    mine = alerts(client)
    assert a["id"] not in {x["id"] for x in mine["alerts"]} and a["id"] in {x["id"] for x in mine["snoozed"]}
    assert a["id"] in {x["id"] for x in alerts(client, OTHER)["alerts"]}      # someone else still sees it
    # The shortfall grows from 8 to 11 FTE: the snooze no longer applies.
    pid = a["plan_id"]
    agents(client, pid, 9)
    again = alerts(client)
    assert a["id"] in {x["id"] for x in again["alerts"]}
    assert client.post("/api/alerts/snooze", headers=BOSS, json={"id": a["id"], "sig": "x", "days": 365}).status_code == 422


def test_summary_counts(client, alert_plans):  # noqa: F811
    # With the Strict plan at 9 agents, supply 9 vs budget 10 is -10%, inside the threshold, so
    # only the 11 FTE shortfall remains for this person.
    agents(client, next(a["plan_id"] for a in alerts(client, OTHER)["alerts"] if a["kind"] == "shortfall"), 9)
    s = client.post("/api/alerts/summary", headers=OTHER).json()
    assert s["count"] == s["red"] + s["amber"] == 1 and s["top"][0]["kind"] == "shortfall"
    assert s["top"][0]["value"] == pytest.approx(11, abs=0.01)


def freshness(c, ba):
    r = c.post("/api/ops/hub", headers=BOSS, json={"tab": "freshness", "filters": {"ba": ba}})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def test_stale_status_uses_the_plans_own_threshold(client):  # noqa: F811
    # Shrinkage last uploaded for a week 10+ days back: inside the default days, but this team
    # allows 7. The alert said stale while the plan's row in the same tab said "ok".
    pid = plan(client, "StaleBA", "Cards", "Back Office", "Leeds")
    demand(client, "StaleBA", "Cards", "Back Office", "Leeds", [{"week": w, "total_fte": 20} for w in WEEKS])
    day = dt.date.today() - dt.timedelta(days=10)
    week = (day - dt.timedelta(days=day.weekday())).isoformat()
    up = client.post("/api/forecast/shrinkage", headers=BOSS, json={"rows": [{
        "week": week, "business_area": "StaleBA", "sub_business_area": "Cards", "channel": "Back Office", "site": "Leeds",
        "program": "StaleBA", "overall_pct": 30, "ooo_hours": 10, "ino_hours": 2, "base_hours": 100}]})
    assert up.status_code == 200, up.text
    for scope, days in (({"scope_type": "global"}, 30), ({"scope_type": "hier", "business_area": "StaleBA",
                                                          "sub_business_area": "Cards", "channel": "Back Office"}, 7)):
        r = client.post("/api/forecast/settings", headers=BOSS, json={
            "scope": scope, "effective_date": "2000-01-03", "settings": {"alert_stale_days": days}})
        assert r.status_code == 200, r.text
    d = freshness(client, "StaleBA")
    assert [a["plan_id"] for a in d["alerts"] if a["kind"] == "stale_shrinkage"] == [pid]
    assert [(p["shrinkage_to"], p["status"]) for p in d["plans"]] == [(week, "stale")]
    assert d["thresholds"]["alert_stale_days"] == 30          # the page shows the organisation's defaults


@pytest.mark.parametrize("as_sent", [lambda ba: ba, lambda ba: [ba]])
def test_data_quality_follows_the_business_area_filter(client, as_sent):  # noqa: F811
    # The page sends the filter as text; only the list form was applied.
    # A gap of four weeks in the uploaded demand is a data-quality warning.
    for ba in ("DqOneBA", "DqTwoBA"):
        demand(client, ba, "Cards", "Back Office", "Leeds", [{"week": w, "total_fte": 20} for w in (WEEKS[0], WEEKS[5])])

    def areas(rows):          # organisation-wide datasets show under every filter
        return {x["scope_key"].split("|")[0].lower() for x in rows} - {"global"}

    assert areas(freshness(client, as_sent("DqOneBA"))["data_quality"]) == {"dqoneba"}
    dq = [a for a in alerts(client, ba=as_sent("DqOneBA"))["alerts"] if a["kind"] == "data_quality"]
    assert areas(dq) == {"dqoneba"}
