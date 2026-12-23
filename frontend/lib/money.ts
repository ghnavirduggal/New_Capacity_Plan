/** Money formatting for the cost view (GBP with UK grouping, INR with Indian grouping). */

const LOCALE: Record<string, string> = { GBP: "en-GB", INR: "en-IN", USD: "en-US", EUR: "en-IE" };

export function fmtMoney(value: number | null | undefined, currency: string | null | undefined, digits = 0): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  const code = (currency || "").toUpperCase();
  try {
    return new Intl.NumberFormat(LOCALE[code] ?? undefined, {
      style: "currency", currency: code || "GBP", minimumFractionDigits: digits, maximumFractionDigits: digits
    }).format(value);
  } catch {
    return `${code} ${value.toLocaleString(undefined, { maximumFractionDigits: digits })}`;
  }
}

export function currencySymbol(currency: string | null | undefined): string {
  const code = (currency || "").toUpperCase();
  try {
    const part = new Intl.NumberFormat(LOCALE[code] ?? undefined, { style: "currency", currency: code || "GBP" })
      .formatToParts(0)
      .find((p) => p.type === "currency");
    return part?.value || code;
  } catch {
    return code;
  }
}

export type PlanCost = {
  rows: Array<Record<string, any>>;
  currency: string;
  symbol?: string;
  configured: boolean;
  reporting_currency: string;
  fx_to_reporting: number | null;
  totals: Record<string, number | null>;
};

export type RollupCost = {
  currency: string | null;
  rows: Array<Record<string, any>>;
  plans_without_cost: string[];
  total: number | null;
};

/** An amount of a cost scope; one that inherits its currency ("") shows no symbol, never a guessed £ (B13-2). */
export function scopeMoney(value: number, currency: string, digits = 0): string {
  return currency ? fmtMoney(value, currency, digits) : value.toLocaleString(undefined, { maximumFractionDigits: digits });
}

/** The currency of a cost scope's figures; "" when it is inherited (only organisation-wide defaults to GBP). */
export function scopeCurrency(s: { currency?: string; reporting_currency?: string }, scopeType: string): string {
  return s.currency || s.reporting_currency || (scopeType === "global" ? "GBP" : "");
}

/** One line with every figure a cost version sets. */
export function costSummary(s: Record<string, any>, scopeType: string): string {
  const cur = scopeCurrency(s, scopeType);
  const parts: string[] = [];
  if (s.currency) parts.push(s.currency);
  if (s.annual_cost_per_fte !== undefined) parts.push(`${scopeMoney(s.annual_cost_per_fte, cur)}/FTE/yr`);
  if (s.overtime_hourly_rate !== undefined) parts.push(`OT ${scopeMoney(s.overtime_hourly_rate, cur, 2)}/h`);
  if (s.overtime_premium !== undefined) parts.push(`OT ×${s.overtime_premium}`);
  if (s.max_overtime_pct !== undefined) parts.push(`OT cap ${s.max_overtime_pct}%`);
  if (s.cost_per_hire !== undefined) parts.push(`hire ${scopeMoney(s.cost_per_hire, cur)}`);
  if (s.agency_cost_per_hour !== undefined) parts.push(`agency ${scopeMoney(s.agency_cost_per_hour, cur, 2)}/h`);
  if (s.agency_cost_per_week !== undefined) parts.push(`agency ${scopeMoney(s.agency_cost_per_week, cur)}/wk`);
  if (s.agency_lead_weeks !== undefined) parts.push(`agency lead ${s.agency_lead_weeks} wk`);
  if (s.agency_available !== undefined) parts.push(s.agency_available ? "uses agency staff" : "no agency staff");
  if (s.reporting_currency) parts.push(`reporting ${s.reporting_currency}`);
  if (s.fx_rates && Object.keys(s.fx_rates).length) parts.push(Object.entries(s.fx_rates).map(([c, r]) => `1 ${c} = ${r}`).join(", "));
  return parts.join(" · ") || "(empty)";
}
