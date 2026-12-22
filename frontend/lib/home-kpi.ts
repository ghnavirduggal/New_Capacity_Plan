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

