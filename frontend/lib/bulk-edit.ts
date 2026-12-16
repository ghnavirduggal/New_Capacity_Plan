/**
 * Bulk editing of the plan's lower-grid input rows: fill a row over a date range, paste a
 * block copied from Excel, and round-trip the input rows through a CSV file. Every tool
 * only produces new grid rows; the page turns them into ordinary unsaved edits (the same
 * Save, checks and grain rules as typing a cell).
 */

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

export type ApplyResult = { rows: Row[]; changed: number; skipped: number };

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

/** A pasted number as the grid stores it: "1,250" -> "1250", "12%" -> "12", blank stays blank. */
export function cleanNumber(raw: string): string | null {
  const t = raw.replace(/[,\s]/g, "").replace(/%$/, "");
  if (t === "") return "";
  return Number.isFinite(Number(t)) ? String(Number(t)) : null;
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
  if (r0 < 0 || c0 < 0) return { rows, changed: 0, skipped: block.reduce((n, l) => n + l.length, 0) };
  const next = rows.map((r) => ({ ...r }));
  let changed = 0;
  let skipped = 0;
  block.forEach((line, i) => {
    const row = next[r0 + i];
    line.forEach((raw, j) => {
      const p = periods[c0 + j];
      const m = row ? String(row.metric ?? "") : "";
      const v = cleanNumber(raw);
      if (!row || !p || v === null || !canEdit(m, p)) { skipped += 1; return; }
      if (String(row[p] ?? "") !== v) changed += 1;
      row[p] = v;
    });
  });
  return { rows: next, changed, skipped };
}

/** The input rows for a CSV download (Metric, then one column per period), for downloadCsv. */
export function inputsForCsv(rows: Row[], inputMetrics: Set<string>): { rows: Row[]; columns: string[] } {
  const periods = periodsOf(rows);
  return {
    columns: ["Metric", ...periods],
    rows: rows.filter((r) => inputMetrics.has(String(r?.metric ?? "")))
      .map((r) => ({ Metric: r.metric, ...Object.fromEntries(periods.map((p) => [p, r[p] ?? ""])) }))
  };
}

/** A CSV file as rows of cells (quoted cells, doubled quotes and commas inside quotes kept). */
export function parseCsv(text: string): string[][] {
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
    else if (ch === ",") { row.push(cell); cell = ""; }
    else if (ch === "\n") { row.push(cell); out.push(row); row = []; cell = ""; }
    else cell += ch;
  }
  if (cell !== "" || row.length) { row.push(cell); out.push(row); }
  return out.filter((r) => r.some((c) => c.trim() !== ""));
}

export type CsvResult = ApplyResult & { unknownMetrics: string[]; unknownPeriods: string[] };

/**
 * Applies an uploaded CSV (as made by inputsForCsv): rows matched by metric name, columns by
 * period. Blank cells leave the grid as it is; rows or periods the grid does not have are
 * reported, not guessed.
 */
export function applyCsv(rows: Row[], text: string, canEdit: CellCheck): CsvResult {
  const table = parseCsv(text);
  const empty = { rows, changed: 0, skipped: 0, unknownMetrics: [], unknownPeriods: [] };
  if (table.length < 2) return empty;
  const header = table[0].map((h) => h.trim());
  const periods = new Set(periodsOf(rows));
  const cols = header.slice(1);
  const unknownPeriods = cols.filter((p) => p && !periods.has(p));
  const byMetric = new Map(rows.map((r, i) => [String(r?.metric ?? "").trim().toLowerCase(), i]));
  const next = rows.map((r) => ({ ...r }));
  const unknownMetrics: string[] = [];
  let changed = 0;
  let skipped = 0;
  table.slice(1).forEach((line) => {
    const name = (line[0] ?? "").trim();
    const idx = byMetric.get(name.toLowerCase());
    if (idx === undefined) { if (name) unknownMetrics.push(name); return; }
    const row = next[idx];
    const metric = String(row.metric ?? "");
    cols.forEach((p, j) => {
      const raw = (line[j + 1] ?? "").trim();
      if (raw === "" || !periods.has(p)) return;
      const v = cleanNumber(raw);
      if (v === null || v === "" || !canEdit(metric, p)) { skipped += 1; return; }
      if (String(row[p] ?? "") !== v) changed += 1;
      row[p] = v;
    });
  });
  return { rows: next, changed, skipped, unknownMetrics, unknownPeriods };
}
