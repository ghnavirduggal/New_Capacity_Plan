"""Representative plans whose results are pinned (reviews RB11-8, RB12-9).

ENGINE_VERSION changes by itself when the engine's code changes (app/calc/version.py), so
stored snapshots are recalculated. These pins show a reviewer WHICH results a change moved:
one case per plan type and channel model, with the supply, override, holiday and tenure
paths. When a change is meant to move results, regenerate the pins and say why in the PR:

    .venv/bin/python -m tests.engine_golden --write
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sys
from pathlib import Path

from app.calc import engine
from app.calc.engine import PlanInputs, compute

FIXTURE = Path(__file__).parent / "fixtures" / "engine_golden.json"
TODAY = dt.date(2030, 1, 1)
MON = dt.date(2030, 1, 7)
W = [MON + dt.timedelta(weeks=i) for i in range(6)]
ST = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, "hours_per_fte": 8, "occupancy_cap_voice": 0.85,
      "util_bo": 0.85, "target_sl": 0.8, "sl_seconds": 20, "attrition_pct": 2}
ROSTER = ([{"brid": f"A{i}", "role": "Agent", "ftpt_status": "FT", "hire_date": "2020-01-01"} for i in range(18)]
          + [{"brid": f"P{i}", "role": "Agent", "ftpt_status": "PT", "hire_date": "2021-03-01"} for i in range(4)]
          + [{"brid": "T1", "role": "Team Leader", "ftpt_status": "FT", "hire_date": "2019-01-01"}])


def _plan(ptype: str, channel: str) -> dict:
    return {"plan_type": ptype, "start_week": W[0].isoformat(), "end_week": W[-1].isoformat(), "channel": channel,
            "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}


# A roster with support roles, an SME, a leaver and someone on leave (RB12-9: the first
# pins had agents only).
RICH_ROSTER = ROSTER + [
    {"brid": "S1", "role": "Trainer", "ftpt_status": "FT", "hire_date": "2019-05-01"},
    {"brid": "S2", "role": "Quality Analyst", "ftpt_status": "FT", "hire_date": "2019-05-01"},
    {"brid": "E1", "role": "SME", "ftpt_status": "FT", "hire_date": "2018-01-01"},
    {"brid": "X1", "role": "Agent", "ftpt_status": "FT", "hire_date": "2020-01-01",
     "terminate_date": (MON + dt.timedelta(days=9)).isoformat()},
    {"brid": "L1", "role": "Agent", "ftpt_status": "PT", "hire_date": "2020-01-01",
     "loa_date": (MON + dt.timedelta(days=15)).isoformat()},
]
BANDS = [{"from_months": 0, "to_months": 3, "rate_pct": 3, "basis": "weekly"},
         {"from_months": 3, "to_months": None, "rate_pct": 1, "basis": "weekly"}]
CLASS = {"class_reference": "G1", "grads_needed": 8, "emp_type": "full-time", "status": "confirmed",
         "training_start": W[0].isoformat(), "training_weeks": 1, "nesting_weeks": 2}
OVERRIDES = {"attr": {"Planned Attrition HC (#)": {W[2].isoformat(): 2}},
             "hc": {"Planned/Tactical HC (#)": {W[4].isoformat(): 30}},
             "shr": {"Planned Shrinkage %": {W[3].isoformat(): 35}}}


def cases() -> dict[str, tuple[PlanInputs, str]]:
    vol = [{"week": w.isoformat(), "volume": 4000 + 300 * i, "aht_sec": 320, "_grain": "week"} for i, w in enumerate(W)]
    days = [{"date": (MON + dt.timedelta(days=d)).isoformat(), "volume": 700 + 15 * d, "aht_sec": 300, "_grain": "day"}
            for d in range(42)]
    bo = [{"week": w.isoformat(), "items": 9000 + 200 * i, "sut_sec": 240, "_grain": "week"} for i, w in enumerate(W)]
    demand = [{"week": w.isoformat(), "productive_fte": 20 + i} for i, w in enumerate(W)]
    ivl = [{"date": (w + dt.timedelta(days=d)).isoformat(), "interval": f"{m // 60:02d}:{m % 60:02d}", "volume": 15,
            "aht_sec": 300, "_grain": "interval"}
           for i, w in enumerate(W[:2]) for d in range(5) for m in range(9 * 60, 13 * 60, 15 if i == 0 else 30)]
    s = lambda d: ST  # noqa: E731
    rich = {**ST, "queue_model_voice": "erlang_a", "patience_sec_voice": 120, "max_abandon_rate_voice": 0.05,
            "tenure_attrition_bands": BANDS, "planned_attrition_annual_pct": 12, "throughput_train_pct": 90,
            "nesting_productivity_pct": [50, 80]}
    ob_rows = [{"date": (MON + dt.timedelta(days=d)).isoformat(), "volume": 1000, "aht_sec": 300, "_grain": "day"}
               for d in range(42) if d % 7 < 5]
    ob = {**ST, "ob_capacity_model": "erlang", "ob_connect_rate": 0.5, "ob_attempt_sec": 30, "util_ob": 0.85,
          "ob_shrinkage_pct": 0.3}
    tat = {**ST, "bo_capacity_model": "tat_window", "bo_tat_days": 5, "bo_opening_backlog": 2000}
    month_rows = lambda col, v: [{"date": "2030-01-01", "_grain": "month", col: v},  # noqa: E731
                                 {"date": "2030-02-01", "_grain": "month", col: v * 1.1}]
    chat = {**ST, "chat_concurrency": 2}
    holidays = {MON + dt.timedelta(days=8)}
    open_hol = {MON + dt.timedelta(days=22)}
    return {
        "voice_week": (PlanInputs(plan=_plan("Volume Based", "Voice"), settings_for=s,
                                  timeseries={"voice_forecast": vol}, roster=ROSTER), "week"),
        "chat_day_month": (PlanInputs(plan=_plan("Volume Based", "Chat"), settings_for=s,
                                      timeseries={"chat_forecast": days}, roster=ROSTER), "month"),
        "back_office_week": (PlanInputs(plan=_plan("Volume Based", "Back Office"), settings_for=s,
                                        timeseries={"bo_forecast": bo}, roster=ROSTER), "week"),
        "fte_demand_week": (PlanInputs(plan=_plan("FTE Demand Based", "Back Office"), settings_for=s,
                                       demand_rows=demand, roster=ROSTER), "week"),
        # A budget on some weeks only, over a 15-minute interval forecast (RB11-1).
        "voice_interval_budget": (PlanInputs(plan=_plan("Volume Based", "Voice"), settings_for=s,
                                             timeseries={"voice_forecast": ivl}, roster=ROSTER,
                                             budget_rows=[{"week": W[1].isoformat(), "budget_volume": 900,
                                                           "budget_aht_sec": 300}]), "week"),
        # RB12-9: the paths the first five never reached.
        "voice_erlang_a_supply_week": (PlanInputs(plan=_plan("Volume Based", "Voice"), settings_for=lambda d: rich,
                                                  timeseries={"voice_forecast": vol}, roster=RICH_ROSTER,
                                                  classes=[CLASS], overrides=OVERRIDES, holidays=holidays | open_hol,
                                                  open_holidays=open_hol), "week"),
        "voice_erlang_a_supply_month": (PlanInputs(plan=_plan("Volume Based", "Voice"), settings_for=lambda d: rich,
                                                   timeseries={"voice_forecast": vol}, roster=RICH_ROSTER,
                                                   classes=[CLASS], overrides=OVERRIDES, holidays=holidays | open_hol,
                                                   open_holidays=open_hol), "month"),
        "chat_concurrency_day": (PlanInputs(plan=_plan("Volume Based", "Chat"), settings_for=lambda d: chat,
                                            timeseries={"chat_forecast": days}, roster=ROSTER, holidays=holidays),
                                 "day"),
        "outbound_erlang_week": (PlanInputs(plan=_plan("Volume Based", "Outbound"), settings_for=lambda d: ob,
                                            timeseries={"ob_forecast": ob_rows}, roster=ROSTER), "week"),
        "outbound_linear_week": (PlanInputs(plan=_plan("Volume Based", "Outbound"), settings_for=s,
                                            timeseries={"ob_forecast": ob_rows}, roster=ROSTER), "week"),
        "back_office_tat_backlog_week": (PlanInputs(plan=_plan("Volume Based", "Back Office"),
                                                    settings_for=lambda d: tat, timeseries={"bo_forecast": bo},
                                                    roster=ROSTER), "week"),
        "billable_hours_month": (PlanInputs(plan=_plan("Billable Hours Based", "Back Office"), settings_for=s,
                                            timeseries={"bo_forecast": month_rows("billable_hours", 1600)},
                                            roster=ROSTER), "month"),
        "fte_based_week": (PlanInputs(plan=_plan("FTE Based", "Back Office"), settings_for=s,
                                      timeseries={"bo_forecast": month_rows("billable_fte", 20)}, roster=ROSTER),
                           "week"),
        "fte_based_billable_txn_week": (PlanInputs(plan=_plan("FTE Based Billable Transaction", "Back Office"),
                                                   settings_for=s,
                                                   timeseries={"bo_forecast": month_rows("billable_txns", 30000)},
                                                   roster=ROSTER), "week"),
    }


def _round(v):
    if isinstance(v, float):
        return round(v, 4)
    if isinstance(v, dict):
        return {k: _round(x) for k, x in sorted(v.items())}
    if isinstance(v, list):
        return [_round(x) for x in v]
    return v


def digests() -> dict[str, str]:
    real_today = engine.TODAY
    engine.TODAY = lambda: TODAY
    try:
        out = {}
        for name, (inp, grain) in cases().items():
            res = compute(inp, grain=grain)
            body = json.dumps(_round({"upper": res["upper"], "tables": res["tables"],
                                      "warnings": (res.get("meta") or {}).get("warnings")}),
                              sort_keys=True, default=str)
            out[name] = hashlib.sha256(body.encode()).hexdigest()[:12]
        return out
    finally:
        engine.TODAY = real_today


if __name__ == "__main__" and "--write" in sys.argv:
    FIXTURE.write_text(json.dumps({"digests": digests()}, indent=2, sort_keys=True) + "\n")
    print("wrote", FIXTURE)
