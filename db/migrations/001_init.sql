-- =============================================================================
-- Capacity Plan — initial schema with Row-Level Security (PostgreSQL 15+)
--
-- Security model
--   * capacity_owner : owns all objects, runs migrations. Never used by the API.
--   * capacity_app   : the API's runtime login. NOT owner, NO BYPASSRLS,
--                      least-privilege grants only.
--   * Every request runs in a transaction that first calls
--       SELECT app.begin_request(<user_id>, <tenant_id>);
--     which sets transaction-local GUCs. If they are not set, every policy
--     evaluates to false: the database FAILS CLOSED.
--   * RLS is ENABLEd and FORCEd on every table, so even the owner is subject
--     to it.
--   * Two policy layers on business tables:
--       1. RESTRICTIVE tenant isolation (can never be widened by another policy)
--       2. PERMISSIVE role checks per planning group, per command
--          (SELECT=viewer, INSERT/UPDATE=planner, DELETE=creator-planner or admin)
--   * Audit log is append-only, written by triggers, unforgeable by the app.
-- =============================================================================

-- Run as capacity_owner, after 000_bootstrap.sql.
BEGIN;

CREATE EXTENSION IF NOT EXISTS pgcrypto;  -- gen_random_uuid() on PG < 13
CREATE SCHEMA IF NOT EXISTS app;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON SCHEMA app FROM PUBLIC;
GRANT USAGE ON SCHEMA app TO capacity_app;

-- -----------------------------------------------------------------------------
-- Request context helpers
-- -----------------------------------------------------------------------------
CREATE FUNCTION app.current_user_id() RETURNS uuid
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT NULLIF(current_setting('app.user_id', true), '')::uuid
$$;

CREATE FUNCTION app.current_tenant_id() RETURNS uuid
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid
$$;

CREATE FUNCTION app.role_rank(role text) RETURNS int
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog AS $$
  SELECT CASE role
    WHEN 'capacity.viewer'  THEN 1
    WHEN 'capacity.planner' THEN 2
    WHEN 'capacity.admin'   THEN 3
    ELSE 0 END
$$;

-- -----------------------------------------------------------------------------
-- Tables
-- -----------------------------------------------------------------------------
CREATE TABLE app.tenants (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name       text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE app.users (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   uuid NOT NULL REFERENCES app.tenants(id),
  idp_issuer  text NOT NULL,
  idp_subject text NOT NULL,
  is_active   boolean NOT NULL DEFAULT true,
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (idp_issuer, idp_subject)
);

-- A planning group is the unit of data ownership: a site, LOB or queue group.
CREATE TABLE app.planning_groups (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id  uuid NOT NULL REFERENCES app.tenants(id),
  name       text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id)
);

CREATE TABLE app.memberships (
  tenant_id uuid NOT NULL,
  user_id   uuid NOT NULL REFERENCES app.users(id) ON DELETE CASCADE,
  group_id  uuid NOT NULL,
  role      text NOT NULL CHECK (role IN ('capacity.viewer', 'capacity.planner', 'capacity.admin')),
  PRIMARY KEY (user_id, group_id),
  FOREIGN KEY (tenant_id, group_id) REFERENCES app.planning_groups(tenant_id, id) ON DELETE CASCADE
);

CREATE TABLE app.forecasts (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        uuid NOT NULL,
  group_id         uuid NOT NULL,
  name             text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
  interval_minutes int  NOT NULL CHECK (interval_minutes IN (15, 30, 60)),
  created_by       uuid NOT NULL REFERENCES app.users(id),
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, group_id) REFERENCES app.planning_groups(tenant_id, id),
  UNIQUE (tenant_id, group_id, id)
);

CREATE TABLE app.forecast_intervals (
  tenant_id   uuid NOT NULL,
  group_id    uuid NOT NULL,
  forecast_id uuid NOT NULL,
  start_ts    timestamp NOT NULL,
  calls       numeric(12,2) NOT NULL CHECK (calls >= 0),
  aht_seconds numeric(10,2) CHECK (aht_seconds > 0),
  PRIMARY KEY (forecast_id, start_ts),
  -- Composite FK guarantees an interval can't point at a forecast in another group/tenant.
  FOREIGN KEY (tenant_id, group_id, forecast_id)
    REFERENCES app.forecasts(tenant_id, group_id, id) ON DELETE CASCADE
);

CREATE TABLE app.plans (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   uuid NOT NULL,
  group_id    uuid NOT NULL,
  forecast_id uuid,
  name        text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
  settings    jsonb NOT NULL,
  summary     jsonb,
  created_by  uuid NOT NULL REFERENCES app.users(id),
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, group_id) REFERENCES app.planning_groups(tenant_id, id),
  FOREIGN KEY (tenant_id, group_id, forecast_id) REFERENCES app.forecasts(tenant_id, group_id, id)
);

CREATE TABLE app.audit_log (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id  uuid,
  user_id    uuid,
  action     text NOT NULL,
  table_name text NOT NULL,
  row_id     text,
  db_role    text NOT NULL DEFAULT session_user,  -- who connected (app vs. DBA/maintenance)
  old_data   jsonb,
  new_data   jsonb,
  at         timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX ON app.memberships (user_id);
CREATE INDEX ON app.forecasts (tenant_id, group_id);
CREATE INDEX ON app.plans (tenant_id, group_id);
CREATE INDEX ON app.audit_log (tenant_id, at);

-- -----------------------------------------------------------------------------
-- Authorisation helpers (SECURITY INVOKER: they run under the caller's RLS)
-- -----------------------------------------------------------------------------
CREATE FUNCTION app.has_group_role(p_group uuid, p_min_role text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT EXISTS (
    SELECT 1 FROM app.memberships m
    WHERE m.user_id   = app.current_user_id()
      AND m.tenant_id = app.current_tenant_id()
      AND m.group_id  = p_group
      AND app.role_rank(m.role) >= app.role_rank(p_min_role)
  )
$$;

CREATE FUNCTION app.is_tenant_admin() RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT EXISTS (
    SELECT 1 FROM app.memberships m
    WHERE m.user_id = app.current_user_id()
      AND m.tenant_id = app.current_tenant_id()
      AND m.role = 'capacity.admin'
  )
$$;

-- Called once per request transaction by the API *after* it has verified the
-- caller's JWT. Maps (issuer, subject) to an active user and sets the
-- transaction-local context. SECURITY DEFINER because the user row is not
-- yet visible (no context set); it only ever returns the caller's own row.
CREATE FUNCTION app.begin_request(p_issuer text, p_subject text)
RETURNS TABLE (user_id uuid, tenant_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  v_user uuid; v_tenant uuid;
BEGIN
  SELECT u.id, u.tenant_id INTO v_user, v_tenant
  FROM app.users u
  WHERE u.idp_issuer = p_issuer AND u.idp_subject = p_subject AND u.is_active;
  IF v_user IS NULL THEN
    RAISE EXCEPTION 'unknown or inactive user' USING ERRCODE = '28000';
  END IF;
  PERFORM set_config('app.user_id',   v_user::text,   true);  -- true = transaction-local
  PERFORM set_config('app.tenant_id', v_tenant::text, true);
  RETURN QUERY SELECT v_user, v_tenant;
END $$;

-- -----------------------------------------------------------------------------
-- Integrity triggers
-- -----------------------------------------------------------------------------
-- Immutable ownership columns: nobody can move a row to another tenant/group
-- or rewrite who created it.
CREATE FUNCTION app.protect_ownership() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  IF NEW.id IS DISTINCT FROM OLD.id
     OR NEW.tenant_id  IS DISTINCT FROM OLD.tenant_id
     OR NEW.group_id   IS DISTINCT FROM OLD.group_id
     OR NEW.created_by IS DISTINCT FROM OLD.created_by
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'ownership columns are immutable' USING ERRCODE = '42501';
  END IF;
  NEW.updated_at := now();
  RETURN NEW;
END $$;

CREATE TRIGGER forecasts_protect BEFORE UPDATE ON app.forecasts
  FOR EACH ROW EXECUTE FUNCTION app.protect_ownership();
CREATE TRIGGER plans_protect BEFORE UPDATE ON app.plans
  FOR EACH ROW EXECUTE FUNCTION app.protect_ownership();

-- Audit trail: SECURITY DEFINER so the app needs no INSERT grant on audit_log
-- and therefore cannot forge or tamper with entries.
CREATE FUNCTION app.audit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  r record := COALESCE(NEW, OLD);
BEGIN
  INSERT INTO app.audit_log (tenant_id, user_id, action, table_name, row_id, old_data, new_data)
  VALUES (
    r.tenant_id, app.current_user_id(), TG_OP, TG_TABLE_NAME,
    r.id::text,
    CASE WHEN TG_OP <> 'INSERT' THEN to_jsonb(OLD) END,
    CASE WHEN TG_OP <> 'DELETE' THEN to_jsonb(NEW) END
  );
  RETURN r;
END $$;

CREATE TRIGGER forecasts_audit AFTER INSERT OR UPDATE OR DELETE ON app.forecasts
  FOR EACH ROW EXECUTE FUNCTION app.audit();
CREATE TRIGGER plans_audit AFTER INSERT OR UPDATE OR DELETE ON app.plans
  FOR EACH ROW EXECUTE FUNCTION app.audit();

CREATE FUNCTION app.audit_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'audit_log is append-only' USING ERRCODE = '42501';
END $$;

CREATE TRIGGER audit_log_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON app.audit_log
  FOR EACH STATEMENT EXECUTE FUNCTION app.audit_immutable();

-- -----------------------------------------------------------------------------
-- Row-Level Security
-- -----------------------------------------------------------------------------
ALTER TABLE app.tenants            ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.users              ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.planning_groups    ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.memberships        ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.forecasts          ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.forecast_intervals ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.plans              ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.audit_log          ENABLE ROW LEVEL SECURITY;

ALTER TABLE app.tenants            FORCE ROW LEVEL SECURITY;
ALTER TABLE app.users              FORCE ROW LEVEL SECURITY;
ALTER TABLE app.planning_groups    FORCE ROW LEVEL SECURITY;
ALTER TABLE app.memberships        FORCE ROW LEVEL SECURITY;
ALTER TABLE app.forecasts          FORCE ROW LEVEL SECURITY;
ALTER TABLE app.forecast_intervals FORCE ROW LEVEL SECURITY;
ALTER TABLE app.plans              FORCE ROW LEVEL SECURITY;
ALTER TABLE app.audit_log          FORCE ROW LEVEL SECURITY;

-- Layer 1: RESTRICTIVE tenant isolation on every tenant-scoped table.
CREATE POLICY tenant_isolation ON app.tenants AS RESTRICTIVE
  USING (id = app.current_tenant_id());
CREATE POLICY tenant_isolation ON app.planning_groups AS RESTRICTIVE
  USING (tenant_id = app.current_tenant_id()) WITH CHECK (tenant_id = app.current_tenant_id());
CREATE POLICY tenant_isolation ON app.memberships AS RESTRICTIVE
  USING (tenant_id = app.current_tenant_id()) WITH CHECK (tenant_id = app.current_tenant_id());
CREATE POLICY tenant_isolation ON app.forecasts AS RESTRICTIVE
  USING (tenant_id = app.current_tenant_id()) WITH CHECK (tenant_id = app.current_tenant_id());
CREATE POLICY tenant_isolation ON app.forecast_intervals AS RESTRICTIVE
  USING (tenant_id = app.current_tenant_id()) WITH CHECK (tenant_id = app.current_tenant_id());
CREATE POLICY tenant_isolation ON app.plans AS RESTRICTIVE
  USING (tenant_id = app.current_tenant_id()) WITH CHECK (tenant_id = app.current_tenant_id());
-- Audit rows take tenant_id from the audited row (so DBA/maintenance changes are
-- logged too); isolation is enforced on read.
CREATE POLICY tenant_isolation ON app.audit_log AS RESTRICTIVE FOR SELECT
  USING (tenant_id = app.current_tenant_id());

-- Layer 2: what a user may see/do inside their tenant.
CREATE POLICY read_own_tenant ON app.tenants FOR SELECT USING (true);

-- Users: only your own row via the app role; owner may look up for begin_request.
CREATE POLICY read_self ON app.users FOR SELECT TO capacity_app
  USING (id = app.current_user_id() AND tenant_id = app.current_tenant_id());
CREATE POLICY begin_request_lookup ON app.users FOR SELECT TO capacity_owner
  USING (true);

CREATE POLICY member_read ON app.planning_groups FOR SELECT
  USING (app.has_group_role(id, 'capacity.viewer'));

CREATE POLICY own_memberships ON app.memberships FOR SELECT
  USING (user_id = app.current_user_id() OR app.is_tenant_admin());

-- Forecasts
CREATE POLICY fc_select ON app.forecasts FOR SELECT
  USING (app.has_group_role(group_id, 'capacity.viewer'));
CREATE POLICY fc_insert ON app.forecasts FOR INSERT
  WITH CHECK (app.has_group_role(group_id, 'capacity.planner') AND created_by = app.current_user_id());
CREATE POLICY fc_update ON app.forecasts FOR UPDATE
  USING (app.has_group_role(group_id, 'capacity.planner'))
  WITH CHECK (app.has_group_role(group_id, 'capacity.planner'));
CREATE POLICY fc_delete ON app.forecasts FOR DELETE
  USING (app.has_group_role(group_id, 'capacity.admin')
         OR (created_by = app.current_user_id() AND app.has_group_role(group_id, 'capacity.planner')));

-- Forecast intervals inherit the parent's group permissions.
CREATE POLICY fi_select ON app.forecast_intervals FOR SELECT
  USING (app.has_group_role(group_id, 'capacity.viewer'));
CREATE POLICY fi_write ON app.forecast_intervals FOR INSERT
  WITH CHECK (app.has_group_role(group_id, 'capacity.planner'));
CREATE POLICY fi_update ON app.forecast_intervals FOR UPDATE
  USING (app.has_group_role(group_id, 'capacity.planner'))
  WITH CHECK (app.has_group_role(group_id, 'capacity.planner'));
CREATE POLICY fi_delete ON app.forecast_intervals FOR DELETE
  USING (app.has_group_role(group_id, 'capacity.planner'));

-- Plans
CREATE POLICY pl_select ON app.plans FOR SELECT
  USING (app.has_group_role(group_id, 'capacity.viewer'));
CREATE POLICY pl_insert ON app.plans FOR INSERT
  WITH CHECK (app.has_group_role(group_id, 'capacity.planner') AND created_by = app.current_user_id());
CREATE POLICY pl_update ON app.plans FOR UPDATE
  USING (app.has_group_role(group_id, 'capacity.planner'))
  WITH CHECK (app.has_group_role(group_id, 'capacity.planner'));
CREATE POLICY pl_delete ON app.plans FOR DELETE
  USING (app.has_group_role(group_id, 'capacity.admin')
         OR (created_by = app.current_user_id() AND app.has_group_role(group_id, 'capacity.planner')));

-- Audit: tenant admins can read; inserts only via the audit() trigger (owner).
CREATE POLICY audit_read ON app.audit_log FOR SELECT TO capacity_app
  USING (app.is_tenant_admin());
CREATE POLICY audit_insert ON app.audit_log FOR INSERT TO capacity_owner
  WITH CHECK (true);

-- -----------------------------------------------------------------------------
-- Least-privilege grants for the runtime role
-- -----------------------------------------------------------------------------
REVOKE ALL ON ALL TABLES IN SCHEMA app FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA app FROM PUBLIC;

GRANT SELECT ON app.tenants, app.users, app.planning_groups, app.memberships TO capacity_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON app.forecasts, app.forecast_intervals, app.plans TO capacity_app;
GRANT SELECT ON app.audit_log TO capacity_app;   -- no INSERT/UPDATE/DELETE

GRANT EXECUTE ON FUNCTION
  app.current_user_id(), app.current_tenant_id(), app.role_rank(text),
  app.has_group_role(uuid, text), app.is_tenant_admin(),
  app.begin_request(text, text)
TO capacity_app;

COMMIT;
