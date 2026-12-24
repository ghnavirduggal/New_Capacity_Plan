import time
from types import SimpleNamespace

import pytest

from app import security
from tests.pg import admin_dsn_fixture, drop_created_databases


def pytest_sessionfinish(session, exitstatus):
    # Test databases are dropped at the end of the run (RE12-4d); CI's service container is
    # thrown away anyway, a long-lived dev server is not.
    drop_created_databases()


@pytest.fixture(scope="session")
def admin_dsn():
    yield from admin_dsn_fixture()


@pytest.fixture(autouse=True)
def _one_limiter_window(monkeypatch):
    """The limits count fixed one-minute windows: a test whose requests straddle a minute boundary
    saw the count reset (CI on #125 and #151: a request got 200, not 429). The limiter's clock is
    pinned mid-minute; nothing else in app.security reads the wall clock."""
    monkeypatch.setattr(security, "time", SimpleNamespace(time=lambda: 1_800_000_030.0, perf_counter=time.perf_counter))
