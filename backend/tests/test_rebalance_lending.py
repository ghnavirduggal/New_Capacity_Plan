"""Regression tests for review RB5-2: Preview Rebalance lends only between teams the cost
optimiser allows (same channel and site, or a shared Cross-skill group)."""

from __future__ import annotations

from app.calc.lending import lending_group
from app.routers.planning import workforce_preview

WEEK = "2030-01-07"


def _row(pid, name, ch, site, req, sup):
    return {"plan_id": pid, "plan_name": name, "ba": "Retail", "sba": "S", "ch": ch, "site": site, "location": "",
            "plan_type": "Volume Based", "date": WEEK, "required_fte": req, "supply_fte": sup, "productive_fte": None,
            "volume": 0.0, "aht": None}


PLANS = {1: {"channel": "Voice", "site": "London"}, 2: {"channel": "Back Office", "site": "Manila"},
         3: {"channel": "Voice", "site": "Leeds"}, 4: {"channel": "Voice", "site": "London"}}
ROWS = [_row(1, "Voice London", "Voice", "London", 10, 30),          # 20 spare
        _row(2, "BO Manila", "Back Office", "Manila", 30, 20),       # 10 short
        _row(3, "Voice Leeds", "Voice", "Leeds", 20, 15)]            # 5 short


def _groups(cross_site=False, named=None):
    return {pid: lending_group(p, {"cross_skill_group": (named or {}).get(pid, "")}, cross_site)[0] for pid, p in PLANS.items()}


def test_open_preview_lent_voice_to_back_office():
    wf = workforce_preview(ROWS, {})
    assert {(m["from"], m["to"]) for m in wf["rebalancing"]} >= {("Voice London", "BO Manila")}


def test_optimiser_rule_blocks_other_channels_and_sites():
    wf = workforce_preview(ROWS, {}, groups=_groups())
    assert wf["rebalancing"] == []                                     # London Voice may lend to neither
    assert wf["org_hiring"]["potential_hiring_saved_fte"] == 0.0
    assert wf["org_hiring"]["lending_rule"] == "optimiser groups"


def test_cross_site_lets_the_same_channel_lend():
    wf = workforce_preview(ROWS, {}, groups=_groups(cross_site=True))
    assert [(m["from"], m["to"]) for m in wf["rebalancing"]] == [("Voice London", "Voice Leeds")]


def test_a_shared_cross_skill_group_lends_across_channels():
    named = {1: "Blended pool", 2: "blended pool"}
    wf = workforce_preview(ROWS, {}, groups=_groups(named=named))
    assert ("Voice London", "BO Manila") in {(m["from"], m["to"]) for m in wf["rebalancing"]}
