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
-- * Each claim carries a token (review on #133). Only the claim's own token can finish it
--   (worker_finish_feed) or hand it back (worker_release_feed), so a stale worker never
--   clobbers a newer claim. A "Run now" stays recorded until a run that started after it
--   finishes, so a worker killed mid-run never loses it: the feed is asked for again once
--   the lease expires.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

ALTER TABLE app.data_feeds ADD COLUMN run_requested_at timestamptz,
                           ADD COLUMN claim_token uuid,
                           ADD COLUMN claimed_at timestamptz;
CREATE INDEX data_feeds_run_requested ON app.data_feeds (run_requested_at) WHERE run_requested_at IS NOT NULL;

DROP FUNCTION app.worker_claim_feeds(int, int);
CREATE FUNCTION app.worker_claim_feeds(p_limit int, p_lease_seconds int)
RETURNS TABLE (feed_id bigint, tenant_key text, name text, kind text, scope jsonb, trigger text, claim_token uuid)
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
    -- Marked running at once, so no other claim hands out a second feed of this tenant before
    -- the run record is opened. run_requested_at is kept until the run finishes.
    UPDATE app.data_feeds f SET next_run_at = now() + make_interval(secs => greatest(p_lease_seconds, 60)),
                                last_status = 'running', claim_token = gen_random_uuid(), claimed_at = now()
      FROM due WHERE f.id = due.id
    RETURNING f.id, f.tenant_id, f.name, f.kind, f.scope, due.manual, f.claim_token
  )
  SELECT c.id, t.tenant_key, c.name, c.kind, c.scope, CASE WHEN c.manual THEN 'manual' ELSE 'schedule' END, c.claim_token
    FROM claimed c JOIN app.tenants t ON t.id = c.tenant_id;
END $$;

-- The claimed run has finished (its run record is closed): a "Run now" asked before the claim
-- is done; one asked while it ran stays for the next pass. Only the claim's own token counts.
CREATE FUNCTION app.worker_finish_feed(p_feed bigint, p_token uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
  UPDATE app.data_feeds
     SET run_requested_at = CASE WHEN run_requested_at <= claimed_at THEN NULL ELSE run_requested_at END,
         claim_token = NULL
   WHERE id = p_feed AND claim_token = p_token;
END $$;

-- A claim whose run never started (worker stopping) is handed back: due again at once; a
-- "Run now" is still recorded. Only the claim's own token counts, so a stale worker cannot
-- release a newer claim.
CREATE FUNCTION app.worker_release_feed(p_feed bigint, p_token uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
  UPDATE app.data_feeds
     SET last_status = NULL, claim_token = NULL,
         next_run_at = CASE WHEN enabled THEN now() ELSE NULL END
   WHERE id = p_feed AND claim_token = p_token AND last_status = 'running';
END $$;

REVOKE ALL ON FUNCTION app.worker_claim_feeds(int, int), app.worker_finish_feed(bigint, uuid),
  app.worker_release_feed(bigint, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.worker_claim_feeds(int, int), app.worker_finish_feed(bigint, uuid),
  app.worker_release_feed(bigint, uuid) TO capacity_app;

COMMIT;
