"""Round-12 UX fixes that touch the engine or the API: calculation notes carry a topic (RC12-6)."""

from __future__ import annotations

import datetime as dt

from app.calc import engine
from app.calc.engine import PlanInputs, compute

BASE = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, "hours_per_fte": 8}


def test_warnings_have_topics(monkeypatch):
    """RC12-6: each calculation note says what it is about, so the page shows it where it
    applies (demand and working-day notes were shown only under the Shrinkage tab)."""
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))
    start = dt.date(2030, 1, 7)
    p = {"plan_type": "Volume Based", "start_week": start.isoformat(), "end_week": (start + dt.timedelta(weeks=3)).isoformat(),
         "channel": "Voice", "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    settings = lambda d: {**BASE, "workdays_per_week": 5 if d < start + dt.timedelta(weeks=2) else 4}  # noqa: E731
    meta = compute(PlanInputs(plan=p, settings_for=settings), grain="week")["meta"]
    assert len(meta["warnings"]) == len(meta["warning_topics"])
    assert set(meta["warning_topics"]) <= {"demand", "calendar", "leave", "leavers"}
    assert meta["warning_topics"][meta["warnings"].index(next(w for w in meta["warnings"] if w.startswith("Working days")))] == "calendar"


def test_holiday_unknown_status_and_bad_date_are_refused_with_rows():
    """RC12-8 (decision): "Opne", "working day" and "Partially open" became Closed, and "26th Dec"
    was dropped, with a toast counting the file's rows. Now nothing is saved and the rows are named."""
    from app.routers.data import _holiday_problems

    rows = [{"date": "2030-12-25", "status": "closed"}, {"date": "2030-12-26", "status": "Opne"},
            {"date": "26th Dec", "status": ""}, {"date": "2030-12-31", "status": ""},
            {"date": "2031-01-01", "status": "Partially open"}, {"date": "2031-01-02", "status": "Open"}]
    problems = _holiday_problems(rows)
    assert problems == ['row 3: status "Opne" is not Open or Closed', 'row 4: date "26th Dec" is not a date (use yyyy-mm-dd)',
                        'row 6: status "Partially open" is not Open or Closed']
