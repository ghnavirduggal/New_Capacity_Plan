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
DECLARE v_n int;
BEGIN
  UPDATE app.notification_outbox o
     SET status = 'skipped', last_error = 'recipient inactive or not signed in recently'
    FROM app.users u
   WHERE u.id = o.user_id AND o.status IN ('pending', 'digest')
     AND NOT app.can_receive_notifications(u.is_active, u.last_seen_at);
  RETURN QUERY
  WITH tenants AS (
    SELECT DISTINCT o.tenant_id FROM app.notification_outbox o
     WHERE (o.status = 'pending' OR (o.status = 'sending' AND o.next_attempt_at <= now()))
       AND o.next_attempt_at <= now()
  ), cand AS (
    -- Fair order first, without locks: each tenant's oldest due row, then each tenant's second
    -- oldest... (round robin), over a window a few times the limit.
    SELECT r.id, row_number() OVER (ORDER BY r.turn, r.next_attempt_at, r.id) AS pos FROM (
      SELECT c.id, c.next_attempt_at,
             row_number() OVER (PARTITION BY c.tenant_id ORDER BY c.next_attempt_at, c.id) AS turn
        FROM tenants t CROSS JOIN LATERAL (
          SELECT o.id, o.tenant_id, o.next_attempt_at FROM app.notification_outbox o
           WHERE o.tenant_id = t.tenant_id
             AND (o.status = 'pending' OR (o.status = 'sending' AND o.next_attempt_at <= now()))
             AND o.next_attempt_at <= now()
           ORDER BY o.next_attempt_at, o.id
           LIMIT greatest(least(p_limit, 500), 1) * 4) c) r
     ORDER BY r.turn, r.next_attempt_at, r.id
     LIMIT greatest(least(p_limit, 500), 1) * 4
  ), due AS (
    -- Then lock in that order, skipping rows another worker holds, up to the limit: only the
    -- rows claimed are locked, and a second worker claiming at the same time takes the next
    -- free candidates instead of nothing (reviews on #124). The due test is repeated because a
    -- row can be claimed and committed between the two steps.
    SELECT o.id FROM app.notification_outbox o JOIN cand ON cand.id = o.id
     WHERE (o.status = 'pending' OR (o.status = 'sending' AND o.next_attempt_at <= now()))
       AND o.next_attempt_at <= now()
     ORDER BY cand.pos
     LIMIT greatest(least(p_limit, 500), 1)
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
  GET DIAGNOSTICS v_n = ROW_COUNT;
  IF v_n < greatest(least(p_limit, 500), 1) THEN
    -- The fair window was mostly held by other workers (a deep backlog with several workers):
    -- the rest of the limit is taken oldest first from any free due row (review on #124).
    RETURN QUERY
    WITH due AS (
      SELECT o.id FROM app.notification_outbox o
       WHERE (o.status = 'pending' OR (o.status = 'sending' AND o.next_attempt_at <= now()))
         AND o.next_attempt_at <= now()
       ORDER BY o.next_attempt_at, o.id
       LIMIT greatest(least(p_limit, 500), 1) - v_n
         FOR UPDATE SKIP LOCKED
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
  END IF;
END $$;

COMMIT;
