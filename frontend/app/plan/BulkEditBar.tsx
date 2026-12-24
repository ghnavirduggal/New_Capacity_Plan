"use client";

/**
 * Bulk editing of a lower grid's input rows (Forecast & Workload, Headcount, Attrition,
 * Shrinkage, Ratios, Seats, Budget): fill a row over a range of periods, download the input
 * rows as CSV to edit in Excel, and upload them back. Pasting a block copied from Excel is
 * handled by the grid itself. Every tool only changes the grid: the cells become ordinary
 * unsaved edits that the planner reviews and saves (same checks and grain rules as typing).
 */

import { useMemo, useRef, useState } from "react";
import Modal from "../_components/Modal";
import { downloadCsv } from "../../lib/csv";
import { addDaysIso } from "../../lib/dates";
import { applyCsv, decimalPointHint, applyValues, fillValues, inputsForCsv, misplacedPercent, periodsOf, typedNumber, type CellCheck, type FillRule, type Row } from "../../lib/bulk-edit";

type Props = {
  rows: Row[];
  inputMetrics: Set<string>;
  canEdit: CellCheck;
  grain: string;
  /** At week grain: lib/dates weekShift of the plan's business area, else 0. */
  weekShift?: number;
  tableLabel: string;
  fileStem: string;
  onApply: (rows: Row[], message: string) => void;
  onProblem: (message: string) => void;
};

type Kind = FillRule["kind"];
const PER = (grain: string) => (grain === "month" ? "month" : grain === "day" ? "day" : "week");
const LAST_YEAR = (grain: string) => (grain === "month" ? 12 : grain === "day" ? 364 : 52);

export default function BulkEditBar({ rows, inputMetrics, canEdit, grain, weekShift = 0, tableLabel, fileStem, onApply, onProblem }: Props) {
  const periods = useMemo(() => periodsOf(rows), [rows]);
  const inputs = useMemo(() => rows.map((r) => String(r.metric ?? "")).filter((m) => inputMetrics.has(m)), [rows, inputMetrics]);
  const [open, setOpen] = useState(false);
  const [metric, setMetric] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [kind, setKind] = useState<Kind>("value");
  const [value, setValue] = useState("");
  const [stepFrom, setStepFrom] = useState("");
  const [then, setThen] = useState("");
  const [pct, setPct] = useState("");
  const [source, setSource] = useState("");
  const [lastYear, setLastYear] = useState(false);
  const [scale, setScale] = useState("100");
  const fileRef = useRef<HTMLInputElement>(null);
  const openerRef = useRef<HTMLButtonElement>(null);

  if (!inputs.length || !periods.length) return null;

  const start = () => {
    setMetric(inputs[0]);
    setFrom(periods[0]);
    setTo(periods[periods.length - 1]);
    setStepFrom(periods[Math.min(1, periods.length - 1)]);
    setSource(rows.map((r) => String(r.metric ?? "")).find((m) => m !== inputs[0]) ?? inputs[0]);
    setOpen(true);
  };

  const rule = (): FillRule | string => {
    if (kind === "copy") {
      const sc = typedNumber(scale);
      if (!source) return "Choose the row to copy from.";
      if (!Number.isFinite(sc)) return "Enter the % of the source to use (100 = the same values).";
      return { kind: "copy", source, shift: lastYear ? LAST_YEAR(grain) : 0, scale: sc / 100 };
    }
    const percent = [value, kind === "step" ? then : ""].find((s) => misplacedPercent(metric, s));
    if (percent) return `${metric} is not measured in percent: type "${percent.trim()}" without the %.`;
    const v = typedNumber(value);
    if (!Number.isFinite(v)) return "Enter a value.";
    if (kind === "value") return { kind, value: v };
    if (kind === "step") {
      const t = typedNumber(then);
      return Number.isFinite(t) ? { kind, value: v, from: stepFrom, then: t } : "Enter the value from the change date.";
    }
    const g = typedNumber(pct);
    return Number.isFinite(g) ? { kind, value: v, pct: g } : `Enter the % change per ${PER(grain)} (e.g. 2, or -1.5).`;
  };
  const [lo, hi] = from <= to ? [from, to] : [to, from];
  const range = periods.filter((p) => p >= lo && p <= hi);
  const r = rule();
  const preview = typeof r === "string" ? null : applyValues(rows, metric, fillValues(range, r, rows, periods), canEdit);

  const apply = () => {
    if (!preview) { onProblem(typeof r === "string" ? r : "Nothing to fill."); return; }
    const skipped = preview.skipped ? ` ${preview.skipped} locked cell(s) were left as they were.` : "";
    onApply(preview.rows, `${metric}: ${preview.changed} cell(s) filled.${skipped} Review them and Save.`);
    setOpen(false);
  };

  const download = () => {
    const out = inputsForCsv(rows, inputMetrics, weekShift);
    downloadCsv(`${fileStem}_${grain}_inputs.csv`, out.rows, out.columns);
  };

  const upload = async (file: File | undefined) => {
    if (!file) return;
    if (file.size > 2 * 1024 * 1024) { onProblem("That file is larger than 2 MB; download the inputs again and edit that file."); return; }
    const res = applyCsv(rows, await file.text(), canEdit, weekShift);
    if (res.ambiguousDates) {
      onProblem("Nothing loaded: the date headers could be day/month or month/day. Save the file with dates as yyyy-mm-dd (as downloaded) and upload it again.");
      return;
    }
    const notes = [
      res.unknownMetrics.length ? `rows not in this grid: ${res.unknownMetrics.slice(0, 5).join(", ")}` : "",
      res.notDates.length ? `column(s) that are not dates: ${res.notDates.slice(0, 3).map((h) => `"${h}"`).join(", ")}` : "",
      res.unknownPeriods.length ? `${res.unknownPeriods.length} column(s) outside the dates shown at ${PER(grain)} level` : "",
      res.samePeriod?.length ? `${res.samePeriod.length} column(s) in a ${PER(grain)} already filled by an earlier column (${res.samePeriod.slice(0, 3).join(", ")})` : "",
      res.notUnderstood ? `${res.notUnderstood.count} value(s) that could be read two ways (e.g. "${res.notUnderstood.example}": write it with a decimal point${decimalPointHint(res.notUnderstood.example) ? `, ${decimalPointHint(res.notUnderstood.example)}` : " and no thousands separators, e.g. 1250 or 1.25"})` : "",
      res.percentRefused ? `${res.percentRefused.count} value(s) with % in a row not measured in percent (e.g. "${res.percentRefused.example}": type the number without %)` : "",
      res.skipped ? `${res.skipped} cell(s) not typed in (calculated, locked or not a number)` : ""
    ].filter(Boolean);
    if (!res.changed) { onProblem(`No input cell changed.${notes.length ? ` Left out: ${notes.join("; ")}.` : ""}`); return; }
    onApply(res.rows, `${res.changed} cell(s) loaded from ${file.name}.${notes.length ? ` Left out: ${notes.join("; ")}.` : ""} Review them and Save.`);
  };

  const label = (p: string) => (grain === "month" ? p.slice(0, 7) : addDaysIso(p, weekShift));
  const periodSelect = (id: string, v: string, set: (x: string) => void) => (
    <select id={id} className="select" value={v} onChange={(e) => set(e.target.value)}>
      {periods.map((p) => <option key={p} value={p}>{label(p)}</option>)}
    </select>
  );

  return (
    <div className="bulk-edit-bar" role="group" aria-label={`Bulk edit ${tableLabel}`}>
      <button ref={openerRef} type="button" className="btn btn-light btn-xs" onClick={start}>Fill a row…</button>
      <button type="button" className="btn btn-light btn-xs" onClick={download}
        title="The input rows of this grid at this grain, to edit in Excel and upload back">Download inputs (CSV)</button>
      <button type="button" className="btn btn-light btn-xs" onClick={() => fileRef.current?.click()}>Upload inputs (CSV)</button>
      <input ref={fileRef} type="file" accept=".csv,text/csv" hidden aria-hidden="true" tabIndex={-1}
        onChange={(e) => { void upload(e.target.files?.[0]); e.target.value = ""; }} />
      <span className="forecast-muted bulk-edit-hint">Tip: paste a block copied from Excel into any input cell.</span>
      {open ? (
        <Modal onClose={() => setOpen(false)} labelledBy="bulk-fill-title" returnFocusTo={openerRef}>
          <div className="ws-modal-header"><h3 id="bulk-fill-title">Fill a row: {tableLabel}</h3></div>
          <div className="ws-modal-body bulk-fill">
            <label className="label" htmlFor="bulk-row">Row</label>
            <select id="bulk-row" className="select" value={metric} onChange={(e) => setMetric(e.target.value)}>
              {inputs.map((m) => <option key={m} value={m}>{m}</option>)}
            </select>
            <div className="bulk-fill-range">
              <div><label className="label" htmlFor="bulk-from">From</label>{periodSelect("bulk-from", from, setFrom)}</div>
              <div><label className="label" htmlFor="bulk-to">To</label>{periodSelect("bulk-to", to, setTo)}</div>
            </div>
            <fieldset className="bulk-fill-kinds">
              <legend className="label">Fill with</legend>
              {([["value", "The same value"], ["step", "A step change on a date"], ["growth", `A % change per ${PER(grain)}`],
                ["copy", "A copy of another row"]] as Array<[Kind, string]>).map(([k, text]) => (
                <label key={k} className="sup-check"><input type="radio" name="bulk-kind" checked={kind === k} onChange={() => setKind(k)} /> {text}</label>
              ))}
            </fieldset>
            {kind !== "copy" ? (
              <>
                <label className="label" htmlFor="bulk-value">{kind === "step" ? "Value before the change" : kind === "growth" ? "Starting value" : "Value"}</label>
                <input id="bulk-value" className="input" inputMode="decimal" value={value} onChange={(e) => setValue(e.target.value)} />
              </>
            ) : null}
            {kind === "step" ? (
              <div className="bulk-fill-range">
                <div><label className="label" htmlFor="bulk-step">Changes on</label>{periodSelect("bulk-step", stepFrom, setStepFrom)}</div>
                <div><label className="label" htmlFor="bulk-then">Value from then on</label>
                  <input id="bulk-then" className="input" inputMode="decimal" value={then} onChange={(e) => setThen(e.target.value)} /></div>
              </div>
            ) : null}
            {kind === "growth" ? (
              <>
                <label className="label" htmlFor="bulk-pct">% change per {PER(grain)} (compounded; negative to fall)</label>
                <input id="bulk-pct" className="input" inputMode="decimal" value={pct} onChange={(e) => setPct(e.target.value)} />
              </>
            ) : null}
            {kind === "copy" ? (
              <>
                <label className="label" htmlFor="bulk-src">Copy from</label>
                <select id="bulk-src" className="select" value={source} onChange={(e) => setSource(e.target.value)}>
                  {rows.map((x) => String(x.metric ?? "")).filter(Boolean).map((m) => <option key={m} value={m}>{m}</option>)}
                </select>
                <label className="sup-check"><input type="checkbox" checked={lastYear} onChange={(e) => setLastYear(e.target.checked)} /> The same {PER(grain)} a year earlier (only where the plan has it)</label>
                <label className="label" htmlFor="bulk-scale">% of the source to use (100 = the same; 105 = 5 % more)</label>
                <input id="bulk-scale" className="input" inputMode="decimal" value={scale} onChange={(e) => setScale(e.target.value)} />
              </>
            ) : null}
            <p className="forecast-muted" role="status" aria-live="polite">
              {preview ? `${preview.changed} cell(s) will change${preview.skipped ? `; ${preview.skipped} locked cell(s) stay as they are` : ""}. Nothing is saved until you press Save.`
                : (r as string)}
            </p>
          </div>
          <div className="ws-modal-footer">
            <button type="button" className="btn btn-primary" disabled={!preview || !preview.changed} onClick={apply}>Fill</button>
            <button type="button" className="btn btn-light" onClick={() => setOpen(false)}>Cancel</button>
          </div>
        </Modal>
      ) : null}
    </div>
  );
}
