-- =============================================================================
-- 018: round-10 review (RA10-3): no data-quality result keeps a personal file's values.
--
-- Round 9's number check quoted the cell it could not read ("Date of Birth '01.02.1990'")
-- and ran on headcount and shift-schedule files too, so anyone who could read the business
-- area's data-quality status saw those values, even for a refused upload. The check no longer
-- reads those files for numbers and never quotes a personal file's cell; this migration
-- removes the number-format issues already stored for them.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

-- No request identity here: relax row security on this table for this transaction (as
-- migrations 006 and 017 did).
ALTER TABLE app.dq_results NO FORCE ROW LEVEL SECURITY;

UPDATE app.dq_results
   SET issues = COALESCE((SELECT jsonb_agg(i) FROM jsonb_array_elements(issues) AS i
                           WHERE i->>'check' IS DISTINCT FROM 'number_format'), '[]'::jsonb)
 WHERE kind IN ('headcount', 'roster_wide')
   AND issues @> '[{"check": "number_format"}]'::jsonb;

ALTER TABLE app.dq_results FORCE ROW LEVEL SECURITY;

COMMIT;
