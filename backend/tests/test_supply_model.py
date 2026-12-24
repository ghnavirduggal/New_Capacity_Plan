"""Supply-model upgrades: tenure attrition, leave/training calendar, hiring limits.

Every expected number is worked out by hand in the comments.
"""

import datetime as dt

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute
from app.calc.supply_model import (
    ExistingClass,
    HiringLimits,
    band_for,
    leave_year,
    parse_bands,
    solve_hiring,
    suggest_band_rates,
    validate_supply_settings,
)

MON = dt.date(2030, 1, 7)  # a Monday; "today" is Tue 1 Jan 2030
W = [MON + dt.timedelta(weeks=i) for i in range(30)]
iso = lambda d: d.isoformat()  # noqa: E731

BANDS = [
    {"from_months": 0, "to_months": 3, "rate_pct": 3, "basis": "weekly"},
    {"from_months": 3, "to_months": 6, "rate_pct": 1, "basis": "weekly"},
    {"from_months": 6, "to_months": 12, "rate_pct": 1, "basis": "weekly"},
    {"from_months": 12, "to_months": None, "rate_pct": 1, "basis": "weekly"},
]


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def plan(weeks=20, channel="Back Office", **kw):
    p = {"plan_type": "FTE Demand Based", "start_week": iso(MON), "end_week": iso(MON + dt.timedelta(weeks=weeks - 1)),
         "channel": channel, "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    p.update(kw)
    return p


def inputs(p, settings=None, **kw):
    s = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, **(settings or {})}
    return PlanInputs(plan=p, settings_for=lambda d: s, **kw)


def row(result, table, metric):
    rows = result["upper"] if table == "upper" else result["tables"][table]
    return next(r for r in rows if r["metric"] == metric)


def has_row(result, table, metric):
    return any(r["metric"] == metric for r in result["tables"][table])


def cls(n=20, **kw):
    c = {"class_reference": "C1", "grads_needed": n, "emp_type": "full-time", "status": "confirmed",
         "training_start": iso(MON), "training_end": iso(MON), "nesting_weeks": 0}
    c.update(kw)
    return c


# ---------------------------------------------------------------------------
# Tenure bands
# ---------------------------------------------------------------------------

def test_band_weeks_and_annual_conversion():
    bands = parse_bands(BANDS)
    # 3 months = 13 weeks: weeks 1–13 are 0–3 m, 14–26 are 3–6 m, 27–52 are 6–12 m, 53+ is 12+ m.
    assert [band_for(bands, k).label for k in (1, 13, 14, 26, 27, 52, 53, 400)] == [
        "0–3 m", "0–3 m", "3–6 m", "3–6 m", "6–12 m", "6–12 m", "12+ m", "12+ m"]
    # 156% a year ÷ 52 = 3% a week (same conversion as the flat annual setting).
    assert parse_bands([{"from_months": 0, "to_months": None, "rate_pct": 156, "basis": "annual"}])[0].weekly_pct == pytest.approx(3)
    # Bands without rates mean "not configured".
    assert parse_bands([{"from_months": 0, "to_months": 3}]) == []


def test_twenty_new_hires_three_pct_for_13_weeks_then_one_pct():
    """20 hires (class starts Mon W0, production from Tue W0, no nesting).

    Week k of tenure is eroded on Monday W_k: weeks 1–13 at 3%, then 1%.
      W1:  20 × 0.97      = 19.4         (0.6 leavers, band 0–3 m)
      W13: 20 × 0.97^13   = 20 × 0.672971 = 13.4594
      W14: 13.4594 × 0.99 = 13.3248      (0.1346 leavers, band 3–6 m)
      W15: × 0.99         = 13.1916
    """
    res = compute(inputs(plan(), {"tenure_attrition_bands": BANDS}, classes=[cls()]))
    sup = row(res, "upper", "Projected Supply HC")
    assert sup[iso(W[1])] == pytest.approx(19.4)
    assert sup[iso(W[13])] == pytest.approx(20 * 0.97 ** 13, abs=0.01)
    assert sup[iso(W[13])] == pytest.approx(13.46, abs=0.01)
    assert sup[iso(W[14])] == pytest.approx(20 * 0.97 ** 13 * 0.99, abs=0.01)
    assert sup[iso(W[15])] == pytest.approx(13.19, abs=0.01)
    assert row(res, "attr", "Leavers 0–3 m tenure (#)")[iso(W[1])] == pytest.approx(0.6)
    assert row(res, "attr", "Leavers 3–6 m tenure (#)")[iso(W[14])] == pytest.approx(0.13, abs=0.01)
    assert row(res, "attr", "Planned Attrition HC (#)")[iso(W[14])] == pytest.approx(0.13, abs=0.01)
    # Effective weekly % = leavers ÷ headcount before the week's attrition.
    assert row(res, "attr", "Planned Attrition %")[iso(W[1])] == pytest.approx(3)
    assert row(res, "attr", "Planned Attrition %")[iso(W[14])] == pytest.approx(1)
    # Headcount with and without attrition: 20 before, 13.46 after in W13.
    assert row(res, "attr", "HC Before Planned Attrition (#)")[iso(W[13])] == pytest.approx(20)
    assert row(res, "attr", "HC After Tenure Attrition (#)")[iso(W[13])] == pytest.approx(13.46, abs=0.01)
    assert res["meta"]["tenure_attrition"] is True


def test_tenure_attrition_starts_at_production():
    """Review R2-10: throughput covers losses in training and nesting; tenure-band
    attrition erodes from the production start (tenure still counted from the class
    start for the band). A class in training for 2 weeks keeps all 20 in training."""
    res = compute(inputs(plan(), {"tenure_attrition_bands": BANDS},
                         classes=[cls(training_end=None, training_weeks=2)]))
    assert row(res, "train", "In Training (#)")[iso(W[1])] == pytest.approx(20)
    flat = compute(inputs(plan(), {"planned_attrition_annual_pct": 156}, classes=[cls(training_end=None, training_weeks=2)]))
    assert row(flat, "train", "In Training (#)")[iso(W[1])] == pytest.approx(20)


def test_tenure_and_throughput_do_not_double_count():
    """Class of 20 starting Mon W0, 4 training weeks (W0–W3), no nesting, production from
    Mon W4; 80% training throughput; 0–3 m at 3%/week, then 1%/week.
      W4  = 20 × 0.8               = 16          (production start: not eroded)
      W5  = 16 × 0.97              = 15.52       (tenure week 5, band 0–3 m)
      W6  = 16 × 0.97²             = 15.0544     (red team saw 13.74 = 20 × 0.97^5 × 0.8)
      W13 = 16 × 0.97^9            = 12.1637
      W14 = 16 × 0.97^9 × 0.99     = 12.0421     (tenure week 14: band 3–6 m although only
                                                  10 weeks in production)"""
    c = cls(training_end=None, training_weeks=4)
    res = compute(inputs(plan(), {"tenure_attrition_bands": BANDS, "throughput_train_pct": 80}, classes=[c]))
    sup = row(res, "upper", "Projected Supply HC")
    assert row(res, "train", "In Training (#)")[iso(W[3])] == pytest.approx(20)
    assert sup[iso(W[4])] == pytest.approx(16)
    assert sup[iso(W[5])] == pytest.approx(15.52)
    assert sup[iso(W[6])] == pytest.approx(15.0544, abs=0.01)
    assert sup[iso(W[13])] == pytest.approx(16 * 0.97 ** 9, abs=0.01)
    assert sup[iso(W[14])] == pytest.approx(16 * 0.97 ** 9 * 0.99, abs=0.01)
    assert row(res, "attr", "Leavers 0–3 m tenure (#)")[iso(W[5])] == pytest.approx(0.48)
    assert row(res, "attr", "Leavers 0–3 m tenure (#)").get(iso(W[4])) in (None, 0, 0.0)


def test_roster_agents_by_hire_date():
    """Today is Tue 1 Jan 2030, so the first eroded Monday is W0 (7 Jan).

    A1 hired Mon 5 Nov 2029: W0 is tenure week 9 (63 days) → 3%; W4 is week 13 → 3%;
    W5 is week 14 → 1%.  W4 = 0.97^5 = 0.858734; W5 = 0.858734 × 0.99 = 0.850147.
    A2 has no hire date: treated as long-serving (12+ m, 1%): W0 = 0.99.
    """
    roster = [{"brid": "A1", "role": "Agent", "hire_date": "2029-11-05"}]
    res = compute(inputs(plan(), {"tenure_attrition_bands": BANDS}, roster=roster))
    sup = row(res, "upper", "Projected Supply HC")
    assert sup[iso(W[0])] == pytest.approx(0.97)
    assert sup[iso(W[4])] == pytest.approx(0.97 ** 5, abs=0.005)
    assert sup[iso(W[5])] == pytest.approx(0.97 ** 5 * 0.99, abs=0.005)
    res2 = compute(inputs(plan(), {"tenure_attrition_bands": BANDS}, roster=[{"brid": "A2", "role": "Agent"}]))
    assert row(res2, "upper", "Projected Supply HC")[iso(W[0])] == pytest.approx(0.99)
    assert row(res2, "attr", "Leavers 12+ m tenure (#)")[iso(W[0])] == pytest.approx(0.01)


def test_whatif_attrition_delta_adds_to_every_band():
    """+1 point: 0–3 m becomes 4%: W1 = 20 × 0.96 = 19.2."""
    res = compute(inputs(plan(), {"tenure_attrition_bands": BANDS}, classes=[cls()]), whatif={"attr_delta": 1})
    assert row(res, "upper", "Projected Supply HC")[iso(W[1])] == pytest.approx(19.2)


def test_typed_planned_attrition_overrides_bands_for_that_week():
    """Planner typed 10% for W1: W1 = 20 × 0.90 = 18; W2 back to the band: 18 × 0.97 = 17.46."""
    res = compute(inputs(plan(), {"tenure_attrition_bands": BANDS}, classes=[cls()],
                         overrides={"attr": {"Planned Attrition %": {iso(W[1]): 10}}}))
    sup = row(res, "upper", "Projected Supply HC")
    assert sup[iso(W[1])] == pytest.approx(18)
    assert sup[iso(W[2])] == pytest.approx(17.46)
    assert row(res, "attr", "Leavers at flat rate (#)")[iso(W[1])] == pytest.approx(2)


def test_no_bands_keeps_flat_attrition_numbers():
    """Without bands the flat model is unchanged: 52% a year = 1%/week from production on,
    and the extra rows are not shown."""
    roster = [{"brid": f"A{i}", "role": "Agent"} for i in range(10)]
    s = {"planned_attrition_annual_pct": 52}
    res = compute(inputs(plan(), s, roster=roster))
    assert row(res, "upper", "Projected Supply HC")[iso(W[1])] == pytest.approx(10 * 0.99 ** 2, abs=0.01)
    assert not has_row(res, "attr", "HC After Tenure Attrition (#)")
    assert res["meta"]["tenure_attrition"] is False
    same = compute(inputs(plan(), {**s, "tenure_attrition_bands": [{"from_months": 0, "to_months": None}]}, roster=roster))
    assert same["upper"] == res["upper"] and same["tables"]["attr"] == res["tables"]["attr"]


# ---------------------------------------------------------------------------
# Leave and training calendar
# ---------------------------------------------------------------------------

HOL = {dt.date(2030, 1, 1)}  # 2030 has 261 weekdays; with New Year's Day off, 260 working days.


def test_flat_leave_allowance_becomes_weekly_shrinkage():
    """26 days over 260 working days = 0.1 day per working day = 10% of a 5-day week.
    Planned shrinkage = 30% other + 10% leave = 40%: 10 productive FTE need 10 / 0.6."""
    s = {"leave_allowance_days": 26}
    res = compute(inputs(plan(), s, holidays=HOL, demand_rows=[{"week": iso(MON), "productive_fte": 10}]))
    assert row(res, "shr", "Planned Leave %")[iso(MON)] == pytest.approx(10)
    assert row(res, "shr", "Training %")[iso(MON)] == pytest.approx(0)
    assert row(res, "shr", "Other Shrinkage %")[iso(MON)] == pytest.approx(30)
    assert row(res, "shr", "Planned Shrinkage %")[iso(MON)] == pytest.approx(40)
    assert row(res, "upper", "FTE Required (#)")[iso(MON)] == pytest.approx(10 / 0.6, abs=0.01)
    ly = leave_year(s, MON, frozenset(range(5)), HOL)
    assert ly.placed == pytest.approx(26) and ly.unplaced == pytest.approx(0)


def test_blackout_peak_and_monthly_phasing():
    # Blackout on W0 (5 days): the 26 days spread over 255 days → W1 = 26/255 = 10.196%.
    s = {"leave_allowance_days": 26, "leave_blackout": [{"start": iso(MON), "end": iso(MON + dt.timedelta(days=6))}]}
    res = compute(inputs(plan(), s, holidays=HOL))
    assert row(res, "shr", "Planned Leave %")[iso(W[0])] == pytest.approx(0)
    assert row(res, "shr", "Planned Leave %")[iso(W[1])] == pytest.approx(2600 / 255, abs=0.01)
    # School-holiday peak ×2 on W1: weights 255 × 1 + 5 × 2 = 265; W1 = 2 × 26 / 265 = 19.62%.
    s = {"leave_allowance_days": 26, "leave_peaks": [{"start": iso(W[1]), "end": iso(W[1] + dt.timedelta(days=4)), "multiplier": 2}]}
    res = compute(inputs(plan(), s, holidays=HOL))
    assert row(res, "shr", "Planned Leave %")[iso(W[1])] == pytest.approx(5200 / 265, abs=0.01)
    # Monthly weights: January 2, other months 1. January has 22 working days (23 weekdays
    # less 1 Jan); weights 22 × 2 + 238 = 282; a January week: 2 × 26 / 282 = 18.44%.
    s = {"leave_allowance_days": 26, "leave_phasing_monthly": [2] + [1] * 11}
    res = compute(inputs(plan(), s, holidays=HOL))
    assert row(res, "shr", "Planned Leave %")[iso(W[1])] == pytest.approx(5200 / 282, abs=0.01)


def test_daily_cap_and_unplaceable_allowance_warn():
    # A 5% daily cap allows 0.05 × 260 = 13 days; 13 of the 26 cannot be placed.
    ly = leave_year({"leave_allowance_days": 26, "leave_max_daily_pct": 5}, MON, frozenset(range(5)), HOL)
    assert ly.placed == pytest.approx(13) and ly.unplaced == pytest.approx(13)
    assert "13.0 of 26" in ly.warnings[0]
    # Blackout over the whole year: nothing can be placed, and the plan says so.
    s = {"leave_allowance_days": 26, "leave_blackout": [{"start": "2030-01-01", "end": "2030-12-31"}]}
    res = compute(inputs(plan(), s, holidays=HOL))
    assert any("cannot be placed" in w for w in res["meta"]["warnings"])
    # With the cap the placed leave is 5% of every working day: a full week reads 5%.
    res = compute(inputs(plan(), {"leave_allowance_days": 26, "leave_max_daily_pct": 5}, holidays=HOL))
    assert row(res, "shr", "Planned Leave %")[iso(W[2])] == pytest.approx(5)


def test_training_events_add_training_shrinkage():
    """4 h per FTE per week for half the agents in W1: 4 × 0.5 / 40 = 5%.
    Wed–Fri of W2 only (3 of 5 working days): 4 × 0.5 × 3/5 / 40 = 3%."""
    s = {"training_events": [
        {"label": "Product launch", "start": iso(W[1]), "end": iso(W[1] + dt.timedelta(days=6)), "hours_per_week": 4, "share_pct": 50},
        {"label": "Compliance", "start": iso(W[2] + dt.timedelta(days=2)), "end": iso(W[2] + dt.timedelta(days=6)), "hours_per_week": 4, "share_pct": 50},
    ]}
    res = compute(inputs(plan(), s))
    tr = row(res, "shr", "Training %")
    assert tr[iso(W[0])] == pytest.approx(0)
    assert tr[iso(W[1])] == pytest.approx(5)
    assert tr[iso(W[2])] == pytest.approx(3)
    assert row(res, "shr", "Planned Shrinkage %")[iso(W[1])] == pytest.approx(35)


def test_no_calendar_keeps_flat_shrinkage_and_rows():
    res = compute(inputs(plan(), {}))
    assert not has_row(res, "shr", "Planned Leave %")
    assert row(res, "shr", "Planned Shrinkage %")[iso(MON)] == pytest.approx(30)
    assert res["meta"]["warnings"] == []


def test_settings_validation_reasons():
    assert validate_supply_settings({"tenure_attrition_bands": BANDS, "leave_allowance_days": 25}) == []
    errs = validate_supply_settings({
        "tenure_attrition_bands": [{"from_months": 0, "to_months": 3, "rate_pct": 3}, {"from_months": 4, "to_months": None, "rate_pct": 1}],
        "leave_allowance_days": 500, "leave_phasing_monthly": [1, 2],
        "training_events": [{"start": "2030-01-10", "end": "2030-01-01", "hours_per_week": 4}],
        "hiring_min_class_size": 20, "hiring_max_class_size": 10, "hiring_start_weekdays": [9],
    })
    text = " | ".join(errs)
    for part in ("must start where the previous band ends", "leave_allowance_days", "12 non-negative weights",
                 "end date is before the start date", "cannot be larger than", "weekday numbers"):
        assert part in text


# ---------------------------------------------------------------------------
# Hiring solver with limits (pure)
# ---------------------------------------------------------------------------

WEEKS = [iso(w) for w in W[:12]]
NO_ATTR = lambda _s, _p, _w: 1.0  # noqa: E731


def gap_at(week: int, fte: float, from_week_on: bool = True) -> list[float]:
    return [fte if (i >= week if from_week_on else i == week) else 0.0 for i in range(len(WEEKS))]


def run(limits: HiringLimits, short=None, keep=NO_ATTR, existing=None, tw=2, nw=2):
    return solve_hiring(WEEKS, short or gap_at(6, 10), W[0], tw, nw, limits, keep, existing)


def starts(out):
    return [(c["start_week"], c["grads_needed"]) for c in out["classes"]]


def test_solver_without_limits_matches_the_old_greedy_plan():
    # Gap of 10 from W6; lead 2 + 2 = 4 weeks → one class of 10 starting W2.
    out = run(HiringLimits())
    assert starts(out) == [(iso(W[2]), 10)]
    assert all(x == 0 for x in out["residual"]) and out["unclosed"] == []


def test_max_class_size_splits_classes():
    # Max 4 per class, starts allowed in the same week: 4 + 4 + 2 at W2.
    assert starts(run(HiringLimits(max_size=4))) == [(iso(W[2]), 4), (iso(W[2]), 4), (iso(W[2]), 2)]
    # One start per week (min gap 1): brought forward to W1 and W0.
    out = run(HiringLimits(max_size=4, min_gap_weeks=1))
    assert starts(out) == [(iso(W[2]), 4), (iso(W[1]), 4), (iso(W[0]), 2)]
    assert "brought forward 2 week(s)" in out["classes"][2]["notes"][0]


def test_trainer_capacity_never_exceeded_and_reported():
    # 6 trainees at a time, 2 training weeks: W2 takes 6 (in training W2–W3); W1 would
    # overlap W2 (full); W0 (training W0–W1) takes the other 4.
    out = run(HiringLimits(max_trainees=6))
    assert starts(out) == [(iso(W[2]), 6), (iso(W[0]), 4)]
    # Recruiting lead of 1 week: W0 is not possible, so W6–W7 stay 4 FTE short (every
    # start that could reach them overlaps the full W2 class); W8 is closed by a W4 class.
    out = run(HiringLimits(max_trainees=6, recruit_lead_weeks=1))
    assert starts(out) == [(iso(W[2]), 6), (iso(W[4]), 4)]
    assert out["residual"][6] == pytest.approx(4) and out["residual"][8] == pytest.approx(0)
    assert out["unclosed"] == [{"constraint": "trainer capacity", "weeks": [WEEKS[6], WEEKS[7]], "peak_gap_fte": 4.0,
                                "message": f"trainer capacity in weeks 8–9 ({WEEKS[6]} to {WEEKS[7]})"}]


def test_classroom_seats_and_existing_classes_count():
    # 8 seats, but an existing class of 5 is in training W2–W3: W2 has 3 seats left;
    # W1 (training W1–W2) then has none in W2; W0 (W0–W1) has 8 → 3 + 7.
    existing = [ExistingClass(W[2], [W[2], W[3]], 5)]
    out = run(HiringLimits(seats=8), existing=existing)
    assert starts(out) == [(iso(W[2]), 3), (iso(W[0]), 7)]
    out = run(HiringLimits(seats=8, recruit_lead_weeks=2), existing=existing)
    assert out["unclosed"][0]["constraint"] == "classroom seats"


def test_concurrent_classes_limit():
    # One class at a time: the second gap (W7, ideal start W3) would need another class while the
    # W2 class trains (W2–W3), so the W2 class grows instead: no extra class (owner decision, spec 0005).
    short = [0.0] * 6 + [10.0] + [15.0] * 5
    out = run(HiringLimits(max_classes=1), short=short)
    assert starts(out) == [(iso(W[2]), 15)]


def test_min_class_size_rounds_up_and_min_gap_between_starts():
    out = run(HiringLimits(min_size=5), short=gap_at(6, 2))
    assert starts(out) == [(iso(W[2]), 5)] and "minimum class size" in out["classes"][0]["notes"][0]
    # Existing class starts W2 and starts must be 3 weeks apart: W2, W1, W0 (for the W6
    # gap), W3 and W4 (W7, W8) are blocked; W5 is 3 weeks after W2 and closes W9 on.
    out = run(HiringLimits(min_gap_weeks=3), existing=[ExistingClass(W[2], [W[2], W[3]], 5)])
    assert starts(out) == [(iso(W[5]), 10)]
    assert out["unclosed"][0]["constraint"] == "minimum weeks between class starts"
    assert out["unclosed"][0]["weeks"] == WEEKS[6:9]


def test_recruiting_lead_time_blackout_and_start_weekday():
    # Earliest start W3 > ideal W2: W6 cannot be closed; a W3 class closes W7 on.
    out = run(HiringLimits(recruit_lead_weeks=3))
    assert starts(out) == [(iso(W[3]), 10)] and out["too_soon"] == [WEEKS[6]]
    assert out["unclosed"][0]["constraint"] == "recruiting lead time" and out["unclosed"][0]["weeks"] == [WEEKS[6]]
    # Starts on Wednesdays; W2's Wednesday is in a blackout, so the class moves to W1.
    lim = HiringLimits(start_weekdays=[2], blackouts=[(W[2], W[2] + dt.timedelta(days=6), "Peak")])
    out = run(lim)
    assert starts(out) == [(iso(W[1]), 10)]
    assert out["classes"][0]["start_date"] == iso(W[1] + dt.timedelta(days=2))


def test_tenure_attrition_grosses_up_the_class():
    """3% a week from the class start: after 4 weeks of training + nesting 0.97^4 = 0.885293
    remain, so 10 graduates need ceil(10 / 0.885293) = ceil(11.296) = 12 starters."""
    keep = lambda s, _p, w: 0.97 ** ((w - s).days // 7)  # noqa: E731
    out = run(HiringLimits(), short=gap_at(6, 10, from_week_on=False), keep=keep)
    assert starts(out) == [(iso(W[2]), 12)]


def test_hiring_limits_from_settings():
    lim = HiringLimits.of({"hiring_max_trainees": 30, "hiring_max_class_size": 15, "hiring_start_weekdays": [0, 2],
                           "hiring_blackout_weeks": [{"start": "2030-12-15", "end": "2031-01-04", "label": "Xmas"}]})
    assert lim.max_trainees == 30 and lim.max_size == 15 and lim.start_weekdays == [0, 2]
    assert lim.blackout(dt.date(2030, 12, 20)) == "Xmas" and lim.blackout(dt.date(2031, 1, 5)) is None
    assert HiringLimits.of({}).as_dict()["max_trainees"] is None


def test_suggested_band_rates():
    """4 leavers in 0–3 m over 52 weeks with 10 agents now in the band:
    exposure = 10 + 4/2 = 12; rate = (4/52)/12 = 0.641% a week."""
    today = dt.date.today()
    leavers = [(today - dt.timedelta(weeks=20), today - dt.timedelta(weeks=15))] * 4
    active = [today - dt.timedelta(weeks=5)] * 10
    rows = suggest_band_rates([{"from_months": 0, "to_months": 3}, {"from_months": 3, "to_months": None}], leavers, active, 52)
    assert rows[0]["suggested_weekly_pct"] == pytest.approx(4 / 52 / 12 * 100, abs=0.001)
    assert rows[1]["suggested_weekly_pct"] is None


def test_band_basis_ignores_case_when_saved():
    # 150% a year is allowed; "Annual" was held to the weekly limit of 100% (B03-9).
    def errs(basis, rate=150):
        return validate_supply_settings({"tenure_attrition_bands": [
            {"from_months": 0, "to_months": None, "rate_pct": rate, "basis": basis}]})
    assert errs("annual") == errs("Annual") == errs(" ANNUAL ") == []
    assert errs("Weekly", 50) == []
    assert errs("Weekly") and errs(None) and errs("yearly", 50)
