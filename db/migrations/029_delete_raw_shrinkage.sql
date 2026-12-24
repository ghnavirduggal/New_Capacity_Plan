-- =============================================================================
-- 029: delete the raw shrinkage rows stored by earlier uploads. They hold employee ids and nothing
-- reads them; the API no longer stores them. The weekly shrinkage worked out from them stays.
-- This cannot be undone. The audit log keeps one line per deleted dataset (row count, no rows).
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations). The table owner
-- normally obeys the row policies too (FORCE); it is switched off for the delete only.
-- =============================================================================
BEGIN;

ALTER TABLE app.datasets NO FORCE ROW LEVEL SECURITY;

DELETE FROM app.datasets
 WHERE kind IN ('shrinkage_raw_voice', 'shrinkage_raw_bo', 'shrinkage_raw_chat', 'shrinkage_raw_ob');

ALTER TABLE app.datasets FORCE ROW LEVEL SECURITY;

COMMIT;
