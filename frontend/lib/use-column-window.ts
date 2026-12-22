"use client";

/**
 * Column windowing for wide grids (a 3-year plan at Day grain has ~1,100 day columns, about
 * 49,000 cells): only the period columns in view, plus a margin, are drawn; spacer cells keep
 * the scroll width, so the scrollbar and the pinned first column behave as before. Grids with
 * up to WINDOW_THRESHOLD columns (every Week and Month view) are drawn in full as before.
 */
import { useCallback, useEffect, useRef, useState, type Ref } from "react";

export const WINDOW_THRESHOLD = 200;
export const WINDOW_COL_WIDTH = 92;   // px per period column while windowing
const OVERSCAN = 6;

export type ColumnWindow = {
  active: boolean;
  start: number;        // first windowed column drawn (index among the windowed columns)
  end: number;          // one past the last drawn
  padLeft: number;      // px of spacer before the drawn columns
  padRight: number;     // px of spacer after them
};

/** The part of ``count`` scrollable columns to draw for a viewport (pure, for tests). */
export function windowFor(count: number, scrollLeft: number, viewport: number, colWidth = WINDOW_COL_WIDTH,
  overscan = OVERSCAN): ColumnWindow {
  if (count <= WINDOW_THRESHOLD) return { active: false, start: 0, end: count, padLeft: 0, padRight: 0 };
  const first = Math.floor(Math.max(0, scrollLeft) / colWidth);
  const shown = Math.ceil(Math.max(viewport, colWidth) / colWidth);
  const start = Math.max(0, Math.min(count, first - overscan));
  const end = Math.max(start, Math.min(count, first + shown + overscan));
  return { active: true, start, end, padLeft: start * colWidth, padRight: (count - end) * colWidth };
}

/** aria-colindex of a drawn cell (header or body) in a windowed table: 1 for the pinned first
 * column, its position among all columns otherwise, so a screen reader announces the real
 * column number past the spacer (RC8-3). Undefined when the table is drawn in full. */
export function colIndex(win: ColumnWindow, drawnIdx: number): number | undefined {
  if (!win.active) return undefined;
  return drawnIdx === 0 ? 1 : win.start + drawnIdx + 1;
}

/** Style for a windowed table: the column width the window maths use, as the CSS variable the
 * stylesheet sizes columns with (one source: RC8-7). */
export function windowStyle(win: ColumnWindow): Record<string, string> | undefined {
  return win.active ? { "--win-col": `${WINDOW_COL_WIDTH}px` } : undefined;
}

type Scrollable = HTMLDivElement & { __windowCols?: string[]; __windowColWidth?: number };

/**
 * ``keys``: the scrollable (period) column ids, in order. Returns the window to draw and a ref
 * for the grid's scroll container that also forwards to ``outerRef``.
 */
export function useColumnWindow(keys: string[], outerRef?: Ref<HTMLDivElement>) {
  const elRef = useRef<Scrollable | null>(null);
  const [view, setView] = useState({ left: 0, width: 1200 });
  const count = keys.length;

  const setRef = useCallback((el: HTMLDivElement | null) => {
    elRef.current = el as Scrollable | null;
    if (typeof outerRef === "function") outerRef(el);
    else if (outerRef && typeof outerRef === "object") (outerRef as { current: HTMLDivElement | null }).current = el;
  }, [outerRef]);

  useEffect(() => {
    const el = elRef.current;
    if (!el) return;
    // Let callers that scroll to a column by key (e.g. "go to this week") find columns that
    // are not drawn right now.
    el.__windowCols = count > WINDOW_THRESHOLD ? keys : undefined;
    el.__windowColWidth = WINDOW_COL_WIDTH;
    if (count <= WINDOW_THRESHOLD) return;
    let frame = 0;
    const read = () => {
      frame = 0;
      const lead = (el.querySelector("thead th") as HTMLElement | null)?.offsetWidth ?? 0;
      setView((prev) => {
        const next = { left: el.scrollLeft, width: Math.max(0, el.clientWidth - lead) };
        return Math.abs(prev.left - next.left) < WINDOW_COL_WIDTH / 2 && prev.width === next.width ? prev : next;
      });
    };
    const onScroll = () => { if (!frame) frame = requestAnimationFrame(read); };
    read();
    el.addEventListener("scroll", onScroll, { passive: true });
    window.addEventListener("resize", onScroll);
    return () => {
      el.removeEventListener("scroll", onScroll);
      window.removeEventListener("resize", onScroll);
      if (frame) cancelAnimationFrame(frame);
    };
  }, [count, keys]);

  return { window: windowFor(count, view.left, view.width), ref: setRef };
}

/** Width of the grid's sticky first (Metric) column, which covers the left of the scroll area. */
function stickyWidth(wrapper: HTMLDivElement): number {
  const th = wrapper.querySelector("thead th:first-child") as HTMLElement | null;
  return th?.offsetWidth ?? 0;
}

/** Scroll position that shows a column just right of the sticky Metric column (RC11-11: the
 * column was scrolled to 60 px from the left edge, under a Metric column some 200 px wide, so
 * the interval view opened with its first busy slot hidden, and so did week, day and month). */
export function headerScrollLeft(offsetLeft: number, sticky: number, gap = 8): number {
  return Math.max(0, offsetLeft - sticky - gap);
}

/** Scrolls a grid so the column ``key`` is in view, drawn or not (windowed grids). */
export function scrollToColumn(wrapper: HTMLDivElement | null, key: string, header: HTMLElement | null) {
  if (!wrapper) return;
  if (header) {
    wrapper.scrollTo({ left: headerScrollLeft(header.offsetLeft, stickyWidth(wrapper)), behavior: "smooth" });
    return;
  }
  const w = wrapper as Scrollable;
  const idx = w.__windowCols?.indexOf(key) ?? -1;
  if (idx >= 0) wrapper.scrollTo({ left: Math.max(0, idx * (w.__windowColWidth ?? WINDOW_COL_WIDTH) - 60), behavior: "smooth" });
}
