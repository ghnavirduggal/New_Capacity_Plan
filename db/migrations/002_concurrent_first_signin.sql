-- =============================================================================
-- 002: make first sign-in safe under concurrent requests.
--
-- A new user's first page load fires several API calls in parallel; each one
-- called begin_request(), found no user row and tried to INSERT it, so all but
-- one failed with a unique violation (HTTP 409). The insert now uses
-- ON CONFLICT DO NOTHING and re-reads the row. All checks are unchanged:
-- unknown tenant, inactive user and cross-tenant identities are still refused.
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
  v_tenant uuid; v_user uuid; v_active boolean; r text; v_role text; v_ba text;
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
    INSERT INTO app.users (tenant_id, idp_issuer, idp_subject, display_name, email)
    VALUES (v_tenant, p_issuer, p_subject, left(coalesce(p_name, ''), 200), left(coalesce(p_email, ''), 320))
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

  UPDATE app.users u SET last_seen_at = now(),
         email = CASE WHEN coalesce(p_email, '') <> '' THEN left(p_email, 320) ELSE u.email END,
         display_name = CASE WHEN u.display_name = '' THEN left(coalesce(p_name, ''), 200) ELSE u.display_name END
   WHERE u.id = v_user;

  -- Sync memberships from the token (replace the set).
  DELETE FROM app.memberships m WHERE m.user_id = v_user;
  FOREACH r IN ARRAY coalesce(p_roles, ARRAY[]::text[]) LOOP
    v_role := split_part(r, '@', 1);
    v_ba   := CASE WHEN position('@' in r) > 0 THEN substr(r, position('@' in r) + 1) ELSE '*' END;
    IF app.role_rank(v_role) > 0 AND length(v_ba) BETWEEN 1 AND 200 THEN
      INSERT INTO app.memberships (tenant_id, user_id, business_area, role)
      VALUES (v_tenant, v_user, v_ba, v_role)
      ON CONFLICT (user_id, business_area) DO UPDATE
        SET role = CASE WHEN app.role_rank(EXCLUDED.role) > app.role_rank(app.memberships.role)
                        THEN EXCLUDED.role ELSE app.memberships.role END;
    END IF;
  END LOOP;

  RETURN QUERY SELECT v_user, v_tenant;
END $$;

REVOKE ALL ON FUNCTION app.begin_request(text, text, text, text, text, text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.begin_request(text, text, text, text, text, text[]) TO capacity_app;

COMMIT;
