"use client";

import { useEffect, useState, type ReactNode } from "react";
import Modal from "../_components/Modal";
import { apiPost } from "../../lib/api";
import { addDaysIso } from "../../lib/dates";
import { fmtMoney } from "../../lib/money";

/**
 * "Close the gap" (plan page, planners and admins of the plan's business area): the cost of
 * covering the plan's shortfall from this week on, four ways. Analysis only. The plan's cost
 * rows themselves are on Operational Dashboard › Cost.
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
  /** Weeks with no salary price: the nearest priced week's is used. */
  salary_filled_weeks?: string[];
  cheapest_per_fte_week?: string | null;
  /** False when no agency rate is set (a captive operation): agency is not offered. */
  agency_offered?: boolean;
  training_weeks?: number;
  nesting_weeks?: number;
};

function fmtWeek(iso?: string) {
  if (!iso) return "";
  const d = new Date(`${iso}T00:00:00`);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString(undefined, { day: "2-digit", month: "short", year: "numeric" });
}

/** "the week of 4 Jan 2027", or the first and last of several with their count. */
export function filledWeeks(weeks: string[]) {
  return weeks.length === 1 ? `the week of ${fmtWeek(weeks[0])}`
    : `${weeks.length} weeks between ${fmtWeek(weeks[0])} and ${fmtWeek(weeks[weeks.length - 1])}`;
}

export function CloseGapModal({ planId, weekShift, onClose }: { planId: number; weekShift: number; onClose: () => void }) {
  const fmt = (week?: string) => fmtWeek(week && addDaysIso(week, weekShift));      // a week by its first day
  // Filled from the first answer: 4 training weeks and the plan's Settings nesting weeks
  // (0 included; RB12-8: the dialog always sent 2).
  // null until the first answer: a rerun then omits them, so the server uses the plan's own
  // defaults (review on #134: an early rerun sent nesting 0).
  const [tw, setTw] = useState<number | null>(null);
  const [nw, setNw] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [res, setRes] = useState<GapResult | null>(null);

  const run = async (training: number | null = tw, nesting: number | null = nw) => {
    setBusy(true);
    setError(null);
    try {
      const params: Record<string, number> = {};
      if (training !== null) params.training_weeks = training;
      if (nesting !== null) params.nesting_weeks = nesting;
      const r = await apiPost<GapResult>("/api/planning/plan/close-gap", { plan_id: planId, params });
      setRes(r);
      if (typeof r?.training_weeks === "number") setTw(r.training_weeks);
      if (typeof r?.nesting_weeks === "number") setNw(r.nesting_weeks);
    } catch (e: any) {
      setError(e?.message || "Could not compare the options.");
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => {
    void run(null, null);     // the plan's own defaults
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [planId]);

  const cur = res?.currency || "GBP";
  const rep = res?.reporting_currency || cur;
  const options = res?.options ?? [];
  const rows: Array<[string, (o: GapOption) => ReactNode]> = [
    [`Cost (${cur})`, (o) => (o.available ? fmtMoney(o.cost, cur) : "—")],
    ...(rep !== cur ? [[`Cost (${rep})`, (o: GapOption) => (o.available ? fmtMoney(o.cost_reporting, rep) : "—")] as [string, (o: GapOption) => ReactNode]] : []),
    ["FTE-weeks covered", (o) => (o.available ? o.fte_weeks_covered.toLocaleString() : "—")],
    ["FTE-weeks not covered", (o) => (o.available ? o.fte_weeks_uncovered.toLocaleString() : "—")],
    ["Cost per FTE-week", (o) => (o.available ? fmtMoney(o.cost_per_fte_week, cur) : "—")],
    ["Weeks not fully covered in time", (o) => (o.available ? (
      o.weeks_not_covered_count ? <span title={o.weeks_not_covered.map(fmt).join(", ")}>{o.weeks_not_covered_count} (from {fmt(o.weeks_not_covered[0])})</span> : "0"
    ) : "—")],
    ["How", (o) => <OptionDetail o={o} currency={cur} />]
  ];

  return (
    <Modal className="ws-modal ws-modal-xl" labelledBy="gap-title" onClose={onClose}>
        <div className="ws-modal-header">
          <h3 id="gap-title">Close the gap: hiring vs overtime{res?.agency_offered ? " vs agency" : ""}</h3>
          <button type="button" className="btn btn-light closeOptions" data-autofocus aria-label="Close" onClick={onClose}>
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
              <input className="input" type="number" min={0} max={52} value={tw ?? ""} placeholder="4" disabled={busy} onChange={(e) => setTw(Math.max(0, Math.min(52, Number(e.target.value) || 0)))} />
            </label>
            <label>
              <span className="label">Nesting weeks</span>
              <input className="input" type="number" min={0} max={52} value={nw ?? ""} placeholder="Settings" disabled={busy} onChange={(e) => setNw(Math.max(0, Math.min(52, Number(e.target.value) || 0)))} />
            </label>
            <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void run()}>
              {busy ? "Comparing…" : "Compare"}
            </button>
          </div>
          {error ? <div className="plan-message plan-message--error" role="alert">{error}</div> : null}
          {res && res.status !== "ok" ? <div className="plan-message plan-message--info" role="status">{res.reason}</div> : null}
          {res?.status === "ok" ? (
            <>
              <p style={{ margin: "0 0 8px" }} role="status">
                Shortfall from the week of {fmt(res.from_week)}: <strong>{res.gap_fte_weeks?.toLocaleString()} FTE-weeks</strong> across{" "}
                <strong>{res.weeks_short}</strong> week{res.weeks_short === 1 ? "" : "s"}.
              </p>
              {res.salary_filled_weeks?.length ? (
                <p className="forecast-muted" style={{ margin: "0 0 8px" }}>
                  No salary cost is set for {filledWeeks(res.salary_filled_weeks.map((w) => addDaysIso(w, weekShift)))}: the nearest priced week&apos;s cost is used (Settings › Cost).
                </p>
              ) : null}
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
    </Modal>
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
        {(d.classes ?? []).length ? ` (first starts ${fmtWeek(d.classes[0].start_date || d.classes[0].start_week)})` : ""}: hiring {fmtMoney(d.one_off_hiring_cost, currency)},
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
