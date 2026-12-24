/**
 * Bulk editing of the plan's lower-grid input rows: fill a row over a date range, paste a
 * block copied from Excel, and round-trip the input rows through a CSV file. Every tool
 * only produces new grid rows; the page turns them into ordinary unsaved edits (the same
 * Save, checks and grain rules as typing a cell).
 */

import { addDaysIso, weekNameOf } from "./dates.ts";

export type Row = Record<string, unknown>;
/** May this cell be typed? (input row, period column, not locked) */
export type CellCheck = (metric: string, period: string) => boolean;

const PERIOD_RE = /^\d{4}-\d{2}-\d{2}$/;

/** Period columns of the grid, oldest first. */
export function periodsOf(rows: Row[]): string[] {
  const set = new Set<string>();
  rows.forEach((r) => Object.keys(r || {}).forEach((k) => { if (PERIOD_RE.test(k)) set.add(k); }));
  return [...set].sort();
}

export type FillRule =
  | { kind: "value"; value: number }
  | { kind: "step"; value: number; from: string; then: number }
  | { kind: "growth"; value: number; pct: number }
  | { kind: "copy"; source: string; shift: number; scale: number };

const round = (n: number) => Math.round(n * 10000) / 10000;

/**
 * Values for ``periods`` (the chosen range, oldest first) under ``rule``.
 * - value: the same value in every period;
 * - step: ``value`` before ``from``, ``then`` from it on;
 * - growth: ``value`` in the first period, then +``pct`` % per period (compounded);
 * - copy: the ``source`` row's value ``shift`` periods earlier (e.g. 52 weeks or 12 months:
 *   the same period last year; 0 = the same period), times ``scale``. Periods whose source
 *   is blank or outside the plan are left out.
 */
export function fillValues(periods: string[], rule: FillRule, rows: Row[] = [], allPeriods: string[] = periods): Record<string, number> {
  const out: Record<string, number> = {};
  if (rule.kind === "copy") {
    const src = rows.find((r) => String(r?.metric ?? "") === rule.source) ?? {};
    periods.forEach((p) => {
      const at = allPeriods.indexOf(p) - rule.shift;
      if (at < 0 || at >= allPeriods.length) return;
      const v = Number(src[allPeriods[at]]);
      if (src[allPeriods[at]] !== null && src[allPeriods[at]] !== "" && Number.isFinite(v)) out[p] = round(v * rule.scale);
    });
    return out;
  }
  periods.forEach((p, i) => {
    if (rule.kind === "value") out[p] = round(rule.value);
    else if (rule.kind === "step") out[p] = round(p >= rule.from ? rule.then : rule.value);
    else out[p] = round(rule.value * Math.pow(1 + rule.pct / 100, i));
  });
  return out;
}

export type ApplyResult = {
  rows: Row[]; changed: number; skipped: number;
  /** Values refused because they could be read two ways ("12,5"): an example for the message. */
  notUnderstood?: { count: number; example: string };
  /** Values with a "%" pasted into a row not measured in percent (RB10-7): refused. */
  percentRefused?: { count: number; example: string };
};

function noteRefused(acc: { count: number; example: string } | undefined, raw: string) {
  const next = acc ?? { count: 0, example: raw.trim() };
  next.count += 1;
  return next;
}

/**
 * Plan input rows measured in whole percent whatever their name (RB10-7 / RC10-2): "12%" typed
 * or pasted there is 12. A "%" in any other row is refused. Mirrors the backend's
 * engine.PERCENT_METRICS; both are checked against backend/tests/fixtures/percent_rows.json.
 */
export const PERCENT_ROWS: ReadonlySet<string> = new Set(["Efficiency", "Planned Attrition %", "Planned Shrinkage %", "Shrinkage"]);

export function isPercentRow(metric: string): boolean {
  const m = String(metric).trim();
  return PERCENT_ROWS.has(m) || m.endsWith("%") || m.includes("(%)") || m.includes("%)");
}

/** A "%" typed or pasted where it means nothing (hours, calls): refused, not silently dropped. */
export function misplacedPercent(metric: string, raw: string): boolean {
  return String(raw).trim().endsWith("%") && !isPercentRow(metric);
}

/** New rows with ``values`` written into ``metric`` where the cell may be typed. */
export function applyValues(rows: Row[], metric: string, values: Record<string, number | string>, canEdit: CellCheck): ApplyResult {
  let changed = 0;
  let skipped = 0;
  const next = rows.map((r) => {
    if (String(r?.metric ?? "") !== metric) return r;
    const out = { ...r };
    Object.entries(values).forEach(([p, v]) => {
      if (!canEdit(metric, p)) { skipped += 1; return; }
      if (String(out[p] ?? "") !== String(v)) changed += 1;
      out[p] = v;
    });
    return out;
  });
  return { rows: next, changed, skipped };
}

/** Cells copied from Excel / Sheets: tab-separated columns, one line per row. */
export function parsePaste(text: string): string[][] {
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  while (lines.length && lines[lines.length - 1] === "") lines.pop();
  return lines.map((l) => l.split("\t").map((c) => c.trim()));
}

/** A value without its spaces, apostrophes and trailing "%". */
const compact = (raw: string) => String(raw).replace(/[\s\u00a0\u202f']/g, "").replace(/%$/, "");

/**
 * A typed or pasted number, as text, or null when it is not one.
 *
 * Decimal point (UK/India). Thousands separators are accepted only where they cannot be read
 * another way: "1,250", "1,25,000" (Indian), "1 250". A comma that could be a decimal comma
 * ("12,5", "1.250,5") is refused rather than guessed: it used to become 125 or 1.2505
 * (RB8-8 / RC8-4). Hex and exponent forms ("0x10", "1e3") are refused too.
 */
export function cleanNumber(raw: string): string | null {
  const t = compact(raw);
  if (t === "") return "";
  if (!/^[+-]?[\d.,]+$/.test(t)) return null;
  const sign = /^[+-]/.test(t) ? t[0] : "";
  const body = sign ? t.slice(1) : t;
  const [whole, ...rest] = body.split(".");
  if (rest.length > 1 || rest.some((part) => part.includes(",") || part === "")) return null;
  // A thousands group never starts with 0: "0,125" is a decimal comma, not 125.
  if (whole.includes(",") && !/^[1-9]\d{0,2}(,\d{3})+$/.test(whole) && !/^[1-9]\d?(,\d{2})+,\d{3}$/.test(whole)) return null;
  const n = Number(`${sign}${whole.replace(/,/g, "") || "0"}${rest.length ? `.${rest[0]}` : ""}`);
  return Number.isFinite(n) ? String(n) : null;
}

/** A number typed in the Fill dialog, by the same rule; NaN when blank or not a number. */
export function typedNumber(raw: string): number {
  const c = cleanNumber(raw);
  return c ? Number(c) : NaN;
}

/**
 * Which decimal separator a pasted block or uploaded file uses, from evidence in the block itself
 * (RB9-7): a semicolon CSV, d.m.yyyy column headers, or a value that can only be a decimal comma
 * ("12,5", "1.250,5") mean "comma"; a value that can only be a decimal point ("12.5", "0.125",
 * "1,250.5") means "point". Both kinds of evidence: "mixed". None: null (UK/India default).
 */
export type NumberLocale = "point" | "comma";
export function detectNumberLocale(cells: string[], hints: { delimiter?: string; headers?: string[] } = {}): NumberLocale | "mixed" | null {
  let comma = hints.delimiter === ";" || (hints.headers ?? []).some((h) => /^\d{1,2}\.\d{1,2}\.(\d{2}|\d{4})$/.test(String(h).trim()));
  let point = false;
  for (const raw of cells) {
    const t = compact(raw);
    if (/^[+-]?\d+,(\d{1,2}|\d{4,})$/.test(t) || /^[+-]?0,\d+$/.test(t) || /^[+-]?\d{1,3}(\.\d{3})+,\d+$/.test(t)) comma = true;
    if (/^[+-]?\d+\.(\d{1,2}|\d{4,})$/.test(t) || /^[+-]?0\.\d+$/.test(t) || /^[+-]?\d{1,3}(,\d{3})+\.\d+$/.test(t)) point = true;
  }
  return comma && point ? "mixed" : comma ? "comma" : point ? "point" : null;
}

/** "1.250" with nothing to say which locale: 1.25 (UK) or 1250 (continental). */
const DOT_THOUSANDS = /^[+-]?[1-9]\d{0,2}\.\d{3}$/;

function commaNumber(t: string): string | null {
  if (!/^[+-]?(\d{1,3}(\.\d{3})+|\d+)(,\d+)?$/.test(t)) return null;
  const n = Number(t.replace(/\./g, "").replace(",", "."));
  return Number.isFinite(n) ? String(n) : null;
}

/**
 * A pasted or uploaded value read in the block's locale (detectNumberLocale). ``ambiguous``
 * marks a value refused because it could be read two ways and the block does not settle it.
 */
export function cleanNumberIn(raw: string, locale: NumberLocale | "mixed" | null): { value: string | null; ambiguous: boolean } {
  const t = compact(raw);
  if (t === "") return { value: "", ambiguous: false };
  if (locale === "comma") {
    const v = commaNumber(t);
    return { value: v, ambiguous: v === null && /^[+-]?[\d.,]+$/.test(t) };
  }
  if (locale === "point") {
    const v = cleanNumber(raw);
    return { value: v, ambiguous: v === null && looksLikeDecimalComma(raw) };
  }
  if (locale === "mixed") {
    const a = cleanNumber(raw);
    const b = commaNumber(t);
    if (a !== null && b !== null && a !== b) return { value: null, ambiguous: true };
    const v = a ?? b;
    return { value: v, ambiguous: v === null && /^[+-]?[\d.,]+$/.test(t) };
  }
  if (DOT_THOUSANDS.test(t)) return { value: null, ambiguous: true };
  // A value that can only be a decimal comma ("12,5", "0,125", "1.250,5") is its own evidence,
  // as for a one-cell block (RC9-8: the same rule as the backend's parse_user_number).
  if (detectNumberLocale([raw]) === "comma") return { value: commaNumber(t), ambiguous: false };
  const v = cleanNumber(raw);
  return { value: v, ambiguous: v === null && looksLikeDecimalComma(raw) };
}

/** Why a value was not used, for the message. */
export function looksLikeDecimalComma(raw: string): boolean {
  // Any number-like value with a comma that cleanNumber refused: "12,5", "0,125", "1.250,5",
  // "1,250,5", "1,5.5". Named in the message instead of a generic "not a number".
  // One class under one star, with a length cap: linear on any pasted text (RA10-2's twin).
  const t = String(raw).trim();
  return t.length <= 40 && t.includes(",") && /^[+-]?[\d.,]+\s?%?$/.test(t) && /\d/.test(t) && cleanNumber(t) === null;
}

/**
 * The decimal-point form of a refused value, for the message: "1.250,5" -> "1250.5",
 * "12,5%" -> "12.5". Empty when there is no single obvious reading ("1,250,5").
 */
export function decimalPointHint(raw: string): string {
  const t = String(raw).trim().replace(/%$/, "").trim();
  if (DOT_THOUSANDS.test(t.replace(/\s/g, ""))) return "";     // 1.25 or 1250: no single reading
  const hint = t.replace(/\./g, "").replace(",", ".");
  return /^[+-]?\d+(\.\d+)?$/.test(hint) ? hint : "";
}

/**
 * Pastes ``block`` with its top-left cell at (``metric``, ``period``): the block's rows go
 * down the grid's rows from that metric, its columns right along the periods. Calculated
 * rows, locked cells, cells past the grid's edge and values that are not numbers are left
 * out and counted as skipped.
 */
export function applyPaste(rows: Row[], metric: string, period: string, block: string[][], canEdit: CellCheck): ApplyResult {
  const periods = periodsOf(rows);
  const r0 = rows.findIndex((r) => String(r?.metric ?? "") === metric);
  const c0 = periods.indexOf(period);
  if (r0 < 0 || c0 < 0) {
    // Blank cells are not "skipped" (they are left alone), as on the main path below.
    return { rows, changed: 0, skipped: block.reduce((n, l) => n + l.filter((c) => String(c).trim() !== "").length, 0) };
  }
  const next = rows.map((r) => ({ ...r }));
  let changed = 0;
  let skipped = 0;
  let notUnderstood: ApplyResult["notUnderstood"];
  let percentRefused: ApplyResult["percentRefused"];
  const locale = detectNumberLocale(block.flat());
  block.forEach((line, i) => {
    const row = next[r0 + i];
    line.forEach((raw, j) => {
      const p = periods[c0 + j];
      const m = row ? String(row.metric ?? "") : "";
      // A blank cell in the copied block leaves the grid cell as it is, as CSV upload does
      // (RB8-10: it cleared typed overrides at Week and made Month/Day saves fail).
      if (String(raw).trim() === "") return;
      // Only cells that would be written report a misplaced % (review on #114); others are skipped.
      if (row && p && canEdit(m, p) && misplacedPercent(m, raw)) { percentRefused = noteRefused(percentRefused, raw); return; }
      const { value: v, ambiguous } = cleanNumberIn(raw, locale);
      if (ambiguous) { notUnderstood = noteRefused(notUnderstood, raw); return; }
      if (!row || !p || v === null || v === "" || !canEdit(m, p)) { skipped += 1; return; }
      if (String(row[p] ?? "") !== v) changed += 1;
      row[p] = v;
    });
  });
  return { rows: next, changed, skipped, notUnderstood, percentRefused };
}

/** The input rows for a CSV download (Metric, then one column per period, a week under its first day), for downloadCsv. */
export function inputsForCsv(rows: Row[], inputMetrics: Set<string>, shift = 0): { rows: Row[]; columns: string[] } {
  const periods = periodsOf(rows);
  return {
    columns: ["Metric", ...periods.map((p) => addDaysIso(p, shift))],
    rows: rows.filter((r) => inputMetrics.has(String(r?.metric ?? "")))
      .map((r) => ({ Metric: r.metric, ...Object.fromEntries(periods.map((p) => [addDaysIso(p, shift), r[p] ?? ""])) }))
  };
}

/** The separator a CSV file uses: comma, semicolon (continental Excel) or tab, from its header line. */
export function sniffDelimiter(text: string): string {
  const first = (text.replace(/^\uFEFF/, "").split(/\r?\n/).find((l) => l.trim() !== "") ?? "").replace(/"[^"]*"/g, "");
  const counts: Array<[string, number]> = [[",", 0], [";", 0], ["\t", 0]];
  for (const c of counts) c[1] = first.split(c[0]).length - 1;
  counts.sort((a, b) => b[1] - a[1]);
  return counts[0][1] > 0 ? counts[0][0] : ",";
}

/** A CSV file as rows of cells (quoted cells, doubled quotes and separators inside quotes kept). */
export function parseCsv(text: string, delimiter: string = sniffDelimiter(text)): string[][] {
  const out: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let quoted = false;
  const s = text.replace(/^﻿/, "").replace(/\r\n?/g, "\n");
  for (let i = 0; i < s.length; i += 1) {
    const ch = s[i];
    if (quoted) {
      if (ch === '"' && s[i + 1] === '"') { cell += '"'; i += 1; }
      else if (ch === '"') quoted = false;
      else cell += ch;
    } else if (ch === '"') quoted = true;
    else if (ch === delimiter) { row.push(cell); cell = ""; }
    else if (ch === "\n") { row.push(cell); out.push(row); row = []; cell = ""; }
    else cell += ch;
  }
  if (cell !== "" || row.length) { row.push(cell); out.push(row); }
  return out.filter((r) => r.some((c) => c.trim() !== ""));
}

/** A CSV file as row objects: the header line gives the keys; names and values are trimmed. */
export function csvRows(text: string): Record<string, string>[] {
  const [header = [], ...rows] = parseCsv(text);
  const keys = header.map((h) => h.trim());
  return rows.map((r) => Object.fromEntries(keys.map((k, i) => [k, (r[i] ?? "").trim()])));
}

export type CsvResult = ApplyResult & {
  unknownMetrics: string[]; unknownPeriods: string[]; notDates: string[];
  /** Columns left out because an earlier column already stands for the same grid period. */
  samePeriod?: string[];
  /** The headers read as day/month and as month/day both fit the grid: nothing was loaded (RB9-6). */
  ambiguousDates?: boolean;
};

const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
const iso = (y: number, m: number, d: number) => {
  const dt = new Date(Date.UTC(y, m - 1, d));
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d
    ? dt.toISOString().slice(0, 10) : null;
};

const NUMERIC_DATE = /^(\d{1,2})[/.-](\d{1,2})[/.-](\d{2}|\d{4})$/;

/**
 * A column header as an ISO date, the way the server reads upload dates (app/calc/util.to_date):
 * ISO, then day/month/year (UK first), then month/day/year, "4-Jan-2027", and Excel date serials.
 * Excel rewrites the downloaded "2027-01-04" headers as "04/01/2027" when it saves a CSV (RC8-5).
 */
export function headerDate(h: string): string | null {
  return headerDates(h)[0] ?? null;
}

/** Every reading of a header as a date, day-first first ("04/01/2027": 4 Jan, then 1 Apr). */
export function headerDates(h: string): string[] {
  const t = String(h).trim();
  let m = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(t) || /^(\d{4})\/(\d{1,2})\/(\d{1,2})$/.exec(t);
  if (m) return [iso(+m[1], +m[2], +m[3])].filter(Boolean) as string[];
  m = NUMERIC_DATE.exec(t);
  if (m) {
    const y = m[3].length === 2 ? 2000 + Number(m[3]) : Number(m[3]);
    return [...new Set([iso(y, +m[2], +m[1]), iso(y, +m[1], +m[2])].filter(Boolean) as string[])];
  }
  return [legacyHeaderDate(t)].filter(Boolean) as string[];
}

function legacyHeaderDate(t: string): string | null {
  let m: RegExpExecArray | null;
  m = /^(\d{1,2})[-\s]([A-Za-z]{3})[A-Za-z]*[-\s](\d{4}|\d{2})$/.exec(t);
  if (m && MONTHS.includes(m[2].toLowerCase())) return iso(m[3].length === 2 ? 2000 + Number(m[3]) : +m[3], MONTHS.indexOf(m[2].toLowerCase()) + 1, +m[1]);
  if (/^\d{5}$/.test(t)) {
    const serial = Number(t);
    if (serial > 20000 && serial < 80000) return new Date(Date.UTC(1899, 11, 30) + serial * 86400000).toISOString().slice(0, 10);
  }
  return null;
}

type DateOrder = "dm" | "md";

/** A header's readings, the file's date order first. */
function readingsIn(header: string, order: DateOrder | null): string[] {
  const r = headerDates(header);                              // two readings: a numeric date
  return order === "md" && r.length === 2 ? [r[1], r[0]] : r;
}

/** The grid period a header stands for: the same day, or the week or month it falls in. ``shift``: lib/dates weekShift. */
function periodFor(header: string, periods: Set<string>, order: DateOrder | null = null, shift = 0): string | null {
  if (periods.has(header)) return header;
  const readings = readingsIn(header, order);
  // With the file's date order known, only its reading counts (RB9-6: "01/11/2027" from US Excel
  // is 11 Jan, though 1 Nov is a grid Monday too). Otherwise a reading that is exactly a grid
  // period wins (our own download, re-saved in any locale), else the day-first reading.
  const named = (r?: string) => (r ? [r, addDaysIso(r, -shift)].find((p) => periods.has(p)) : undefined);
  const exact = order ? named(readings[0]) : readings.map(named).find(Boolean);
  if (exact) return exact;
  const d = readings[0];
  if (!d) return null;
  const week = weekNameOf(d, shift);
  if (periods.has(week)) return week;
  const first = `${d.slice(0, 7)}-01`;
  return periods.has(first) ? first : null;
}

/**
 * The date order of a file's numeric headers, decided once for the whole file (RB9-6): a part
 * over 12 settles it; dotted dates (04.01.2027) are day-first; otherwise the order under which
 * the columns land on grid periods in ascending order, as the grid's own download writes them.
 * "ambiguous" when both orders fit and give different periods: the file is refused with a hint
 * rather than read one way and silently swapped.
 */
export function detectDateOrder(headers: string[], periods: Set<string>, shift = 0): DateOrder | "ambiguous" | null {
  const nums = headers.map((h) => NUMERIC_DATE.exec(String(h).trim())).filter((m): m is RegExpExecArray => !!m);
  if (!nums.length) return null;
  const dm = nums.some((m) => +m[1] > 12) || nums.some((m) => m[0].includes("."));
  const md = nums.some((m) => +m[2] > 12);
  if (dm !== md) return dm ? "dm" : "md";
  if (dm && md) return null;                                  // contradictory: each header on its own
  if (nums.every((m) => m[1] === m[2])) return "dm";          // 01/01, 02/02: the same either way
  // Judge the order on the numeric date headers that land on the grid: a non-date column or a
  // date outside the grid must not make both orders "unfit" (review on #107).
  const dated = headers.filter((h) => NUMERIC_DATE.test(String(h).trim()));
  const fit = (o: DateOrder) => {
    const keys = dated.map((h) => periodFor(h, periods, o, shift)).filter((k): k is string => k !== null);
    if (!keys.length) return -1;
    if (!keys.every((k, i) => i === 0 || k >= keys[i - 1])) return -1;
    // A header an order cannot place on the grid counts against it (review on #107).
    return new Set(keys).size - (dated.length - keys.length);
  };
  const a = fit("dm");
  const b = fit("md");
  if (a > b) return "dm";
  if (b > a) return "md";
  return a < 0 ? "dm" : "ambiguous";
}

/**
 * Applies an uploaded CSV (as made by inputsForCsv): rows matched by metric name, columns by
 * period. Blank cells leave the grid as it is; rows or periods the grid does not have are
 * reported, not guessed.
 */
export function applyCsv(rows: Row[], text: string, canEdit: CellCheck, shift = 0): CsvResult {
  const table = parseCsv(text);
  const empty = { rows, changed: 0, skipped: 0, unknownMetrics: [], unknownPeriods: [], notDates: [] };
  if (table.length < 2) return empty;
  const header = table[0].map((h) => h.trim());
  const periods = new Set(periodsOf(rows));
  const cols = header.slice(1);
  const order = detectDateOrder(cols.filter(Boolean), periods, shift);
  if (order === "ambiguous") return { ...empty, ambiguousDates: true };
  const mapped = cols.map((h) => (h ? periodFor(h, periods, order, shift) : null));
  const locale = detectNumberLocale(table.slice(1).flatMap((line) => line.slice(1)),
    { delimiter: sniffDelimiter(text), headers: cols });
  // Two columns that fall in the same grid period (e.g. daily headers in a week grid) would
  // overwrite each other: the first is used, the others are reported (review on #95).
  const seen = new Set<string>();
  const samePeriod: string[] = [];
  // An all-blank column does not claim its period (a blank Monday column must not drop the
  // Tuesday column of the same week).
  const hasData = (j: number) => table.slice(1).some((line) => (line[j + 1] ?? "").trim() !== "");
  const keys = mapped.map((k, j) => {
    if (!k) return null;
    if (!hasData(j)) return k;
    if (seen.has(k)) { samePeriod.push(cols[j]); return null; }
    seen.add(k);
    return k;
  });
  const notDates = cols.filter((h, j) => h && !mapped[j] && !headerDate(h));
  const unknownPeriods = cols.filter((h, j) => h && !mapped[j] && headerDate(h));
  const byMetric = new Map(rows.map((r, i) => [String(r?.metric ?? "").trim().toLowerCase(), i]));
  const next = rows.map((r) => ({ ...r }));
  const unknownMetrics: string[] = [];
  let changed = 0;
  let skipped = 0;
  let notUnderstood: ApplyResult["notUnderstood"];
  let percentRefused: ApplyResult["percentRefused"];
  table.slice(1).forEach((line) => {
    const name = (line[0] ?? "").trim();
    const idx = byMetric.get(name.toLowerCase());
    if (idx === undefined) { if (name) unknownMetrics.push(name); return; }
    const row = next[idx];
    const metric = String(row.metric ?? "");
    keys.forEach((p, j) => {
      const raw = (line[j + 1] ?? "").trim();
      if (raw === "" || !p) return;
      if (canEdit(metric, p) && misplacedPercent(metric, raw)) { percentRefused = noteRefused(percentRefused, raw); return; }
      const { value: v, ambiguous } = cleanNumberIn(raw, locale);
      if (ambiguous) { notUnderstood = noteRefused(notUnderstood, raw); return; }
      if (v === null || v === "" || !canEdit(metric, p)) { skipped += 1; return; }
      if (String(row[p] ?? "") !== v) changed += 1;
      row[p] = v;
    });
  });
  return { rows: next, changed, skipped, unknownMetrics, unknownPeriods, notDates, samePeriod, notUnderstood, percentRefused };
}
