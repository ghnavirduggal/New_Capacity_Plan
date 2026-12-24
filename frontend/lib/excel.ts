import { apiPostForm } from "./api";

type Row = Record<string, any>;

/** The server writes a date cell with a midnight time ("2027-01-04T00:00:00"): just the date. */
const dateOnly = (v: any) => (typeof v === "string" ? v.replace(/^(\d{4}-\d{2}-\d{2})[T ]00:00:00$/, "$1") : v);

const hasValue = (row: Row) => Object.values(row).some((v) => String(v).trim() !== "");

/**
 * .xlsx files are read by the server: the browser's reader gave a formula instead of its result,
 * "&amp;" for "&", a day fraction for a time and nothing for inline strings (B17-22).
 */
export async function parseExcelFile(file: File): Promise<Row[]> {
  const formData = new FormData();
  formData.append("file", file, file.name);
  const { rows } = await apiPostForm<{ rows: Row[] }>("/api/forecast/ingest/original", formData);
  return rows
    .map((row) => Object.fromEntries(Object.entries(row)
      .filter(([k], i) => k && k !== `col${i}`)          // the server's name for a column without a header
      .map(([k, v]) => [dateOnly(k), dateOnly(v) ?? ""])))
    .filter(hasValue);
}
