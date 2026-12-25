"""The six medium bugs of the December 2026 file-by-file review."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import psycopg
import pytest

from app import baselines as bl
from app.calc import engine
from app.calc.engine import compute
from app.calc.supply_model import HiringLimits, solve_hiring
from tests.pg import create_database
from tests.test_api_db import DAVE, client  # noqa: F401
from tests.test_baselines import agents, inputs, plan
from tests.test_week_start import MON, _grid, _post, week

MIGRATION = Path(__file__).resolve().parents[2] / "db" / "migrations" / "032_zero_attrition_and_site_weeks.sql"


def _plan(c, ba: str, day: int = 0, weeks: int = 8) -> int:
    if day:
        _post(c, "/api/forecast/week-start", business_area=ba, day=day)
    return _post(c, "/api/planning/plan", business_area=ba, sub_business_area="S", channel="Back Office", plan_name="P",
                 plan_type="Volume Based", start_week=week(0), end_week=week(weeks - 1), ft_weekly_hours=40)["id"]


def _settings(c, ba: str, **settings) -> None:
    _post(c, "/api/forecast/settings", scope={"scope_type": "hier", "ba": ba, "sba": "S", "channel": "Back Office"},
          effective_date="2020-01-06", settings=settings)


def _volume(c, ba: str, rows: list[dict]) -> None:
    _post(c, "/api/uploads/timeseries", kind="bo_forecast", scope_key=f"{ba}|S|Back Office", mode="replace", rows=rows)


def test_a_baseline_keeps_the_areas_week_start():
    p = {**plan(), "week_start": 6}
    start = dt.date.fromisoformat(str(p["start_week"]))
    now = inputs(p, {}, roster=agents(20))
    now.timeseries["bo_forecast"] = [{"date": (start + dt.timedelta(days=d - 1)).isoformat(), "volume": 500 + 90 * (d // 7), "sut_sec": 600,
                                      "_grain": "day"} for d in range(28)]
    res = bl.decompose(bl.thaw_inputs(bl.freeze_inputs(now)), now, compute(now, "week")["upper"], "week")
    moved = [x for d in res["drivers"] for v in d.values() if isinstance(v, dict) for x in v.values() if isinstance(x, (int, float))]
    assert not any(abs(x) > 1e-6 for x in moved), res["drivers"]


def test_a_baseline_keeps_the_last_days_of_a_week_starting_on_wednesday():
    p = {**plan(), "week_start": 2}
    last = dt.date.fromisoformat(str(p["end_week"])) + dt.timedelta(days=8)       # Tuesday, the week's last day
    now = inputs(p, {})
    now.demand_rows = [{"date": last.isoformat(), "total_fte": 5}]
    assert bl.freeze_inputs(now)["demand_rows"] == now.demand_rows


def test_an_older_baseline_reads_zero_attrition_as_the_history():
    now = inputs(plan(), {"planned_attrition_annual_pct": 0}, roster=agents(20))
    old = bl.thaw_inputs({**bl.freeze_inputs(now), "v": 1})
    new = bl.thaw_inputs(bl.freeze_inputs(now))
    assert old.settings_for(MON)["planned_attrition_annual_pct"] is None and new.settings_for(MON)["planned_attrition_annual_pct"] == 0
    assert old.settings_fp != new.settings_fp


def test_zero_planned_attrition_means_no_leavers_and_blank_the_history():
    history = [{"week": (MON - dt.timedelta(weeks=k)).isoformat(), "attrition_pct": 52} for k in range(1, 9)]

    def supply(value):
        x = inputs(plan(), {"planned_attrition_annual_pct": value}, roster=agents(100))
        x.attrition_weekly = history
        row = next(r for r in compute(x, "week")["upper"] if r["metric"] == bl.SUPPLY_METRIC)
        return [v for k, v in row.items() if k != "metric"]
    assert len(set(supply(0))) == 1
    assert supply(None)[-1] < supply(None)[0]


def test_a_typed_month_value_is_kept_after_a_settings_change(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(engine, "TODAY", lambda: MON)
    pid = _plan(client, "TypedBA")
    _settings(client, "TypedBA", bo_shrinkage_pct=0.3)
    _volume(client, "TypedBA", [{"week": week(w), "items": 1000, "sut_sec": 600} for w in range(8)])
    _grid(client, pid, "week", "Planned Shrinkage %", "shr")            # stores the weekly figures at 30 %
    _settings(client, "TypedBA", bo_shrinkage_pct=0.4)
    cells = [{"metric": "Planned Shrinkage %", "period": week(k), "value": 30} for k in range(5)]
    out = _post(client, "/api/planning/plan/table", plan_id=pid, name="shr", grain="week", cells=cells)
    assert out["changed"] == 5
    got = _grid(client, pid, "week", "Planned Shrinkage %", "shr")
    assert [got[week(k)] for k in range(6)] == [30, 30, 30, 30, 30, 40]


def test_hiring_results_follow_a_class_renamed_in_capitals(client):  # noqa: F811
    pid = _plan(client, "CaseBA")
    cls = {"class_reference": "nh-1", "grads_needed": 5, "training_start": week(1), "training_weeks": 2, "nesting_weeks": 1,
           "emp_type": "full-time", "status": "confirmed"}
    _post(client, "/api/planning/plan/table", plan_id=pid, name="nh_classes", rows=[cls])
    _post(client, "/api/hiring/actuals", rows=[{"plan_id": pid, "class_reference": "nh-1", "offers": 9, "joined": 4}])
    _post(client, "/api/planning/plan/table", plan_id=pid, name="nh_classes", rows=[{**cls, "class_reference": "NH-1"}])
    _post(client, "/api/hiring/actuals", rows=[{"plan_id": pid, "class_reference": "NH-1", "notes": "called"}])
    got = _post(client, "/api/hiring/cadence", business_area="CaseBA", start_date=week(0), end_date=week(9))
    assert [(c["class_reference"], c["offers"], c["joined"], c["notes"]) for c in got["classes"]] == [("NH-1", 9, 4, "called")]


@pytest.mark.parametrize("limit", ["hiring_max_trainees", "hiring_max_concurrent_classes", "hiring_classroom_seats", "hiring_max_class_size"])
@pytest.mark.parametrize("smallest", [None, 5])
def test_a_hiring_limit_of_zero_means_no_hiring(limit, smallest):
    weeks = [week(k) for k in range(12)]

    def hires(value):
        limits = HiringLimits.of({limit: value, "hiring_min_class_size": smallest})
        return solve_hiring(weeks, [0.0] * 8 + [6.0] * 4, MON, 2, 1, limits, lambda start, prod, w: 1.0)
    assert hires(None)["classes"] and hires("")["classes"]
    out = hires(0)
    assert not out["classes"] and any("trainer" in u["constraint"] or "seats" in u["constraint"] or "class size" in u["constraint"] for u in out["unclosed"])


@pytest.mark.parametrize("limit", [None, "hiring_max_trainees", "hiring_max_concurrent_classes", "hiring_max_class_size"])
def test_the_optimiser_covers_the_week_in_progress_and_hires_nobody_at_zero(client, monkeypatch, limit):  # noqa: F811
    today = MON + dt.timedelta(days=15)                    # Tuesday 22 January: still the week of Wednesday the 16th
    monkeypatch.setattr(engine, "TODAY", lambda: today)
    ba = f"Opt{limit or 'None'}"
    pid = _plan(client, ba, day=2, weeks=14)
    _settings(client, ba, **{"bo_shrinkage_pct": 0.3, **({limit: 0} if limit else {})})
    _volume(client, ba, [{"week": week(w), "items": 2000, "sut_sec": 600} for w in range(14)])
    _post(client, "/api/cost/settings", scope={"scope_type": "ba", "ba": ba},
          effective_date="2020-01-06", settings={"annual_cost_per_fte": 30000})
    gap = _post(client, "/api/planning/plan/close-gap", plan_id=pid)
    out = _post(client, "/api/planning/optimiser/run", business_area=ba)
    assert out["from_week"] == gap["from_week"] == week(1)
    (p,) = out["plans"]
    assert sum(w["gap_fte"] for w in p["weeks"]) == pytest.approx(gap["gap_fte_weeks"], abs=0.1)
    assert bool(p["classes"]) is (limit is None)


def test_the_update_blanks_only_zeros_nobody_typed(admin_dsn):
    with psycopg.connect(create_database(admin_dsn, {"org-a": "Org A"})["su"]) as c:
        tenants = [r[0] for r in c.execute("SELECT id FROM app.tenants ORDER BY id LIMIT 1")]
        assert tenants
        c.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenants[0]),))
        c.execute("DELETE FROM app.datasets WHERE kind = 'settings'")

        def store(key, *values):
            rows = [{"effective_date": f"20{20 + i}-01-06", "settings": {"tl_agent_ratio": 9, "planned_attrition_annual_pct": v}} for i, v in enumerate(values)]
            c.execute("INSERT INTO app.datasets (tenant_id, kind, scope_key, rows) VALUES (%s, 'settings', %s, %s)",
                      (tenants[0], key, psycopg.types.json.Jsonb(rows)))

        def after():
            return {k: [v["settings"].get("planned_attrition_annual_pct") for v in rows]
                    for k, rows in c.execute("SELECT scope_key, rows FROM app.datasets WHERE kind = 'settings'").fetchall()}
        sql = MIGRATION.read_text()
        block = sql[sql.index("DO $$"):sql.index("END $$;") + 7]
        store("global", 0)
        store("A|S|Voice", 0)
        c.execute(block)
        assert after() == {"global": [None], "A|S|Voice": [None]}
        c.execute("DELETE FROM app.datasets WHERE kind = 'settings'")
        store("global", 0, 26)
        store("A|S|Voice", 0)
        c.execute(block)
        assert after() == {"global": [None, 26], "A|S|Voice": [0]}
        c.rollback()
