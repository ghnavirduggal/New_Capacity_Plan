-- =============================================================================
-- 011: fixes from the round-2 security / correctness review of the feature batch.
--
--  * Data-quality results of tenant-wide files carry the business areas of
--    their rows (dq_results.business_areas). A reader sees such a result only
--    if they can read one of those areas; personal files (headcount, shift
--    schedule) whose rows name no business area are for tenant admins only.
--    NULL keeps the old rule (readable with the dataset).
--  * Pull-feed URL query strings (pre-signed / SAS tokens) are stored
--    encrypted (data_feeds.url_query_enc, same AES-GCM key as feed
--    credentials); data_feeds.url keeps the address with "…" placeholders.
--    The audit trail never copies the encrypted value. Rows saved before this
--    migration keep working and are moved on the next feed list / save.
--  * Notifications skip people who have not signed in for
--    app.notify_max_idle_days days (default 30, set per deployment by the
--    API / worker connection: NOTIFY_MAX_IDLE_DAYS). Messages already queued
--    for them are skipped at delivery time.
--  * Tenant admins can deactivate / reactivate a person
--    (app.set_user_active): deactivation removes their memberships,
--    notification preferences (incl. Teams webhook) and queued messages, and
--    refuses their sign-in until reactivated. Both are audited.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

-- -----------------------------------------------------------------------------
-- Data quality: business-area scoping of tenant-wide results
-- -----------------------------------------------------------------------------
ALTER TABLE app.dq_results ADD COLUMN business_areas text[]
  CHECK (business_areas IS NULL OR cardinality(business_areas) <= 50);

DROP POLICY dq_select ON app.dq_results;
CREATE POLICY dq_select ON app.dq_results FOR SELECT TO capacity_app
  USING (app.can_read_dataset(scope_key) AND (
    business_areas IS NULL
    OR app.is_tenant_admin()
    OR EXISTS (SELECT 1 FROM unnest(business_areas) b WHERE app.has_ba_role_ci(b, 'capacity.viewer'))));

-- -----------------------------------------------------------------------------
-- Pull feeds: encrypted query string
-- -----------------------------------------------------------------------------
ALTER TABLE app.data_feeds ADD COLUMN url_query_enc text CHECK (length(url_query_enc) <= 8000);

CREATE OR REPLACE FUNCTION app.audit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  r record := COALESCE(NEW, OLD);
  v_row text;
  v_old jsonb; v_new jsonb;
BEGIN
  v_row := CASE TG_TABLE_NAME
    WHEN 'plan_tables'    THEN (to_jsonb(r)->>'plan_id') || ':' || (to_jsonb(r)->>'name')
    WHEN 'datasets'       THEN (to_jsonb(r)->>'kind') || ':' || (to_jsonb(r)->>'scope_key')
    WHEN 'hiring_actuals' THEN (to_jsonb(r)->>'plan_id') || ':' || (to_jsonb(r)->>'class_reference')
    ELSE to_jsonb(r)->>'id' END;
  IF TG_OP <> 'INSERT' THEN v_old := to_jsonb(OLD) - 'rows' - 'photo_url' - 'secret_hash' - 'credentials_enc' - 'teams_webhook_enc' - 'url_query_enc'; END IF;
  IF TG_OP <> 'DELETE' THEN v_new := to_jsonb(NEW) - 'rows' - 'photo_url' - 'secret_hash' - 'credentials_enc' - 'teams_webhook_enc' - 'url_query_enc'; END IF;
  -- Feed URLs: never copy query values (rows saved before 011 may still hold them).
  IF TG_TABLE_NAME = 'data_feeds' THEN
    IF v_old ? 'url' THEN v_old := v_old || jsonb_build_object('url', split_part(v_old->>'url', '?', 1)); END IF;
    IF v_new ? 'url' THEN v_new := v_new || jsonb_build_object('url', split_part(v_new->>'url', '?', 1)); END IF;
  END IF;
  IF TG_TABLE_NAME IN ('plan_tables', 'datasets') THEN
    IF TG_OP <> 'INSERT' THEN v_old := v_old || jsonb_build_object('row_count', jsonb_array_length(CASE WHEN jsonb_typeof(OLD.rows) = 'array' THEN OLD.rows ELSE '[]'::jsonb END)); END IF;
    IF TG_OP <> 'DELETE' THEN v_new := v_new || jsonb_build_object('row_count', jsonb_array_length(CASE WHEN jsonb_typeof(NEW.rows) = 'array' THEN NEW.rows ELSE '[]'::jsonb END)); END IF;
  END IF;
  INSERT INTO app.audit_log (tenant_id, user_id, action, table_name, row_id, old_data, new_data)
  VALUES ((to_jsonb(r)->>'tenant_id')::uuid, app.current_user_id(), TG_OP, TG_TABLE_NAME, v_row, v_old, v_new);
  RETURN r;
END $$;

DROP TRIGGER data_feeds_audit ON app.data_feeds;
CREATE TRIGGER data_feeds_audit AFTER INSERT OR DELETE OR UPDATE OF name, url, url_query_enc, format, kind, scope, options, mapping,
  auth_type, credentials_enc, schedule_cron, every_hours, enabled ON app.data_feeds
  FOR EACH ROW EXECUTE FUNCTION app.audit();

-- -----------------------------------------------------------------------------
-- Notifications: only people who signed in recently and are active
-- -----------------------------------------------------------------------------
CREATE FUNCTION app.notify_idle_days() RETURNS integer
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT CASE WHEN coalesce(current_setting('app.notify_max_idle_days', true), '') ~ '^[0-9]{1,5}$'
              THEN least(greatest(current_setting('app.notify_max_idle_days', true)::int, 1), 3650)
              ELSE 30 END
$$;

CREATE FUNCTION app.can_receive_notifications(p_active boolean, p_last_seen timestamptz) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT coalesce(p_active, false) AND p_last_seen IS NOT NULL
         AND p_last_seen > now() - make_interval(days => app.notify_idle_days())
$$;

CREATE OR REPLACE FUNCTION app.notify(p_event text, p_ba text, p_min_role text, p_users uuid[], p_actor text,
                                      p_subject text, p_body text, p_link text, p_dedupe text)
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  v_tenant uuid := app.current_tenant_id(); v_me uuid := app.current_user_id();
  rec record; ch text; v_n int := 0; v_on boolean; v_mode text; v_status text; v_name text; v_rows int;
BEGIN
  IF v_tenant IS NULL OR v_me IS NULL THEN
    RAISE EXCEPTION 'no request context' USING ERRCODE = '42501';
  END IF;
  IF p_event NOT IN ('plan_submitted', 'plan_decision', 'alert', 'feed_failure', 'test') THEN
    RAISE EXCEPTION 'unknown event' USING ERRCODE = '22023';
  END IF;
  -- Alerts and tests go only to the caller themself (computed in their own RLS context).
  IF p_event IN ('alert', 'test') AND (p_users IS NULL OR p_users <> ARRAY[v_me]) THEN
    RAISE EXCEPTION 'alerts are only queued for yourself' USING ERRCODE = '42501';
  END IF;
  FOR rec IN
    SELECT u.id, np.prefs,
           EXISTS (SELECT 1 FROM app.memberships m WHERE m.user_id = u.id AND m.tenant_id = v_tenant
                   AND (m.business_area = '*' OR lower(btrim(m.business_area)) = lower(btrim(p_ba)))
                   AND app.role_rank(m.role) >= app.role_rank('capacity.planner')) AS sees_names
      FROM app.users u
      JOIN app.notification_prefs np ON np.user_id = u.id AND np.tenant_id = v_tenant
     WHERE u.tenant_id = v_tenant
       -- Roles come from the last sign-in: people who have not signed in for a
       -- while (or were deactivated) receive nothing.
       AND app.can_receive_notifications(u.is_active, u.last_seen_at)
       AND u.idp_issuer NOT LIKE 'urn:cap-connect:%'
       AND (u.id <> v_me OR p_event IN ('alert', 'test'))
       AND (p_users IS NULL OR u.id = ANY (p_users))
       -- Alerts were computed in the recipient's own RLS context: no further check.
       AND (p_event IN ('alert', 'test') OR EXISTS (SELECT 1 FROM app.memberships m WHERE m.user_id = u.id AND m.tenant_id = v_tenant
                   AND CASE WHEN p_ba = '*' THEN m.business_area = '*' AND m.role = 'capacity.admin'
                            ELSE (m.business_area = '*' OR lower(btrim(m.business_area)) = lower(btrim(p_ba)))
                                 AND app.role_rank(m.role) >= app.role_rank(coalesce(p_min_role, 'capacity.viewer')) END))
  LOOP
    v_mode := coalesce(rec.prefs->>'mode', 'immediate');
    v_name := CASE WHEN rec.sees_names AND coalesce(p_actor, '') <> '' THEN left(p_actor, 120) ELSE 'A colleague' END;
    FOREACH ch IN ARRAY ARRAY['email', 'teams'] LOOP
      v_on := coalesce((rec.prefs->'events'->p_event->>ch)::boolean, false) OR p_event = 'test';
      IF NOT v_on THEN CONTINUE; END IF;
      IF p_event = 'test' AND coalesce(rec.prefs->'channels'->>ch, 'true') = 'false' THEN CONTINUE; END IF;
      v_status := CASE WHEN v_mode = 'digest' AND p_event <> 'test' THEN 'digest' ELSE 'pending' END;
      INSERT INTO app.notification_outbox (tenant_id, user_id, event_type, channel, subject, body, link, status, dedupe_key)
      VALUES (v_tenant, rec.id, p_event, ch,
              left(replace(coalesce(p_subject, ''), '{actor}', v_name), 300),
              left(replace(coalesce(p_body, ''), '{actor}', v_name), 8000),
              left(coalesce(p_link, ''), 500), v_status, p_dedupe)
      ON CONFLICT (user_id, channel, dedupe_key) WHERE dedupe_key IS NOT NULL DO NOTHING;
      GET DIAGNOSTICS v_rows = ROW_COUNT;
      v_n := v_n + v_rows;
    END LOOP;
  END LOOP;
  RETURN v_n;
END $$;

-- Delivery re-checks the recipient: messages can wait (quiet hours, retries, digests).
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
  WITH due AS (
    SELECT o.id FROM app.notification_outbox o
     WHERE (o.status = 'pending' OR (o.status = 'sending' AND o.next_attempt_at <= now()))
       AND o.next_attempt_at <= now()
     ORDER BY o.next_attempt_at LIMIT greatest(least(p_limit, 500), 1)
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
END $$;

CREATE OR REPLACE FUNCTION app.worker_digest_users()
RETURNS TABLE (user_id uuid, prefs jsonb, last_digest_at timestamptz)
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
  SELECT np.user_id, np.prefs, np.last_digest_at FROM app.notification_prefs np JOIN app.users u ON u.id = np.user_id
   WHERE app.can_receive_notifications(u.is_active, u.last_seen_at)
     AND EXISTS (SELECT 1 FROM app.notification_outbox o WHERE o.user_id = np.user_id AND o.status = 'digest')
$$;

CREATE OR REPLACE FUNCTION app.worker_alert_users(p_every_minutes int)
RETURNS TABLE (user_id uuid)
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
  SELECT np.user_id FROM app.notification_prefs np JOIN app.users u ON u.id = np.user_id
   WHERE app.can_receive_notifications(u.is_active, u.last_seen_at) AND u.idp_issuer NOT LIKE 'urn:cap-connect:%'
     AND (coalesce((np.prefs->'events'->'alert'->>'email')::boolean, false)
          OR coalesce((np.prefs->'events'->'alert'->>'teams')::boolean, false))
     AND (np.last_alert_scan_at IS NULL OR np.last_alert_scan_at < now() - make_interval(mins => greatest(p_every_minutes, 5)))
$$;

CREATE OR REPLACE FUNCTION app.begin_worker_context(p_user uuid)
RETURNS TABLE (tenant_key text, roles text[])
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
#variable_conflict use_column
DECLARE v_tenant uuid;
BEGIN
  SELECT u.tenant_id INTO v_tenant FROM app.users u
   WHERE u.id = p_user AND app.can_receive_notifications(u.is_active, u.last_seen_at)
     AND u.idp_issuer NOT LIKE 'urn:cap-connect:%';
  IF v_tenant IS NULL THEN
    RAISE EXCEPTION 'unknown, inactive or idle user' USING ERRCODE = '28000';
  END IF;
  PERFORM set_config('app.tenant_id', v_tenant::text, true);
  PERFORM set_config('app.user_id', p_user::text, true);
  UPDATE app.notification_prefs SET last_alert_scan_at = now() WHERE user_id = p_user;
  RETURN QUERY
    SELECT t.tenant_key, coalesce(array_agg(CASE WHEN m.business_area = '*' THEN m.role ELSE m.role || '@' || m.business_area END)
                                  FILTER (WHERE m.role IS NOT NULL), ARRAY[]::text[])
      FROM app.tenants t LEFT JOIN app.memberships m ON m.user_id = p_user
     WHERE t.id = v_tenant GROUP BY t.tenant_key;
END $$;

-- -----------------------------------------------------------------------------
-- Deactivate / reactivate a person (tenant admins)
-- -----------------------------------------------------------------------------
CREATE POLICY memberships_owner_deprovision ON app.memberships FOR DELETE TO capacity_owner USING (true);

CREATE FUNCTION app.set_user_active(p_user uuid, p_active boolean)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  v_tenant uuid := app.current_tenant_id(); v_me uuid := app.current_user_id();
  v_old boolean; v_issuer text; v_m int := 0; v_p int := 0; v_o int := 0;
BEGIN
  IF v_tenant IS NULL OR v_me IS NULL OR NOT app.is_tenant_admin() THEN
    RAISE EXCEPTION 'only tenant administrators can change user access' USING ERRCODE = '42501';
  END IF;
  IF p_user = v_me THEN
    RAISE EXCEPTION 'you cannot deactivate yourself' USING ERRCODE = '42501';
  END IF;
  SELECT u.is_active, u.idp_issuer INTO v_old, v_issuer FROM app.users u WHERE u.id = p_user AND u.tenant_id = v_tenant;
  IF NOT FOUND OR v_issuer LIKE 'urn:cap-connect:%' THEN
    RETURN NULL;
  END IF;
  UPDATE app.users SET is_active = p_active WHERE id = p_user;
  IF NOT p_active THEN
    DELETE FROM app.memberships WHERE user_id = p_user AND tenant_id = v_tenant;
    GET DIAGNOSTICS v_m = ROW_COUNT;
    DELETE FROM app.notification_prefs WHERE user_id = p_user;
    GET DIAGNOSTICS v_p = ROW_COUNT;
    DELETE FROM app.notification_outbox WHERE user_id = p_user;
    GET DIAGNOSTICS v_o = ROW_COUNT;
  END IF;
  INSERT INTO app.audit_log (tenant_id, user_id, action, table_name, row_id, old_data, new_data)
  VALUES (v_tenant, v_me, CASE WHEN p_active THEN 'REACTIVATE' ELSE 'DEACTIVATE' END, 'users', p_user::text,
          jsonb_build_object('is_active', v_old),
          jsonb_build_object('is_active', p_active, 'memberships_removed', v_m, 'notification_prefs_removed', v_p,
                             'messages_removed', v_o));
  RETURN p_active;
END $$;

REVOKE ALL ON FUNCTION app.notify_idle_days(), app.can_receive_notifications(boolean, timestamptz),
  app.set_user_active(uuid, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.notify_idle_days(), app.can_receive_notifications(boolean, timestamptz),
  app.set_user_active(uuid, boolean) TO capacity_app;

COMMIT;
