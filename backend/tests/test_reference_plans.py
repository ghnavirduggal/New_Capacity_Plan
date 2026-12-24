"""Spec 0008: three plans whose figures were worked out by hand, step by step, and agreed with the
product owner (December 2026). Expected values are the hand calculation, never the engine's output:
when one fails, the engine changed. Do not edit a figure here without the product owner."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine
from app.calc.cost import CostConfig, make_resolver
from app.calc.engine import PlanInputs, compute

THIS = dt.date(2030, 1, 21)     # a Monday; the plans see it as the current week
B = "Back Office"


def W(k: int) -> str:
    return (THIS + dt.timedelta(weeks=k)).isoformat()


def D(k: int) -> str:
    return (THIS + dt.timedelta(days=k)).isoformat()


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: THIS + dt.timedelta(days=3))


def _compute(channel, ptype, first, last, settings, grain="week", **more):
    plan = {"plan_type": ptype, "start_week": W(first), "end_week": W(last), "channel": channel, "ft_weekly_hours": 40,
            "pt_weekly_hours": 20, "business_area": "Reference", "sub_business_area": "Team"}
    res = compute(PlanInputs(plan=plan, settings_for=lambda d: settings, **more), grain)
    rows = {r["metric"]: [v for k, v in r.items() if k != "metric"] for t in (*res["tables"].values(), res["upper"]) for r in t}
    rows.update({r["metric"]: [v for k, v in r.items() if k != "metric"] for r in (res.get("cost") or {}).get("rows", [])})
    return rows


def _check(rows, expected):
    for metric, want in expected.items():
        assert rows[metric] == [None if v is None else pytest.approx(v, abs=0.0051) for v in want], metric


def _back_office(grain="week", shrinkage=({"ooo_pct": 15, "ino_pct": 5},)):
    items = [2240, 2400, 2560, 2240, 2720, 2880, 2560, 2240]
    roster = [{"brid": f"A{i}", "role": "Agent"} for i in range(9)] + [{"brid": "L", "role": "Agent", "terminate_date": D(9)}]
    roster += [{"brid": f"N{i}", "role": "Agent", "hire_date": D(0), "training_start": D(0), "training_end": D(4),
                "nesting_start": D(7), "nesting_end": D(20), "production_start": D(21)} for i in range(2)]
    return _compute(B, "Volume Based", -2, 5, {
        "bo_capacity_model": "linear", "util_bo": 0.8, "bo_shrinkage_pct": 0.3, "nesting_weeks": 2,
        "nesting_productivity_pct": [50, 75]}, grain, roster=roster,
        shrinkage_weekly=[{"week": W(-2), "program": "Reference", **s} for s in shrinkage],
        timeseries={"bo_forecast": [{"week": W(k - 2), "items": v, "sut_sec": 360} for k, v in enumerate(items)],
                    "bo_actual": [{"week": W(-2), "items": 2560, "sut_sec": 400}, {"week": W(-1), "items": 2300, "sut_sec": 380}]})


def test_back_office():
    """One person: 40 h x 80 % x (1 - 30 %) = 22.4 productive hours a week."""
    _check(_back_office(), {
        # items x 360 s / 3,600 / 22.4
        "FTE Required @ Forecast Volume": [10, 10.714, 11.429, 10, 12.143, 12.857, 11.429, 10],
        # week 1: 2,560 x 400 s = 284.44 h / (40 x 80 % x 80 %). Week 2: 242.78 h / 22.4, no shrinkage uploaded
        "FTE Required @ Actual Volume": [11.111, 10.838, None, None, None, None, None, None],
        "Overall Shrinkage %": [20, None, None, None, None, None, None, None],
        # the leaver works 2 of 5 days in week 4; two starters give 50 %, 75 %, then all
        "Projected Supply HC": [10, 10, 10, 10.4, 10.5, 11, 11, 11],
        "FTE Over/Under vs MTP": [0, -0.714, -1.429, 0.4, -1.643, -1.857, -0.429, 1],
        "FTE Over/Under vs Actual": [-1.111, -0.838, None, None, None, None, None, None],
        # week 1: 10 x 40 x 80 % x 80 % x 3,600 / 400 s; week 2: 10 x 22.4 x 3,600 / 380 s
        "Projected Handling Capacity (#)": [2304, 2122.105, 2240, 2329.6, 2352, 2464, 2464, 2464],
        # before + in - handled
        "Backlog (Items)": [256, 433.895, 753.895, 664.295, 1032.295, 1448.295, 1544.295, 1320.295],
    })


def test_voice():
    """Erlang C, 80 % in 20 s, 300 s calls: 20/60/100/140 calls a half hour need 6/14/21/28 agents, each on
    the phones 28 of 40 paid hours. 24 people put 16.8 on the phones."""
    calls = [{"date": D(7 * (w + 1) + d), "interval": f"{9 + i // 2:02d}:{i % 2 * 30:02d}", "volume": c, "aht_sec": 300}
             for w, c in enumerate((20, 60, 100, 140)) for d in range(5) for i in range(16)]
    _check(_compute("Voice", "Volume Based", 1, 4, {
        "interval_minutes": 30, "target_sl": 0.8, "sl_seconds": 20, "occupancy_cap_voice": 0.85, "shrinkage_pct": 0.3,
        "queue_model_voice": "erlang_c"}, roster=[{"brid": f"V{i}", "role": "Agent"} for i in range(24)],
        timeseries={"voice_forecast": calls}), {
        "FTE Required @ Forecast Volume": [8.571, 20, 30, 40],
        "Occupancy": [55.556, 71.429, 79.365, 83.333],
        "FTE Over/Under vs MTP": [15.429, 4, -6, -16],
        "Projected Service Level": [100, 97.682, 9.012, 0],
        "Projected Handling Capacity (#)": [6854.4] * 4,        # 16.8 x 40 h x 85 % x 3,600 / 300 s
    })


def test_fte_demand():
    """16 full-time, 6 half-time, one agent lent out Monday to Thursday of week 2; 2 team leaders."""
    roster = [{"brid": f"F{i}", "role": "Agent"} for i in range(16)] + [{"brid": f"P{i}", "role": "Agent", "ftpt_status": "PT"} for i in range(6)]
    roster += [{"brid": f"T{i}", "role": "Team Leader"} for i in range(2)]
    roster += [{"brid": "M", "role": "Agent", "biz_area": "Reference", "sub_biz_area": "Other", "old_biz_area": "Reference",
                "old_sub_biz_area": "Team", "transfer_date": D(14), "transfer_return_date": D(18)}]
    cost = CostConfig(make_resolver({"global": [{"effective_date": "2020-01-06", "settings": {"annual_cost_per_fte": 52000}}]}, ["global"]),
                      as_of=THIS)
    _check(_compute("Chat", "FTE Demand Based", 1, 6, {"chat_shrinkage_pct": 0.25, "shrinkage_pct": 0.25}, roster=roster, cost=cost,
                    demand_rows=[{"week": W(k + 1), "productive_fte": v} for k, v in enumerate((15, 15, 18, 18, 21, 21))]), {
        "FTE Required (#)": [20, 20, 24, 24, 28, 28],                    # / 75 %
        "Projected Supply HC": [20, 19.2, 20, 20, 20, 20],               # there 1 of 5 days
        "Projected Productive FTE (#)": [15, 14.4, 15, 15, 15, 15],
        "FTE Over/Under (#)": [0, -0.8, -4, -4, -8, -8],
        "Hiring Need (#)": [0, 0.8, 4, 4, 8, 8],
        "Actual TL/Agent Ratio": [10, 9.6, 10, 10, 10, 10],
        # 1,000 a week each; pay runs on every calendar day, so the lent agent costs 3 of 7 days
        "Supply Cost": [20000, 19428.57, 20000, 20000, 20000, 20000],
        "Cost of FTE Gap": [0, 800, 4000, 4000, 8000, 8000],
    })


# ------------------------------------------------------------------ the rules of spec 0008 at the edges

def test_an_overall_percentage_alone_reaches_the_plan():
    """It was accepted and shown on the Shrinkage page, and no plan used it."""
    alone, parts = _back_office(shrinkage=({"overall_pct": 20},)), _back_office()
    for metric in ("FTE Required @ Actual Volume", "Projected Handling Capacity (#)", "Backlog (Items)", "Overall Shrinkage %"):
        assert alone[metric] == parts[metric], metric
    assert alone["OOO Shrinkage %"][0] is None
    # With both parts, they say the whole, whatever overall % came with them.
    assert _back_office(shrinkage=({"overall_pct": 90, "ooo_pct": 15, "ino_pct": 5},)) == parts


def test_back_office_hours_after_absence_give_the_same_whole():
    """In-office hours over time-to-work hours: 15 of 100, then 5 of the 85 left, is 20 of 100."""
    for ttw in (85, 100):       # 100: a Voice-style file, with no absence taken off
        assert _back_office(shrinkage=({"base_hours": 100, "ttw_hours": ttw, "ooo_hours": 15, "ino_hours": 5},))["Overall Shrinkage %"][0] == 20


def test_the_page_and_the_plan_read_the_same_overall():
    from app.domain import merge_shrink_weekly, normalize_shrink_weekly
    base = {"week": W(-2), "program": "Retail", "sub_business_area": "Cards"}

    def whole(channel, **row):
        return normalize_shrink_weekly([{**base, "channel": channel, **row}])[0]["overall_pct"]
    for channel in ("Voice", "Chat", "Outbound", B):
        assert whole(channel, ooo_pct=15, ino_pct=5, overall_pct=19.25) == 20      # saved under the earlier rule
        assert whole(channel, base_hours=100, ooo_hours=15, ino_hours=5) == 20
        assert whole(channel, overall_pct=20) == 20 and whole(channel, ooo_pct=15) == 15
        assert whole(channel, ooo_pct=70, ino_pct=50) == 100
    assert whole(B, base_hours=100, ttw_hours=85, ooo_hours=15, ino_hours=5) == 20
    assert whole(B, base_hours=100, ttw_hours=100, ooo_hours=15, ino_hours=5) == 20    # a Voice-style file
    assert merge_shrink_weekly([{**base, "channel": "Voice", "overall_pct": 20}], [])[0]["overall_pct"] == 20


def test_days_weeks_and_months_agree_on_working_days():
    day, month = _back_office("day"), _back_office("month")
    supply = day["Projected Supply HC"]                                    # 7 January to 3 March
    january = [v for i, v in enumerate(supply[:25]) if i % 7 < 5]          # 7 to 31 January
    assert month["Projected Supply HC"][0] == pytest.approx(sum(january) / len(january), abs=0.01)
    assert month["Projected Handling Capacity (#)"][0] == pytest.approx(sum(day["Projected Handling Capacity (#)"][:25]), abs=0.05)


def test_a_completed_voice_week_can_handle_what_its_actual_shrinkage_and_aht_allow():
    rows = _compute("Voice", "Volume Based", -1, 0, {"shrinkage_pct": 0.3, "occupancy_cap_voice": 0.8, "daily_volume_sizing": "linear"},
                    roster=[{"brid": f"V{i}", "role": "Agent"} for i in range(10)],
                    shrinkage_weekly=[{"week": W(-1), "program": "Reference", "overall_pct": 20}],
                    timeseries={"voice_forecast": [{"week": W(k), "volume": 2240, "aht_sec": 360} for k in (-1, 0)],
                                "voice_actual": [{"week": W(-1), "volume": 2560, "aht_sec": 400}]})
    assert rows["Projected Handling Capacity (#)"] == [2304, 2240]        # 10 x 40 x 80 % x 80 % x 9; planned: 70 % and x 10
