-- =============================================================================
-- 019: round-11 review (RA11-11): the worker hands out notification deliveries fairly
-- across tenants.
--
-- The worker claimed the outbox oldest-first, 100 rows a pass, for every tenant together
-- (about 200 deliveries a minute), while one user could queue far more (the test message
-- had no throttle). One tenant's backlog then delayed every other tenant's approval requests
-- and alerts. Claims now take each tenant's oldest rows in turn (round robin), so a backlog
-- in one tenant never holds up the others. The test message is also limited to one a minute
-- per user (app code).
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

CREATE OR REPLACE FUNCTION app.worker_claim_outbox(p_limit int, p_lease_seconds int)
RETURNS TABLE (id bigint, channel text, subject text, body text, link text, attempts int,
               email text, prefs jsonb, teams_webhook_enc text, tenant_id uuid, user_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
#variable_conflict use_column
BEGIN
  UPDATE app.notification_outbox o
     SET status = 'skipped', last_error = 'recipient inactive or not signed in recently'
    FROM app.users u
   WHERE u.id = o.user_id AND o.status IN ('pending', 'digest')
     AND NOT app.can_receive_notifications(u.is_active, u.last_seen_at);
  RETURN QUERY
  WITH ready AS (
    SELECT o.id, o.next_attempt_at,
           row_number() OVER (PARTITION BY o.tenant_id ORDER BY o.next_attempt_at, o.id) AS turn
      FROM app.notification_outbox o
     WHERE (o.status = 'pending' OR (o.status = 'sending' AND o.next_attempt_at <= now()))
       AND o.next_attempt_at <= now()
  ), picked AS (
    -- Each tenant's oldest first, then each tenant's second oldest...: round robin.
    SELECT r.id FROM ready r ORDER BY r.turn, r.next_attempt_at, r.id LIMIT greatest(least(p_limit, 500), 1)
  ), due AS (
    SELECT o.id FROM app.notification_outbox o JOIN picked p ON p.id = o.id
       FOR UPDATE OF o SKIP LOCKED
  ), claimed AS (
    UPDATE app.notification_outbox o SET status = 'sending', attempts = o.attempts + 1,
           next_attempt_at = now() + make_interval(secs => greatest(p_lease_seconds, 30))
      FROM due WHERE o.id = due.id
    RETURNING o.*
  )
  SELECT c.id, c.channel, c.subject, c.body, c.link, c.attempts, u.email, coalesce(np.prefs, '{}'::jsonb),
         CASE WHEN c.channel = 'teams' THEN np.teams_webhook_enc END, c.tenant_id, c.user_id
    FROM claimed c JOIN app.users u ON u.id = c.user_id
    LEFT JOIN app.notification_prefs np ON np.user_id = c.user_id;
END $$;

COMMIT;
