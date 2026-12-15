-- =============================================================================
-- 016: round-6 review (RB6-10): shared outputs use the plan of record.
--
-- A Save-As alternative is stored as status 'draft' (not current). Migration 015
-- counted the classes of 'current' AND 'draft' plans against a site's trainers, so
-- every alternative's copied classes were booked twice. Only current plans (the plan
-- of record per scope) count now. The function is otherwise unchanged; grants are
-- kept by CREATE OR REPLACE.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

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
  ), cls AS (
    SELECT lower(btrim(p.site)) AS s, c.value AS c
    FROM app.plans p
    JOIN app.plan_tables t ON t.plan_id = p.id AND t.name = 'nh_classes'
    CROSS JOIN LATERAL jsonb_array_elements(
      CASE WHEN jsonb_typeof(t.rows) = 'array' THEN t.rows ELSE '[]'::jsonb END) AS c(value)
    WHERE p.tenant_id = app.current_tenant_id() AND t.tenant_id = app.current_tenant_id()
      AND p.deleted_at IS NULL AND p.status = 'current'
      AND lower(btrim(p.site)) IN (SELECT w.s FROM wanted w)
  ), dated AS (
    SELECT cls.s, app.try_num(cls.c -> 'grads_needed') AS size,
           app.try_iso_date(cls.c ->> 'training_start') AS tr_s,
           app.try_iso_date(cls.c ->> 'training_end') AS tr_e_typed,
           app.try_num(cls.c -> 'training_weeks') AS tw,
           lower(btrim(coalesce(cls.c ->> 'status', ''))) AS st
    FROM cls WHERE jsonb_typeof(cls.c) = 'object'
  ), spans AS (
    SELECT d.s, d.size, d.tr_s,
           LEAST(coalesce(d.tr_e_typed,
                          CASE WHEN coalesce(d.tw, 0) <> 0 THEN d.tr_s + floor(d.tw * 7)::int - 1 ELSE d.tr_s END),
                 d.tr_s + 104 * 7) AS tr_e,
           d.tw
    FROM dated d
    WHERE d.tr_s IS NOT NULL AND d.size > 0 AND d.st NOT IN ('cancelled', 'canceled', 'closed')
      AND abs(coalesce(d.tw, 0)) <= 520
  ), weeks AS (
    SELECT sp.s, sp.size,
           generate_series(date_trunc('week', sp.tr_s)::date, date_trunc('week', sp.tr_e)::date,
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
