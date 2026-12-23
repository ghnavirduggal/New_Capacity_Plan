/**
 * The upper-grid rows that hold a plan's requirement and its over/under, in the order a plan
 * type has them (RD12-6: the compare cards looked for "FTE Required (#)" only, so Volume Based
 * plans, which say "FTE Required @ Forecast Volume", had no requirement or gap card).
 * Billable plans read "Headcount Required With Shrinkage (#)" (decision: what their over/under
 * is worked out against, as in roll-ups, alerts and drift).
 */
export const REQUIREMENT_ROWS = [
  "FTE Required @ Forecast Volume",
  "FTE Required (#)",
  "Headcount Required With Shrinkage (#)",
  "Billable FTE Required (#)",
] as const;
export const SUPPLY_ROWS = ["Projected Supply HC"] as const;
export const OVER_UNDER_ROWS = ["FTE Over/Under vs MTP", "FTE Over/Under (#)"] as const;

export type CompareCard = { title: string; metric: string };

/** The headline cards for a plan comparison: requirement, supply and over/under, each from the
 * first row of its list that either plan has. */
export function compareCards(has: (metric: string) => boolean): CompareCard[] {
  const pick = (title: string, rows: readonly string[]) => {
    const metric = rows.find(has);
    return metric ? [{ title, metric }] : [];
  };
  return [...pick("FTE Required", REQUIREMENT_ROWS), ...pick("Projected Supply HC", SUPPLY_ROWS),
    ...pick("FTE Over/Under", OVER_UNDER_ROWS)];
}
