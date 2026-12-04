-- =============================================================================
-- 007: Cost settings (the money view of a plan).
--
-- Loaded cost per FTE, overtime rate, cost per hire, agency rate, currency and
-- conversion rates, effective-dated like the other settings. Cost figures are
-- sensitive, so they are NOT stored in app.datasets (readable by viewers):
--
-- * Scopes: 'global' (tenant-wide defaults, reporting currency and conversion
--   rates), 'site|<Site>' (a site's currency and costs, for every business
--   area), '<BA>' (a business area) and '<BA>|site|<Site>' (a business area at
--   one site). Later scopes override earlier ones for a plan.
-- * Read: planners and admins only. Tenant-wide scopes ('global', 'site|...')
--   need planner rights in at least one business area; business-area scopes
--   need planner rights in THAT business area. Viewers and recruiters read
--   nothing, so their plan calculations carry no cost at all.
-- * Write: tenant-wide scopes need a tenant admin; business-area scopes need
--   planner rights in that business area.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

-- Business area of a cost scope key, or NULL for tenant-wide keys.
CREATE FUNCTION app.cost_scope_ba(p_scope_key text) RETURNS text
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog AS $$
  SELECT CASE
    WHEN p_scope_key IS NULL OR lower(btrim(p_scope_key)) = 'global' OR lower(p_scope_key) LIKE 'site|%' THEN NULL
    ELSE NULLIF(btrim(split_part(p_scope_key, '|', 1)), '')
  END
$$;

CREATE FUNCTION app.can_read_costs(p_scope_key text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT CASE
    WHEN app.cost_scope_ba(p_scope_key) IS NULL THEN app.has_any_role('capacity.planner')
    ELSE app.has_ba_role_ci(app.cost_scope_ba(p_scope_key), 'capacity.planner')
  END
$$;

CREATE FUNCTION app.can_write_costs(p_scope_key text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT CASE
    WHEN app.cost_scope_ba(p_scope_key) IS NULL THEN app.is_tenant_admin()
    ELSE app.has_ba_role_ci(app.cost_scope_ba(p_scope_key), 'capacity.planner')
  END
$$;

CREATE TABLE app.cost_settings (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id   uuid NOT NULL DEFAULT app.current_tenant_id() REFERENCES app.tenants(id),
  scope_key   text NOT NULL CHECK (length(scope_key) BETWEEN 1 AND 400),
  -- [{"effective_date": "YYYY-MM-DD", "settings": {...}}, ...] sorted by date
  versions    jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(versions) = 'array'),
  updated_by  uuid REFERENCES app.users(id),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, scope_key)
);

CREATE TRIGGER cost_settings_stamp BEFORE INSERT OR UPDATE ON app.cost_settings
  FOR EACH ROW EXECUTE FUNCTION app.stamp_row();
CREATE TRIGGER cost_settings_audit AFTER INSERT OR UPDATE OR DELETE ON app.cost_settings
  FOR EACH ROW EXECUTE FUNCTION app.audit();

ALTER TABLE app.cost_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.cost_settings FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON app.cost_settings AS RESTRICTIVE
  USING (tenant_id = app.current_tenant_id()) WITH CHECK (tenant_id = app.current_tenant_id());
CREATE POLICY cs_select ON app.cost_settings FOR SELECT USING (app.can_read_costs(scope_key));
CREATE POLICY cs_insert ON app.cost_settings FOR INSERT WITH CHECK (app.can_write_costs(scope_key));
CREATE POLICY cs_update ON app.cost_settings FOR UPDATE
  USING (app.can_write_costs(scope_key)) WITH CHECK (app.can_write_costs(scope_key));
CREATE POLICY cs_delete ON app.cost_settings FOR DELETE USING (app.can_write_costs(scope_key));

GRANT SELECT, INSERT, UPDATE, DELETE ON app.cost_settings TO capacity_app;

REVOKE ALL ON FUNCTION app.cost_scope_ba(text), app.can_read_costs(text), app.can_write_costs(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.cost_scope_ba(text), app.can_read_costs(text), app.can_write_costs(text) TO capacity_app;

COMMIT;
