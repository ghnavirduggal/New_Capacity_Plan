-- =============================================================================
-- 006: The applied what-if is a personal view.
--
-- Until now the applied what-if dials were stored once per plan (plan table
-- "whatif") and fed the saved summary everyone sees. They are now stored per
-- person and plan; only that person sees them, and compare, export, roll-ups,
-- the hiring solver and the saved workspace figures always use the plan of
-- record (no what-if). Named scenarios stay shared on the plan.
--
-- Existing plan-wide what-ifs are copied to the person who last applied them;
-- the old rows are no longer read.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

CREATE TABLE app.plan_whatif (
  tenant_id  uuid NOT NULL DEFAULT app.current_tenant_id() REFERENCES app.tenants(id),
  plan_id    bigint NOT NULL REFERENCES app.plans(id) ON DELETE CASCADE,
  user_id    uuid NOT NULL DEFAULT app.current_user_id() REFERENCES app.users(id) ON DELETE CASCADE,
  overrides  jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(overrides) = 'object'),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (plan_id, user_id)
);

-- Copy the plan-wide what-ifs before row security applies to the new table. The
-- old table is read with its row security briefly relaxed for this transaction
-- (the migration has no request identity).
ALTER TABLE app.plan_tables NO FORCE ROW LEVEL SECURITY;
INSERT INTO app.plan_whatif (tenant_id, plan_id, user_id, overrides, updated_at)
SELECT t.tenant_id, t.plan_id, t.updated_by, t.rows, t.updated_at
FROM app.plan_tables t
WHERE t.name = 'whatif' AND t.updated_by IS NOT NULL
  AND jsonb_typeof(t.rows) = 'object' AND t.rows <> '{}'::jsonb;
ALTER TABLE app.plan_tables FORCE ROW LEVEL SECURITY;

ALTER TABLE app.plan_whatif ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.plan_whatif FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON app.plan_whatif AS RESTRICTIVE
  USING (tenant_id = app.current_tenant_id()) WITH CHECK (tenant_id = app.current_tenant_id());
-- Your own what-if, on a plan you can read.
CREATE POLICY pw_own ON app.plan_whatif FOR ALL
  USING (user_id = app.current_user_id() AND app.can_access_plan(plan_id, 'capacity.viewer'))
  WITH CHECK (user_id = app.current_user_id() AND app.can_access_plan(plan_id, 'capacity.viewer'));

GRANT SELECT, INSERT, UPDATE, DELETE ON app.plan_whatif TO capacity_app;

COMMIT;
