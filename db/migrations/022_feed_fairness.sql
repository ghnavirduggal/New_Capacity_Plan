-- =============================================================================
-- 022: round-12 review (RA12-2): feed pulls must not let one tenant hold up the others.
--
-- * "Run now" no longer fetches inside the API request: it sets run_requested_at and the
--   worker runs the feed at its next pass (also a disabled feed, as before).
-- * app.worker_claim_feeds hands out at most ONE feed per tenant per claim, oldest first
--   across tenants, and none for a tenant that already has a pull running under an active
--   lease (a claimed feed is marked running at once), so a tenant with many (or slow) feeds
--   cannot take every worker thread.
--   It also says whether the run was asked for ("manual") or scheduled.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

ALTER TABLE app.data_feeds ADD COLUMN run_requested_at timestamptz;
CREATE INDEX data_feeds_run_requested ON app.data_feeds (run_requested_at) WHERE run_requested_at IS NOT NULL;

DROP FUNCTION app.worker_claim_feeds(int, int);
CREATE FUNCTION app.worker_claim_feeds(p_limit int, p_lease_seconds int)
RETURNS TABLE (feed_id bigint, tenant_key text, name text, kind text, scope jsonb, trigger text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
#variable_conflict use_column
BEGIN
  RETURN QUERY
  WITH cand AS (
    SELECT f.id, f.tenant_id, coalesce(f.run_requested_at, f.next_run_at) AS due_at,
           row_number() OVER (PARTITION BY f.tenant_id
                              ORDER BY (f.run_requested_at IS NULL), coalesce(f.run_requested_at, f.next_run_at), f.id) AS rn
      FROM app.data_feeds f
     WHERE ((f.enabled AND f.next_run_at IS NOT NULL AND f.next_run_at <= now()) OR f.run_requested_at IS NOT NULL)
       -- a tenant with a pull still running (its lease not yet expired) waits for it
       AND NOT EXISTS (SELECT 1 FROM app.data_feeds r
                        WHERE r.tenant_id = f.tenant_id AND r.last_status = 'running'
                          AND r.next_run_at IS NOT NULL AND r.next_run_at > now())
  ), pick AS (
    SELECT c.id FROM cand c WHERE c.rn = 1 ORDER BY c.due_at, c.id LIMIT greatest(least(p_limit, 50), 1)
  ), due AS (
    SELECT f.id, (f.run_requested_at IS NOT NULL) AS manual
      FROM app.data_feeds f JOIN pick p ON p.id = f.id
     FOR UPDATE OF f SKIP LOCKED
  ), claimed AS (
    -- marked running at once, so no other claim hands out a second feed of this tenant before
    -- the run record is opened
    UPDATE app.data_feeds f SET next_run_at = now() + make_interval(secs => greatest(p_lease_seconds, 60)),
                                run_requested_at = NULL, last_status = 'running'
      FROM due WHERE f.id = due.id
    RETURNING f.id, f.tenant_id, f.name, f.kind, f.scope, due.manual
  )
  SELECT c.id, t.tenant_key, c.name, c.kind, c.scope, CASE WHEN c.manual THEN 'manual' ELSE 'schedule' END
    FROM claimed c JOIN app.tenants t ON t.id = c.tenant_id;
END $$;

-- A worker stopping before a claimed run finished hands the claim back: due again at once, and
-- a "Run now" stays asked for (review on #133: a stopped worker lost it).
CREATE FUNCTION app.worker_release_feed(p_feed bigint, p_manual boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
  UPDATE app.data_feeds
     SET last_status = NULL,
         next_run_at = CASE WHEN enabled THEN now() ELSE NULL END,
         run_requested_at = CASE WHEN p_manual THEN now() ELSE run_requested_at END
   WHERE id = p_feed AND last_status = 'running';
END $$;

REVOKE ALL ON FUNCTION app.worker_claim_feeds(int, int), app.worker_release_feed(bigint, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.worker_claim_feeds(int, int), app.worker_release_feed(bigint, boolean) TO capacity_app;

COMMIT;
