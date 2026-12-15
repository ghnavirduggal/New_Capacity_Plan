/** Why a number field's value cannot be saved (RC6-5), or null when it is fine. */
export function rangeProblem(value: unknown, label: string, min?: number, max?: number): string | null {
  const n = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(n)) return `${label}: enter a number.`;
  if (min !== undefined && n < min) return `${label} must be at least ${min}.`;
  if (max !== undefined && n > max) return `${label} must be at most ${max}.`;
  return null;
}
