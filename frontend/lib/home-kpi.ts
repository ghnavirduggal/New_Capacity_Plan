/**
 * Which date columns the Home KPI cards read (RC9-1). The current column is the latest week on
 * or before today; the previous one is the week before it, when there is one. A plan that has
 * not started has no week on or before today: the cards show its first week, with no change
 * against another week (the old fallback compared it with a week three years later and showed
 * a false "Risk"), and the label never says "Actual" for a week still ahead.
 */
export function pickKpiColumns(
  columns: string[],
  today: Date = new Date(),
  allColumns?: string[],
): { current: string | null; previous: string | null; label: string } {
  const t = new Date(today);
  t.setHours(0, 0, 0, 0);
  const dated = columns
    .map((col) => ({ col, d: new Date(`${col.slice(0, 10)}T00:00:00`) }))
    .filter((x) => /^\d{4}-\d{2}-\d{2}/.test(x.col) && !Number.isNaN(x.d.getTime()))
    .sort((a, b) => a.d.getTime() - b.d.getTime());
  if (!dated.length) return { current: null, previous: null, label: "Plan detail" };
  const past = dated.filter((x) => x.d.getTime() <= t.getTime());
  if (!past.length) {
    const first = dated[0].col;
    // "Not started" only when the PLAN starts after today, not when the chosen date range
    // does (RC11-10: a running plan with a future range was called "not started"). A
    // future range on a running plan is a forecast week, compared with the column before
    // it in the whole plan.
    const all = (allColumns ?? columns).filter((c) => /^\d{4}-\d{2}-\d{2}/.test(c)).sort();
    const started = all.length > 0 && new Date(`${all[0].slice(0, 10)}T00:00:00`).getTime() <= t.getTime();
    if (!started) return { current: first, previous: null, label: `Week of ${first} (plan, not started)` };
    const i = all.indexOf(first);
    const previous = i > 0 ? all[i - 1] : null;
    return { current: first, previous, label: previous ? `Week of ${first} (forecast) vs ${previous}` : `Week of ${first} (forecast)` };
  }
  const current = past[past.length - 1].col;
  const previous = past.length > 1 ? past[past.length - 2].col : null;
  return { current, previous, label: previous ? `Week of ${current} vs ${previous}` : `Week of ${current}` };
}


/**
 * A Home KPI chip: does the plan meet its target this week (RC11-2 decision)? The week-on-week
 * change is shown in the small label next to it, never graded here ("Met" was shown in green
 * for a plan 26 FTE short whose gap did not move).
 *
 * - Staffing Gap: short (below 0) is Risk, otherwise Met.
 * - Hiring Need: any need is Risk, none is Met.
 * - Service Level: below its target (the SL gap row) is Risk, otherwise Met.
 * - Shrinkage, Attrition: above the planned figure is Risk, at or below Met.
 * - Hiring, Handling Capacity, Productive FTE Required have no target here: Watch.
 * - No value (or no target to compare with): Watch.
 */
export function kpiStatus(name: string, value: number | null, target: number | null = null): "Met" | "Risk" | "Watch" {
  if (value === null || !Number.isFinite(value)) return "Watch";
  switch (name) {
    case "Staffing Gap":
      return value < 0 ? "Risk" : "Met";
    case "Hiring Need":
      return value > 0 ? "Risk" : "Met";
    case "Service Level":
      // ``target`` is the gap to the SL target in points (Projected SL Gap vs Target).
      return target === null ? "Watch" : target < 0 ? "Risk" : "Met";
    case "Shrinkage":
    case "Attrition":
      return target === null ? "Watch" : value > target ? "Risk" : "Met";
    default:
      return "Watch";
  }
}
