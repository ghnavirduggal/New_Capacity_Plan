/** How each What-If dial is named and written wherever a saved scenario is shown. */
const POINTS = " % pts";
const DIALS: Record<string, { label: string; unit?: string; fraction?: boolean }> = {
  vol_delta: { label: "Demand / volume", unit: "%" },
  aht_delta: { label: "AHT/SUT", unit: "%" },
  shrink_delta: { label: "Shrinkage", unit: POINTS },
  attr_delta: { label: "Attrition per week", unit: POINTS },
  fte_delta: { label: "Demand", unit: " FTE" },
  deflection_delta: { label: "Deflection", unit: POINTS },
  cross_skill_efficiency_pct: { label: "Cross-skill efficiency", fraction: true },
  max_lend_pct: { label: "Max lend", fraction: true },
  rebalance_enabled: { label: "Borrow and lend" },
  backlog_carryover: { label: "Backlog carry-over" },
  lock_critical_teams: { label: "Locked teams" }
};

/** "Demand / volume: +10%", one text per dial that is set; dials at zero, off or empty are left out. */
export function dialTexts(overrides?: Record<string, unknown> | null): string[] {
  return Object.entries(overrides ?? {}).flatMap(([key, v]) => {
    if (v === 0 || v === "" || v === false || v === null || v === undefined || (Array.isArray(v) && !v.length)) return [];
    const dial = DIALS[key] ?? { label: key.replace(/_/g, " ") };
    const value = Array.isArray(v) ? v.join(", ")
      : v === true ? "on"
        : typeof v !== "number" ? String(v)
          : dial.fraction ? `${Math.round(v * 1000) / 10}%`
            : `${v > 0 ? "+" : ""}${v}${dial.unit ?? ""}`;
    return [`${dial.label}: ${value}`];
  });
}
