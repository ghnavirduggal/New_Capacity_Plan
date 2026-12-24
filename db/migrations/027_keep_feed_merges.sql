-- =============================================================================
-- 027: budget and hiring-results feeds gained a real "Replace existing" (spec 0005). Until now
-- both kinds always added and updated rows whatever the feed's saved mode said, so feeds saved
-- before keep doing exactly that; a person can choose Replace on the feed afterwards.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

-- FORCE row security also binds the owner: lifted for this one statement.
ALTER TABLE app.data_feeds NO FORCE ROW LEVEL SECURITY;
UPDATE app.data_feeds SET options = options || '{"mode": "append"}'::jsonb
 WHERE kind IN ('budget', 'hiring_results') AND options->>'mode' IS DISTINCT FROM 'append';
ALTER TABLE app.data_feeds FORCE ROW LEVEL SECURITY;

COMMIT;
