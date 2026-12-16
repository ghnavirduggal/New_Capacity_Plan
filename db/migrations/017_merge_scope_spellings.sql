-- =============================================================================
-- 017: round-7 review (RC7-5): one stored scope per name, whatever its spelling.
--
-- Scope names match ignoring case and spaces, but Settings and holiday saves used to
-- write under the exact spelling typed. "retail|cards|voice" then became a second,
-- parallel scope next to "Retail|Cards|Voice": each spelling's plans read their own
-- row, and a save under the new spelling started from empty. The API now reuses the
-- stored spelling (store.stored_scope_key). This migration merges the variants that
-- already exist, for settings and holidays:
--   * the spelling kept is the one whose business area most plans use (then the most
--     recently saved one);
--   * settings versions are combined by effective date, holidays by date; where two
--     spellings have the same date, the more recently saved one wins.
-- Other kinds are left as they are: reads and writes now go to their most recently
-- saved spelling.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

-- The migration has no request identity: relax row security on these two tables for this
-- transaction (as migration 006 did) and set each tenant before writing, because the
-- datasets stamp trigger takes the tenant from the session.
ALTER TABLE app.datasets NO FORCE ROW LEVEL SECURITY;
ALTER TABLE app.plans NO FORCE ROW LEVEL SECURITY;

DO $$
DECLARE
  g record;
  v_keep text;
  v_merged jsonb;
  v_field text;
BEGIN
  FOR g IN
    SELECT d.tenant_id, d.kind,
           array_agg(d.scope_key ORDER BY d.updated_at DESC, d.scope_key) AS keys
      FROM app.datasets d
     WHERE d.kind IN ('settings', 'holidays')
     GROUP BY d.tenant_id, d.kind,
              lower(regexp_replace(regexp_replace(btrim(d.scope_key), '\s+', ' ', 'g'), ' ?\| ?', '|', 'g'))
    HAVING count(*) > 1
  LOOP
    PERFORM set_config('app.tenant_id', g.tenant_id::text, true);

    SELECT u.k INTO v_keep
      FROM unnest(g.keys) WITH ORDINALITY AS u(k, ord)
     ORDER BY (SELECT count(*) FROM app.plans p
                WHERE p.tenant_id = g.tenant_id AND p.deleted_at IS NULL
                  AND p.business_area = btrim(split_part(u.k, '|', 1))) DESC, u.ord
     LIMIT 1;

    v_field := CASE g.kind WHEN 'settings' THEN 'effective_date' ELSE 'date' END;
    SELECT coalesce(jsonb_agg(x.e ORDER BY x.e ->> v_field), '[]'::jsonb) INTO v_merged
      FROM (
        SELECT DISTINCT ON (e ->> v_field) e
          FROM unnest(g.keys) WITH ORDINALITY AS u(k, ord)
          JOIN app.datasets d ON d.tenant_id = g.tenant_id AND d.kind = g.kind AND d.scope_key = u.k
          CROSS JOIN LATERAL jsonb_array_elements(
                 CASE WHEN jsonb_typeof(d.rows) = 'array' THEN d.rows ELSE '[]'::jsonb END) AS e
         WHERE jsonb_typeof(e) = 'object' AND coalesce(e ->> v_field, '') <> ''
         ORDER BY e ->> v_field, u.ord
      ) x;

    UPDATE app.datasets SET rows = v_merged
     WHERE tenant_id = g.tenant_id AND kind = g.kind AND scope_key = v_keep;
    DELETE FROM app.datasets
     WHERE tenant_id = g.tenant_id AND kind = g.kind AND scope_key = ANY (g.keys) AND scope_key <> v_keep;
  END LOOP;
END $$;

ALTER TABLE app.datasets FORCE ROW LEVEL SECURITY;
ALTER TABLE app.plans FORCE ROW LEVEL SECURITY;

COMMIT;
