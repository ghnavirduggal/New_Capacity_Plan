import pytest

from tests.pg import admin_dsn_fixture, drop_created_databases


def pytest_sessionfinish(session, exitstatus):
    # Test databases are dropped at the end of the run (RE12-4d); CI's service container is
    # thrown away anyway, a long-lived dev server is not.
    drop_created_databases()


@pytest.fixture(scope="session")
def admin_dsn():
    yield from admin_dsn_fixture()
