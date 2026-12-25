import { addDaysIso } from "./dates.ts";

/**
 * Which date columns the Home KPI cards read (RC9-1). The current column is the latest week on
 * or before today; the previous one is the week before it, when there is one. A plan that has
 * not started has no week on or before today: the cards show its first week, with no change
 * against another week (the old fallback compared it with a week three years later and showed
 * a false "Risk"), and the label never says "Actual" for a week still ahead. ``shift``: days from
 * a column (a Monday) to the first day of the business area's week (lib/dates weekShift).
 */
export function pickKpiColumns(
  columns: string[],
  today: Date = new Date(),
  allColumns?: string[],
  shift = 0,
): { current: string | null; previous: string | null; label: string } {
  const t = new Date(today);
  t.setHours(0, 0, 0, 0);
  t.setDate(t.getDate() - shift);
  const day = (col: string) => addDaysIso(col, shift);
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
    if (!started) return { current: first, previous: null, label: `Week of ${day(first)} (plan, not started)` };
    const i = all.indexOf(first);
    const previous = i > 0 ? all[i - 1] : null;
    return { current: first, previous, label: previous ? `Week of ${day(first)} (forecast) vs ${day(previous)}` : `Week of ${day(first)} (forecast)` };
  }
  const current = past[past.length - 1].col;
  const previous = past.length > 1 ? past[past.length - 2].col : null;
  return { current, previous, label: previous ? `Week of ${day(current)} vs ${day(previous)}` : `Week of ${day(current)}` };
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

type MetricRow = Record<string, any>;

function toNumber(value: any): number | null {
  if (value === null || value === undefined) return null;
  if (typeof value === "number" && Number.isFinite(value)) return value;
  const text = String(value).replace(/[%+,]/g, "").trim();
  if (!text) return null;
  const parsed = Number(text);
  return Number.isFinite(parsed) ? parsed : null;
}

/**
 * The plan tables hold every row of their list, with nulls where there is no value, so the names
 * below are tried in order and the first row WITH a value is used: "Actual Attrition %, else
 * Planned Attrition %" showed the planned figure because it comes first in the table.
 */
function firstRow(rows: MetricRow[], names: string[], usable: (row: MetricRow) => boolean): MetricRow | undefined {
  for (const name of names) {
    const row = rows.find((r) => String(r?.metric ?? "").toLowerCase() === name.toLowerCase() && usable(r));
    if (row) return row;
  }
  return undefined;
}

/** The value in exactly this column (no column, no value: never another week's, RC9-1). */
export function metricValue(rows: MetricRow[], names: string[], column: string | null) {
  if (!column) return null;
  const row = firstRow(rows, names, (r) => toNumber(r[column]) !== null);
  return row ? row[column] : null;
}

/** Both weeks' values from ONE row, or null when no row has both (RC9-1). */
function metricPair(rows: MetricRow[], names: string[], current: string | null, previous: string | null) {
  if (!current || !previous) return null;
  const row = firstRow(rows, names, (r) => toNumber(r[current]) !== null && toNumber(r[previous]) !== null);
  return row ? { now: toNumber(row[current])!, before: toNumber(row[previous])! } : null;
}

export function metricDelta(rows: MetricRow[], names: string[], current: string | null, previous: string | null): number | null {
  const pair = metricPair(rows, names, current, previous);
  return pair ? pair.now - pair.before : null;
}

/** Trend for the card's sparkline: the most recent of ``columns``, nulls dropped. */
export function metricSeries(rows: MetricRow[], names: string[], columns: string[], maxPoints = 12): number[] {
  const cols = columns.slice(-maxPoints);
  const row = firstRow(rows, names, (r) => cols.some((c) => toNumber(r[c]) !== null));
  return row ? cols.map((c) => toNumber(row[c])).filter((v): v is number => v !== null) : [];
}

/** As metricSeries, each week from the first of ``names`` with a value there: completed weeks on
 * actuals, then the week in progress as planned. */
export function mixedSeries(rows: MetricRow[], names: string[], columns: string[], maxPoints = 12): number[] {
  return columns.slice(-maxPoints).map((c) => toNumber(metricValue(rows, names, c))).filter((v): v is number => v !== null);
}

/** The last two completed weeks (before ``thisWeek``, a Monday), or null with fewer than two. */
export function reasonWeeks(columns: string[], thisWeek: string): { current: string; previous: string } | null {
  const done = columns.filter((c) => c < thisWeek).sort();
  return done.length > 1 ? { current: done[done.length - 1], previous: done[done.length - 2] } : null;
}

/** True when a plan's rows have at least one number to show (a new plan has none yet). */
export function hasPlanData(rows: MetricRow[]): boolean {
  return rows.some((row) =>
    Object.entries(row).some(([key, value]) => /^\d{4}-\d{2}-\d{2}/.test(key) && value !== null && value !== "" && Number(value) !== 0 && Number.isFinite(Number(value)))
  );
}

// What someone uploads or types as workload. The other rows (AHT, efficiency, shrinkage) are
// filled from the settings, so they hold numbers in an empty plan too.
const WORKLOAD_ROWS = ["Forecast", "Actual Volume", "Billable Hours", "Billable FTE Required", "Billable Txns", "Total FTE Demand (#)"];

export function hasWorkload(fw: MetricRow[]): boolean {
  return hasPlanData(fw.filter((row) => WORKLOAD_ROWS.includes(String(row?.metric ?? ""))));
}

export const SHRINKAGE_ROWS = ["Overall Shrinkage %", "Planned Shrinkage %"];
export const ATTRITION_ROWS = ["Actual Attrition %", "Planned Attrition %"];

// Forecast volume first: the gap on the card is supply minus this, and the "Actual Volume" row
// is blank until a week is completed.
const REQUIRED_ROWS_PAST = ["FTE Required @ Actual Volume", "FTE Required @ Forecast Volume", "FTE Required (#)", "Billable FTE Required (#)"];
const REQUIRED_ROWS = ["FTE Required @ Forecast Volume", "FTE Required @ Actual Volume", "FTE Required (#)", "Billable FTE Required (#)"];

/** The planned figures a completed week's staffing gap falls back on: no actual was uploaded. */
export function plannedUsed(tables: { fw: MetricRow[]; shr: MetricRow[] }, column: string): string[] {
  const out: string[] = [];
  const has = (rows: MetricRow[], name: string) => toNumber(metricValue(rows, [name], column)) !== null;
  if (toNumber(metricValue(tables.fw, ["Forecast"], column))) {      // an uploaded 0 is an actual (spec 0006)
    if (!has(tables.fw, "Actual Volume")) out.push("volume");
    else if (!has(tables.fw, "Actual AHT/SUT")) out.push("AHT");
  }
  if (toNumber(metricValue(tables.shr, ["Overall Shrinkage %"], column)) === null) out.push("shrinkage");
  return out;
}

/** What the API calls a completed week whose actual volume is there for some of its days only. */
export const SOME_DAYS = "volume on some days";

type GapDriver = { title: string; fte: number; detail: string };

export const fmtShort = (n: number) => (Math.abs(n) >= 100 ? n.toFixed(0) : n.toFixed(1));

/**
 * What moved the staffing gap since the previous week, biggest first. Each driver's move is
 * converted into its estimated FTE impact on the gap (supply - required); a negative impact widens
 * the shortfall. This makes %, contacts, seconds and headcount changes directly comparable,
 * instead of ranking raw magnitudes in mismatched units (where volume always dominated).
 * A driver with no previous figure is left out. ``today`` is an ISO date.
 *
 * A completed week (before ``thisWeek``, a Monday) is explained by its actual volume, AHT,
 * shrinkage and attrition; a figure without actuals in both weeks is compared as planned and
 * says so. The current week and later weeks use the planned figures.
 *
 * ``plannedByWeek`` is the API's list of planned figures used per week. Volume uploaded for only
 * some days is no weekly total (it read as a large fall), so such a week is compared as planned.
 */
export function gapDrivers(
  tables: { upper: MetricRow[]; fw: MetricRow[]; shr: MetricRow[]; attr: MetricRow[]; nh: MetricRow[] },
  current: string | null,
  previous: string | null,
  today: string,
  thisWeek: string = today,
  plannedByWeek: Record<string, string[]> = {},
): GapDriver[] {
  const { upper, fw, shr, attr, nh } = tables;
  const num = (rows: MetricRow[], names: string[], column: string | null) => toNumber(metricValue(rows, names, column));
  const impacts: GapDriver[] = [];
  const add = (title: string, fte: number, detail: string) => {
    if (Math.abs(fte) > 0.05) impacts.push({ title, fte, detail });
  };
  const pct = (n: number) => `${n.toFixed(1)}%`;
  const past = Boolean(current && current < thisWeek);
  const requiredRows = past ? REQUIRED_ROWS_PAST : REQUIRED_ROWS;
  const required = num(upper, requiredRows, current) || num(upper, requiredRows, previous) || 0;
  /** Both weeks' actuals for a completed week (0 is "not uploaded" for a count), else planned. */
  const pair = (rows: MetricRow[], actual: string[], planned: string[], zeroIsBlank = false) => {
    const real = metricPair(rows, actual, current, previous);
    const usable = real && (!zeroIsBlank || (real.now && real.before)) ? real : null;
    const plan = metricPair(rows, planned, current, previous);
    if (past) return usable ? { ...usable, note: "" } : plan ? { ...plan, note: ", planned used" } : null;
    return plan ? { ...plan, note: "" } : usable ? { ...usable, note: "" } : null;
  };
  const supply = num(upper, ["Projected Supply HC"], current) ?? 0;

  // Volume and AHT/SUT: required FTE scales ~linearly with each.
  const partVolume = [current, previous].some((w) => w && plannedByWeek[w]?.includes(SOME_DAYS));
  const vol = pair(fw, partVolume ? [] : ["Actual Volume"], ["Forecast"], true);
  if (vol?.before) add("Volume", -required * ((vol.now - vol.before) / vol.before), `${fmtShort(vol.before)} → ${fmtShort(vol.now)} contacts${vol.note}`);
  const aht = pair(fw, ["Actual AHT/SUT"], ["Forecast AHT/SUT", "AHT/SUT"], true);
  if (aht?.before) add("AHT/SUT", -required * ((aht.now - aht.before) / aht.before), `${fmtShort(aht.before)} → ${fmtShort(aht.now)} sec${aht.note}`);
  // Shrinkage: required FTE ∝ 1 / (1 - shrink).
  const shrink = pair(shr, ["Overall Shrinkage %"], ["Planned Shrinkage %"]);
  if (shrink) {
    add("Shrinkage", -required * ((1 - shrink.before / 100) / Math.max(0.01, 1 - shrink.now / 100) - 1),
      `${pct(shrink.before)} → ${pct(shrink.now)}${shrink.note}`);
  }
  // Attrition: the share of people leaving in the week (already weekly), taken from supply.
  const attrition = pair(attr, ["Actual Attrition %"], ["Planned Attrition %"]);
  if (attrition) add("Attrition", -((attrition.now - attrition.before) / 100) * supply, `${pct(attrition.before)} → ${pct(attrition.now)}${attrition.note}`);
  // Hiring: actual starts below plan reduce supply vs plan. The actual is 0, not blank, in a
  // week still ahead: a class that is not due yet is not a shortfall.
  if (current && current <= today) {
    const planned = num(nh, ["Planned New Hire HC (#)"], current) ?? 0;
    const actual = num(nh, ["Actual New Hire HC (#)"], current) ?? 0;
    add("Hiring", actual - planned, `${fmtShort(actual)} of ${fmtShort(planned)} starts`);
  }
  return impacts.sort((a, b) => Math.abs(b.fte) - Math.abs(a.fte));
}
