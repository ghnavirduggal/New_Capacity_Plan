"use client";

import { memo, useEffect, useRef, useState } from "react";

type Props = {
  rowIdx: number;
  colId: string;
  value: unknown;
  label: string;
  /** Stable callback: hands the edited value to the roster (which saves it). */
  onCommit: (rowIdx: number, colId: string, value: string) => void;
};

const COMMIT_AFTER_MS = 400;

/**
 * One editable roster cell (review RC5-6). Typing only re-renders this cell; the value
 * goes to the roster when typing pauses or the cell loses focus, so a keystroke in a
 * 5,000-row roster no longer copies the roster and re-renders the whole plan page.
 */
function RosterCell({ rowIdx, colId, value, label, onCommit }: Props) {
  const outer = value == null ? "" : String(value);
  const [text, setText] = useState(outer);
  const timer = useRef<number | null>(null);
  const latest = useRef({ text, outer, rowIdx, colId, onCommit });
  latest.current = { text, outer, rowIdx, colId, onCommit };

  // A new value from outside (reload, undo, bulk action) replaces what is shown.
  useEffect(() => setText(outer), [outer]);

  const commit = () => {
    if (timer.current) {
      window.clearTimeout(timer.current);
      timer.current = null;
    }
    const l = latest.current;
    if (l.text !== l.outer) l.onCommit(l.rowIdx, l.colId, l.text);
  };
  // Leaving the page or the roster page with a pending edit still hands it over.
  useEffect(() => () => commit(), []);

  return (
    <input
      className="table-input"
      aria-label={label}
      value={text}
      onChange={(event) => {
        setText(event.target.value);
        if (timer.current) window.clearTimeout(timer.current);
        timer.current = window.setTimeout(commit, COMMIT_AFTER_MS);
      }}
      onBlur={commit}
    />
  );
}

export default memo(RosterCell);
