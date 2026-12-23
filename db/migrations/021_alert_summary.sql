-- =============================================================================
-- 021: round-11 review (RC11-12): when someone opts into alert notifications with many alerts
-- already open, the worker sends ONE summary message, then records each of those alerts as
-- handled so they are not sent one by one later (opting in queued 159 e-mails).
--
-- app.notify_mark_handled writes 'skipped' outbox rows (never delivered) for the current user
-- only, for alert keys only, under the same per user, channel and dedupe-key uniqueness that
-- stops repeats.
-- (020 is the scoped-activity migration of the security-lows change.)
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

CREATE OR REPLACE FUNCTION app.notify_mark_handled(p_keys text[]) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE v_user uuid := app.current_user_id(); v_tenant uuid := app.current_tenant_id(); v_n int;
BEGIN
  IF v_user IS NULL OR v_tenant IS NULL THEN
    RETURN 0;
  END IF;
  INSERT INTO app.notification_outbox (tenant_id, user_id, event_type, channel, subject, body, link, status, dedupe_key)
  SELECT v_tenant, v_user, 'alert', ch, 'Included in an alert summary', '', '', 'skipped', left(k, 300)
    FROM unnest(coalesce(p_keys, '{}'::text[])) AS k CROSS JOIN (VALUES ('email'), ('teams')) AS c(ch)
   -- Alert keys only, whole (review on #124): never another event's key, never a cut-off key that
   -- would not match the one the scan writes.
   WHERE k LIKE 'alert:%' AND length(k) <= 300
  ON CONFLICT DO NOTHING;
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n;
END
$$;

REVOKE ALL ON FUNCTION app.notify_mark_handled(text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.notify_mark_handled(text[]) TO capacity_app;

COMMIT;
