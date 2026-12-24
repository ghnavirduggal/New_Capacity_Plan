"""Regression tests for review RA5-4: a control character in a plan name stalled e-mail
delivery (the message stayed 'sending' forever and held up others in its batch)."""

from __future__ import annotations

import pytest

from app import notify
from app.store import line, name_text, text
from tests.test_integrations import (  # noqa: F401 - module fixture (own database, fake SMTP)
    PLANNER,
    RETAIL_ADMIN,
    env,
    outbox,
    prefs,
    submit_plan,
    su,
)


def test_text_drops_control_characters_but_keeps_line_breaks_in_free_text():
    assert text("a\rb\x00c\x1bd\x7f") == "a b c d"
    assert text("first\nsecond\tcol") == "first\nsecond\tcol"


def test_names_are_single_line():
    assert line("Q1\r\nplan\x0b  x") == "Q1 plan x"
    assert name_text("Q1\rplan") == "Q1 plan"


def test_half_a_character_is_dropped(env):
    """A lone surrogate (JSON "\\ud800") cannot be stored: saving a plan named with one gave a 500."""
    assert text("a\ud800b") == "a b" and line("a\udfffb") == "a b" and text("ok \U0001f600") == "ok \U0001f600"
    body = ('{"business_area": "Retail", "sub_business_area": "Surr", "channels": ["Voice"], "plan_name": "s\\ud800x",'
            ' "plan_type": "FTE Demand Based", "start_week": "2027-01-04", "end_week": "2027-02-01", "location": "UK",'
            ' "site": "S", "is_current": false}')
    r = env.c.post("/api/planning/plan", headers={**PLANNER, "Content-Type": "application/json"}, content=body)
    assert r.status_code == 200, r.text
    assert su(env, "SELECT plan_name FROM app.plans WHERE id = %s", (r.json()["id"],))[0]["plan_name"] == "s x"


def test_plan_names_and_scope_are_stored_without_control_characters(env):
    body = {"business_area": "Retail", "sub_business_area": "Ctl\rSBA", "channels": ["Back\nOffice"],
            "plan_name": "Q1\rplan\x1b", "plan_type": "FTE Demand Based", "start_week": "2027-01-04",
            "end_week": "2027-02-01", "location": "UK", "site": "Ctl\tsite", "is_current": False}
    r = env.c.post("/api/planning/plan", headers=PLANNER, json=body)
    assert r.status_code == 200, r.text
    row = su(env, "SELECT plan_name, sub_business_area, channel, site FROM app.plans WHERE id = %s", (r.json()["id"],))[0]
    assert row == {"plan_name": "Q1 plan", "sub_business_area": "Ctl SBA", "channel": "Back Office", "site": "Ctl site"}


def test_a_control_character_in_a_stored_subject_is_sent_cleaned(env):
    """Rows queued before this fix may still carry one: they are delivered, not stuck."""
    prefs(env, RETAIL_ADMIN, ["plan_submitted"])
    submit_plan(env, name="Ctl subject plan")
    m = [x for x in outbox(env, "int-radmin") if x["subject"].endswith("Ctl subject plan")][-1]
    su(env, "UPDATE app.notification_outbox SET subject = %s WHERE id = %s", ("Plan\rawaiting: Ctl subject plan", m["id"]))
    before = len(env.smtp.messages)
    notify.deliver_pending(env.pool, env.settings)
    got = [x for x in env.smtp.messages[before:] if "Ctl subject plan" in x[2]]
    assert got and "Subject: Plan awaiting: Ctl subject plan" in got[0][2]
    assert [x for x in outbox(env, "int-radmin") if x["id"] == m["id"]][0]["status"] == "sent"


def test_one_bad_message_does_not_stop_the_batch(env, monkeypatch):
    prefs(env, RETAIL_ADMIN, ["plan_submitted"])
    submit_plan(env, name="Poison plan")
    submit_plan(env, name="Healthy plan")
    real = notify.send_email

    def flaky(settings, to, subject, body, link):
        if "Poison plan" in subject:
            raise RuntimeError("boom")
        return real(settings, to, subject, body, link)

    monkeypatch.setattr(notify, "send_email", flaky)
    notify.deliver_pending(env.pool, env.settings)
    rows = {x["subject"]: x for x in outbox(env, "int-radmin") if x["subject"].endswith(("Poison plan", "Healthy plan"))}
    poison = next(v for k, v in rows.items() if k.endswith("Poison plan"))
    healthy = next(v for k, v in rows.items() if k.endswith("Healthy plan"))
    assert healthy["status"] == "sent"
    assert poison["status"] == "pending" and poison["last_error"] == "internal error: RuntimeError"
    # After the maximum number of attempts it is marked failed instead of retried forever.
    for _ in range(notify.MAX_ATTEMPTS):
        su(env, "UPDATE app.notification_outbox SET next_attempt_at = now() WHERE id = %s AND status = 'pending'", (poison["id"],))
        notify.deliver_pending(env.pool, env.settings)
    assert [x for x in outbox(env, "int-radmin") if x["id"] == poison["id"]][0]["status"] == "failed"


@pytest.mark.parametrize("to", ["a@b.example\r\nBcc: x@y.example", "a@b.example\x00"])
def test_recipient_with_control_characters_is_refused(env, to):
    with pytest.raises(notify.DeliveryError):
        notify.send_email(env.settings, to, "s", "b", "")
