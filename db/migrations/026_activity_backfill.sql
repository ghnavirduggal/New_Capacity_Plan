-- =============================================================================
-- 026: repeat the two backfills of migration 024, which changed no rows.
--
-- 024 made an activity line with no plan and no scope readable by tenant admins only, and meant
-- to scope the earlier lines first. It ran as capacity_owner with no request context, so FORCE
-- ROW LEVEL SECURITY hid every row from its UPDATEs: earlier organisation-wide upload lines and
-- "deleted plan" lines disappeared from everyone's activity but the admins'. Nothing leaked.
-- The policy is unchanged; lines that match neither statement stay admins only.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

-- The migration has no request identity: relax row security on these two tables for this
-- transaction (as migrations 006 and 017 did).
ALTER TABLE app.activity NO FORCE ROW LEVEL SECURITY;
ALTER TABLE app.plans NO FORCE ROW LEVEL SECURITY;

-- "Deleted plan" lines: the plan's business area. Row security no longer keeps the join inside
-- one tenant, so it is written out. An area whose name reads as organisation-wide or as another
-- area's scope ('global', 'location|...', 'A|B') is left to the admins.
UPDATE app.activity a SET payload = a.payload || jsonb_build_object('scope', p.business_area)
  FROM app.plans p
 WHERE a.plan_id IS NULL AND a.action = 'deleted plan' AND a.payload->>'scope' IS NULL
   AND p.id = CASE WHEN a.payload->>'plan_id' ~ '^[0-9]{1,18}$' THEN (a.payload->>'plan_id')::bigint END
   AND p.tenant_id = a.tenant_id
   AND app.dataset_ba(p.business_area) = btrim(p.business_area);
-- Upload lines that were always organisation-wide (the same four action names as 024).
UPDATE app.activity SET payload = payload || '{"scope": "global"}'::jsonb
 WHERE plan_id IS NULL AND payload->>'scope' IS NULL
   AND action IN ('uploaded headcount', 'saved roster', 'saved new hire classes', 'uploaded shrinkage');

ALTER TABLE app.activity FORCE ROW LEVEL SECURITY;
ALTER TABLE app.plans FORCE ROW LEVEL SECURITY;

COMMIT;
