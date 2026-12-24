/**
 * Can a clicked chart label be used as a dashboard filter? "(none)", "(no site)" and "(not set)"
 * stand for a missing name, and a plan with several LOBs is one slice ("Voice, Chat") that no
 * single LOB choice matches (B15-11). "" clears a filter.
 */
export function isFilterValue(key: string, value: string): boolean {
  return !["(none)", "(no site)", "(not set)"].includes(value) && !(key === "ch" && value.includes(","));
}
