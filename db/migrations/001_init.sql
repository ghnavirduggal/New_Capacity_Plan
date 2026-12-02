-- =============================================================================
-- CAP-CONNECT capacity planning: schema with Row-Level Security (PostgreSQL 15+)
--
-- Security model
--   * capacity_owner : owns all objects, runs migrations. Never used by the API.
--   * capacity_app   : the API's runtime login. NOT owner, NO BYPASSRLS,
--                      least-privilege grants only.
--   * Every API request runs in ONE transaction that first calls
--       SELECT * FROM app.begin_request(issuer, subject, tenant_key, name, email, roles[])
--     AFTER the API has verified the caller's OIDC token. It provisions/refreshes
--     the user and their role memberships from the token and sets
--     transaction-local context. Without that context every policy is false:
--     the database FAILS CLOSED.
--   * RLS is ENABLEd and FORCEd on every table (the owner is subject to it too).
--   * Layer 1: RESTRICTIVE tenant isolation on every table.
--     Layer 2: per-command permissive policies:
--       plans / plan tables : by BUSINESS AREA membership
--                             SELECT viewer - INSERT/UPDATE planner -
--                             DELETE admin or the creating planner
--       datasets            : SELECT any member - write planner (admin for
--                             registry-type kinds)
--   * History (locked) plans are immutable; ownership columns are immutable;
--     the audit log is append-only and unforgeable by the app role.
-- =============================================================================

-- Run as capacity_owner, after 000_bootstrap.sql.
BEGIN;

CREATE EXTENSION IF NOT EXISTS pgcrypto;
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
  tenant_key text NOT NULL UNIQUE CHECK (length(tenant_key) BETWEEN 1 AND 200),
  name       text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE app.users (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id    uuid NOT NULL REFERENCES app.tenants(id),
  idp_issuer   text NOT NULL,
  idp_subject  text NOT NULL,
  display_name text NOT NULL DEFAULT '' CHECK (length(display_name) <= 200),
  email        text NOT NULL DEFAULT '' CHECK (length(email) <= 320),
  photo_url    text NOT NULL DEFAULT '' CHECK (length(photo_url) <= 400000),
  profile      jsonb NOT NULL DEFAULT '{}'::jsonb,
  is_active    boolean NOT NULL DEFAULT true,
  created_at   timestamptz NOT NULL DEFAULT now(),
  last_seen_at timestamptz,
  UNIQUE (idp_issuer, idp_subject)
);

-- Role per business area; '*' = every business area in the tenant.
CREATE TABLE app.memberships (
  tenant_id     uuid NOT NULL REFERENCES app.tenants(id),
  user_id       uuid NOT NULL REFERENCES app.users(id) ON DELETE CASCADE,
  business_area text NOT NULL CHECK (length(business_area) BETWEEN 1 AND 200),
  role          text NOT NULL CHECK (role IN ('capacity.viewer', 'capacity.planner', 'capacity.admin')),
  PRIMARY KEY (user_id, business_area)
);

CREATE TABLE app.plans (
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id         uuid NOT NULL DEFAULT app.current_tenant_id() REFERENCES app.tenants(id),
  business_area     text NOT NULL CHECK (length(business_area) BETWEEN 1 AND 200),
  sub_business_area text NOT NULL DEFAULT '' CHECK (length(sub_business_area) <= 200),
  channel           text NOT NULL DEFAULT '' CHECK (length(channel) <= 400),
  location          text NOT NULL DEFAULT '' CHECK (length(location) <= 200),
  site              text NOT NULL DEFAULT '' CHECK (length(site) <= 200),
  org               text NOT NULL DEFAULT '' CHECK (length(org) <= 200),
  business_entity   text NOT NULL DEFAULT '' CHECK (length(business_entity) <= 200),
  plan_name         text NOT NULL CHECK (length(plan_name) BETWEEN 1 AND 200),
  plan_type         text NOT NULL CHECK (plan_type IN (
                      'Volume Based', 'Billable Hours Based', 'FTE Based',
                      'FTE Based Billable Transaction', 'FTE Demand Based')),
  start_week        date NOT NULL,
  end_week          date NOT NULL CHECK (end_week >= start_week AND end_week <= start_week + 1100),
  ft_weekly_hours   numeric(6,2) NOT NULL DEFAULT 40 CHECK (ft_weekly_hours > 0 AND ft_weekly_hours <= 80),
  pt_weekly_hours   numeric(6,2) NOT NULL DEFAULT 20 CHECK (pt_weekly_hours > 0 AND pt_weekly_hours <= 80),
  status            text NOT NULL DEFAULT 'current' CHECK (status IN ('current', 'draft', 'history')),
  is_current        boolean NOT NULL DEFAULT true,
  meta              jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_by        uuid NOT NULL REFERENCES app.users(id),
  updated_by        uuid REFERENCES app.users(id),
  created_at        timestamptz NOT NULL DEFAULT now(),
  updated_at        timestamptz NOT NULL DEFAULT now(),
  deleted_at        timestamptz
);

CREATE TABLE app.plan_tables (
  tenant_id  uuid NOT NULL DEFAULT app.current_tenant_id() REFERENCES app.tenants(id),
  plan_id    bigint NOT NULL REFERENCES app.plans(id) ON DELETE CASCADE,
  name       text NOT NULL CHECK (name ~ '^[a-z][a-z0-9_:-]{0,80}$'),
  rows       jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(rows) IN ('array', 'object')),
  updated_by uuid REFERENCES app.users(id),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (plan_id, name)
);

-- Tenant-wide reference data: roster, new-hire classes, shrinkage, attrition,
-- budgets, settings, holidays, timeseries uploads, FTE demand, dimensions ...
CREATE TABLE app.datasets (
  tenant_id  uuid NOT NULL DEFAULT app.current_tenant_id() REFERENCES app.tenants(id),
  kind       text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]{0,60}$'),
  scope_key  text NOT NULL DEFAULT 'global' CHECK (length(scope_key) BETWEEN 1 AND 600),
  rows       jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(rows) IN ('array', 'object')),
  meta       jsonb NOT NULL DEFAULT '{}'::jsonb,
  updated_by uuid REFERENCES app.users(id),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, kind, scope_key)
);

CREATE TABLE app.activity (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id   uuid NOT NULL DEFAULT app.current_tenant_id() REFERENCES app.tenants(id),
  plan_id     bigint REFERENCES app.plans(id) ON DELETE SET NULL,
  actor_id    uuid NOT NULL REFERENCES app.users(id),
  action      text NOT NULL CHECK (length(action) <= 500),
  entity_type text NOT NULL DEFAULT '' CHECK (length(entity_type) <= 60),
  payload     jsonb NOT NULL DEFAULT '{}'::jsonb,
  at          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE app.audit_log (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id  uuid,
  user_id    uuid,
  action     text NOT NULL,
  table_name text NOT NULL,
  row_id     text,
  db_role    text NOT NULL DEFAULT session_user,
  old_data   jsonb,
  new_data   jsonb,
  at         timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX ON app.memberships (user_id);
CREATE INDEX ON app.plans (tenant_id, business_area) WHERE deleted_at IS NULL;
CREATE INDEX ON app.activity (tenant_id, at DESC);
CREATE INDEX ON app.activity (plan_id, at DESC);
CREATE INDEX ON app.audit_log (tenant_id, at);

-- -----------------------------------------------------------------------------
-- Authorisation helpers (SECURITY INVOKER: they run under the caller's RLS)
-- -----------------------------------------------------------------------------
CREATE FUNCTION app.has_ba_role(p_ba text, p_min_role text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT EXISTS (
    SELECT 1 FROM app.memberships m
    WHERE m.user_id   = app.current_user_id()
      AND m.tenant_id = app.current_tenant_id()
      AND (m.business_area = '*' OR m.business_area = p_ba)
      AND app.role_rank(m.role) >= app.role_rank(p_min_role)
  )
$$;

CREATE FUNCTION app.has_any_role(p_min_role text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT EXISTS (
    SELECT 1 FROM app.memberships m
    WHERE m.user_id = app.current_user_id()
      AND m.tenant_id = app.current_tenant_id()
      AND app.role_rank(m.role) >= app.role_rank(p_min_role)
  )
$$;

CREATE FUNCTION app.is_tenant_admin() RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT EXISTS (
    SELECT 1 FROM app.memberships m
    WHERE m.user_id = app.current_user_id()
      AND m.tenant_id = app.current_tenant_id()
      AND m.business_area = '*' AND m.role = 'capacity.admin'
  )
$$;

-- Plan-scoped check used by plan_tables / activity. The plans subquery is itself
-- filtered by RLS, so an invisible plan can never pass.
CREATE FUNCTION app.can_access_plan(p_plan bigint, p_min_role text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT EXISTS (
    SELECT 1 FROM app.plans p
    WHERE p.id = p_plan AND p.deleted_at IS NULL
      AND app.has_ba_role(p.business_area, p_min_role)
  )
$$;

-- Minimum role to write a dataset kind.
CREATE FUNCTION app.dataset_write_role(p_kind text) RETURNS text
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog AS $$
  SELECT CASE WHEN p_kind IN ('dimension_registry', 'scope_dimensions')
              THEN 'capacity.admin' ELSE 'capacity.planner' END
$$;

-- -----------------------------------------------------------------------------
-- begin_request: called once per request transaction, AFTER the API verified
-- the caller's token. Provisions the user just-in-time, syncs role memberships
-- from the token's role claims (the IdP is the source of truth for access), and
-- sets transaction-local context. SECURITY DEFINER because no context exists
-- yet; it only ever acts on the caller's own identity.
--
-- p_roles entries: 'capacity.planner'            -> all business areas
--                  'capacity.planner@Retail'     -> business area 'Retail'
-- -----------------------------------------------------------------------------
CREATE FUNCTION app.begin_request(
  p_issuer text, p_subject text, p_tenant_key text,
  p_name text, p_email text, p_roles text[]
) RETURNS TABLE (user_id uuid, tenant_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
#variable_conflict use_column
DECLARE
  v_tenant uuid; v_user uuid; v_active boolean; r text; v_role text; v_ba text;
BEGIN
  IF coalesce(p_issuer, '') = '' OR coalesce(p_subject, '') = '' OR coalesce(p_tenant_key, '') = '' THEN
    RAISE EXCEPTION 'missing identity' USING ERRCODE = '28000';
  END IF;
  -- Context must be set before touching RLS-protected rows (the owner is subject to FORCE RLS).
  SELECT t.id INTO v_tenant FROM app.tenants t WHERE t.tenant_key = p_tenant_key;
  IF v_tenant IS NULL THEN
    RAISE EXCEPTION 'unknown tenant' USING ERRCODE = '28000';
  END IF;
  PERFORM set_config('app.tenant_id', v_tenant::text, true);

  SELECT u.id, u.is_active INTO v_user, v_active FROM app.users u
   WHERE u.idp_issuer = p_issuer AND u.idp_subject = p_subject;
  IF v_user IS NULL THEN
    INSERT INTO app.users (tenant_id, idp_issuer, idp_subject, display_name, email)
    VALUES (v_tenant, p_issuer, p_subject, left(coalesce(p_name, ''), 200), left(coalesce(p_email, ''), 320))
    RETURNING id INTO v_user;
    v_active := true;
  ELSIF NOT v_active THEN
    RAISE EXCEPTION 'inactive user' USING ERRCODE = '28000';
  END IF;
  IF (SELECT u.tenant_id FROM app.users u WHERE u.id = v_user) <> v_tenant THEN
    RAISE EXCEPTION 'user belongs to another tenant' USING ERRCODE = '28000';
  END IF;
  PERFORM set_config('app.user_id', v_user::text, true);

  UPDATE app.users u SET last_seen_at = now(),
         email = CASE WHEN coalesce(p_email, '') <> '' THEN left(p_email, 320) ELSE u.email END,
         display_name = CASE WHEN u.display_name = '' THEN left(coalesce(p_name, ''), 200) ELSE u.display_name END
   WHERE u.id = v_user;

  -- Sync memberships from the token (replace the set).
  DELETE FROM app.memberships m WHERE m.user_id = v_user;
  FOREACH r IN ARRAY coalesce(p_roles, ARRAY[]::text[]) LOOP
    v_role := split_part(r, '@', 1);
    v_ba   := CASE WHEN position('@' in r) > 0 THEN substr(r, position('@' in r) + 1) ELSE '*' END;
    IF app.role_rank(v_role) > 0 AND length(v_ba) BETWEEN 1 AND 200 THEN
      INSERT INTO app.memberships (tenant_id, user_id, business_area, role)
      VALUES (v_tenant, v_user, v_ba, v_role)
      ON CONFLICT (user_id, business_area) DO UPDATE
        SET role = CASE WHEN app.role_rank(EXCLUDED.role) > app.role_rank(app.memberships.role)
                        THEN EXCLUDED.role ELSE app.memberships.role END;
    END IF;
  END LOOP;

  RETURN QUERY SELECT v_user, v_tenant;
END $$;

-- Soft delete: SECURITY DEFINER because the deleted row must leave the caller's
-- visible set. Permission is checked explicitly against the caller's context.
CREATE FUNCTION app.soft_delete_plan(p_plan bigint) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE v_ba text; v_creator uuid;
BEGIN
  SELECT p.business_area, p.created_by INTO v_ba, v_creator
    FROM app.plans p WHERE p.id = p_plan AND p.deleted_at IS NULL
     AND p.tenant_id = app.current_tenant_id();
  IF v_ba IS NULL OR NOT app.has_ba_role(v_ba, 'capacity.viewer') THEN
    RETURN false;  -- not visible: behave as "not found"
  END IF;
  IF NOT (app.has_ba_role(v_ba, 'capacity.admin')
          OR (v_creator = app.current_user_id() AND app.has_ba_role(v_ba, 'capacity.planner'))) THEN
    RAISE EXCEPTION 'only an admin or the plan creator can delete this plan' USING ERRCODE = '42501';
  END IF;
  UPDATE app.plans SET deleted_at = now() WHERE id = p_plan;
  RETURN true;
END $$;

-- -----------------------------------------------------------------------------
-- Integrity triggers
-- -----------------------------------------------------------------------------
CREATE FUNCTION app.plans_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  IF NEW.id <> OLD.id OR NEW.tenant_id <> OLD.tenant_id
     OR NEW.created_by <> OLD.created_by OR NEW.created_at <> OLD.created_at THEN
    RAISE EXCEPTION 'ownership columns are immutable' USING ERRCODE = '42501';
  END IF;
  IF OLD.status = 'history' AND NEW.deleted_at IS NOT DISTINCT FROM OLD.deleted_at THEN
    RAISE EXCEPTION 'plan is locked (history)' USING ERRCODE = '42501';
  END IF;
  NEW.updated_at := now();
  NEW.updated_by := app.current_user_id();
  RETURN NEW;
END $$;
CREATE TRIGGER plans_guard BEFORE UPDATE ON app.plans
  FOR EACH ROW EXECUTE FUNCTION app.plans_guard();

CREATE FUNCTION app.stamp_row() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  NEW.tenant_id  := app.current_tenant_id();
  NEW.updated_by := app.current_user_id();
  NEW.updated_at := now();
  RETURN NEW;
END $$;

-- Plan tables of a locked plan cannot change; tenant/updated_by are server-stamped.
CREATE FUNCTION app.plan_tables_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE v_status text; v_plan bigint := COALESCE(NEW.plan_id, OLD.plan_id);
BEGIN
  SELECT p.status INTO v_status FROM app.plans p WHERE p.id = v_plan;
  IF v_status = 'history' THEN
    RAISE EXCEPTION 'plan is locked (history)' USING ERRCODE = '42501';
  END IF;
  IF TG_OP = 'UPDATE' AND NEW.plan_id <> OLD.plan_id THEN
    RAISE EXCEPTION 'plan_id is immutable' USING ERRCODE = '42501';
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  NEW.tenant_id  := app.current_tenant_id();
  NEW.updated_by := app.current_user_id();
  NEW.updated_at := now();
  RETURN NEW;
END $$;
CREATE TRIGGER plan_tables_guard BEFORE INSERT OR UPDATE OR DELETE ON app.plan_tables
  FOR EACH ROW EXECUTE FUNCTION app.plan_tables_guard();

CREATE TRIGGER datasets_stamp BEFORE INSERT OR UPDATE ON app.datasets
  FOR EACH ROW EXECUTE FUNCTION app.stamp_row();

-- Users may edit only their own display name / photo / profile.
CREATE FUNCTION app.users_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  IF current_user = 'capacity_app' AND (
       NEW.id <> OLD.id OR NEW.tenant_id <> OLD.tenant_id OR NEW.idp_issuer <> OLD.idp_issuer
    OR NEW.idp_subject <> OLD.idp_subject OR NEW.email <> OLD.email
    OR NEW.is_active <> OLD.is_active OR NEW.created_at <> OLD.created_at) THEN
    RAISE EXCEPTION 'only display_name, photo_url and profile can be changed' USING ERRCODE = '42501';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER users_guard BEFORE UPDATE ON app.users
  FOR EACH ROW EXECUTE FUNCTION app.users_guard();

-- Audit trail: SECURITY DEFINER so the app needs no INSERT grant on audit_log
-- and cannot forge or tamper with entries. Large JSON payloads are summarised.
CREATE FUNCTION app.audit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  r record := COALESCE(NEW, OLD);
  v_row text;
  v_old jsonb; v_new jsonb;
BEGIN
  v_row := CASE TG_TABLE_NAME
    WHEN 'plan_tables' THEN (to_jsonb(r)->>'plan_id') || ':' || (to_jsonb(r)->>'name')
    WHEN 'datasets'    THEN (to_jsonb(r)->>'kind') || ':' || (to_jsonb(r)->>'scope_key')
    ELSE to_jsonb(r)->>'id' END;
  IF TG_OP <> 'INSERT' THEN v_old := to_jsonb(OLD) - 'rows' - 'photo_url'; END IF;
  IF TG_OP <> 'DELETE' THEN v_new := to_jsonb(NEW) - 'rows' - 'photo_url'; END IF;
  IF TG_TABLE_NAME IN ('plan_tables', 'datasets') THEN
    IF TG_OP <> 'INSERT' THEN v_old := v_old || jsonb_build_object('row_count', jsonb_array_length(CASE WHEN jsonb_typeof(OLD.rows) = 'array' THEN OLD.rows ELSE '[]'::jsonb END)); END IF;
    IF TG_OP <> 'DELETE' THEN v_new := v_new || jsonb_build_object('row_count', jsonb_array_length(CASE WHEN jsonb_typeof(NEW.rows) = 'array' THEN NEW.rows ELSE '[]'::jsonb END)); END IF;
  END IF;
  INSERT INTO app.audit_log (tenant_id, user_id, action, table_name, row_id, old_data, new_data)
  VALUES ((to_jsonb(r)->>'tenant_id')::uuid, app.current_user_id(), TG_OP, TG_TABLE_NAME, v_row, v_old, v_new);
  RETURN r;
END $$;

CREATE TRIGGER plans_audit       AFTER INSERT OR UPDATE OR DELETE ON app.plans       FOR EACH ROW EXECUTE FUNCTION app.audit();
CREATE TRIGGER plan_tables_audit AFTER INSERT OR UPDATE OR DELETE ON app.plan_tables FOR EACH ROW EXECUTE FUNCTION app.audit();
CREATE TRIGGER datasets_audit    AFTER INSERT OR UPDATE OR DELETE ON app.datasets    FOR EACH ROW EXECUTE FUNCTION app.audit();
CREATE TRIGGER memberships_audit AFTER INSERT OR DELETE ON app.memberships           FOR EACH ROW EXECUTE FUNCTION app.audit();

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
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['tenants','users','memberships','plans','plan_tables','datasets','activity','audit_log'] LOOP
    EXECUTE format('ALTER TABLE app.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE app.%I FORCE ROW LEVEL SECURITY', t);
  END LOOP;
END $$;

-- Layer 1: RESTRICTIVE tenant isolation.
-- The owner (begin_request) must resolve tenant_key before any context exists.
CREATE POLICY tenant_isolation ON app.tenants AS RESTRICTIVE TO capacity_app USING (id = app.current_tenant_id());
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['memberships','plans','plan_tables','datasets','activity'] LOOP
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON app.%I AS RESTRICTIVE
         USING (tenant_id = app.current_tenant_id()) WITH CHECK (tenant_id = app.current_tenant_id())', t);
  END LOOP;
END $$;
-- users: restricted for the app role; the owner (begin_request) must find an
-- identity in ANY tenant so it can refuse cross-tenant sign-ins.
CREATE POLICY tenant_isolation ON app.users AS RESTRICTIVE TO capacity_app
  USING (tenant_id = app.current_tenant_id()) WITH CHECK (tenant_id = app.current_tenant_id());
CREATE POLICY tenant_isolation ON app.audit_log AS RESTRICTIVE FOR SELECT
  USING (tenant_id = app.current_tenant_id());

-- Layer 2
CREATE POLICY read_own_tenant ON app.tenants FOR SELECT USING (true);

-- Users: colleagues in the tenant are visible (names for "updated by" etc.);
-- only your own row is editable. The owner role is used by begin_request.
CREATE POLICY users_read   ON app.users FOR SELECT USING (app.has_any_role('capacity.viewer') OR id = app.current_user_id());
CREATE POLICY users_update ON app.users FOR UPDATE TO capacity_app
  USING (id = app.current_user_id()) WITH CHECK (id = app.current_user_id());
CREATE POLICY users_owner  ON app.users FOR ALL TO capacity_owner USING (true) WITH CHECK (true);

CREATE POLICY memberships_read  ON app.memberships FOR SELECT TO capacity_app
  USING (user_id = app.current_user_id() OR app.is_tenant_admin());
CREATE POLICY memberships_owner ON app.memberships FOR ALL TO capacity_owner
  USING (user_id = app.current_user_id()) WITH CHECK (user_id = app.current_user_id());

-- Plans (soft-deleted plans are visible to tenant admins only)
CREATE POLICY plans_select ON app.plans FOR SELECT
  USING (app.has_ba_role(business_area, 'capacity.viewer') AND (deleted_at IS NULL OR app.is_tenant_admin()));
CREATE POLICY plans_insert ON app.plans FOR INSERT
  WITH CHECK (app.has_ba_role(business_area, 'capacity.planner') AND created_by = app.current_user_id()
              AND deleted_at IS NULL);
CREATE POLICY plans_update ON app.plans FOR UPDATE
  USING (deleted_at IS NULL AND app.has_ba_role(business_area, 'capacity.planner'))
  WITH CHECK (deleted_at IS NULL AND app.has_ba_role(business_area, 'capacity.planner'));
-- Soft delete goes through app.soft_delete_plan() (owner), which enforces:
-- admin of the business area, or the planner who created the plan.
CREATE POLICY plans_owner_softdelete ON app.plans FOR UPDATE TO capacity_owner
  USING (deleted_at IS NULL) WITH CHECK (deleted_at IS NOT NULL);
CREATE POLICY plans_owner_read ON app.plans FOR SELECT TO capacity_owner
  USING (true);
CREATE POLICY plans_delete ON app.plans FOR DELETE
  USING (app.has_ba_role(business_area, 'capacity.admin'));

-- Plan tables inherit the plan's business-area permissions.
CREATE POLICY pt_select ON app.plan_tables FOR SELECT USING (app.can_access_plan(plan_id, 'capacity.viewer'));
CREATE POLICY pt_insert ON app.plan_tables FOR INSERT WITH CHECK (app.can_access_plan(plan_id, 'capacity.planner'));
CREATE POLICY pt_update ON app.plan_tables FOR UPDATE
  USING (app.can_access_plan(plan_id, 'capacity.planner')) WITH CHECK (app.can_access_plan(plan_id, 'capacity.planner'));
CREATE POLICY pt_delete ON app.plan_tables FOR DELETE USING (app.can_access_plan(plan_id, 'capacity.planner'));

-- Datasets
CREATE POLICY ds_select ON app.datasets FOR SELECT USING (app.has_any_role('capacity.viewer'));
CREATE POLICY ds_insert ON app.datasets FOR INSERT WITH CHECK (app.has_any_role(app.dataset_write_role(kind)));
CREATE POLICY ds_update ON app.datasets FOR UPDATE
  USING (app.has_any_role(app.dataset_write_role(kind))) WITH CHECK (app.has_any_role(app.dataset_write_role(kind)));
CREATE POLICY ds_delete ON app.datasets FOR DELETE USING (app.has_any_role(app.dataset_write_role(kind)));

-- Activity feed: read what you can see; write only as yourself.
CREATE POLICY act_select ON app.activity FOR SELECT
  USING (app.has_any_role('capacity.viewer') AND (plan_id IS NULL OR app.can_access_plan(plan_id, 'capacity.viewer')));
CREATE POLICY act_insert ON app.activity FOR INSERT
  WITH CHECK (actor_id = app.current_user_id() AND app.has_any_role('capacity.viewer')
              AND (plan_id IS NULL OR app.can_access_plan(plan_id, 'capacity.viewer')));

-- Audit: tenant admins can read; inserts only via the audit() trigger (owner).
CREATE POLICY audit_read   ON app.audit_log FOR SELECT TO capacity_app USING (app.is_tenant_admin());
CREATE POLICY audit_insert ON app.audit_log FOR INSERT TO capacity_owner WITH CHECK (true);

-- -----------------------------------------------------------------------------
-- Least-privilege grants for the runtime role
-- -----------------------------------------------------------------------------
REVOKE ALL ON ALL TABLES IN SCHEMA app FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA app FROM PUBLIC;

GRANT SELECT ON app.tenants, app.memberships TO capacity_app;
GRANT SELECT, UPDATE (display_name, photo_url, profile) ON app.users TO capacity_app;
GRANT SELECT, INSERT, UPDATE ON app.plans TO capacity_app;
GRANT DELETE ON app.plans TO capacity_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON app.plan_tables, app.datasets TO capacity_app;
GRANT SELECT, INSERT ON app.activity TO capacity_app;
GRANT SELECT ON app.audit_log TO capacity_app;

GRANT EXECUTE ON FUNCTION
  app.current_user_id(), app.current_tenant_id(), app.role_rank(text),
  app.has_ba_role(text, text), app.has_any_role(text), app.is_tenant_admin(),
  app.can_access_plan(bigint, text), app.dataset_write_role(text), app.soft_delete_plan(bigint),
  app.begin_request(text, text, text, text, text, text[])
TO capacity_app;

COMMIT;
