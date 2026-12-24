"use client";

import { Fragment, useMemo, type ChangeEvent, type CSSProperties, type ReactNode, type Ref } from "react";
import { isTextCell } from "../../lib/cell-text";
import { addDaysIso } from "../../lib/dates";
import { colIndex, useColumnWindow, windowStyle } from "../../lib/use-column-window";

type EditableTableProps = {
  data?: Array<Record<string, any>>;
  editableColumns?: string[];
  /** Only these rows get inputs (e.g. planner inputs); other rows are calculated and read-only. */
  isRowEditable?: (row: Record<string, any>) => boolean;
  /** Read-only reason for one cell of an editable row (e.g. "Not a working day"), or null when it can be typed. */
  cellLockReason?: (row: Record<string, any>, col: string) => string | null;
  onChange?: (rows: Array<Record<string, any>>) => void;
  /** A block pasted into a cell (several cells copied from Excel): the page applies it from
   * this cell down and right. A single value pastes into the cell as usual. */
  onPasteBlock?: (metric: string, col: string, text: string) => void;
  /** Weekly columns: days from a column's name (a Monday) to the week's first day, shown in its header. */
  weekShift?: number;
  wrapperRef?: Ref<HTMLDivElement>;
};

function formatCell(value: any): ReactNode {
  if (value === null || value === undefined) return "";
  if (typeof value === "number") return Number.isFinite(value) ? value.toLocaleString() : value;
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

function buildColumns(rows: Array<Record<string, any>>) {
  const seen = new Set<string>();
  const columns: string[] = [];
  for (const row of rows) {
    Object.keys(row || {}).forEach((key) => {
      // Hidden meta columns (e.g. __tooltips) must never render as editable cells.
      if (key.startsWith("__")) return;
      if (!seen.has(key)) {
        seen.add(key);
        columns.push(key);
      }
    });
  }
  return columns;
}

function headerLabel(col: string, weekShift: number) {
  if (col.trim().toLowerCase() === "metric") return "Metric";
  return addDaysIso(col, weekShift);
}

export default function EditableTable({
  data,
  editableColumns,
  isRowEditable,
  cellLockReason,
  onChange,
  onPasteBlock,
  weekShift = 0,
  wrapperRef
}: EditableTableProps) {
  const rows = data ?? [];
  const columns = useMemo(() => buildColumns(rows), [rows]);
  // Wide grids (a 3-year plan by day): only the columns in view are drawn (lib/use-column-window).
  const scrollKeys = useMemo(() => columns.slice(1), [columns]);
  const { window: win, ref: wrapRef } = useColumnWindow(scrollKeys, wrapperRef);
  if (!rows.length) {
    return <div className="forecast-muted">No data</div>;
  }
  const drawn = win.active ? [columns[0], ...scrollKeys.slice(win.start, win.end)] : columns;
  const editableSet = new Set(editableColumns ?? []);

  const handleChange = (rowIdx: number, col: string, event: ChangeEvent<HTMLInputElement>) => {
    const next = rows.map((row, idx) =>
      idx === rowIdx
        ? {
            ...row,
            [col]: event.target.value
          }
        : row
    );
    onChange?.(next);
  };

  return (
    <div className="table-wrap" ref={wrapRef}>
      <table className={`table${win.active ? " table-windowed" : ""}`} style={windowStyle(win) as CSSProperties | undefined} aria-colcount={win.active ? columns.length : undefined}>
        <thead>
          <tr>
            {drawn.map((col, i) => (
              <Fragment key={col}>
                <th data-col={col} aria-colindex={colIndex(win, i)}>{headerLabel(col, weekShift)}</th>
                {win.active && i === 0 ? <th aria-hidden="true" className="col-spacer" style={{ width: win.padLeft, minWidth: win.padLeft }} /> : null}
              </Fragment>
            ))}
            {win.active ? <th aria-hidden="true" className="col-spacer" style={{ width: win.padRight, minWidth: win.padRight }} /> : null}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, idx) => {
            const rowEditable = isRowEditable ? isRowEditable(row) : true;
            return (
            <tr key={`${idx}-${columns[0] || "row"}`} className={isRowEditable && rowEditable ? "row-input" : undefined}>
              {drawn.map((col, drawnIdx) => {
                const locked = rowEditable && editableSet.has(col) ? cellLockReason?.(row, col) ?? null : null;
                return (
                <Fragment key={col}>
                <td data-col={col} aria-colindex={colIndex(win, drawnIdx)} title={locked ?? undefined}
                  className={[locked ? "cell-locked" : "", drawnIdx > 0 && !(rowEditable && editableSet.has(col) && !locked) && isTextCell(row?.[col]) ? "cell-text" : ""].filter(Boolean).join(" ") || undefined}>
                  {rowEditable && editableSet.has(col) && !locked ? (
                    <input
                      className="table-input"
                      aria-label={`${row?.metric ?? "Row " + (idx + 1)} ${headerLabel(col, weekShift)}`}
                      value={row?.[col] ?? ""}
                      onChange={(event) => handleChange(idx, col, event)}
                      onPaste={onPasteBlock ? (event) => {
                        const text = event.clipboardData.getData("text/plain");
                        if (!/[\t\n]/.test(text.replace(/[\r\n]+$/, ""))) return;   // one value: normal paste
                        event.preventDefault();
                        onPasteBlock(String(row?.metric ?? ""), col, text);
                      } : undefined}
                    />
                  ) : (
                    formatCell(row?.[col])
                  )}
                </td>
                {win.active && drawnIdx === 0 ? <td aria-hidden="true" className="col-spacer" /> : null}
                </Fragment>
                );
              })}
              {win.active ? <td aria-hidden="true" className="col-spacer" /> : null}
            </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
