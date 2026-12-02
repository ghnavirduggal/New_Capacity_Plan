"""Database Row-Level Security tests.

These connect as the real runtime role (capacity_app) and prove that tenant,
group and role boundaries are enforced *by PostgreSQL itself*, independent of
the API code.

Uses $RLS_TEST_ADMIN_DSN (a superuser DSN, e.g. a CI service container) if set;
otherwise spins up a throwaway local cluster if PostgreSQL binaries are found;
otherwise the module is skipped.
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

psycopg = pytest.importorskip("psycopg")
from psycopg import errors  # noqa: E402

MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"
ISS = "https://idp.example.test/"


def _pg_bin() -> Path | None:
    found = shutil.which("pg_ctl")
    if found:
        return Path(found).parent
    candidates = sorted(glob.glob("/usr/lib/postgresql/*/bin/pg_ctl"))
    return Path(candidates[-1]).parent if candidates else None


@pytest.fixture(scope="module")
def admin_dsn():
    if dsn := os.environ.get("RLS_TEST_ADMIN_DSN"):
        yield dsn
        return
    bindir = _pg_bin()
    if bindir is None:
        pytest.skip("PostgreSQL not available")
    # Not under pytest's tmp dir: its parents are mode 0700, and the server may
    # run as a different OS user.
    data = Path(tempfile.mkdtemp(prefix="capacity-pg-"))
    prefix: list[str] = []
    if os.geteuid() == 0:  # initdb refuses to run as root
        shutil.chown(data, "postgres", "postgres")
        prefix = ["runuser", "-u", "postgres", "--"]
    run = lambda *a: subprocess.run(prefix + list(a), check=True, capture_output=True)  # noqa: E731
    run(str(bindir / "initdb"), "-D", str(data / "d"), "-U", "postgres", "--auth=trust")
    run(
        str(bindir / "pg_ctl"), "-D", str(data / "d"), "-w", "-l", str(data / "log"),
        "-o", f"-c listen_addresses='' -c unix_socket_directories={data} -p 55432",
        "start",
    )
    try:
        yield f"host={data} port=55432 user=postgres dbname=postgres"
    finally:
        run(str(bindir / "pg_ctl"), "-D", str(data / "d"), "-m", "fast", "stop")
        shutil.rmtree(data, ignore_errors=True)


@pytest.fixture(scope="module")
def db(admin_dsn):
    """Fresh database with migrations applied and a two-tenant data set."""
    name = f"capacity_test_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        c.execute((MIGRATIONS / "000_bootstrap.sql").read_text())
        c.execute(f"CREATE DATABASE {name} OWNER capacity_owner")
        c.execute(f"REVOKE ALL ON DATABASE {name} FROM PUBLIC")
        c.execute(f"GRANT CONNECT ON DATABASE {name} TO capacity_app")
    base = psycopg.conninfo.conninfo_to_dict(admin_dsn)
    base["dbname"] = name
    su_dsn = psycopg.conninfo.make_conninfo(**base)

    ids = {k: str(uuid.uuid4()) for k in ("tA", "tB", "gA1", "gA2", "gB1", "alice", "bob", "dave", "carol", "eve")}
    with psycopg.connect(su_dsn, autocommit=True) as c:
        c.execute("SET ROLE capacity_owner")
        c.execute((MIGRATIONS / "001_init.sql").read_text())
        c.execute("RESET ROLE")
        # Seed as superuser (bypasses RLS).
        c.execute("INSERT INTO app.tenants (id, name) VALUES (%s,'Tenant A'), (%s,'Tenant B')", (ids["tA"], ids["tB"]))
        c.execute(
            "INSERT INTO app.planning_groups (id, tenant_id, name) VALUES (%s,%s,'A1'),(%s,%s,'A2'),(%s,%s,'B1')",
            (ids["gA1"], ids["tA"], ids["gA2"], ids["tA"], ids["gB1"], ids["tB"]),
        )
        for user, tenant, active in [("alice", "tA", True), ("bob", "tA", True), ("dave", "tA", True), ("carol", "tB", True), ("eve", "tA", False)]:
            c.execute(
                "INSERT INTO app.users (id, tenant_id, idp_issuer, idp_subject, is_active) VALUES (%s,%s,%s,%s,%s)",
                (ids[user], ids[tenant], ISS, user, active),
            )
        for user, tenant, group, role in [
            ("alice", "tA", "gA1", "capacity.planner"),
            ("alice", "tA", "gA2", "capacity.viewer"),
            ("bob", "tA", "gA1", "capacity.viewer"),
            ("dave", "tA", "gA1", "capacity.admin"),
            ("carol", "tB", "gB1", "capacity.admin"),
            ("eve", "tA", "gA1", "capacity.admin"),
        ]:
            c.execute(
                "INSERT INTO app.memberships (tenant_id, user_id, group_id, role) VALUES (%s,%s,%s,%s)",
                (ids[tenant], ids[user], ids[group], role),
            )
        # Pre-existing plan in tenant B, and one in A2.
        for pid, tenant, group, owner in [("pB", "tB", "gB1", "carol"), ("pA2", "tA", "gA2", "dave")]:
            ids[pid] = str(uuid.uuid4())
            c.execute(
                "INSERT INTO app.plans (id, tenant_id, group_id, name, settings, created_by) VALUES (%s,%s,%s,%s,'{}',%s)",
                (ids[pid], ids[tenant], ids[group], pid, ids[owner]),
            )

    base["user"] = "capacity_app"
    app_dsn = psycopg.conninfo.make_conninfo(**base)
    yield {"ids": ids, "app_dsn": app_dsn, "su_dsn": su_dsn}


class AppSession:
    """Mimics what the API does per request: one transaction, context set first."""

    def __init__(self, db, subject: str | None):
        self.conn = psycopg.connect(db["app_dsn"])
        self.ids = db["ids"]
        if subject:
            self.conn.execute("SELECT * FROM app.begin_request(%s, %s)", (ISS, subject))

    def q(self, sql, params=()):
        return self.conn.execute(sql, params).fetchall()

    def close(self):
        self.conn.rollback()
        self.conn.close()


@pytest.fixture
def as_user(db):
    sessions = []

    def factory(subject):
        s = AppSession(db, subject)
        sessions.append(s)
        return s

    yield factory
    for s in sessions:
        s.close()


def _insert_plan(s: AppSession, group: str, owner: str, tenant: str = "tA"):
    return s.q(
        "INSERT INTO app.plans (tenant_id, group_id, name, settings, created_by) VALUES (%s,%s,'p','{}',%s) RETURNING id",
        (s.ids[tenant], s.ids[group], s.ids[owner]),
    )[0][0]


# ---------------------------------------------------------------------------

def test_fail_closed_without_context(as_user):
    s = as_user(None)
    for table in ("tenants", "users", "planning_groups", "memberships", "plans", "forecasts"):
        assert s.q(f"SELECT * FROM app.{table}") == [], table


def test_unknown_or_inactive_user_rejected(db):
    for subject in ("mallory", "eve"):
        with psycopg.connect(db["app_dsn"]) as c, pytest.raises(errors.InvalidAuthorizationSpecification):
            c.execute("SELECT * FROM app.begin_request(%s, %s)", (ISS, subject))


def test_tenant_isolation(as_user):
    s = as_user("alice")
    ids = s.ids
    tenants = {r[0] for r in s.q("SELECT id::text FROM app.tenants")}
    assert tenants == {ids["tA"]}
    plans = {r[0] for r in s.q("SELECT id::text FROM app.plans")}
    assert ids["pB"] not in plans
    # Even targeting the row by id does nothing.
    assert s.q("UPDATE app.plans SET name='x' WHERE id=%s RETURNING id", (ids["pB"],)) == []
    assert s.q("DELETE FROM app.plans WHERE id=%s RETURNING id", (ids["pB"],)) == []


def test_cannot_insert_into_other_tenant(as_user):
    s = as_user("alice")
    with pytest.raises(errors.InsufficientPrivilege):
        _insert_plan(s, "gB1", "alice", tenant="tB")


def test_group_scoping(as_user):
    s = as_user("bob")  # viewer of A1 only
    assert {r[0] for r in s.q("SELECT name FROM app.planning_groups")} == {"A1"}
    assert s.q("SELECT id FROM app.plans WHERE id=%s", (s.ids["pA2"],)) == []


def test_viewer_cannot_write(as_user):
    s = as_user("bob")
    with pytest.raises(errors.InsufficientPrivilege):
        _insert_plan(s, "gA1", "bob")


def test_planner_writes_only_where_planner(as_user):
    s = as_user("alice")
    assert _insert_plan(s, "gA1", "alice")
    s.conn.rollback()
    s.conn.execute("SELECT * FROM app.begin_request(%s, %s)", (ISS, "alice"))
    with pytest.raises(errors.InsufficientPrivilege):
        _insert_plan(s, "gA2", "alice")  # only viewer there


def test_cannot_impersonate_creator(as_user):
    s = as_user("alice")
    with pytest.raises(errors.InsufficientPrivilege):
        _insert_plan(s, "gA1", "dave")


def test_planner_can_view_but_not_delete_others_plan(as_user):
    s = as_user("alice")
    assert s.q("SELECT id FROM app.plans WHERE id=%s", (s.ids["pA2"],))  # viewer in A2
    assert s.q("DELETE FROM app.plans WHERE id=%s RETURNING id", (s.ids["pA2"],)) == []
    assert s.q("UPDATE app.plans SET name='x' WHERE id=%s RETURNING id", (s.ids["pA2"],)) == []


def test_ownership_columns_immutable(as_user):
    s = as_user("dave")
    pid = _insert_plan(s, "gA1", "dave")
    with pytest.raises(errors.InsufficientPrivilege):
        s.q("UPDATE app.plans SET created_by=%s WHERE id=%s", (s.ids["alice"], pid))


def test_cannot_move_row_to_unauthorised_group(as_user):
    s = as_user("alice")
    pid = _insert_plan(s, "gA1", "alice")
    with pytest.raises(errors.InsufficientPrivilege):
        s.q("UPDATE app.plans SET group_id=%s WHERE id=%s", (s.ids["gA2"], pid))


def test_cannot_spoof_context_to_bypass(as_user):
    """Setting GUCs directly only re-scopes to a *real* membership set; an attacker
    still can't read another tenant unless they also hold memberships there."""
    s = as_user("alice")
    s.q("SELECT set_config('app.tenant_id', %s, true)", (s.ids["tB"],))
    assert s.q("SELECT id FROM app.plans WHERE id=%s", (s.ids["pB"],)) == []


def test_audit_trail_written_and_append_only(db, as_user):
    s = as_user("dave")
    pid = _insert_plan(s, "gA1", "dave")
    rows = s.q("SELECT action, user_id::text FROM app.audit_log WHERE row_id=%s", (str(pid),))
    assert rows == [("INSERT", s.ids["dave"])]
    with pytest.raises(errors.InsufficientPrivilege):
        s.q("DELETE FROM app.audit_log")


def test_app_cannot_forge_audit_or_alter_schema(as_user):
    s = as_user("dave")
    with pytest.raises(errors.InsufficientPrivilege):
        s.q("INSERT INTO app.audit_log (action, table_name) VALUES ('X','Y')")
    s.conn.rollback()
    with pytest.raises(errors.InsufficientPrivilege):
        s.conn.execute("ALTER TABLE app.plans DISABLE ROW LEVEL SECURITY")


def test_non_admin_cannot_read_audit(as_user):
    s = as_user("alice")
    assert s.q("SELECT * FROM app.audit_log") == []


def test_superuser_owner_role_flags(db):
    with psycopg.connect(db["su_dsn"]) as c:
        rows = dict(c.execute(
            "SELECT rolname, rolbypassrls OR rolsuper FROM pg_roles WHERE rolname IN ('capacity_app','capacity_owner')"
        ).fetchall())
        assert rows == {"capacity_app": False, "capacity_owner": False}
        forced = c.execute(
            "SELECT bool_and(relrowsecurity AND relforcerowsecurity) FROM pg_class c "
            "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='app' AND c.relkind='r'"
        ).fetchone()[0]
        assert forced
