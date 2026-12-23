"""Throwaway PostgreSQL for integration tests.

Uses $RLS_TEST_ADMIN_DSN (a superuser DSN, e.g. a CI service container) if set;
otherwise starts a local temporary cluster if PostgreSQL binaries exist;
otherwise tests depending on it are skipped.
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

import pytest

MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"


def _pg_bin() -> Path | None:
    found = shutil.which("pg_ctl")
    if found:
        return Path(found).parent
    candidates = sorted(glob.glob("/usr/lib/postgresql/*/bin/pg_ctl"))
    return Path(candidates[-1]).parent if candidates else None


def admin_dsn_fixture():
    if dsn := os.environ.get("RLS_TEST_ADMIN_DSN"):
        yield dsn
        return
    bindir = _pg_bin()
    if bindir is None:
        pytest.skip("PostgreSQL not available")
    # Not under pytest's tmp dir: its parents are mode 0700 and the server may
    # run as a different OS user.
    data = Path(tempfile.mkdtemp(prefix="capacity-pg-"))
    prefix: list[str] = []
    if os.geteuid() == 0:  # initdb refuses to run as root
        shutil.chown(data, "postgres", "postgres")
        prefix = ["runuser", "-u", "postgres", "--"]
    run = lambda *a: subprocess.run(prefix + list(a), check=True, capture_output=True)  # noqa: E731
    port = str(55400 + (os.getpid() % 90))
    run(str(bindir / "initdb"), "-D", str(data / "d"), "-U", "postgres", "--auth=trust")
    run(
        str(bindir / "pg_ctl"), "-D", str(data / "d"), "-w", "-l", str(data / "log"),
        "-o", f"-c listen_addresses='' -c unix_socket_directories={data} -p {port}",
        "start",
    )
    try:
        yield f"host={data} port={port} user=postgres dbname=postgres"
    finally:
        run(str(bindir / "pg_ctl"), "-D", str(data / "d"), "-m", "fast", "stop")
        shutil.rmtree(data, ignore_errors=True)


CREATED: list[tuple[str, str]] = []     # (admin DSN, database) made by this test session


def drop_created_databases() -> list[str]:
    """Drop every database this session created (RE12-4d: a full run against a long-lived dev
    server left dozens of capacity_test_* databases). Open sessions are ended first."""
    import psycopg

    dropped = []
    while CREATED:
        admin_dsn, name = CREATED.pop()
        try:
            with psycopg.connect(admin_dsn, autocommit=True) as c:
                c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                          (name,))
                c.execute(f"DROP DATABASE IF EXISTS {name}")
            dropped.append(name)
        except psycopg.Error:
            pass   # the server went away: nothing left to clean here
    return dropped


def create_database(admin_dsn: str, tenants: dict[str, str], before: str = "999") -> dict[str, str]:
    """Create a fresh migrated database; returns superuser and app DSNs. It is dropped when the
    test session ends (tests/conftest.py). `before` stops at an earlier schema: only migrations
    whose number is below it are applied (a migration test applies the rest itself)."""
    import psycopg
    import psycopg.sql

    name = f"capacity_test_{uuid.uuid4().hex[:8]}"
    CREATED.append((admin_dsn, name))
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        c.execute((MIGRATIONS / "000_bootstrap.sql").read_text())
        c.execute(f"CREATE DATABASE {name} OWNER capacity_owner ENCODING 'UTF8' TEMPLATE template0")
        c.execute(f"REVOKE ALL ON DATABASE {name} FROM PUBLIC")
        c.execute(f"GRANT CONNECT ON DATABASE {name} TO capacity_app")
        if pw := os.environ.get("RLS_TEST_APP_PASSWORD"):
            c.execute(psycopg.sql.SQL("ALTER ROLE capacity_app PASSWORD {}").format(psycopg.sql.Literal(pw)))
    base = psycopg.conninfo.conninfo_to_dict(admin_dsn)
    base["dbname"] = name
    su_dsn = psycopg.conninfo.make_conninfo(**base)
    with psycopg.connect(su_dsn, autocommit=True) as c:
        c.execute("SET ROLE capacity_owner")
        for path in sorted(MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql")):
            if "001" <= path.name[:3] < before:
                c.execute(path.read_text())
        c.execute("RESET ROLE")
        for key, label in tenants.items():
            c.execute("INSERT INTO app.tenants (tenant_key, name) VALUES (%s, %s)", (key, label))
    base["user"] = "capacity_app"
    base.pop("password", None)
    if "password" in psycopg.conninfo.conninfo_to_dict(admin_dsn):
        base["password"] = os.environ.get("RLS_TEST_APP_PASSWORD", "")
    return {"su": su_dsn, "app": psycopg.conninfo.make_conninfo(**base), "name": name}
