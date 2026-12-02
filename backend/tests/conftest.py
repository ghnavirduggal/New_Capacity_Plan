import pytest

from tests.pg import admin_dsn_fixture


@pytest.fixture(scope="session")
def admin_dsn():
    yield from admin_dsn_fixture()
