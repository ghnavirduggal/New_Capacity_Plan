/**
 * CSV helpers.
 *
 * Exports are hardened against spreadsheet formula injection (CWE-1236): a cell
 * that Excel/Sheets would evaluate as a formula (starting with = + - @ tab or
 * CR) is prefixed with a single quote, unless it is a plain number.
 */
export function neutralizeCsv(value: string): string {
  const isNum = (t: string) => /^-?\d+(\.\d+)?(e-?\d+)?$/i.test(t.trim());
  // A reader whose list separator is ";" (continental Excel), tab or "|" and that ignores quotes
  // starts a new cell there: "Retail;=1+1" would become a live formula (RA9-6). Each piece after
  // a separator that starts a formula gets its own quote; a plain number ("5;-6") is left alone.
  const out = value.replace(/([;\t|])(\s*)([=+\-@])([^;\t|]*)/g,
    (m, sep, ws, trig, rest) => (isNum(trig + rest) ? m : `${sep}${ws}'${trig}${rest}`));
  if (/^(?:[\t\r\n]|\s*[=+\-@])/.test(out) && !isNum(out) && !out.startsWith("'")) return `'${out}`;
  return out;
}

/**
 * One CSV field, the ONE rule for every browser export (RA9-6): formulas neutralised, and
 * quoted when it holds a quote, a line break or any common list separator (, ; tab |), so a
 * reader with a different separator keeps it in one cell.
 */
export function csvField(val: unknown): string {
  if (val === null || val === undefined) return "";
  const str = neutralizeCsv(String(val)).replace(/"/g, '""');
  return /[",;\t|\n\r]/.test(str) ? `"${str}"` : str;
}

export function toCsv(rows: Array<Record<string, any>>, columnsOverride?: string[]): string {
  if (!rows.length && !columnsOverride?.length) return "";
  const columns =
    columnsOverride?.length
      ? columnsOverride
      : Array.from(rows.reduce<Set<string>>((set, row) => { Object.keys(row || {}).forEach((k) => set.add(k)); return set; }, new Set()));
  return [columns.map(csvField).join(","), ...rows.map((row) => columns.map((c) => csvField(row?.[c])).join(","))].join("\n");
}

export function downloadCsv(filename: string, rows: Array<Record<string, any>>, columnsOverride?: string[]) {
  const csv = toCsv(rows, columnsOverride);
  if (!csv) return;
  // The mark at the start tells Excel the file is UTF-8 ("José", "£"), as our readers expect it may.
  const blob = new Blob(["\uFEFF", csv], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}
