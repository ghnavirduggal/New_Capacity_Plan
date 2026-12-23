-- =============================================================================
-- 024: round-12 review (RA12-3): an activity line with no plan and no scope is for tenant
-- admins only (fail closed).
--
-- A missing scope used to fall back to the organisation-wide default ('global'), readable by
-- every viewer: "deleted plan" lines of another business area reached everyone. Writers now
-- scope every line (a business area, 'global' for organisation-wide uploads, or 'admin'), and
-- a line that still has none is treated as 'admin'.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

DROP POLICY act_select ON app.activity;
CREATE POLICY act_select ON app.activity FOR SELECT
  USING (app.has_any_role('capacity.viewer') AND CASE
           WHEN plan_id IS NOT NULL THEN app.can_access_plan(plan_id, 'capacity.viewer')
           WHEN COALESCE(payload->>'scope', 'admin') = 'admin' THEN app.is_tenant_admin()
           ELSE app.can_read_dataset(payload->>'scope')
         END);

-- Earlier "deleted plan" lines carry the plan id but no scope: scope them to the plan's area.
UPDATE app.activity a SET payload = a.payload || jsonb_build_object('scope', p.business_area)
  FROM app.plans p
 WHERE a.plan_id IS NULL AND a.action = 'deleted plan' AND a.payload->>'scope' IS NULL
   -- The cast is guarded: the planner may evaluate it before the other conditions (review on #141).
   AND p.id = CASE WHEN a.payload->>'plan_id' ~ '^[0-9]{1,18}$' THEN (a.payload->>'plan_id')::bigint END
   AND p.business_area <> '';
-- Earlier organisation-wide upload lines stay organisation-wide (five writers, four action names:
-- both shrinkage uploads write 'uploaded shrinkage').
UPDATE app.activity SET payload = payload || '{"scope": "global"}'::jsonb
 WHERE plan_id IS NULL AND payload->>'scope' IS NULL
   AND action IN ('uploaded headcount', 'saved roster', 'saved new hire classes', 'uploaded shrinkage');

COMMIT;
