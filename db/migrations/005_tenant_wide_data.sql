-- =============================================================================
-- 005: Tenant-wide reference data is tenant-admin only; business-area data is
--      readable only inside the business areas a person holds a role in.
--
-- * Writes: data that is not keyed to one business area (scope "global" or
--   "location|...": shift schedule, headcount hierarchy, new-hire register,
--   global/location settings and holidays, organisation-wide shrinkage,
--   attrition and volume uploads, the dimension registry) needs a tenant-wide
--   admin (capacity.admin for every business area). Business-area keyed data
--   keeps the 004 rule (the kind's write role in THAT business area), so a
--   business-area admin may edit scope tags ("scope_dimensions") of scopes in
--   their own business area.
-- * Reads: business-area keyed rows are visible only to people holding a role
--   (viewer or higher) in that business area. Tenant-wide rows stay readable by
--   everyone in the tenant, because plans need them to calculate. Personal
--   details inside tenant-wide rows (names, employee ids in the shift schedule
--   and headcount file) are removed by the API for people without planner
--   rights in the row's business area.
-- * Activity entries with no plan are visible only when their scope is
--   tenant-wide or in one of the reader's business areas.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

CREATE OR REPLACE FUNCTION app.can_write_dataset(p_kind text, p_scope_key text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT CASE
    WHEN p_kind = 'dimension_registry' THEN app.is_tenant_admin()
    WHEN app.dataset_ba(p_scope_key) IS NULL THEN app.is_tenant_admin()
    ELSE app.has_ba_role_ci(app.dataset_ba(p_scope_key), app.dataset_write_role(p_kind))
  END
$$;

-- May the caller read this dataset row?
CREATE FUNCTION app.can_read_dataset(p_scope_key text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT CASE
    WHEN app.dataset_ba(p_scope_key) IS NULL THEN app.has_any_role('capacity.viewer')
    ELSE app.has_ba_role_ci(app.dataset_ba(p_scope_key), 'capacity.viewer')
  END
$$;

DROP POLICY ds_select ON app.datasets;
CREATE POLICY ds_select ON app.datasets FOR SELECT USING (app.can_read_dataset(scope_key));

DROP POLICY act_select ON app.activity;
CREATE POLICY act_select ON app.activity FOR SELECT
  USING (app.has_any_role('capacity.viewer') AND CASE
           WHEN plan_id IS NOT NULL THEN app.can_access_plan(plan_id, 'capacity.viewer')
           ELSE app.can_read_dataset(COALESCE(payload->>'scope', 'global'))
         END);

REVOKE ALL ON FUNCTION app.can_read_dataset(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.can_read_dataset(text) TO capacity_app;

COMMIT;
