"""Automation & self-service deflection: hand-checked engine numbers.

Worked example used throughout (also in Help): 10,000 voice calls a week, AHT 300 s,
occupancy cap 85%, shrinkage 30%, 40 h weeks; a chatbot from Monday 1 Apr 2030 with a
15% target reached linearly over 8 weeks; 30% of deflected calls become chats.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest

from app import baselines as bl
from app.calc import deflection as dfl
from app.calc import engine
from app.calc.cost import CostConfig
from app.calc.engine import PlanInputs, compute

START = dt.date(2030, 3, 25)           # plan start (a Monday)
APR1 = dt.date(2030, 4, 1)             # initiative start (a Monday)
W = [START + dt.timedelta(weeks=i) for i in range(12)]
iso = lambda d: d.isoformat()  # noqa: E731
# Worked examples use workload ÷ occupancy so the FTE arithmetic can be followed by hand; the
# queue-model sizing of weekly volume (RB5-7) is tested in test_queue_sizing.py.
SETTINGS = {"shrinkage_pct": 0.3, "chat_shrinkage_pct": 0.3, "occupancy_cap_voice": 0.85, "util_chat": 0.85,
            "chat_concurrency": 1.5, "daily_volume_sizing": "linear"}
BOT = {"id": "bot1", "name": "Chatbot phase 1", "channel": "Voice", "start_date": "2030-04-01", "target_pct": 15,
       "ramp_weeks": 8, "ramp_shape": "linear", "shift_channel": "Chat", "shift_pct": 30}


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def plan(ptype="Volume Based", channel="Voice", weeks=12, **kw):
    p = {"plan_type": ptype, "start_week": iso(START), "end_week": iso(START + dt.timedelta(weeks=weeks - 1)),
         "channel": channel, "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    p.update(kw)
    return p


def voice_rows(vol=10000, aht=300):
    return [{"week": iso(w), "volume": vol, "aht_sec": aht} for w in W]


def inputs(p, **kw):
    return PlanInputs(plan=p, settings_for=lambda d: SETTINGS, **kw)


def row(res, table, metric):
    rows = res["upper"] if table == "upper" else res["tables"][table]
    return next(r for r in rows if r["metric"] == metric)


def metrics(res, table="fw"):
    return [r["metric"] for r in (res["upper"] if table == "upper" else res["tables"][table])]


# ---- ramp and combination maths ------------------------------------------------

def test_linear_and_s_curve_ramp_hand_checked():
    lin = dict(BOT)
    assert dfl.rate_on(lin, APR1 - dt.timedelta(days=1)) == 0.0                     # before the start
    assert dfl.rate_on(lin, APR1) == 0.0                                            # t = 0
    assert dfl.rate_on(lin, APR1 + dt.timedelta(days=28)) == pytest.approx(0.075)   # t = 28/56 = 0.5 -> 15% x 0.5
    assert dfl.rate_on(lin, APR1 + dt.timedelta(days=56)) == pytest.approx(0.15)    # fully ramped
    assert dfl.rate_on(lin, APR1 + dt.timedelta(days=400)) == pytest.approx(0.15)
    s = {**BOT, "ramp_shape": "s_curve"}
    # t = 14/56 = 0.25: 3t² − 2t³ = 0.1875 − 0.03125 = 0.15625 -> 15% x 0.15625 = 2.34375%
    assert dfl.rate_on(s, APR1 + dt.timedelta(days=14)) == pytest.approx(0.0234375)
    assert dfl.rate_on(s, APR1 + dt.timedelta(days=28)) == pytest.approx(0.075)     # symmetric: 0.5 at t = 0.5
    ended = {**BOT, "ramp_weeks": 0, "end_date": "2030-05-31"}
    assert dfl.rate_on(ended, dt.date(2030, 5, 31)) == pytest.approx(0.15)
    assert dfl.rate_on(ended, dt.date(2030, 6, 1)) == 0.0                           # after the end date
    # What-if: target 15 − 5 points = 10% (ramp kept: half way = 5%); clamped at 0 and 100.
    assert dfl.rate_on(lin, APR1 + dt.timedelta(days=28), -5) == pytest.approx(0.05)
    assert dfl.rate_on(lin, APR1 + dt.timedelta(days=60), -50) == 0.0
    assert dfl.rate_on(lin, APR1 + dt.timedelta(days=60), 200) == pytest.approx(1.0)


def test_multiplicative_combination_and_attribution():
    # 20% and 10%: 1 − 0.8 × 0.9 = 0.28 (not 0.30); shares 0.28 × 2/3 and 0.28 × 1/3.
    assert dfl.combine([0.2, 0.1]) == pytest.approx(0.28)
    assert dfl.attribute([0.2, 0.1]) == pytest.approx([0.28 * 2 / 3, 0.28 / 3])
    assert dfl.combine([]) == 0.0 and dfl.attribute([0.0, 0.0]) == [0.0, 0.0]
    a = {**BOT, "id": "a", "target_pct": 20, "ramp_weeks": 0, "shift_channel": "", "shift_pct": 0}
    b = {**a, "id": "b", "target_pct": 10}
    res = compute(inputs(plan(), timeseries={"voice_forecast": voice_rows()}, deflection=[a, b]))
    assert row(res, "fw", "Deflected Volume (#)")[iso(W[2])] == pytest.approx(2800)   # 28% of 10,000
    assert row(res, "fw", "Deflection %")[iso(W[2])] == pytest.approx(28)


def test_validation_reasons():
    init, errors = dfl.validate({"name": "", "business_area": "", "channel": "Fax", "start_date": "x", "target_pct": 120,
                                 "ramp_shape": "zigzag", "shift_channel": "Fax"})
    text = " ".join(errors)
    for bit in ("Name", "Business area", "Channel", "Start date", "Target deflection %", "Ramp shape", "Shift channel"):
        assert bit in text
    ok, errors = dfl.validate({"name": "Bot", "business_area": "Retail", "channel": "voice", "start_date": "2030-04-01",
                               "target_pct": "15", "ramp_weeks": 8, "ramp_shape": "S-curve", "shift_channel": "chat",
                               "shift_pct": 30})
    assert errors == [] and ok["channel"] == "Voice" and ok["shift_channel"] == "Chat" and ok["ramp_shape"] == "s_curve"
    _, errors = dfl.validate({**ok, "shift_channel": "Voice"})
    assert any("differ" in e for e in errors)
    _, errors = dfl.validate({**ok, "end_date": "2030-03-01"})
    assert any("End date" in e for e in errors)


def test_percent_text_is_read_as_whole_percent():
    # "20%" was saved as 0.2, a 0.2 % target.
    init, errors = dfl.validate({"name": "Bot", "business_area": "Retail", "channel": "Voice", "start_date": "2030-04-01",
                                 "target_pct": "20%", "ramp_weeks": 8, "shift_channel": "Chat", "shift_pct": "30%"})
    assert errors == [] and init["target_pct"] == 20 and init["shift_pct"] == 30


# ---- the worked example -------------------------------------------------------------

def test_worked_example_ramp_volume_and_fte_saved():
    res = compute(inputs(plan(), timeseries={"voice_forecast": voice_rows()}, deflection=[BOT]))
    gross, cut, net = (row(res, "fw", m) for m in ("Gross Forecast Volume", "Deflected Volume (#)", "Net Forecast Volume"))
    # Week of 25 Mar: before the start -> nothing deflected.
    assert cut[iso(W[0])] == 0 and gross[iso(W[0])] == 10000
    # Week of 1 Apr: 2,000 calls a day; rate on day k = 15% x k/56 (k = 0..4):
    # 2,000 x 0.15 x (0+1+2+3+4)/56 = 300 x 10/56 = 53.57
    assert cut[iso(W[1])] == pytest.approx(300 * 10 / 56, abs=0.01)
    # Week of 20 May (days 49-53): 300 x 255/56 = 1,366.07
    assert cut[iso(W[8])] == pytest.approx(300 * 255 / 56, abs=0.01)
    # Fully ramped from 27 May (day 56): 15% of 10,000.
    assert cut[iso(W[9])] == pytest.approx(1500) and net[iso(W[9])] == pytest.approx(8500)
    assert row(res, "fw", "Forecast")[iso(W[9])] == pytest.approx(8500)          # the requirement uses net
    # FTE saved (linear weekly model): 1,500 x 300 s / 3600 / 0.85 / (1 − 0.3) / 40 h = 5.252
    saved = row(res, "upper", "FTE Saved by Deflection")
    assert saved[iso(W[9])] == pytest.approx(1500 * 300 / 3600 / 0.85 / 0.7 / 40, abs=0.01)
    req = row(res, "upper", "FTE Required @ Forecast Volume")
    assert req[iso(W[0])] - req[iso(W[9])] == pytest.approx(saved[iso(W[9])], abs=0.02)
    assert metrics(res, "upper").index("FTE Saved by Deflection") == 1
    assert metrics(res)[:6] == ["Forecast", "Gross Forecast Volume", "Deflected Volume (#)", "Net Forecast Volume",
                                "Deflection %", "Tactical Forecast"]


def test_channel_shift_into_another_plan_uses_that_channels_aht():
    chat_rows = [{"week": iso(w), "volume": 2000, "aht_sec": 600} for w in W]
    res = compute(inputs(plan(channel="Chat"), timeseries={"chat_forecast": chat_rows}, deflection=[BOT],
                         shift_rows={"Voice": voice_rows()}))
    shift = row(res, "fw", "Channel Shift In (#)")
    # 30% of the 1,500 deflected calls once ramped = 450 chats; week 1: 30% x 53.57 = 16.07.
    assert shift[iso(W[9])] == pytest.approx(450) and shift[iso(W[1])] == pytest.approx(0.3 * 300 * 10 / 56, abs=0.01)
    assert row(res, "fw", "Forecast")[iso(W[9])] == pytest.approx(2450)
    assert row(res, "fw", "Forecast AHT/SUT")[iso(W[9])] == pytest.approx(600)     # the chat channel's own AHT
    # Added work: 450 x 600 s / 1.5 concurrency / 3600 / 0.85 / 0.7 / 40 = 2.10 FTE (negative saving).
    saved = row(res, "upper", "FTE Saved by Deflection")[iso(W[9])]
    assert saved == pytest.approx(-450 * 400 / 3600 / 0.85 / 0.7 / 40, abs=0.01)
    # A given handling time in the new channel is volume-weighted in: (2000 x 600 + 450 x 420) / 2450.
    res2 = compute(inputs(plan(channel="Chat"), timeseries={"chat_forecast": chat_rows},
                          deflection=[{**BOT, "shift_aht_sec": 420}], shift_rows={"Voice": voice_rows()}))
    assert row(res2, "fw", "Forecast AHT/SUT")[iso(W[9])] == pytest.approx((2000 * 600 + 450 * 420) / 2450, abs=0.01)
    # No chat forecast at all: the shifted chats arrive as day rows at the default handling time.
    res3 = compute(inputs(plan(channel="Chat"), deflection=[BOT], shift_rows={"Voice": voice_rows()}))
    assert row(res3, "fw", "Forecast")[iso(W[9])] == pytest.approx(450)


def test_blended_plan_nets_shift_within_the_plan():
    """Voice + Chat in one plan: the saving is net of the chats the bot creates."""
    chat_rows = [{"week": iso(w), "volume": 2000, "aht_sec": 600} for w in W]
    ts = {"voice_forecast": voice_rows(), "chat_forecast": chat_rows}
    res = compute(inputs(plan(channel="Voice, Chat"), timeseries=ts, deflection=[BOT], shift_rows={"Voice": voice_rows()}))
    saved = row(res, "upper", "FTE Saved by Deflection")[iso(W[9])]
    assert saved == pytest.approx(1500 * 300 / 3600 / 0.85 / 0.7 / 40 - 450 * 400 / 3600 / 0.85 / 0.7 / 40, abs=0.02)


def test_grain_consistency_day_week_month():
    inp = inputs(plan(), timeseries={"voice_forecast": voice_rows()}, deflection=[BOT])
    wk, day, mon = compute(inp, "week"), compute(inp, "day"), compute(inp, "month")
    cut_d, cut_w, cut_m = (row(r, "fw", "Deflected Volume (#)") for r in (day, wk, mon))
    sav_d, sav_w, sav_m = (row(r, "upper", "FTE Saved by Deflection") for r in (day, wk, mon))
    for w in W:
        days = [iso(w + dt.timedelta(days=i)) for i in range(7)]
        assert sum(cut_d[d] for d in days) == pytest.approx(cut_w[iso(w)], abs=0.05)
        # FTE is hours / paid hours: week (40 h) = sum of day FTE x 8 h / 40 h.
        assert sum(sav_d[d] * 8 for d in days) / 40 == pytest.approx(sav_w[iso(w)], abs=0.02)
    for m in mon["meta"]["periods"]:
        days = [d for d in cut_d if d[:7] == m[:7]]
        assert sum(cut_d[d] for d in days) == pytest.approx(cut_m[m], abs=0.05)
        workdays = sum(1 for d in days if dt.date.fromisoformat(d).weekday() < 5)
        assert sum(sav_d[d] * 8 for d in days) / (8 * workdays) == pytest.approx(sav_m[m], abs=0.02)


def test_interval_grain_deflects_each_interval():
    rows = [{"date": iso(dt.date(2030, 6, 3)), "interval": f"{h:02d}:00", "volume": 100, "aht_sec": 300} for h in range(9, 17)]
    inp = inputs(plan(), timeseries={"voice_forecast": rows}, deflection=[BOT])
    res = compute(inp, "interval", interval_date="2030-06-03")
    assert row(res, "fw", "Deflected Volume (#)")["09:00"] == pytest.approx(15)    # 15% of 100 (fully ramped)
    assert row(res, "fw", "Forecast")["09:00"] == pytest.approx(85)
    assert row(res, "upper", "FTE Saved by Deflection")["09:00"] > 0
    # Day view of the same interval data sums the intervals: 8 x 15 = 120.
    assert row(compute(inp, "day"), "fw", "Deflected Volume (#)")["2030-06-03"] == pytest.approx(120)


def test_past_periods_and_actuals_are_never_deflected(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: W[5] + dt.timedelta(days=2))     # Wednesday of the 6th week
    actual = [{"week": iso(w), "volume": 9000, "aht_sec": 300} for w in W]
    inp = inputs(plan(), timeseries={"voice_forecast": voice_rows(), "voice_actual": actual}, deflection=[BOT])
    res = compute(inp)
    cut = row(res, "fw", "Deflected Volume (#)")
    assert all(cut[iso(w)] == 0 for w in W[:5])                    # weeks before the current week untouched
    assert cut[iso(W[5])] > 0                                       # the current week counts (like the what-ifs)
    base = compute(inputs(plan(), timeseries={"voice_forecast": voice_rows(), "voice_actual": actual}))
    assert row(res, "fw", "Actual Volume") == row(base, "fw", "Actual Volume")
    assert row(res, "upper", "FTE Required @ Actual Volume") == row(base, "upper", "FTE Required @ Actual Volume")


def test_whatif_dial_tests_a_lower_target():
    inp = inputs(plan(), timeseries={"voice_forecast": voice_rows()}, deflection=[BOT])
    res = compute(inp, whatif={"deflection_delta": -5})                  # "what if the bot only reaches 10%"
    assert row(res, "fw", "Deflected Volume (#)")[iso(W[9])] == pytest.approx(1000)
    # With no initiative the dial changes nothing at all.
    plain = inputs(plan(), timeseries={"voice_forecast": voice_rows()})
    assert json.dumps(compute(plain, whatif={"deflection_delta": 20})) == json.dumps(compute(plain, whatif={}))


def test_fte_demand_and_billable_plans():
    # FTE Demand: 10 productive FTE a week, 20% from the start, no ramp -> 8 productive FTE.
    p = plan("FTE Demand Based", channel="Back Office", weeks=4)
    init = {"id": "x", "channel": "Back Office", "start_date": iso(START), "target_pct": 20, "ramp_weeks": 0}
    res = compute(PlanInputs(plan=p, settings_for=lambda d: {"bo_shrinkage_pct": 0.3},
                             demand_rows=[{"week": iso(w), "productive_fte": 10} for w in W[:4]], deflection=[init]))
    assert row(res, "upper", "Productive FTE Required (#)")[iso(W[1])] == pytest.approx(8)
    assert row(res, "upper", "FTE Saved by Deflection")[iso(W[1])] == pytest.approx(2 / 0.7, abs=0.01)
    assert row(res, "fw", "Gross FTE Demand (#)")[iso(W[1])] == pytest.approx(10 / 0.7, abs=0.01)
    assert row(res, "fw", "Deflected FTE Demand (#)")[iso(W[1])] == pytest.approx(2 / 0.7, abs=0.01)
    # Transactions: 1,000 txns x 360 s / 85% efficiency, 20% deflected -> 800 txns' work.
    pt = plan("FTE Based Billable Transaction", channel="Back Office", weeks=4)
    ov = {"fw": {"Billable Txns": {iso(w): 1000 for w in W[:4]}, "AHT/SUT": {iso(w): 360 for w in W[:4]}}}
    res = compute(PlanInputs(plan=pt, settings_for=lambda d: {"bo_shrinkage_pct": 0.3}, overrides=ov, deflection=[init]))
    assert row(res, "fw", "Deflected Volume (#)")[iso(W[1])] == pytest.approx(200)
    # 800 x 360 / 3600 / 0.85 / 0.7 / 40 = 3.361 FTE
    assert row(res, "upper", "FTE Required (#)")[iso(W[1])] == pytest.approx(800 * 0.1 / 0.85 / 0.7 / 40, abs=0.01)


def test_cost_saved_row_like_the_gap():
    # 36,400 a year = 100 a day; the week's FTE saved x 100 on each of its 7 days.
    cfg = CostConfig(lambda d: {"annual_cost_per_fte": 36400, "currency": "GBP"})
    res = compute(inputs(plan(), timeseries={"voice_forecast": voice_rows()}, deflection=[BOT], cost=cfg))
    saved = row(res, "upper", "FTE Saved by Deflection")[iso(W[9])]
    cost = next(r for r in res["cost"]["rows"] if r["metric"] == "Cost Saved by Deflection")
    assert cost[iso(W[9])] == pytest.approx(1500 * 300 / 3600 / 0.85 / 0.7 / 40 * 700, abs=0.5)
    assert cost[iso(W[9])] == pytest.approx(saved * 700, abs=5)
    assert "Cost Saved by Deflection" in res["cost"]["totals"]
    month = compute(inputs(plan(), timeseries={"voice_forecast": voice_rows()}, deflection=[BOT], cost=cfg), "month")
    mc = next(r for r in month["cost"]["rows"] if r["metric"] == "Cost Saved by Deflection")
    assert sum(v for k, v in mc.items() if k != "metric") == pytest.approx(res["cost"]["totals"]["Cost Saved by Deflection"], abs=1)
    plain = compute(inputs(plan(), timeseries={"voice_forecast": voice_rows()}, cost=cfg))
    assert "Cost Saved by Deflection" not in [r["metric"] for r in plain["cost"]["rows"]]


def test_scope_matching():
    p = {"business_area": "Retail", "sub_business_area": "Cards", "site": "Leeds"}
    assert dfl.applies_to({"business_area": " retail ", "sub_business_area": "", "site": ""}, p)
    assert dfl.applies_to({"business_area": "Retail", "sub_business_area": "CARDS", "site": "leeds"}, p)
    assert not dfl.applies_to({"business_area": "Retail", "sub_business_area": "Loans"}, p)
    assert not dfl.applies_to({"business_area": "Mortgages"}, p)


# ---- drift: a new initiative is attributed to the Deflection driver ---------------------

def test_drift_attributes_new_initiative_to_deflection_driver():
    before = inputs(plan(), timeseries={"voice_forecast": voice_rows()})
    frozen = bl.thaw_inputs(json.loads(json.dumps(bl.freeze_inputs(before))))
    frozen.settings_for = before.settings_for
    now = inputs(plan(), timeseries={"voice_forecast": voice_rows()}, deflection=[BOT])
    base_upper = compute(before)["upper"]
    out = bl.decompose(frozen, now, base_upper, "week")
    by = {d["key"]: d for d in out["drivers"]}
    assert "deflection" in by
    w = iso(W[9])
    assert by["deflection"]["d_req"][w] == pytest.approx(-5.25, abs=0.02)
    assert sum(abs(d["d_req"][w]) for k, d in by.items() if k != "deflection") == pytest.approx(0, abs=0.02)
    # The baseline freezes initiatives, so a later baseline thaws them back.
    again = bl.thaw_inputs(json.loads(json.dumps(bl.freeze_inputs(now))))
    assert again.deflection == [BOT]


# ---- equivalence: no initiatives -> byte-identical ------------------------------------

@pytest.mark.parametrize("ptype,channel", [("Volume Based", "Voice"), ("Volume Based", "Back Office"), ("Volume Based", "Voice, Chat"),
                                           ("FTE Demand Based", "Back Office"), ("Billable Hours Based", "Back Office"),
                                           ("FTE Based", "Back Office"), ("FTE Based Billable Transaction", "Back Office")])
def test_no_applicable_initiative_is_byte_identical(ptype, channel):
    """Plans with no initiative, an initiative on another channel, or only the what-if dial
    compute exactly what they did before deflection existed."""
    p = plan(ptype, channel=channel)
    kw = {"timeseries": {"voice_forecast": voice_rows(), "bo_forecast": voice_rows(800, 900), "chat_forecast": voice_rows(500, 600)},
          "demand_rows": [{"week": iso(w), "productive_fte": 12} for w in W],
          "overrides": {"fw": {"Billable Hours": {iso(W[1]): 300}, "Billable FTE Required": {iso(W[1]): 9},
                               "Billable Txns": {iso(W[1]): 700}}}}
    other = {**BOT, "channel": "Outbound", "shift_channel": ""}
    cost = CostConfig(lambda d: {"annual_cost_per_fte": 30000}, fp="x")
    for grain in ("day", "week", "month"):
        for wf in (None, {"vol_delta": 5}):
            ref = json.dumps(compute(inputs(p, cost=cost, **kw), grain, whatif=wf))
            assert json.dumps(compute(inputs(p, cost=cost, deflection=[other], **kw), grain, whatif=wf)) == ref
            dial = {**(wf or {}), "deflection_delta": -7}
            assert json.dumps(compute(inputs(p, cost=cost, **kw), grain, whatif=dial)) == ref



# ---- round 4 -------------------------------------------------------------------------

def _bh(channel, init_channel, ts=None):
    bot = {"id": "b", "name": "b", "channel": init_channel, "start_date": iso(START), "target_pct": 50, "ramp_weeks": 0}
    ov = None if ts else {"fw": {"Billable Hours": {iso(w): 1000 for w in W[:4]}}}
    p = plan("Billable Hours Based", channel=channel, weeks=4)
    res = compute(PlanInputs(plan=p, settings_for=lambda d: SETTINGS, overrides=ov or {}, timeseries=ts or {},
                             deflection=[bot]), "week")
    g = lambda m: row(res, "fw", m)[iso(W[1])]  # noqa: E731
    return g("Gross Billable Hours"), g("Deflected Billable Hours (#)")


@pytest.mark.parametrize("channel", ["Voice, Chat", "Chat, Voice"])
@pytest.mark.parametrize("init_channel", ["Voice", "Chat"])
def test_multi_channel_input_plan_deflects_each_channels_share(channel, init_channel):
    # R4-12. Billable Hours Based plan on Voice and Chat, 1,000 typed hours a week, one 50%
    # initiative. Typed hours carry no channel split, so the channels share the work equally:
    # 50% x 500 = 250 hours deflected, whichever channel the initiative is on and in whatever
    # order the plan lists its channels (it used to be 500 or 0 depending on the order).
    assert _bh(channel, init_channel) == (pytest.approx(1000), pytest.approx(250))


@pytest.mark.parametrize("channel", ["Voice, Chat", "Chat, Voice"])
def test_multi_channel_input_plan_uses_the_uploaded_channel_mix(channel):
    # Uploaded billable hours: Voice 600, Chat 400 a week. A 50% Voice bot removes 50% of
    # Voice's 600 = 300 hours; a 50% Chat bot 50% of 400 = 200.
    ts = {"voice_forecast": [{"week": iso(w), "billable_hours": 600} for w in W[:4]],
          "chat_forecast": [{"week": iso(w), "billable_hours": 400} for w in W[:4]]}
    assert _bh(channel, "Voice", ts) == (pytest.approx(1000), pytest.approx(300))
    assert _bh(channel, "Chat", ts) == (pytest.approx(1000), pytest.approx(200))


def test_single_channel_input_plan_unchanged():
    # One channel: all of its work, as before (500 of 1,000 typed hours).
    assert _bh("Voice", "Voice") == (pytest.approx(1000), pytest.approx(500))


@pytest.mark.parametrize("field,value", [("start_date", "0001-01-01"), ("start_date", "9999-12-27"),
                                         ("end_date", "9999-12-31"), ("start_date", "1999-12-31")])
def test_dates_are_bounded(field, value):
    # R4-10: far dates overflowed the ramp maths (500 in the preview).
    raw = {"name": "Bot", "business_area": "Retail", "channel": "Voice", "start_date": "2030-04-01", "target_pct": 10,
           field: value}
    _, errors = dfl.validate(raw)
    assert any("between 2000-01-01 and 2100-12-31" in e for e in errors), errors


def test_interval_view_of_daily_volume_shows_the_deflected_contacts():
    """FTE Saved was filled but Deflected Volume was blank when the volume came as a day total."""
    s = {**SETTINGS, "daily_volume_sizing": "erlang", "interval_minutes": 30, "open_hours_per_day": 10}
    bot = {**BOT, "start_date": "2029-01-01", "ramp_weeks": 0, "target_pct": 20, "shift_channel": None, "shift_pct": 0}
    ts = {"voice_forecast": [{"date": iso(START), "volume": 2000, "aht_sec": 300, "_grain": "day"}]}
    res = compute(PlanInputs(plan=plan(weeks=1), settings_for=lambda d: s, timeseries=ts, deflection=[bot]), "interval",
                  interval_date=iso(START))
    assert row(res, "fw", "Forecast")["09:00"] == pytest.approx(80)
    assert row(res, "fw", "Deflected Volume (#)")["09:00"] == pytest.approx(20)
