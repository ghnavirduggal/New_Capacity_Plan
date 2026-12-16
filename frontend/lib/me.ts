"use client";

/**
 * The signed-in person's roles, for showing or hiding controls. The API and the
 * database enforce the same rules; this only avoids offering actions that would
 * be refused.
 */
import { useEffect, useState } from "react";
import { apiGet } from "./api";

export type Membership = { business_area: string; role: string };
export type Me = { roles: Membership[]; is_admin: boolean };

const RANK: Record<string, number> = {
  "capacity.viewer": 1,
  "capacity.recruiter": 2,
  "capacity.planner": 3,
  "capacity.admin": 4
};

let cached: Promise<Me> | null = null;
let userCall: Promise<Record<string, any>> | null = null;

/** The signed-in person as /api/user returns it, fetched once per page load and shared by
 * every component (the plan page used to ask three times as it opened). */
export function currentUser(): Promise<Record<string, any>> {
  if (!userCall) {
    userCall = apiGet<Record<string, any>>("/api/user").catch((err) => {
      userCall = null;
      throw err;
    });
  }
  return userCall;
}

/** After the person changes their own profile (name, photo). */
export function forgetCurrentUser(): void {
  userCall = null;
  cached = null;
}

function loadMe(): Promise<Me> {
  if (!cached) {
    cached = currentUser()
      .then((d) => ({ roles: Array.isArray(d?.roles) ? d.roles : [], is_admin: Boolean(d?.is_admin) }))
      .catch((err) => {
        cached = null;
        throw err;
      });
  }
  return cached;
}

/** Highest role rank the person holds for a business area ("*" memberships count everywhere). */
export function rankIn(me: Me | null, ba: string): number {
  if (!me) return 0;
  const b = String(ba || "").trim().toLowerCase();
  return Math.max(
    0,
    ...me.roles
      .filter((m) => m.business_area === "*" || m.business_area.trim().toLowerCase() === b)
      .map((m) => RANK[m.role] ?? 0)
  );
}

export const TENANT_ADMIN_NOTE =
  "Organisation-wide data (shift schedule, headcount, new-hire register, global or location settings and holidays, " +
  "organisation-wide uploads) can only be changed by a tenant administrator. You can view it.";

/** null while loading. */
export function useMe(): {
  me: Me | null;
  isTenantAdmin: boolean;
  canPlanIn: (ba: string) => boolean;
  canAdminIn: (ba: string) => boolean;
} {
  const [me, setMe] = useState<Me | null>(null);
  useEffect(() => {
    let active = true;
    loadMe()
      .then((m) => active && setMe(m))
      .catch(() => active && setMe({ roles: [], is_admin: false }));
    return () => {
      active = false;
    };
  }, []);
  return {
    me,
    isTenantAdmin: Boolean(me?.is_admin),
    canPlanIn: (ba: string) => rankIn(me, ba) >= RANK["capacity.planner"],
    canAdminIn: (ba: string) => rankIn(me, ba) >= RANK["capacity.admin"]
  };
}
