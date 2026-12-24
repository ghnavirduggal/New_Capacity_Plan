"""Spec 0006: a temporary transfer or promotion ends on its return or stop date."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute

MON = dt.date(2030, 1, 7)


def day(n):
    return (MON + dt.timedelta(days=n)).isoformat()


@pytest.fixture(autouse=True, params=[False, True], ids=["fast loop", "reference loop"])
def _today(monkeypatch, request):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))
    monkeypatch.setattr(engine, "USE_REFERENCE_ROSTER_LOOP", request.param)


def _res(row, plan=(), settings=None, **kw):
    p = {"plan_type": "FTE Demand Based", "start_week": day(0), "end_week": day(14), "channel": "Voice", "ft_weekly_hours": 40,
         "pt_weekly_hours": 20, "business_area": "Retail", "sub_business_area": "Cards", "site": "Leeds", **dict(plan)}
    return compute(PlanInputs(plan=p, settings_for=lambda d: settings or {}, roster=[{"brid": "A1", "role": "Agent", **row}], **kw), "day")


def _row(res, metric, table=None):
    rows = res["tables"][table] if table else res["upper"]
    return [v or 0 for k, v in next(r for r in rows if r["metric"] == metric).items() if k != "metric"]


def _supply(row, **kw):
    return _row(_res(row, **kw), "Projected Supply HC")


AWAY = {"biz_area": "Loans", "sub_biz_area": "Home", "lob": "Chat", "site": "York", "old_biz_area": "Retail", "old_sub_biz_area": "Cards",
        "old_lob": "Voice", "old_site": "Leeds", "transfer_date": day(5), "transfer_return_date": day(9)}
OUT = [1] * 5 + [0] * 4 + [1] * 12


def test_the_agent_leaves_on_the_effective_date_and_is_back_on_the_return_date():
    assert _supply(AWAY) == OUT
    assert _supply({**AWAY, "transfer_return_date": ""}) == [1] * 5 + [0] * 16
    # The plan the agent went to counts them in between only.
    there = {"business_area": "loans", "sub_business_area": "Home", "channel": "Chat", "site": "York"}
    assert _supply(AWAY, plan=there) == [0] * 5 + [1] * 4 + [0] * 12


@pytest.mark.parametrize("row", [
    {**AWAY, "biz_area": " retail", "sub_biz_area": "Cards", "lob": "Voice", "site": "Leeds"},      # the same team
    {**AWAY, "biz_area": "Retail", "sub_biz_area": "Cards", "lob": "Cards LOB", "site": "Leeds"},   # not a channel name: says nothing
    {**AWAY, "transfer_date": ""},
    {k: v for k, v in AWAY.items() if not k.startswith("old_")},                                    # a move saved before this rule
])
def test_a_move_that_does_not_leave_the_plan_changes_nothing(row):
    assert _supply(row) == [1] * 21


def test_a_plan_for_the_whole_area_keeps_an_agent_who_moves_inside_it():
    assert _supply({**AWAY, "biz_area": "Retail"}, plan={"sub_business_area": "", "channel": "Voice, Chat", "site": ""}) == [1] * 21


def test_a_temporary_role_holds_until_the_stop_date():
    row = {"role": "Team Leader", "old_role": "Agent", "promotion_date": day(5), "promotion_stop_date": day(9)}
    assert _supply(row) == OUT                                       # a team leader is not supply
    assert _supply({**AWAY, **row, "promotion_date": day(12), "promotion_stop_date": day(14)}) == [1] * 5 + [0] * 4 + [1] * 3 + [0] * 2 + [1] * 7


def test_the_old_class_and_its_dates_hold_in_the_old_team():
    """A move with a new class starts training on the effective date; the days before stay worked."""
    row = {**AWAY, "class_ref": "N1", "training_start": day(5), "old_class_ref": "", "old_training_start": ""}
    assert _supply(row) == OUT


def test_a_leaver_is_counted_once_and_only_in_this_plan():
    leavers = lambda row: sum(_row(_res(row), "Actual Attrition HC (#)", "attr"))  # noqa: E731
    assert leavers({**AWAY, "terminate_date": day(12)}) == leavers({"terminate_date": day(12)}) > 0
    assert leavers({**AWAY, "terminate_date": day(7)}) == 0          # left while in the other team
    # The terminate date is the first day not worked: the last day worked says whose leaver it is.
    assert leavers({**AWAY, "terminate_date": AWAY["transfer_date"]}) == leavers({"terminate_date": day(12)})
    assert leavers({**AWAY, "terminate_date": AWAY["transfer_return_date"]}) == 0


def test_tenure_attrition_follows_the_same_days():
    s = {"tenure_attrition_bands": [{"from_months": 0, "to_months": None, "rate_pct": 0, "basis": "weekly"}]}
    assert _supply({**AWAY, "hire_date": "2020-01-01"}, settings=s) == OUT


def test_viewers_see_the_old_team():
    from app.access import is_visible_column
    assert all(is_visible_column(c) for c in ("old_biz_area", "old_sub_biz_area", "old_lob", "old_site", "old_class_ref", "old_training_start", "old_role"))
