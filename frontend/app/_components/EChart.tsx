"use client";

import { useEffect, useRef, useState } from "react";
import type { EChartsCoreOption, ECharts } from "echarts/core";
import { downloadCsv } from "../../lib/csv";
import { withOwn } from "../../lib/with-own";
import { localPoint, zoomOf } from "../../lib/zoom";

/**
 * Apache ECharts wrapper (self-hosted, tree-shaken: no CDN, works under the CSP).
 *
 * - Follows the light/dark theme (re-renders when html[data-theme] changes).
 * - ECharts' aria module describes the chart for screen readers.
 * - Every chart has PNG and CSV export; onSelect powers cross-filtering.
 */

type Props = {
  option: EChartsCoreOption;
  height?: number;
  title?: string;
  /** Rows exported by the CSV button (defaults to nothing => button hidden). */
  csv?: { filename: string; rows: Array<Record<string, unknown>> };
  /** Called with the clicked category/series name (cross-filter, drill-through). */
  onSelect?: (name: string, params: { seriesName?: string; dataIndex?: number; data?: unknown }) => void;
};

let loader: Promise<typeof import("echarts/core")> | null = null;
function loadEcharts() {
  if (!loader) {
    loader = (async () => {
      const core = await import("echarts/core");
      const charts = await import("echarts/charts");
      const comps = await import("echarts/components");
      const renderers = await import("echarts/renderers");
      core.use([
        charts.LineChart, charts.BarChart, charts.PieChart, charts.FunnelChart,
        comps.GridComponent, comps.TooltipComponent, comps.LegendComponent, comps.AriaComponent,
        renderers.CanvasRenderer
      ]);
      return core;
    })();
    // A chunk that did not load (network blip, new deployment) is asked for again by the next chart.
    loader.catch(() => { loader = null; });
  }
  return loader;
}

function themeColors() {
  const css = getComputedStyle(document.documentElement);
  const v = (name: string, fallback: string) => css.getPropertyValue(name).trim() || fallback;
  return {
    text: v("--text", "#0f172a"),
    muted: v("--muted", "#647488"),
    grid: v("--chart-grid", "#e7ecf4"),
    panel: v("--panel", "#ffffff"),
    palette: [v("--chart-supply", "#2563eb"), v("--chart-required", "#ea580c"), v("--chart-productive", "#7c3aed"),
      "#0d9488", "#db2777", "#ca8a04", "#4f46e5", "#16a34a"]
  };
}

/** Number of categories on a category x-axis (for the browser hover check, RC8-1). */
function categoryCount(option: EChartsCoreOption): number | undefined {
  const ax = (option as { xAxis?: unknown }).xAxis;
  const first = (Array.isArray(ax) ? ax[0] : ax) as { type?: string; data?: unknown[] } | undefined;
  return first && first.type === "category" && Array.isArray(first.data) ? first.data.length : undefined;
}

export default function EChart({ option, height = 300, title, csv, onSelect }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const chart = useRef<ECharts | null>(null);
  const [themeTick, setThemeTick] = useState(0);
  const selectRef = useRef(onSelect);
  selectRef.current = onSelect;

  useEffect(() => {
    const obs = new MutationObserver(() => setThemeTick((t) => t + 1));
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => obs.disconnect();
  }, []);

  // The page is drawn with CSS zoom, so the browser's offsetX/offsetY (which
  // ECharts reads for hover and clicks) are in screen pixels while the chart
  // draws in CSS pixels: the tooltip picked a point left of the mouse. Before
  // ECharts sees an event, replace them with the position in CSS pixels.
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const fix = (e: Event) => {
      const me = e as MouseEvent;
      if (typeof me.clientX !== "number" || Math.abs(zoomOf(el) - 1) < 0.001) return;
      const pt = localPoint(el, me.clientX, me.clientY);
      for (const [k, v] of [["offsetX", pt.x], ["offsetY", pt.y], ["layerX", pt.x], ["layerY", pt.y]] as const) {
        Object.defineProperty(me, k, { value: v, configurable: true });
      }
    };
    const kinds = ["pointermove", "pointerdown", "pointerup", "pointerout", "mousemove", "mousedown", "mouseup",
      "mouseout", "click", "dblclick", "contextmenu", "wheel", "mousewheel"];
    kinds.forEach((k) => el.addEventListener(k, fix, true));
    return () => kinds.forEach((k) => el.removeEventListener(k, fix, true));
  }, []);

  useEffect(() => {
    let disposed = false;
    let ro: ResizeObserver | null = null;
    void loadEcharts().then((echarts) => {
      if (disposed || !ref.current) return;
      chart.current?.dispose();
      const c = echarts.init(ref.current, undefined, { renderer: "canvas" });
      chart.current = c;
      const t = themeColors();
      c.setOption({
        color: t.palette,
        backgroundColor: "transparent",
        textStyle: { color: t.text, fontFamily: "Inter Variable, Inter, system-ui, sans-serif" },
        aria: { enabled: true, decal: { show: false } },
        ...option,
        tooltip: { backgroundColor: t.panel, borderColor: t.grid, textStyle: { color: t.text }, ...(option.tooltip as object | undefined) },
        legend: { textStyle: { color: t.muted }, ...(option.legend as object | undefined) }
      }, true);
      // Axis colours follow the theme unless the option set them.
      const axisStyle = { axisLine: { lineStyle: { color: t.grid } }, axisLabel: { show: true, color: t.muted }, splitLine: { lineStyle: { color: t.grid } } };
      const opt = c.getOption() as { xAxis?: unknown[]; yAxis?: unknown[] };
      const styled = (axes: unknown[] | undefined, own: unknown) => (axes ?? []).map((_axis, i) => withOwn(axisStyle, Array.isArray(own) ? own[i] : own));
      if (opt.xAxis?.length) c.setOption({ xAxis: styled(opt.xAxis, option.xAxis), yAxis: styled(opt.yAxis, option.yAxis) });
      c.on("click", (params: any) => {
        const name = String(params?.name ?? "");
        if (name && selectRef.current) selectRef.current(name, { seriesName: params?.seriesName, dataIndex: params?.dataIndex, data: params?.data });
      });
      ro = new ResizeObserver(() => c.resize());
      ro.observe(ref.current);
    }).catch(() => undefined);   // no chart this time; the page's figures and CSV still work
    return () => {
      disposed = true;
      ro?.disconnect();
      chart.current?.dispose();
      chart.current = null;
    };
  }, [option, themeTick]);

  const exportPng = () => {
    const url = chart.current?.getDataURL({ type: "png", pixelRatio: 2, backgroundColor: themeColors().panel });
    if (!url) return;
    const a = document.createElement("a");
    a.href = url;
    a.download = `${(title || "chart").toLowerCase().replace(/[^a-z0-9]+/g, "_")}.png`;
    a.click();
  };

  return (
    <figure className="echart">
      {title || csv ? (
        <figcaption className="echart-head">
          {title ? <span className="echart-title">{title}</span> : <span />}
          <span className="echart-actions">
            <button type="button" className="btn btn-light btn-xs" onClick={exportPng} aria-label={`Download ${title || "chart"} as PNG`}>PNG</button>
            {csv ? (
              <button type="button" className="btn btn-light btn-xs" onClick={() => downloadCsv(csv.filename, csv.rows)}
                aria-label={`Download ${title || "chart"} data as CSV`}>CSV</button>
            ) : null}
          </span>
        </figcaption>
      ) : null}
      <div ref={ref} className={`echart-canvas${onSelect ? " echart-clickable" : ""}`} style={{ height }}
        data-categories={categoryCount(option)} />
    </figure>
  );
}
