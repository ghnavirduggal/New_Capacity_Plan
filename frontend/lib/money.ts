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
