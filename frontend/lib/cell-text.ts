/** Words rather than a number: left-aligned like the row names (numbers stay centred). */
export function isTextCell(value: unknown): boolean {
  if (typeof value !== "string") return false;
  const t = value.trim();
  return t !== "" && !/^[-+]?[\d.,\s]+%?$/.test(t);
}
