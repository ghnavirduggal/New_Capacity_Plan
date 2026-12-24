/**
 * Staffing calculator input limits (RC10-3).
 */
// The calculator's limits in the units shown on screen, mirroring backend app/schemas.py
// (RC10-3: a 422 used to reach users as "settings.sl_target: Input should be less than 1").
export type Limit = { label: string; min: number; max: number; minOpen?: boolean; maxOpen?: boolean; unit: string; scale?: number };
export const STAFFING_LIMITS: Record<string, Limit> = {
  aht_seconds: { label: "Default AHT", min: 0, max: 86400, minOpen: true, unit: "s" },
  sl_target: { label: "Service level target", min: 0, max: 100, minOpen: true, maxOpen: true, unit: "%", scale: 100 },
  sl_seconds: { label: "Answered within", min: 0, max: 3600, unit: "s" },
  max_occupancy: { label: "Max occupancy", min: 0, max: 100, minOpen: true, unit: "%", scale: 100 },
  shrinkage: { label: "Shrinkage", min: 0, max: 100, maxOpen: true, unit: "%", scale: 100 },
  hours_per_fte_week: { label: "Hours per FTE", min: 0, max: 168, minOpen: true, unit: "h/week" },
  open_days_per_week: { label: "Open days per week", min: 1, max: 7, unit: "days" },
  available_fte: { label: "Current headcount", min: 0, max: 1000000, unit: "FTE" },
  calls: { label: "Calls", min: 0, max: 1000000, unit: "" },
};

/** A stored fraction as the percentage to show: as typed (27.35), without floating-point noise (57.00000001). */
export const shownPct = (v: number) => Math.round(v * 1e6) / 1e4;

/** Why a value is out of range, in the units on screen; "" when it is fine. */
export function limitMessage(key: string, stored: number | null): string {
  const l = STAFFING_LIMITS[key];
  if (!l || stored === null) return "";
  const v = stored * (l.scale ?? 1);
  if (!Number.isFinite(v)) return `${l.label}: enter a number`;
  const lowOk = l.minOpen ? v > l.min : v >= l.min;
  const highOk = l.maxOpen ? v < l.max : v <= l.max;
  if (lowOk && highOk) return "";
  const u = l.unit === "%" ? "%" : l.unit ? ` ${l.unit}` : "";
  return `${l.label}: must be ${l.minOpen ? "above" : "at least"} ${l.min}${u} and ${l.maxOpen ? "below" : "at most"} ${l.max.toLocaleString()}${u}`;
}

