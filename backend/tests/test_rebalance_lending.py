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


def test_totals_average_over_the_same_periods_as_the_shortfall():
    """A 10-week plan at 10/10 and a 1-week plan at 10/0: Required / Supply were 20 / 10 (each
    plan's own weeks) next to a shortfall of 1.0 (all ten weeks)."""
    def row(pid, week, supply):
        return {"plan_id": pid, "plan_name": f"P{pid}", "ba": "R", "sba": "S", "ch": "Voice", "site": "",
                "date": f"w{week}", "required_fte": 10.0, "supply_fte": supply}

    wf = workforce_preview([row(1, i, 10.0) for i in range(10)] + [row(2, 0, 0.0)], {})
    org = wf["org_hiring"]
    assert (org["required_fte"], org["supply_fte"], org["estimated_shortfall_fte"]) == (11.0, 10.0, 1.0)
    assert [b["required_fte"] for b in wf["scope_balance"]] == [10.0, 10.0]   # per team: its own weeks


def test_cross_skill_efficiency_of_zero_is_kept():
    def eff(**policy):
        return workforce_preview([], policy)["org_hiring"]["cross_skill_efficiency_pct"]

    assert eff(cross_skill_efficiency_pct=0) == 0.0
    assert [eff(), eff(cross_skill_efficiency_pct=None), eff(cross_skill_efficiency_pct="x")] == [85.0] * 3
