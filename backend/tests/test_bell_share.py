"""Round-7 review RC7-4: right after a restart the alert bell (one per page opened) used up a
user's calculation share, so opening a plan was refused, and a busy server made the bell
report "0 alerts" for 5 minutes."""

from __future__ import annotations

import datetime as dt
import threading
import time

import pytest

from app.calc import cache, engine
from tests.test_api_db import as_, client  # noqa: F401

U = as_("bell-admin", ["capacity.admin"])
TODAY = dt.date.today()
MON = TODAY - dt.timedelta(days=TODAY.weekday()) + dt.timedelta(weeks=1)


@pytest.fixture(scope="module")
def plans(client):
    ids = []
    for i in range(4):
        sba = f"S{i}"
        r = client.post("/api/demand", headers=U, json={
            "scope": {"business_area": "BellBA", "sub_business_area": sba, "channel": "Back Office", "site": "Leeds"},
            "rows": [{"week": (MON + dt.timedelta(weeks=k)).isoformat(), "productive_fte": 50} for k in range(8)],
            "default_shrinkage_pct": 30})
        assert r.status_code == 200, r.text
        body = {"business_area": "BellBA", "sub_business_area": sba, "channels": ["Back Office"], "plan_name": f"P{i}",
                "plan_type": "FTE Demand Based", "start_week": MON.isoformat(), "end_week": (MON + dt.timedelta(weeks=7)).isoformat(),
                "location": "UK", "site": "Leeds", "is_current": True, "ft_weekly_hours": 40, "pt_weekly_hours": 20}
        ids.append(client.post("/api/planning/plan", json=body, headers=U).json()["id"])
    return ids


@pytest.fixture
def slow_engine(monkeypatch):
    """One second per calculation and a cold cache: a big tenant just after a restart."""
    orig = engine.compute

    def slow(*a, **k):
        time.sleep(1.0)
        return orig(*a, **k)
    monkeypatch.setattr(engine, "compute", slow)
    with cache._lock:
        cache._store.clear()
    yield
    with cache._lock:
        cache._store.clear()


def test_waiting_for_a_shared_result_does_not_use_the_callers_share(client, plans, slow_engine):
    out: dict[str, tuple] = {}

    def bell(n):
        r = client.post("/api/alerts/summary", headers=U, json={})
        out[f"bell{n}"] = (r.status_code, r.json().get("count") if r.status_code == 200 else None)

    def plan():
        time.sleep(0.5)
        r = client.post("/api/planning/plan/detail/compute", headers=U, json={"plan_id": plans[3], "grain": "week"})
        out["plan"] = (r.status_code, None)

    threads = [threading.Thread(target=bell, args=(n,)) for n in range(3)] + [threading.Thread(target=plan)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert out["plan"][0] == 200, out                     # was 429 "You already have calculations running"
    # Every bell either has the full answer or says it is busy; none says "fewer alerts".
    full = max(v[1] or 0 for k, v in out.items() if k.startswith("bell"))
    assert full >= 4
    for k, (code, count) in out.items():
        if k.startswith("bell"):
            assert (code == 200 and count == full) or code in (429, 503), out


def test_busy_is_not_reported_as_no_alerts(client, plans, monkeypatch):
    """A calculation refused for capacity must not be skipped like a broken plan."""
    def refused(*_a, **_k):
        raise cache.TooMany()
    monkeypatch.setattr("app.routers.alerts.compute", refused)
    r = client.post("/api/alerts/summary", headers=U, json={})
    assert r.status_code == 429 and "Retry-After" in r.headers
