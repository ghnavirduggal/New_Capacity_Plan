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
    """The footer is checked in the drawn PDF (RE12-4e: a source-text check passed with the
    sentence left in a comment and no longer drawn)."""
    import pytest

    pytest.importorskip("reportlab")
    from app.pdf_pack import build_pack
    from tests.pdftext import pdf_text

    text = pdf_text(build_pack({"title": "P", "kind": "plan", "scope": [], "kpis": {}, "chart": {}, "monthly": [],
                                "hiring": [], "risks": [], "notes": [], "drift": None}))
    assert "Figures are the plan of record" not in text
    assert "Figures are this plan's saved values" in text
