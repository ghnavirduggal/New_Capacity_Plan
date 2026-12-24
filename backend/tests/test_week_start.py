"""Spec 0011: a business area's week can start on any day.

The main check moves a whole team: every daily date, the open weekdays, the holidays and today move by
the same number of days as its week. Its weekly figures must then be exactly those of the Monday team,
under the same week names, and its daily figures the same ones, moved."""

from __future__ import annotations

import datetime as dt
import itertools

import pytest

from app.calc import engine
from app.calc.cost import CostConfig, make_resolver
from app.calc.engine import PlanInputs, compute
from app.calc.hours import DAY_KEYS
from app.calc.util import week_name, week_shift
from tests.test_api_db import BOB, DAVE, client  # noqa: F401

_N = itertools.count(1)

MON = dt.date(2030, 1, 7)       # the plan's first week; "today" is in its fourth
WEEKS = 9
HOURS = {"mon": ["08:00", "20:00"], "tue": ["09:00", "20:00"], "wed": ["08:00", "18:00"], "thu": ["08:00", "20:00"],
         "fri": ["08:00", "17:00"], "sat": ["10:00", "15:00"]}


def week(k: int) -> str:
    return (MON + dt.timedelta(weeks=k)).isoformat()


def _inputs(shift: int, channel: str, ptype: str, **more) -> PlanInputs:
    """The same team, everything it does moved by ``shift`` days (weekly rows and typed cells keep
    their week's name)."""
    def day(k: int) -> str:
        return (MON + dt.timedelta(days=k + shift)).isoformat()

    hours = {DAY_KEYS[(i + shift) % 7]: HOURS[k] for i, k in enumerate(DAY_KEYS) if k in HOURS}
    s = {"opening_hours": hours, "planned_attrition_annual_pct": 40, "bo_shrinkage_pct": 0.3, "shrinkage_pct": 0.25, "sda_weeks": 2,
         "nesting_weeks": 2, "tl_agent_ratio": 10,
         "training_events": [{"name": "Course", "start": day(37), "end": day(45), "hours_per_week": 4}], **more.pop("settings", {})}
    later = {**s, "util_bo": 0.7, "occupancy_cap_voice": 0.7}
    kinds = {"Back Office": "bo", "Voice": "voice", "Chat": "chat", "Outbound": "ob"}
    ts: dict = {}
    for ch in channel.split(", "):
        k = kinds[ch]
        ts[f"{k}_forecast"] = (
            [{"date": day(d), "volume": 300 + 40 * (d % 7) + d, "aht_sec": 400 + d, "_grain": "day"} for d in range(28) if d % 7 < 6]
            + [{"date": week(w), "volume": 2500 + 90 * w, "aht_sec": 420, "_grain": "week"} for w in range(4, WEEKS - 1)])
        if k == "voice":
            ts["voice_forecast"] += [{"date": day(28 + 7 + d), "interval": f"{h:02d}:00", "volume": 30 + h, "aht_sec": 300, "_grain": "interval"}
                                     for d in range(5) for h in range(9, 17)]
        ts[f"{k}_actual"] = [{"date": day(d), "volume": 310 + 35 * (d % 7), "aht_sec": 430 if d // 7 != 1 else None, "_grain": "day"}
                              for d in range(24) if d % 7 < 5]
        ts[f"{k}_tactical"] = [{"date": week(w), "volume": 2700, "aht_sec": 410, "_grain": "week"} for w in range(2, 6)]
    roster = [{"brid": f"A{i}", "role": "Agent", "ftpt_status": "PT" if i % 7 == 0 else "FT", "hire_date": day(-90 - 9 * i)} for i in range(30)]
    roster += [{"brid": "T", "role": "Team Leader"}, {"brid": "S", "role": "SME"},
               {"brid": "L", "role": "Agent", "termination_date": day(10)}, {"brid": "O", "role": "Agent", "loa_date": day(9), "back_from_loa_date": day(26)},
               {"brid": "N", "role": "Agent", "training_start": day(8), "training_end": day(20), "nesting_start": day(21), "nesting_end": day(30),
                "production_start": day(31)}]
    classes = [{"class_reference": "C1", "grads_needed": 12, "emp_type": "full-time", "status": "confirmed", "training_start": day(23),
                "training_weeks": 2, "nesting_weeks": 1}]
    cost = CostConfig(make_resolver({"global": [{"effective_date": "2029-01-01", "settings": {
        "annual_cost_per_fte": 52000, "ot_rate_multiplier": 1.5, "reporting_currency": "GBP"}}]}, ["global"]), as_of=MON)
    shifted = "Voice" in channel and "Chat" in channel
    return PlanInputs(
        plan={"plan_type": ptype, "start_week": week(0), "end_week": week(WEEKS - 1), "channel": channel, "ft_weekly_hours": 40,
              "pt_weekly_hours": 20, "business_area": "Area", "sub_business_area": "Team", "week_start": shift % 7,
              "meta": {"fw_lower_options": ["queue", "backlog"]}},
        # A setting that changes from the fifth week on: settings are dated by week name.
        settings_for=lambda d: later if d >= MON + dt.timedelta(weeks=4) else s,
        timeseries=ts,
        demand_rows=[{"week": week(w), "productive_fte": 20 + w, "_given": "productive"} for w in range(5)]
        + [{"date": day(35 + d), "total_fte": 30 + d, "_grain": "day", "_given": "total"} for d in range(12) if d % 7 < 5],
        budget_rows=[{"week": week(w), "budget_headcount": 25 + w, "budget_volume": 2600, "budget_aht_sec": 390} for w in range(WEEKS)],
        shrinkage_weekly=[{"week": week(w), "program": "Area", "ooo_hours": 60 + w, "ino_hours": 30, "base_hours": 400, "ttw_hours": 340}
                          for w in range(2)] + [{"week": week(2), "program": "Area", "ooo_pct": 14, "ino_pct": 9},
                                                {"week": week(3), "program": "Area", "ooo_pct": 40, "ino_pct": 9}],
        attrition_weekly=[{"week": week(-w), "program": "Area", "attrition_pct": 30} for w in range(5)],
        roster=roster, classes=classes, cost=cost, holidays=[dt.date.fromisoformat(day(d)) for d in (16, 37)],
        deflection=[{"id": "d", "channel": "Voice", "start_date": day(30), "target_pct": 20, "ramp_weeks": 3, "ramp_shape": "linear",
                     "shift_channel": "Chat" if shifted else "", "shift_pct": 30 if shifted else 0}] if "Voice" in channel else [],
        shift_rows={"Voice": ts["voice_forecast"]} if shifted else {},
        overrides=more.pop("overrides", None) or {
            "fw": {"Overtime Hours (#)": {week(5): 60}, "Tactical Forecast": {week(4): 2900, week(6): 3100, week(7): 3000}, "Planned Shrinkage %": {week(5): 31}, "Billable Hours": {week(2): 900, week(6): 800},
                   "Billable FTE Required": {week(2): 30, week(6): 28}, "Billable Txns": {week(2): 5000, week(6): 7000}, "Shrinkage": {week(6): 28},
                   "Training": {week(2): 3}, "Efficiency": {week(6): 90}},
            "hc": {"Planned/Tactical HC (#)": {week(6): 33}}, "attr": {"Planned Attrition HC (#)": {week(7): 2}, "Planned Attrition %": {week(5): 1.5}},
            "shr": {"Planned Shrinkage %": {week(7): 35}}, "seat": {"Seats Available (#)": {week(1): 40}}, "ratio": {"Planned TL/Agent Ratio": {week(4): 12}}},
    )


def _figures(res: dict) -> dict:
    out = {(t, r["metric"]): {k: v for k, v in r.items() if k != "metric"}
           for t, rows in {"upper": res["upper"], **res["tables"], "cost": res["cost"]["rows"]}.items() for r in rows if "metric" in r}
    out["planned_used"] = res["meta"]["planned_used"]
    return out


def _run(monkeypatch, shift, grain, channel, ptype, settings, today=25, whatif=None):
    monkeypatch.setattr(engine, "TODAY", lambda: MON + dt.timedelta(days=today + shift))
    return compute(_inputs(shift, channel, ptype, settings=settings), grain, whatif=whatif)


TENURE = {"tenure_attrition_bands": [{"from_months": 0, "to_months": 3, "rate_pct": 2, "basis": "weekly"},
                                     {"from_months": 3, "to_months": None, "rate_pct": 0.5, "basis": "weekly"}]}
CASES = {
    "voice": ("Voice", "Volume Based", {}), "chat": ("Chat", "Volume Based", {"voice_queue_model": "erlang_a"}),
    "outbound": ("Outbound", "Volume Based", {}), "mixed": ("Voice, Chat", "Volume Based", TENURE),
    "bo": ("Back Office", "Volume Based", {}), "bo-erlang": ("Back Office", "Volume Based", {"bo_capacity_model": "erlang"}),
    "bo-tat": ("Back Office", "Volume Based", {"bo_capacity_model": "tat", "bo_tat_days": 3, "bo_opening_backlog": 400}),
    "demand": ("Back Office", "FTE Demand Based", TENURE), "hours": ("Back Office", "Billable Hours Based", {}),
    "fte": ("Back Office", "FTE Based", {}), "txns": ("Back Office", "FTE Based Billable Transaction", {}),
}


DIALS = {"vol_delta": 10, "aht_delta": -5, "shrink_delta": 2, "attr_delta": 0.5, "fte_delta": 3}


@pytest.mark.parametrize("case,today,whatif", [*((c, 25, None) for c in CASES), ("voice", 25, DIALS), ("bo", -11, None)])
def test_a_team_moved_with_its_week_has_the_same_figures(monkeypatch, case, today, whatif):
    channel, ptype, settings = CASES[case]

    def run(shift, grain):
        return _figures(_run(monkeypatch, shift, grain, channel, ptype, settings, today, whatif))
    base = {g: run(0, g) for g in ("week", "day")}
    assert any(v for v in base["week"][("upper", "Projected Supply HC")].values())
    for shift in (-3, -2, -1, 1, 2, 3):
        got = run(shift, "week")
        for key, row in base["week"].items():
            assert got[key] == row, (shift, key)
        got = run(shift, "day")
        for key, row in base["day"].items():
            moved = {(dt.date.fromisoformat(k) + dt.timedelta(days=shift)).isoformat(): v for k, v in row.items()}
            assert got[key] == moved, (shift, key)


def test_which_days_a_week_holds():
    """The week named Monday 7 January 2030."""
    first = {k: (MON + dt.timedelta(days=week_shift({"week_start": k}))).isoformat() for k in range(7)}
    assert first == {0: "2030-01-07", 1: "2030-01-08", 2: "2030-01-09", 3: "2030-01-10",
                     4: "2030-01-04", 5: "2030-01-05", 6: "2030-01-06"}
    for k in range(7):
        shift = week_shift({"week_start": k})
        assert {week_name(MON + dt.timedelta(days=shift + i), shift) for i in range(7)} == {MON}


def test_a_sunday_team_by_hand(monkeypatch):
    """100 items a day from Sunday 6 to Saturday 12 January and 200 a day the week after: 700 and
    1,400 for a Sunday week. A Monday week takes its Sunday from the week after: 800 and 1,200 + 0."""
    monkeypatch.setattr(engine, "TODAY", lambda: MON)
    rows = [{"date": (dt.date(2030, 1, 6) + dt.timedelta(days=d)).isoformat(), "volume": 100 if d < 7 else 200, "aht_sec": 300, "_grain": "day"}
            for d in range(14)]

    def forecast(start, grain="week"):
        plan = {"plan_type": "Volume Based", "start_week": week(0), "end_week": week(1), "channel": "Voice", "ft_weekly_hours": 40,
                "week_start": start}
        res = compute(PlanInputs(plan=plan, settings_for=lambda d: {"workdays_per_week": 7}, timeseries={"voice_forecast": rows}), grain)
        row = next(r for r in res["tables"]["fw"] if r["metric"] == "Forecast")
        return {k: v for k, v in row.items() if k != "metric"}, res["meta"]
    got, meta = forecast(6)
    assert got == {week(0): 700, week(1): 1400} and meta["periods"] == [week(0), week(1)]
    assert meta["period_days"][week(0)] == ["2030-01-06", "2030-01-12"]
    assert forecast(0)[0] == {week(0): 800, week(1): 1200}
    assert list(forecast(6, "day")[0])[0] == "2030-01-06"


# ------------------------------------------------------------------ saved data, uploads and pages

SUN = dt.date(2030, 1, 6)       # the Sunday before MON


@pytest.fixture()
def sunday(client, monkeypatch):  # noqa: F811
    """A Retail-like area whose week starts on Sunday, with one Voice plan of two weeks."""
    monkeypatch.setattr(engine, "TODAY", lambda: MON)
    ba = f"Sunday {next(_N)}"
    assert _post(client, "/api/forecast/week-start", business_area=ba, day=6)["day"] == 6
    pid = _post(client, "/api/planning/plan", business_area=ba, sub_business_area="Cards", channel="Voice", plan_name="S", plan_type="Volume Based",
                start_week="2030-01-06", end_week="2030-01-15", ft_weekly_hours=40)["id"]
    return ba, pid


def _post(c, url, status=200, **body):
    r = c.post(url, headers=DAVE, json=body)
    assert r.status_code == status, r.text
    return r.json()


def _grid(c, pid, grain, metric, table="fw"):
    res = _post(c, "/api/planning/plan/detail/compute", plan_id=pid, grain=grain)["data"]
    rows = res["upper"] if table == "upper" else res["tables"][table]
    return {k: v for k, v in next(r for r in rows if r["metric"] == metric).items() if k != "metric"}


def test_plan_and_weekly_upload_dates_are_read_in_the_areas_own_week(client, sunday):  # noqa: F811
    ba, pid = sunday
    plan = client.get("/api/planning/plan", headers=DAVE, params={"plan_id": pid}).json()["plan"]
    # Sunday 6 January opens the week named 7 January; Tuesday 15 is in the next one.
    assert (plan["start_week"], plan["end_week"], plan["week_start"]) == (week(0), week(1), 6)
    scope = f"{ba}|Cards|Voice"
    for rows in ([{"week": "2030-01-06", "volume": 700, "aht_sec": 300}, {"week": "2030-01-13", "volume": 1400, "aht_sec": 300}],
                 [{"week": week(0), "volume": 700, "aht_sec": 300}, {"week": week(1), "volume": 1400, "aht_sec": 300}]):
        _post(client, "/api/uploads/timeseries", kind="voice_forecast", scope_key=scope, rows=rows, mode="replace")
        assert _grid(client, pid, "week", "Forecast") == {week(0): 700, week(1): 1400}
    assert next(iter(_grid(client, pid, "day", "Forecast"))) == "2030-01-06"
    # Changing the day back moves no saved figure.
    _post(client, "/api/forecast/week-start", business_area=ba.upper(), day=0)
    assert _grid(client, pid, "week", "Forecast") == {week(0): 700, week(1): 1400}
    assert next(iter(_grid(client, pid, "day", "Forecast"))) == week(0)


def test_typed_cells_and_day_edits_land_in_the_right_week(client, sunday):  # noqa: F811
    _ba, pid = sunday
    _post(client, "/api/planning/plan/table", plan_id=pid, name="fw", grain="week",
          cells=[{"metric": "Overtime Hours (#)", "period": week(0), "value": 50}])
    # Sunday 13 January is the first day of the second week.
    _post(client, "/api/planning/plan/table", plan_id=pid, name="fw", grain="day",
          cells=[{"metric": "Overtime Hours (#)", "period": "2030-01-13", "value": 10}])
    assert _grid(client, pid, "week", "Overtime Hours (#)") == {week(0): 50, week(1): 10}


def test_leavers_and_shrinkage_are_counted_in_the_areas_week(client, sunday):  # noqa: F811
    ba, _pid = sunday
    got = _post(client, "/api/forecast/attrition/raw", scope={"business_area": ba}, rows=[{"termination date": "2030-01-06", "business area": ba}])
    assert [r["week"] for r in got["weekly"]] == [week(0)]


def test_a_roll_up_lines_areas_up_by_week_name(client, sunday):  # noqa: F811
    ba, pid = sunday
    other = _post(client, "/api/planning/plan", business_area=ba + " Mon", sub_business_area="Cards", channel="Voice", plan_name="M",
                  plan_type="Volume Based", start_week=week(0), end_week=week(1), ft_weekly_hours=40)["id"]
    for p, area in ((pid, ba), (other, ba + " Mon")):
        _post(client, "/api/uploads/timeseries", kind="voice_forecast", scope_key=f"{area}|Cards|Voice", mode="replace",
              rows=[{"week": week(0), "volume": 700, "aht_sec": 300}, {"week": week(1), "volume": 900, "aht_sec": 300}])
    from app.routers.planning import combine_plan_results
    results = [_post(client, "/api/planning/plan/detail/compute", plan_id=p, grain="week")["data"] for p in (pid, other)]
    total = next(r for r in combine_plan_results(results)["tables"]["fw"] if r["metric"] == "Forecast")
    assert {k: v for k, v in total.items() if k != "metric"} == {week(0): 1400, week(1): 1800}


def test_week_start_is_checked_and_kept_to_the_areas_people(client):  # noqa: F811
    for body in ({"business_area": "", "day": 6}, {"business_area": "global", "day": 6}, {"business_area": "Retail", "day": 7},
                 {"business_area": "Retail", "day": "6"}, {"business_area": "Retail"}):
        _post(client, "/api/forecast/week-start", 422, **body)
    assert client.post("/api/forecast/week-start", headers=BOB, json={"business_area": "Retail", "day": 6}).status_code == 403


def test_the_export_heads_each_week_with_its_first_day(client, sunday):  # noqa: F811
    import io

    from openpyxl import load_workbook
    r = client.post("/api/planning/plan/export", headers=DAVE, json={"plan_id": sunday[1]})
    head = [c.value for c in load_workbook(io.BytesIO(r.content))["Summary"][1]]
    assert head == ["metric", "2030-01-06", "2030-01-13"]


def test_a_class_starts_on_the_first_allowed_weekday_of_the_areas_week():
    from app.calc.supply_model import HiringLimits
    assert HiringLimits(start_weekdays=[0]).start_date(MON) == MON
    assert HiringLimits(start_weekdays=[0], shift=-1).start_date(MON) == MON
    assert HiringLimits(start_weekdays=[0, 6], shift=-1).start_date(MON) == SUN      # Sunday opens the week
    assert HiringLimits(start_weekdays=[0], shift=2).start_date(MON) == MON + dt.timedelta(days=7)


def test_a_demand_file_dated_on_first_days_is_weekly(client, sunday):  # noqa: F811
    ba, _pid = sunday
    rows = [{"date": "2030-01-06", "productive_fte": 10}, {"date": "2030-01-13", "productive_fte": 12}]
    for url in ("/api/demand/preview", "/api/demand"):
        got = _post(client, url, scope={"business_area": ba, "sub_business_area": "Cards", "channel": "Voice"}, rows=rows)
        assert got["grain"] == "week", got
    stored = client.get("/api/demand/rows", headers=DAVE, params={"ba": ba, "sba": "Cards", "channel": "Voice"}).json()
    assert [r["date"] for r in stored["rows"]] == [week(0), week(1)], stored


def test_the_team_file_is_read_by_each_rows_own_area():
    """An organisation-wide file: the Sunday area's row and the Monday area's row of 6 January."""
    from app import dq
    rows = [{"week": "2030-01-06", "program": "A"}, {"week": "2030-01-06", "program": "B"}, {"week": "2030-01-07", "program": "A"},
            {"date": "2030-01-06", "program": "A"}]
    dq.name_weeks(rows, lambda r: {"A": -1}.get(r["program"], 0))
    assert [r.get("week") or r["date"] for r in rows] == [week(0), "2030-01-06", week(0), "2030-01-06"]


def test_a_locked_plan_keeps_the_week_start_it_was_locked_with(client, sunday):  # noqa: F811
    ba, pid = sunday
    # A second current plan for the same scope locks the first.
    _post(client, "/api/planning/plan", business_area=ba, sub_business_area="Cards", channel="Voice", plan_name="S2", plan_type="Volume Based",
          start_week=week(0), end_week=week(1), ft_weekly_hours=40, confirm_demote=True)
    _post(client, "/api/forecast/week-start", business_area=ba, day=2)
    locked = client.get("/api/planning/plan", headers=DAVE, params={"plan_id": pid}).json()["plan"]
    assert (locked["status"], locked["week_start"]) == ("history", 6)


@pytest.mark.parametrize("today, name", [("2030-01-05", -1), ("2030-01-06", 0), ("2030-01-12", 0), ("2030-01-13", 1)])
def test_this_week_is_the_areas_own(today, name):
    """Saturday 5 January is still the week before; Sunday 6 opens the week named 7 January."""
    from app.routers import planning
    day = dt.date.fromisoformat(today)
    upper = [{"metric": "FTE Over/Under (#)", week(-1): -1.0, week(0): -2.0, week(1): -4.0}]
    gap = planning._gap_next_weeks(upper, day, weeks=1, shift=-1)
    assert gap["gap"] == {-1: -1.0, 0: -2.0, 1: -4.0}[name]


def test_the_area_roll_up_and_its_pdf_show_first_days(client, sunday, monkeypatch):  # noqa: F811
    from app import pdf_pack
    ba, pid = sunday
    _post(client, "/api/uploads/timeseries", kind="voice_forecast", scope_key=f"{ba}|Cards|Voice", mode="replace",
          rows=[{"week": week(0), "volume": 700, "aht_sec": 300}, {"week": week(1), "volume": 900, "aht_sec": 300}])
    assert _post(client, "/api/planning/rollup", business_area=ba, grain="week")["data"]["week_start"] == 6
    packs = []
    monkeypatch.setattr(pdf_pack, "build_pack", lambda pack: packs.append(pack) or b"%PDF-")
    for url, body in (("/api/planning/plan/pdf", {"plan_id": pid}), ("/api/planning/rollup/pdf", {"business_area": ba})):
        assert client.post(url, headers=DAVE, json=body).status_code == 200
        pack = packs[-1]
        assert pack["chart"]["periods"] == list(pack["chart"]["required"]) == ["2030-01-06", "2030-01-13"]
        assert {r["week"] for r in pack["risks"]} == {"2030-01-06", "2030-01-13"}
    assert dict(packs[0]["scope"])["Weeks"] == "2030-01-06 to 2030-01-13"
