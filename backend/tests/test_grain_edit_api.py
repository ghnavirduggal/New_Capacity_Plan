"""RC-5 end to end: grid saves at Week, Month and Day grain (cells only, validated
against the plan's periods), the old month/day snapshot overwrite refused, and the
personal what-if never stored."""

from __future__ import annotations

import pytest

from tests.test_review3_ux import ALICE, DAVE, env, make_plan, su  # noqa: F401  (env is a fixture)


def _overrides(env, pid, table):
    rows = su(env, "SELECT rows FROM app.plan_tables WHERE plan_id = %s AND name = %s", (pid, f"input_{table}"))
    return rows[0]["rows"] if rows else {}


def _row(c, pid, grain, table, metric, headers=ALICE):
    res = c.post("/api/planning/plan/detail/compute", headers=headers, json={"plan_id": pid, "grain": grain}).json()
    return next(r for r in res["data"]["tables"][table] if r["metric"] == metric)


def _cells(c, pid, table, grain, *cells):
    body = {"plan_id": pid, "name": table, "cells": [{"metric": m, "period": p, "value": v} for m, p, v in cells]}
    if grain:
        body["grain"] = grain
    return c.post("/api/planning/plan/table", headers=ALICE, json=body)


def test_month_snapshot_posted_as_weekly_rows_is_refused(env):
    """Red's repro: Save at Month posted the month grid under the weekly name and the
    month total became an override on the week of 2027-03-01 (a Monday)."""
    c = env.c
    pid = make_plan(c, name="rc5 refuse", start="2027-03-01", weeks=6)
    month_attr = _row(c, pid, "month", "attr", "Planned Attrition %")
    assert "2027-03-01" in month_attr and "2027-04-01" in month_attr
    before = _overrides(env, pid, "attr")
    pa = "Planned Attrition %"
    bodies = [
        {"name": "attr", "rows": [{**month_attr, "2027-03-01": 1.5}]},                       # month columns
        {"name": "attr", "grain": "month", "rows": [{"metric": pa, "2027-03-01": 1.5}]},
        {"name": "attr", "rows": [{"metric": pa, "2027-03-02": 1.5}]},                      # a day
        {"name": "attr", "rows": [{"metric": pa, "2027-05-03": 1.5}]},                      # outside the plan
        {"name": "attr", "grain": "month", "cells": [{"metric": pa, "period": "2027-03-08", "value": 1}]},
        {"name": "attr", "grain": "day", "cells": [{"metric": pa, "period": "2027-06-01", "value": 1}]},
        {"name": "attr", "grain": "month", "cells": [{"metric": "Actual Attrition %", "period": "2027-03-01", "value": 1}]},
        {"name": "attr", "grain": "month", "cells": [{"metric": pa, "period": "2027-03-01", "value": ""}]},
        {"name": "attr", "grain": "month", "cells": [{"metric": pa, "period": "2027-03-01", "value": "abc"}]},
        {"name": "attr", "grain": "year", "cells": [{"metric": pa, "period": "2027-03-01", "value": 1}]},
        {"name": "attr", "grain": "month", "cells": []},
        {"name": "train", "grain": "week", "cells": [{"metric": "In Training (#)", "period": "2027-03-01", "value": 1}]},
    ]
    for body in bodies:
        r = c.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, **body})
        assert r.status_code == 422, (body, r.text)
    assert _overrides(env, pid, "attr") == before
    # Day/month snapshots posted under their own names are ignored, never stored.
    r = c.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, "name": "attr_month", "rows": [{"metric": "x"}]})
    assert r.status_code == 200
    assert su(env, "SELECT rows FROM app.plan_tables WHERE plan_id = %s AND name = 'attr_month'", (pid,))[0]["rows"] != [{"metric": "x"}]


def test_week_rows_still_work_for_api_clients(env):
    c = env.c
    pid = make_plan(c, name="rc5 rows", start="2027-03-01", weeks=4)
    r = c.post("/api/planning/plan/table", headers=ALICE, json={
        "plan_id": pid, "name": "seat", "rows": [{"metric": "Seats Available (#)", "2027-03-08": 40, "2027-03-15": ""}]})
    assert r.status_code == 200, r.text
    assert _overrides(env, pid, "seat") == {"Seats Available (#)": {"2027-03-08": 40.0}}
    # Blanking clears the override.
    assert c.post("/api/planning/plan/table", headers=ALICE, json={
        "plan_id": pid, "name": "seat", "rows": [{"metric": "Seats Available (#)", "2027-03-08": ""}]}).status_code == 200
    assert _overrides(env, pid, "seat") == {}


def test_month_edit_round_trip_for_a_count_and_a_level(env):
    c = env.c
    pid = make_plan(c, name="rc5 month", start="2027-03-01", weeks=6)   # 1 Mar .. 5 Apr 2027 (+ 6 days)
    # Count: 46 leavers in March. Leavers are booked on Mondays (review RB5-1), so the week of
    # Monday 29 March belongs wholly to March: 46 over March's 5 weeks of 5 working days = 9.2
    # each, and the March column reads back 46 (it used to split by days and show less).
    r = _cells(c, pid, "attr", "month", ("Planned Attrition HC (#)", "2027-03-01", 46))
    assert r.status_code == 200, r.text
    ov = _overrides(env, pid, "attr")["Planned Attrition HC (#)"]
    assert ov == {"2027-03-01": 9.2, "2027-03-08": 9.2, "2027-03-15": 9.2, "2027-03-22": 9.2, "2027-03-29": 9.2}
    assert sum(ov.values()) == pytest.approx(46)                     # the weeks add back to the typed total
    # Level: 30 seats in April. 5 April week -> 30; the 29 March week has no seats yet, so
    # only its April days count: 30.
    r = _cells(c, pid, "seat", "month", ("Seats Available (#)", "2027-04-01", 30))
    assert r.status_code == 200, r.text
    assert _overrides(env, pid, "seat")["Seats Available (#)"] == {"2027-03-29": 30.0, "2027-04-05": 30.0}
    month = _row(c, pid, "month", "seat", "Seats Available (#)")
    assert month["2027-04-01"] == 30                                 # re-viewing April shows what was typed
    # 25 seats in March: weeks 1-22 March = 25; 29 March = (3 x 25 + 2 x 30) / 5 = 27.
    _cells(c, pid, "seat", "month", ("Seats Available (#)", "2027-03-01", 25))
    ov = _overrides(env, pid, "seat")["Seats Available (#)"]
    assert ov == {"2027-03-01": 25.0, "2027-03-08": 25.0, "2027-03-15": 25.0, "2027-03-22": 25.0,
                  "2027-03-29": 27.0, "2027-04-05": 30.0}
    hist = c.get(f"/api/planning/plan/history?plan_id={pid}", headers=ALICE).json()
    assert "at month level" in str(hist)


def test_day_edit_rolls_into_the_week(env):
    c = env.c
    pid = make_plan(c, name="rc5 day", start="2027-03-01", weeks=4)
    _cells(c, pid, "seat", None, ("Seats Available (#)", "2027-03-08", 20))
    assert _overrides(env, pid, "seat")["Seats Available (#)"] == {"2027-03-08": 20.0}
    # Level: Wednesday 10 March typed 25 (was 20): week = 20 + 5 / 5 working days = 21.
    r = _cells(c, pid, "seat", "day", ("Seats Available (#)", "2027-03-10", 25))
    assert r.status_code == 200, r.text
    assert _overrides(env, pid, "seat")["Seats Available (#)"]["2027-03-08"] == 21.0
    # A level typed on a Saturday is refused (rates are set for working days).
    assert _cells(c, pid, "seat", "day", ("Seats Available (#)", "2027-03-13", 25)).status_code == 422
    # Count: overtime. Week of 15 March set to 50 h (10 h a working day); Tuesday 16 typed
    # 30 -> the week total grows by 20 to 70.
    _cells(c, pid, "fw", None, ("Overtime Hours (#)", "2027-03-15", 50))
    assert _row(c, pid, "day", "fw", "Overtime Hours (#)")["2027-03-16"] == 10
    r = _cells(c, pid, "fw", "day", ("Overtime Hours (#)", "2027-03-16", 30))
    assert r.status_code == 200, r.text
    assert _overrides(env, pid, "fw")["Overtime Hours (#)"]["2027-03-15"] == 70.0
    assert _row(c, pid, "week", "fw", "Overtime Hours (#)")["2027-03-15"] == 70


def test_saving_cells_never_stores_the_personal_what_if(env):
    """Only the cells sent are stored; the caller's what-if (a personal view) never becomes
    a shared override, even though the grid on screen shows what-if numbers."""
    c = env.c
    pid = make_plan(c, name="rc5 whatif", start="2027-03-01", weeks=4)
    assert c.post("/api/planning/plan/whatif", headers=ALICE, json={
        "plan_id": pid, "action": "apply", "overrides": {"shrink_delta": 10, "attr_delta": 5}}).status_code == 200
    assert c.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"}).status_code == 200
    r = _cells(c, pid, "shr", "week", ("Planned Shrinkage %", "2027-03-08", 33))
    assert r.status_code == 200, r.text
    assert _overrides(env, pid, "shr") == {"Planned Shrinkage %": {"2027-03-08": 33.0}}
    assert _overrides(env, pid, "fw") == {} and _overrides(env, pid, "attr") == {}
    # A month edit uses the plan of record as "current", not the what-if view.
    r = _cells(c, pid, "shr", "month", ("Planned Shrinkage %", "2027-03-01", 20))
    assert r.status_code == 200, r.text
    assert set(_overrides(env, pid, "shr")["Planned Shrinkage %"].values()) == {20.0}


def test_rejected_grid_save_does_not_reopen_an_approved_plan(env):
    c = env.c
    pid = make_plan(c, name="rc5 approved", start="2027-03-01", weeks=6)
    assert c.post("/api/planning/plan/approval", headers=ALICE, json={"plan_id": pid, "action": "submit"}).status_code == 200
    r = c.post("/api/planning/plan/approval", headers=DAVE, json={"plan_id": pid, "action": "approve"})
    assert r.json()["status"] == "approved", r.text
    month = _row(c, pid, "month", "attr", "Planned Attrition %")
    assert c.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, "name": "attr", "rows": [month]}).status_code == 422
    assert c.get(f"/api/planning/plan/approval?plan_id={pid}", headers=ALICE).json()["status"] == "approved"
    # A real month edit is an edit: back to draft.
    assert _cells(c, pid, "seat", "month", ("Seats Available (#)", "2027-03-01", 12)).status_code == 200
    assert c.get(f"/api/planning/plan/approval?plan_id={pid}", headers=ALICE).json()["status"] == "draft"


@pytest.mark.parametrize("who", ["viewer"])
def test_viewers_cannot_save_cells(env, who):
    from tests.test_review3_ux import BOB
    pid = make_plan(env.c, name="rc5 viewer", start="2027-03-01", weeks=4)
    r = env.c.post("/api/planning/plan/table", headers=BOB, json={
        "plan_id": pid, "name": "seat", "grain": "month", "cells": [{"metric": "Seats Available (#)", "period": "2027-03-01", "value": 1}]})
    assert r.status_code == 403


def test_typed_negative_cells_are_refused(env):
    """RB5-5: a stray minus sign in any typed input (volumes, AHT, hours, HC, rates,
    overtime) is refused with a 422 naming the cell, at every grain and on the
    whole-grid rows payload; nothing is stored."""
    c = env.c
    pid = make_plan(c, name="rb5-5 negatives", start="2027-03-01", weeks=6)
    before = {t: _overrides(env, pid, t) for t in ("fw", "hc", "attr")}
    for table, grain, metric, period in [
        ("fw", "week", "Overtime Hours (#)", "2027-03-08"),
        ("fw", "month", "AHT/SUT", "2027-03-01"),
        ("fw", "day", "Tactical Forecast", "2027-03-02"),
        ("hc", "week", "Planned/Tactical HC (#)", "2027-03-01"),
        ("attr", "month", "Planned Attrition %", "2027-03-01"),
    ]:
        r = _cells(c, pid, table, grain, (metric, period, -5))
        assert r.status_code == 422, (metric, grain, r.text)
        assert metric in r.json()["detail"] and "0 or more" in r.json()["detail"]
    r = c.post("/api/planning/plan/table", headers=ALICE,
               json={"plan_id": pid, "name": "hc", "rows": [{"metric": "Budgeted HC (#)", "2027-03-01": -1}]})
    assert r.status_code == 422 and "Budgeted HC (#)" in r.json()["detail"]
    assert {t: _overrides(env, pid, t) for t in ("fw", "hc", "attr")} == before
    # Zero is still a valid value.
    assert _cells(c, pid, "fw", "week", ("Overtime Hours (#)", "2027-03-08", 0)).status_code == 200


def test_day_edit_weekend_rate_is_skipped_and_valid_cells_saved(env):
    """RC5-11: a Day-grain save with a valid Friday rate and a Saturday rate saves the
    Friday cell and reports the Saturday one as skipped (was: whole save 422); the day
    compute lists the non-working days and the rate rows the grid shows read-only."""
    c = env.c
    pid = make_plan(c, name="rc5-11 weekend", start="2027-03-01", weeks=4)
    _cells(c, pid, "seat", None, ("Seats Available (#)", "2027-03-08", 20))
    r = _cells(c, pid, "seat", "day", ("Seats Available (#)", "2027-03-12", 25), ("Seats Available (#)", "2027-03-13", 45))
    assert r.status_code == 200, r.text
    assert r.json()["skipped"] == [{"metric": "Seats Available (#)", "period": "2027-03-13", "reason": "not a working day"}]
    assert _overrides(env, pid, "seat")["Seats Available (#)"]["2027-03-08"] == 21.0   # 20 + 5 / 5 working days
    # Only weekend cells: still refused with the reason, nothing changes.
    r = _cells(c, pid, "seat", "day", ("Seats Available (#)", "2027-03-14", 45))
    assert r.status_code == 422 and "not a working day" in r.json()["detail"]
    meta = c.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "day"}).json()["data"]["meta"]
    assert {"2027-03-06", "2027-03-07"} <= set(meta["non_working_days"]) and "2027-03-05" not in meta["non_working_days"]
    assert "Seats Available (#)" in meta["rate_metrics"]["seat"] and "Overtime Hours (#)" not in meta["rate_metrics"]["fw"]


def test_month_level_edit_reports_the_neighbour_month(env):
    """Review RB6-5: a level typed for March is mixed into the week it shares with April, so
    April moves slightly; the save says so (and a count, which keeps April, does not)."""
    c = env.c
    pid = make_plan(c, name="rb6-5 neighbour", start="2027-03-01", weeks=6)
    r = _cells(c, pid, "seat", "month", ("Seats Available (#)", "2027-03-01", 120))
    assert r.status_code == 200, r.text
    assert {"metric": "Seats Available (#)", "month": "2027-04"} in r.json()["also_changed"]
    r = _cells(c, pid, "fw", "month", ("Overtime Hours (#)", "2027-03-01", 230))
    assert r.status_code == 200, r.text and r.json()["also_changed"] == []
    assert r.json()["also_changed"] == []


def test_day_level_typed_into_a_blank_week_reads_back_as_typed(env):
    # RB7-9: 100 seats typed on Monday of a week with no seats yet were stored as 20
    # (0 + 100 / 5 days); Month grain stores 100. A blank level is "not set", not 0.
    c = env.c
    pid = make_plan(c, name="rb79 day", start="2027-03-01", weeks=4)
    r = _cells(c, pid, "seat", "day", ("Seats Available (#)", "2027-03-08", 100))
    assert r.status_code == 200, r.text
    assert _overrides(env, pid, "seat")["Seats Available (#)"]["2027-03-08"] == 100.0
    assert _row(c, pid, "day", "seat", "Seats Available (#)")["2027-03-10"] == 100
    # Two days typed into another blank week: the week takes their average.
    _cells(c, pid, "seat", "day", ("Seats Available (#)", "2027-03-15", 80), ("Seats Available (#)", "2027-03-16", 100))
    assert _overrides(env, pid, "seat")["Seats Available (#)"]["2027-03-15"] == 90.0
    # A week that already has a value keeps the existing rule (moves by change / working days).
    _cells(c, pid, "seat", "day", ("Seats Available (#)", "2027-03-09", 105))
    assert _overrides(env, pid, "seat")["Seats Available (#)"]["2027-03-08"] == 101.0


def test_typed_values_follow_the_one_number_rule(env):
    """RC9-8: typed "12,5" was saved as 125, "1.250" as 1.25 and "12%" in a % row as 0.12."""
    c = env.c
    pid = make_plan(c, name="rc9-8 typed", start="2027-03-01", weeks=4)
    seats = "Seats Available (#)"
    assert _cells(c, pid, "seat", "week", (seats, "2027-03-08", "12,5")).status_code == 200
    assert _overrides(env, pid, "seat")[seats]["2027-03-08"] == 12.5
    r = _cells(c, pid, "seat", "week", (seats, "2027-03-15", "1.250"))
    assert r.status_code == 422 and "1.250" in r.json()["detail"] and "1250" in r.json()["detail"]
    pa = "Planned Attrition %"
    assert _cells(c, pid, "attr", "week", (pa, "2027-03-08", "12%")).status_code == 200
    assert _overrides(env, pid, "attr")[pa]["2027-03-08"] == 12
    r = c.post("/api/planning/plan/table", headers=ALICE, json={
        "plan_id": pid, "name": "seat", "rows": [{"metric": seats, "2027-03-22": "1.250"}]})
    assert r.status_code == 422
