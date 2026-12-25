"""Upload normalisers (app.domain): periods that clash, new-hire references and dates, the
back-office shrinkage base, attrition rates per business area and the attrition projection."""

from __future__ import annotations

import base64
import datetime as dt
import os

import pytest
from fastapi import HTTPException

from app import domain
from app.crypto import SecretsUnavailable, Vault
from tests.new_hire_push import push_classes, stored_classes
from tests.test_api_db import client  # noqa: F401  (module-scoped fixture)
from tests.test_flows import BOSS, WEEKS, agents, compute, demand, metric, periods, plan


# --------------------------------------------------------------- weeks and months that clash

def _refused(call, *words):
    with pytest.raises(HTTPException) as e:
        call()
    assert e.value.status_code == 422
    for w in words:
        assert w in e.value.detail
    return e.value.detail


def test_two_demand_rows_in_one_week_or_month_are_refused():
    _refused(lambda: domain.normalize_demand([{"week": "2027-02-01", "total_fte": 10}, {"week": "2027-02-03", "total_fte": 20}],
                                             "Voice", 0.3), "same week", "row 2 (2027-02-01)", "row 3 (2027-02-03)")
    _refused(lambda: domain.normalize_demand([{"month": "2027-02-01", "total_fte": 10}, {"month": "2027-02-15", "total_fte": 20}],
                                             "Voice", 0.3), "same month", "2027-02-15")
    days, grain = domain.normalize_demand([{"date": f"2027-02-0{d}", "total_fte": d} for d in (1, 2, 3)], "Voice", 0.3)
    assert grain == "day" and len(days) == 3


def test_demand_with_week_and_month_columns_is_weekly():
    rows, grain = domain.normalize_demand([{"week": w, "month": "2027-02-01", "total_fte": v}
                                           for w, v in (("2027-02-01", 10), ("2027-02-08", 20))], "Voice", 0.3)
    assert grain == "week"
    assert [(r["date"], r["total_fte"]) for r in rows] == [("2027-02-01", 10), ("2027-02-08", 20)]


def test_two_volume_rows_in_one_month_are_refused():
    rows = [{"month": "2027-02-01", "volume": 100}, {"month": "2027-02-15", "volume": 200}]
    _refused(lambda: domain.normalize_timeseries("voice_forecast", rows), "same month", "row 2 (2027-02-01)", "row 3 (2027-02-15)")
    # Rows that do not overwrite each other: another month, or another interval of the month.
    assert len(domain.normalize_timeseries("voice_forecast", [rows[0], {"month": "2027-03-01", "volume": 5}])) == 2
    assert len(domain.normalize_timeseries("voice_forecast", [{**rows[0], "interval": "09:00"}, {**rows[1], "interval": "09:30"}])) == 2


# --------------------------------------------------------------- new-hire classes

CLS = {"business_area": "Alpha", "training_start": "2030-02-04", "training_weeks": 4, "grads_needed": 5}


def test_classes_without_a_reference_are_neither_lost_nor_added_twice(client):  # noqa: F811
    def ingest(*rows):
        r = push_classes(client, BOSS, *rows, mode="append")
        assert r.status_code == 200, r.text
        return sorted((c["business_area"], c["class_reference"]) for c in stored_classes(client, "org-b")
                      if c["business_area"] in ("Alpha", "Beta"))
    first = ingest(CLS, CLS)                      # two equal classes in one file are two classes
    assert len(first) == len(set(first)) == 2
    assert ingest(CLS, CLS) == first              # the same file again changes nothing
    both = ingest({**CLS, "business_area": "Beta"})
    assert len(both) == 3 and set(first) < set(both)      # another class never replaces one
    assert len(ingest(CLS, CLS, CLS)) == 4        # one more of the same is one more class


def test_generated_references_avoid_typed_ones():
    today = f"NH-{dt.date.today():%Y%m%d}-001"
    a, b = domain.normalize_new_hire([CLS, {**CLS, "class_reference": today}])
    assert b["class_reference"] == today and a["class_reference"] not in ("", today)
    # A class typed under a saved generated reference keeps it to itself.
    a, b = domain.normalize_new_hire([CLS, {**CLS, "class_reference": today}], stored=[b])
    assert a["class_reference"] != today


def test_resent_class_matches_after_a_nesting_settings_change():
    saved = domain.normalize_new_hire([CLS], nesting_for=lambda r: 1)
    again = domain.normalize_new_hire([CLS], nesting_for=lambda r: 3, stored=saved)
    assert again[0]["class_reference"] == saved[0]["class_reference"]


@pytest.mark.parametrize("field", ["training_weeks", "nesting_weeks"])
def test_absurd_class_weeks_are_refused(field):
    _refused(lambda: domain.normalize_new_hire([{**CLS, field: 10_000_000}]), "too long", "row 2")
    _refused(lambda: domain.mark_classes([{**CLS, "class_reference": "X1", field: 1e12}], lambda: (lambda r: 1)), "too long", "X1")
    # A far-off date that was typed is the user's own and stays.
    (kept,) = domain.normalize_new_hire([{**CLS, "production_start": "9999-12-31"}])
    assert kept["production_start"] == "9999-12-31"


def test_a_plan_with_absurd_class_weeks_is_refused_and_a_stored_one_still_computes(client):  # noqa: F811
    pid = plan(client, "AbsurdBA", "S", "Voice", "Site")
    demand(client, "AbsurdBA", "S", "Voice", "Site", [{"week": w, "total_fte": 10} for w in WEEKS])
    agents(client, pid, 4)
    before = periods(metric(compute(client, pid)["upper"], "Projected Supply HC"))
    bad = {**CLS, "class_reference": "BIG", "training_start": WEEKS[0], "training_weeks": 10_000_000}
    body = {"plan_id": pid, "name": "nh_classes", "rows": [bad]}
    r = client.post("/api/planning/plan/table", headers=BOSS, json=body)
    assert r.status_code == 422 and "too long" in r.json()["detail"]
    with pytest.MonkeyPatch.context() as mp:      # a row saved before the check existed
        mp.setattr(domain, "check_class_dates", lambda *a, **k: None)
        assert client.post("/api/planning/plan/table", headers=BOSS, json=body).status_code == 200
    # Still training on every week of the plan, so it adds no supply.
    assert periods(metric(compute(client, pid)["upper"], "Projected Supply HC")) == before


# --------------------------------------------------------------- back-office shrinkage

def _bo(ttw, ino, base=100):
    return {"week": "2027-02-01", "program": "Retail", "sub_business_area": "Cards", "channel": "Back Office",
            "ooo_hours": 10, "ino_hours": ino, "base_hours": base, "ttw_hours": ttw}


def test_back_office_in_office_shrinkage_is_over_time_to_work_hours():
    (r,) = domain.normalize_shrink_weekly([_bo(90, 9)])
    assert (r["ooo_pct"], r["ino_pct"], r["overall_pct"]) == (10, 10, pytest.approx(19))
    # Saving the shown row again changes nothing; other channels and rows without the hours use the base.
    assert domain.normalize_shrink_weekly([r]) == [r]
    assert domain.normalize_shrink_weekly([{**_bo(90, 9), "channel": "Voice"}])[0]["ino_pct"] == 9
    assert domain.normalize_shrink_weekly([_bo(None, 9)])[0]["ino_pct"] == 9


def test_appended_back_office_shrinkage_uses_the_same_base():
    (r,) = domain.merge_shrink_weekly([_bo(90, 9)], [_bo(50, 10)])
    assert r["ino_pct"] == pytest.approx(19 / 140 * 100, abs=0.01)


# --------------------------------------------------------------- attrition

def _roster(ba, n):
    return [{"BRID": f"{ba}{i}", "Business Area": ba, "2027-02-01": "09:00-17:00"} for i in range(n)]


def _leaver(ba):
    return {"BRID": "x", "Business Area": ba, "Termination Date": "2027-02-03"}


def test_attrition_uses_the_headcount_of_the_leavers_own_business_area():
    roster = _roster("Retail", 10) + _roster("Cards", 90)
    out = {r["program"]: r for r in domain.attrition_from_raw([_leaver("Retail"), _leaver("cards ")], roster, None)}
    assert (out["Retail"]["avg_active_fte"], out["Retail"]["attrition_pct"]) == (10, 520)
    assert {k.strip(): v["avg_active_fte"] for k, v in out.items()} == {"Retail": 10, "cards": 90}
    # The same file sent for the area gives the same rate.
    (scoped,) = domain.attrition_from_raw([_leaver("Retail")], roster, {"business_area": "Retail"})
    assert scoped["attrition_pct"] == 520
    # People on rows naming no area count in every area; "All" leavers against everyone.
    roster += _roster("", 5)
    (r,) = domain.attrition_from_raw([_leaver("Retail")], roster, None)
    assert r["avg_active_fte"] == 15
    (r,) = domain.attrition_from_raw([_leaver("All")], roster, None)
    assert r["avg_active_fte"] == 105


def _weeks(*values):
    w0 = dt.date(2026, 1, 5)
    return [{"week": (w0 + dt.timedelta(weeks=i)).isoformat(), "attrition_pct": v} for i, v in enumerate(values)]


def test_attrition_projection_has_the_shape_the_page_reads():
    p = domain.project_attrition(_weeks(*[52.0] * 10), 12)
    assert p["status"] == "ok" and p["method"]
    assert p["history"][0] == {"week": "2026-01-05", "value": 52.0}
    assert len(p["forecast"]) == 12 and p["forecast"][0] == {"week": "2026-03-16", "value": 52.0, "low": 52.0, "high": 52.0}
    assert p["summary"] == {"recent_avg_annualized_pct": 52.0, "projected_avg_annualized_pct": 52.0,
                            "recent_avg_weekly_pct": 1.0, "projected_avg_weekly_pct": 1.0, "direction": "stable"}
    assert domain.project_attrition(_weeks(10, 20, 30, 40, 50, 60, 70, 80, 90, 100))["summary"]["direction"] == "rising"
    assert domain.project_attrition(_weeks(300, 300, 300, 200, 100, 50, 20, 10, 5, 5))["summary"]["direction"] == "falling"
    # "Recent" is the last 8 weeks.
    assert domain.project_attrition(_weeks(900, 900, *[52.0] * 8))["summary"]["recent_avg_annualized_pct"] == 52.0


def test_attrition_projection_averages_a_weeks_rows_first():
    one = _weeks(10)
    two = [{**one[0], "program": "A"}, {**one[0], "program": "B", "attrition_pct": 50}]
    p = domain.project_attrition(two)
    assert p == {"status": "insufficient", "history": [{"week": "2026-01-05", "value": 30.0}], "forecast": []}
    assert domain.project_attrition([]) == {"status": "insufficient", "history": [], "forecast": []}


def test_attrition_projection_endpoint(client):  # noqa: F811
    r = client.post("/api/forecast/attrition", headers=BOSS, json={
        "scope": {"business_area": "ProjBA"}, "rows": [{**r, "program": "ProjBA"} for r in _weeks(52, 52, 52)]})
    assert r.status_code == 200, r.text
    r = client.get("/api/forecast/attrition/forecast", headers=BOSS, params={"ba": "ProjBA", "horizon": 12}).json()
    assert r["status"] == "ok" and r["summary"]["recent_avg_weekly_pct"] == 1.0


# --------------------------------------------------------------- headcount hierarchy, stored secrets

def test_hierarchy_never_reads_level_3_as_the_business_area():
    assert domain.hierarchy_from_headcount([{"Level 3": "Retail", "Level 4": "Cards"}]) == []
    (r,) = domain.hierarchy_from_headcount([{"Journey": "Retail", "Level 3": "Cards", "Level 4": "X"}])
    assert (r["ba"], r["sba"]) == ("Retail", "Cards")


def test_a_bad_old_key_is_named():
    good = base64.b64encode(os.urandom(32)).decode()
    for bad in ("abc", "!!!!"):
        with pytest.raises(SecretsUnavailable, match="CAPACITY_SECRETS_KEY_OLD "):
            Vault(good, bad)
        with pytest.raises(SecretsUnavailable, match="CAPACITY_SECRETS_KEY "):
            Vault(bad, good)


def test_a_damaged_stored_secret_is_unavailable():
    v = Vault(base64.b64encode(os.urandom(32)).decode())
    token = v.encrypt("s", "p", "t")
    with pytest.raises(SecretsUnavailable, match="could not be decrypted"):
        v.decrypt(token.rstrip("=")[:-1], "p", "t")


def test_a_leaver_with_no_fte_left_counts_as_nothing():
    """Spec 0007: 0 is 0 FTE; a blank, a missing column or text still counts as one person."""
    rows = [{**_leaver("Retail"), "FTE": v} for v in (1, 0, "", "n/a", "0")]
    (r,) = domain.attrition_from_raw(rows, [], None)
    assert r["leavers_fte"] == 3
    (r,) = domain.attrition_from_raw([_leaver("Retail")], [], None)
    assert r["leavers_fte"] == 1
