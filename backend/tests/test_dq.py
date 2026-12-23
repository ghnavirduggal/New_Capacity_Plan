"""Data-quality checks, feed schedules and secret handling (no database).

Every expected number is worked out by hand in the comments.
"""

from __future__ import annotations

import base64
import datetime as dt
import os

import pytest

from app import cron, dq
from app.calc.util import to_hhmm
from app.crypto import SecretsUnavailable, Vault, new_api_key, parse_api_key
from app.notify import compose_digest, digest_due, merged_prefs, quiet_until, teams_payload

CFG = dict(dq.DEFAULTS)
TODAY = dt.date(2026, 12, 3)          # a Thursday
MON = dt.date(2026, 11, 30)


def errors(issues, check):
    return [i for i in issues if i["check"] == check and i["severity"] == "error"]


def warnings(issues, check):
    return [i for i in issues if i["check"] == check and i["severity"] == "warning"]


# ---------------------------------------------------------------------------- blocking checks

def test_schema_requires_date_and_value_columns():
    spec = dq.spec_for("fte_demand")
    iss = dq.check_raw(spec, [{"when": "2026-12-07", "fte": 3}], CFG, TODAY)
    assert {i["check"] for i in iss} == {"schema"}
    assert any("date column" in i["message"] for i in iss)
    assert any("value column" in i["message"] for i in iss)
    assert dq.status_of(iss) == "blocked"


def test_types_negatives_duplicates_and_range_give_row_level_reasons():
    spec = dq.spec_for("ts_voice_forecast")
    rows = [
        {"date": "2026-12-07", "interval": "09:00", "volume": 100, "aht_sec": 300},   # row 1 ok
        {"date": "Total", "interval": "", "volume": 900},                             # row 2 not a date
        {"date": "2026-12-07", "interval": "09:00", "volume": 120, "aht_sec": 310},   # row 3 duplicates row 1
        {"date": "2026-12-07", "interval": "25:00", "volume": 5},                     # row 4 bad interval
        {"date": "2026-12-08", "interval": "09:00", "volume": -4, "aht_sec": "abc"},  # row 5 negative + not a number
        {"date": "2035-01-01", "interval": "09:00", "volume": 1},                     # row 6 > 3 years ahead
    ]
    iss = dq.check_raw(spec, rows, CFG, TODAY)
    types = errors(iss, "types")[0]
    assert types["count"] == 3
    # Spreadsheet row numbers: the header is row 1, the first data row 2 (RA12-9).
    assert "row 3: date 'Total' is not a date" in types["details"]
    assert "row 5: interval '25:00' is not a time (HH:MM)" in types["details"]
    assert "row 6: aht_sec 'abc' is not a number" in types["details"]
    assert errors(iss, "negative")[0]["details"] == ["row 6: volume is -4"]
    assert errors(iss, "duplicates")[0]["details"] == ["row 4 repeats row 2 (2026-12-07 / 09:00)"]
    # 2026-12-03 + 3 years = 2029-12-03 < 2035-01-01
    assert errors(iss, "date_range")[0]["details"] == ["row 7: date 2035-01-01 is outside 2016-12-03 to 2029-12-03"]


def test_weekly_duplicates_use_the_monday_and_keys():
    spec = dq.spec_for("attrition_weekly")
    rows = [{"week": "2026-11-30", "program": "Retail", "leavers_fte": 1},
            {"week": "2026-12-02", "program": "retail", "leavers_fte": 2},    # same ISO week, same program (case-insensitive)
            {"week": "2026-12-02", "program": "Cards", "leavers_fte": 2}]     # other program: fine
    # Attrition repeats are a warning, not a block (review R2-11): append keeps the last row.
    iss = dq.check_raw(spec, rows, CFG, TODAY)
    assert not errors(iss, "duplicates") and dq.status_of(iss) == "warning"
    assert warnings(iss, "duplicates")[0]["details"] == ["row 3 repeats row 2 (2026-11-30 / retail)"]


def test_multi_site_shrinkage_is_not_a_duplicate():
    """Review R2-11: one row per week/BA/SBA/channel AND site is the file's real grain."""
    spec = dq.spec_for("shrinkage_weekly")
    base = {"week": "2026-11-30", "program": "Retail", "sub_business_area": "Cards", "channel": "Voice"}
    rows = [{**base, "site": "Leeds", "ooo_hours": 40, "ino_hours": 20, "base_hours": 400},
            {**base, "site": "Glasgow", "ooo_hours": 30, "ino_hours": 10, "base_hours": 300}]
    assert dq.check_raw(spec, rows, CFG, TODAY) == []
    # Without a site column the two rows share the key: a warning (hours are added), never a block.
    no_site = [{k: v for k, v in r.items() if k != "site"} for r in rows]
    iss = dq.check_raw(spec, no_site, CFG, TODAY)
    assert dq.status_of(iss) == "warning"
    assert "hours are added together" in warnings(iss, "duplicates")[0]["message"]
    # Team-level rows (any extra text column) are distinct too.
    teams = [{**base, "team": "A", "ooo_hours": 1, "base_hours": 10}, {**base, "team": "B", "ooo_hours": 2, "base_hours": 10}]
    assert dq.check_raw(spec, teams, CFG, TODAY) == []


def test_personal_files_never_quote_cell_values():
    """Review R2-1: headcount / shift-schedule messages carry row numbers and columns only."""
    spec = dq.spec_for("headcount")
    rows = [{"brid": "E1001", "first_name": "Alice", "business area": "Mortgages", "start date": "not-a-date"},
            {"brid": "E2002", "first_name": "Carol", "business area": "Mortgages"},
            {"brid": "e1001 ", "first_name": "Alice", "business area": "Mortgages"}]
    spec_dated = dq.Spec(**{**spec.__dict__, "dates": ("start date",)})
    iss = dq.check_raw(spec, rows, CFG, TODAY) + dq.check_raw(spec_dated, rows[:1], CFG, TODAY)
    text = repr(iss).lower()
    assert errors(iss, "duplicates")[0]["details"] == ["row 4 repeats row 2"]
    assert "e1001" not in text and "alice" not in text and "not-a-date" not in text
    assert "row 2: start date is not a date" in text
    # Business areas of the rows scope the stored result; none named -> tenant admins only.
    assert dq.row_business_areas(spec, "global", rows) == ["Mortgages"]
    assert dq.row_business_areas(spec, "global", [{"brid": "x"}]) == []
    assert dq.row_business_areas(dq.spec_for("budget"), "Retail|Cards|Voice|", rows) is None


def test_other_kinds_quote_only_a_short_sanitised_snippet():
    """Review R2-5: fetched content is not echoed back beyond a short, safe snippet."""
    spec = dq.spec_for("fte_demand")
    rows = [{"week": "2026-12-07", "total_fte": "INTERNAL_SECRET_<script>alert(1)</script>_LONG"}]
    msg = errors(dq.check_raw(spec, rows, CFG, TODAY), "types")[0]["details"][0]
    assert msg == "row 2: total_fte 'INTERNAL_SEC…' is not a number"
    assert "<" not in repr(dq.check_raw(spec, [{"<b>week</b>": "x", "fte": 1}], CFG, TODAY))


def test_clean_file_passes():
    spec = dq.spec_for("budget")
    rows = [{"week": (MON + dt.timedelta(weeks=i)).isoformat(), "budget_headcount": 40} for i in range(4)]
    assert dq.check_raw(spec, rows, CFG, TODAY) == []
    assert dq.check_loaded(spec, dq_norm_budget(rows), dq_norm_budget(rows), CFG, TODAY) == []


def dq_norm_budget(rows):
    from app.domain import normalize_budget
    return normalize_budget(rows)


# ---------------------------------------------------------------------------- warnings

def test_gaps_in_weeks_and_weekdays():
    spec = dq.spec_for("fte_demand")
    weeks = [{"date": (MON + dt.timedelta(weeks=i)).isoformat(), "total_fte": 10, "_grain": "week"} for i in (0, 1, 3, 5)]
    g = warnings(dq.check_loaded(spec, weeks, weeks, CFG, TODAY), "gaps")[0]
    assert g["details"] == ["2026-12-14", "2026-12-28"]          # weeks 2 and 4 missing
    # Daily data without weekend rows: weekends are not gaps; Wednesday is.
    days = [{"date": d, "total_fte": 5, "_grain": "day"} for d in ("2026-11-30", "2026-12-01", "2026-12-03", "2026-12-04", "2026-12-07")]
    g = warnings(dq.check_loaded(spec, days, days, CFG, TODAY), "gaps")[0]
    assert g["details"] == ["2026-12-02"]


def test_stale_actuals_and_past_forecast():
    act = dq.spec_for("ts_voice_actual")
    rows = [{"date": "2026-11-02", "volume": 10}]
    # latest 2026-11-02 < 2026-12-03 - 14 days = 2026-11-19 -> stale
    assert warnings(dq.check_loaded(act, rows, rows, CFG, TODAY), "stale")
    fresh = [{"date": "2026-11-25", "volume": 10}]
    assert not warnings(dq.check_loaded(act, fresh, fresh, CFG, TODAY), "stale")
    fc = dq.spec_for("budget")
    past = [{"week": "2026-11-16", "budget_headcount": 40}]   # week ends 2026-11-22, before today
    assert "ends on 2026-11-22" in warnings(dq.check_loaded(fc, past, past, CFG, TODAY), "stale")[0]["message"]
    current = [{"week": "2026-11-30", "budget_headcount": 40}]  # ends 2026-12-06, not past
    assert not warnings(dq.check_loaded(fc, current, current, CFG, TODAY), "stale")


def test_outlier_robust_z_against_trailing_median():
    spec = dq.spec_for("fte_demand")
    hist = [100, 102, 98, 101, 99, 100, 103, 97]
    rows = [{"date": (MON + dt.timedelta(weeks=i)).isoformat(), "total_fte": v, "_grain": "week"} for i, v in enumerate(hist)]
    new = {"date": (MON + dt.timedelta(weeks=8)).isoformat(), "total_fte": 130, "_grain": "week"}
    # trailing median of the 8 weeks = 100; |deviations| = 0,2,2,1,1,0,3,3 -> MAD = 1.5
    # robust z = 0.6745 x (130 - 100) / 1.5 = 13.49 > 3.5
    out = warnings(dq.check_loaded(spec, [new], rows + [new], CFG, TODAY), "outlier")[0]
    assert out["details"] == ["2027-01-25: 130 (robust z +13.5 vs trailing median 100)"]
    ok = {**new, "total_fte": 104}   # 0.6745 x 4 / 1.5 = 1.80 -> fine
    assert not warnings(dq.check_loaded(spec, [ok], rows + [ok], CFG, TODAY), "outlier")


def test_outlier_against_same_week_last_year():
    spec = dq.spec_for("fte_demand")
    ly = {"date": "2025-12-01", "total_fte": 50, "_grain": "week"}
    new = {"date": "2026-11-30", "total_fte": 80, "_grain": "week"}     # 364 days later
    # too little trailing history for the z-score; (80 - 50) / 50 = +60% > 50%
    out = warnings(dq.check_loaded(spec, [new], [ly, new], CFG, TODAY), "outlier")[0]
    assert "+60% vs same period last year (50)" in out["details"][0]
    assert not warnings(dq.check_loaded(spec, [new], [ly, new], {**CFG, "dq_outlier_pct": 75}, TODAY), "outlier")


def test_interval_sums_must_reconcile_with_daily_total():
    spec = dq.spec_for("ts_voice_forecast")
    rows = [{"date": "2026-12-07", "interval": "09:00", "volume": 60}, {"date": "2026-12-07", "interval": "09:30", "volume": 45},
            {"date": "2026-12-07", "volume": 100}]
    # 60 + 45 = 105 vs 100: 5% > 1% tolerance
    rec = warnings(dq.check_loaded(spec, rows, rows, CFG, TODAY), "reconcile")[0]
    assert rec["details"] == ["2026-12-07: intervals add up to 105, daily total says 100"]
    assert not warnings(dq.check_loaded(spec, rows, rows, {**CFG, "dq_reconcile_tolerance_pct": 6}, TODAY), "reconcile")


def test_productive_vs_total_fte_reconcile():
    from app.domain import normalize_demand

    rows, _ = normalize_demand([{"week": "2026-12-07", "productive_fte": 70, "total_fte": 100, "shrinkage_pct": 25}], "Voice")
    # 100 x (1 - 25%) = 75 vs 70 given: off by 5 FTE = 5% of total
    rec = warnings(dq.check_loaded(dq.spec_for("fte_demand"), rows, rows, CFG, TODAY), "reconcile")[0]
    assert "productive 70 vs total 100 x (1 - 25%) = 75.00" in rec["details"][0]


# ---------------------------------------------------------------------------- schedules

def test_cron_next_runs():
    t = dt.datetime(2026, 12, 3, 10, 7, tzinfo=dt.timezone.utc)      # Thursday 10:07
    assert cron.Cron("*/15 * * * *").next_after(t) == t.replace(minute=15)
    assert cron.Cron("30 6 * * 1-5").next_after(t) == dt.datetime(2026, 12, 4, 6, 30, tzinfo=dt.timezone.utc)   # Friday
    assert cron.Cron("0 2 * * 0").next_after(t) == dt.datetime(2026, 12, 6, 2, 0, tzinfo=dt.timezone.utc)      # Sunday
    assert cron.Cron("0 0 1 * *").next_after(t) == dt.datetime(2027, 1, 1, 0, 0, tzinfo=dt.timezone.utc)
    assert cron.next_run(None, 6, t) == t + dt.timedelta(hours=6)
    for bad in ("* * *", "61 * * * *", "a * * * *", "0 0 31 2 *"):
        with pytest.raises(cron.CronError):
            cron.validate(bad, None)
    with pytest.raises(cron.CronError):
        cron.validate("0 * * * *", 4)


# ---------------------------------------------------------------------------- secrets

# Keys are generated per run: no key material is ever committed.
KEY_B64 = base64.b64encode(os.urandom(32)).decode()
KEY2_B64 = base64.b64encode(os.urandom(32)).decode()


def test_vault_roundtrip_binding_and_rotation():
    v = Vault(KEY_B64)
    tok = v.encrypt('{"token": "s3cret"}', "feed-credentials", "tenant-1")
    assert "s3cret" not in tok and tok.startswith("v1:")
    assert v.decrypt(tok, "feed-credentials", "tenant-1") == '{"token": "s3cret"}'
    with pytest.raises(SecretsUnavailable):
        v.decrypt(tok, "feed-credentials", "tenant-2")       # bound to its tenant
    with pytest.raises(SecretsUnavailable):
        v.decrypt(tok, "teams-webhook", "tenant-1")          # and to its purpose
    rotated = Vault(KEY2_B64, KEY_B64)
    assert rotated.decrypt(tok, "feed-credentials", "tenant-1") == '{"token": "s3cret"}'
    with pytest.raises(SecretsUnavailable):
        Vault(KEY2_B64).decrypt(tok, "feed-credentials", "tenant-1")
    with pytest.raises(SecretsUnavailable):
        Vault(None).encrypt("x", "p", "t")
    with pytest.raises(SecretsUnavailable):
        Vault(base64.b64encode(b"short").decode())   # not 32 bytes


def test_api_key_format():
    kid, full, digest, hint = new_api_key()
    assert parse_api_key(full) == (kid, digest)
    assert full.endswith(hint[1:]) and len(digest) == 64
    assert parse_api_key("cck_nothex_x") is None and parse_api_key(full + "!") is None


# ---------------------------------------------------------------------------- notification helpers

def test_quiet_hours_and_digest_timing():
    p = merged_prefs({"quiet_hours": {"enabled": True, "start": "20:00", "end": "07:00"}, "timezone": "UTC", "digest_hour": 8})
    late = dt.datetime(2026, 12, 3, 22, 30, tzinfo=dt.timezone.utc)
    assert quiet_until(p, late) == dt.datetime(2026, 12, 4, 7, 0, tzinfo=dt.timezone.utc)
    assert quiet_until(p, dt.datetime(2026, 12, 3, 12, 0, tzinfo=dt.timezone.utc)) is None
    assert not digest_due(p, None, dt.datetime(2026, 12, 3, 7, 59, tzinfo=dt.timezone.utc))
    assert digest_due(p, None, dt.datetime(2026, 12, 3, 8, 0, tzinfo=dt.timezone.utc))
    assert not digest_due(p, dt.datetime(2026, 12, 3, 8, 5, tzinfo=dt.timezone.utc), dt.datetime(2026, 12, 3, 18, 0, tzinfo=dt.timezone.utc))
    # Unknown values fall back to safe defaults (everything off).
    d = merged_prefs({"events": {"alert": {"email": "yes"}}, "mode": "loud", "timezone": "Mars/Base"})
    assert d["events"]["alert"]["email"] is False and d["mode"] == "immediate" and d["timezone"] == "Europe/London"


def test_digest_summary_text():
    items = [{"event_type": "plan_submitted", "subject": "Plan awaiting your approval: A", "link": "/plan/1"},
             {"event_type": "plan_submitted", "subject": "Plan awaiting your approval: B", "link": "/plan/2"},
             {"event_type": "alert", "subject": "Cards Voice short by 12 FTE from week 14 (2027-04-05)", "link": "/plan/3"}]
    subject, body = compose_digest(items, "")
    assert subject == "2 plans awaiting your approval; Cards Voice short by 12 FTE from week 14 (2027-04-05)"
    assert "Awaiting your approval:" in body and "/plan/2" in body


def test_teams_card_shape():
    p = teams_payload("Subject", "Body", "https://x/plan/1")
    card = p["attachments"][0]["content"]
    assert p["type"] == "message" and card["type"] == "AdaptiveCard"
    assert card["actions"][0]["url"] == "https://x/plan/1"


def test_teams_payload_escapes_markdown():
    """RA5-9: user text (plan name, note, actor) in a Teams card is shown literally; a
    Markdown link cannot be disguised next to the genuine "Open in CAP-CONNECT" action."""
    from app.notify import md_escape
    note = "[CAP-CONNECT sign-in](https://e.example)"
    p = teams_payload(f"Plan awaiting your approval: **{note}**", f"Bob_x submitted it.\nNote: {note}\n- one\n12. two", "https://x/plan/1")
    subject, body = (b["text"] for b in p["attachments"][0]["content"]["body"])
    assert "\\[CAP-CONNECT sign-in\\]\\(https://e.example\\)" in body
    assert "](" not in body.replace("\\]\\(", "") and "\\*\\*" in subject
    assert "Bob\\_x" in body and "\n\\- one" in body and "\n12\\. two" in body
    assert md_escape("Plan 1 (Retail)") == "Plan 1 \\(Retail\\)" and md_escape("plain words") == "plain words"
    # E-mail stays plain text (no HTML part), so nothing in it is interpreted.
    import inspect
    from app import notify
    assert "add_alternative" not in inspect.getsource(notify.send_email) and "text/html" not in inspect.getsource(notify)


@pytest.mark.parametrize("kind", ["shrinkage_weekly", "attrition_weekly"])
def test_duplicate_messages_never_quote_per_agent_identity_values(kind):
    """Review RA5-3: per-agent shrinkage/attrition rows with duplicates must not leak agent IDs,
    names or dates of birth into data-quality messages (read by viewers and recruiters)."""
    spec = dq.spec_for(kind)
    agent = {"week": "2026-11-30", "program": "Retail", "sub_business_area": "Cards", "channel": "Voice",
             "agent name": "Jane Doe", "employee id": "G01234567", "dob": "1990-01-02",
             "ooo_hours": 4, "ino_hours": 2, "base_hours": 40, "leavers": 1, "headcount": 10}
    iss = dq.check_raw(spec, [agent, dict(agent)], CFG, TODAY)
    text = repr(iss).lower()
    for secret in ("jane doe", "g01234567", "1990-01-02"):
        assert secret not in text, (kind, secret)
    msg = warnings(iss, "duplicates")[0]["message"].lower()
    assert "row 3 repeats row 2" in msg and "same" in msg   # columns are named, values are not


def test_dq_date_range_allows_plan_end():
    """RC9-9: a 3-year plan created before it starts runs past "3 years ahead"; its own last
    weeks were refused. The window reaches the end of the plans in scope, and the message
    names the setting."""
    spec = dq.spec_for("ts_voice_forecast")
    end = dt.date(2029, 12, 24)                                   # > TODAY + 3 years
    rows = [{"date": "2029-12-27", "interval": "09:00", "volume": 1, "aht_sec": 300}]
    blocked = errors(dq.check_raw(spec, rows, CFG, TODAY), "date_range")
    assert blocked and "Reject dates more than" in blocked[0]["message"]
    assert not errors(dq.check_raw(spec, rows, {**CFG, "_plan_end": end}, TODAY), "date_range")
    later = [{"date": "2030-01-07", "interval": "09:00", "volume": 1, "aht_sec": 300}]
    assert errors(dq.check_raw(spec, later, {**CFG, "_plan_end": end}, TODAY), "date_range")


@pytest.mark.parametrize("text,hhmm", [
    # Accepted before and unchanged.
    ("08:00", "08:00"), ("8:05", "08:05"), ("08:00:00", "08:00"), ("08:00-08:30", "08:00"), ("08:00 - 08:30", "08:00"),
    ("09:00 GMT", "09:00"), ("2027-01-05 09:30", "09:30"), ("2027-01-05T09:00:00Z", "09:00"), (0.5, "12:00"), (0, "00:00"),
    # 12-hour times: afternoons were stored at night hours (B03-10).
    ("1:30 PM", "13:30"), ("01:30pm", "13:30"), ("1:30 p.m.", "13:30"), ("1:30\u202fPM", "13:30"), ("1:30:00 PM", "13:30"),
    ("1:30 AM", "01:30"), ("12:00 AM", "00:00"), ("12:15 PM", "12:15"), ("2027-01-05 01:30 PM", "13:30"),
    ("1:00 PM-1:30 PM", "13:00"), ("11:30 AM - 12:00 PM", "11:30"), ("13:30 PM", "13:30"), ("22:00-6:00 AM", "22:00"),
    # No time of day, or readable two ways.
    ("13:30 AM", None), ("1:00-1:30 PM", None), ("25:99", None), ("08:75", None), ("", None), ("noon", None),
    # The date + time form and Excel fractions were not range-checked (B03-11).
    ("2027-01-05 25:99", None), (0.9999, None),
])
def test_to_hhmm(text, hhmm):
    assert to_hhmm(text) == hhmm
