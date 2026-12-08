"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import AppShell from "../../_components/AppShell";
import BarChart from "../../_components/BarChart";
import Modal from "../../_components/Modal";
import { useGlobalLoader } from "../../_components/GlobalLoader";
import { useToast } from "../../_components/ToastProvider";
import { apiGet, apiPost } from "../../../lib/api";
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
  group_label: string; baseline?: { cost: number | null; uncovered_fte_weeks: number | null; parts?: Record<string, { cost: number }> };
};
type Result = {
  status: string; reason?: string; currency: string; coverage_pct: number; from_week: string;
  solver: { status: string; optimal: boolean; mip_gap: number | null; time_s: number };
  summary: {
    total_cost: number; cost_by_lever: Record<LeverKey, number>; fte_weeks_by_lever: Record<LeverKey, number>;
    gap_fte_weeks: number; unmet_fte_weeks: number; covered_pct: number; starters: number; classes: number;
    overtime_hours: number; agency_fte_weeks: number; lent_fte_weeks: number; unmet_mode: string;
  };
  plans: PlanOut[];
  loans: Array<{ from: string; to: string; fte_weeks_lent: number; effective_fte_weeks: number; peak_fte: number; weeks: Array<{ week: string }> }>;
  unmet: Array<{ plan: string; from_week: string; to_week: string; weeks: string[]; fte_weeks: number; peak_fte: number; binding: string[] }>;
  comparison: { plan_by_plan_cost: number | null; plan_by_plan_uncovered_fte_weeks: number | null; saving: number | null; method: string };
  excluded: Array<{ plan_name: string; excluded: string }>;
};
type PlanRow = { id: number; business_area: string; sub_business_area: string; channel: string; site: string };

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
  const [coverage, setCoverage] = useState(100);
  const [levers, setLevers] = useState<Record<LeverKey, boolean>>({ hiring: true, overtime: true, agency: true, lending: true });
  const [unmetMode, setUnmetMode] = useState<"cover_all" | "priced">("cover_all");
  const [penalty, setPenalty] = useState(2000);
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [applyOt, setApplyOt] = useState(true);
  const [applyBusy, setApplyBusy] = useState(false);
  const [applied, setApplied] = useState<any | null>(null);

  useEffect(() => {
    apiGet<{ business_areas: string[] }>("/api/planning/business-areas")
      .then((r) => setBas(r.business_areas ?? []))
      .catch(() => setBas([]));
  }, []);
  useEffect(() => {
    setResult(null);
    setError(null);
    setApplied(null);
    if (!ba) {
      setPlans([]);
      return;
    }
    apiGet<{ plans: PlanRow[] }>(`/api/planning/plan?ba=${encodeURIComponent(ba)}&status=current`)
      .then((r) => setPlans(r.plans ?? []))
      .catch(() => setPlans([]));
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
    setBusy(true);
    setLoading(true);
    setError(null);
    setApplied(null);
    try {
      const body: Record<string, any> = {
        business_area: ba, sub_business_area: sba || undefined, channel: channel || undefined, site: site || undefined,
        coverage_pct: coverage, levers,
        unmet: unmetMode === "priced" ? { mode: "priced", penalty_per_fte_week: penalty } : { mode: "cover_all" }
      };
      const res = await apiPost<Result>("/api/planning/optimiser/run", body);
      if (res.status !== "ok") {
        setResult(null);
        setError(res.reason || "Nothing to optimise.");
      } else {
        setResult(res);
      }
    } catch (e: any) {
      setResult(null);
      setError(e?.message || "The optimiser could not run.");
    } finally {
      setBusy(false);
      setLoading(false);
    }
  }, [ba, sba, channel, site, coverage, levers, unmetMode, penalty, setLoading]);

  const cur = result?.currency || "GBP";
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

  const applyPlans = useMemo(
    () => (result?.plans ?? []).filter((p) => p.classes.length || (p.overtime_hours > 0)),
    [result]
  );
  const reopening = applyPlans.filter((p) => p.approval_status === "approved" || p.approval_status === "submitted");
  const noRights = applyPlans.filter((p) => !p.can_apply);

  const doApply = async () => {
    if (!result) return;
    setApplyBusy(true);
    try {
      const body = {
        business_area: ba,
        apply_overtime: applyOt,
        plans: applyPlans.map((p) => ({
          plan_id: p.plan_id, training_weeks: p.training_weeks, nesting_weeks: p.nesting_weeks,
          classes: p.classes.flatMap((c) => c.class_sizes.map((n) => ({ start_date: c.start_date, starters: n }))),
          overtime: p.weeks.filter((w) => w.overtime_hours > 0).map((w) => ({ week: w.week, hours: w.overtime_hours }))
        }))
      };
      const res = await apiPost<any>("/api/planning/optimiser/apply", body);
      setApplied(res);
      setConfirm(false);
      notify("success", "Recommended classes applied as tentative classes.");
    } catch (e: any) {
      notify("error", e?.message || "Could not apply the recommendations.");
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
            classes, overtime, agency and lending spare people between compatible teams. Running it changes nothing; costs are
            in the reporting currency and visible to planners and admins of the business area only.
          </p>

          <div className="opt-filters">
            <label className="opt-field">
              <span>Business area</span>
              <select className="input" value={ba} onChange={(e) => {
                setSba(""); setChannel(""); setSite("");
                router.push(`/rollup/optimise?ba=${encodeURIComponent(e.target.value)}`);
              }}>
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
              <input className="input" type="number" min={50} max={100} step={1} value={coverage}
                onChange={(e) => setCoverage(Math.min(100, Math.max(50, Number(e.target.value) || 100)))} />
            </label>
          </div>

          <div className="opt-filters" style={{ marginTop: 12 }}>
            <div role="group" aria-label="Levers the optimiser may use" className="hub-chips">
              <span className="forecast-muted" style={{ fontSize: 13 }}>Levers:</span>
              {LEVERS.map((l) => (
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
                <input className="input" type="number" min={0} step={100} value={penalty}
                  onChange={(e) => setPenalty(Math.max(0, Number(e.target.value) || 0))} />
              </label>
            ) : null}
            <button type="button" className="btn btn-primary" onClick={run} disabled={!ba || busy}>
              {busy ? "Optimising…" : "Run optimiser"}
            </button>
          </div>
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
                  {result.solver.mip_gap !== null ? ` · gap ${num(result.solver.mip_gap * 100, 2)}%` : ""} · {num(result.solver.time_s, 1)} s
                </span>
              </div>
              <div className="rollup-tiles">
                <div className="rollup-tile"><span>Total cost</span><strong>{money(s.total_cost)}</strong></div>
                <div className={`rollup-tile ${cmp?.saving && cmp.saving > 0 ? "pos" : ""}`}>
                  <span>Saves vs plan-by-plan</span>
                  <strong>{cmp?.saving === null || cmp?.saving === undefined ? "—" : money(cmp.saving)}</strong>
                </div>
                <div className="rollup-tile"><span>Gap covered</span><strong>{num(s.covered_pct, 1)}%</strong></div>
                <div className={`rollup-tile ${s.unmet_fte_weeks > 0 ? "neg" : ""}`}><span>Unmet FTE-weeks</span><strong>{num(s.unmet_fte_weeks)}</strong></div>
                <div className="rollup-tile"><span>New starters (classes)</span><strong>{s.starters} ({s.classes})</strong></div>
                <div className="rollup-tile"><span>Overtime hours</span><strong>{num(s.overtime_hours, 0)}</strong></div>
                <div className="rollup-tile"><span>Agency FTE-weeks</span><strong>{num(s.agency_fte_weeks)}</strong></div>
                <div className="rollup-tile"><span>FTE-weeks lent</span><strong>{num(s.lent_fte_weeks)}</strong></div>
              </div>
              <p className="forecast-muted" style={{ fontSize: 13, margin: "10px 0 0" }}>
                From week of {fmtWeek(result.from_week)}, coverage target {result.coverage_pct}% of the requirement. Plan-by-plan
                (each plan&apos;s own close-the-gap blend, same levers, no lending): {money(cmp?.plan_by_plan_cost)}
                {cmp?.plan_by_plan_uncovered_fte_weeks ? `, leaving ${num(cmp.plan_by_plan_uncovered_fte_weeks)} FTE-weeks uncovered` : ""}.
              </p>
            </section>

            <section className="section rollup-card">
              <h4 className="ghanii" style={{ marginTop: 0 }}>Cost by lever</h4>
              <BarChart
                height={240}
                data={{
                  labels: LEVERS.map((l) => l.label),
                  series: [
                    { name: "Optimiser", values: LEVERS.map((l) => s.cost_by_lever[l.key] ?? 0) },
                    { name: "Plan by plan", values: LEVERS.map((l) => baseParts[l.key] ?? 0) }
                  ]
                }}
                valueFormatter={(v) => money(v)}
              />
              <div className="table-wrap" style={{ marginTop: 8 }}>
                <table className="table rollup-table">
                  <caption className="sr-only">Cost and FTE-weeks covered by lever</caption>
                  <thead><tr><th>Lever</th><th>Optimiser cost</th><th>FTE-weeks covered</th><th>Plan-by-plan cost</th></tr></thead>
                  <tbody>
                    {LEVERS.map((l) => (
                      <tr key={l.key}>
                        <td>{l.label}{levers[l.key] ? "" : " (off)"}</td>
                        <td>{money(s.cost_by_lever[l.key])}</td>
                        <td>{num(s.fte_weeks_by_lever[l.key])}</td>
                        <td>{l.key === "lending" ? "—" : money(baseParts[l.key])}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            <section className="section rollup-card">
              <div className="rollup-section-head">
                <h4 className="ghanii" style={{ margin: 0 }}>Actions by plan</h4>
                <div style={{ display: "flex", gap: 8 }}>
                  <button type="button" className="btn btn-light" onClick={exportCsv}>Export CSV</button>
                  <button type="button" className="btn btn-primary" disabled={!applyPlans.length}
                    onClick={() => setConfirm(true)}
                    title={applyPlans.length ? undefined : "Nothing to apply: no classes or overtime recommended."}>
                    Apply…
                  </button>
                </div>
              </div>
              <div className="table-wrap">
                <table className="table rollup-table">
                  <thead>
                    <tr>
                      <th>Plan</th><th>Status</th><th>Gap FTE-wks</th><th>Classes to start</th><th>Overtime h</th>
                      <th>Agency FTE-wks</th><th>Borrowed / lent</th><th>Unmet FTE-wks</th><th>Cost</th>
                    </tr>
                  </thead>
                  <tbody>
                    {result.plans.map((p) => (
                      <tr key={p.plan_id}>
                        <td>
                          <Link href={`/plan/${p.plan_id}`} className="link-button">{p.plan_name}</Link>
                          <div className="forecast-muted" style={{ fontSize: 12 }}>{[p.sub_business_area, p.channel, p.site].filter(Boolean).join(" · ")} · group {p.group_label}</div>
                        </td>
                        <td><span className="type-badge">{p.approval_status}</span></td>
                        <td>{num(p.gap_fte_weeks)}</td>
                        <td>
                          {p.classes.length ? p.classes.map((c) => (
                            <div key={c.start_week}>{fmtWeek(c.start_date)}: {c.starters}{c.classes > 1 ? ` (${c.class_sizes.join(" + ")})` : ""} → prod. {fmtWeek(c.production_week)}</div>
                          )) : "—"}
                        </td>
                        <td>{num(p.overtime_hours, 0)}</td>
                        <td>{num(p.agency_fte_weeks)}</td>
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
                      <thead><tr><th>Week</th><th>Gap FTE</th><th>Hires</th><th>Overtime h</th><th>Agency FTE</th><th>Borrowed</th><th>Lent</th><th>Unmet</th></tr></thead>
                      <tbody>
                        {p.weeks.map((w) => (
                          <tr key={w.week}>
                            <td>{fmtWeek(w.week)}</td><td>{num(w.gap_fte, 2)}</td><td>{num(w.hires_fte, 2)}</td><td>{num(w.overtime_hours, 1)}</td>
                            <td>{num(w.agency_fte, 2)}</td><td>{num(w.borrowed_fte, 2)}</td><td>{num(w.lent_fte, 2)}</td>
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
                          <td>{num(m.peak_fte, 2)}</td><td>{m.weeks.length} ({fmtWeek(m.weeks[0]?.week)} – {fmtWeek(m.weeks[m.weeks.length - 1]?.week)})</td>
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
                          <td>{fmtWeek(u.from_week)}{u.weeks.length > 1 ? ` – ${fmtWeek(u.to_week)}` : ""} ({u.weeks.length})</td>
                          <td className="cell-neg">{num(u.fte_weeks)}</td><td>{num(u.peak_fte, 2)}</td>
                          <td>{u.binding.join("; ")}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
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
                  {applied.plans.map((p: any) => (
                    <li key={p.plan_id}>
                      <Link href={`/plan/${p.plan_id}`} className="link-button">{p.plan_name}</Link>: {p.classes_added.length} tentative
                      class{p.classes_added.length === 1 ? "" : "es"}{p.overtime_weeks_changed.length ? `, overtime in ${p.overtime_weeks_changed.length} week(s)` : ""}
                      {p.status_before !== p.status_after ? ` · ${p.status_before} → ${p.status_after}` : ""}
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
              <ul>
                {applyPlans.map((p) => (
                  <li key={p.plan_id}>
                    <strong>{p.plan_name}</strong>: {p.classes.reduce((n, c) => n + c.classes, 0)} tentative class(es),{" "}
                    {p.starters} starters{applyOt && p.overtime_hours > 0 ? `; +${num(p.overtime_hours, 0)} overtime hours` : ""}
                    {!p.can_apply ? " — you are not a planner for this plan" : ""}
                  </li>
                ))}
              </ul>
              <label style={{ display: "flex", gap: 8, alignItems: "center" }}>
                <input type="checkbox" checked={applyOt} onChange={(e) => setApplyOt(e.target.checked)} />
                Also add the recommended overtime to each week&apos;s Overtime Hours (#) input
              </label>
              {reopening.length ? (
                <p role="note" className="cell-neg" style={{ marginBottom: 0 }}>
                  This is an edit: {reopening.map((p) => `${p.plan_name} (${p.approval_status})`).join(", ")} will go back to Draft.
                </p>
              ) : null}
              <p className="forecast-muted" style={{ fontSize: 13 }}>
                Agency and loans between teams are recommendations only (no input row): arrange them separately.
              </p>
              {noRights.length ? (
                <p role="alert" className="cell-neg">You need planner rights for every plan listed; ask a planner of those plans.</p>
              ) : null}
            </div>
            <div className="ws-modal-footer">
              <button type="button" className="btn btn-light" onClick={() => setConfirm(false)}>Cancel</button>
              <button type="button" className="btn btn-primary" onClick={doApply} disabled={applyBusy || noRights.length > 0}>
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
