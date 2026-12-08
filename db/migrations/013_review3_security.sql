-- =============================================================================
-- 013: round-3 security review fixes (RA-3, RA-14).
--
-- RA-3  One rule for "member of business area X": letter case and surrounding
--       spaces are ignored everywhere. app.has_ba_role (used by every plan,
--       plan table, activity and plan-delete check) was an exact match while
--       datasets, costs, data quality and notifications already used the
--       case-insensitive app.has_ba_role_ci, so a "capacity.admin@retail" user
--       was asked to approve a "Retail" plan they could not open. has_ba_role now
--       has the same body as has_ba_role_ci (policies pick it up unchanged), and
--       business areas are trimmed when memberships are synced from the token.
--
-- RA-14 begin_request rewrote the caller's memberships (DELETE + INSERT) on every
--       request, so the append-only audit log got two rows per role per request
--       and real grants/revocations drowned in noise. Memberships are now synced
--       as a difference: only rows that are added, removed or change role are
--       written, and the audit trigger also records UPDATE (a role change).
--       last_seen_at is refreshed at most once a minute.
--
-- RA-9  People can still choose their display name, but the name the identity
--       provider sends is kept in app.users.idp_name (refreshed at sign-in, not
--       editable by the app role), so screens can mark a chosen name that differs
--       from it ("renamed", with the IdP name as a tooltip). History entries store
--       user ids and are rendered with the current name.
--
-- Run as capacity_owner (scripts/init_db.py applies pending migrations).
-- =============================================================================
BEGIN;

-- RA-3 ------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION app.has_ba_role(p_ba text, p_min_role text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
  SELECT EXISTS (
    SELECT 1 FROM app.memberships m
    WHERE m.user_id   = app.current_user_id()
      AND m.tenant_id = app.current_tenant_id()
      AND (m.business_area = '*' OR lower(btrim(m.business_area)) = lower(btrim(p_ba)))
      AND app.role_rank(m.role) >= app.role_rank(p_min_role)
  )
$$;

-- New and edited plans are stored with a trimmed business area (the API already
-- trims; this makes it a rule for every writer). NOT VALID: existing rows (some may
-- be locked history plans) are left as they are; matching ignores spaces anyway.
ALTER TABLE app.plans DROP CONSTRAINT IF EXISTS plans_business_area_trimmed;
ALTER TABLE app.plans ADD CONSTRAINT plans_business_area_trimmed CHECK (business_area = btrim(business_area)) NOT VALID;

-- RA-9 ------------------------------------------------------------------------
ALTER TABLE app.users ADD COLUMN IF NOT EXISTS idp_name text NOT NULL DEFAULT '';

CREATE OR REPLACE FUNCTION app.users_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  IF current_user = 'capacity_app' AND (
       NEW.id <> OLD.id OR NEW.tenant_id <> OLD.tenant_id OR NEW.idp_issuer <> OLD.idp_issuer
    OR NEW.idp_subject <> OLD.idp_subject OR NEW.email <> OLD.email OR NEW.idp_name IS DISTINCT FROM OLD.idp_name
    OR NEW.is_active <> OLD.is_active OR NEW.created_at <> OLD.created_at) THEN
    RAISE EXCEPTION 'only display_name, photo_url and profile can be changed' USING ERRCODE = '42501';
  END IF;
  RETURN NEW;
END $$;

-- RA-14 -----------------------------------------------------------------------
DROP TRIGGER IF EXISTS memberships_audit ON app.memberships;
CREATE TRIGGER memberships_audit AFTER INSERT OR UPDATE OR DELETE ON app.memberships
  FOR EACH ROW EXECUTE FUNCTION app.audit();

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
  UPDATE app.users u SET last_seen_at = now(),
         email = CASE WHEN coalesce(p_email, '') <> '' THEN left(p_email, 320) ELSE u.email END,
         display_name = CASE WHEN u.display_name = '' THEN left(coalesce(p_name, ''), 200) ELSE u.display_name END,
         idp_name = CASE WHEN coalesce(p_name, '') <> '' THEN left(p_name, 200) ELSE u.idp_name END
   WHERE u.id = v_user
     AND (u.last_seen_at IS NULL OR u.last_seen_at < now() - interval '1 minute'
          OR (coalesce(p_email, '') <> '' AND u.email IS DISTINCT FROM left(p_email, 320))
          OR (coalesce(p_name, '') <> '' AND u.idp_name IS DISTINCT FROM left(p_name, 200))
          OR (u.display_name = '' AND coalesce(p_name, '') <> ''));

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
