"use client";

import Link from "next/link";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import DataTable from "../_components/DataTable";
import { apiPost } from "../../lib/api";
import { currencySymbol, fmtMoney, type PlanCost, type RollupCost } from "../../lib/money";

/**
 * Cost section of the plan page (planners and admins of the plan's business area only;
 * the API sends no cost to anyone else). Shows the plan's cost rows in its own currency
 * and opens the "close the gap" comparison, which is analysis only.
 */

type GapOption = {
  key: string;
  label: string;
  available: boolean;
  reason?: string;
  cost: number | null;
  cost_reporting: number | null;
  fte_weeks_covered: number;
  fte_weeks_uncovered: number;
  cost_per_fte_week: number | null;
  weeks_not_covered: string[];
  weeks_not_covered_count: number;
  detail: Record<string, any>;
};

type GapResult = {
  status: "ok" | "no_gap" | "not_configured" | "no_data";
  reason?: string;
  currency?: string;
  reporting_currency?: string;
  fx_to_reporting?: number | null;
  from_week?: string;
  gap_fte_weeks?: number;
  weeks_short?: number;
  options?: GapOption[];
  cheapest_per_fte_week?: string | null;
  training_weeks?: number;
  nesting_weeks?: number;
};

const DATE_KEY = /^\d{4}-\d{2}-\d{2}$/;

function moneyRows(rows: Array<Record<string, any>>, symbol: string) {
  return rows.map((row) => {
    const out: Record<string, any> = { metric: `${row.metric} (${symbol})` };
    Object.entries(row).forEach(([k, v]) => {
      if (DATE_KEY.test(k)) out[k] = typeof v === "number" ? Math.round(v) : null;
    });
    return out;
  });
}

function fmtWeek(iso?: string) {
  if (!iso) return "";
  const d = new Date(`${iso}T00:00:00`);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString(undefined, { day: "2-digit", month: "short", year: "numeric" });
}

export default function PlanCostCard({
  planId, businessArea, cost, rollupCost, filterRows, dateMode
}: {
  planId: number;
  businessArea: string;
  cost: PlanCost | null;
  rollupCost: RollupCost | null;
  filterRows: (rows: Array<Record<string, any>>) => Array<Record<string, any>>;
  dateMode: "day" | "month";
}) {
  const [gapOpen, setGapOpen] = useState(false);
  if (rollupCost) {
    const cur = rollupCost.currency || "GBP";
    return (
      <section className="plan-upper-card plan-cost-card" aria-labelledby="plan-cost-title">
        <div className="plan-tab-title plan-summary-head">
          <h3 id="plan-cost-title">Cost <span className="badge">{cur} · reporting currency</span></h3>
          <span className="forecast-muted">Total: <strong>{fmtMoney(rollupCost.total, cur)}</strong></span>
        </div>
        {rollupCost.plans_without_cost.length ? (
          <p className="forecast-muted plan-readonly-note" role="note">
            Not included (no cost settings or conversion rate): {rollupCost.plans_without_cost.join(", ")}.
          </p>
        ) : null}
        <DataTable data={filterRows(moneyRows(rollupCost.rows, currencySymbol(cur)))} dateMode={dateMode} emptyLabel="No costs yet." />
      </section>
    );
  }
  if (!cost) return null;
  const sym = cost.symbol || currencySymbol(cost.currency);
  return (
    <section className="plan-upper-card plan-cost-card" aria-labelledby="plan-cost-title">
      <div className="plan-tab-title plan-summary-head">
        <h3 id="plan-cost-title">
          Cost <span className="badge">{cost.currency}</span>
        </h3>
        {cost.configured ? (
          <div className="hub-chips">
            <span className="hub-chip" title="Supply + overtime + hiring over the plan">
              Total cost <strong>{fmtMoney(cost.totals["Total Cost"], cost.currency)}</strong>
            </span>
            <span className="hub-chip" title="What the shortfall would cost at the loaded cost per FTE">
              Cost of FTE gap <strong>{fmtMoney(cost.totals["Cost of FTE Gap"], cost.currency)}</strong>
            </span>
            {cost.currency !== cost.reporting_currency ? (
              <span className="hub-chip" title="Conversion rate set by a tenant administrator">
                {cost.fx_to_reporting
                  ? `≈ ${fmtMoney((cost.totals["Total Cost"] ?? 0) * cost.fx_to_reporting, cost.reporting_currency)}`
                  : `No ${cost.currency}→${cost.reporting_currency} rate`}
              </span>
            ) : null}
            <button type="button" className="btn btn-primary" onClick={() => setGapOpen(true)}>
              Close the gap: compare costs
            </button>
          </div>
        ) : null}
      </div>
      {cost.configured ? (
        <>
          <p className="forecast-muted" style={{ margin: "0 0 8px" }}>
            Visible to planners and admins only. Supply, overtime and hiring are summed by day, so day, week and month agree.
          </p>
          <DataTable data={filterRows(moneyRows(cost.rows, sym))} dateMode={dateMode} emptyLabel="No costs yet." rowTrend />
        </>
      ) : (
        <p className="plan-message" role="note">
          No cost settings apply to this plan yet, so the cost rows are empty. A tenant administrator (organisation or site) or a
          planner in {businessArea || "this business area"} can add a loaded cost per FTE in{" "}
          <Link className="link-button" href="/settings#settings-cost">Settings › Cost</Link>.
        </p>
      )}
      {gapOpen ? <CloseGapModal planId={planId} onClose={() => setGapOpen(false)} /> : null}
    </section>
  );
}

function CloseGapModal({ planId, onClose }: { planId: number; onClose: () => void }) {
  const [tw, setTw] = useState(4);
  const [nw, setNw] = useState(2);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [res, setRes] = useState<GapResult | null>(null);
  const closeRef = useRef<HTMLButtonElement>(null);

  const run = async (training = tw, nesting = nw) => {
    setBusy(true);
    setError(null);
    try {
      setRes(await apiPost<GapResult>("/api/planning/plan/close-gap", {
        plan_id: planId, params: { training_weeks: training, nesting_weeks: nesting }
      }));
    } catch (e: any) {
      setError(e?.message || "Could not compare the options.");
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => {
    closeRef.current?.focus();
    void run(4, 2);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [planId]);

  const cur = res?.currency || "GBP";
  const rep = res?.reporting_currency || cur;
  const options = useMemo(() => res?.options ?? [], [res]);
  const rows: Array<[string, (o: GapOption) => ReactNode]> = [
    [`Cost (${cur})`, (o) => (o.available ? fmtMoney(o.cost, cur) : "—")],
    ...(rep !== cur ? [[`Cost (${rep})`, (o: GapOption) => (o.available ? fmtMoney(o.cost_reporting, rep) : "—")] as [string, (o: GapOption) => ReactNode]] : []),
    ["FTE-weeks covered", (o) => (o.available ? o.fte_weeks_covered.toLocaleString() : "—")],
    ["FTE-weeks not covered", (o) => (o.available ? o.fte_weeks_uncovered.toLocaleString() : "—")],
    ["Cost per FTE-week", (o) => (o.available ? fmtMoney(o.cost_per_fte_week, cur) : "—")],
    ["Weeks not fully covered in time", (o) => (o.available ? (
      o.weeks_not_covered_count ? <span title={o.weeks_not_covered.map(fmtWeek).join(", ")}>{o.weeks_not_covered_count} (from {fmtWeek(o.weeks_not_covered[0])})</span> : "0"
    ) : "—")],
    ["How", (o) => <OptionDetail o={o} currency={cur} />]
  ];

  return (
    <div className="ws-modal-backdrop">
      <div className="ws-modal ws-modal-xl" role="dialog" aria-modal="true" aria-labelledby="gap-title"
        onKeyDown={(e) => { if (e.key === "Escape") onClose(); }}>
        <div className="ws-modal-header">
          <h3 id="gap-title">Close the gap: hiring vs overtime vs agency</h3>
          <button ref={closeRef} type="button" className="btn btn-light closeOptions" aria-label="Close" onClick={onClose}>
            <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
              <line x1="2" y1="2" x2="14" y2="14" stroke="white" strokeWidth="2" />
              <line x1="14" y1="2" x2="2" y2="14" stroke="white" strokeWidth="2" />
            </svg>
          </button>
        </div>
        <div className="ws-modal-body plan-compare">
          <p className="forecast-muted pcmp-note" role="note">
            Analysis only: nothing is saved and the plan&apos;s approval status does not change. Uses the plan of record (not your
            What-If), from this week on. Hiring uses the hiring solver&apos;s classes, so gaps nearer than the training + nesting
            lead time cannot be covered by hiring.
          </p>
          <div className="hub-actions" style={{ marginBottom: 10, alignItems: "flex-end" }}>
            <label>
              <span className="label">Training weeks</span>
              <input className="input" type="number" min={0} max={52} value={tw} onChange={(e) => setTw(Math.max(0, Math.min(52, Number(e.target.value) || 0)))} />
            </label>
            <label>
              <span className="label">Nesting weeks</span>
              <input className="input" type="number" min={0} max={52} value={nw} onChange={(e) => setNw(Math.max(0, Math.min(52, Number(e.target.value) || 0)))} />
            </label>
            <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void run()}>
              {busy ? "Comparing…" : "Compare"}
            </button>
          </div>
          {error ? <div className="plan-message" role="alert">{error}</div> : null}
          {res && res.status !== "ok" ? <div className="plan-message" role="status">{res.reason}</div> : null}
          {res?.status === "ok" ? (
            <>
              <p style={{ margin: "0 0 8px" }} role="status">
                Shortfall from the week of {fmtWeek(res.from_week)}: <strong>{res.gap_fte_weeks?.toLocaleString()} FTE-weeks</strong> across{" "}
                <strong>{res.weeks_short}</strong> week{res.weeks_short === 1 ? "" : "s"}.
              </p>
              <div className="pcmp-scroll" tabIndex={0} aria-label="Cost of closing the gap by option">
                <table className="table pcmp-table">
                  <thead>
                    <tr>
                      <th scope="col" className="pcmp-sticky">Option</th>
                      {options.map((o) => (
                        <th key={o.key} scope="col">
                          {o.label}
                          {res.cheapest_per_fte_week === o.key ? <div className="scn-delta pos">Lowest cost per FTE-week</div> : null}
                          {!o.available ? <div className="scn-delta neg">{o.reason}</div> : null}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map(([label, cell]) => (
                      <tr key={label}>
                        <th scope="row" className="pcmp-sticky pcmp-metric">{label}</th>
                        {options.map((o) => <td key={o.key} style={label === "How" ? { whiteSpace: "normal", textAlign: "left", verticalAlign: "top", minWidth: 220, maxWidth: 280, width: 260 } : undefined}>{cell(o)}</td>)}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          ) : null}
        </div>
        <div className="ws-modal-footer">
          <button type="button" className="btn btn-primary" onClick={onClose}>Close</button>
        </div>
      </div>
    </div>
  );
}

function OptionDetail({ o, currency }: { o: GapOption; currency: string }) {
  const d = o.detail || {};
  if (!o.available) return <span className="forecast-muted">{o.reason}</span>;
  if (o.key === "hiring") {
    return (
      <span className="forecast-muted">
        {d.new_hires ?? 0} new hire{d.new_hires === 1 ? "" : "s"}
        {d.expected_graduates != null && d.expected_graduates !== d.new_hires ? ` (${d.expected_graduates} expected to reach production)` : ""} in {(d.classes ?? []).length} class{(d.classes ?? []).length === 1 ? "" : "es"}
        {(d.classes ?? []).length ? ` (first starts ${fmtWeek(d.classes[0].start_week)})` : ""}: hiring {fmtMoney(d.one_off_hiring_cost, currency)},
        training + nesting pay {fmtMoney(d.training_and_nesting_salary, currency)}, pay in production {fmtMoney(d.salary_in_production, currency)}.
      </span>
    );
  }
  if (o.key === "overtime") {
    return <span className="forecast-muted">{(d.hours ?? 0).toLocaleString()} h at {fmtMoney(d.hourly_rate, currency, 2)}/h, capped at {d.max_overtime_pct}% of contracted hours{d.planned_overtime_hours ? `, less ${Number(d.planned_overtime_hours).toLocaleString()} h already planned` : ""}.</span>;
  }
  if (o.key === "agency") {
    return <span className="forecast-muted">{(d.hours ?? 0).toLocaleString()} h at {fmtMoney(d.hourly_rate, currency, 2)}/h{d.lead_weeks ? `, from ${d.lead_weeks} weeks out` : ""}.</span>;
  }
  const parts = d.parts || {};
  return (
    <span className="forecast-muted">
      {Object.entries(parts)
        .filter(([, v]: [string, any]) => (v?.fte_weeks ?? 0) > 0)
        .map(([k, v]: [string, any]) => `${k}: ${v.fte_weeks} FTE-weeks, ${fmtMoney(v.cost, currency)}`)
        .join("; ") || "Nothing to add."}
    </span>
  );
}
