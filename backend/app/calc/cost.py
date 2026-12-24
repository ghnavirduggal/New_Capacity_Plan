"""Cost view of a plan: turn FTE into money.

Cost settings are effective-dated like the other settings and resolved for a
plan through four scopes (later ones override earlier ones):

    global                 tenant-wide defaults, reporting currency, conversion rates
    site|<Site>            a site's currency and costs (every business area)
    <BA>                   a business area
    <BA>|site|<Site>       a business area at one site

Rates (all in the plan's currency; FT = the plan's FT weekly hours):

    weekly cost per FTE  = loaded annual cost per FTE / 52
    daily cost per FTE   = weekly cost / the operation's working days per week, on each of
                           them (closed holidays are paid); 0 on the other days
    base hourly rate     = loaded annual cost per FTE / 52 / FT weekly hours
    overtime hourly rate = the overtime hourly rate if set, else base hourly rate x premium
    agency hourly rate   = agency cost per FTE-hour, or agency cost per FTE-week / FT weekly hours

Part-timers are already pro-rated: supply FTE weighs each person by weekly hours / FT hours.

Plan cost rows (each period = sum of its days, so day, week and month agree):

    Supply Cost        = sum over days of FTE in production x daily cost
    Overtime Cost      = overtime hours x overtime hourly rate
    Hiring Cost        = people hired (early drop-outs included) x cost per hire (on the
                         class start day) + FTE in training or nesting x daily cost
                         (trainee salary; drop-outs are not paid)
    Total Cost         = Supply + Overtime + Hiring
    Cost of FTE Gap    = sum over days of the week's gap max(FTE required - projected
                         supply, 0) x daily cost (netted within each week, so a month
                         is the sum of its weeks' days)
    Budgeted Cost      = budgeted FTE x daily cost x days (where a budget exists)
    Actual Cost        = actual FTE x daily cost x days (periods started)
    Actual vs Budget Cost = Actual Cost - Budgeted Cost
    Cost Saved by Deflection (only with a deflection initiative) = sum over days of the
                         week's FTE Saved by Deflection x daily cost (like the gap)
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from .util import monday, pct_float, r, settings_in_force, to_float

COST_ROWS = ["Supply Cost", "Overtime Cost", "Hiring Cost", "Total Cost", "Cost of FTE Gap",
             "Budgeted Cost", "Actual Cost", "Actual vs Budget Cost"]
# Extra row on plans with a deflection initiative: FTE saved x daily cost (like the gap).
SAVED_ROW = "Cost Saved by Deflection"
DEFAULT_REPORTING_CURRENCY = "GBP"
DEFAULT_OT_PREMIUM = 1.5
DEFAULT_MAX_OT_PCT = 10.0
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
CURRENCY_SYMBOLS = {"GBP": "£", "INR": "₹", "USD": "$", "EUR": "€"}

# key -> (min, max) for numeric settings
NUMERIC_KEYS: dict[str, tuple[float, float]] = {
    "annual_cost_per_fte": (0.0, 1e9),
    "overtime_hourly_rate": (0.0, 1e6),
    "overtime_premium": (1.0, 5.0),
    "cost_per_hire": (0.0, 1e8),
    "agency_cost_per_hour": (0.0, 1e6),
    "agency_cost_per_week": (0.0, 1e8),
    "max_overtime_pct": (0.0, 100.0),
    "agency_lead_weeks": (0.0, 52.0),
}
TENANT_ONLY_KEYS = {"reporting_currency", "fx_rates"}
# A scope that uses no third-party staff says so explicitly (RD9-4): a blank value inherits the
# organisation's agency rate, and 0 would price agency as free (the "cheapest" lever).
BOOL_KEYS = {"agency_available"}
ALLOWED_KEYS = set(NUMERIC_KEYS) | {"currency"} | TENANT_ONLY_KEYS | BOOL_KEYS


def validate_settings(settings: Any, tenant_wide: bool) -> tuple[dict, list[str]]:
    """Clean a cost-settings object. Returns (clean settings, list of reasons it is invalid)."""
    errors: list[str] = []
    if not isinstance(settings, dict):
        return {}, ["settings must be an object"]
    out: dict[str, Any] = {}
    for k in sorted(set(settings) - ALLOWED_KEYS):
        errors.append(f"unknown setting '{str(k)[:60]}'")
    for k, v in settings.items():
        if k not in ALLOWED_KEYS or v in (None, ""):
            continue
        if k in TENANT_ONLY_KEYS and not tenant_wide:
            errors.append(f"{k} can only be set on the organisation-wide (global) scope")
            continue
        if k in BOOL_KEYS:
            b = {"true": True, "false": False, "yes": True, "no": False}.get(str(v).strip().lower()) if not isinstance(v, bool) else v
            if b is None:
                errors.append(f"{k} must be true or false")
            else:
                out[k] = b
            continue
        if k in NUMERIC_KEYS:
            f = pct_float(v) if k == "max_overtime_pct" else to_float(v)
            lo, hi = NUMERIC_KEYS[k]
            if f is None or isinstance(v, bool):
                errors.append(f"{k} must be a number")
            elif k in ("agency_cost_per_hour", "agency_cost_per_week") and f == 0:
                errors.append(f"{k} cannot be 0: leave it blank, or untick \"Uses agency staff\" for a scope without agency")
            elif not lo <= f <= hi:
                errors.append(f"{k} must be between {lo:g} and {hi:g}")
            else:
                out[k] = int(f) if k == "agency_lead_weeks" else f
        elif k in ("currency", "reporting_currency"):
            code = str(v).strip().upper()
            if not CURRENCY_RE.match(code):
                errors.append(f"{k} must be a 3-letter currency code such as GBP or INR")
            else:
                out[k] = code
        elif k == "fx_rates":
            if not isinstance(v, dict) or len(v) > 50:
                errors.append("fx_rates must be an object of currency code -> rate (at most 50)")
                continue
            rates: dict[str, float] = {}
            for code, rate in v.items():
                c = str(code).strip().upper()
                f = to_float(rate)
                if not CURRENCY_RE.match(c):
                    errors.append(f"fx_rates: '{str(code)[:10]}' is not a 3-letter currency code")
                elif f is None or isinstance(rate, bool) or not 0 < f <= 1e6:
                    errors.append(f"fx_rates: the rate for {c} must be a positive number")
                else:
                    rates[c] = f
            out[k] = rates
    return out, errors


# ---------------------------------------------------------------------------
# Scopes and effective dating
# ---------------------------------------------------------------------------

def cost_scope_keys(plan: dict) -> list[str]:
    ba = str(plan.get("business_area") or "").strip()
    site = str(plan.get("site") or "").strip()
    keys = ["global"]
    if site:
        keys.append(f"site|{site}")
    if ba:
        keys.append(ba)
        if site:
            keys.append(f"{ba}|site|{site}")
    return keys


def scope_key_for(scope_type: str, ba: str = "", site: str = "") -> str | None:
    ba, site = ba.strip(), site.strip()
    if "|" in ba or "|" in site:
        return None
    if scope_type == "global":
        return "global"
    if scope_type == "site" and site:
        return f"site|{site}"
    if scope_type == "ba" and ba:
        return ba
    if scope_type == "ba_site" and ba and site:
        return f"{ba}|site|{site}"
    return None


def make_resolver(versions_by_key: dict[str, list[dict]], keys: list[str]) -> Callable[[dt.date], dict]:
    """f(date) -> merged cost settings effective on that date. As for the other settings,
    the organisation-wide baseline's first version also covers earlier dates; scoped
    versions apply strictly from their effective date."""
    ordered = {k: sorted((v for v in versions_by_key.get(k, []) if isinstance(v, dict)),
                         key=lambda v: str(v.get("effective_date") or "")) for k in keys}
    cache: dict[dt.date, dict] = {}

    def resolve(d: dt.date) -> dict:
        if d in cache:
            return cache[d]
        merged: dict[str, Any] = {}
        for k in keys:
            merged.update(settings_in_force(ordered[k], d, k == "global"))
        cache[d] = merged
        return merged

    return resolve


@dataclass
class CostConfig:
    """What the engine needs to price a plan. Built only for callers allowed to see costs."""
    settings_for: Callable[[dt.date], dict]
    as_of: dt.date = field(default_factory=dt.date.today)
    # Identity of settings_for (stored cost-setting versions), for calc.cache. None = not cacheable.
    fp: str | None = None

    def currency(self, start: dt.date) -> str:
        s = self.settings_for(start)
        return str(s.get("currency") or s.get("reporting_currency") or DEFAULT_REPORTING_CURRENCY)

    def reporting_currency(self) -> str:
        return str(self.settings_for(self.as_of).get("reporting_currency") or DEFAULT_REPORTING_CURRENCY)

    def fx(self, currency: str) -> float | None:
        """Value of 1 unit of ``currency`` in the reporting currency (rate effective today)."""
        rep = self.reporting_currency()
        if currency == rep:
            return 1.0
        rates = self.settings_for(self.as_of).get("fx_rates") or {}
        f = to_float(rates.get(currency)) if isinstance(rates, dict) else None
        return f if f and f > 0 else None


@dataclass
class Rates:
    weekly: float | None
    hourly: float | None
    overtime_hourly: float | None
    per_hire: float
    agency_hourly: float | None
    max_ot_pct: float
    agency_lead_weeks: int


def rates(s: dict, ft_hours: float) -> Rates:
    annual = to_float(s.get("annual_cost_per_fte"))
    ft = max(ft_hours, 1e-9)
    hourly = annual / 52.0 / ft if annual is not None else None
    ot = to_float(s.get("overtime_hourly_rate"))
    if ot is None and hourly is not None:
        ot = hourly * (to_float(s.get("overtime_premium")) or DEFAULT_OT_PREMIUM)
    ag = to_float(s.get("agency_cost_per_hour"))
    if ag is None and to_float(s.get("agency_cost_per_week")) is not None:
        ag = (to_float(s.get("agency_cost_per_week")) or 0.0) / ft
    if s.get("agency_available") is False or not ag:
        ag = None            # no agency at this scope (RD9-4); a stored 0 is not "free agency"
    max_ot = to_float(s.get("max_overtime_pct"))
    return Rates(weekly=annual / 52.0 if annual is not None else None, hourly=hourly, overtime_hourly=ot,
                 per_hire=to_float(s.get("cost_per_hire"), 0.0) or 0.0, agency_hourly=ag,
                 max_ot_pct=DEFAULT_MAX_OT_PCT if max_ot is None else max_ot,
                 agency_lead_weeks=int(to_float(s.get("agency_lead_weeks"), 0) or 0))


# ---------------------------------------------------------------------------
# Plan cost rows
# ---------------------------------------------------------------------------

@dataclass
class CostSeries:
    """Daily and period figures the engine hands over (see engine.compute)."""
    days: list[dt.date]
    period_of: Callable[[dt.date], str]
    week_of: Callable[[dt.date], dt.date]   # the first day of a day's week
    ids: list[str]
    ft_hours: float
    workdays: frozenset[int]                # the weekdays the operation works
    production: dict[dt.date, float]
    trainees: dict[dt.date, float]          # FTE in training or nesting
    hires: dict[dt.date, float]             # people starting training
    ot_hours: dict[dt.date, float]
    budget_fte: dict[str, float]
    actual_fte: dict[str, float | None]
    gap_week: dict[dt.date, float]   # max(required - supply, 0) per week (keyed by its first day)
    saved_week: dict[dt.date, float] | None = None  # FTE saved by deflection per week, likewise
    today: dt.date | None = None            # actual cost counts days up to and including today


def plan_cost(cfg: CostConfig, cs: CostSeries) -> dict:
    """Cost rows per period in the plan's currency, plus meta (currency, conversion)."""
    ids = cs.ids
    rate_day = {d: rates(cfg.settings_for(d), cs.ft_hours) for d in cs.days}
    priced = {p: False for p in ids}
    rate_sum = {p: 0.0 for p in ids}
    rate_to_date: dict[str, float] = {}      # only periods with a day up to today
    supply_c = {p: 0.0 for p in ids}
    ot_c = {p: 0.0 for p in ids}
    hire_c = {p: 0.0 for p in ids}
    gap_c = {p: 0.0 for p in ids}
    saved_c = {p: 0.0 for p in ids}
    for d in cs.days:
        p = cs.period_of(d)
        if p not in priced:
            continue
        rt = rate_day[d]
        if rt.weekly is None:
            continue
        daily = rt.weekly / len(cs.workdays) if d.weekday() in cs.workdays else 0.0
        priced[p] = True
        rate_sum[p] += daily
        if cs.today is None or d <= cs.today:
            rate_to_date[p] = rate_to_date.get(p, 0.0) + daily
        supply_c[p] += cs.production.get(d, 0.0) * daily
        ot_c[p] += cs.ot_hours.get(d, 0.0) * (rt.overtime_hourly or 0.0)
        hire_c[p] += cs.trainees.get(d, 0.0) * daily + cs.hires.get(d, 0.0) * rt.per_hire
        gap_c[p] += cs.gap_week.get(cs.week_of(d), 0.0) * daily
        if cs.saved_week is not None:
            saved_c[p] += cs.saved_week.get(cs.week_of(d), 0.0) * daily
    def only(vals: dict[str, float | None]) -> dict[str, float | None]:
        return {p: (vals.get(p) if priced[p] else None) for p in ids}

    total = {p: supply_c[p] + ot_c[p] + hire_c[p] for p in ids}
    budget = {p: (cs.budget_fte[p] * rate_sum[p]) if p in cs.budget_fte else None for p in ids}
    # Actual cost is a flow to date (RB10-2): the period in progress counts only the days up to
    # today, so day, week and month totals agree; its budget side is taken over the same days.
    # A period with no day up to today has no actual cost yet: blank, not 0 (review on #118).
    actual = {p: (cs.actual_fte[p] * rate_to_date[p]) if cs.actual_fte.get(p) is not None and p in rate_to_date else None
              for p in ids}
    var = {p: (actual[p] - cs.budget_fte[p] * rate_to_date[p]) if actual[p] is not None and p in cs.budget_fte else None
           for p in ids}
    data = {"Supply Cost": only(supply_c), "Overtime Cost": only(ot_c), "Hiring Cost": only(hire_c), "Total Cost": only(total),
            "Cost of FTE Gap": only(gap_c), "Budgeted Cost": only(budget), "Actual Cost": only(actual),
            "Actual vs Budget Cost": only(var)}
    metrics = list(COST_ROWS)
    total_keys = ["Supply Cost", "Overtime Cost", "Hiring Cost", "Total Cost", "Cost of FTE Gap"]
    if cs.saved_week is not None:
        # Only on plans with a deflection initiative (other plans keep their rows unchanged).
        data[SAVED_ROW] = only(saved_c)
        metrics.append(SAVED_ROW)
        total_keys.append(SAVED_ROW)
    rows = [{"metric": m, **{p: r(data[m].get(p), 2) for p in ids}} for m in metrics]
    start = cs.days[0] if cs.days else cfg.as_of
    cur = cfg.currency(start)
    configured = any(priced.values())
    totals = {m: r(sum(v for v in data[m].values() if v is not None), 2) if configured else None for m in total_keys}
    return {"rows": rows, "currency": cur, "symbol": CURRENCY_SYMBOLS.get(cur, ""), "configured": configured,
            "reporting_currency": cfg.reporting_currency(), "fx_to_reporting": cfg.fx(cur), "totals": totals}


def to_reporting(cost: dict | None) -> dict | None:
    """The plan's period totals converted to the reporting currency (None if no rate)."""
    if not cost or not cost.get("configured"):
        return None
    fx = cost.get("fx_to_reporting")
    if fx is None:
        return None
    out: dict[str, dict[str, float]] = {}
    for row in cost["rows"]:
        out[row["metric"]] = {k: v * fx for k, v in row.items() if k != "metric" and isinstance(v, (int, float))}
    return out


# ---------------------------------------------------------------------------
# Close the gap: hiring vs overtime vs agency vs a blend (analysis only)
# ---------------------------------------------------------------------------

def nearest_priced(rt: dict[str, Rates], weeks: list[str]) -> tuple[dict[str, float], list[str]]:
    """The weekly salary cost per FTE of every week, and the weeks that had none.

    A week without a price takes the one of the nearest priced week (the earlier one when two
    are equally near): a class is paid in every week, so an unpriced week is not a free one
    (decision, spec 0005). All 0 when no week is priced."""
    priced = [(dt.date.fromisoformat(w), rt[w].weekly) for w in weeks if rt[w].weekly is not None]
    out, filled = {}, []
    for w in weeks:
        value = rt[w].weekly
        if value is None and priced:
            d = dt.date.fromisoformat(w)
            value = min(priced, key=lambda p: (abs((p[0] - d).days), p[0]))[1]
            filled.append(w)
        out[w] = value or 0.0
    return out, filled


def close_gap(cfg: CostConfig, weeks: list[str], required: dict[str, float], supply: dict[str, float],
              ft_hours: float, today: dt.date, hiring: dict, training_weeks: int, nesting_weeks: int,
              planned_ot_hours: dict[str, float] | None = None, unmet_penalty: float | None = None,
              avail_hours: dict[str, float] | None = None) -> dict:
    """Cost of closing the plan's shortfall from this week on, four ways.

    ``unmet_penalty`` (plan currency per FTE-week; None = cover what can be covered) lets
    the blend leave a week short when every lever costs more than the penalty, so the
    business-area optimiser's "priced unmet" mode compares like with like.

    ``hiring`` is the hiring solver's output for the same weeks (classes, added FTE per
    week after attrition, too-soon weeks). Each option reports its cost, the FTE-weeks
    it covers and the weeks it cannot cover (fully) in time. Nothing is saved.

    Class sizes are starters (sized for throughput and post-production attrition); each
    class may carry ``trainee_fte_weeks`` (starters x training weeks + those who pass x
    nesting weeks) for the trainee salary. ``planned_ot_hours`` is the overtime the plan
    already has per week (included in ``supply``): the overtime cap covers both.
    """
    planned_ot_hours = planned_ot_hours or {}
    this_w = monday(today)
    idx = {w: i for i, w in enumerate(weeks)}
    future = [w for w in weeks if dt.date.fromisoformat(w) >= this_w]
    gap = {w: max(required.get(w, 0.0) - supply.get(w, 0.0), 0.0) for w in future}
    gap = {w: (g if g > 0.005 else 0.0) for w, g in gap.items()}
    rt = {w: rates(cfg.settings_for(dt.date.fromisoformat(w)), ft_hours) for w in weeks}
    cur = cfg.currency(dt.date.fromisoformat(weeks[0])) if weeks else cfg.reporting_currency()
    base = {"currency": cur, "symbol": CURRENCY_SYMBOLS.get(cur, ""), "reporting_currency": cfg.reporting_currency(),
            "fx_to_reporting": cfg.fx(cur), "from_week": this_w.isoformat(), "weeks": future,
            "gap_fte": {w: r(gap[w], 2) for w in future}, "gap_fte_weeks": r(sum(gap.values()), 2),
            "weeks_short": sum(1 for g in gap.values() if g > 0), "ft_weekly_hours": ft_hours}  # guard: forward (future weeks only)
    if not any(rt[w].weekly is not None for w in future):
        return {**base, "status": "not_configured",
                "reason": "No loaded cost per FTE is set for this plan's business area or site (Settings › Cost)."}
    if not base["weeks_short"]:
        return {**base, "status": "no_gap", "reason": "The plan has no shortfall from this week on.", "options": []}

    salary, filled = nearest_priced(rt, weeks)
    base["salary_filled_weeks"] = [w for w in filled if w in gap]

    # (a) hiring -----------------------------------------------------------------
    added = {w: hiring["added"][idx[w]] for w in future}
    hire_cov = {w: min(gap[w], added[w]) for w in future}
    lead = training_weeks + nesting_weeks
    one_off = salary_train = 0.0
    for c in hiring["classes"]:
        sw = c["start_week"]
        rs = rates(cfg.settings_for(dt.date.fromisoformat(sw)), ft_hours)
        one_off += c["grads_needed"] * rs.per_hire
        salary_train += to_float(c.get("trainee_fte_weeks"), c["grads_needed"] * lead) * salary.get(sw, rs.weekly or 0.0)
    # Production pay from the graduates paid each week (RB11-5): ``added`` is output, which also
    # counts nesting weeks (already paid above as trainee weeks) and leaves out the SDA ramp.
    paid_series = hiring.get("added_paid")
    paid = {w: paid_series[idx[w]] for w in future} if paid_series else added
    salary_prod = sum(paid[w] * salary[w] for w in future)
    hire_cost = one_off + salary_train + salary_prod
    hire_opt = _option("hiring", "Hire (new classes)", hire_cost, hire_cov, gap,
                       {"classes": hiring["classes"], "new_hires": sum(c["grads_needed"] for c in hiring["classes"]),
                        "expected_graduates": r(sum(to_float(c.get("expected_graduates"), c["grads_needed"]) or 0.0
                                                    for c in hiring["classes"]), 2),
                        "one_off_hiring_cost": r(one_off, 2), "training_and_nesting_salary": r(salary_train, 2),
                        "salary_in_production": r(salary_prod, 2), "lead_weeks": lead,
                        "note": "New hires stay on the payroll to the end of the plan, so their salary after the gap counts too."})

    # Overtime and agency are bought in WORKED hours: an FTE short in a week with a closed
    # holiday is the hours of its working days, not the full paid week (review RB5-9).
    # Salaried levers (hiring) keep paid hours.
    def ah(w: str) -> float:
        return (avail_hours or {}).get(w) or ft_hours

    # (b) overtime ---------------------------------------------------------------
    # Total overtime (already planned + suggested) stays within the maximum % of the
    # contracted (non-overtime) worked hours of the supply (review R2-12, RB5-9).
    ot_cap_h = {}
    for w in future:
        planned_h = max(planned_ot_hours.get(w, 0.0), 0.0)
        contracted_h = max(supply.get(w, 0.0) * ah(w) - planned_h, 0.0)
        cap_h = max(rt[w].max_ot_pct / 100.0 * contracted_h - planned_h, 0.0)
        # No overtime where it has no price, as in the optimiser: it is not free there.
        ot_cap_h[w] = cap_h if rt[w].overtime_hourly is not None else 0.0
    ot_h = {w: min(gap[w] * ah(w), ot_cap_h[w]) for w in future}
    ot_cost = sum(ot_h[w] * (rt[w].overtime_hourly or 0.0) for w in future)
    ot_opt = _option("overtime", "Overtime", ot_cost, {w: ot_h[w] / ah(w) for w in future}, gap,
                     {"hours": r(sum(ot_h.values()), 1), "max_overtime_pct": rt[future[0]].max_ot_pct,
                      "hourly_rate": r(rt[future[0]].overtime_hourly, 2),
                      "planned_overtime_hours": r(sum(max(planned_ot_hours.get(w, 0.0), 0.0) for w in future), 1),
                      "note": "Capped at the maximum overtime % of contracted supply hours each week, less overtime "
                              "already planned."})

    # (c) agency -----------------------------------------------------------------
    ag_ok = all(rt[w].agency_hourly is not None for w in future if gap[w] > 0)
    ag_from = {w: this_w + dt.timedelta(weeks=rt[w].agency_lead_weeks) for w in future}
    ag_cov = {w: (gap[w] if ag_ok and dt.date.fromisoformat(w) >= ag_from[w] else 0.0) for w in future}
    ag_cost = sum(ag_cov[w] * ah(w) * (rt[w].agency_hourly or 0.0) for w in future)
    ag_opt = _option("agency", "Agency / outsourced", ag_cost, ag_cov, gap,
                     {"hours": r(sum(ag_cov[w] * ah(w) for w in future), 1), "hourly_rate": r(rt[future[0]].agency_hourly, 2),
                      "lead_weeks": rt[future[0]].agency_lead_weeks})
    # A tenant (or site) that uses no third-party staff sets no agency rate: agency is then not
    # offered at all, rather than shown as an option that is never available. A rate set for
    # some weeks only keeps the option, marked unavailable, so the missing weeks are visible.
    agency_offered = any(rt[w].agency_hourly is not None for w in future)
    if not ag_ok:
        ag_opt.update({"available": False, "reason": "No agency rate is set for every short week (Settings › Cost)."})

    # (d) blend: hire if it is cheaper per FTE-week covered than the cheapest stop-gap,
    # then fill what is left each week with the cheaper of overtime (to its cap) and agency.
    # Each stop-gap's unit cost is the one of the first week that has a rate (no rate is not free).
    temp_unit = []
    if any(ot_h[w] > 0 and rt[w].overtime_hourly for w in future):     # none with a 0 cap
        temp_unit.append(("overtime", next(ah(w) * rt[w].overtime_hourly for w in future if rt[w].overtime_hourly is not None)))
    if ag_ok and agency_offered:
        temp_unit.append(("agency", next(ah(w) * rt[w].agency_hourly for w in future if rt[w].agency_hourly is not None)))
    temp_unit.sort(key=lambda t: t[1])
    hire_fw = sum(hire_cov.values())
    use_hire = hire_fw > 0 and (not temp_unit or hire_cost / hire_fw < temp_unit[0][1])
    if unmet_penalty is not None and hire_fw > 0 and hire_cost / hire_fw > unmet_penalty:
        use_hire = False
    parts = {"hiring": {"fte_weeks": 0.0, "cost": 0.0}, "overtime": {"fte_weeks": 0.0, "cost": 0.0},
             **({"agency": {"fte_weeks": 0.0, "cost": 0.0}} if agency_offered else {})}
    blend_cov = {w: 0.0 for w in future}
    if use_hire:
        parts["hiring"] = {"fte_weeks": hire_fw, "cost": hire_cost}
        blend_cov = dict(hire_cov)
    for w in future:
        left = gap[w] - blend_cov[w]
        week_rate = {"overtime": rt[w].overtime_hourly or 0.0, "agency": rt[w].agency_hourly or 0.0}
        for kind in sorted((k for k, _unit in temp_unit), key=lambda k: week_rate[k]):
            if left <= 1e-9:
                break
            rate = ah(w) * week_rate[kind]
            if unmet_penalty is not None and rate > unmet_penalty:
                continue   # leaving the week short is cheaper
            if kind == "overtime":
                take = min(left, ot_cap_h[w] / ah(w))
            else:
                take = left if dt.date.fromisoformat(w) >= ag_from[w] else 0.0
            cost = take * rate
            parts[kind]["fte_weeks"] += take
            parts[kind]["cost"] += cost
            blend_cov[w] += take
            left -= take
    blend_cost = sum(v["cost"] for v in parts.values())
    blend_opt = _option("blend", "Blend (cheapest mix)", blend_cost, blend_cov, gap,
                        {"parts": {k: {"fte_weeks": r(v["fte_weeks"], 2), "cost": r(v["cost"], 2)} for k, v in parts.items()},
                         "uses_hiring": use_hire,
                         "note": ("Hires where that is cheaper per FTE-week than the cheapest stop-gap, then fills each week "
                                  + ("with the cheaper of overtime (up to its cap) and agency." if agency_offered
                                     else "with overtime (up to its cap)."))})
    options = [hire_opt, ot_opt, *([ag_opt] if agency_offered else []), blend_opt]
    fx = cfg.fx(cur)
    for o in options:
        o["cost_reporting"] = r(o["cost"] * fx, 2) if fx is not None and o["cost"] is not None else None
    avail = [o for o in options if o.get("available", True) and o["fte_weeks_covered"] > 0]
    cheapest = min(avail, key=lambda o: o["cost"] / o["fte_weeks_covered"])["key"] if avail else None
    return {**base, "status": "ok", "options": options, "cheapest_per_fte_week": cheapest, "agency_offered": agency_offered}


def _option(key: str, label: str, cost: float, covered: dict[str, float], gap: dict[str, float], detail: dict) -> dict:
    cov = sum(covered.values())
    short = [w for w in gap if gap[w] - covered.get(w, 0.0) > 0.01]
    return {"key": key, "label": label, "available": True, "cost": r(cost, 2), "fte_weeks_covered": r(cov, 2),
            "fte_weeks_uncovered": r(max(sum(gap.values()) - cov, 0.0), 2),
            "cost_per_fte_week": r(cost / cov, 2) if cov > 1e-9 else None,
            "weeks_not_covered": short, "weeks_not_covered_count": len(short), "detail": detail}
