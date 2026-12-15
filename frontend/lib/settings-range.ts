/**
 * Range checks for Settings number fields. The limits come from the API
 * (GET /api/forecast/settings/rules, the same table the save checks), so the form and the
 * API cannot disagree; a field's own min/max is only a fallback while they load.
 */

export type SettingRule = {
  kind: string;
  min?: number;
  max?: number;
  min_exclusive?: boolean;
  max_exclusive?: boolean;
  choices?: Array<number | string>;
  what?: string;
};

export type Bounds = { min?: number; max?: number; minExclusive?: boolean; maxExclusive?: boolean; choices?: number[] };

/** The form's bounds for a field: the API rule (fractions shown as %, x100), else the fallback. */
export function boundsFor(rule: SettingRule | undefined, fallback: { min?: number; max?: number } = {}): Bounds {
  if (!rule) return { min: fallback.min, max: fallback.max };
  if (rule.kind === "choice") {
    const nums = (rule.choices ?? []).map(Number).filter((n) => Number.isFinite(n));
    return { choices: nums.length ? nums : undefined };
  }
  const scale = rule.kind.startsWith("frac") ? 100 : 1;
  const r = (v?: number) => (v === undefined ? undefined : Math.round(v * scale * 1e6) / 1e6);
  return { min: r(rule.min), max: r(rule.max), minExclusive: !!rule.min_exclusive, maxExclusive: !!rule.max_exclusive };
}

/** Why a number field's value cannot be saved (RC6-5), or null when it is fine. */
export function rangeProblem(value: unknown, label: string, min?: number, max?: number, extra: Omit<Bounds, "min" | "max"> = {}): string | null {
  const n = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(n)) return `${label}: enter a number.`;
  if (extra.choices && !extra.choices.includes(n)) return `${label} must be one of ${extra.choices.join(", ")}.`;
  if (min !== undefined && (extra.minExclusive ? n <= min : n < min)) return `${label} must be ${extra.minExclusive ? "more than" : "at least"} ${min}.`;
  if (max !== undefined && (extra.maxExclusive ? n >= max : n > max)) return `${label} must be ${extra.maxExclusive ? "less than" : "at most"} ${max}.`;
  return null;
}
