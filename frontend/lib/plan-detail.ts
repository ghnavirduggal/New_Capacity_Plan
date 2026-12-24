/** Rules of the plan page that do not need the page itself, so test-ux.mjs can check them. */

/** A cell as a number; null for "no value" (Number(null) is 0, and the engine sends null). */
export const numOrNull = (v: unknown): number | null =>
  v === null || v === undefined || v === "" ? null : Number.isFinite(Number(v)) ? Number(v) : null;

/** Mean of a summary row's periods that have a value: one comparable number per metric in the
 *  scenario comparison. */
export function rowNumericAvg(row: Record<string, any>): number | null {
  const vals = Object.entries(row || {})
    .filter(([k]) => k !== "metric")
    .map(([, v]) => numOrNull(v))
    .filter((n) => n !== null);
  if (!vals.length) return null;
  return vals.reduce((a, b) => a + b, 0) / vals.length;
}

/** A percent dial as the stored fraction. 0 is a value; only an unreadable one gives the default. */
export const dialFraction = (pct: number, fallbackPct: number) =>
  (Number.isFinite(Number(pct)) ? Number(pct) : fallbackPct) / 100;

/** What is wrong with a view range ("" when it can be applied). Both blank shows every period. */
export function viewRangeProblem(from: string, to: string): string {
  if (!from && !to) return "";
  if (!from || !to) return "Enter both dates, or clear both to show every period.";
  return from > to ? "From must be on or before To." : "";
}

export type LoadedList = { name: string; rows: Array<Record<string, any>>; version?: string; piiHidden?: boolean };

/** Splits the answers of the plan's lists (roster, uploads, notes) into those that loaded and
 *  those that did not. A list that failed to load is not an empty one: showing it as empty with
 *  its old version let the next save replace the whole roster (B11-4). */
export function splitLoadedLists(names: string[], answers: Array<LoadedList | null>) {
  return {
    loaded: Object.fromEntries(answers.filter((a) => a !== null).map((a) => [a.name, a])) as Record<string, LoadedList>,
    failed: names.filter((_n, i) => answers[i] === null)
  };
}
