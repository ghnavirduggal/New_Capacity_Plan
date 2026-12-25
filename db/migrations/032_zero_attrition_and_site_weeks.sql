-- =============================================================================
-- 032: two fixes from the December 2026 review.
--
-- 1. A planned attrition of 0 % now means no leavers; blank means the uploaded history. Until now
--    0 meant the history as well, and Settings stored it without being asked. So plans keep their
--    figures, a stored 0 becomes blank. Where the organisation also stores another figure, a 0 at a
--    narrower scope was typed to replace it and stays 0.
-- 2. app.site_training_load books a class into the weeks of its own business area (spec 0011), not
--    always Monday weeks. Otherwise unchanged from 016; grants are kept by CREATE OR REPLACE.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

ALTER TABLE app.datasets NO FORCE ROW LEVEL SECURITY;

DO $$
DECLARE
  d record;
  v_other boolean;
BEGIN
  FOR d IN
    SELECT s.tenant_id, s.scope_key, s.rows FROM app.datasets s
     WHERE s.kind = 'settings' AND jsonb_typeof(s.rows) = 'array'
       AND EXISTS (SELECT 1 FROM jsonb_array_elements(s.rows) e
                    WHERE app.try_num(e.value -> 'settings' -> 'planned_attrition_annual_pct') = 0)
  LOOP
    PERFORM set_config('app.tenant_id', d.tenant_id::text, true);
    SELECT EXISTS (SELECT 1 FROM app.datasets o,
                          jsonb_array_elements(CASE WHEN jsonb_typeof(o.rows) = 'array' THEN o.rows ELSE '[]'::jsonb END) e
                    WHERE o.tenant_id = d.tenant_id AND o.kind = 'settings'
                      AND app.try_num(e.value -> 'settings' -> 'planned_attrition_annual_pct') > 0) INTO v_other;
    CONTINUE WHEN v_other AND d.scope_key <> 'global';
    UPDATE app.datasets t
       SET rows = (SELECT jsonb_agg(CASE WHEN app.try_num(e.value -> 'settings' -> 'planned_attrition_annual_pct') = 0
                                         THEN e.value #- '{settings,planned_attrition_annual_pct}' ELSE e.value END ORDER BY e.ordinality)
                     FROM jsonb_array_elements(d.rows) WITH ORDINALITY e)
     WHERE t.tenant_id = d.tenant_id AND t.kind = 'settings' AND t.scope_key = d.scope_key;
  END LOOP;
END $$;

ALTER TABLE app.datasets FORCE ROW LEVEL SECURITY;

-- The function runs as the owner: let it read the week starts (tenant_isolation still applies).
CREATE POLICY ds_owner_read_week_start ON app.datasets FOR SELECT TO capacity_owner USING (kind = 'week_start');

CREATE OR REPLACE FUNCTION app.site_training_load(p_sites text[], p_from date, p_to date)
RETURNS TABLE (site_key text, week_start date, trainees numeric, classes integer)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
  IF app.current_tenant_id() IS NULL OR NOT app.has_any_role('capacity.planner') THEN
    RAISE EXCEPTION 'the site training load is open to planners and admins only' USING ERRCODE = '42501';
  END IF;
  IF p_from IS NULL OR p_to IS NULL OR p_to < p_from OR p_to > p_from + 1200
     OR coalesce(array_length(p_sites, 1), 0) > 200 THEN
    RAISE EXCEPTION 'invalid site training load request' USING ERRCODE = '22023';
  END IF;
  RETURN QUERY
  WITH wanted AS (
    SELECT DISTINCT lower(btrim(x)) AS s FROM unnest(coalesce(p_sites, ARRAY[]::text[])) AS x
    WHERE btrim(coalesce(x, '')) <> ''
  ), area AS (      -- days from a week's Monday to the area's first day (calc.util.week_shift)
    SELECT lower(regexp_replace(btrim(d.scope_key), '\s+', ' ', 'g')) AS ba,
           ((app.try_num(d.rows -> -1 -> 'day')::int + 3) % 7) - 3 AS shift
    FROM app.datasets d
    WHERE d.tenant_id = app.current_tenant_id() AND d.kind = 'week_start' AND jsonb_typeof(d.rows) = 'array'
  ), cls AS (
    SELECT lower(btrim(p.site)) AS s, c.value AS c,
           coalesce((SELECT a.shift FROM area a
                      WHERE a.ba = lower(regexp_replace(btrim(p.business_area), '\s+', ' ', 'g')) LIMIT 1), 0) AS shift
    FROM app.plans p
    JOIN app.plan_tables t ON t.plan_id = p.id AND t.name = 'nh_classes'
    CROSS JOIN LATERAL jsonb_array_elements(
      CASE WHEN jsonb_typeof(t.rows) = 'array' THEN t.rows ELSE '[]'::jsonb END) AS c(value)
    WHERE p.tenant_id = app.current_tenant_id() AND t.tenant_id = app.current_tenant_id()
      AND p.deleted_at IS NULL AND p.status = 'current'
      AND lower(btrim(p.site)) IN (SELECT w.s FROM wanted w)
  ), dated AS (
    SELECT cls.s, cls.shift, app.try_num(cls.c -> 'grads_needed') AS size,
           app.try_iso_date(cls.c ->> 'training_start') AS tr_s,
           app.try_iso_date(cls.c ->> 'training_end') AS tr_e_typed,
           app.try_num(cls.c -> 'training_weeks') AS tw,
           lower(btrim(coalesce(cls.c ->> 'status', ''))) AS st
    FROM cls WHERE jsonb_typeof(cls.c) = 'object'
  ), spans AS (
    SELECT d.s, d.shift, d.size, d.tr_s,
           LEAST(coalesce(d.tr_e_typed,
                          CASE WHEN coalesce(d.tw, 0) <> 0 THEN d.tr_s + floor(d.tw * 7)::int - 1 ELSE d.tr_s END),
                 d.tr_s + 104 * 7) AS tr_e,
           d.tw
    FROM dated d
    WHERE d.tr_s IS NOT NULL AND d.size > 0 AND d.st NOT IN ('cancelled', 'canceled', 'closed')
      AND abs(coalesce(d.tw, 0)) <= 520
  ), weeks AS (
    SELECT sp.s, sp.size,
           generate_series(date_trunc('week', sp.tr_s - sp.shift)::date, date_trunc('week', sp.tr_e - sp.shift)::date,
                           interval '1 week')::date AS wk
    FROM spans sp
    WHERE NOT (sp.tr_e < sp.tr_s + 1 AND coalesce(sp.tw, 0) = 0)
  )
  SELECT w.s, w.wk, sum(w.size), count(*)::int
  FROM weeks w
  WHERE w.wk BETWEEN p_from AND p_to
  GROUP BY w.s, w.wk;
END $$;

COMMIT;
