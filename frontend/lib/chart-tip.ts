import type { MouseEvent, ReactNode } from "react";
import { localPoint } from "./zoom";

/** Number format and hover tooltip position shared by BarChart and LineChart. */
export function formatValue(value: number) {
  if (!Number.isFinite(value)) return "0";
  return value.toLocaleString(undefined, { maximumFractionDigits: 2 });
}

export type Tip = { x: number; y: number; content: ReactNode } | null;

const TIP_OFFSET = 12;
const TIP_MAX_WIDTH = 260;
const TIP_ESTIMATED_HEIGHT = 90;
const TIP_EDGE_GAP = 8;

function clamp(value: number, min: number, max: number) {
  return Math.min(Math.max(value, min), Math.max(min, max));
}

export function getTipPosition(e: MouseEvent<SVGElement>) {
  const chartEl = e.currentTarget.closest(".forecast-chart");
  if (!chartEl) return { x: TIP_EDGE_GAP, y: TIP_EDGE_GAP };
  // In the chart's own CSS pixels: the page is zoomed, so screen pixels differ (lib/zoom).
  const { x: localX, y: localY, ...rect } = localPoint(chartEl, e.clientX, e.clientY);
  const preferredX = localX + TIP_OFFSET;
  const preferredY = localY + TIP_OFFSET;
  const x =
    preferredX + TIP_MAX_WIDTH > rect.width - TIP_EDGE_GAP
      ? localX - TIP_MAX_WIDTH - TIP_OFFSET
      : preferredX;
  const y =
    preferredY + TIP_ESTIMATED_HEIGHT > rect.height - TIP_EDGE_GAP
      ? localY - TIP_ESTIMATED_HEIGHT - TIP_OFFSET
      : preferredY;

  return {
    x: clamp(x, TIP_EDGE_GAP, rect.width - TIP_MAX_WIDTH - TIP_EDGE_GAP),
    y: clamp(y, TIP_EDGE_GAP, rect.height - TIP_ESTIMATED_HEIGHT - TIP_EDGE_GAP),
  };
}
