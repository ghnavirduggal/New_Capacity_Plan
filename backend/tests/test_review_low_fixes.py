"""The low bugs of the December 2026 file-by-file review."""

from __future__ import annotations

import datetime as dt
import uuid

import pytest
from fastapi import HTTPException

from app import domain, notify, staffing
from app.calc import engine
from app.calc.engine import compute
from app.calc.periods import partial_buckets
from app.calc.util import localize_numbers, two_way_numbers
from app.routers import integrations, planning
from app.routers.hiring import _rag
from tests.test_api_db import DAVE, client  # noqa: F401
from tests.test_baselines import inputs, plan
from tests.test_integrations import TADMIN, env, feed_body  # noqa: F401
from tests.test_review_medium_fixes import _plan
from tests.test_week_start import MON, week


def _row(table: list[dict], metric: str) -> dict:
    return next(r for r in table if r["metric"] == metric)


def test_the_fte_dial_changes_the_intervals_as_it_changes_the_day():
    day = dt.date.fromisoformat(str(plan()["start_week"])) + dt.timedelta(days=1)
    p = {**plan(), "plan_type": "FTE Demand Based"}
    x = inputs(p, {})
    x.demand_rows = [{"date": day.isoformat(), "interval": t, "total_fte": 20, "productive_fte": 14, "_shrink_source": "file"}
                     for t in ("09:00", "09:30", "10:00", "10:30")]

    def views(whatif):
        d = _row(compute(x, "day", whatif=whatif)["upper"], "FTE Required (#)")[day.isoformat()]
        table = compute(x, "interval", interval_date=day.isoformat(), whatif=whatif)
        rows = [r for t in (table["upper"], table["tables"]["fw"]) for r in t if r["metric"] == "Total FTE Demand (#)"]
        return d, rows[0]["09:00"]
    (day0, slot0), (day1, slot1) = views({}), views({"fte_delta": 10})
    assert slot0 == pytest.approx(20) and day1 == pytest.approx(day0 + 10, abs=0.02)
    assert slot1 / slot0 == pytest.approx(day1 / day0, rel=0.01)


@pytest.mark.parametrize("shift, partial", [(0, ["2027-01-04"]), (-1, []), (2, ["2027-01-04", "2027-01-11"])])
def test_partial_edge_weeks_follow_the_areas_week(shift, partial):
    sunday = dt.date(2027, 1, 10)                      # the first day of a Sunday-start week named 11 Jan
    assert partial_buckets(sunday, sunday + dt.timedelta(days=6 if shift != 0 else 7), "W", shift) == (
        partial if shift else ["2027-01-04"])


def test_a_file_with_two_ways_of_writing_decimals_says_so():
    said = localize_numbers([{"volume": "12,5"}, {"volume": "12.5"}])
    assert len(said) == 1 and "decimal comma" in said[0] and "decimal point" in said[0]
    assert two_way_numbers(said).startswith("This file writes decimals in two ways")
    assert two_way_numbers(["volume '1.250'"]).startswith("1 value(s) could be read two ways")
    hidden = localize_numbers([{"pay": "12,5"}, {"pay": "12.5"}], quote=False)
    assert "12" not in hidden[0]


@pytest.mark.parametrize("text", ["date;interval;volume;aht_sec\n2026-01-05;08:00;42,5;290\n",
                                  "date\tinterval\tvolume\taht_sec\n2026-01-05\t08:00\t42.5\t290\n",
                                  "date,interval,volume,aht_sec\n2026-01-05,08:00,42.5,290\n"])
def test_the_staffing_calculator_reads_every_kind_of_csv(text):
    row, = staffing.parse_forecast_csv(text)
    assert (row.calls, row.aht_seconds) == (42.5, 290)


def test_the_staffing_calculator_refuses_mixed_decimals():
    with pytest.raises(staffing.ForecastParseError, match="decimal comma"):
        staffing.parse_forecast_csv("date;interval;volume;aht_sec\n2026-01-05;08:00;42,5;290.5\n")


def test_class_references_match_whatever_their_capitals():
    merged = domain.merge_rows([{"class_reference": "nh-1", "n": 1}], [{"class_reference": "NH-1", "n": 2}], ("class_reference",))
    assert merged == [{"class_reference": "NH-1", "n": 2}]


def test_a_time_without_a_zone_is_read_as_utc():
    assert planning._parse_ts("2026-01-05T08:00:00") == dt.datetime(2026, 1, 5, 8, tzinfo=dt.timezone.utc)


def test_an_unreadable_key_id_is_refused_and_an_unknown_one_not_found(env):  # noqa: F811
    revoke = lambda kid: env.c.post("/api/integrations/keys/revoke", headers=TADMIN, json={"id": kid}).status_code  # noqa: E731
    assert (revoke("x"), revoke(str(uuid.uuid4()))) == (422, 404)


def test_a_feed_is_saved_with_a_new_address_after_the_secrets_key_is_lost(env, monkeypatch):  # noqa: F811
    url = env.web.base + "/low.csv?sig=abc"
    f = env.c.post("/api/integrations/feeds", headers=TADMIN, json=feed_body(url, name="low")).json()["feed"]

    def lost(*_a, **_k):
        raise HTTPException(422, "The stored URL parameters cannot be read")
    monkeypatch.setattr(integrations, "_stored_query", lost)
    save = lambda to: env.c.post("/api/integrations/feeds", headers=TADMIN,  # noqa: E731
                                 json={**feed_body(to, name="low"), "id": f["id"]}).status_code
    assert save(url.replace("abc", "new")) == 200
    assert save(f["url"]) == 422                       # the hidden value is asked for again


def test_messages_are_reserved_a_few_at_a_time():
    asked = []

    class Conn:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, _sql, args):
            asked.append(args)
            return self
        def fetchall(self): return list(range(notify.CLAIM if len(asked) < 3 else 2))
    pool = type("P", (), {"connection": lambda self: Conn()})()
    assert len(list(notify._claimed(pool))) == 2 * notify.CLAIM + 2 and len(asked) == 3


def test_a_scenario_counts_from_the_areas_own_week(monkeypatch):
    sunday = MON + dt.timedelta(days=6)                # already in the next week of a Sunday-start area
    monkeypatch.setattr(engine, "TODAY", lambda: sunday)
    short = {week(0): 5.0, week(1): 3.0}
    assert planning._need_ahead(short, 0)["weeks_short"] == 2
    assert planning._need_ahead(short, -1)["weeks_short"] == 1


def test_apply_hiring_plan_refuses_classes_it_cannot_save(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(engine, "TODAY", lambda: MON)
    pid = _plan(client, "LowApply")
    for bad, said in (({"grads_needed": 5}, "no start date"), ({"start_week": week(2)}, "no number"),
                      ({"start_week": "2001-01-01", "grads_needed": 5}, "before this week")):
        r = client.post("/api/planning/plan/hiring-plan/apply", headers=DAVE, json={"plan_id": pid, "classes": [bad]})
        assert r.status_code == 422 and said in r.json()["detail"], r.text


def test_a_roll_up_by_interval_is_refused(client):  # noqa: F811
    r = client.post("/api/planning/rollup", headers=DAVE, json={"ba": "LowApply", "grain": "interval"})
    assert r.status_code == 422, r.text


def test_history_offers_everyone_who_changed_the_plan(client):  # noqa: F811
    pid = _plan(client, "LowHistory")
    got = client.get(f"/api/planning/plan/history?plan_id={pid}&type=approval", headers=DAVE).json()
    assert got["entries"] == [] and len(got["users"]) == 1


def test_a_month_averages_the_working_days_of_a_weekly_figure():
    """1 May 2027 is a Saturday: a Monday-to-Friday area's May holds no working day of that week."""
    weekdays = type("Ctx", (), {"workdays": lambda self: None, "is_workday": lambda self, d, _w: d.weekday() < 5})()
    figures = {dt.date(2027, 4, 26): 50.0, **{dt.date(2027, 5, 3) + dt.timedelta(weeks=k): 30.0 for k in range(4)}}
    assert engine._from_weekly(weekdays, figures, ["2027-05-01"], "month") == {"2027-05-01": 30.0}
    # A month whose only days are not worked still shows the figure.
    assert engine._from_weekly(weekdays, {dt.date(2027, 4, 26): 50.0}, ["2027-05-01"], "month") == {"2027-05-01": 50.0}


def test_people_who_joined_early_count_towards_an_upcoming_class():
    soon = dt.date.today() + dt.timedelta(days=3)
    assert _rag(5, False, 2, None, soon, 80) == ("red", 40.0)
    assert _rag(5, False, 2, 5, soon, 80) == ("green", 100.0)
    assert _rag(5, False, None, None, soon + dt.timedelta(days=60), 80) == ("upcoming", None)
