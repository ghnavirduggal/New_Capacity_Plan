-- =============================================================================
-- 008: Plan baselines (frozen copies of a plan's computed outputs and inputs).
--
-- A baseline is taken automatically when a plan is approved (kind 'approval')
-- or by a planner on demand (kind 'manual', e.g. "Budget 2027"). It stores:
--   outputs : the plan-of-record summary and lower grids at week and month grain
--   inputs  : the calculation inputs at that moment (roster without personal
--             details), so a later drift view can attribute the change in
--             FTE Required / Projected Supply to its drivers
--   summary : key inputs in plain numbers (demand totals, roster, classes,
--             attrition, shrinkage, settings version, approval state)
--
-- Security
--   * Same visibility as the plan: SELECT for viewers of the plan's business
--     area; INSERT for planners (or admins) of that business area, as themselves.
--   * Baselines are immutable: no UPDATE grant or policy.
--   * DELETE only for admins of the plan's business area, and only manual
--     baselines; approval baselines can never be deleted while their plan
--     exists (trigger), so the approved record is kept.
--   * Taking a baseline is not an edit of the plan (plan rows are untouched).
--   * Audited by its own trigger with a compact summary (the jsonb payloads are
--     large and are not copied into the audit log).
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

CREATE TABLE app.plan_baselines (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id   uuid NOT NULL DEFAULT app.current_tenant_id() REFERENCES app.tenants(id),
  plan_id     bigint NOT NULL REFERENCES app.plans(id) ON DELETE CASCADE,
  name        text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  kind        text NOT NULL CHECK (kind IN ('approval', 'manual')),
  note        text NOT NULL DEFAULT '' CHECK (length(note) <= 500),
  outputs     jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(outputs) = 'object'),
  inputs      jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(inputs) = 'object'),
  summary     jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(summary) = 'object'),
  created_by  uuid NOT NULL DEFAULT app.current_user_id() REFERENCES app.users(id),
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON app.plan_baselines (tenant_id, plan_id, created_at DESC);

-- Server-stamped tenant, author and time; immutable afterwards; approval
-- baselines survive while their plan exists.
-- SECURITY DEFINER so the "plan still exists" check sees the plan row whatever
-- the caller's visibility.
CREATE FUNCTION app.plan_baselines_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    NEW.tenant_id  := app.current_tenant_id();
    NEW.created_by := app.current_user_id();
    NEW.created_at := now();
    RETURN NEW;
  END IF;
  IF TG_OP = 'UPDATE' THEN
    RAISE EXCEPTION 'baselines are immutable' USING ERRCODE = '42501';
  END IF;
  -- DELETE: an approval baseline goes only with its plan (ON DELETE CASCADE).
  IF OLD.kind = 'approval' AND EXISTS (SELECT 1 FROM app.plans p WHERE p.id = OLD.plan_id) THEN
    RAISE EXCEPTION 'approval baselines cannot be deleted' USING ERRCODE = '42501';
  END IF;
  RETURN OLD;
END $$;
CREATE TRIGGER plan_baselines_guard BEFORE INSERT OR UPDATE OR DELETE ON app.plan_baselines
  FOR EACH ROW EXECUTE FUNCTION app.plan_baselines_guard();

-- Audit: who took / deleted which baseline (payloads summarised).
CREATE FUNCTION app.audit_plan_baseline() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  r app.plan_baselines := COALESCE(NEW, OLD);
  v jsonb := jsonb_build_object('id', r.id, 'plan_id', r.plan_id, 'name', r.name, 'kind', r.kind,
                                'created_by', r.created_by, 'created_at', r.created_at);
BEGIN
  INSERT INTO app.audit_log (tenant_id, user_id, action, table_name, row_id, old_data, new_data)
  VALUES (r.tenant_id, app.current_user_id(), TG_OP, TG_TABLE_NAME, r.id::text,
          CASE WHEN TG_OP = 'DELETE' THEN v END, CASE WHEN TG_OP = 'INSERT' THEN v END);
  RETURN r;
END $$;
CREATE TRIGGER plan_baselines_audit AFTER INSERT OR DELETE ON app.plan_baselines
  FOR EACH ROW EXECUTE FUNCTION app.audit_plan_baseline();

ALTER TABLE app.plan_baselines ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.plan_baselines FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON app.plan_baselines AS RESTRICTIVE
  USING (tenant_id = app.current_tenant_id()) WITH CHECK (tenant_id = app.current_tenant_id());
CREATE POLICY pb_select ON app.plan_baselines FOR SELECT
  USING (app.can_access_plan(plan_id, 'capacity.viewer'));
CREATE POLICY pb_insert ON app.plan_baselines FOR INSERT
  WITH CHECK (app.can_access_plan(plan_id, 'capacity.planner') AND created_by = app.current_user_id());
CREATE POLICY pb_delete ON app.plan_baselines FOR DELETE
  USING (kind = 'manual' AND app.can_access_plan(plan_id, 'capacity.admin'));

GRANT SELECT, INSERT, DELETE ON app.plan_baselines TO capacity_app;

COMMIT;
