"""RC9-10: an unknown scope_type ("site", "ba", a typo) on a settings save or delete, or a holiday
save, fell through to the organisation-wide scope and replaced its settings or holidays."""

from __future__ import annotations

import pytest

from tests.test_api_db import DAVE, MON, client  # noqa: F401


@pytest.mark.parametrize("stype", ["site", "ba", "heir", "ba_site"])
def test_unknown_scope_type_is_refused(client, stype):  # noqa: F811
    before = client.get("/api/forecast/settings", headers=DAVE, params={"scope_type": "global"}).json()
    scope = {"scope_type": stype, "site": "Glasgow", "business_area": "Retail"}
    r = client.post("/api/forecast/settings", headers=DAVE, json={"scope": scope, "settings": {"shrinkage_pct": 0.9}})
    assert r.status_code == 422 and "scope_type" in r.json()["detail"]
    assert client.post("/api/forecast/settings/delete", headers=DAVE,
                       json={"scope": scope, "effective_date": MON}).status_code == 422
    assert client.post("/api/forecast/holidays", headers=DAVE,
                       json={"scope": scope, "rows": [{"date": MON, "name": "x"}]}).status_code == 422
    assert client.get("/api/forecast/settings", headers=DAVE, params={"scope_type": stype}).status_code == 422
    after = client.get("/api/forecast/settings", headers=DAVE, params={"scope_type": "global"}).json()
    assert after == before                                         # the organisation's settings are untouched
