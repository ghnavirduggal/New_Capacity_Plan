/**
 * Where the Interval view opens (RC10-8): on the first slot with demand, the same slot in both
 * grids. It opened on the empty 00:00-07:00 slots, with the two grids scrolled differently.
 */
const SLOT = /^\d{2}:\d{2}$/;

/** The interval columns of a grid ("08:00", ...), in time order. */
export function slotKeys(rows: Array<Record<string, unknown>>): string[] {
  const keys = new Set<string>();
  rows.forEach((r) => Object.keys(r || {}).forEach((k) => { if (SLOT.test(k)) keys.add(k); }));
  return [...keys].sort();
}

/** The first slot where any row has a non-zero number, or null. */
export function firstBusySlot(rows: Array<Record<string, unknown>>): string | null {
  for (const k of slotKeys(rows)) {
    if (rows.some((r) => { const v = Number(r?.[k]); return Number.isFinite(v) && v !== 0; })) return k;
  }
  return null;
}
