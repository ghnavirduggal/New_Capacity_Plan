"""Regression tests for review RC6-1: a team saves only what it changes, so later Global
changes still reach it; the Settings read says what the scope sets itself and where each
value comes from."""

from __future__ import annotations

from tests.test_pool_cache import ADMIN, PLANNER, env  # noqa: F401 - module fixture (own database)

SCOPE = {"scope_type": "hier", "business_area": "Retail", "sub_business_area": "Inherit", "channel": "Voice"}
Q = {"scope_type": "hier", "ba": "Retail", "sba": "Inherit", "channel": "Voice"}
DATE = "2027-03-01"


def _read(c, sba="Inherit"):
    r = c.get("/api/forecast/settings", headers=PLANNER, params={**Q, "sba": sba, "effective_date": DATE})
    assert r.status_code == 200, r.text
    return r.json()


def _save_global(c):
    g = c.post("/api/forecast/settings", headers=ADMIN, json={"scope": {"scope_type": "global"}, "effective_date": "2027-01-04",
                                                              "settings": {"planned_attrition_annual_pct": 10, "tl_agent_ratio": 12}})
    assert g.status_code == 200, g.text


def test_team_save_one_field_then_global_change_flows_through(env):
    c = env.c
    _save_global(c)
    # What the form now sends for a team: only the changed field.
    t = c.post("/api/forecast/settings", headers=PLANNER, json={"scope": SCOPE, "effective_date": "2027-02-01",
                                                                "settings": {"shrinkage_pct": 0.31}})
    assert t.status_code == 200, t.text
    got = _read(c)
    assert got["own"] == {"shrinkage_pct": 0.31}
    assert got["source"]["shrinkage_pct"] == "scope" and got["source"]["planned_attrition_annual_pct"] == "global"
    assert got["scope_key"] == "Retail|Inherit|Voice"
    # An admin changes Global later: the team follows it, and keeps its own shrinkage.
    g = c.post("/api/forecast/settings", headers=ADMIN, json={"scope": {"scope_type": "global"}, "effective_date": "2027-02-15",
                                                              "settings": {"planned_attrition_annual_pct": 25, "tl_agent_ratio": 20}})
    assert g.status_code == 200, g.text
    s = _read(c)["settings"]
    assert s["planned_attrition_annual_pct"] == 25 and s["tl_agent_ratio"] == 20 and s["shrinkage_pct"] == 0.31


def test_use_inherited_clears_the_team_value(env):
    c, scope = env.c, {**SCOPE, "sub_business_area": "Clear"}       # its own team: versions saved here stay stored
    _save_global(c)
    assert c.post("/api/forecast/settings", headers=PLANNER, json={"scope": scope, "effective_date": "2027-02-22",
                                                                   "settings": {"tl_agent_ratio": 8}}).status_code == 200
    assert _read(c, "Clear")["source"]["tl_agent_ratio"] == "scope"
    # "Use inherited" sends null for the key.
    assert c.post("/api/forecast/settings", headers=PLANNER, json={"scope": scope, "effective_date": "2027-02-22",
                                                                   "settings": {"tl_agent_ratio": None}}).status_code == 200
    got = _read(c, "Clear")
    assert "tl_agent_ratio" not in got["own"] and got["source"]["tl_agent_ratio"] == "global"


def test_global_read_reports_global_source(env):
    _save_global(env.c)
    got = env.c.get("/api/forecast/settings", headers=ADMIN, params={"scope_type": "global", "effective_date": DATE}).json()
    assert got["scope_key"] == "global" and all(v == "global" for v in got["source"].values())
    assert got["source"]["tl_agent_ratio"] == "global" and got["own"] == got["settings"]
