"""Round-12 role fixes: who counts as an agent leaver or new hire (RB12-2), the date the Role
mapping is read at (RB12-3), plural and support role words, and the agent warning (RB12-4)."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine, roles
from app.calc.engine import PlanInputs, compute

iso = dt.date.isoformat
MON = dt.date(2030, 1, 7)
BASE = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, "hours_per_fte": 8}


def W(i: int) -> dt.date:
    return MON + dt.timedelta(weeks=i)


def _plan(weeks: int = 4) -> dict:
    return {"plan_type": "FTE Demand Based", "start_week": iso(MON), "end_week": iso(W(weeks - 1)),
            "channel": "Back Office", "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}


def _run(roster, weeks=4, settings_for=None):
    sf = settings_for or (lambda d: dict(BASE))
    return compute(PlanInputs(plan=_plan(weeks), settings_for=sf, roster=roster,
                              demand_rows=[{"week": iso(W(i)), "productive_fte": 5} for i in range(weeks)]))


def _row(res, table, metric, weeks=4):
    rows = res["upper"] if table == "upper" else res["tables"][table]
    r = next(r for r in rows if r["metric"] == metric)
    return [r.get(iso(W(i))) for i in range(weeks)]


@pytest.fixture(params=[False, True], ids=["flat", "reference"])
def both_paths(request, monkeypatch):
    """Both roster readers (the grouped flat path and the reference loop) must agree."""
    monkeypatch.setattr(engine, "USE_REFERENCE_ROSTER_LOOP", request.param)
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 27))


def test_tl_and_support_leavers_not_agent_attrition(both_paths):
    """RB12-2: a TL and a QA leaving made Actual Attrition 20 % with no agent leaving."""
    roster = [{"name": f"A{i}", "role": "Agent"} for i in range(10)]
    roster.append({"name": "T1", "role": "Team Leader", "terminate_date": iso(W(1) + dt.timedelta(days=2))})
    roster.append({"name": "Q1", "role": "QA", "terminate_date": iso(W(1) + dt.timedelta(days=3))})
    res = _run(roster)
    assert not any(_row(res, "attr", "Actual Attrition HC (#)"))
    assert not any(_row(res, "attr", "Actual Attrition %"))


def test_agent_leaver_still_counted(both_paths):
    roster = [{"name": f"A{i}", "role": "Agent"} for i in range(10)]
    roster[0]["terminate_date"] = iso(W(1) + dt.timedelta(days=2))
    assert _row(_run(roster), "attr", "Actual Attrition HC (#)")[1] == pytest.approx(1.0)


def test_leaver_before_production_start_is_a_training_loss(both_paths):
    """Decision (RB12-2): Actual Attrition counts agents who left on or after their production
    start, as Planned Attrition % does; a training drop-out is not attrition."""
    roster = [{"name": f"A{i}", "role": "Agent"} for i in range(10)]
    roster.append({"name": "N1", "role": "Agent", "training_start": iso(W(0)), "training_end": iso(W(3)),
                   "production_start": iso(W(4)), "terminate_date": iso(W(1) + dt.timedelta(days=1))})
    assert not any(_row(_run(roster), "attr", "Actual Attrition HC (#)"))


def test_tl_training_start_not_new_hire(both_paths):
    roster = [{"name": f"A{i}", "role": "Agent"} for i in range(5)]
    roster.append({"name": "T", "role": "Team Leader", "training_start": iso(W(1)), "training_end": iso(W(2)),
                   "production_start": iso(W(3))})
    roster.append({"name": "N", "role": "Agent", "training_start": iso(W(1)), "training_end": iso(W(2)),
                   "production_start": iso(W(3))})
    res = _run(roster)
    hires = [m for t in res["tables"].values() for m in t if m["metric"] == "Actual New Hire HC (#)"]
    assert hires and sum(v for k, v in hires[0].items() if k != "metric" and isinstance(v, (int, float))) == 1


def test_role_mapping_saved_after_plan_start_applies(both_paths, monkeypatch):
    """RB12-3: a mapping saved this week (effective this Monday) reached no running plan."""
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 22))
    roster = [{"name": f"A{i}", "role": "Agent"} for i in range(10)] + \
             [{"name": f"P{i}", "role": "Workforce Planner"} for i in range(3)]

    def sf(d):
        s = dict(BASE)
        if d >= dt.date(2030, 1, 21):
            s["role_mapping"] = {"Workforce Planner": "support"}
        return s

    res = _run(roster, weeks=8, settings_for=sf)
    assert _row(res, "upper", "Projected Supply HC", 8)[-1] == pytest.approx(10.0)


def test_role_mapping_warning_and_engine_read_the_same_date():
    seen = []
    roles.mapping_at(lambda d: seen.append(d) or {}, dt.date(2030, 1, 7), dt.date(2030, 1, 22))
    roles.mapping_at(lambda d: seen.append(d) or {}, dt.date(2030, 3, 4), dt.date(2030, 1, 22))
    roles.mapping_at(lambda d: seen.append(d) or {}, None, dt.date(2030, 1, 22))
    assert seen == [dt.date(2030, 1, 22), dt.date(2030, 3, 4), dt.date(2030, 1, 22)]


@pytest.mark.parametrize("role, cls", [
    ("Team Leaders", "team_leader"), ("Team Leads", "team_leader"), ("TLs", "team_leader"),
    ("Supervisors", "team_leader"), ("Teamleader", "team_leader"), ("Trainers", "support"),
    ("Directors", "support"), ("Vice President", "support"), ("Workforce Management", "support"),
    ("Real Time Analyst", "support"), ("RTA", "support"), ("SMEs", "sme"),
    # Ambiguous in contact centres: production staff unless the tenant maps them (decision).
    ("Workforce Planner", "agent"), ("Coach", "agent"), ("Claims Planner", "agent"),
    ("Sales", "agent"), ("Business Process Associate", "agent"),
])
def test_plural_and_support_role_words(role, cls):
    assert roles.role_class(role) == cls


def test_roster_warning_lists_roles_read_as_agents():
    from app.routers.planning import roster_warnings
    rows = [{"role": "Agent", "ftpt_hours": 40}] * 5 + [{"role": "Workforce Planner", "ftpt_hours": 40}] * 3
    w = roster_warnings(rows)
    assert any(x.startswith("Counted as agents") and '"Workforce Planner" (3)' in x and '"Agent" (5)' in x for x in w)
    assert roster_warnings([{"role": "Agent", "ftpt_hours": 40}] * 4) == []      # one agent role: nothing to say


def test_role_mapping_read_only_through_calc_roles():
    """Guard (RB12-3): every reader goes through roles.mapping_at, so all read one date."""
    from pathlib import Path
    app_dir = Path(__file__).resolve().parents[1] / "app"
    import re
    reads = re.compile(r'\)\.get\("role_mapping"\)|settings\w*\)?\.get\("role_mapping"\)')   # a settings lookup
    bad = [str(p.relative_to(app_dir)) for p in app_dir.rglob("*.py")
           if p.name != "roles.py" and reads.search(p.read_text())]
    assert not bad, bad
