/**
 * The areas between requirement and supply where supply is short, for the red band of a chart.
 * Each area starts and ends where the two lines cross, so one short period between two covered
 * ones still has a width. `i` is a position on the period axis (2.5 = halfway from the third
 * period to the fourth).
 */
export type BandPoint = { i: number; req: number; sup: number };

export function shortfallBands(req: Array<number | null>, sup: Array<number | null>): BandPoint[][] {
  const at = (i: number): BandPoint => ({ i, req: req[i] ?? 0, sup: sup[i] ?? 0 });
  const gap = (i: number) => (req[i] ?? 0) - (sup[i] ?? 0);
  const short = (i: number) => gap(i) > 0.01;
  /** Where the lines cross between a short period and a covered neighbour that has both values. */
  const crossing = (from: number, to: number): BandPoint[] => {
    if (typeof req[to] !== "number" || typeof sup[to] !== "number") return [];
    const t = gap(from) / (gap(from) - Math.min(gap(to), 0));
    const v = (req[from] ?? 0) + t * (req[to] - (req[from] ?? 0));
    return [{ i: from + t * (to - from), req: v, sup: v }];
  };
  const bands: BandPoint[][] = [];
  for (let i = 0; i < req.length; i += 1) {
    if (!short(i)) continue;
    const pts = i > 0 ? crossing(i, i - 1) : [];
    for (; i < req.length && short(i); i += 1) pts.push(at(i));
    if (i < req.length) pts.push(...crossing(i - 1, i));
    bands.push(pts);
  }
  return bands;
}
