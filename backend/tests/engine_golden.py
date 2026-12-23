"""Representative plans whose results are pinned to ENGINE_VERSION (review RB11-8).

Changing what the engine returns for the same inputs needs ENGINE_VERSION bumped (so stored
snapshots are recalculated) and the pinned results regenerated:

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
            body = json.dumps(_round({"upper": res["upper"], "tables": res["tables"]}), sort_keys=True, default=str)
            out[name] = hashlib.sha256(body.encode()).hexdigest()[:12]
        return out
    finally:
        engine.TODAY = real_today


if __name__ == "__main__" and "--write" in sys.argv:
    from app.routers.planning import ENGINE_VERSION

    FIXTURE.write_text(json.dumps({"engine_version": ENGINE_VERSION, "digests": digests()}, indent=2) + "\n")
    print("wrote", FIXTURE)
