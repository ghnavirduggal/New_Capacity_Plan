/** Parse an uploaded CSV or Excel file into row objects (header row = keys). */
import { csvRows } from "./bulk-edit";
import { parseExcelFile } from "./excel";

export async function parseFile(file: File): Promise<Record<string, any>[]> {
  const ext = file.name.split(".").pop()?.toLowerCase();
  if (ext === "xlsx") return parseExcelFile(file);
  if (ext !== "csv") throw new Error("Upload a CSV or an Excel .xlsx file. In Excel choose Save As to change an older format.");
  let text: string;
  try {
    // file.text() would turn every é or £ of another encoding into "\ufffd" without a word (B17-26).
    text = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
  } catch {
    throw new Error("This CSV is not saved as UTF-8. In Excel choose Save As, CSV UTF-8 (Comma delimited).");
  }
  return csvRows(text);
}
