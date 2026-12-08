/** Drift chart helpers (review RC-7). */

/** The server's default "a driver moved this" threshold (FTE); the payload sends its own. */
export const DRIVER_THRESHOLD_DEFAULT = 0.05;

/** Y-axis ticks: bottom, half-way, zero, half-way, top, without duplicates (each is a React key). */
export function driftTicks(lo: number, hi: number): number[] {
  const out: number[] = [];
  for (const t of [lo, lo / 2, 0, hi / 2, hi]) {
    const v = Math.abs(t) < 1e-9 ? 0 : t;
    if (!out.includes(v)) out.push(v);
  }
  return out;
}

type Moves = { d_req: number; d_sup: number; d_over: number };

/** True when no period moved by half a hundredth of an FTE (the chart would be empty). */
export function isFlat(rows: Moves[]): boolean {
  return rows.every((r) => [r.d_req, r.d_sup, r.d_over].every((v) => !Number.isFinite(v) || Math.abs(v) < 0.005));
}
