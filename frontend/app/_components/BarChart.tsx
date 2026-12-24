"use client";

import { useMemo, useState, type MouseEvent } from "react";
import { formatValue, getTipPosition, type Tip } from "../../lib/chart-tip";

type BarSeries = { name: string; values: number[]; color?: string };
type BarChartData = { labels: string[]; series: BarSeries[] };

type BarChartProps = {
  data?: BarChartData | null;
  height?: number;
  stacked?: boolean;
  className?: string;
  valueFormatter?: (value: number, label?: string, series?: string) => string;
};

const COLORS = ["#2563eb", "#f97316", "#16a34a", "#ef4444", "#7c3aed", "#0ea5e9"];

export default function BarChart({ data, height = 260, stacked = false, className, valueFormatter }: BarChartProps) {
  const [tip, setTip] = useState<Tip>(null);
  const chart = useMemo(() => {
    if (!data || !data.labels?.length || !data.series?.length) return null;
    const sum = (idx: number, keep: (v: number) => boolean) =>
      data.series.reduce((acc, s) => acc + (keep(s.values[idx] ?? 0) ? s.values[idx] ?? 0 : 0), 0);
    const totals = stacked ? data.labels.map((_label, idx) => sum(idx, () => true)) : [];
    // Negative values are drawn below the zero line (stacked: in a stack of their own).
    const all = stacked ? data.labels.flatMap((_l, idx) => [sum(idx, (v) => v > 0), sum(idx, (v) => v < 0)])
      : data.series.flatMap((s) => s.values.map((v) => v ?? 0));
    const minVal = Math.min(...all, 0);
    const maxVal = Math.max(...all, 0) || (minVal < 0 ? 0 : 1);
    return { totals, maxVal, span: maxVal - minVal };
  }, [data, stacked]);

  if (!data || !data.labels?.length || !data.series?.length || !chart) {
    return <div className="forecast-chart-placeholder" />;
  }

  const width = 760;
  const padding = 36;
  const step = data.labels.length > 0 ? (width - padding * 2) / data.labels.length : 1;
  const barWidth = Math.max(8, step * (stacked ? 0.7 : 0.8));
  const labelSkip = Math.max(1, Math.ceil(data.labels.length / 12));
  const plotH = height - padding * 2;
  const zeroY = padding + (chart.maxVal / chart.span) * plotH;
  const fmt = valueFormatter ?? ((value: number) => formatValue(value));

  return (
    <div className={`forecast-chart ${className ?? ""}`.trim()} style={{ position: "relative" }} onMouseLeave={() => setTip(null)}>
      <svg width="100%" height={height} viewBox={`0 0 ${width} ${height}`}>
        <line x1={padding} y1={zeroY} x2={width - padding} y2={zeroY} stroke="#e2e8f0" />
        <line x1={padding} y1={padding} x2={padding} y2={height - padding} stroke="#e2e8f0" />
        {data.labels.map((label, idx) =>
          idx % labelSkip === 0 ? (
            <text
              key={`${label}-${idx}`}
              x={padding + idx * step + step / 2}
              y={height - 8}
              fontSize="13"
              fill="#475569"
              textAnchor="middle"
            >
              {label}
            </text>
          ) : null
        )}
        {data.labels.map((label, idx) => {
          let up = 0;
          let down = 0;
          return data.series.map((series, sIdx) => {
            const value = series.values[idx] ?? 0;
            if (!stacked && value === 0) return null;
            const color = series.color || COLORS[sIdx % COLORS.length];
            const barHeight = (Math.abs(value) / chart.span) * plotH;
            const barX = padding + idx * step + (step - barWidth) / 2;
            const w = stacked ? barWidth : barWidth / data.series.length;
            const x = stacked ? barX : barX + sIdx * w;
            const y = value < 0 ? zeroY + down : zeroY - up - barHeight;
            if (stacked && value < 0) down += barHeight;
            else if (stacked) up += barHeight;
            const content = (
              <>
                <div className="chart-tip__title">{label}</div>
                <div className="chart-tip__row">
                  <span className="chart-tip__dot" style={{ background: color }} />
                  {series.name}: <strong>{fmt(value, label, series.name)}</strong>
                </div>
                {stacked ? <div className="chart-tip__delta">Total: {fmt(chart.totals[idx], label, "Total")}</div> : null}
              </>
            );
            const show = (e: MouseEvent<SVGElement>) => setTip({ ...getTipPosition(e), content });
            return (
              <rect key={`${label}-${series.name}`} x={x} y={y} width={w} height={barHeight} fill={color} onMouseEnter={show} onMouseMove={show} />
            );
          });
        })}
      </svg>
      {tip ? (
        <div className="chart-tip" style={{ position: "absolute", left: tip.x, top: tip.y }}>
          {tip.content}
        </div>
      ) : null}
      <div className="chart-legend">
        {data.series.map((series, idx) => (
          <span key={series.name} className="chart-legend-item">
            <span className="chart-legend-dot" style={{ background: series.color || COLORS[idx % COLORS.length] }} />
            {series.name}
          </span>
        ))}
      </div>
    </div>
  );
}
