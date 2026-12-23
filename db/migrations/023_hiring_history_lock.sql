-- =============================================================================
-- 023: round-12 review (RD12-1): hiring results could still be written into a History
-- (locked) plan. app.plan_tables and app.plans carry the History lock since 001, but
-- app.hiring_actuals (003) never did: a recruiter's save, or an ATS integration still keyed
-- to the old plan id, changed a frozen plan's supply.
--
-- app.plan_locked_guard() is the lock alone (no stamping), so it can sit on any table owned
-- by a plan. tests/test_guards.py checks that every table referencing app.plans carries it
-- (or plan_tables_guard), apart from an explicit allow-list.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

CREATE FUNCTION app.plan_locked_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE v_status text; v_plan bigint := COALESCE(NEW.plan_id, OLD.plan_id);
BEGIN
  -- SECURITY DEFINER: the plan's status is read whatever the caller may see. A plan deleted in
  -- the same statement (ON DELETE CASCADE) has no row any more, so its rows can go with it.
  SELECT p.status INTO v_status FROM app.plans p WHERE p.id = v_plan;
  IF v_status = 'history' THEN
    RAISE EXCEPTION 'plan is locked (history)' USING ERRCODE = '42501';
  END IF;
  IF TG_OP = 'UPDATE' AND NEW.plan_id <> OLD.plan_id THEN
    RAISE EXCEPTION 'plan_id is immutable' USING ERRCODE = '42501';
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION app.plan_locked_guard() FROM PUBLIC;

CREATE TRIGGER hiring_actuals_locked BEFORE INSERT OR UPDATE OR DELETE ON app.hiring_actuals
  FOR EACH ROW EXECUTE FUNCTION app.plan_locked_guard();

COMMIT;
