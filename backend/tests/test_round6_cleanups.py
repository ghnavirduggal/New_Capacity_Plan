"""Regression tests for round-6 cleanups: RC6-8 (malformed notification preferences never
500) and RC6-4 (the PDF footer no longer contradicts "Plan of record: No")."""

from __future__ import annotations

import pytest

from app import notify
from tests.test_api_db import ALICE, client  # noqa: F401


@pytest.mark.parametrize("events", ["x", [1], 1, {"alert": "x"}, {"alert": ["email"]}, {"a": 1}, None,
                                    {"alert": {"email": "maybe"}}])
def test_save_prefs_with_malformed_events_never_500(client, events):
    r = client.post("/api/notifications/prefs", headers=ALICE, json={"prefs": {"events": events}})
    assert r.status_code in (200, 422), r.text
    assert client.get("/api/notifications/prefs", headers=ALICE).status_code == 200


def test_merged_prefs_ignores_malformed_parts():
    assert notify.merged_prefs({"events": "x"}) == notify.default_prefs()
    assert notify.merged_prefs({"events": {"alert": ["email"]}}) == notify.default_prefs()


def test_pdf_footer_says_saved_values_not_plan_of_record():
    import inspect

    from app import pdf_pack

    src = inspect.getsource(pdf_pack)
    assert "Figures are the plan of record" not in src
    assert "Figures are this plan's saved values" in src
