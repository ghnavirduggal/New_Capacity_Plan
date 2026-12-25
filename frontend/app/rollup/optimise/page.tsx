"use client";

import { approvalLabel } from "../../../lib/approval";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import AppShell from "../../_components/AppShell";
import BarChart from "../../_components/BarChart";
import Modal from "../../_components/Modal";
import { useGlobalLoader } from "../../_components/GlobalLoader";
import { useToast } from "../../_components/ToastProvider";
import { apiGet, apiPost } from "../../../lib/api";
import { filledWeeks } from "../../plan/CloseGap";
import { addDaysIso, weekShift } from "../../../lib/dates";
import { downloadCsv } from "../../../lib/csv";
import { fmtMoney } from "../../../lib/money";

/**
 * Business-area cost optimiser: the cheapest mix of hiring, overtime, agency and
 * cross-skill lending across the current plans of one business area. Running it is
 * analysis only; Apply writes tentative classes (and optionally overtime) after the
 * planner confirms, which sends approved / submitted plans back to Draft.
 */

type LeverKey = "hiring" | "overtime" | "agency" | "lending";
type Week = {
  week: string; gap_fte: number; hires_fte: number; overtime_fte: number; overtime_hours: number; agency_fte: number;
  borrowed_fte: number; lent_fte: number; unmet_fte: number;
};
type OptClass = {
  start_week: string; start_date: string; production_week: string; starters: number; classes: number; class_sizes: number[];
  expected_graduates: number; cost: number;
};
type PlanOut = {
  plan_id: number; plan_name: string; sub_business_area: string; channel: string; site: string; currency: string;
  gap_fte_weeks: number; unmet_fte_weeks: number; cost: Record<string, number>; total_cost: number; classes: OptClass[];
  starters: number; overtime_hours: number; agency_fte_weeks: number; borrowed_fte_weeks: number; lent_fte_weeks: number;
  weeks: Week[]; approval_status: string; can_apply: boolean; training_weeks: number; nesting_weeks: number;
  group_label: string; version: string; salary_filled_weeks?: string[];
  baseline?: { cost: number | null; uncovered_fte_weeks: number | null; parts?: Record<string, { cost: number }> };
};
type Result = {
  status: string; reason?: string; currency: string; coverage_pct: number; from_week: string; run_id: string; week_start?: number;
  allow_cross_site_lending: boolean; loan_cost_per_fte_week: number;
  solver: { status: string; optimal: boolean; mip_gap: number | null; time_s: number; total_s?: number; note?: string | null };
  summary: {
    total_cost: number; cost_by_lever: Record<LeverKey, number>; fte_weeks_by_lever: Record<LeverKey, number>;
    gap_fte_weeks: number; unmet_fte_weeks: number; covered_pct: number; starters: number; classes: number;
    overtime_hours: number; agency_fte_weeks: number; lent_fte_weeks: number; unmet_mode: string;
    unmet_cost: number | null; unmet_penalty_per_fte_week: number | null;
  };
  plans: PlanOut[];
  loans: Array<{ from: string; to: string; fte_weeks_lent: number; effective_fte_weeks: number; peak_fte: number; weeks: Array<{ week: string }> }>;
  /** False when no plan has an agency rate (a captive operation): agency is left out of the page. */
  agency_offered?: boolean;
  unmet: Array<{ plan: string; from_week: string; to_week: string; weeks: string[]; fte_weeks: number; peak_fte: number; binding: string[] }>;
  comparison: {
    plan_by_plan_cost: number | null; plan_by_plan_uncovered_fte_weeks: number | null; optimiser_cost: number;
    optimiser_uncovered_fte_weeks: number; saving: number | null; saving_note: string | null; like_for_like: boolean;
    unmet_mode: string; optimiser_cost_incl_unmet?: number; plan_by_plan_cost_incl_unmet?: number; method: string;
  };
  excluded: Array<{ plan_name: string; excluded: string }>;
};
type PlanRow = { id: number; business_area: string; sub_business_area: string; channel: string; site: string };
type Applied = {
  plans: Array<{ plan_id: number; plan_name: string; classes_added: string[]; overtime_weeks_changed: string[]; status_before: string; status_after: string }>;
  not_applied: string[];
};

/** A number typed in a text box: kept as typed, clamped only when used. */
const clampNum = (raw: string, lo: number, hi: number, fallback: number) => {
  const v = Number(String(raw).trim());
  if (String(raw).trim() === "" || !Number.isFinite(v)) return fallback;
  return Math.min(hi, Math.max(lo, v));
};

const LEVERS: Array<{ key: LeverKey; label: string }> = [
  { key: "hiring", label: "Hiring" },
  { key: "overtime", label: "Overtime" },
  { key: "agency", label: "Agency" },
  { key: "lending", label: "Cross-skill lending" }
];
const num = (v: number | null | undefined, d = 1) =>
  v === null || v === undefined || !Number.isFinite(v) ? "—" : v.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
const fmtWeek = (iso: string) => {
  const d = new Date(`${iso}T00:00:00`);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "2-digit" });
};

function OptimiseView() {
  const router = useRouter();
  const params = useSearchParams();
  const { setLoading } = useGlobalLoader();
  const { notify } = useToast();
  const ba = params.get("ba") ?? "";
  const [bas, setBas] = useState<string[]>([]);
  const [plans, setPlans] = useState<PlanRow[]>([]);
  const [sba, setSba] = useState(params.get("sba") ?? "");
  const [channel, setChannel] = useState(params.get("channel") ?? "");
  const [site, setSite] = useState(params.get("site") ?? "");
  const [coverageText, setCoverageText] = useState("100");
  const [levers, setLevers] = useState<Record<LeverKey, boolean>>({ hiring: true, overtime: true, agency: true, lending: true });
  // Remembered for the business area across setting changes (which clear the result), so the
  // Agency chip does not come back between runs in a captive operation (RD9-5).
  const [agencyKnown, setAgencyKnown] = useState<boolean | null>(null);
  const [unmetMode, setUnmetMode] = useState<"cover_all" | "priced">("cover_all");
  const [penaltyText, setPenaltyText] = useState("2000");
  const [crossSite, setCrossSite] = useState(false);
  const [loanCostText, setLoanCostText] = useState("0");
  const [result, setResult] = useState<Result | null>(null);
  /** A week by its first day in this business area. */
  const week = (name: string) => fmtWeek(addDaysIso(name, weekShift(result?.week_start)));
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [applyOt, setApplyOt] = useState(true);
  const [applyBusy, setApplyBusy] = useState(false);
  const [applied, setApplied] = useState<Applied | null>(null);
  // Set once a result has been applied (or the server says the plans changed): Apply is
  // off until the optimiser runs again, so one run is applied at most once.
  const [stale, setStale] = useState<string | null>(null);
  // Raised by every run and input change, so a late answer for older inputs is dropped.
  const seq = useRef(0);
  const coverage = clampNum(coverageText, 50, 100, 100);
  const penalty = clampNum(penaltyText, 0, 10000000, 0);
  const loanCost = clampNum(loanCostText, 0, 1000000, 0);

  // Any change to the inputs makes the current result describe other settings: drop it
  // (it could otherwise be applied for a scope the form no longer shows).
  useEffect(() => {
    seq.current += 1;
    setResult(null);
    setStale(null);
    setConfirm(false);
  }, [ba, sba, channel, site, coverage, levers, unmetMode, penalty, crossSite, loanCost]);

  useEffect(() => {
    apiGet<{ business_areas: string[] }>("/api/planning/business-areas?for=costs")
      .then((r) => setBas(r.business_areas ?? []))
      .catch(() => setBas([]));
  }, []);
  // The URL sets the scope (first load, Back, another business area); choices made here are kept until it changes.
  useEffect(() => {
    setSba(params.get("sba") ?? "");
    setChannel(params.get("channel") ?? "");
    setSite(params.get("site") ?? "");
  }, [params]);
  useEffect(() => {
    setError(null);
    setApplied(null);
    setAgencyKnown(null);
    if (!ba) {
      setPlans([]);
      return;
    }
    let live = true;
    apiGet<{ plans: PlanRow[] }>(`/api/planning/plan?ba=${encodeURIComponent(ba)}&status=current`)
      .then((r) => { if (live) setPlans(r.plans ?? []); })
      .catch(() => { if (live) setPlans([]); });
    return () => { live = false; };
  }, [ba]);

  const options = useMemo(() => {
    const uniq = (xs: string[]) => Array.from(new Set(xs.filter(Boolean))).sort();
    const inSba = plans.filter((p) => !sba || p.sub_business_area === sba);
    return {
      sba: uniq(plans.map((p) => p.sub_business_area)),
      channel: uniq(inSba.flatMap((p) => String(p.channel || "").split(",").map((c) => c.trim()))),
      site: uniq(inSba.map((p) => p.site))
    };
  }, [plans, sba]);

  const run = useCallback(async () => {
    if (!ba) return;
    const id = ++seq.current;
    setBusy(true);
    setLoading(true);
    setError(null);
    setApplied(null);
    setStale(null);
    setCoverageText(String(coverage));
    try {
      const body: Record<string, any> = {
        business_area: ba, sub_business_area: sba || undefined, channel: channel || undefined, site: site || undefined,
        coverage_pct: coverage, levers, allow_cross_site_lending: crossSite, loan_cost_per_fte_week: loanCost,
        unmet: unmetMode === "priced" ? { mode: "priced", penalty_per_fte_week: penalty } : { mode: "cover_all" }
      };
      const res = await apiPost<Result>("/api/planning/optimiser/run", body);
      if (id !== seq.current) return;
      if (res.status !== "ok") {
        setResult(null);
        setError(res.reason || "Nothing to optimise.");
      } else {
        setResult(res);
        if (typeof res?.agency_offered === "boolean") setAgencyKnown(res.agency_offered);
      }
    } catch (e: any) {
      if (id !== seq.current) return;
      setResult(null);
      setError(e?.message || "The optimiser could not run.");
    } finally {
      setBusy(false);
      setLoading(false);
    }
  }, [ba, sba, channel, site, coverage, levers, unmetMode, penalty, crossSite, loanCost, setLoading]);

  const cur = result?.currency || "GBP";
  // No agency rate on any plan (a captive operation): agency is not a lever at all.
  const agency = (result?.agency_offered ?? agencyKnown) !== false;
  const levs = LEVERS.filter((l) => agency || l.key !== "agency");
  const money = (v: number | null | undefined) => fmtMoney(v, cur);
  const s = result?.summary;
  const cmp = result?.comparison;
  const baseParts = useMemo(() => {
    const out: Record<string, number> = { hiring: 0, overtime: 0, agency: 0, lending: 0 };
    for (const p of result?.plans ?? []) {
      for (const [k, v] of Object.entries(p.baseline?.parts ?? {})) out[k] = (out[k] ?? 0) + (v?.cost ?? 0);
    }
    return out;
  }, [result]);

  // Plans with anything to write: classes, or overtime when "also add overtime" is ticked.
  const candidates = useMemo(
    () => (result?.plans ?? []).filter((p) => p.classes.length || p.overtime_hours > 0),
    [result]
  );
  const applyPlans = candidates.filter((p) => p.classes.length || (applyOt && p.overtime_hours > 0));
  const reopening = applyPlans.filter((p) => p.approval_status === "approved" || p.approval_status === "submitted");
  const noRights = applyPlans.filter((p) => !p.can_apply);

  const doApply = async () => {
    if (!result || stale || !applyPlans.length) return;
    setApplyBusy(true);
    try {
      const body = {
        business_area: ba,
        apply_overtime: applyOt,
        run_id: result.run_id,
        plans: applyPlans.map((p) => ({
          plan_id: p.plan_id, version: p.version,
          classes: p.classes.flatMap((c) => c.class_sizes.map((n) => ({ start_date: c.start_date, starters: n }))),
          overtime: applyOt ? p.weeks.filter((w) => w.overtime_hours > 0).map((w) => ({ week: w.week, hours: w.overtime_hours })) : []
        }))
      };
      const res = await apiPost<Applied>("/api/planning/optimiser/apply", body);
      setApplied(res);
      setStale("applied");
      setConfirm(false);
      const nClasses = res.plans.reduce((n, p) => n + p.classes_added.length, 0);
      const nOt = res.plans.reduce((n, p) => n + p.overtime_weeks_changed.length, 0);
      const parts = [
        nClasses ? `${nClasses} tentative class${nClasses === 1 ? "" : "es"}` : "",
        nOt ? `overtime in ${nOt} week${nOt === 1 ? "" : "s"}` : ""
      ].filter(Boolean);
      notify("success", `Applied to ${res.plans.length} plan${res.plans.length === 1 ? "" : "s"}: ${parts.join(" and ") || "nothing changed"}.`);
    } catch (e: any) {
      const msg = e?.message || "Could not apply the recommendations.";
      if (/changed since the optimiser ran/i.test(msg)) {
        setStale("changed");
        setConfirm(false);
      }
      notify("error", msg);
    } finally {
      setApplyBusy(false);
    }
  };

  const exportCsv = () => {
    if (!result) return;
    const rows = result.plans.flatMap((p) =>
      p.weeks.map((w) => ({ plan: p.plan_name, ...w }))
    );
    downloadCsv(`optimiser_${ba}.csv`, rows);
  };

  return (
    <AppShell crumbs="CAP-CONNECT / Capacity Roll-up / Optimise cost">
      <div className="rollup-page">
        <section className="section rollup-card">
          <div className="rollup-toolbar">
            <div>
              <h4 className="ghanii" style={{ margin: 0 }}>Optimise cost: cheapest mix of levers</h4>
              <nav className="rollup-crumbs" aria-label="Roll-up level">
                <Link href={ba ? `/rollup?dim=business&grain=week&ba=${encodeURIComponent(ba)}` : "/rollup"} className="link-button">
                  ‹ Back to the roll-up
                </Link>
              </nav>
            </div>
            <div className="seg-toggle" role="group" aria-label="View">
              <button type="button" onClick={() => router.push(ba ? `/rollup?dim=business&grain=week&ba=${encodeURIComponent(ba)}` : "/rollup")}>
                Roll-up
              </button>
              <button type="button" className="on" aria-pressed="true">Optimise</button>
            </div>
          </div>
          <p className="forecast-muted" style={{ margin: "8px 0 12px" }}>
            Looks at every current plan in the business area together and finds the cheapest way to cover each week: new-hire
            classes, overtime{agency ? ", agency" : ""} and lending spare people between compatible teams. Running it changes nothing; costs are
            in the reporting currency and visible to planners and admins of the business area only.
          </p>

          <div className="opt-filters">
            <label className="opt-field">
              <span>Business area</span>
              <select className="input" value={ba} onChange={(e) => router.push(`/rollup/optimise?ba=${encodeURIComponent(e.target.value)}`)}>
                <option value="">Choose…</option>
                {bas.map((b) => <option key={b} value={b}>{b}</option>)}
              </select>
            </label>
            <label className="opt-field">
              <span>Sub business area</span>
              <select className="input" value={sba} onChange={(e) => { setSba(e.target.value); setChannel(""); setSite(""); }} disabled={!ba}>
                <option value="">All</option>
                {options.sba.map((v) => <option key={v} value={v}>{v}</option>)}
              </select>
            </label>
            <label className="opt-field">
              <span>LOB / channel</span>
              <select className="input" value={channel} onChange={(e) => setChannel(e.target.value)} disabled={!ba}>
                <option value="">All</option>
                {options.channel.map((v) => <option key={v} value={v}>{v}</option>)}
              </select>
            </label>
            <label className="opt-field">
              <span>Site</span>
              <select className="input" value={site} onChange={(e) => setSite(e.target.value)} disabled={!ba}>
                <option value="">All</option>
                {options.site.map((v) => <option key={v} value={v}>{v}</option>)}
              </select>
            </label>
            <label className="opt-field opt-field--sm">
              <span>Coverage target %</span>
              <input className="input" type="number" inputMode="numeric" min={50} max={100} step={1} value={coverageText}
                aria-describedby="opt-coverage-hint"
                onChange={(e) => setCoverageText(e.target.value)}
                onBlur={() => setCoverageText(String(coverage))} />
              <small id="opt-coverage-hint" className="forecast-muted">50–100</small>
            </label>
          </div>

          <div className="opt-filters" style={{ marginTop: 12 }}>
            <div role="group" aria-label="Levers the optimiser may use" className="hub-chips">
              <span className="forecast-muted" style={{ fontSize: 13 }}>Levers:</span>
              {levs.map((l) => (
                <button key={l.key} type="button" className="hub-chip" aria-pressed={levers[l.key]}
                  onClick={() => setLevers({ ...levers, [l.key]: !levers[l.key] })}>
                  {levers[l.key] ? "✓ " : ""}{l.label}
                </button>
              ))}
            </div>
            <div className="seg-toggle" role="group" aria-label="Weeks that cannot be covered">
              <button type="button" className={unmetMode === "cover_all" ? "on" : ""} aria-pressed={unmetMode === "cover_all"}
                onClick={() => setUnmetMode("cover_all")}>Must cover where possible</button>
              <button type="button" className={unmetMode === "priced" ? "on" : ""} aria-pressed={unmetMode === "priced"}
                onClick={() => setUnmetMode("priced")}>Price unmet FTE-weeks</button>
            </div>
            {unmetMode === "priced" ? (
              <label className="opt-field opt-field--sm">
                <span>Cost per unmet FTE-week</span>
                <input className="input" type="number" inputMode="decimal" min={0} step={100} value={penaltyText}
                  onChange={(e) => setPenaltyText(e.target.value)} onBlur={() => setPenaltyText(String(penalty))} />
              </label>
            ) : null}
            <label className="opt-check">
              <input type="checkbox" checked={crossSite} onChange={(e) => setCrossSite(e.target.checked)}
                disabled={!levers.lending} aria-describedby="opt-lend-hint" />
              Allow cross-site lending
            </label>
            <label className="opt-field opt-field--sm">
              <span>Loan cost per FTE-week</span>
              <input className="input" type="number" inputMode="decimal" min={0} step={50} value={loanCostText}
                disabled={!levers.lending} aria-describedby="opt-lend-hint"
                onChange={(e) => setLoanCostText(e.target.value)} onBlur={() => setLoanCostText(String(loanCost))} />
            </label>
            <button type="button" className="btn btn-primary" onClick={run} disabled={!ba || busy}>
              {busy ? "Optimising…" : "Run optimiser"}
            </button>
          </div>
          <p id="opt-lend-hint" className="forecast-muted" style={{ fontSize: 13, margin: "8px 0 0" }}>
            Teams lend only to teams with the same LOB / channel at the same site, unless they share a Cross-skill group
            (Settings) or you allow cross-site lending. The loan cost (recharges, travel; per FTE-week lent, reporting
            currency) is added to the cost; 0 means lending is free.
          </p>
          {error ? <div className="forecast-muted" role="alert" style={{ marginTop: 12 }}>{error}</div> : null}
        </section>

        {result && s ? (
          <>
            <section className="section rollup-card" aria-label="Result summary">
              <div className="rollup-section-head">
                <h4 className="ghanii" style={{ margin: 0 }}>Result</h4>
                <span className={`type-badge ${result.solver.optimal ? "" : "type-badge--demand"}`}
                  title="The solver stops after a few seconds and returns the best plan found.">
                  {result.solver.optimal ? "Optimal" : "Best found (time limit)"}
                  {result.solver.mip_gap !== null ? ` · gap ${num(result.solver.mip_gap * 100, 2)}%` : ""} · {num(result.solver.total_s ?? result.solver.time_s, 1)} s
                </span>
              </div>
              {result.solver.note ? <p role="note" className="forecast-muted" style={{ fontSize: 13 }}>{result.solver.note}</p> : null}
              <div className="rollup-tiles">
                <div className="rollup-tile"><span>Total cost</span><strong>{money(s.total_cost)}</strong></div>
                <div className={`rollup-tile ${cmp?.like_for_like && cmp.saving !== null && cmp.saving > 0 ? "pos" : ""}`}
                  title={cmp?.saving_note ?? undefined}>
                  <span>Saves vs plan-by-plan{cmp?.unmet_mode === "priced" ? " (incl. unmet)" : ""}</span>
                  <strong>{cmp?.saving === null || cmp?.saving === undefined ? "Not comparable" : money(cmp.saving)}</strong>
                </div>
                <div className="rollup-tile"><span>Gap covered</span><strong>{num(s.covered_pct, 1)}%</strong></div>
                <div className={`rollup-tile ${s.unmet_fte_weeks > 0 ? "neg" : ""}`}><span>Unmet FTE-weeks</span><strong>{num(s.unmet_fte_weeks)}</strong></div>
                <div className="rollup-tile"><span>New starters (classes)</span><strong>{s.starters} ({s.classes})</strong></div>
                <div className="rollup-tile"><span>Overtime hours</span><strong>{num(s.overtime_hours, 0)}</strong></div>
                {agency ? <div className="rollup-tile"><span>Agency FTE-weeks</span><strong>{num(s.agency_fte_weeks)}</strong></div> : null}
                <div className="rollup-tile"><span>FTE-weeks lent</span><strong>{num(s.lent_fte_weeks)}</strong></div>
              </div>
              <p className="forecast-muted" style={{ fontSize: 13, margin: "10px 0 0" }}>
                From week of {week(result.from_week)}, coverage target {result.coverage_pct}% of the requirement.
                {cmp?.saving_note ? ` ${cmp.saving_note}` : ""}
              </p>
              <div className="table-wrap" style={{ marginTop: 8 }}>
                <table className="table rollup-table">
                  <caption className="sr-only">Optimiser compared with plan by plan</caption>
                  <thead><tr><th>Compared on</th><th>Optimiser</th><th>Plan by plan (no lending)</th></tr></thead>
                  <tbody>
                    <tr><td>Lever cost</td><td>{money(cmp?.optimiser_cost)}</td><td>{money(cmp?.plan_by_plan_cost)}</td></tr>
                    <tr>
                      <td>Unmet FTE-weeks</td>
                      <td className={(cmp?.optimiser_uncovered_fte_weeks ?? 0) > 0 ? "cell-neg" : ""}>{num(cmp?.optimiser_uncovered_fte_weeks)}</td>
                      <td className={(cmp?.plan_by_plan_uncovered_fte_weeks ?? 0) > 0 ? "cell-neg" : ""}>{num(cmp?.plan_by_plan_uncovered_fte_weeks)}</td>
                    </tr>
                    {cmp?.unmet_mode === "priced" ? (
                      <tr>
                        <td>Total incl. unmet at {money(s.unmet_penalty_per_fte_week)} per FTE-week</td>
                        <td>{money(cmp.optimiser_cost_incl_unmet)}</td><td>{money(cmp.plan_by_plan_cost_incl_unmet)}</td>
                      </tr>
                    ) : null}
                  </tbody>
                </table>
              </div>
            </section>

            <section className="section rollup-card">
              <h4 className="ghanii" style={{ marginTop: 0 }}>Cost by lever</h4>
              {result.loan_cost_per_fte_week > 0 ? (
                <p className="forecast-muted" style={{ fontSize: 13, marginTop: 0 }}>
                  Lending is costed at {money(result.loan_cost_per_fte_week)} per FTE-week lent.
                </p>
              ) : null}
              <BarChart
                height={240}
                data={{
                  labels: levs.map((l) => l.label),
                  series: [
                    { name: "Optimiser", values: levs.map((l) => s.cost_by_lever[l.key] ?? 0) },
                    { name: "Plan by plan", values: levs.map((l) => baseParts[l.key] ?? 0) }
                  ]
                }}
                valueFormatter={(v) => money(v)}
              />
              <div className="table-wrap" style={{ marginTop: 8 }}>
                <table className="table rollup-table">
                  <caption className="sr-only">Cost and FTE-weeks covered by lever</caption>
                  <thead><tr><th>Lever</th><th>Optimiser cost</th><th>FTE-weeks covered</th><th>Plan-by-plan cost</th></tr></thead>
                  <tbody>
                    {levs.map((l) => (
                      <tr key={l.key}>
                        <td>{l.label}{levers[l.key] ? "" : " (off)"}</td>
                        <td>{money(s.cost_by_lever[l.key])}</td>
                        <td>{num(s.fte_weeks_by_lever[l.key])}</td>
                        <td>{l.key === "lending" ? "—" : money(baseParts[l.key])}</td>
                      </tr>
                    ))}
                    {s.unmet_mode === "priced" ? (
                      <tr>
                        <td>Unmet FTE-weeks (priced)</td>
                        <td>{money(s.unmet_cost)}</td>
                        <td>{num(s.unmet_fte_weeks)} unmet</td>
                        <td>{cmp?.plan_by_plan_cost_incl_unmet !== undefined && cmp?.plan_by_plan_cost !== null
                          ? money((cmp.plan_by_plan_cost_incl_unmet ?? 0) - (cmp.plan_by_plan_cost ?? 0)) : "—"}</td>
                      </tr>
                    ) : null}
                  </tbody>
                </table>
              </div>
            </section>

            <section className="section rollup-card">
              <div className="rollup-section-head">
                <h4 className="ghanii" style={{ margin: 0 }}>Actions by plan</h4>
                <div style={{ display: "flex", gap: 8 }}>
                  <button type="button" className="btn btn-light" onClick={exportCsv}>Export CSV</button>
                  <button type="button" className="btn btn-primary" disabled={!candidates.length || !!stale}
                    onClick={() => setConfirm(true)}
                    title={stale === "applied" ? "Already applied: run the optimiser again first."
                      : stale ? "The plans changed: run the optimiser again first." : candidates.length ? undefined : "Nothing to apply: no classes or overtime recommended."}>
                    {stale === "applied" ? "Applied" : "Apply…"}
                  </button>
                </div>
              </div>
              {stale ? (
                <p role="status" className="forecast-muted" style={{ fontSize: 13 }}>
                  {stale === "applied"
                    ? "These recommendations have been applied. Run the optimiser again to see the plans as they are now."
                    : "The plans changed since this run. Run the optimiser again before applying."}
                </p>
              ) : null}
              <div className="table-wrap">
                <table className="table rollup-table">
                  <thead>
                    <tr>
                      <th>Plan</th><th>Approval</th><th>Gap FTE-wks</th><th>Classes to start</th><th>Overtime h</th>
                      {agency ? <th>Agency FTE-wks</th> : null}<th>Borrowed / lent</th><th>Unmet FTE-wks</th><th>Cost</th>
                    </tr>
                  </thead>
                  <tbody>
                    {result.plans.map((p) => (
                      <tr key={p.plan_id}>
                        <td>
                          <Link href={`/plan/${p.plan_id}`} className="link-button">{p.plan_name}</Link>
                          <div className="forecast-muted" style={{ fontSize: 12 }}>{[p.sub_business_area, p.channel, p.site].filter(Boolean).join(" · ")} · group {p.group_label}</div>
                        </td>
                        <td><span className="type-badge">{approvalLabel(p.approval_status)}</span></td>
                        <td>{num(p.gap_fte_weeks)}</td>
                        <td>
                          {p.classes.length ? p.classes.map((c) => (
                            <div key={c.start_week}>{fmtWeek(c.start_date)}: {c.starters}{c.classes > 1 ? ` (${c.class_sizes.join(" + ")})` : ""} → prod. {week(c.production_week)}</div>
                          )) : "—"}
                        </td>
                        <td>{num(p.overtime_hours, 0)}</td>
                        {agency ? <td>{num(p.agency_fte_weeks)}</td> : null}
                        <td>{num(p.borrowed_fte_weeks)} / {num(p.lent_fte_weeks)}</td>
                        <td className={p.unmet_fte_weeks > 0 ? "cell-neg" : ""}>{num(p.unmet_fte_weeks)}</td>
                        <td>{money(p.total_cost)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {result.plans.map((p) => p.weeks.length ? (
                <details key={p.plan_id} className="opt-details">
                  <summary>Week by week: {p.plan_name}</summary>
                  <div className="table-wrap">
                    <table className="table rollup-table">
                      <thead><tr><th>Week</th><th>Gap FTE</th><th>Hires</th><th>Overtime h</th>{agency ? <th>Agency FTE</th> : null}<th>Borrowed</th><th>Lent</th><th>Unmet</th></tr></thead>
                      <tbody>
                        {p.weeks.map((w) => (
                          <tr key={w.week}>
                            <td>{week(w.week)}</td><td>{num(w.gap_fte, 2)}</td><td>{num(w.hires_fte, 2)}</td><td>{num(w.overtime_hours, 1)}</td>
                            {agency ? <td>{num(w.agency_fte, 2)}</td> : null}<td>{num(w.borrowed_fte, 2)}</td><td>{num(w.lent_fte, 2)}</td>
                            <td className={w.unmet_fte > 0.01 ? "cell-neg" : ""}>{num(w.unmet_fte, 2)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </details>
              ) : null)}
            </section>

            {result.loans.length ? (
              <section className="section rollup-card">
                <h4 className="ghanii" style={{ marginTop: 0 }}>Loans between teams</h4>
                <div className="table-wrap">
                  <table className="table rollup-table">
                    <thead><tr><th>From</th><th>To</th><th>FTE-weeks lent</th><th>Effective FTE-weeks</th><th>Peak FTE</th><th>Weeks</th></tr></thead>
                    <tbody>
                      {result.loans.map((m) => (
                        <tr key={`${m.from}>${m.to}`}>
                          <td>{m.from}</td><td>{m.to}</td><td>{num(m.fte_weeks_lent)}</td><td>{num(m.effective_fte_weeks)}</td>
                          <td>{num(m.peak_fte, 2)}</td><td>{m.weeks.length} ({week(m.weeks[0]?.week)} – {week(m.weeks[m.weeks.length - 1]?.week)})</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            ) : null}

            {result.unmet.length ? (
              <section className="section rollup-card">
                <h4 className="ghanii" style={{ marginTop: 0 }}>Weeks left short, and why</h4>
                <div className="table-wrap">
                  <table className="table rollup-table">
                    <thead><tr><th>Plan</th><th>Weeks</th><th>FTE-weeks</th><th>Peak FTE</th><th>Binding constraints</th></tr></thead>
                    <tbody>
                      {result.unmet.map((u) => (
                        <tr key={`${u.plan}-${u.from_week}`}>
                          <td>{u.plan}</td>
                          <td>{week(u.from_week)}{u.weeks.length > 1 ? ` – ${week(u.to_week)}` : ""} ({u.weeks.length})</td>
                          <td className="cell-neg">{num(u.fte_weeks)}</td><td>{num(u.peak_fte, 2)}</td>
                          <td>{u.binding.join("; ")}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            ) : null}

            {result.plans.some((p) => p.salary_filled_weeks?.length) ? (
              <div className="forecast-muted" style={{ marginTop: 10 }}>
                <strong>Weeks without a salary cost</strong> (the nearest priced week&apos;s cost is used; Settings › Cost):
                <ul style={{ margin: "4px 0 0 18px" }}>
                  {result.plans.filter((p) => p.salary_filled_weeks?.length).map((p) => (
                    <li key={p.plan_id}>{p.plan_name}: {filledWeeks(p.salary_filled_weeks!.map((w) => addDaysIso(w, weekShift(result.week_start))))}</li>
                  ))}
                </ul>
              </div>
            ) : null}
            {result.excluded.length ? (
              <section className="section rollup-card">
                <h4 className="ghanii" style={{ marginTop: 0 }}>Plans left out</h4>
                <ul style={{ margin: 0 }}>
                  {result.excluded.map((x) => <li key={x.plan_name}>{x.plan_name}: {x.excluded}</li>)}
                </ul>
              </section>
            ) : null}

            {applied ? (
              <section className="section rollup-card" aria-live="polite">
                <h4 className="ghanii" style={{ marginTop: 0 }}>Applied</h4>
                <ul style={{ margin: 0 }}>
                  {applied.plans.map((p) => (
                    <li key={p.plan_id}>
                      <Link href={`/plan/${p.plan_id}`} className="link-button">{p.plan_name}</Link>: {p.classes_added.length} tentative
                      class{p.classes_added.length === 1 ? "" : "es"}{p.overtime_weeks_changed.length ? `, overtime in ${p.overtime_weeks_changed.length} week(s)` : ""}
                      {p.status_before !== p.status_after ? ` · ${approvalLabel(p.status_before)} → ${approvalLabel(p.status_after)}` : ""}
                    </li>
                  ))}
                </ul>
                <p className="forecast-muted" style={{ fontSize: 13, marginBottom: 0 }}>Not applied: {applied.not_applied.join("; ")}.</p>
              </section>
            ) : null}
          </>
        ) : null}

        {confirm && result ? (
          <Modal className="ws-modal" role="alertdialog" labelledBy="opt-apply-title" onClose={() => setConfirm(false)}>
            <div className="ws-modal-header">
              <h3 id="opt-apply-title">Apply the recommendations?</h3>
            </div>
            <div className="ws-modal-body">
              <p style={{ marginTop: 0 }}>These are written into the plans of record:</p>
              {applyPlans.length ? (
                <ul>
                  {applyPlans.map((p) => (
                    <li key={p.plan_id}>
                      <strong>{p.plan_name}</strong>:{" "}
                      {[
                        p.classes.length ? `${p.classes.reduce((n, c) => n + c.classes, 0)} tentative class(es), ${p.starters} starters` : "",
                        applyOt && p.overtime_hours > 0 ? `+${num(p.overtime_hours, 0)} overtime hours` : ""
                      ].filter(Boolean).join("; ")}
                      {!p.can_apply ? " — you are not a planner for this plan" : ""}
                    </li>
                  ))}
                </ul>
              ) : (
                <p role="note">Nothing to write: no classes are recommended and overtime is not selected.</p>
              )}
              <label style={{ display: "flex", gap: 8, alignItems: "center" }}>
                <input type="checkbox" checked={applyOt} onChange={(e) => setApplyOt(e.target.checked)} />
                Also add the recommended overtime to each week&apos;s Overtime Hours (#) input
              </label>
              {reopening.length ? (
                <p role="note" className="cell-neg" style={{ marginBottom: 0 }}>
                  This is an edit: {reopening.map((p) => `${p.plan_name} (${approvalLabel(p.approval_status)})`).join(", ")} will go back to Draft.
                </p>
              ) : null}
              <p className="forecast-muted" style={{ fontSize: 13 }}>
                {agency ? "Agency and loans" : "Loans"} between teams are recommendations only (no input row): arrange them separately.
              </p>
              {noRights.length ? (
                <p role="alert" className="cell-neg">You need planner rights for every plan listed; ask a planner of those plans.</p>
              ) : null}
            </div>
            <div className="ws-modal-footer">
              <button type="button" className="btn btn-light" onClick={() => setConfirm(false)}>Cancel</button>
              <button type="button" className="btn btn-primary" onClick={doApply}
                disabled={applyBusy || noRights.length > 0 || !applyPlans.length || !!stale}>
                {applyBusy ? "Applying…" : "Apply"}
              </button>
            </div>
          </Modal>
        ) : null}
      </div>
    </AppShell>
  );
}

export default function OptimisePage() {
  return (
    <Suspense fallback={null}>
      <OptimiseView />
    </Suspense>
  );
}
