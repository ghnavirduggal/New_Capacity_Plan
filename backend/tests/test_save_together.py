"""Two people adding to the same data at the same moment both keep their rows: a save reads the
stored rows, merges and writes them back whole, so the second waits for the first."""

from __future__ import annotations

import threading

import pytest

from tests.test_api_db import DAVE, client  # noqa: F401

SCOPE = {"business_area": "Together", "sub_business_area": "Cards", "channel": "Voice", "site": "Leeds"}
WEEKS = ["2027-03-01", "2027-03-08", "2027-03-15", "2027-03-22"]


@pytest.mark.parametrize("url, body, read, field", [
    ("/api/forecast/budget", lambda w: {"scope": SCOPE, "mode": "append", "rows": [{"week": w, "budget_headcount": 5}]},
     "/api/forecast/budget?ba=Together&subba=Cards&channel=Voice&site=Leeds", "week"),
    ("/api/forecast/attrition", lambda w: {"rows": [{"week": w, "program": "Together", "attrition_pct": 1}]},
     "/api/forecast/attrition", "week"),
])
def test_saves_at_the_same_moment_are_all_kept(client, monkeypatch, url, body, read, field):  # noqa: F811
    import time

    from app.routers import data
    put = data.ds_put

    def slow_put(*args, **kw):          # the gap between reading and writing, made wide
        time.sleep(0.15)
        return put(*args, **kw)
    monkeypatch.setattr(data, "ds_put", slow_put)
    codes = []
    threads = [threading.Thread(target=lambda w=w: codes.append(client.post(url, headers=DAVE, json=body(w)).status_code)) for w in WEEKS]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert codes == [200] * 4
    stored = {r[field] for r in client.get(read, headers=DAVE).json()["rows"]}
    assert set(WEEKS) <= stored
