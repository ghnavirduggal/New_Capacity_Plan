"use client";

import { useMemo, useState } from "react";
import { addDaysIso } from "../../lib/dates";
import { fmtMoney } from "../../lib/money";
import { compareCards } from "../../lib/metric-rows";

type Row = Record<string, any>;

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

const isPeriod = (k: string) => /^\d{4}-\d{2}(-\d{2})?$/.test(k) || /^\d{2}:\d{2}$/.test(k);
export type CompareGrain = "interval" | "day" | "week" | "month";
const num = (v: any) => (typeof v === "number" && Number.isFinite(v) ? v : null);
const fmt = (v: number | null, signed = false) =>
  v === null ? "—" : `${signed && v > 0 ? "+" : ""}${v.toLocaleString(undefined, { maximumFractionDigits: 1, minimumFractionDigits: 1 })}`;

/** ``shift``: lib/dates weekShift: a week is headed with its first day. */
function weekLabel(name: string, grain: CompareGrain = "week", shift = 0) {
  const k = grain === "week" ? addDaysIso(name, shift) : name;
  if (/^\d{2}:\d{2}$/.test(k)) return k;
  const d = new Date(`${k.length === 7 ? `${k}-01` : k}T00:00:00`);
  if (Number.isNaN(d.getTime())) return k;
  const month = `${MONTHS[d.getMonth()]} ${String(d.getFullYear()).slice(-2)}`;
  return grain === "month" || k.length === 7 ? month : `${d.getDate()} ${month}`;
}

function span(keys: string[], grain: CompareGrain = "week", shift = 0) {
  return keys.length ? `${weekLabel(keys[0], grain, shift)} – ${weekLabel(keys[keys.length - 1], grain, shift)}` : "no data";
}

/** One aligned view of two plans' summary grids: key-metric cards, then a single
 *  table on the union (or overlap) of their weeks, side by side or difference only. */
export default function PlanCompareView({
  current,
  compare,
  currentName,
  compareName,
  grain = "week",
  weekShift = 0,
  onGrainChange,
  intervalDate,
  intervalOptions = [],
  onIntervalDateChange,
  busy = false,
  cost,
  grains = ["interval", "day", "week", "month"]
}: {
  current: Row[];
  compare: Row[];
  currentName: string;
  compareName: string;
  grain?: CompareGrain;
  weekShift?: number;
  onGrainChange?: (g: CompareGrain) => void;
  intervalDate?: string;
  intervalOptions?: Array<{ value: string; label: string }>;
  onIntervalDateChange?: (d: string) => void;
  busy?: boolean;
  /** Total cost of each plan in the reporting currency (planners/admins only). */
  cost?: { currency: string | null; current_total: number | null; compare_total: number | null; difference: number | null;
    gap_current: number | null; gap_compare: number | null; note: string | null } | null;
  /** Grains offered (a baseline is stored at week and month only). */
  grains?: CompareGrain[];
}) {
  const [mode, setMode] = useState<"side" | "delta">("side");
  const [metric, setMetric] = useState("all");
  const [overlapOnly, setOverlapOnly] = useState(true);

  const curByMetric = useMemo(() => new Map(current.map((r) => [String(r.metric), r])), [current]);
  const cmpByMetric = useMemo(() => new Map(compare.map((r) => [String(r.metric), r])), [compare]);
  const metrics = useMemo(() => [...new Set([...current, ...compare].map((r) => String(r.metric ?? "")).filter(Boolean))], [current, compare]);

  const periodsOf = (rows: Row[]) => {
    const s = new Set<string>();
    rows.forEach((r) => Object.keys(r).forEach((k) => { if (isPeriod(k)) s.add(k); }));
    return [...s].sort();
  };
  const curPeriods = useMemo(() => periodsOf(current), [current]);
  const cmpPeriods = useMemo(() => periodsOf(compare), [compare]);
  const overlap = useMemo(() => curPeriods.filter((p) => cmpPeriods.includes(p)), [curPeriods, cmpPeriods]);
  const union = useMemo(() => [...new Set([...curPeriods, ...cmpPeriods])].sort(), [curPeriods, cmpPeriods]);
  const cols = overlapOnly && overlap.length ? overlap : union;

  const val = (map: Map<string, Row>, m: string, p: string) => num(map.get(m)?.[p]);
  const delta = (m: string, p: string) => {
    const a = val(curByMetric, m, p);
    const b = val(cmpByMetric, m, p);
    return a === null || b === null ? null : a - b;
  };
  const avg = (map: Map<string, Row>, m: string) => {
    const xs = overlap.map((p) => val(map, m, p)).filter((x): x is number => x !== null);
    return xs.length ? xs.reduce((s, x) => s + x, 0) / xs.length : null;
  };

  // The chosen row may not exist at this grain (an interval row at Week): show all of them then.
  const picked = metrics.includes(metric) ? metric : "all";
  const shown = picked === "all" ? metrics : [picked];
  const cards = compareCards((m) => curByMetric.has(m) || cmpByMetric.has(m));
  const tone = (v: number | null) => (v === null || Math.abs(v) < 0.05 ? "" : v > 0 ? "pos" : "neg");

  return (
    <div className="pcmp">
      <div className="pcmp-names">
        <span className="pcmp-name"><span className="compare-chip compare-chip--current">Current</span>{currentName}<small>{span(curPeriods, grain, weekShift)}</small></span>
        <span className="pcmp-vs">vs</span>
        <span className="pcmp-name"><span className="compare-chip compare-chip--compare">Comparison</span>{compareName}<small>{span(cmpPeriods, grain, weekShift)}</small></span>
      </div>

      {!overlap.length ? (
        <div className="plan-message plan-message--error" role="status">
          These plans share no {grain}s, so differences cannot be worked out. Both are shown {grain} by {grain}.
        </div>
      ) : overlap.length < union.length ? (
        <p className="forecast-muted pcmp-note">
          Both plans cover {overlap.length} of {union.length} {grain}s ({span(overlap, grain, weekShift)}). Averages and differences use those shared {grain}s.
        </p>
      ) : null}

      {cards.length && overlap.length ? (
        <div className="pcmp-cards">
          {cards.map(({ title, metric: m }) => {
            const a = avg(curByMetric, m);
            const b = avg(cmpByMetric, m);
            const d = a !== null && b !== null ? a - b : null;
            return (
              <div key={m} className="pcmp-card" title={`From the row "${m}"`}>
                <div className="pcmp-card-title">{title} <small>avg / {grain}</small></div>
                <div className="pcmp-card-vals">
                  <span><small>Current</small>{fmt(a)}</span>
                  <span><small>Comparison</small>{fmt(b)}</span>
                  <span className={`pcmp-d ${tone(d)}`}><small>Difference</small>{fmt(d, true)}</span>
                </div>
              </div>
            );
          })}
        </div>
      ) : null}

      {cost ? (
        <div className="pcmp-cards" aria-label="Cost comparison">
          {([["Total cost", cost.current_total, cost.compare_total], ["Cost of FTE gap", cost.gap_current, cost.gap_compare]] as const).map(([title, a, b]) => {
            const d = a !== null && b !== null ? a - b : null;
            return (
              <div key={title} className="pcmp-card">
                <div className="pcmp-card-title">{title} <small>{cost.currency} · whole plan</small></div>
                <div className="pcmp-card-vals">
                  <span><small>Current</small>{fmtMoney(a, cost.currency)}</span>
                  <span><small>Comparison</small>{fmtMoney(b, cost.currency)}</span>
                  <span className={`pcmp-d ${d === null || Math.abs(d) < 0.5 ? "" : d > 0 ? "neg" : "pos"}`}>
                    <small>Difference</small>{d === null ? "—" : `${d > 0 ? "+" : ""}${fmtMoney(d, cost.currency)}`}
                  </span>
                </div>
              </div>
            );
          })}
          {cost.note ? <p className="forecast-muted pcmp-note" role="note">{cost.note}</p> : null}
        </div>
      ) : null}

      {onGrainChange ? (
        <div className="pcmp-tools">
          <div className="seg-toggle" role="group" aria-label="Compare by">
            {grains.map((g) => (
              <button key={g} type="button" className={grain === g ? "on" : ""} aria-pressed={grain === g} disabled={busy}
                onClick={() => onGrainChange(g)}>
                {g[0].toUpperCase() + g.slice(1)}
              </button>
            ))}
          </div>
          {grain === "interval" && intervalOptions.length && onIntervalDateChange ? (
            <label className="pcmp-field">
              <span>Date</span>
              <select className="select" value={intervalDate} disabled={busy} onChange={(e) => onIntervalDateChange(e.target.value)}>
                {intervalOptions.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
            </label>
          ) : null}
          {busy ? <span className="forecast-muted" role="status">Loading…</span> : null}
        </div>
      ) : null}

      {grain === "interval" && !current.some((r) => Object.keys(r).some(isPeriod) && Object.values(r).some((v) => typeof v === "number")) ? (
        <p className="forecast-muted pcmp-note">
          No interval-level demand for the current plan on this date. Interval comparison needs interval FTE demand (or
          interval volume) uploaded in Settings › Data uploads; Back Office plans have no interval view.
        </p>
      ) : null}

      <div className="pcmp-tools">
        <div className="seg-toggle" role="group" aria-label="Comparison layout">
          <button type="button" className={mode === "side" ? "on" : ""} aria-pressed={mode === "side"} onClick={() => setMode("side")}>Side by side</button>
          <button type="button" className={mode === "delta" ? "on" : ""} aria-pressed={mode === "delta"} onClick={() => setMode("delta")} disabled={!overlap.length}>Difference only</button>
        </div>
        <label className="pcmp-field">
          <span>Metric</span>
          <select className="select" value={picked} onChange={(e) => setMetric(e.target.value)}>
            <option value="all">All metrics</option>
            {metrics.map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
        </label>
        {overlap.length && overlap.length < union.length ? (
          <label className="pcmp-check">
            <input type="checkbox" checked={overlapOnly} onChange={(e) => setOverlapOnly(e.target.checked)} />
            Only {grain}s both plans cover
          </label>
        ) : null}
        <span className="pcmp-legend"><span className="pos">+ Current higher</span><span className="neg">− Current lower</span></span>
      </div>

      <div className="pcmp-scroll" tabIndex={0} aria-label="Comparison table">
        <table className="table pcmp-table">
          <thead>
            <tr>
              <th scope="col" className="pcmp-sticky">Metric</th>
              {mode === "side" ? <th scope="col" className="pcmp-sticky2">Plan</th> : null}
              {cols.map((p) => <th key={p} scope="col">{weekLabel(p, grain, weekShift)}</th>)}
            </tr>
          </thead>
          <tbody>
            {shown.map((m) =>
              mode === "side" ? (
                [
                  ["Current", (p: string) => fmt(val(curByMetric, m, p)), ""],
                  ["Comparison", (p: string) => fmt(val(cmpByMetric, m, p)), ""],
                  ["Difference", (p: string) => fmt(delta(m, p), true), "d"]
                ].map(([label, get, kind], i) => (
                  <tr key={`${m}-${label}`} className={`pcmp-r${i} ${i === 0 ? "pcmp-first" : ""}`}>
                    {i === 0 ? <th scope="rowgroup" rowSpan={3} className="pcmp-sticky pcmp-metric">{m}</th> : null}
                    <td className="pcmp-sticky2 pcmp-sub">{label as string}</td>
                    {cols.map((p) => {
                      const d = kind === "d" ? delta(m, p) : null;
                      return <td key={p} className={kind === "d" ? `pcmp-d ${tone(d)}` : ""}>{(get as (p: string) => string)(p)}</td>;
                    })}
                  </tr>
                ))
              ) : (
                <tr key={m} className="pcmp-first">
                  <th scope="row" className="pcmp-sticky pcmp-metric">{m}</th>
                  {cols.map((p) => {
                    const d = delta(m, p);
                    return <td key={p} className={`pcmp-d ${tone(d)}`}>{fmt(d, true)}</td>;
                  })}
                </tr>
              )
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
