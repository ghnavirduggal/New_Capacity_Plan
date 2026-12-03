-- =============================================================================
-- 010: Automatic data feeds (push API keys, scheduled pulls), data-quality
--      results, and e-mail / Microsoft Teams notifications.
--
-- Service identities
--   API keys and pull feeds act through the SAME path as people: the API calls
--   app.begin_request() with a synthetic identity
--       issuer 'urn:cap-connect:api-key' / 'urn:cap-connect:feed'
--       subject = the key's / feed's id
--   and roles derived from the key's or feed's scope (capacity.planner@<BA>
--   for business-area data; capacity.admin only for organisation-wide kinds).
--   So every load is checked by the same RLS policies as a manual upload, and
--   every row it writes is audited as that key or feed (app.audit_log.user_id,
--   app.activity.actor_id). Identities under urn:cap-connect:* never receive
--   notifications.
--
-- Secrets
--   * API key secrets: only a SHA-256 hash is stored (the secret is 256 random
--     bits, so a slow hash adds nothing). The hash column is NOT readable by the
--     runtime role; keys are checked by app.authenticate_api_key().
--   * Pull-feed credentials and personal Teams webhook URLs are stored as
--     AES-256-GCM ciphertext produced by the API with a key held only in the
--     API/worker environment (CAPACITY_SECRETS_KEY). The database never sees
--     the plaintext and the API never returns it.
--
-- Worker functions (SECURITY DEFINER, prefixed worker_) let the background
-- worker find due feeds and pending messages across tenants without a request
-- identity. They return only what the worker needs; see docs/ARCHITECTURE.md
-- (threat model) for the residual risk, which is the same class as
-- begin_request (code running as capacity_app is trusted to pass identities).
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

-- -----------------------------------------------------------------------------
-- API keys (push ingestion)
-- -----------------------------------------------------------------------------
CREATE TABLE app.api_keys (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id      uuid NOT NULL DEFAULT app.current_tenant_id() REFERENCES app.tenants(id),
  name           text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  secret_hash    text NOT NULL CHECK (secret_hash ~ '^[0-9a-f]{64}$'),
  hint           text NOT NULL DEFAULT '' CHECK (length(hint) <= 20),
  kinds          text[] NOT NULL CHECK (cardinality(kinds) BETWEEN 1 AND 20),
  business_areas text[] NOT NULL CHECK (cardinality(business_areas) BETWEEN 1 AND 50),
  created_by     uuid NOT NULL DEFAULT app.current_user_id() REFERENCES app.users(id),
  created_at     timestamptz NOT NULL DEFAULT now(),
  expires_at     timestamptz,
  last_used_at   timestamptz,
  revoked_at     timestamptz,
  revoked_by     uuid REFERENCES app.users(id)
);
CREATE INDEX ON app.api_keys (tenant_id, created_at DESC);

-- -----------------------------------------------------------------------------
-- Pull feeds
-- -----------------------------------------------------------------------------
CREATE TABLE app.data_feeds (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id        uuid NOT NULL DEFAULT app.current_tenant_id() REFERENCES app.tenants(id),
  name             text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  url              text NOT NULL CHECK (length(url) BETWEEN 8 AND 2000),
  format           text NOT NULL CHECK (format IN ('csv', 'json', 'xlsx')),
  kind             text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]{0,60}$'),
  scope            jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(scope) = 'object'),
  options          jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(options) = 'object'),
  mapping          jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(mapping) = 'object'),
  auth_type        text NOT NULL DEFAULT 'none' CHECK (auth_type IN ('none', 'bearer', 'basic', 'header')),
  credentials_enc  text CHECK (length(credentials_enc) <= 8000),
  schedule_cron    text CHECK (length(schedule_cron) <= 120),
  every_hours      integer CHECK (every_hours BETWEEN 1 AND 744),
  enabled          boolean NOT NULL DEFAULT false,
  next_run_at      timestamptz,
  last_run_at      timestamptz,
  last_status      text CHECK (last_status IN ('running', 'ok', 'warning', 'blocked', 'failed')),
  last_error       text CHECK (length(last_error) <= 2000),
  created_by       uuid NOT NULL DEFAULT app.current_user_id() REFERENCES app.users(id),
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_by       uuid REFERENCES app.users(id),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  CHECK (schedule_cron IS NULL OR every_hours IS NULL)
);
CREATE INDEX ON app.data_feeds (next_run_at) WHERE enabled;

-- Run history for pull feeds and push loads.
CREATE TABLE app.feed_runs (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id    uuid NOT NULL REFERENCES app.tenants(id),
  feed_id      bigint REFERENCES app.data_feeds(id) ON DELETE CASCADE,
  api_key_id   uuid REFERENCES app.api_keys(id) ON DELETE CASCADE,
  source       text NOT NULL CHECK (source IN ('pull', 'push')),
  trigger      text NOT NULL DEFAULT 'schedule' CHECK (trigger IN ('schedule', 'manual', 'push')),
  kind         text NOT NULL DEFAULT '' CHECK (length(kind) <= 60),
  scope_key    text NOT NULL DEFAULT '' CHECK (length(scope_key) <= 600),
  status       text NOT NULL CHECK (status IN ('running', 'ok', 'warning', 'blocked', 'failed')),
  rows_in      integer NOT NULL DEFAULT 0,
  rows_loaded  integer NOT NULL DEFAULT 0,
  errors       jsonb NOT NULL DEFAULT '[]'::jsonb,
  warnings     jsonb NOT NULL DEFAULT '[]'::jsonb,
  started_at   timestamptz NOT NULL DEFAULT now(),
  finished_at  timestamptz,
  CHECK (feed_id IS NOT NULL OR api_key_id IS NOT NULL)
);
CREATE INDEX ON app.feed_runs (tenant_id, feed_id, started_at DESC);
CREATE INDEX ON app.feed_runs (tenant_id, api_key_id, started_at DESC);

-- -----------------------------------------------------------------------------
-- Data-quality results (one row per checked load: upload, push or pull)
-- -----------------------------------------------------------------------------
CREATE TABLE app.dq_results (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id   uuid NOT NULL DEFAULT app.current_tenant_id() REFERENCES app.tenants(id),
  kind        text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]{0,60}$'),
  scope_key   text NOT NULL CHECK (length(scope_key) BETWEEN 1 AND 600),
  source      text NOT NULL CHECK (source IN ('upload', 'push', 'pull')),
  status      text NOT NULL CHECK (status IN ('ok', 'warning', 'blocked')),
  rows_in     integer NOT NULL DEFAULT 0,
  issues      jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(issues) = 'array'),
  latest_period date,
  checked_by  uuid NOT NULL DEFAULT app.current_user_id() REFERENCES app.users(id),
  checked_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON app.dq_results (tenant_id, kind, scope_key, checked_at DESC);

-- -----------------------------------------------------------------------------
-- Notifications
-- -----------------------------------------------------------------------------
-- Per-person preferences. Not on app.users.profile, which colleagues can read.
CREATE TABLE app.notification_prefs (
  tenant_id         uuid NOT NULL DEFAULT app.current_tenant_id() REFERENCES app.tenants(id),
  user_id           uuid PRIMARY KEY DEFAULT app.current_user_id() REFERENCES app.users(id) ON DELETE CASCADE,
  prefs             jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(prefs) = 'object'),
  teams_webhook_enc text CHECK (length(teams_webhook_enc) <= 8000),
  last_digest_at    timestamptz,
  last_alert_scan_at timestamptz,
  updated_at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE app.notification_outbox (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id       uuid NOT NULL REFERENCES app.tenants(id),
  user_id         uuid NOT NULL REFERENCES app.users(id) ON DELETE CASCADE,
  event_type      text NOT NULL CHECK (event_type IN ('plan_submitted', 'plan_decision', 'alert', 'feed_failure', 'digest', 'test')),
  channel         text NOT NULL CHECK (channel IN ('email', 'teams')),
  subject         text NOT NULL CHECK (length(subject) <= 300),
  body            text NOT NULL CHECK (length(body) <= 8000),
  link            text NOT NULL DEFAULT '' CHECK (length(link) <= 500),
  status          text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sending', 'sent', 'failed', 'digest', 'digested', 'skipped')),
  attempts        integer NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  last_error      text CHECK (length(last_error) <= 1000),
  dedupe_key      text CHECK (length(dedupe_key) <= 300),
  created_at      timestamptz NOT NULL DEFAULT now(),
  sent_at         timestamptz
);
CREATE INDEX ON app.notification_outbox (status, next_attempt_at);
CREATE INDEX ON app.notification_outbox (tenant_id, user_id, created_at DESC);
CREATE UNIQUE INDEX notification_outbox_dedupe ON app.notification_outbox (user_id, channel, dedupe_key)
  WHERE dedupe_key IS NOT NULL;

-- -----------------------------------------------------------------------------
-- Triggers: server-stamped tenant / updated_by, audit
-- -----------------------------------------------------------------------------
CREATE FUNCTION app.stamp_feed() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  IF TG_OP = 'UPDATE' AND (NEW.id <> OLD.id OR NEW.tenant_id <> OLD.tenant_id OR NEW.created_by <> OLD.created_by) THEN
    RAISE EXCEPTION 'ownership columns are immutable' USING ERRCODE = '42501';
  END IF;
  IF TG_OP = 'INSERT' THEN
    NEW.tenant_id := app.current_tenant_id();
    NEW.created_by := app.current_user_id();
  END IF;
  NEW.updated_by := app.current_user_id();
  NEW.updated_at := now();
  RETURN NEW;
END $$;
CREATE TRIGGER data_feeds_stamp BEFORE INSERT OR UPDATE ON app.data_feeds
  FOR EACH ROW EXECUTE FUNCTION app.stamp_feed();

CREATE FUNCTION app.api_keys_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    NEW.tenant_id := app.current_tenant_id();
    NEW.created_by := app.current_user_id();
    NEW.revoked_at := NULL; NEW.revoked_by := NULL; NEW.last_used_at := NULL;
    RETURN NEW;
  END IF;
  -- Only revocation (and name) may change; a revoked key stays revoked.
  IF NEW.id <> OLD.id OR NEW.tenant_id <> OLD.tenant_id OR NEW.secret_hash <> OLD.secret_hash
     OR NEW.kinds <> OLD.kinds OR NEW.business_areas <> OLD.business_areas OR NEW.created_by <> OLD.created_by
     OR NEW.created_at <> OLD.created_at OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
     OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at) THEN
    RAISE EXCEPTION 'API keys cannot be changed, only revoked' USING ERRCODE = '42501';
  END IF;
  IF NEW.revoked_at IS NOT NULL AND OLD.revoked_at IS NULL THEN
    NEW.revoked_at := now();
    NEW.revoked_by := app.current_user_id();
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER api_keys_guard BEFORE INSERT OR UPDATE ON app.api_keys
  FOR EACH ROW EXECUTE FUNCTION app.api_keys_guard();

CREATE FUNCTION app.stamp_owned_row() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    NEW.tenant_id := app.current_tenant_id();
    NEW.user_id := app.current_user_id();
  ELSE
    NEW.tenant_id := OLD.tenant_id;   -- the owner never changes
    NEW.user_id := OLD.user_id;
  END IF;
  NEW.updated_at := now();
  RETURN NEW;
END $$;
CREATE TRIGGER notification_prefs_stamp BEFORE INSERT OR UPDATE ON app.notification_prefs
  FOR EACH ROW EXECUTE FUNCTION app.stamp_owned_row();

CREATE FUNCTION app.stamp_dq() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  NEW.tenant_id := app.current_tenant_id();
  NEW.checked_by := app.current_user_id();
  NEW.checked_at := now();
  RETURN NEW;
END $$;
CREATE TRIGGER dq_results_stamp BEFORE INSERT ON app.dq_results
  FOR EACH ROW EXECUTE FUNCTION app.stamp_dq();

-- Audit: never copy secrets or hashes into the audit log.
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
  IF TG_OP <> 'INSERT' THEN v_old := to_jsonb(OLD) - 'rows' - 'photo_url' - 'secret_hash' - 'credentials_enc' - 'teams_webhook_enc'; END IF;
  IF TG_OP <> 'DELETE' THEN v_new := to_jsonb(NEW) - 'rows' - 'photo_url' - 'secret_hash' - 'credentials_enc' - 'teams_webhook_enc'; END IF;
  IF TG_TABLE_NAME IN ('plan_tables', 'datasets') THEN
    IF TG_OP <> 'INSERT' THEN v_old := v_old || jsonb_build_object('row_count', jsonb_array_length(CASE WHEN jsonb_typeof(OLD.rows) = 'array' THEN OLD.rows ELSE '[]'::jsonb END)); END IF;
    IF TG_OP <> 'DELETE' THEN v_new := v_new || jsonb_build_object('row_count', jsonb_array_length(CASE WHEN jsonb_typeof(NEW.rows) = 'array' THEN NEW.rows ELSE '[]'::jsonb END)); END IF;
  END IF;
  INSERT INTO app.audit_log (tenant_id, user_id, action, table_name, row_id, old_data, new_data)
  VALUES ((to_jsonb(r)->>'tenant_id')::uuid, app.current_user_id(), TG_OP, TG_TABLE_NAME, v_row, v_old, v_new);
  RETURN r;
END $$;
-- Configuration changes are audited; bookkeeping (last used, next run) is not.
CREATE TRIGGER api_keys_audit AFTER INSERT OR DELETE OR UPDATE OF name, revoked_at ON app.api_keys
  FOR EACH ROW EXECUTE FUNCTION app.audit();
CREATE TRIGGER data_feeds_audit AFTER INSERT OR DELETE OR UPDATE OF name, url, format, kind, scope, options, mapping,
  auth_type, credentials_enc, schedule_cron, every_hours, enabled ON app.data_feeds
  FOR EACH ROW EXECUTE FUNCTION app.audit();

-- -----------------------------------------------------------------------------
-- Row-Level Security
-- -----------------------------------------------------------------------------
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['api_keys','data_feeds','feed_runs','dq_results','notification_prefs','notification_outbox'] LOOP
    EXECUTE format('ALTER TABLE app.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE app.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON app.%I AS RESTRICTIVE TO capacity_app
         USING (tenant_id = app.current_tenant_id()) WITH CHECK (tenant_id = app.current_tenant_id())', t);
  END LOOP;
END $$;

-- Keys and feeds: tenant administrators only. A feed's own service identity
-- may read its feed (the worker loads its configuration as the feed).
CREATE FUNCTION app.is_service_identity(p_issuer text, p_subject text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT EXISTS (SELECT 1 FROM app.users u WHERE u.id = app.current_user_id()
                 AND u.idp_issuer = p_issuer AND u.idp_subject = p_subject)
$$;

CREATE POLICY ak_admin ON app.api_keys FOR ALL TO capacity_app
  USING (app.is_tenant_admin()) WITH CHECK (app.is_tenant_admin());
CREATE POLICY df_admin ON app.data_feeds FOR ALL TO capacity_app
  USING (app.is_tenant_admin()) WITH CHECK (app.is_tenant_admin());
CREATE POLICY df_self ON app.data_feeds FOR SELECT TO capacity_app
  USING (app.is_service_identity('urn:cap-connect:feed', id::text));
-- Run history: read by tenant admins; written only by the SECURITY DEFINER
-- functions below (no INSERT/UPDATE grant), so it cannot be forged.
CREATE POLICY fr_admin ON app.feed_runs FOR SELECT TO capacity_app USING (app.is_tenant_admin());
CREATE POLICY fr_owner ON app.feed_runs FOR ALL TO capacity_owner USING (true) WITH CHECK (true);
CREATE POLICY ak_owner ON app.api_keys FOR ALL TO capacity_owner USING (true) WITH CHECK (true);
CREATE POLICY df_owner ON app.data_feeds FOR ALL TO capacity_owner USING (true) WITH CHECK (true);

-- Data quality: read with the dataset (business-area rule of migration 005);
-- written by whoever loads data into that dataset (or records hiring results).
CREATE POLICY dq_select ON app.dq_results FOR SELECT TO capacity_app USING (app.can_read_dataset(scope_key));
CREATE POLICY dq_insert ON app.dq_results FOR INSERT TO capacity_app
  WITH CHECK (checked_by = app.current_user_id() AND (
    app.can_write_dataset(kind, scope_key)
    OR (kind = 'hiring_actuals' AND app.dataset_ba(scope_key) IS NOT NULL
        AND app.has_ba_role_ci(app.dataset_ba(scope_key), 'capacity.recruiter'))));
CREATE POLICY dq_owner ON app.dq_results FOR SELECT TO capacity_owner USING (true);

-- Preferences: your own row only.
CREATE POLICY np_own ON app.notification_prefs FOR ALL TO capacity_app
  USING (user_id = app.current_user_id()) WITH CHECK (user_id = app.current_user_id());
CREATE POLICY np_owner ON app.notification_prefs FOR ALL TO capacity_owner USING (true) WITH CHECK (true);

-- Outbox: you see your own messages; tenant admins see delivery status for the
-- tenant (subject/status, for support). Written only by SECURITY DEFINER functions.
CREATE POLICY no_read ON app.notification_outbox FOR SELECT TO capacity_app
  USING (user_id = app.current_user_id() OR app.is_tenant_admin());
CREATE POLICY no_owner ON app.notification_outbox FOR ALL TO capacity_owner USING (true) WITH CHECK (true);

-- is_tenant_admin() is used by the memberships read policy itself; run as the
-- invoker it re-enters that policy for every other person's membership row and
-- fails with "stack depth limit exceeded" once a tenant has several users and the
-- planner picks a sequential scan. As SECURITY DEFINER it reads memberships under
-- the owner policies below (no recursion); it still only looks at the caller's
-- own memberships in the caller's tenant.
CREATE OR REPLACE FUNCTION app.is_tenant_admin() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
  SELECT EXISTS (
    SELECT 1 FROM app.memberships m
    WHERE m.user_id = app.current_user_id()
      AND m.tenant_id = app.current_tenant_id()
      AND m.business_area = '*' AND m.role = 'capacity.admin'
  )
$$;

-- The owner role must see users and memberships of any tenant in worker functions.
CREATE POLICY memberships_owner_read ON app.memberships FOR SELECT TO capacity_owner USING (true);
CREATE POLICY tenants_owner_read ON app.tenants FOR SELECT TO capacity_owner USING (true);

-- -----------------------------------------------------------------------------
-- API key authentication (no request identity exists yet)
-- -----------------------------------------------------------------------------
CREATE FUNCTION app.authenticate_api_key(p_key_id uuid, p_secret_hash text)
RETURNS TABLE (tenant_key text, name text, kinds text[], business_areas text[])
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
#variable_conflict use_column
DECLARE v_tenant uuid;
BEGIN
  UPDATE app.api_keys k SET last_used_at = now()
   WHERE k.id = p_key_id AND k.secret_hash = p_secret_hash AND k.revoked_at IS NULL
     AND (k.expires_at IS NULL OR k.expires_at > now())
  RETURNING k.tenant_id INTO v_tenant;
  IF v_tenant IS NULL THEN
    RETURN;
  END IF;
  RETURN QUERY SELECT t.tenant_key, k.name, k.kinds, k.business_areas
    FROM app.api_keys k JOIN app.tenants t ON t.id = k.tenant_id WHERE k.id = p_key_id;
END $$;

-- -----------------------------------------------------------------------------
-- Feed run bookkeeping (as the feed / key identity or a tenant admin)
-- -----------------------------------------------------------------------------
CREATE FUNCTION app.feed_run_begin(p_feed_id bigint, p_api_key uuid, p_trigger text, p_kind text, p_scope_key text)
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
  INSERT INTO app.feed_runs (tenant_id, feed_id, api_key_id, source, trigger, kind, scope_key, status)
  VALUES (v_tenant, p_feed_id, p_api_key, CASE WHEN p_feed_id IS NULL THEN 'push' ELSE 'pull' END,
          CASE WHEN p_feed_id IS NULL THEN 'push' ELSE p_trigger END, left(coalesce(p_kind, ''), 60),
          left(coalesce(p_scope_key, ''), 600), 'running')
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

CREATE FUNCTION app.feed_run_end(p_run bigint, p_status text, p_rows_in int, p_rows_loaded int,
                                 p_errors jsonb, p_warnings jsonb, p_next_run_at timestamptz)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE v_feed bigint; v_key uuid; v_tenant uuid := app.current_tenant_id();
BEGIN
  SELECT r.feed_id, r.api_key_id INTO v_feed, v_key FROM app.feed_runs r WHERE r.id = p_run AND r.tenant_id = v_tenant;
  IF NOT FOUND OR NOT (app.is_tenant_admin()
                       OR (v_feed IS NOT NULL AND app.is_service_identity('urn:cap-connect:feed', v_feed::text))
                       OR (v_key IS NOT NULL AND app.is_service_identity('urn:cap-connect:api-key', v_key::text))) THEN
    RAISE EXCEPTION 'not allowed' USING ERRCODE = '42501';
  END IF;
  UPDATE app.feed_runs SET status = p_status, rows_in = greatest(coalesce(p_rows_in, 0), 0),
         rows_loaded = greatest(coalesce(p_rows_loaded, 0), 0),
         errors = CASE WHEN jsonb_typeof(p_errors) = 'array' THEN p_errors ELSE '[]'::jsonb END,
         warnings = CASE WHEN jsonb_typeof(p_warnings) = 'array' THEN p_warnings ELSE '[]'::jsonb END,
         finished_at = now()
   WHERE id = p_run;
  IF v_feed IS NOT NULL THEN
    UPDATE app.data_feeds SET last_status = p_status, last_run_at = now(),
           last_error = CASE WHEN p_status IN ('failed', 'blocked') THEN left(coalesce(p_errors->0->>'message', p_errors->>0, 'failed'), 2000) ELSE NULL END,
           next_run_at = CASE WHEN enabled THEN p_next_run_at ELSE NULL END
     WHERE id = v_feed;
  END IF;
END $$;

-- -----------------------------------------------------------------------------
-- Notifications: enqueue for the right people, respecting their preferences
-- and business-area visibility.
--
--   p_ba        business area the event is about ('*' = tenant administrators)
--   p_min_role  minimum role in that business area (e.g. capacity.admin)
--   p_users     explicit recipients (NULL = everyone holding p_min_role in p_ba);
--               explicit recipients must still be able to read p_ba.
--   p_actor     the person who caused the event: excluded from recipients, and
--               only named ({actor} in subject/body) to recipients with planner
--               rights in p_ba; others see "a colleague" (personal details rule).
-- -----------------------------------------------------------------------------
CREATE FUNCTION app.notify(p_event text, p_ba text, p_min_role text, p_users uuid[], p_actor text,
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
     WHERE u.tenant_id = v_tenant AND u.is_active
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

-- -----------------------------------------------------------------------------
-- Worker functions (no request identity; cross-tenant by design, minimal output)
-- -----------------------------------------------------------------------------
-- Claim due feeds: they are leased for p_lease_seconds so two workers never
-- run the same feed; the run's end sets the real next_run_at.
CREATE FUNCTION app.worker_claim_feeds(p_limit int, p_lease_seconds int)
RETURNS TABLE (feed_id bigint, tenant_key text, name text, kind text, scope jsonb)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
#variable_conflict use_column
BEGIN
  RETURN QUERY
  WITH due AS (
    SELECT f.id FROM app.data_feeds f
     WHERE f.enabled AND f.next_run_at IS NOT NULL AND f.next_run_at <= now()
     ORDER BY f.next_run_at LIMIT greatest(least(p_limit, 50), 1)
     FOR UPDATE SKIP LOCKED
  ), claimed AS (
    UPDATE app.data_feeds f SET next_run_at = now() + make_interval(secs => greatest(p_lease_seconds, 60))
      FROM due WHERE f.id = due.id
    RETURNING f.id, f.tenant_id, f.name, f.kind, f.scope
  )
  SELECT c.id, t.tenant_key, c.name, c.kind, c.scope FROM claimed c JOIN app.tenants t ON t.id = c.tenant_id;
END $$;

-- Pending messages, leased for delivery. Returns the recipient's e-mail, their
-- preferences (quiet hours) and their encrypted Teams URL for Teams messages.
CREATE FUNCTION app.worker_claim_outbox(p_limit int, p_lease_seconds int)
RETURNS TABLE (id bigint, channel text, subject text, body text, link text, attempts int,
               email text, prefs jsonb, teams_webhook_enc text, tenant_id uuid, user_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
#variable_conflict use_column
BEGIN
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

CREATE FUNCTION app.worker_finish_outbox(p_id bigint, p_status text, p_error text, p_next_attempt_at timestamptz)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
  IF p_status NOT IN ('pending', 'sent', 'failed', 'skipped') THEN
    RAISE EXCEPTION 'bad status' USING ERRCODE = '22023';
  END IF;
  UPDATE app.notification_outbox
     SET status = p_status, last_error = left(p_error, 1000),
         next_attempt_at = coalesce(p_next_attempt_at, next_attempt_at),
         sent_at = CASE WHEN p_status = 'sent' THEN now() ELSE sent_at END
   WHERE id = p_id AND status = 'sending';
END $$;

-- People with messages waiting for their digest.
CREATE FUNCTION app.worker_digest_users()
RETURNS TABLE (user_id uuid, prefs jsonb, last_digest_at timestamptz)
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
  SELECT np.user_id, np.prefs, np.last_digest_at FROM app.notification_prefs np
   WHERE EXISTS (SELECT 1 FROM app.notification_outbox o WHERE o.user_id = np.user_id AND o.status = 'digest')
$$;

-- Fold one person's waiting messages into one digest message per channel.
-- The worker passes the text it composed from the items returned by the
-- first call (p_compose = false); the second call (p_compose = true) queues it.
CREATE FUNCTION app.worker_take_digest(p_user uuid)
RETURNS TABLE (channel text, event_type text, subject text, link text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
#variable_conflict use_column
BEGIN
  RETURN QUERY
  WITH taken AS (
    UPDATE app.notification_outbox o SET status = 'digested'
     WHERE o.user_id = p_user AND o.status = 'digest'
    RETURNING o.channel, o.event_type, o.subject, o.link, o.created_at
  )
  SELECT t.channel, t.event_type, t.subject, t.link FROM taken t ORDER BY t.created_at;
  UPDATE app.notification_prefs SET last_digest_at = now() WHERE user_id = p_user;
END $$;

CREATE FUNCTION app.worker_queue_digest(p_user uuid, p_channel text, p_subject text, p_body text, p_link text)
RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
  INSERT INTO app.notification_outbox (tenant_id, user_id, event_type, channel, subject, body, link, status)
  SELECT u.tenant_id, u.id, 'digest', p_channel, left(p_subject, 300), left(p_body, 8000), left(coalesce(p_link, ''), 500), 'pending'
    FROM app.users u WHERE u.id = p_user AND p_channel IN ('email', 'teams')
$$;

-- People who asked for alert notifications, whose alerts are due a re-check.
CREATE FUNCTION app.worker_alert_users(p_every_minutes int)
RETURNS TABLE (user_id uuid)
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
  SELECT np.user_id FROM app.notification_prefs np JOIN app.users u ON u.id = np.user_id
   WHERE u.is_active AND u.idp_issuer NOT LIKE 'urn:cap-connect:%'
     AND (coalesce((np.prefs->'events'->'alert'->>'email')::boolean, false)
          OR coalesce((np.prefs->'events'->'alert'->>'teams')::boolean, false))
     AND (np.last_alert_scan_at IS NULL OR np.last_alert_scan_at < now() - make_interval(mins => greatest(p_every_minutes, 5)))
$$;

-- Act as a person for a scheduled job (alerts are computed in THEIR row-level
-- security context, so a message never mentions a plan they cannot read).
-- Uses the memberships synced at their last sign-in; does not change them.
CREATE FUNCTION app.begin_worker_context(p_user uuid)
RETURNS TABLE (tenant_key text, roles text[])
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
#variable_conflict use_column
DECLARE v_tenant uuid;
BEGIN
  SELECT u.tenant_id INTO v_tenant FROM app.users u
   WHERE u.id = p_user AND u.is_active AND u.idp_issuer NOT LIKE 'urn:cap-connect:%';
  IF v_tenant IS NULL THEN
    RAISE EXCEPTION 'unknown or inactive user' USING ERRCODE = '28000';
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
-- Grants
-- -----------------------------------------------------------------------------
-- The hash column is deliberately not readable by the runtime role.
GRANT SELECT (id, tenant_id, name, hint, kinds, business_areas, created_by, created_at, expires_at, last_used_at, revoked_at, revoked_by)
  ON app.api_keys TO capacity_app;
GRANT INSERT (id, name, secret_hash, hint, kinds, business_areas, expires_at) ON app.api_keys TO capacity_app;
GRANT UPDATE (name, revoked_at) ON app.api_keys TO capacity_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON app.data_feeds TO capacity_app;
GRANT SELECT ON app.feed_runs TO capacity_app;
GRANT SELECT, INSERT ON app.dq_results TO capacity_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON app.notification_prefs TO capacity_app;
GRANT SELECT ON app.notification_outbox TO capacity_app;

REVOKE ALL ON FUNCTION app.stamp_feed(), app.api_keys_guard(), app.stamp_owned_row(), app.stamp_dq() FROM PUBLIC;
REVOKE ALL ON FUNCTION
  app.is_service_identity(text, text), app.authenticate_api_key(uuid, text),
  app.feed_run_begin(bigint, uuid, text, text, text), app.feed_run_end(bigint, text, int, int, jsonb, jsonb, timestamptz),
  app.notify(text, text, text, uuid[], text, text, text, text, text),
  app.worker_claim_feeds(int, int), app.worker_claim_outbox(int, int), app.worker_finish_outbox(bigint, text, text, timestamptz),
  app.worker_digest_users(), app.worker_take_digest(uuid), app.worker_queue_digest(uuid, text, text, text, text),
  app.worker_alert_users(int), app.begin_worker_context(uuid)
FROM PUBLIC;
GRANT EXECUTE ON FUNCTION
  app.is_service_identity(text, text), app.authenticate_api_key(uuid, text),
  app.feed_run_begin(bigint, uuid, text, text, text), app.feed_run_end(bigint, text, int, int, jsonb, jsonb, timestamptz),
  app.notify(text, text, text, uuid[], text, text, text, text, text),
  app.worker_claim_feeds(int, int), app.worker_claim_outbox(int, int), app.worker_finish_outbox(bigint, text, text, timestamptz),
  app.worker_digest_users(), app.worker_take_digest(uuid), app.worker_queue_digest(uuid, text, text, text, text),
  app.worker_alert_users(int), app.begin_worker_context(uuid)
TO capacity_app;

COMMIT;
