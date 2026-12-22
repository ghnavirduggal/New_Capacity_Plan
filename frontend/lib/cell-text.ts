/**
 * Words rather than a number: left-aligned like the row names (numbers stay centred). A cell
 * reads as a number when it holds no letters: "-5", "−5", "£1,200", "12.5%", "00:45", "—",
 * "-" and "2027-01-04" all stay centred (Blue on RD9-3).
 */
export function isTextCell(value: unknown): boolean {
  if (typeof value !== "string") return false;
  const t = value.trim();
  return t !== "" && /\p{L}/u.test(t) && !/^[A-Z]{3}\s?[-+−]?[\d.,\s]+$/.test(t);
}
