"""Fixes of the second file-by-file review (December 2026)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.calc import optimiser
from app.calc.util import class_dropped
from app.domain import replace_shrink_weeks
from app.staffing import parse_forecast_csv
from tests.test_engine import W0, compute, inputs, iso, plan, row
from tests.test_optimiser import flat
from tests.test_optimiser import plan as opt_plan


def test_a_cost_search_that_found_nothing_in_time_is_not_called_optimal(monkeypatch):
    real, calls = optimiser.milp, []

    def milp(*a, **kw):
        calls.append(1)
        return real(*a, **kw) if len(calls) == 1 else SimpleNamespace(x=None, status=1, message="time limit", mip_gap=None)

    monkeypatch.setattr(optimiser, "milp", milp)
    out = optimiser.optimise([opt_plan(1, [2] * 6, ot_cost_fte=flat(100.0), ot_cap_fte=flat(10.0))], {}, optimiser.Levers())
    assert len(calls) == 2
    assert out["solver"]["status"] == "time_limit" and not out["solver"]["optimal"] and out["solver"]["mip_gap"] is None
    assert "dearer" not in out["solver"]["note"]


def test_a_class_on_the_roster_still_counts_as_planned():
    cls = {"class_reference": "C1", "grads_needed": 10, "training_start": iso(W0), "training_weeks": 1, "nesting_weeks": 0}
    roster = [{"brid": f"A{i}", "role": "Agent", "class_ref": "C1"} for i in range(8)]
    res = compute(inputs(plan(), classes=[cls], roster=roster))
    assert row(res, "nh", "Planned New Hire HC (#)")[iso(W0)] == 10
    assert row(res, "nh", "Actual New Hire HC (#)")[iso(W0)] == 8
    assert row(res, "nh", "Recruitment Achievement")[iso(W0)] == pytest.approx(80)
    assert max(v or 0 for k, v in row(res, "upper", "Projected Supply HC").items() if k != "metric") <= 8   # not counted twice


def test_staffing_csv_with_date_and_interval_columns():
    rows = parse_forecast_csv("date,interval,volume,aht_sec\n2026-01-05,08:00,42,290\n2026-01-05,08:30,61,295\n")
    assert [r.start.isoformat() for r in rows] == ["2026-01-05T08:00:00", "2026-01-05T08:30:00"]
    assert [r.aht_seconds for r in rows] == [290, 295]
    both = parse_forecast_csv("date,interval,calls\n2026-01-05,2026-01-05 08:00,3\n")      # the interval holds it all
    assert both[0].start.isoformat() == "2026-01-05T08:00:00"


@pytest.mark.parametrize("status,dropped", [("Cancelled", True), ("canceled ", True), ("closed", True), ("tentative", False), (None, False)])
def test_one_rule_for_cancelled_classes(status, dropped):
    assert class_dropped({"status": status}) is dropped


def test_old_shrinkage_without_a_business_area_goes_when_its_week_is_sent_again():
    old = [{"week": iso(W0), "program": "", "channel": "Voice", "base_hours": 10, "ooo_hours": 1},
           {"week": iso(W0), "program": "", "channel": "Back Office", "base_hours": 10, "ooo_hours": 1},
           {"week": iso(W0), "program": "Cards", "channel": "Voice", "base_hours": 10, "ooo_hours": 1}]
    new = [{"week": iso(W0), "program": "Retail", "sub_business_area": "All", "channel": "Voice", "base_hours": 20, "ooo_hours": 2}]
    left = {(r["program"], r["channel"]) for r in replace_shrink_weeks(old, new)}
    assert left == {("Retail", "Voice"), ("Cards", "Voice"), ("All", "Back Office")}
