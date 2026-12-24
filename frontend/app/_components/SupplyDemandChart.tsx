"use client";

import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { shortfallBands } from "../../lib/shortfall-bands";
import { localPoint } from "../../lib/zoom";

/**
 * Required vs projected supply over time.
 *
 * - Lines: required FTE and projected supply (optionally productive required).
 * - Red band wherever supply falls short of the requirement.
 * - Hiring-need bars in a strip under the chart.
 * - Hover (or focus + arrow keys) shows exact values for a period, so the
 *   chart is usable with a mouse, touch or keyboard.
 *
 * Pure SVG, no chart library.
 */

export type SupplyDemandSeries = {
  required: Array<number | null>;
  supply: Array<number | null>;
  hiringNeed?: Array<number | null>;
  productive?: Array<number | null>;
};

type Props = {
  /** Weeks by their first day. */
  periods: string[];
  series: SupplyDemandSeries;
  dateMode?: "day" | "week" | "month";
  height?: number;
  title?: string;
  /** Rename the two main lines (e.g. total vs productive demand). */
  labels?: { required?: string; supply?: string };
  /** Hide the shortfall band and hiring-need strip (for demand-only charts). */
  demandOnly?: boolean;
  /** Extra per-period figures shown in the hover read-out only (e.g. service level). */
  extras?: Array<{ label: string; values: Array<number | null>; suffix?: string; digits?: number }>;
};

const PAD = { top: 16, right: 16, bottom: 28, left: 48 };
const STRIP = 44;

function fmt(v: number | null | undefined, digits = 1) {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return v.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function label(period: string, mode: Props["dateMode"]) {
  const d = new Date(`${period}T00:00:00`);
  if (Number.isNaN(d.getTime())) return period;
  if (mode === "month") return d.toLocaleDateString(undefined, { month: "short", year: "2-digit" });
  return d.toLocaleDateString(undefined, { day: "2-digit", month: "short" });
}

function niceMax(v: number) {
  if (v <= 0) return 1;
  const exp = 10 ** Math.floor(Math.log10(v));
  const f = v / exp;
  const step = f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10;
  return step * exp;
}

export default function SupplyDemandChart({
  periods, series, dateMode = "week", height = 300, title = "Required vs projected supply", labels, demandOnly = false, extras
}: Props) {
  const reqLabel = labels?.required ?? "Required FTE";
  const supLabel = labels?.supply ?? "Projected supply";
  const wrapRef = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(800);
  const [active, setActive] = useState<number | null>(null);
  const [spoken, setSpoken] = useState("");

  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const ro = new ResizeObserver((entries) => setWidth(Math.max(260, Math.floor(entries[0].contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const n = periods.length;
  const req = series.required;
  const sup = series.supply;
  const need = series.hiringNeed ?? req.map((r, i) => (r !== null && sup[i] !== null ? Math.max((r ?? 0) - (sup[i] ?? 0), 0) : null));
  const prod = series.productive;

  const { yMax, needMax } = useMemo(() => {
    const vals = [...req, ...sup, ...(prod ?? [])].filter((v): v is number => v !== null && Number.isFinite(v));
    const needs = need.filter((v): v is number => v !== null && Number.isFinite(v));
    return { yMax: niceMax(Math.max(...vals, 0) * 1.08), needMax: Math.max(...needs, 0) };
  }, [req, sup, prod, need]);

  if (!n) return <div className="forecast-muted">No data to chart yet.</div>;

  const plotW = width - PAD.left - PAD.right;
  const strip = demandOnly ? 0 : STRIP;
  const plotH = height - PAD.top - PAD.bottom - strip;
  const x = (i: number) => PAD.left + (n === 1 ? plotW / 2 : (i * plotW) / (n - 1));
  const y = (v: number) => PAD.top + plotH - (v / yMax) * plotH;
  const path = (vals: Array<number | null>) =>
    vals.reduce((acc, v, i) => (v === null || !Number.isFinite(v) ? acc : `${acc}${acc && vals[i - 1] !== null ? " L" : " M"} ${x(i).toFixed(1)} ${y(v).toFixed(1)}`), "").trim();

  const bands = demandOnly ? [] : shortfallBands(req, sup)
    .map((pts) => [...pts, ...[...pts].reverse().map((p) => ({ ...p, req: p.sup }))].map((p) => `${x(p.i).toFixed(1)},${y(p.req).toFixed(1)}`).join(" "));

  const steps = [5, 4, 2].find((k) => Number.isInteger(Math.round((yMax / k) * 1e6) / 1e6)) ?? 4;
  const ticks = Array.from({ length: steps + 1 }, (_, i) => (i * yMax) / steps);
  const labelEvery = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(plotW / 70))));
  // Every labelEvery-th period, plus the last one at the right edge (so the axis
  // ends on the last period); a regular label too close to it is dropped.
  const showLabel = (i: number) =>
    i === n - 1 || (i % labelEvery === 0 && (n - 1 - i) >= Math.max(1, labelEvery * 0.6));
  const stripTop = PAD.top + plotH + PAD.bottom;
  const barW = Math.max(2, Math.min(18, (plotW / Math.max(n, 1)) * 0.6));

  const pick = (clientX: number) => {
    const el = wrapRef.current;
    if (!el) return;
    // In the chart's own pixels: the page is zoomed, so screen pixels differ (lib/zoom).
    const rel = localPoint(el, clientX, 0).x - PAD.left;
    const i = n === 1 ? 0 : Math.round((rel / plotW) * (n - 1));
    setActive(Math.min(Math.max(i, 0), n - 1));
  };
  /** Supply minus requirement; no figure where either is missing. */
  const over = (i: number) => (sup[i] === null || req[i] === null ? null : sup[i] - req[i]);
  /** What a period reads out for the keyboard: its name, then each figure of the tip. */
  const readout = (i: number): Array<[string, string]> => [
    [`${label(periods[i], dateMode)}${dateMode === "week" ? " (week)" : ""}`, ""],
    [reqLabel, fmt(req[i])],
    ...(prod ? [["Productive required", fmt(prod[i])] as [string, string]] : []),
    [supLabel, fmt(sup[i])],
    ...(demandOnly ? [] : [["Over / under", fmt(over(i))], ["Hiring need", fmt(need[i])]] as Array<[string, string]>),
    ...(extras ?? []).map((ex): [string, string] => [ex.label, `${fmt(ex.values[i], ex.digits ?? 1)}${ex.values[i] !== null && ex.values[i] !== undefined ? ex.suffix ?? "" : ""}`])
  ];
  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
      e.preventDefault();
      const step = e.key === "ArrowRight" ? 1 : -1;
      const next = active === null ? (step > 0 ? 0 : n - 1) : Math.min(Math.max(active + step, 0), n - 1);
      setActive(next);
      setSpoken(readout(next).map(([name, value]) => (value ? `${name} ${value}` : name)).join(", "));
    } else if (e.key === "Escape") setActive(null);
  };

  const shortPeriods = need.filter((v) => (v ?? 0) > 0.01).length;
  const peak = Math.max(...need.map((v) => v ?? 0), 0);
  const summary = demandOnly
    ? `${title}. ${n} periods. Use left and right arrow keys to read each period.`
    : `${title}. ${n} periods. ${shortPeriods ? `Short in ${shortPeriods} periods, peak hiring need ${fmt(peak)} FTE.` : "Supply covers the requirement in every period."} Use left and right arrow keys to read each period.`;
  const a = active;
  const tipLeft = a === null ? 0 : Math.min(Math.max(x(a) + 12, 8), width - 220);

  return (
    <div className="sd-chart">
      <div className="sd-legend" aria-hidden="true">
        <span><i className="sd-swatch sd-required" /> {reqLabel}</span>
        <span><i className="sd-swatch sd-supply" /> {supLabel}</span>
        {prod ? <span><i className="sd-swatch sd-productive" /> Productive required</span> : null}
        {demandOnly ? null : <span><i className="sd-swatch sd-short" /> Shortfall</span>}
        {demandOnly ? null : <span><i className="sd-swatch sd-need" /> Hiring need</span>}
      </div>
      <div
        ref={wrapRef}
        className="sd-plot"
        tabIndex={0}
        role="img"
        aria-label={summary}
        onPointerMove={(e: PointerEvent<HTMLDivElement>) => pick(e.clientX)}
        onPointerDown={(e: PointerEvent<HTMLDivElement>) => pick(e.clientX)}
        onPointerLeave={() => setActive(null)}
        onKeyDown={onKey}
        onBlur={() => setActive(null)}
      >
        <svg width={width} height={height} aria-hidden="true">
          {ticks.map((t) => (
            <g key={t}>
              <line className="sd-grid" x1={PAD.left} x2={width - PAD.right} y1={y(t)} y2={y(t)} />
              <text className="sd-axis" x={PAD.left - 8} y={y(t) + 4} textAnchor="end">{fmt(t, 0)}</text>
            </g>
          ))}
          {bands.map((pts) => <polygon key={pts} className="sd-band" points={pts} />)}
          {prod ? <path className="sd-line sd-productive" d={path(prod)} /> : null}
          <path className="sd-line sd-required" d={path(req)} />
          <path className="sd-line sd-supply" d={path(sup)} />
          {periods.map((p, i) => (showLabel(i) ? (
            <text key={p} className="sd-axis" x={x(i)} y={PAD.top + plotH + 18}
              textAnchor={n > 1 && i === 0 ? "start" : n > 1 && i === n - 1 ? "end" : "middle"}>{label(p, dateMode)}</text>
          ) : null))}
          {demandOnly ? null : <text className="sd-axis sd-strip-label" x={PAD.left - 8} y={stripTop + 12} textAnchor="end">Hire</text>}
          {demandOnly ? null : <line className="sd-grid" x1={PAD.left} x2={width - PAD.right} y1={stripTop + STRIP - 4} y2={stripTop + STRIP - 4} />}
          {demandOnly ? null : need.map((v, i) => {
            const h = needMax > 0 && v ? ((v as number) / needMax) * (STRIP - 8) : 0;
            return h > 0 ? <rect key={periods[i]} className="sd-need-bar" x={x(i) - barW / 2} y={stripTop + STRIP - 4 - h} width={barW} height={h} rx={2} /> : null;
          })}
          {a !== null ? (
            <g>
              <line className="sd-cursor" x1={x(a)} x2={x(a)} y1={PAD.top} y2={demandOnly ? PAD.top + plotH : stripTop + STRIP - 4} />
              {req[a] !== null ? <circle className="sd-dot sd-required" cx={x(a)} cy={y(req[a] ?? 0)} r={4} /> : null}
              {sup[a] !== null ? <circle className="sd-dot sd-supply" cx={x(a)} cy={y(sup[a] ?? 0)} r={4} /> : null}
            </g>
          ) : null}
        </svg>
        {a !== null ? (
          <div className="sd-tip" style={{ left: tipLeft, top: PAD.top }}>
            {readout(a).map(([name, value], i) => (i === 0 ? <strong key={name}>{name}</strong> : (
              <div key={name} className={name === "Over / under" && over(a) !== null ? ((over(a) ?? 0) < 0 ? "neg" : "pos") : undefined}>
                <span>{name}</span><b>{value}</b>
              </div>
            )))}
          </div>
        ) : null}
      </div>
      {/* Outside the role="img" plot, whose content screen readers skip. Filled by the arrow keys only. */}
      <div className="visually-hidden" aria-live="polite">{spoken}</div>
    </div>
  );
}
