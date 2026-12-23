-- =============================================================================
-- 025: round-12 review (RC12-7): the rows that record "this alert was in a summary" are
-- bookkeeping, not messages.
--
-- notify_mark_handled writes one 'skipped' row per alert and channel so the alert is not sent
-- again on its own; "My recent messages" listed them (20 open alerts: 40 "Included in an alert
-- summary - skipped" rows, the summary itself pushed off the list). They are now flagged
-- is_mark and left out of the list; they stay in the outbox so the dedupe still holds.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

ALTER TABLE app.notification_outbox ADD COLUMN IF NOT EXISTS is_mark boolean NOT NULL DEFAULT false;

UPDATE app.notification_outbox SET is_mark = true
 WHERE status = 'skipped' AND subject = 'Included in an alert summary';

CREATE OR REPLACE FUNCTION app.notify_mark_handled(p_keys text[]) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE v_user uuid := app.current_user_id(); v_tenant uuid := app.current_tenant_id(); v_n int;
BEGIN
  IF v_user IS NULL OR v_tenant IS NULL THEN
    RETURN 0;
  END IF;
  INSERT INTO app.notification_outbox (tenant_id, user_id, event_type, channel, subject, body, link, status, dedupe_key, is_mark)
  SELECT v_tenant, v_user, 'alert', ch, 'Included in an alert summary', '', '', 'skipped', left(k, 300), true
    FROM unnest(coalesce(p_keys, '{}'::text[])) AS k CROSS JOIN (VALUES ('email'), ('teams')) AS c(ch)
   WHERE k LIKE 'alert:%' AND length(k) <= 300
  ON CONFLICT DO NOTHING;
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n;
END
$$;

REVOKE ALL ON FUNCTION app.notify_mark_handled(text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.notify_mark_handled(text[]) TO capacity_app;

COMMIT;
