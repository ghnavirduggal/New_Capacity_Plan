-- =============================================================================
-- 003: HR / recruitment role and hiring results.
--
-- capacity.recruiter (optionally scoped, e.g. capacity.recruiter@Retail) sits
-- between viewer and planner: it can read everything a viewer can, fails every
-- planner check (plans, settings, uploads stay read-only), and may write only
-- app.hiring_actuals for plans in its business areas. Planners and admins can
-- also record hiring results.
--
-- Ranks are compared only through app.role_rank(), so renumbering is safe.
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

CREATE OR REPLACE FUNCTION app.role_rank(role text) RETURNS int
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog AS $$
  SELECT CASE role
    WHEN 'capacity.viewer'    THEN 1
    WHEN 'capacity.recruiter' THEN 2
    WHEN 'capacity.planner'   THEN 3
    WHEN 'capacity.admin'     THEN 4
    ELSE 0 END
$$;

ALTER TABLE app.memberships DROP CONSTRAINT IF EXISTS memberships_role_check;
ALTER TABLE app.memberships ADD CONSTRAINT memberships_role_check
  CHECK (role IN ('capacity.viewer', 'capacity.recruiter', 'capacity.planner', 'capacity.admin'));

-- Hiring results per new-hire class of a plan (the class itself, with its
-- planned graduates and dates, stays in the plan's nh_classes table).
CREATE TABLE app.hiring_actuals (
  tenant_id        uuid NOT NULL DEFAULT app.current_tenant_id() REFERENCES app.tenants(id),
  plan_id          bigint NOT NULL REFERENCES app.plans(id) ON DELETE CASCADE,
  class_reference  text NOT NULL CHECK (length(class_reference) BETWEEN 1 AND 120),
  requisitions     integer CHECK (requisitions     BETWEEN 0 AND 100000),
  offers           integer CHECK (offers           BETWEEN 0 AND 100000),
  offers_accepted  integer CHECK (offers_accepted  BETWEEN 0 AND 100000),
  joined           integer CHECK (joined           BETWEEN 0 AND 100000),
  early_dropouts   integer CHECK (early_dropouts   BETWEEN 0 AND 100000),
  join_date        date,
  notes            text CHECK (length(notes) <= 1000),
  updated_by       uuid REFERENCES app.users(id),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (plan_id, class_reference),
  CHECK (offers_accepted IS NULL OR offers IS NULL OR offers_accepted <= offers),
  CHECK (early_dropouts IS NULL OR joined IS NULL OR early_dropouts <= joined)
);
CREATE INDEX ON app.hiring_actuals (tenant_id, plan_id);

CREATE TRIGGER hiring_actuals_stamp BEFORE INSERT OR UPDATE ON app.hiring_actuals
  FOR EACH ROW EXECUTE FUNCTION app.stamp_row();

-- Audit: identify the row as plan:class.
CREATE OR REPLACE FUNCTION app.audit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  r record := COALESCE(NEW, OLD);
  v_row text;
  v_old jsonb; v_new jsonb;
BEGIN
  v_row := CASE TG_TABLE_NAME
    WHEN 'plan_tables'    THEN (to_jsonb(r)->>'plan_id') || ':' || (to_jsonb(r)->>'name')
    WHEN 'datasets'       THEN (to_jsonb(r)->>'kind') || ':' || (to_jsonb(r)->>'scope_key')
    WHEN 'hiring_actuals' THEN (to_jsonb(r)->>'plan_id') || ':' || (to_jsonb(r)->>'class_reference')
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
CREATE TRIGGER hiring_actuals_audit AFTER INSERT OR UPDATE OR DELETE ON app.hiring_actuals
  FOR EACH ROW EXECUTE FUNCTION app.audit();

ALTER TABLE app.hiring_actuals ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.hiring_actuals FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON app.hiring_actuals AS RESTRICTIVE
  USING (tenant_id = app.current_tenant_id()) WITH CHECK (tenant_id = app.current_tenant_id());
CREATE POLICY ha_select ON app.hiring_actuals FOR SELECT
  USING (app.can_access_plan(plan_id, 'capacity.viewer'));
CREATE POLICY ha_insert ON app.hiring_actuals FOR INSERT
  WITH CHECK (app.can_access_plan(plan_id, 'capacity.recruiter'));
CREATE POLICY ha_update ON app.hiring_actuals FOR UPDATE
  USING (app.can_access_plan(plan_id, 'capacity.recruiter'))
  WITH CHECK (app.can_access_plan(plan_id, 'capacity.recruiter'));
CREATE POLICY ha_delete ON app.hiring_actuals FOR DELETE
  USING (app.can_access_plan(plan_id, 'capacity.planner'));

GRANT SELECT, INSERT, UPDATE, DELETE ON app.hiring_actuals TO capacity_app;

COMMIT;
