/**
 * Calendar-date helpers that give the same answer in every browser time zone.
 *
 * A plan date ("2030-01-07") is a calendar day, not an instant. Mixing a LOCAL midnight
 * (`new Date("2030-01-07T00:00:00")`) with UTC formatting (`toISOString()`) shifts the day by
 * one for anyone east of UTC (India, Europe in summer, APAC) and, at some clock times, west
 * of it. These helpers do calendar arithmetic in UTC only, and read "today" from the
 * user's local calendar.
 */

const ISO_RE = /^(\d{4})-(\d{2})-(\d{2})/;

/** "YYYY-MM-DD…" -> a Date at UTC midnight of that day (null when not a date). */
export function parseIsoDate(value?: string | null): Date | null {
  const m = ISO_RE.exec(String(value ?? "").trim());
  if (!m) return null;
  const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
  return Number.isNaN(d.getTime()) ? null : d;
}

/** A UTC-midnight Date -> "YYYY-MM-DD". */
export function formatIsoDate(d: Date): string {
  return d.toISOString().slice(0, 10);
}

/** "YYYY-MM-DD" plus n days (n may be negative); the input is returned when it is not a date. */
export function addDaysIso(value: string, days: number): string {
  const d = parseIsoDate(value);
  if (!d) return value;
  d.setUTCDate(d.getUTCDate() + days);
  return formatIsoDate(d);
}

/** Monday of the week containing an ISO date. */
export function mondayOfIso(value: string): string {
  const d = parseIsoDate(value);
  if (!d) return value;
  d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7));
  return formatIsoDate(d);
}

/**
 * Days from a week's name to its first day (spec 0011). Every week is stored under a Monday; a
 * business area whose week starts on another day holds the seven days sharing the most with that
 * Monday's week: Sunday -1, Saturday -2, Friday -3, Tuesday 1, Wednesday 2, Thursday 3.
 */
export function weekShift(weekStart?: number | null): number {
  const day = Number(weekStart) || 0;
  return day <= 3 ? day : day - 7;
}

/** The name (Monday) of the area's week holding a day. */
export function weekNameOf(day: string, shift = 0): string {
  return mondayOfIso(addDaysIso(day, -shift));
}

/** Every day from the first day of ``startWeek`` to the last day of ``endWeek`` (week names). */
export function planDays(startWeek?: string | null, endWeek?: string | null, shift = 0): string[] {
  const start = parseIsoDate(startWeek ? addDaysIso(mondayOfIso(startWeek), shift) : null);
  const endMon = parseIsoDate(endWeek ? addDaysIso(mondayOfIso(endWeek), shift) : null);
  if (!start || !endMon || endMon < start) return [];
  const out: string[] = [];
  const cursor = new Date(start);
  const last = new Date(endMon);
  last.setUTCDate(last.getUTCDate() + 6);
  while (cursor <= last && out.length < 3700) {
    out.push(formatIsoDate(cursor));
    cursor.setUTCDate(cursor.getUTCDate() + 1);
  }
  return out;
}

/** The user's local calendar day of ``d`` (default now) as "YYYY-MM-DD". */
export function localIsoDate(d: Date = new Date()): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

/** Monday of the user's current local week (or of ``d``'s week) as "YYYY-MM-DD". */
export function localMondayIso(d: Date = new Date(), offsetWeeks = 0): string {
  return addDaysIso(mondayOfIso(localIsoDate(d)), offsetWeeks * 7);
}

/** The Operational Dashboard's default dates: four weeks back to the end of the twelfth week from this Monday. */
export function hubDefaultRange(now: Date = new Date()): { start_date: string; end_date: string } {
  return { start_date: localMondayIso(now, -4), end_date: addDaysIso(localMondayIso(now), 7 * 12 - 1) };
}

const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** The reader's own day of a stored moment ("2026-12-24T23:30:00+00:00"); its first ten letters are the UTC day. */
export function localDayOf(value?: unknown): string {
  const raw = String(value ?? "");
  const d = new Date(raw);
  return raw.length <= 10 || Number.isNaN(d.getTime()) ? raw.slice(0, 10) : localIsoDate(d);
}

/** "Mon Jan 07 2030" (the Date.toDateString format) for an ISO date, the same in every time zone. */
export function isoDateLabel(value: string): string {
  const d = parseIsoDate(value);
  if (!d) return value;
  return `${DAYS[d.getUTCDay()]} ${MONTHS[d.getUTCMonth()]} ${String(d.getUTCDate()).padStart(2, "0")} ${d.getUTCFullYear()}`;
}
