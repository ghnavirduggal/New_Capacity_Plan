-- =============================================================================
-- 031: old records are deleted after a set time (spec 0007, product owner's decision).
--
-- * Messages: 90 days. A sent alert leaves an empty mark (no subject, text or link) for 12 months,
--   so an alert that is still open and unchanged is not sent a second time.
-- * Feed and API-key run history: 12 months.
-- * Data-quality results: 12 months, but the newest result of each dataset and scope always stays:
--   it is what Data uploads and the alerts show.
--
-- The periods are fixed here and the function takes no argument, so the runtime role cannot use
-- it to delete anything newer. The worker calls it once an hour.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

CREATE POLICY dq_owner_delete ON app.dq_results FOR DELETE TO capacity_owner USING (true);

CREATE FUNCTION app.worker_delete_old_records() RETURNS TABLE (messages bigint, feed_runs bigint, dq_results bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
#variable_conflict use_column
DECLARE v_marked bigint; v_messages bigint; v_runs bigint; v_dq bigint;
BEGIN
  UPDATE app.notification_outbox
     SET subject = '', body = '', link = '', last_error = NULL, status = 'skipped', is_mark = true
   WHERE created_at < now() - interval '90 days' AND status <> 'sending' AND NOT is_mark
     AND dedupe_key LIKE 'alert:%';
  GET DIAGNOSTICS v_marked = ROW_COUNT;
  DELETE FROM app.notification_outbox
   WHERE created_at < now() - CASE WHEN is_mark THEN interval '12 months' ELSE interval '90 days' END
     AND status <> 'sending';
  GET DIAGNOSTICS v_messages = ROW_COUNT;
  DELETE FROM app.feed_runs WHERE started_at < now() - interval '12 months';
  GET DIAGNOSTICS v_runs = ROW_COUNT;
  DELETE FROM app.dq_results d
   WHERE d.checked_at < now() - interval '12 months'
     AND EXISTS (SELECT 1 FROM app.dq_results n
                  WHERE n.tenant_id = d.tenant_id AND n.kind = d.kind AND n.scope_key = d.scope_key
                    AND (n.checked_at, n.id) > (d.checked_at, d.id));
  GET DIAGNOSTICS v_dq = ROW_COUNT;
  RETURN QUERY SELECT v_marked + v_messages, v_runs, v_dq;
END $$;

REVOKE ALL ON FUNCTION app.worker_delete_old_records() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.worker_delete_old_records() TO capacity_app;

COMMIT;
