-- =============================================================================
-- 028: remove what nothing uses. Plans are only ever soft-deleted (app.soft_delete_plan), so the
-- API role loses its right to DELETE them; the index on memberships (user_id) repeats the first
-- column of the primary key.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

DROP POLICY IF EXISTS plans_delete ON app.plans;
REVOKE DELETE ON app.plans FROM capacity_app;
DROP INDEX IF EXISTS app.memberships_user_id_idx;

COMMIT;
