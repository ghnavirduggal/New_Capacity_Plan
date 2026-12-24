import { apiPostForm } from "./api";

type Row = Record<string, any>;

/** The server writes a date cell with a midnight time ("2027-01-04T00:00:00"): just the date. */
const dateOnly = (v: any) => (typeof v === "string" ? v.replace(/^(\d{4}-\d{2}-\d{2})[T ]00:00:00$/, "$1") : v);

const hasValue = (row: Row) => Object.values(row).some((v) => String(v).trim() !== "");

/**
 * .xlsx files are read by the server: the browser's reader gave a formula instead of its result,
 * "&amp;" for "&", a day fraction for a time and nothing for inline strings (B17-22).
 */
async function parseXlsx(file: File): Promise<Row[]> {
  const formData = new FormData();
  formData.append("file", file, file.name);
  const { rows } = await apiPostForm<{ rows: Row[] }>("/api/forecast/ingest/original", formData);
  return rows
    .map((row) => Object.fromEntries(Object.entries(row)
      .filter(([k], i) => k && k !== `col${i}`)          // the server's name for a column without a header
      .map(([k, v]) => [dateOnly(k), dateOnly(v) ?? ""])))
    .filter(hasValue);
}

/** The old .xls format, which the server does not read. */
async function parseXls(file: File): Promise<Row[]> {
  const mod: any = await import("tabularjs").catch(() => {
    // The reader does not start inside the built app: its script needs a page-wide "this".
    throw new Error("This .xls file could not be read. Save it as .xlsx or CSV and upload that.");
  });
  const parser = mod.default?.default ?? mod.default ?? mod;
  const data: any[][] = (await parser(file)).worksheets?.[0]?.data ?? [];
  const headers = (data[0] ?? []).map((h) => String(h ?? "").trim());
  const rows: Row[] = data.slice(1)
    .map((row) => Object.fromEntries(headers.flatMap((h, i) => (h ? [[h, row[i] ?? ""]] : []))))
    .filter(hasValue);
  // This reader gives a formula's text, never its result (B17-V1).
  if ([headers, ...rows.map((row) => Object.values(row))].flat().some((v) => typeof v === "string" && v.startsWith("="))) {
    throw new Error("This .xls file has formulas, whose results cannot be read here. Save it as .xlsx or CSV and upload that.");
  }
  return rows;
}

export function parseExcelFile(file: File): Promise<Record<string, any>[]> {
  return /\.xls$/i.test(file.name) ? parseXls(file) : parseXlsx(file);
}
