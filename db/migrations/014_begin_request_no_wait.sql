-- =============================================================================
-- 014: round-3 UX review (RC-2): a slow request no longer blocks the same person's
--      other requests.
--
-- Every request starts with app.begin_request, inside the request's transaction.
-- 013 already writes memberships only when the role set changes; the remaining row
-- lock was the app.users refresh (last_seen_at, at most once a minute): when the
-- request that took it was slow (PDF pack, drift on a big plan), every other request
-- of that person waited for it to commit. The refresh now locks the row with
-- FOR UPDATE SKIP LOCKED, so a request that finds the row busy skips the bookkeeping
-- (the busy transaction is refreshing it anyway) and goes on at once.
--
-- Residual by design: a genuine role change arriving while a long request of the same
-- person runs still waits on that person's membership rows (rare).
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

CREATE OR REPLACE FUNCTION app.begin_request(
  p_issuer text, p_subject text, p_tenant_key text,
  p_name text, p_email text, p_roles text[]
) RETURNS TABLE (user_id uuid, tenant_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
#variable_conflict use_column
DECLARE
  v_tenant uuid; v_user uuid; v_active boolean;
  v_bas text[]; v_roles text[];
BEGIN
  IF coalesce(p_issuer, '') = '' OR coalesce(p_subject, '') = '' OR coalesce(p_tenant_key, '') = '' THEN
    RAISE EXCEPTION 'missing identity' USING ERRCODE = '28000';
  END IF;
  -- Context must be set before touching RLS-protected rows (the owner is subject to FORCE RLS).
  SELECT t.id INTO v_tenant FROM app.tenants t WHERE t.tenant_key = p_tenant_key;
  IF v_tenant IS NULL THEN
    RAISE EXCEPTION 'unknown tenant' USING ERRCODE = '28000';
  END IF;
  PERFORM set_config('app.tenant_id', v_tenant::text, true);

  SELECT u.id, u.is_active INTO v_user, v_active FROM app.users u
   WHERE u.idp_issuer = p_issuer AND u.idp_subject = p_subject;
  IF v_user IS NULL THEN
    -- A user's first page load sends several requests at once; only one may
    -- create the row, the others must pick it up instead of failing.
    INSERT INTO app.users (tenant_id, idp_issuer, idp_subject, display_name, idp_name, email)
    VALUES (v_tenant, p_issuer, p_subject, left(coalesce(p_name, ''), 200), left(coalesce(p_name, ''), 200),
            left(coalesce(p_email, ''), 320))
    ON CONFLICT (idp_issuer, idp_subject) DO NOTHING
    RETURNING id INTO v_user;
    IF v_user IS NULL THEN
      SELECT u.id, u.is_active INTO v_user, v_active FROM app.users u
       WHERE u.idp_issuer = p_issuer AND u.idp_subject = p_subject;
    ELSE
      v_active := true;
    END IF;
  END IF;
  IF NOT v_active THEN
    RAISE EXCEPTION 'inactive user' USING ERRCODE = '28000';
  END IF;
  IF (SELECT u.tenant_id FROM app.users u WHERE u.id = v_user) <> v_tenant THEN
    RAISE EXCEPTION 'user belongs to another tenant' USING ERRCODE = '28000';
  END IF;
  PERFORM set_config('app.user_id', v_user::text, true);

  -- Refresh what the identity provider says about the person only when it changed
  -- (and last_seen_at at most once a minute), so read-only requests write nothing.
  -- RC-2: never wait for the row. If another of the person's requests holds it (a long
  -- PDF or drift that refreshed last_seen_at itself), SKIP LOCKED skips the bookkeeping
  -- instead of queueing this request behind the slow one; the next request catches up.
  UPDATE app.users u SET last_seen_at = now(),
         email = CASE WHEN coalesce(p_email, '') <> '' THEN left(p_email, 320) ELSE u.email END,
         display_name = CASE WHEN u.display_name = '' THEN left(coalesce(p_name, ''), 200) ELSE u.display_name END,
         idp_name = CASE WHEN coalesce(p_name, '') <> '' THEN left(p_name, 200) ELSE u.idp_name END
   WHERE u.id = (SELECT x.id FROM app.users x
                  WHERE x.id = v_user
                    AND (x.last_seen_at IS NULL OR x.last_seen_at < now() - interval '1 minute'
                         OR (coalesce(p_email, '') <> '' AND x.email IS DISTINCT FROM left(p_email, 320))
                         OR (coalesce(p_name, '') <> '' AND x.idp_name IS DISTINCT FROM left(p_name, 200))
                         OR (x.display_name = '' AND coalesce(p_name, '') <> ''))
                  FOR UPDATE SKIP LOCKED);

  -- Memberships wanted by the token: one per business area (trimmed), highest role.
  SELECT coalesce(array_agg(d.ba ORDER BY d.ba), ARRAY[]::text[]), coalesce(array_agg(d.role ORDER BY d.ba), ARRAY[]::text[])
    INTO v_bas, v_roles
    FROM (
      SELECT DISTINCT ON (x.ba) x.ba, x.role
        FROM (
          SELECT btrim(CASE WHEN position('@' in r) > 0 THEN substr(r, position('@' in r) + 1) ELSE '*' END) AS ba,
                 split_part(r, '@', 1) AS role
            FROM unnest(coalesce(p_roles, ARRAY[]::text[])) AS r
        ) x
       WHERE app.role_rank(x.role) > 0 AND length(x.ba) BETWEEN 1 AND 200
       ORDER BY x.ba, app.role_rank(x.role) DESC
    ) d;

  -- Sync as a difference: only real changes are written (and audited).
  DELETE FROM app.memberships m
   WHERE m.user_id = v_user AND NOT (m.business_area = ANY (v_bas));
  UPDATE app.memberships m SET role = w.role
    FROM unnest(v_bas, v_roles) AS w(ba, role)
   WHERE m.user_id = v_user AND m.business_area = w.ba AND m.role IS DISTINCT FROM w.role;
  INSERT INTO app.memberships (tenant_id, user_id, business_area, role)
  SELECT v_tenant, v_user, w.ba, w.role
    FROM unnest(v_bas, v_roles) AS w(ba, role)
   WHERE NOT EXISTS (SELECT 1 FROM app.memberships m WHERE m.user_id = v_user AND m.business_area = w.ba)
  ON CONFLICT (user_id, business_area) DO NOTHING;   -- a concurrent first request inserted it

  RETURN QUERY SELECT v_user, v_tenant;
END $$;

REVOKE ALL ON FUNCTION app.begin_request(text, text, text, text, text, text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.begin_request(text, text, text, text, text, text[]) TO capacity_app;

COMMIT;
