-- =============================================================================
-- 004: Business-area checks on reference data, tenant-admin-only dimension
--      registry, and one current plan per scope.
--
-- * Reference data keyed to a business area (scope keys "BA|SBA|Channel[|Site]"
--   or a bare "BA": FTE demand, budgets, hierarchy-scoped settings/holidays,
--   volume uploads, attrition) can only be written by someone holding the
--   dataset kind's write role in THAT business area. Business-area names are
--   compared case-insensitively, as the plan loader matches scope keys that way.
-- * Tenant-wide data (scope "global" or "location|..."), e.g. the shift
--   schedule, headcount hierarchy, global settings, keeps the previous rule
--   (the write role in any business area), except the dimension registry,
--   which is tenant-admin only.
-- * At most one live 'current' plan per scope (business area, sub business
--   area, channel, location, site; case-insensitive).
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

-- Business area a dataset scope key belongs to, or NULL for tenant-wide keys.
CREATE FUNCTION app.dataset_ba(p_scope_key text) RETURNS text
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog AS $$
  SELECT CASE
    WHEN p_scope_key IS NULL OR lower(btrim(p_scope_key)) = 'global' OR lower(p_scope_key) LIKE 'location|%' THEN NULL
    ELSE NULLIF(btrim(split_part(p_scope_key, '|', 1)), '')
  END
$$;

-- Business-area role check that ignores letter case (scope keys are free text).
CREATE FUNCTION app.has_ba_role_ci(p_ba text, p_min_role text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT EXISTS (
    SELECT 1 FROM app.memberships m
    WHERE m.user_id   = app.current_user_id()
      AND m.tenant_id = app.current_tenant_id()
      AND (m.business_area = '*' OR lower(btrim(m.business_area)) = lower(btrim(p_ba)))
      AND app.role_rank(m.role) >= app.role_rank(p_min_role)
  )
$$;

-- May the caller write this dataset row? Used by the RLS policies and by the
-- API (for a clean 403 before the write).
CREATE FUNCTION app.can_write_dataset(p_kind text, p_scope_key text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT CASE
    WHEN p_kind = 'dimension_registry' THEN app.is_tenant_admin()
    WHEN app.dataset_ba(p_scope_key) IS NULL THEN app.has_any_role(app.dataset_write_role(p_kind))
    ELSE app.has_ba_role_ci(app.dataset_ba(p_scope_key), app.dataset_write_role(p_kind))
  END
$$;

DROP POLICY ds_insert ON app.datasets;
DROP POLICY ds_update ON app.datasets;
DROP POLICY ds_delete ON app.datasets;
CREATE POLICY ds_insert ON app.datasets FOR INSERT WITH CHECK (app.can_write_dataset(kind, scope_key));
CREATE POLICY ds_update ON app.datasets FOR UPDATE
  USING (app.can_write_dataset(kind, scope_key)) WITH CHECK (app.can_write_dataset(kind, scope_key));
CREATE POLICY ds_delete ON app.datasets FOR DELETE USING (app.can_write_dataset(kind, scope_key));

-- One current plan per scope. Fail with a clear message if a database already
-- has duplicates (they need a person to choose which plan stays current).
DO $$
DECLARE v_dups text;
BEGIN
  SELECT string_agg(ids, '; ') INTO v_dups FROM (
    SELECT string_agg(id::text, ',' ORDER BY id) AS ids FROM app.plans
    WHERE status = 'current' AND deleted_at IS NULL
    GROUP BY tenant_id, lower(business_area), lower(sub_business_area), lower(channel), lower(location), lower(site)
    HAVING count(*) > 1) d;
  IF v_dups IS NOT NULL THEN
    RAISE EXCEPTION 'More than one current plan in the same scope (plan ids: %). Set all but one to draft, then re-run.', v_dups;
  END IF;
END $$;

-- The API demotes the previous current plan to
-- history before inserting or promoting another; this makes it a guarantee.
CREATE UNIQUE INDEX plans_one_current_per_scope ON app.plans
  (tenant_id, lower(business_area), lower(sub_business_area), lower(channel), lower(location), lower(site))
  WHERE status = 'current' AND deleted_at IS NULL;

REVOKE ALL ON FUNCTION app.dataset_ba(text), app.has_ba_role_ci(text, text), app.can_write_dataset(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.dataset_ba(text), app.has_ba_role_ci(text, text), app.can_write_dataset(text, text)
TO capacity_app;

COMMIT;
