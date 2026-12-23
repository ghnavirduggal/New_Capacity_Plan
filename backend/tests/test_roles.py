"""RB11-3 / RB11-4: roster roles and FT/PT status are read by whole words (calc.roles).

Roles used to be matched by substring ("tl", "manager", "sme"), so "Settlements Agent",
"Seattle Agent" or "Case Manager" were team leaders adding no supply; any status starting
with "p" ("Permanent", "Probation") was part-time."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

import pytest

from app.calc import engine, roles
from app.calc.engine import PlanInputs, compute

MON = dt.date(2030, 1, 7)
FIX = Path(__file__).parent / "fixtures" / "ftpt_cases.json"
APP = Path(__file__).resolve().parents[1] / "app"


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def _run(roster, settings=None):
    plan = {"plan_type": "FTE Demand Based", "start_week": MON.isoformat(), "end_week": MON.isoformat(),
            "channel": "Back Office", "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    s = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, "hours_per_fte": 8, **(settings or {})}
    return compute(PlanInputs(plan=plan, settings_for=lambda d: s, roster=roster,
                              demand_rows=[{"week": MON.isoformat(), "productive_fte": 5}]))


def _row(res, table, metric):
    rows = res["upper"] if table == "upper" else res["tables"][table]
    return next(r for r in rows if r["metric"] == metric)[MON.isoformat()]


def _team(role, n=10, **kw):
    return [{"brid": f"{role[:3]}{i}", "role": role, "ftpt_status": "FT", "hire_date": "2020-01-01", **kw} for i in range(n)]


@pytest.mark.parametrize("role", ["Settlements Agent", "Seattle Agent", "Title Processor", "Castle Street Advisor",
                                  "Case Manager", "Retention Manager", "Claims Assessment Officer", "Senior Agent", ""])
def test_agent_titles_are_production_supply(role):
    assert roles.role_class(role) in (roles.AGENT,)
    assert _row(_run(_team(role)), "hc", "Planned/Tactical HC (#)") == pytest.approx(10)


@pytest.mark.parametrize("role,cls", [("TL", "team_leader"), ("Team Lead", "team_leader"), ("Supervisor", "team_leader"),
                                      ("Team Leader - Bristol", "team_leader"), ("SME", "sme"),
                                      ("Subject Matter Expert", "sme"), ("Trainer", "support"), ("QA", "support"),
                                      ("WFM", "support"), ("VP", "support")])
def test_leadership_sme_and_support_words(role, cls):
    assert roles.role_class(role) == cls


def test_support_roles_are_counted_but_not_supply():
    res = _run(_team("Agent", 10) + _team("Trainer", 3) + _team("QA", 2) + _team("Team Leader", 1))
    assert _row(res, "hc", "Planned/Tactical HC (#)") == pytest.approx(10)
    assert _row(res, "hc", "Support HC (#)") == pytest.approx(5)
    assert _row(res, "ratio", "Actual TL/Agent Ratio") == pytest.approx(10)


def test_tenant_role_mapping_wins():
    mapping = {"Case Manager": "team_leader", "Quality Analyst": "agent"}
    res = _run(_team("Case Manager", 2) + _team("Quality Analyst", 4), settings={"role_mapping": mapping})
    assert _row(res, "hc", "Planned/Tactical HC (#)") == pytest.approx(4)
    assert roles.role_class(" case   manager ", roles.clean_mapping(mapping)) == "team_leader"


def test_ftpt_fixture():
    fx = json.loads(FIX.read_text())
    assert all(roles.ftpt_class(v) == "ft" for v in fx["ft"]), [v for v in fx["ft"] if roles.ftpt_class(v) != "ft"]
    assert all(roles.ftpt_class(v) == "pt" for v in fx["pt"]), [v for v in fx["pt"] if roles.ftpt_class(v) != "pt"]
    assert all(roles.ftpt_class(v) is None for v in fx["unknown"])


@pytest.mark.parametrize("fields,expect", [({"ftpt_status": "", "emp_type": "Permanent"}, 10),
                                           ({"ftpt_status": "", "emp_type": "Probation"}, 10),
                                           ({"ftpt_status": "Permanent Part Time"}, 5),
                                           ({"ftpt_status": "Flexi PT"}, 5),
                                           ({"ftpt_status": "Permanent", "ft_pt": "PT"}, 5)])
def test_fte_weight_reads_the_first_recognised_status(fields, expect):
    team = [{"brid": f"A{i}", "role": "Agent", "hire_date": "2020-01-01", **fields} for i in range(10)]
    assert _row(_run(team), "upper", "Projected Supply HC") == pytest.approx(expect)


def test_role_mapping_setting_is_validated():
    assert roles.validate_role_mapping({"Case Manager": "agent"}) == []
    assert roles.validate_role_mapping({"Case Manager": "boss"})
    assert roles.validate_role_mapping("x")


def test_roster_save_warns_about_unread_values():
    from app.routers.planning import roster_warnings
    w = roster_warnings([{"role": "Agent", "ftpt_status": "Permanent"}, {"role": "Trainer", "ftpt_status": "FT"}])
    assert any('"Permanent"' in x for x in w) and any('"Trainer" (support' in x for x in w)
    assert roster_warnings([{"role": "Agent", "ftpt_status": "Permanent", "ftpt_hours": 40}]) == []


def test_role_and_ftpt_are_read_only_through_calc_roles():
    """Guard: no other module classifies roles or FT/PT by substring."""
    bad = re.compile(r'in role\b|"tl", "manager"|"sme" in|startswith\("p"\)|== "agent"')
    hits = [f"{p.relative_to(APP)}" for p in APP.rglob("*.py") if p.name != "roles.py" and bad.search(p.read_text())]
    assert not hits, hits
