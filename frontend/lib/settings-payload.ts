/**
 * What a Settings save sends (review RC6-1). A save at a team or location stored every
 * field of the form, so the team kept today's copy of every Global value and later
 * organisation-wide changes never reached it. The API merges a save over the version in
 * force (RC5-10), so the form sends only what was changed, each with the settings that
 * must stay consistent with it, and null for a field reset to its inherited value.
 */

/** Settings that only make sense together: changing one sends the whole group. */
export const SETTING_GROUPS: string[][] = [
  ["nesting_weeks", "nesting_productivity_pct", "nesting_aht_uplift_pct"],
  ["sda_weeks", "sda_productivity_pct", "sda_aht_uplift_pct"],
  ["queue_model_voice", "patience_sec_voice", "max_abandon_rate_voice"],
  ["queue_model_chat", "patience_sec_chat", "max_abandon_rate_chat"],
  ["bo_capacity_model", "bo_tat_days", "bo_hours_per_day", "bo_workdays_per_week", "bo_opening_backlog"],
  ["ob_capacity_model", "ob_connect_rate", "ob_attempt_sec", "ob_abandon_rate", "ob_hours_per_day"]
];

const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

export function settingsSaveBody(
  current: Record<string, unknown>,
  loaded: Record<string, unknown> | null,
  reset: Iterable<string> = []
): Record<string, unknown> {
  const body: Record<string, unknown> = {};
  const changed = Object.keys(current).filter((k) => !loaded || !same(current[k], loaded[k]));
  for (const k of changed) body[k] = current[k];
  for (const group of SETTING_GROUPS) {
    if (group.some((k) => k in body)) for (const k of group) if (k in current) body[k] = current[k];
  }
  for (const k of reset) body[k] = null;
  return body;
}

/** Whether a save sends a value of ``key`` that differs from the one loaded. */
export function settingChanged(key: string, body: Record<string, unknown>, loaded: Record<string, unknown> | null): boolean {
  return key in body && body[key] !== null && (!loaded || !same(body[key], loaded[key]));
}

/** The fields still reset to their inherited value after an edit: typing in a field cancels its
 *  reset, which otherwise threw the typed value away at Save (B13-28). */
export function stillReset(
  reset: string[],
  current: Record<string, unknown>,
  before: Record<string, unknown> | null
): string[] {
  const next = reset.filter((k) => !before || same(current[k], before[k]));
  return next.length === reset.length ? reset : next;
}

/** The scope sent to the API: only the fields of the chosen scope type. What was picked under
 *  another one stays in the form but is not part of this scope (B13-V2). */
export function settingsScope(
  mode: "global" | "location" | "hier",
  scope: { location: string; businessArea: string; subBusinessArea: string; channel: string; site: string }
) {
  const only = (when: string, value: string) => (mode === when && value.trim()) || null;
  return {
    scope_type: mode,
    location: only("location", scope.location),
    business_area: only("hier", scope.businessArea),
    sub_business_area: only("hier", scope.subBusinessArea),
    channel: only("hier", scope.channel),
    site: only("hier", scope.site)
  };
}

/** Fractions from the API (e.g. 0.28) shown as percentages without
 *  floating-point noise such as 28.000000000000004. */
export const pct2 = (v: number) => Math.round(Number(v) * 100) / 100;

/** A percentage stored as a fraction (0.55) or as a percentage (55), as a percentage. */
export function toPctInput(value: any, fallback: number): number {
  const num = Number(value);
  if (!Number.isFinite(num)) return fallback;
  return pct2(num <= 1 ? num * 100 : num);
}
