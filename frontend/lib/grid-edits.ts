/**
 * Planner grid edits (review RC-5 / RC-6): which cells the user changed, so Save sends
 * only those (with the grain they were typed at) and the page knows when there is
 * unsaved work.
 */

export type GridRow = Record<string, unknown>;
export type CellEdit = { metric: string; period: string; value: string };
/** table key -> "metric\u0000period" -> edit */
export type PendingEdits = Record<string, Record<string, CellEdit>>;

const PERIOD_RE = /^\d{4}-\d{2}-\d{2}$/;

export const GRAIN_EDIT_HINT =
  "Edits at month level are spread across weeks: rates apply to every week, totals split by working days.";
export const DAY_EDIT_HINT =
  "Edits at day level roll up into their week: rates are averaged over the week's working days, totals add up.";

function same(a: unknown, b: unknown): boolean {
  const sa = a === null || a === undefined ? "" : String(a).trim();
  const sb = b === null || b === undefined ? "" : String(b).trim();
  if (sa === sb) return true;
  const na = Number(sa);
  const nb = Number(sb);
  return sa !== "" && sb !== "" && Number.isFinite(na) && Number.isFinite(nb) && na === nb;
}

/** Cells of editable metrics whose value differs between two versions of a grid. */
export function changedCells(prev: GridRow[], next: GridRow[], editable: Set<string> | undefined): CellEdit[] {
  if (!editable) return [];
  const before = new Map<string, GridRow>();
  prev.forEach((row) => before.set(String(row?.metric ?? ""), row));
  const out: CellEdit[] = [];
  next.forEach((row) => {
    const metric = String(row?.metric ?? "");
    if (!editable.has(metric)) return;
    const old = before.get(metric) ?? {};
    Object.keys(row).forEach((col) => {
      if (!PERIOD_RE.test(col)) return;
      if (!same(old[col], row[col])) out.push({ metric, period: col, value: row[col] === null || row[col] === undefined ? "" : String(row[col]) });
    });
  });
  return out;
}

/** Adds edits to the pending set (a later edit of the same cell replaces the earlier one). */
export function addEdits(pending: PendingEdits, table: string, edits: CellEdit[]): PendingEdits {
  if (!edits.length) return pending;
  const next: PendingEdits = { ...pending, [table]: { ...(pending[table] ?? {}) } };
  edits.forEach((e) => {
    next[table][`${e.metric}\u0000${e.period}`] = e;
  });
  return next;
}

export function countEdits(pending: PendingEdits): number {
  return Object.values(pending).reduce((n, t) => n + Object.keys(t).length, 0);
}

/** Request bodies for Save: one per grid with changes, cells only, with their grain. */
export function saveBodies(planId: number, grain: string, pending: PendingEdits) {
  return Object.entries(pending)
    .filter(([, cells]) => Object.keys(cells).length > 0)
    .map(([name, cells]) => ({
      plan_id: planId,
      name,
      grain,
      cells: Object.values(cells).map((c) => ({ metric: c.metric, period: c.period, value: c.value }))
    }));
}


/**
 * Typed values that could be read two ways ("1.250": 1.25 or 1250) or are not numbers, named
 * before Save (RC9-8): the same rule as paste, CSV and the server. "12,5" is 12.5, "12%" is
 * read in the row's unit (12 in a percent row; refused elsewhere, RB10-7).
 */
export function unreadableEdits(pending: PendingEdits, clean: (raw: string, metric: string) => { value: string | null; ambiguous: boolean }): string[] {
  const out: string[] = [];
  for (const cells of Object.values(pending)) {
    for (const c of Object.values(cells)) {
      const raw = String(c.value ?? "").trim();
      if (raw === "") continue;
      const r = clean(raw, String(c.metric ?? ""));
      if (r.value === null) out.push(`${c.metric} ${c.period}: "${raw}"`);
    }
  }
  return out;
}
