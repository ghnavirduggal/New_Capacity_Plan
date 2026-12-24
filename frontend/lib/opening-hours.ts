/** Opening and closing times per weekday (spec 0010), as backend app/calc/hours.py reads them. */
export const DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
export const DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"] as const;
export type OpeningTable = Record<string, [string, string]>;

const minutes = (t: string) => (/^\d\d:\d\d$/.test(t) ? Number(t.slice(0, 2)) * 60 + Number(t.slice(3)) : null);

/** Hours between the two times (over midnight where the second is not later); null until both are filled in. */
export function hoursOpen([from, to]: [string, string]): number | null {
  const a = minutes(from), b = minutes(to);
  return a === null || b === null ? null : Math.round((((b - a + 1440) % 1440 || 1440) / 60) * 100) / 100;
}

export const weekHours = (t: OpeningTable) => Math.round(Object.values(t).reduce((n, p) => n + (hoursOpen(p) ?? 0), 0) * 100) / 100;

/** The table a team starts from: its number of days from Monday and hours a day, from 08:00 (from 00:00 when that would pass midnight). */
export function startingHours(days: number, hours: number): OpeningTable {
  const start = hours > 16 ? 0 : 480;
  const end = (start + Math.round(hours * 60)) % 1440;
  const text = (m: number) => `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
  return Object.fromEntries(DAY_KEYS.slice(0, Math.min(Math.max(Math.trunc(days), 1), 7)).map((k) => [k, [text(start), text(end)]]));
}

/** Why the table cannot be saved; "" when it is fine. */
export function openingProblem(t: OpeningTable | null): string {
  if (!t) return "";
  if (!Object.keys(t).length) return "Opening hours: tick at least one open day.";
  return Object.values(t).some((p) => hoursOpen(p) === null) ? "Opening hours: enter an opening and a closing time for each open day." : "";
}
