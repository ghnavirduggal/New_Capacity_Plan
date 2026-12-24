"""Database Row-Level Security tests.

Connect as the real runtime role (capacity_app) and prove that tenant,
business-area and role boundaries are enforced by PostgreSQL itself,
independently of the API code.
"""

from __future__ import annotations

import json

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg import errors  # noqa: E402

from tests.pg import create_database  # noqa: E402

ISS = "https://idp.example.test/"
VIEW, PLAN, ADMIN = "capacity.viewer", "capacity.planner", "capacity.admin"

# subject -> (tenant, roles)
PEOPLE = {
    "alice": ("org-a", [f"{PLAN}@Retail", f"{VIEW}@Cards"]),
    "bob": ("org-a", [f"{VIEW}@Retail"]),
    "dave": ("org-a", [ADMIN]),
    "erin": ("org-a", [PLAN]),
    "nora": ("org-a", []),
    "carol": ("org-b", [ADMIN]),
}


@pytest.fixture(scope="module")
def db(admin_dsn):
    dsns = create_database(admin_dsn, {"org-a": "Org A", "org-b": "Org B"})
    for subject in PEOPLE:  # first sign-in provisions each user (committed)
        with Session(dsns, subject) as s:
            s.conn.commit()
    # Seed one plan per tenant/BA through the app role itself (as admins).
    ids = {}
    for subject, ba, key in [("dave", "Retail", "retail"), ("dave", "Cards", "cards"), ("carol", "Retail", "b_retail")]:
        with Session(dsns, subject) as s:
            ids[key] = s.one(
                "INSERT INTO app.plans (business_area, plan_name, plan_type, start_week, end_week, created_by)"
                " VALUES (%s, %s, 'FTE Demand Based', '2026-01-05', '2026-03-30', app.current_user_id()) RETURNING id",
                (ba, key),
            )
            s.conn.execute("INSERT INTO app.plan_tables (plan_id, name, rows) VALUES (%s, 'notes', '[]')", (ids[key],))
            s.conn.commit()
    with Session(dsns, "carol") as s:
        s.conn.execute("INSERT INTO app.datasets (kind, scope_key, rows) VALUES ('roster', 'global', '[{\"brid\": \"B1\"}]')")
        s.conn.commit()
    dsns["ids"] = ids
    return dsns


class Session:
    """Mimics one API request: one transaction, context established first."""

    def __init__(self, dsns, subject: str | None):
        self.conn = psycopg.connect(dsns["app"])
        if subject:
            tenant, roles = PEOPLE[subject]
            self.conn.execute(
                "SELECT * FROM app.begin_request(%s, %s, %s, %s, %s, %s)",
                (ISS, subject, tenant, subject.title(), f"{subject}@example.test", roles),
            )

    def q(self, sql, params=()):
        cur = self.conn.execute(sql, params)
        return cur.fetchall() if cur.description else []

    def one(self, sql, params=()):
        return self.conn.execute(sql, params).fetchone()[0]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.conn.rollback()
        self.conn.close()


def plan_names(s):
    return {r[0] for r in s.q("SELECT plan_name FROM app.plans")}


def insert_plan(s, ba="Retail", name="x", created_by="app.current_user_id()"):
    return s.one(
        "INSERT INTO app.plans (business_area, plan_name, plan_type, start_week, end_week, status, is_current, created_by)"
        f" VALUES (%s, %s, 'Volume Based', '2026-01-05', '2026-02-02', 'draft', false, {created_by}) RETURNING id",
        (ba, name),
    )


# ---------------------------------------------------------------------------

def test_fail_closed_without_context(db):
    with Session(db, None) as s:
        for table in ("tenants", "users", "memberships", "plans", "plan_tables", "datasets", "activity", "audit_log"):
            assert s.q(f"SELECT * FROM app.{table}") == [], table


def test_unknown_tenant_rejected(db):
    with psycopg.connect(db["app"]) as c, pytest.raises(errors.InvalidAuthorizationSpecification):
        c.execute("SELECT * FROM app.begin_request(%s,%s,%s,%s,%s,%s)", (ISS, "zed", "org-zzz", "", "", [ADMIN]))


def test_user_cannot_hop_tenants(db):
    with psycopg.connect(db["app"]) as c, pytest.raises(errors.InvalidAuthorizationSpecification):
        c.execute("SELECT * FROM app.begin_request(%s,%s,%s,%s,%s,%s)", (ISS, "alice", "org-b", "", "", [ADMIN]))


def test_jit_provisioning_syncs_roles_from_token(db):
    with Session(db, "alice") as s:
        rows = set(s.q("SELECT business_area, role FROM app.memberships"))
        assert rows == {("Retail", PLAN), ("Cards", VIEW)}
    # Roles removed at the IdP disappear on the next request.
    with psycopg.connect(db["app"]) as c:
        c.execute("SELECT * FROM app.begin_request(%s,%s,%s,%s,%s,%s)", (ISS, "alice", "org-a", "", "", [f"{VIEW}@Retail"]))
        assert c.execute("SELECT business_area, role FROM app.memberships").fetchall() == [("Retail", VIEW)]
        c.rollback()


def test_tenant_isolation(db):
    with Session(db, "carol") as s:  # admin of org-b
        assert plan_names(s) == {"b_retail"}
        assert s.q("SELECT kind FROM app.datasets") == [("roster",)]
    with Session(db, "dave") as s:  # admin of org-a
        assert plan_names(s) == {"retail", "cards"}
        assert s.q("SELECT kind FROM app.datasets") == []
        assert s.q("UPDATE app.plans SET plan_name='x' WHERE id=%s RETURNING id", (db["ids"]["b_retail"],)) == []


def test_business_area_scoping(db):
    with Session(db, "bob") as s:  # viewer of Retail only
        assert plan_names(s) == {"retail"}
        assert s.q("SELECT name FROM app.plan_tables WHERE plan_id=%s", (db["ids"]["cards"],)) == []
    with Session(db, "nora") as s:  # no roles at all
        assert plan_names(s) == set()
        assert s.q("SELECT * FROM app.datasets") == []


def test_viewer_cannot_write(db):
    with Session(db, "bob") as s:
        with pytest.raises(errors.InsufficientPrivilege):
            insert_plan(s)
    with Session(db, "bob") as s:
        assert s.q("UPDATE app.plans SET plan_name='x' WHERE id=%s RETURNING id", (db["ids"]["retail"],)) == []
    with Session(db, "bob") as s:
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("INSERT INTO app.plan_tables (plan_id, name) VALUES (%s, 'fw')", (db["ids"]["retail"],))
    with Session(db, "bob") as s:
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("INSERT INTO app.datasets (kind, rows) VALUES ('budget', '[]')")


def test_planner_limited_to_their_business_area(db):
    with Session(db, "alice") as s:
        assert insert_plan(s, "Retail")
        s.q("INSERT INTO app.plan_tables (plan_id, name, rows) VALUES (%s, 'fw', '[]') ON CONFLICT DO NOTHING", (db["ids"]["retail"],))
    with Session(db, "alice") as s:
        with pytest.raises(errors.InsufficientPrivilege):
            insert_plan(s, "Cards")  # only viewer there
    with Session(db, "alice") as s:
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("UPDATE app.plans SET business_area='Cards' WHERE id=%s", (db["ids"]["retail"],))


def test_cannot_impersonate_creator(db):
    with Session(db, "alice") as s:
        dave = s.one("SELECT id FROM app.users WHERE idp_subject='dave'")
        with pytest.raises(errors.InsufficientPrivilege):
            insert_plan(s, created_by=f"'{dave}'::uuid")


def test_soft_delete_rules(db):
    with Session(db, "erin") as s:  # direct soft-delete is never allowed
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("UPDATE app.plans SET deleted_at=now() WHERE id=%s", (db["ids"]["retail"],))
    with Session(db, "erin") as s:  # tenant-wide planner, but not the creator
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("SELECT app.soft_delete_plan(%s)", (db["ids"]["retail"],))
    with Session(db, "bob") as s:  # can't see Cards: behaves as not found
        assert s.one("SELECT app.soft_delete_plan(%s)", (db["ids"]["cards"],)) is False
    with Session(db, "carol") as s:  # other tenant: not found
        assert s.one("SELECT app.soft_delete_plan(%s)", (db["ids"]["retail"],)) is False
    with Session(db, "erin") as s:  # the creator may soft-delete their own plan
        pid = insert_plan(s, name="mine")
        assert s.one("SELECT app.soft_delete_plan(%s)", (pid,)) is True
        assert pid not in {r[0] for r in s.q("SELECT id FROM app.plans")}
    with Session(db, "dave") as s:  # plans are never hard-deleted, whatever the role
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("DELETE FROM app.plans WHERE id=%s", (db["ids"]["retail"],))


def test_history_plans_are_locked(db):
    with Session(db, "dave") as s:
        pid = insert_plan(s, name="old")
        s.q("INSERT INTO app.plan_tables (plan_id, name) VALUES (%s, 'fw')", (pid,))
        s.q("UPDATE app.plans SET status='history', is_current=false WHERE id=%s", (pid,))
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("UPDATE app.plans SET plan_name='new' WHERE id=%s", (pid,))
    with Session(db, "dave") as s:
        pid = insert_plan(s, name="old2")
        s.q("UPDATE app.plans SET status='history' WHERE id=%s", (pid,))
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("INSERT INTO app.plan_tables (plan_id, name) VALUES (%s, 'hc')", (pid,))


def test_ownership_columns_immutable(db):
    with Session(db, "dave") as s:
        alice = s.one("SELECT id FROM app.users WHERE idp_subject='alice'")
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("UPDATE app.plans SET created_by=%s WHERE id=%s", (alice, db["ids"]["retail"]))


def test_tenant_id_is_server_stamped(db):
    with Session(db, "dave") as s:
        other = s.one("SELECT %s::uuid", ("00000000-0000-0000-0000-000000000000",))
        with pytest.raises((errors.InsufficientPrivilege, errors.ForeignKeyViolation)):
            s.q("INSERT INTO app.plans (tenant_id, business_area, plan_name, plan_type, start_week, end_week, created_by)"
                " VALUES (%s, 'Retail', 'x', 'FTE Based', '2026-01-05', '2026-01-12', app.current_user_id())", (other,))


def test_registry_datasets_admin_only(db):
    with Session(db, "erin") as s:
        s.q("INSERT INTO app.datasets (kind, scope_key, rows) VALUES ('budget', 'Retail|X|Voice', '[]')")
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("INSERT INTO app.datasets (kind, rows) VALUES ('dimension_registry', '[]')")
    with Session(db, "dave") as s:
        s.q("INSERT INTO app.datasets (kind, rows) VALUES ('dimension_registry', '[]')")


def test_users_can_only_edit_own_profile(db):
    with Session(db, "bob") as s:
        assert s.q("UPDATE app.users SET display_name='Bobby' WHERE idp_subject='bob' RETURNING 1") == [(1,)]
        assert s.q("UPDATE app.users SET display_name='Hacked' WHERE idp_subject='alice' RETURNING 1") == []
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("UPDATE app.users SET email='x@evil.test' WHERE idp_subject='bob'")


def test_spoofed_context_gives_no_access(db):
    with Session(db, "alice") as s:
        s.q("SELECT set_config('app.tenant_id', (SELECT '00000000-0000-0000-0000-000000000001'), true)")
        assert plan_names(s) == set()


def test_activity_written_as_self_only(db):
    with Session(db, "alice") as s:
        s.q("INSERT INTO app.activity (actor_id, action, plan_id) VALUES (app.current_user_id(), 'viewed', %s)", (db["ids"]["retail"],))
        dave = s.one("SELECT id FROM app.users WHERE idp_subject='dave'")
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("INSERT INTO app.activity (actor_id, action) VALUES (%s, 'forged')", (dave,))


def test_audit_trail_append_only_and_unforgeable(db):
    with Session(db, "dave") as s:
        pid = insert_plan(s, name="audited")
        rows = s.q("SELECT action, table_name FROM app.audit_log WHERE row_id=%s", (str(pid),))
        assert ("INSERT", "plans") in rows
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("DELETE FROM app.audit_log")
    with Session(db, "dave") as s:
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("INSERT INTO app.audit_log (action, table_name) VALUES ('X','Y')")
    with Session(db, "dave") as s:
        with pytest.raises(errors.InsufficientPrivilege):
            s.conn.execute("ALTER TABLE app.plans DISABLE ROW LEVEL SECURITY")
    with Session(db, "alice") as s:
        assert s.q("SELECT * FROM app.audit_log") == []  # not a tenant admin


def test_role_flags_and_forced_rls(db):
    with psycopg.connect(db["su"]) as c:
        rows = dict(c.execute(
            "SELECT rolname, rolbypassrls OR rolsuper FROM pg_roles WHERE rolname IN ('capacity_app','capacity_owner')"
        ).fetchall())
        assert rows == {"capacity_app": False, "capacity_owner": False}
        assert c.execute(
            "SELECT bool_and(relrowsecurity AND relforcerowsecurity) FROM pg_class c "
            "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='app' AND c.relkind='r'"
        ).fetchone()[0]


def test_concurrent_first_sign_in_creates_one_user(db):
    """A new user's first page load fires parallel requests; none may fail."""
    import threading

    barrier = threading.Barrier(8, timeout=30)      # a failed connection fails the test, it does not hang it
    errors: list[Exception] = []
    ids: set[str] = set()

    def sign_in():
        try:
            with psycopg.connect(db["app"]) as c:
                barrier.wait()
                row = c.execute("SELECT user_id::text FROM app.begin_request(%s,%s,%s,%s,%s,%s)",
                                (ISS, "newbie", "org-a", "Newbie", "newbie@example.test", [VIEW])).fetchone()
                ids.add(row[0])
                c.commit()
        except Exception as exc:  # collected and asserted below
            errors.append(exc)

    threads = [threading.Thread(target=sign_in) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(ids) == 1
    with Session(db, "dave") as s:
        assert s.one("SELECT count(*) FROM app.users WHERE idp_subject = 'newbie'") == 1


def test_business_area_datasets_need_that_business_area(db):
    """R-1: rows keyed to a business area need planner rights there (case-insensitive)."""
    with Session(db, "alice") as s:
        s.q("INSERT INTO app.datasets (kind, scope_key, rows) VALUES ('fte_demand', 'Retail|Cards|Voice', '[]')")
    for key in ("Cards|X|Voice", "cards|X|Voice", " CARDS |X", "Cards"):
        with Session(db, "alice") as s:
            with pytest.raises(errors.InsufficientPrivilege):
                s.q("INSERT INTO app.datasets (kind, scope_key, rows) VALUES ('fte_demand', %s, '[]')", (key,))
    with Session(db, "erin") as s:  # tenant-wide planner
        s.q("INSERT INTO app.datasets (kind, scope_key, rows) VALUES ('fte_demand', 'Cards|X|Voice', '[]')")
        s.conn.commit()
    with Session(db, "alice") as s:  # cannot change or delete another business area's rows either
        assert s.q("UPDATE app.datasets SET rows='[1]' WHERE scope_key='Cards|X|Voice' RETURNING kind") == []
        assert s.q("DELETE FROM app.datasets WHERE scope_key='Cards|X|Voice' RETURNING kind") == []


def test_registry_is_tenant_admin_only(db):
    """R-21: a business-area admin cannot write the tenant-wide dimension registry."""
    with Session(db, "dave") as s:
        _as_other(s, "baadmin", [f"{ADMIN}@Retail"])
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("INSERT INTO app.datasets (kind, rows) VALUES ('dimension_registry', '[]')")


def test_one_current_plan_per_scope(db):
    """R-19: the database refuses a second live current plan for the same scope."""
    with Session(db, "dave") as s:
        insert_plan(s, "Retail", name="uniq-1")
        s.q("UPDATE app.plans SET sub_business_area='Uniq', status='current', is_current=true WHERE plan_name='uniq-1'")
        s.q("INSERT INTO app.plans (business_area, sub_business_area, plan_name, plan_type, start_week, end_week, status, is_current, created_by)"
            " VALUES ('retail', 'uniq', 'uniq-2', 'Volume Based', '2026-01-05', '2026-02-02', 'draft', false, app.current_user_id())")
        with pytest.raises(errors.UniqueViolation):
            s.q("UPDATE app.plans SET status='current', is_current=true WHERE plan_name='uniq-2'")


def _as_other(s, subject, roles):
    """Switch an open session to another (provisioned on first use) identity in org-a."""
    s.conn.execute("SELECT * FROM app.begin_request(%s,%s,%s,%s,%s,%s)",
                   (ISS, subject, "org-a", subject.title(), f"{subject}@example.test", roles))


def test_tenant_wide_datasets_need_tenant_admin(db):
    """Decision R-1: data not keyed to a business area is writable by tenant admins only."""
    for subject, roles in (("erin", None), ("alice", None), ("ba-admin", [f"{ADMIN}@Retail"])):
        for kind, key in (("roster_wide", "global"), ("settings", "global"), ("holidays", "location|UK"),
                          ("shrinkage_weekly", "global"), ("ts_voice_forecast", "global"), ("new_hire", "global")):
            with Session(db, "dave" if roles else subject) as s:
                if roles:
                    _as_other(s, subject, roles)
                assert s.one("SELECT app.can_write_dataset(%s, %s)", (kind, key)) is False
                with pytest.raises(errors.InsufficientPrivilege):
                    s.q("INSERT INTO app.datasets (kind, scope_key, rows) VALUES (%s, %s, '[]')", (kind, key))
    with Session(db, "dave") as s:
        s.q("INSERT INTO app.datasets (kind, scope_key, rows) VALUES ('holidays', 'location|UK', '[]')")
        s.conn.commit()
    with Session(db, "erin") as s:  # nor can a tenant-wide planner change or remove it
        assert s.q("UPDATE app.datasets SET rows='[1]' WHERE kind='holidays' AND scope_key='location|UK' RETURNING kind") == []
        assert s.q("DELETE FROM app.datasets WHERE kind='holidays' AND scope_key='location|UK' RETURNING kind") == []


def test_business_area_datasets_are_read_only_inside_that_business_area(db):
    """Decision R-2: business-area keyed data is visible only to people with a role there;
    tenant-wide data stays readable (plans need it)."""
    with Session(db, "dave") as s:
        s.q("INSERT INTO app.datasets (kind, scope_key, rows) VALUES ('fte_demand', 'Cards|Read|Voice', '[1]')")
        s.q("INSERT INTO app.datasets (kind, scope_key, rows) VALUES ('fte_demand', 'retail|Read|Voice', '[1]')")
        s.q("INSERT INTO app.datasets (kind, scope_key, rows) VALUES ('settings', 'location|Read', '[]')")
        s.q("INSERT INTO app.activity (actor_id, action, payload) VALUES (app.current_user_id(), 'cards upload', '{\"scope\": \"Cards|Read|Voice\"}')")
        s.q("INSERT INTO app.activity (actor_id, action, payload) VALUES (app.current_user_id(), 'org upload', '{\"scope\": \"global\"}')")
        # A line with no plan and no scope is for tenant admins only (RA12-3, migration 024).
        s.q("INSERT INTO app.activity (actor_id, action, payload) VALUES (app.current_user_id(), 'unscoped line', '{}')")
        s.conn.commit()
    keys = "SELECT scope_key FROM app.datasets WHERE scope_key LIKE '%%Read%%' ORDER BY 1"
    acts = "SELECT action FROM app.activity WHERE action IN ('cards upload', 'org upload', 'unscoped line') ORDER BY 1"
    with Session(db, "bob") as s:  # viewer of Retail only
        assert [r[0] for r in s.q(keys)] == ["location|Read", "retail|Read|Voice"]
        assert [r[0] for r in s.q(acts)] == ["org upload"]
    with Session(db, "alice") as s:  # planner of Retail, viewer of Cards
        assert [r[0] for r in s.q(keys)] == ["Cards|Read|Voice", "location|Read", "retail|Read|Voice"]
        assert [r[0] for r in s.q(acts)] == ["cards upload", "org upload"]


def test_business_area_admin_tags_own_scopes_only(db):
    """Decision R-21: scope tags are per scope, editable by that business area's admins."""
    with Session(db, "dave") as s:
        _as_other(s, "ba-admin", [f"{ADMIN}@Retail"])
        s.q("INSERT INTO app.datasets (kind, scope_key, rows) VALUES ('scope_dimensions', 'retail|cards|voice', '[{}]')")
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("INSERT INTO app.datasets (kind, scope_key, rows) VALUES ('scope_dimensions', 'cards|x|voice', '[{}]')")
    with Session(db, "alice") as s:  # a planner is not an admin
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("INSERT INTO app.datasets (kind, scope_key, rows) VALUES ('scope_dimensions', 'retail|cards|voice', '[{}]')")


def test_personal_whatif_rows_are_private(db):
    """Decision R-18: a what-if row belongs to one person and is invisible to everyone else."""
    pid = db["ids"]["retail"]
    with Session(db, "alice") as s:
        s.q("INSERT INTO app.plan_whatif (plan_id, user_id, overrides) VALUES (%s, app.current_user_id(), '{\"vol_delta\": 5}')", (pid,))
        s.conn.commit()
    with Session(db, "bob") as s:  # viewer of the plan, but not Alice
        assert s.q("SELECT overrides FROM app.plan_whatif") == []
        assert s.q("UPDATE app.plan_whatif SET overrides='{}' RETURNING plan_id") == []
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("INSERT INTO app.plan_whatif (plan_id, user_id, overrides) VALUES (%s, (SELECT id FROM app.users WHERE idp_subject='alice'), '{}')", (pid,))
        s.conn.rollback()
    with Session(db, "bob") as s:  # but may keep their own
        s.q("INSERT INTO app.plan_whatif (plan_id, user_id, overrides) VALUES (%s, app.current_user_id(), '{}')", (pid,))
    with Session(db, "alice") as s:
        assert s.q("SELECT overrides FROM app.plan_whatif") == [({"vol_delta": 5},)]
    with Session(db, "carol") as s:  # other tenant
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("INSERT INTO app.plan_whatif (plan_id, user_id, overrides) VALUES (%s, app.current_user_id(), '{}')", (pid,))


def test_personal_whatif_migration_keeps_existing_whatifs(admin_dsn):
    """Migration 006 copies a plan-wide what-if to the person who applied it."""
    from pathlib import Path

    dsns = create_database(admin_dsn, {"org-a": "Org A"})
    with Session(dsns, "alice") as s:
        pid = s.one("INSERT INTO app.plans (business_area, plan_name, plan_type, start_week, end_week, created_by)"
                    " VALUES ('Retail', 'm', 'FTE Demand Based', '2026-01-05', '2026-03-30', app.current_user_id()) RETURNING id")
        s.q("INSERT INTO app.plan_tables (plan_id, name, rows) VALUES (%s, 'whatif', '{\"vol_delta\": 7}')", (pid,))
        s.conn.commit()
    with psycopg.connect(dsns["su"], autocommit=True) as c:  # back to the pre-006 state, then apply 006
        c.execute("DROP TABLE app.plan_whatif")
        c.execute("SET ROLE capacity_owner")
        c.execute((Path(__file__).resolve().parents[2] / "db" / "migrations" / "006_personal_whatif.sql").read_text())
    with Session(dsns, "alice") as s:
        assert s.q("SELECT plan_id, overrides FROM app.plan_whatif") == [(pid, {"vol_delta": 7})]
        assert s.one("SELECT relforcerowsecurity FROM pg_class WHERE oid = 'app.plan_tables'::regclass") is True
    with Session(dsns, "bob") as s:
        assert s.q("SELECT 1 FROM app.plan_whatif") == []


def test_activity_backfill_scopes_lines_written_before_024(admin_dsn):
    """B10-5: 024's two backfills ran under FORCE ROW LEVEL SECURITY with no request context and
    changed nothing, so earlier upload and "deleted plan" lines vanished for everyone but the
    admins. 026 repeats them, and leaves every other unscoped line to the admins."""
    from tests.pg import MIGRATIONS

    dsns = create_database(admin_dsn, {"org-a": "Org A", "org-b": "Org B"}, before="024")
    for subject in PEOPLE:
        with Session(dsns, subject) as s:
            s.conn.commit()

    def visible(subject):
        with Session(dsns, subject) as s:
            return {r[0] for r in s.q("SELECT payload->>'m' FROM app.activity")}

    with psycopg.connect(dsns["su"], autocommit=True) as c:
        who = {k: (t, u) for k, t, u in c.execute("SELECT idp_subject, tenant_id, id FROM app.users").fetchall()}

        def plan(subject, ba):
            return c.execute("INSERT INTO app.plans (tenant_id, business_area, plan_name, plan_type, start_week, end_week,"
                             " created_by, deleted_at) VALUES (%s, %s, 'p', 'FTE Demand Based', '2026-01-05', '2026-03-30', %s, now())"
                             " RETURNING id", (who[subject][0], ba, who[subject][1])).fetchone()[0]

        def line(subject, action, m, **payload):
            c.execute("INSERT INTO app.activity (tenant_id, actor_id, action, payload) VALUES (%s, %s, %s, %s)",
                      (*who[subject], action, json.dumps({"m": m, **payload})))

        line("dave", "deleted plan", "retail", plan_id=plan("dave", "Retail"))
        line("dave", "deleted plan", "area named Global", plan_id=plan("dave", "Global"))
        line("dave", "deleted plan", "area named like a scope", plan_id=plan("dave", "Retail|X"))
        line("dave", "deleted plan", "bad plan id", plan_id="x1")
        line("dave", "deleted plan", "other tenant's plan", plan_id=plan("carol", "Retail"))
        for action in ("uploaded headcount", "saved roster", "saved new hire classes", "uploaded shrinkage"):
            line("dave", action, action)
        line("dave", "revoked API key", "key")
        line("dave", "saved roster", "already admin", scope="admin")
        line("carol", "uploaded headcount", "org-b upload")

        lines = "SELECT id, payload FROM app.activity ORDER BY id"
        c.execute("SET ROLE capacity_owner")
        for path in sorted(MIGRATIONS.glob("0[0-9][0-9]_*.sql")):
            if path.name >= "024":
                c.execute(path.read_text())
        c.execute("RESET ROLE")
        after = c.execute(lines).fetchall()
        c.execute("SET ROLE capacity_owner")
        c.execute((MIGRATIONS / "026_activity_backfill.sql").read_text())    # a second run changes nothing
        c.execute("RESET ROLE")
        assert c.execute(lines).fetchall() == after
        assert c.execute("SELECT bool_and(relrowsecurity AND relforcerowsecurity) FROM pg_class"
                         " WHERE oid IN ('app.activity'::regclass, 'app.plans'::regclass)").fetchone()[0] is True

    uploads = {"uploaded headcount", "saved roster", "saved new hire classes", "uploaded shrinkage"}
    assert {p["m"]: p["scope"] for _id, p in after if "scope" in p} == {
        "retail": "Retail", "already admin": "admin", "org-b upload": "global", **dict.fromkeys(uploads, "global")}
    assert visible("bob") == uploads | {"retail"}      # viewer of Retail
    with Session(dsns, None) as s:                     # viewer of Cards only: no Retail line
        s.q("SELECT * FROM app.begin_request(%s, 'cards-only', 'org-a', '', '', %s)", (ISS, [f"{VIEW}@Cards"]))
        assert {r[0] for r in s.q("SELECT payload->>'m' FROM app.activity")} == uploads
    assert visible("dave") == {p["m"] for _id, p in after} - {"org-b upload"}
    assert visible("carol") == {"org-b upload"}


def test_deflection_initiatives_follow_business_area_rules(db):
    """Deflection initiatives (datasets kind deflection_initiatives, key = business area):
    planners of that BA write, its viewers read, other BAs and tenants see nothing."""
    row = '[{"id": "bot", "name": "Bot", "channel": "Voice", "start_date": "2030-01-07", "target_pct": 10}]'
    with Session(db, "alice") as s:   # planner in Retail, viewer in Cards
        s.q("INSERT INTO app.datasets (kind, scope_key, rows) VALUES ('deflection_initiatives', 'Retail', %s)", (row,))
        s.conn.commit()
    with Session(db, "alice") as s:
        with pytest.raises(errors.InsufficientPrivilege):
            s.q("INSERT INTO app.datasets (kind, scope_key, rows) VALUES ('deflection_initiatives', 'Cards', %s)", (row,))
    with Session(db, "bob") as s:     # viewer in Retail: reads, cannot change
        assert s.one("SELECT count(*) FROM app.datasets WHERE kind = 'deflection_initiatives'") == 1
        s.q("UPDATE app.datasets SET rows = '[]' WHERE kind = 'deflection_initiatives'")
        assert s.one("SELECT jsonb_array_length(rows) FROM app.datasets WHERE kind = 'deflection_initiatives'") == 1
    for who in ("nora", "carol"):     # no role / another tenant
        with Session(db, who) as s:
            assert s.one("SELECT count(*) FROM app.datasets WHERE kind = 'deflection_initiatives'") == 0


def test_raw_shrinkage_rows_are_deleted_and_the_weekly_rows_stay(admin_dsn):
    """029: every tenant's stored raw shrinkage (employee ids) goes, nothing else does."""
    from tests.pg import MIGRATIONS

    dsns = create_database(admin_dsn, {"org-a": "Org A", "org-b": "Org B"}, before="029")
    raw = ["shrinkage_raw_voice", "shrinkage_raw_bo", "shrinkage_raw_chat", "shrinkage_raw_ob"]
    with psycopg.connect(dsns["su"], autocommit=True) as c:
        c.execute("SET session_replication_role = replica")   # the stamp trigger needs a signed-in person
        for kind in [*raw, "shrinkage_weekly", "attrition_raw"]:
            c.execute("INSERT INTO app.datasets (tenant_id, kind, rows) SELECT id, %s, %s FROM app.tenants",
                      (kind, json.dumps([{"employee_id": "SECRET-1"}])))
        c.execute("RESET session_replication_role")
        c.execute("SET ROLE capacity_owner")
        c.execute((MIGRATIONS / "029_delete_raw_shrinkage.sql").read_text())
        c.execute("RESET ROLE")
        left = c.execute("SELECT kind, count(*) FROM app.datasets GROUP BY kind ORDER BY kind").fetchall()
        assert left == [("attrition_raw", 2), ("shrinkage_weekly", 2)]
        assert c.execute("SELECT relforcerowsecurity FROM pg_class WHERE oid = 'app.datasets'::regclass").fetchone()[0]
        deleted = c.execute("SELECT old_data::text FROM app.audit_log WHERE table_name = 'datasets' AND action = 'DELETE'").fetchall()
        assert len(deleted) == 8 and not any("SECRET-1" in r[0] for r in deleted)
