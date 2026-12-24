"""Alerts: computed on demand from the plans the caller can read (RLS).

Kinds
  shortfall        gross shortfall (required - supply) above the threshold, next 12 weeks
  budget_variance  projected supply off budget by more than the threshold %, next 12 weeks
  achievement      a new-hire class below the hiring-achievement threshold
  stale_demand     FTE demand missing, or running out within 4 weeks (FTE Demand plans)
  stale_shrinkage  no shrinkage uploaded for the plan within the stale-days threshold
  data_quality     the latest load of a dataset the caller can read was rejected (red) or
                   saved with data-quality warnings (amber); see app.dq

Thresholds come from Default Settings for each plan's own scope (site > BA/SBA/LOB >
location > global), so a team can be stricter than the organisation default.

Snooze is per person (stored on the user's own profile row, which only they can
update). Each alert carries a signature of its key numbers; a snoozed alert comes
back early if that signature changes, e.g. the shortfall grows.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException
from psycopg.types.json import Jsonb

from ..api_route import GuardedRoute
from ..scope import is_org_wide_key, name_key, name_set
from ..calc.cache import cached_compute as compute
from ..calc.loader import load_inputs, make_settings_resolver, plan_settings_keys
from ..calc.util import demand_runs_out, monday, to_date, to_float, week_name, week_shift
from ..db import Db, get_db
from ..calc.cache import Busy, TooMany
from .insights import _filtered_plans, _list

router = APIRouter(route_class=GuardedRoute)

DEFAULTS = {"alert_achievement_pct": 80.0, "alert_shortfall_fte": 5.0, "alert_stale_days": 14.0, "alert_budget_variance_pct": 10.0}
HORIZON_WEEKS = 12
REQ = ("FTE Required @ Forecast Volume", "FTE Required (#)", "Headcount Required With Shrinkage (#)")


def thresholds_for(db: Db, plan: dict | None, cache: dict | None = None) -> dict[str, float]:
    """Alert thresholds effective today for a plan's scope (or organisation-wide)."""
    keys = ["global"] if plan is None else plan_settings_keys(plan)
    ck = "|".join(keys)
    if cache is not None and ck in cache:
        return cache[ck]
    s = make_settings_resolver(db, keys)(dt.date.today())
    out = {k: float(to_float(s.get(k), v)) for k, v in DEFAULTS.items()}
    if cache is not None:
        cache[ck] = out
    return out


def _row(rows: list[dict], *names: str) -> dict[str, float]:
    for n in names:
        r = next((x for x in rows if x.get("metric") == n), None)
        if r:
            return {k: float(v) for k, v in r.items() if k != "metric" and isinstance(v, (int, float))}
    return {}


def _alert(kind: str, level: str, plan: dict, text: str, sig: Any, extra: str = "", **more: Any) -> dict:
    return {"id": f"{kind}:{plan['id']}{':' + extra if extra else ''}", "sig": str(sig), "kind": kind, "level": level,
            "plan_id": plan["id"], "plan_name": plan["plan_name"], "business_area": plan["business_area"], "text": text, **more}


def compute_alerts(db: Db, f: dict) -> list[dict]:
    from .hiring import cadence
    from .planning import dataflow_for

    today = dt.date.today()
    hi = monday(today) + dt.timedelta(weeks=HORIZON_WEEKS - 1)
    cache: dict = {}
    alerts: list[dict] = []
    plans = _filtered_plans(db, f)
    by_id = {p["id"]: p for p in plans}
    for p in plans:
        t = thresholds_for(db, p, cache)
        inp = load_inputs(db, p)
        flow = dataflow_for(db, p, inp)["sources"]
        dem, shr = flow["fte_demand"], flow["shrinkage"]
        if p["plan_type"] == "FTE Demand Based":
            dem_to = to_date(dem.get("covered_to"))
            if not dem.get("rows"):
                alerts.append(_alert("stale_demand", "red", p, f"{p['plan_name']}: no FTE demand uploaded", "none"))
            elif demand_runs_out(dem_to, to_date(p["end_week"]), today):
                alerts.append(_alert("stale_demand", "amber", p, f"{p['plan_name']}: FTE demand runs out on {dem_to.isoformat()}", dem_to))
        shr_to = to_date(shr.get("to")) if shr.get("to") else None
        if shr.get("all_uploaded_rows") and (not shr_to or shr_to < today - dt.timedelta(days=int(t["alert_stale_days"]))):
            alerts.append(_alert("stale_shrinkage", "amber", p,
                                 f"{p['plan_name']}: no shrinkage uploaded since {shr_to.isoformat()}"
                                 f" (older than {t['alert_stale_days']:g} days)" if shr_to
                                 else f"{p['plan_name']}: no shrinkage uploaded for this plan", shr_to or "never"))
        try:
            res = compute(inp, "week")
        except (Busy, TooMany):
            # Not "no alerts": the calculation did not run. Let the caller see 503/429 (with
            # Retry-After) so the bell keeps its last answer and tries again (review RC7-4: a busy
            # server used to make the bell report 0 alerts for 5 minutes).
            raise
        except Exception:  # noqa: BLE001 - a broken plan must not hide the other alerts
            continue
        req, sup = _row(res["upper"], *REQ), _row(res["upper"], "Projected Supply HC")
        shift = dt.timedelta(days=week_shift(p))
        first = week_name(today, shift.days)
        weeks = [w for w in sorted(req) if first.isoformat() <= w <= hi.isoformat()]
        # The first of equally short weeks: that is when the shortage starts.
        worst = max(((req[w] - sup.get(w, 0.0), w) for w in weeks), key=lambda x: round(x[0], 2), default=(0.0, ""))
        if worst[0] > t["alert_shortfall_fte"]:
            alerts.append(_alert("shortfall", "red", p, f"{p['plan_name']}: short by {worst[0]:.1f} FTE in week of {dt.date.fromisoformat(worst[1]) + shift}"
                                 f" (threshold {t['alert_shortfall_fte']:g})", round(worst[0]), value=round(worst[0], 2),
                                 threshold=t["alert_shortfall_fte"], week=worst[1]))
        budget = _row(res["tables"].get("bva", []), "Budgeted FTE (#)")
        # Projected supply against Budgeted FTE, as the alert says (review RB6-8): the
        # "FTE Over/Under vs Budgeted" row of a Volume plan compares the budget REQUIREMENT
        # (budget volume x AHT), so supply equal to the budget used to show as 75% above.
        pcts = [((sup[w] - budget[w]) / budget[w] * 100.0, w) for w in weeks if budget.get(w) and w in sup]
        if pcts:
            pct, wk = max(pcts, key=lambda x: abs(x[0]))
            if abs(pct) > t["alert_budget_variance_pct"]:
                side = "above" if pct > 0 else "below"
                alerts.append(_alert("budget_variance", "amber", p, f"{p['plan_name']}: projected supply {abs(pct):.0f}% {side} budget in week of {dt.date.fromisoformat(wk) + shift}"
                                     f" (threshold {t['alert_budget_variance_pct']:g}%)", round(pct / 5) * 5, value=round(pct, 1),
                                     threshold=t["alert_budget_variance_pct"], week=wk))
    hire = cadence(db, f)
    for c in hire["classes"]:
        p = by_id.get(c["plan_id"])
        if not p or c["rag"] != "red":
            continue
        t = thresholds_for(db, p, cache)
        alerts.append(_alert("achievement", "red", p, f"{c['plan_name']} / {c['class_reference']}: {c['achievement_pct'] or 0:.0f}% of"
                             f" {c['planned']:g} planned hires (below {t['alert_achievement_pct']:g}%)", round(c["achievement_pct"] or 0),
                             extra=c["class_reference"], value=c["achievement_pct"], threshold=t["alert_achievement_pct"]))
    alerts += data_quality_alerts(db, f)
    order = {"red": 0, "amber": 1}
    return sorted(alerts, key=lambda a: (order.get(a["level"], 2), a["plan_name"], a["kind"]))


_DQ_NOUNS = {"schema": "missing column", "types": "unreadable cell", "negative": "negative value", "duplicates": "duplicate row",
             "date_range": "date out of range", "gaps": "missing period", "stale": "stale data", "outlier": "unusual period",
             "reconcile": "total that does not reconcile", "huge": "very large volume", "clock_change": "repeated clock-change hour",
             "covered": "total already covered by detail", "business_area": "business area problem",
             "date_order": "unclear date order", "number_format": "unclear number format", "aht_unit": "handle time in the wrong unit"}


def _dq_count(issue: dict) -> str:
    n = issue.get("count") if isinstance(issue.get("count"), int) else 1
    noun = _DQ_NOUNS.get(str(issue.get("check")), "problem")
    if noun == "stale data":
        return noun
    first, rest = next(((w, noun[len(w):]) for w in ("total", "handle time") if noun.startswith(w)), (noun, ""))
    plural = f"{first}s{rest.replace(' does ', ' do ')}"
    return f"{n} {noun if n == 1 else plural}"


def data_quality_alerts(db: Db, f: dict) -> list[dict]:
    """Latest data-quality result per dataset/scope that is not clean (blocked = red,
    warnings = amber). The signature is the check time, so a new load re-raises a
    snoozed alert."""
    from ..dq import latest_status

    want = name_set(_list(f.get("ba")))
    out = []
    for d in latest_status(db):
        if d["status"] == "ok":
            continue
        org = is_org_wide_key(d["scope_key"])
        ba = "" if org else d["scope_key"].split("|", 1)[0]
        if want and ba and name_key(ba) not in want:
            continue
        where = "organisation" if org else d["scope_key"].replace("|", " › ")
        # Counts only: alerts (and the e-mails / Teams messages made from them) go to
        # people who may not see the rows, so they never quote a data-quality message.
        sev = "error" if d["status"] == "blocked" else "warning"
        first = "; ".join(_dq_count(i) for i in d["issues"] if i.get("severity") == sev)
        first = f"{first[0].upper()}{first[1:]}." if first else ""
        verb = "last load was rejected" if d["status"] == "blocked" else f"{d['warnings']} warning{'s' if d['warnings'] != 1 else ''}"
        out.append({"id": f"data_quality:{d['kind']}:{d['scope_key']}"[:200], "sig": str(d["checked_at"]), "kind": "data_quality",
                    "level": "red" if d["status"] == "blocked" else "amber", "plan_id": None, "plan_name": f"{d['label']} · {where}",
                    "business_area": ba, "text": f"{d['label']} ({where}): {verb}. {first}"[:400], "dataset_kind": d["kind"],
                    "scope_key": d["scope_key"]})
    return out


# ---------------------------------------------------------------------------- snooze (per person)

def _snoozes(db: Db) -> dict[str, dict]:
    row = db.one("SELECT profile FROM app.users WHERE id = app.current_user_id()") or {}
    prof = row.get("profile") if isinstance(row.get("profile"), dict) else {}
    snz = prof.get("alert_snoozes") if isinstance(prof.get("alert_snoozes"), dict) else {}
    today = dt.date.today().isoformat()
    return {k: v for k, v in snz.items() if isinstance(v, dict) and str(v.get("until", "")) >= today}


def _save_snoozes(db: Db, snz: dict[str, dict]) -> None:
    keep = dict(sorted(snz.items(), key=lambda kv: str(kv[1].get("until")))[-500:])
    db.run("UPDATE app.users SET profile = jsonb_set(COALESCE(profile, '{}'::jsonb), '{alert_snoozes}', %s, true)"
           " WHERE id = app.current_user_id()", (Jsonb(keep),))


def split_snoozed(db: Db, alerts: list[dict]) -> tuple[list[dict], list[dict]]:
    snz = _snoozes(db)
    active, snoozed = [], []
    for a in alerts:
        s = snz.get(a["id"])
        if s and s.get("sig") == a["sig"]:
            snoozed.append({**a, "snoozed_until": s.get("until")})
        else:
            active.append(a)
    return active, snoozed


@router.post("/api/alerts")
def list_alerts(payload: dict = Body(default={}), db: Db = Depends(get_db, scope="function")) -> dict:
    f = payload.get("filters") if isinstance(payload.get("filters"), dict) else {}
    active, snoozed = split_snoozed(db, compute_alerts(db, f))
    return {"alerts": active, "snoozed": snoozed, "org_defaults": thresholds_for(db, None)}


@router.post("/api/alerts/summary")
def alerts_summary(db: Db = Depends(get_db, scope="function")) -> dict:
    """Counts for the top-bar bell (all plans the caller can read)."""
    active, snoozed = split_snoozed(db, compute_alerts(db, {}))
    return {"count": len(active), "red": sum(1 for a in active if a["level"] == "red"),
            "amber": sum(1 for a in active if a["level"] == "amber"), "snoozed": len(snoozed), "top": active[:6]}


@router.post("/api/alerts/snooze")
def snooze(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    aid, sig = str(payload.get("id") or "")[:200], str(payload.get("sig") or "")[:100]
    if not aid or ":" not in aid:
        raise HTTPException(422, "id is required")
    try:
        raw = payload.get("days")
        days = int(7 if raw is None else raw)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(422, "days must be a whole number") from None
    if not 1 <= days <= 90:
        raise HTTPException(422, "days must be between 1 and 90")
    snz = _snoozes(db)
    until = (dt.date.today() + dt.timedelta(days=days)).isoformat()
    snz[aid] = {"sig": sig, "until": until}
    _save_snoozes(db, snz)
    return {"status": "snoozed", "id": aid, "until": until}


@router.post("/api/alerts/unsnooze")
def unsnooze(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    snz = _snoozes(db)
    snz.pop(str(payload.get("id") or ""), None)
    _save_snoozes(db, snz)
    return {"status": "active"}
