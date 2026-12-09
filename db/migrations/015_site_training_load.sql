-- =============================================================================
-- 015: round-4 review (R4-3): a site's trainers are shared by every business area.
--
-- The business-area optimiser shares a site's trainer capacity / classroom seats /
-- concurrent-class limit between the plans it optimises, and classes already planned
-- count against them. A planner can only read the plans of their own business areas,
-- so classes planned by OTHER business areas at the same site were invisible and the
-- optimiser over-booked the trainers.
--
-- app.site_training_load(sites, from, to) returns, per site and week, only the number
-- of trainees in training and the number of classes in training, summed over every
-- current (or draft) plan of the caller's tenant at those sites: no plan names,
-- business areas, class references or personal data. It is SECURITY DEFINER with a
-- pinned search_path, open to planners and admins only (42501 otherwise), and always
-- scoped to the caller's tenant (app.current_tenant_id(); the RESTRICTIVE
-- tenant_isolation policies still apply to the owner).
--
-- Dates follow the engine (calc/engine.py _class_dates): training runs from
-- training_start to training_end, else training_start + training_weeks weeks - 1 day;
-- a class with neither an end nor training weeks has no training phase. Cancelled /
-- closed classes and classes with no starters are ignored. Dates are read as ISO
-- (YYYY-MM-DD), as the API stores them.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

-- The aggregate runs as the owner: let the owner read the new-hire class tables (only
-- them; the tenant_isolation policy still applies).
DROP POLICY IF EXISTS pt_owner_read_classes ON app.plan_tables;
CREATE POLICY pt_owner_read_classes ON app.plan_tables FOR SELECT TO capacity_owner
  USING (name = 'nh_classes');

CREATE OR REPLACE FUNCTION app.try_iso_date(p text) RETURNS date
LANGUAGE plpgsql IMMUTABLE SET search_path = pg_catalog AS $$
BEGIN
  IF p IS NULL OR p !~ '^\d{4}-\d{2}-\d{2}' THEN
    RETURN NULL;
  END IF;
  RETURN substr(p, 1, 10)::date;
EXCEPTION WHEN others THEN
  RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION app.try_num(p jsonb) RETURNS numeric
LANGUAGE plpgsql IMMUTABLE SET search_path = pg_catalog AS $$
DECLARE v text;
BEGIN
  IF p IS NULL OR jsonb_typeof(p) NOT IN ('number', 'string') THEN
    RETURN NULL;
  END IF;
  v := btrim(p #>> '{}');
  IF v !~ '^-?\d+(\.\d+)?([eE][-+]?\d+)?$' THEN
    RETURN NULL;
  END IF;
  RETURN v::numeric;
EXCEPTION WHEN others THEN
  RETURN NULL;
END $$;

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
      AND p.deleted_at IS NULL AND p.status IN ('current', 'draft')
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

REVOKE ALL ON FUNCTION app.try_iso_date(text), app.try_num(jsonb), app.site_training_load(text[], date, date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.site_training_load(text[], date, date) TO capacity_app;

COMMIT;
