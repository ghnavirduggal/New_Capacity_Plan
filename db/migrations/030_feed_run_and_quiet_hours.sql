-- =============================================================================
-- 030: two clean-ups from the review.
--
-- * feed_run_begin: when a worker or a request died in the middle of a load, its run record stayed
--   "running" for ever. The next run of the same feed or key closes a record more than an hour old
--   as failed.
-- * worker_finish_outbox: a message put back without an error (quiet hours) was never tried, so it
--   no longer uses up one of its delivery attempts.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

CREATE OR REPLACE FUNCTION app.feed_run_begin(p_feed_id bigint, p_api_key uuid, p_trigger text, p_kind text, p_scope_key text)
RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE v_id bigint; v_tenant uuid := app.current_tenant_id();
BEGIN
  IF v_tenant IS NULL OR app.current_user_id() IS NULL THEN
    RAISE EXCEPTION 'no request context' USING ERRCODE = '42501';
  END IF;
  IF p_feed_id IS NOT NULL THEN
    IF NOT EXISTS (SELECT 1 FROM app.data_feeds f WHERE f.id = p_feed_id AND f.tenant_id = v_tenant)
       OR NOT (app.is_tenant_admin() OR app.is_service_identity('urn:cap-connect:feed', p_feed_id::text)) THEN
      RAISE EXCEPTION 'not allowed' USING ERRCODE = '42501';
    END IF;
    UPDATE app.data_feeds SET last_status = 'running' WHERE id = p_feed_id;
  ELSE
    IF NOT EXISTS (SELECT 1 FROM app.api_keys k WHERE k.id = p_api_key AND k.tenant_id = v_tenant)
       OR NOT app.is_service_identity('urn:cap-connect:api-key', p_api_key::text) THEN
      RAISE EXCEPTION 'not allowed' USING ERRCODE = '42501';
    END IF;
  END IF;
  UPDATE app.feed_runs r SET status = 'failed', finished_at = now(),
         errors = '[{"check": "internal", "message": "The run stopped before it finished."}]'::jsonb
   WHERE r.tenant_id = v_tenant AND r.status = 'running' AND r.started_at < now() - interval '1 hour'
     AND (r.feed_id = p_feed_id OR r.api_key_id = p_api_key);
  INSERT INTO app.feed_runs (tenant_id, feed_id, api_key_id, source, trigger, kind, scope_key, status)
  VALUES (v_tenant, p_feed_id, p_api_key, CASE WHEN p_feed_id IS NULL THEN 'push' ELSE 'pull' END,
          CASE WHEN p_feed_id IS NULL THEN 'push' ELSE p_trigger END, left(coalesce(p_kind, ''), 60),
          left(coalesce(p_scope_key, ''), 600), 'running')
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

CREATE OR REPLACE FUNCTION app.worker_finish_outbox(p_id bigint, p_status text, p_error text, p_next_attempt_at timestamptz)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
  IF p_status NOT IN ('pending', 'sent', 'failed', 'skipped') THEN
    RAISE EXCEPTION 'bad status' USING ERRCODE = '22023';
  END IF;
  UPDATE app.notification_outbox
     SET attempts = CASE WHEN p_status = 'pending' AND p_error IS NULL THEN greatest(attempts - 1, 0) ELSE attempts END,
         status = p_status, last_error = left(p_error, 1000),
         next_attempt_at = coalesce(p_next_attempt_at, next_attempt_at),
         sent_at = CASE WHEN p_status = 'sent' THEN now() ELSE sent_at END
   WHERE id = p_id AND status = 'sending';
END $$;

COMMIT;
