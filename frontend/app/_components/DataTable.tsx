"use client";

import Sparkline from "./Sparkline";
import { Fragment, useCallback, useMemo, useState, type CSSProperties, type MouseEvent as ReactMouseEvent, type ReactNode, type Ref } from "react";
import { fixedPoint } from "../../lib/zoom";
import { isTextCell } from "../../lib/cell-text";
import { colIndex, useColumnWindow, windowStyle } from "../../lib/use-column-window";

type DataTableProps = {
  data?: Array<Record<string, any>>;
  emptyLabel?: string;
  maxRows?: number;
  className?: string;
  dateMode?: "auto" | "day" | "month";
  wrapperRef?: Ref<HTMLDivElement>;
  /** When "signed", colour numeric value cells green/red by sign (e.g. a delta
   *  table). The first (label) column is never toned. */
  valueTone?: "signed";
  /** Add a small trend line after the first column, drawn from the row's date columns. */
  rowTrend?: boolean;
};

const DATE_COL = /^\d{4}-\d{2}-\d{2}$/;

function rowSeries(row: Record<string, any>, columns: string[]): number[] {
  return columns
    .filter((c) => DATE_COL.test(c))
    .map((c) => row?.[c])
    .filter((v) => v !== null && v !== undefined && String(v).trim() !== "")
    .map((v) => (typeof v === "number" ? v : Number(v)))
    .filter((v) => Number.isFinite(v));
}

function isWholeNumberMetric(column?: string) {
  if (!column) return false;
  const key = column.trim().toLowerCase();
  return (
    key === "volume" ||
    key === "items" ||
    key === "calls" ||
    key.endsWith("_volume") ||
    key.endsWith("_items") ||
    key.endsWith("_calls")
  );
}

function formatCell(value: any, column?: string): ReactNode {
  if (value === null || value === undefined) return "";
  if (typeof value === "number") {
    // Never surface NaN/Infinity as literal text in a metric cell.
    if (!Number.isFinite(value)) return "";
    if (isWholeNumberMetric(column)) return Math.round(value).toLocaleString();
    if (Number.isInteger(value)) return value.toLocaleString();
    return value.toLocaleString(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  }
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
      if (key.startsWith("__")) return;
      if (!seen.has(key)) {
        seen.add(key);
        columns.push(key);
      }
    });
  }
  const metricIndex = columns.findIndex((col) => col.trim().toLowerCase() === "metric");
  if (metricIndex > 0) {
    const [metric] = columns.splice(metricIndex, 1);
    columns.unshift(metric);
  }
  return columns;
}

function formatMonthLabel(dt: Date) {
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const month = months[dt.getMonth()] ?? "Jan";
  const year = String(dt.getFullYear()).slice(-2);
  return `${month}-${year}`;
}

function headerLabel(col: string, dateMode: "auto" | "day" | "month") {
  const trimmed = col.trim();
  if (trimmed.toLowerCase() === "metric") return "Metric";
  if (/^\d{4}-\d{2}-\d{2}$/.test(trimmed)) {
    const dt = new Date(`${trimmed}T00:00:00`);
    if (!Number.isNaN(dt.getTime())) {
      const today = new Date();
      today.setHours(0, 0, 0, 0);
      // Tag each column "Actual" once its period has reached/passed today,
      // else "Plan". Comparing the period boundary to `today` (rather than a
      // fixed this-week window) keeps month columns from being mis-tagged and
      // stops future days within the current week from showing as "Actual".
      let tag: "Actual" | "Plan";
      if (dateMode === "month") {
        const monthStart = new Date(today.getFullYear(), today.getMonth(), 1);
        tag = dt <= monthStart ? "Actual" : "Plan";
        return `${formatMonthLabel(dt)} ${tag}`;
      }
      // day / week grain: the column id is the day (day grain) or the week's
      // Monday (week grain); either is "Actual" once it is on/before today.
      tag = dt <= today ? "Actual" : "Plan";
      return `${trimmed} ${tag}`;
    }
  }
  return trimmed;
}

export default function DataTable({
  data,
  emptyLabel = "No data",
  maxRows,
  className,
  dateMode = "auto",
  wrapperRef,
  valueTone,
  rowTrend
}: DataTableProps) {
  const rows = data ?? [];
  // Hooks must run unconditionally and in the same order every render, so they
  // come before any early return (React Rules of Hooks). A conditional return
  // placed above these caused the hook count to change on empty<->data
  // transitions and crashed the table.
  const [showAll, setShowAll] = useState(false);
  // Styled, never-clipped cell tooltip. A single fixed-position element is
  // positioned from the hovered cell's rect (delegation), so it escapes the
  // table's overflow:auto wrapper that would clip a CSS pseudo-element.
  const [tip, setTip] = useState<{ text: string; x: number; y: number } | null>(null);
  const defaultMax = 500;
  const effectiveMax = maxRows === 0 ? undefined : maxRows ?? defaultMax;
  const visibleRows = !showAll && effectiveMax ? rows.slice(0, effectiveMax) : rows;
  const columns = useMemo(() => buildColumns(visibleRows), [visibleRows]);
  // Wide grids (a 3-year plan by day): only the columns in view are drawn (lib/use-column-window).
  const scrollKeys = useMemo(() => columns.slice(1), [columns]);
  const { window: win, ref: wrapRef } = useColumnWindow(scrollKeys, wrapperRef);
  const drawn = win.active ? [columns[0], ...scrollKeys.slice(win.start, win.end)] : columns;

  const onCellOver = useCallback((event: ReactMouseEvent<HTMLTableElement>) => {
    const cell = (event.target as HTMLElement)?.closest?.("td[data-tip]") as HTMLElement | null;
    const text = cell?.getAttribute("data-tip") || "";
    if (!cell || !text) {
      setTip((prev) => (prev ? null : prev));
      return;
    }
    const rect = cell.getBoundingClientRect();   // zoom: converted by fixedPoint below
    // Screen pixels -> the zoomed page's CSS pixels for the fixed tooltip (lib/zoom).
    setTip({ text, ...fixedPoint(rect.left + rect.width / 2, rect.top) });
  }, []);

  const clearTip = useCallback(() => setTip(null), []);

  if (!rows.length) {
    return <div className="forecast-muted">{emptyLabel}</div>;
  }

  const rawNumberCols = new Set<string>();
  columns.forEach((col) => {
    if (col.trim().toLowerCase() === "year") rawNumberCols.add(col);
  });

  return (
    <div className={`table-wrap ${className ?? ""}`.trim()} ref={wrapRef}>
      <table className={`table${win.active ? " table-windowed" : ""}`} style={windowStyle(win) as CSSProperties | undefined} onMouseOver={onCellOver} onMouseLeave={clearTip}
        aria-colcount={win.active ? columns.length : undefined}>
        <thead>
          <tr>
            {drawn.map((col, i) => (
              <Fragment key={col}>
                <th data-col={col} aria-colindex={colIndex(win, i)}>{headerLabel(col, dateMode)}</th>
                {win.active && i === 0 ? <th aria-hidden="true" className="col-spacer" style={{ width: win.padLeft, minWidth: win.padLeft }} /> : null}
              </Fragment>
            ))}
            {win.active ? <th aria-hidden="true" className="col-spacer" style={{ width: win.padRight, minWidth: win.padRight }} /> : null}
          </tr>
        </thead>
        <tbody>
          {visibleRows.map((row, idx) => (
            <tr key={`${idx}-${columns[0] || "row"}`}>
              {drawn.map((col, drawnIdx) => {
                const colIdx = drawnIdx === 0 ? 0 : win.start + drawnIdx;
                let toneClass = "";
                if (valueTone === "signed" && colIdx > 0) {
                  const num = typeof row?.[col] === "number" ? row[col] : Number(row?.[col]);
                  if (Number.isFinite(num) && num !== 0) {
                    toneClass = num > 0 ? "cell-pos" : "cell-neg";
                  }
                }
                const content =
                  rawNumberCols.has(col) && typeof row?.[col] === "number" ? row?.[col] : formatCell(row?.[col], col);
                return (
                  <Fragment key={col}>
                  <td
                    data-col={col}
                    aria-colindex={colIndex(win, drawnIdx)}
                    className={[toneClass, colIdx > 0 && isTextCell(row?.[col]) ? "cell-text" : ""].filter(Boolean).join(" ") || undefined}
                    data-tip={(row as any)?.__tooltips?.[col] ?? ""}
                  >
                    {rowTrend && colIdx === 0 ? (
                      // Trend sits inside the pinned first cell so it stays visible when the table scrolls.
                      <span className="metric-with-trend">
                        <span>{content}</span>
                        <Sparkline points={rowSeries(row, columns)} width={72} height={22} strokeWidth={1.6} />
                      </span>
                    ) : (
                      content
                    )}
                  </td>
                  {win.active && drawnIdx === 0 ? <td aria-hidden="true" className="col-spacer" /> : null}
                  </Fragment>
                );
              })}
              {win.active ? <td aria-hidden="true" className="col-spacer" /> : null}
            </tr>
          ))}
        </tbody>
      </table>
      {effectiveMax && rows.length > effectiveMax ? (
        <div className="forecast-muted table-footer">
          Showing {showAll ? rows.length : effectiveMax} of {rows.length} rows.
          <button
            type="button"
            className="btn btn-outline table-expand-btn"
            onClick={() => setShowAll((prev) => !prev)}
          >
            {showAll ? "Show fewer rows" : "Show all rows"}
          </button>
        </div>
      ) : null}
      {tip ? (
        <div
          className="app-tooltip app-tooltip--cell"
          role="tooltip"
          style={{ left: tip.x, top: tip.y }}
        >
          {tip.text}
        </div>
      ) : null}
    </div>
  );
}
