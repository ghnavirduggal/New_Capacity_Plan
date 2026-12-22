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
  const escape = csvField;
  return [columns.map(escape).join(","), ...rows.map((row) => columns.map((c) => escape(row?.[c])).join(","))].join("\n");
}

export function downloadCsv(filename: string, rows: Array<Record<string, any>>, columnsOverride?: string[]) {
  const csv = toCsv(rows, columnsOverride);
  if (!csv) return;
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

/** Minimal RFC-4180 parser (comma or tab delimited, quoted fields). */
export function parseCsv(text: string): Record<string, any>[] {
  const firstLine = text.split(/\r?\n/).find((line) => line.trim() !== "") || "";
  const delimiter = (firstLine.match(/\t/g) || []).length > (firstLine.match(/,/g) || []).length ? "\t" : ",";
  const rows: string[][] = [];
  let cur = "";
  let row: string[] = [];
  let quoted = false;
  const src = text.replace(/^\ufeff/, "");
  for (let i = 0; i < src.length; i += 1) {
    const ch = src[i];
    if (ch === '"') {
      if (quoted && src[i + 1] === '"') { cur += '"'; i += 1; } else { quoted = !quoted; }
    } else if (ch === delimiter && !quoted) {
      row.push(cur); cur = "";
    } else if ((ch === "\n" || ch === "\r") && !quoted) {
      if (ch === "\r" && src[i + 1] === "\n") i += 1;
      row.push(cur); cur = "";
      if (row.some((c) => c.trim() !== "")) rows.push(row);
      row = [];
    } else {
      cur += ch;
    }
  }
  row.push(cur);
  if (row.some((c) => c.trim() !== "")) rows.push(row);
  if (!rows.length) return [];
  const header = rows[0].map((h) => h.trim());
  return rows.slice(1).map((r) => Object.fromEntries(header.map((h, idx) => [h, (r[idx] ?? "").trim()])));
}
