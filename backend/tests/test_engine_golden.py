"""RB11-8: engine results are pinned to ENGINE_VERSION.

A change to what the engine returns, with ENGINE_VERSION left as it is, would leave every
stored snapshot "current" with old numbers until midnight. This test fails on such a change:
bump ENGINE_VERSION in app/routers/planning.py and regenerate the pins with
``.venv/bin/python -m tests.engine_golden --write``."""

import json

from app.routers.planning import ENGINE_VERSION
from tests.engine_golden import FIXTURE, digests


def test_engine_results_are_pinned_to_engine_version():
    pinned = json.loads(FIXTURE.read_text())
    got = digests()
    if pinned["engine_version"] == ENGINE_VERSION:
        changed = sorted(k for k in got if got[k] != pinned["digests"].get(k))
        assert not changed, (f"Engine results changed for {changed} but ENGINE_VERSION is still {ENGINE_VERSION}: "
                             "bump it and run `python -m tests.engine_golden --write`.")
    else:
        assert got == pinned["digests"], (f"ENGINE_VERSION is {ENGINE_VERSION} but the pins are for "
                                          f"{pinned['engine_version']}: run `python -m tests.engine_golden --write`.")
