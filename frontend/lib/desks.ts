import { isoDateLabel } from "./dates.ts";

export type DeskResult = {
  people: number;
  sites: Array<{ site: string; most_on_shift: number; from: string; to: string; desks: number }>;
  desks?: number;
  suggested: number | null;
  /** Entries with numbers in them that are not a shift. */
  unread?: number;
  from?: string;
  to?: string;
};

const people = (n: number) => `${n.toLocaleString()} ${n === 1 ? "person" : "people"}`;
const desks = (n: number) => `${n.toLocaleString()} ${n === 1 ? "desk" : "desks"}`;

/** The working behind a suggestion, one sentence per line. */
export function deskWorking(r: DeskResult): string[] {
  const lines = r.sites.map((s) => {
    const sameDay = s.from.slice(0, 10) === s.to.slice(0, 10);
    return `${s.site ? `${s.site}: ` : ""}busiest on ${isoDateLabel(s.from.slice(0, 10))}, ${s.from.slice(11)} to ${sameDay ? "" : `${isoDateLabel(s.to.slice(0, 10))} `}${s.to.slice(11)}, `
      + `with ${people(s.most_on_shift)} on shift. After home working and spare desks: ${desks(s.desks)}.`;
  });
  const all = r.desks ?? 0;
  const raw = r.people / Math.max(all, 1);
  lines.push(`${people(r.people)} in the schedule from ${r.from} to ${r.to} ÷ ${desks(all)} = ${(Math.floor(raw * 100 + 1e-9) / 100).toFixed(2)}, `
    + `${raw > 10 ? "above the most the setting takes" : raw < 1 ? "below the least the setting takes" : "rounded down"}: ${r.suggested} per desk. The schedule should include trainees and team leaders.`);
  if (r.unread) lines.push(`${r.unread.toLocaleString()} ${r.unread === 1 ? "entry" : "entries"} could not be read as a shift and ${r.unread === 1 ? "is" : "are"} not counted.`);
  return lines;
}
