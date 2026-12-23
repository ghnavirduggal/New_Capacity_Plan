-- =============================================================================
-- 020: round-11 review (RA11-6): activity lines about API keys and data feeds are for tenant
-- admins only.
--
-- A line with no plan and no scope was readable by every viewer of the tenant, through the
-- organisation-wide default ('global'): another area's leadership-pack export and the names
-- of API keys showed in everyone's activity. Writers now scope those lines (the business
-- area, or 'admin' for keys and feeds); this policy reads 'admin' as tenant admins only.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

DROP POLICY act_select ON app.activity;
CREATE POLICY act_select ON app.activity FOR SELECT
  USING (app.has_any_role('capacity.viewer') AND CASE
           WHEN plan_id IS NOT NULL THEN app.can_access_plan(plan_id, 'capacity.viewer')
           WHEN payload->>'scope' = 'admin' THEN app.is_tenant_admin()
           ELSE app.can_read_dataset(COALESCE(payload->>'scope', 'global'))
         END);

COMMIT;
