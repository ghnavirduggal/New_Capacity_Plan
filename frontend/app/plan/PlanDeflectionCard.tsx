"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { apiGet } from "../../lib/api";
import { fmtMoney } from "../../lib/money";

/**
 * "Deflection saves 12.4 FTE / £xx" on the plan page: the plan of record over the next
 * 12 months of the plan (from this week). Shown only when an automation / self-service
 * initiative applies to the plan; the money only for planners and admins of its business
 * area (the API sends no cost to anyone else). Read-only.
 */

type Summary = {
  active: boolean;
  cost_visible: boolean;
  from: string;
  to: string;
  weeks?: number;
  avg_fte_saved?: number;
  peak_fte_saved?: number;
  deflected?: number;
  deflected_label?: string;
  shifted_in?: number | null;
  cost_saved?: number;
  currency?: string;
  initiatives: Array<{
    id: string; name: string; channel: string; target_pct: number; start_date: string; end_date: string | null;
    role: "deflects" | "shifts in"; shift_channel: string; shift_pct: number; rate_today_pct: number;
  }>;
};

const num = (v: number | null | undefined, digits = 1) =>
  v === null || v === undefined || !Number.isFinite(v) ? "—" : v.toLocaleString(undefined, { maximumFractionDigits: digits });

export default function PlanDeflectionCard({ planId, refreshKey }: { planId: number; refreshKey?: unknown }) {
  const [data, setData] = useState<Summary | null>(null);

  useEffect(() => {
    if (!planId) return;
    // refreshKey is the plan's summary rows: wait for the calculation instead of asking
    // once before it and once after.
    if (Array.isArray(refreshKey) && !refreshKey.length) return;
    let live = true;
    apiGet<Summary>(`/api/planning/plan/deflection?plan_id=${planId}`)
      .then((res) => { if (live) setData(res); })
      .catch(() => { if (live) setData(null); });
    return () => { live = false; };
  }, [planId, refreshKey]);

  if (!data?.active) return null;
  const saved = data.avg_fte_saved ?? 0;
  const adds = saved < 0;
  const weeks = data.weeks ?? 0;
  // B4-2: the horizon is the plan's remaining weeks (at most 52), and the deflected total of
  // an FTE-based plan is a sum of weekly FTE, i.e. FTE-weeks.
  const deflLabel = (data.deflected_label ?? "").includes("FTE")
    ? "FTE-weeks deflected"
    : (data.deflected_label?.replace(" (#)", "") ?? "Deflected");
  return (
    <section className="plan-upper-card plan-deflection-card" aria-labelledby="plan-deflection-title">
      <div className="plan-deflection-head">
        <h3 id="plan-deflection-title">Automation &amp; deflection</h3>
        <p className="plan-deflection-headline">
          {adds ? "Channel shift adds " : "Deflection saves "}
          <strong>{num(Math.abs(saved))} FTE</strong> a week on average
          {data.cost_visible && data.cost_saved !== undefined ? (
            <>, <strong>{fmtMoney(Math.abs(data.cost_saved), data.currency)}</strong> in total,</>
          ) : null}{" "}
          over the next {weeks} week{weeks === 1 ? "" : "s"} of this plan (to its end, at most 12 months)
        </p>
      </div>
      <div className="hub-chips">
        <span className="hub-chip" title="Average FTE saved per week (plan of record, from this week)">
          Average <strong>{num(saved)} FTE</strong>
        </span>
        <span className="hub-chip" title="Largest weekly saving">
          Peak <strong>{num(data.peak_fte_saved)} FTE</strong>
        </span>
        <span className="hub-chip" title={`${data.deflected_label ?? "Deflected"}: total over the ${weeks} weeks`}>
          {deflLabel} <strong>{num(data.deflected, 0)}</strong>
        </span>
        {data.shifted_in ? (
          <span className="hub-chip" title="Contacts moved into this plan by another channel's deflection">
            Shifted in <strong>{num(data.shifted_in, 0)}</strong>
          </span>
        ) : null}
      </div>
      <ul className="plan-deflection-list">
        {data.initiatives.map((i) => (
          <li key={i.id}>
            <strong>{i.name}</strong>{" "}
            {i.role === "deflects"
              ? `deflects ${num(i.target_pct)}% of ${i.channel} from ${i.start_date}${i.end_date ? ` to ${i.end_date}` : ""} (${num(i.rate_today_pct)}% this week)`
              : `moves ${num(i.shift_pct)}% of the ${i.channel} contacts it deflects into ${i.shift_channel}`}
          </li>
        ))}
      </ul>
      <p className="forecast-muted" style={{ margin: 0 }}>
        Plan of record (your what-if is not included). FTE saved = requirement without the initiatives − requirement now;
        see the Forecast &amp; Workload rows. Initiatives are managed in{" "}
        <Link className="link-button" href="/settings#settings-deflection">Settings › Automation &amp; deflection</Link>.
      </p>
    </section>
  );
}
