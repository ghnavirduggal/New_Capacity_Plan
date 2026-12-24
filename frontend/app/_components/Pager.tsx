"use client";

import { useState } from "react";

/** Rows on one page of a long list (owner decision, spec 0006). */
export const PAGE_ROWS = 100;

/**
 * One page of ``rows`` and the buttons to turn it. A list that got shorter shows its last page.
 * ``resetKey``: when it changes (another filter, another area), the list starts at page 1.
 */
export function usePages<T>(rows: T[], resetKey: unknown = null, size: number = PAGE_ROWS): { pageRows: T[]; pager: React.ReactNode } {
  const [state, setState] = useState({ page: 0, key: resetKey });
  const pages = Math.max(1, Math.ceil(rows.length / size));
  const page = state.key === resetKey ? Math.min(state.page, pages - 1) : 0;
  const first = page * size;
  const go = (next: number) => setState({ page: next, key: resetKey });
  return {
    pageRows: pages > 1 ? rows.slice(first, first + size) : rows,
    pager: pages > 1 ? (
      <nav className="forecast-muted table-footer" aria-label="Pages">
        <button type="button" className="btn btn-outline table-expand-btn" disabled={page === 0} onClick={() => go(page - 1)}>Previous</button>
        <span aria-live="polite">
          {(first + 1).toLocaleString("en-GB")}–{Math.min(first + size, rows.length).toLocaleString("en-GB")} of {rows.length.toLocaleString("en-GB")}
          {" "}(page {page + 1} of {pages})
        </span>
        <button type="button" className="btn btn-outline table-expand-btn" disabled={page === pages - 1} onClick={() => go(page + 1)}>Next</button>
      </nav>
    ) : null
  };
}
