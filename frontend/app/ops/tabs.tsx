"use client";

import DataQualityTable from "../_components/DataQualityTable";
import { alertHref } from "../_components/AlertBell";

import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import DataTable from "../_components/DataTable";
import EChart from "../_components/EChart";
import type { HubFilters } from "../_components/HubFilterBar";
import { useToast } from "../_components/ToastProvider";
import { apiGet, apiPost } from "../../lib/api";
import { downloadCsv } from "../../lib/csv";
import { fmtMoney } from "../../lib/money";

type Row = { metric: string; [period: string]: number | string | null };
export type Pick = (k: keyof HubFilters, v: string) => void;

const fmt = (v: number | null | undefined, d = 1) =>
  v === null || v === undefined || !Number.isFinite(v) ? "—" : v.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
const series = (rows: Row[] | undefined, metric: string) => {
  const r = (rows ?? []).find((x) => x.metric === metric);
  return r ? Object.entries(r).filter(([k]) => k !== "metric").sort(([a], [b]) => a.localeCompare(b)) as Array<[string, number | null]> : [];
};
/** The first of the named rows that has values: plan types name the same measure differently. */
/** Plans the server could not add up, each with its reason. */
export function LeftOut({ plans }: { plans?: Array<{ plan_id: number; plan_name: string; excluded: string }> }) {
  if (!plans?.length) return null;
  return (
    <section className="section hub-card">
      {plans.map((p) => (
        <p key={p.plan_id} role="note" style={{ margin: "4px 0" }}>
          <strong>Left out of the figures: <Link className="link-button" href={`/plan/${p.plan_id}`}>{p.plan_name}</Link>.</strong> {p.excluded}
        </p>
      ))}
    </section>
  );
}

const firstSeries = (rows: Row[] | undefined, names: string[]) => names.map((n) => series(rows, n)).find((s) => s.length) ?? [];
/** A row's values lined up with the periods ``x``. */
const valuesAt = (rows: Row[], metric: string, x: string[]) => {
  const s = new Map(series(rows, metric));
  return x.map((p) => s.get(p) ?? null);
};
const lineOpt = (x: string[], lines: Array<{ name: string; data: Array<number | null>; type?: "line" | "bar"; stack?: string; yAxisIndex?: number }>,
  opts: { percent?: boolean; dual?: boolean } = {}) => ({
  tooltip: { trigger: "axis" },
  legend: { top: 0 },
  grid: { left: 48, right: opts.dual ? 48 : 16, top: 40, bottom: 28 },
  xAxis: { type: "category", data: x },
  yAxis: opts.dual
    ? [{ type: "value" }, { type: "value", axisLabel: { formatter: "{value}%" } }]
    : { type: "value", ...(opts.percent ? { axisLabel: { formatter: "{value}%" } } : {}) },
  series: lines.map((l) => ({ ...l, type: l.type ?? "line", smooth: l.type !== "bar", symbolSize: 5, barMaxWidth: 22, connectNulls: true }))
});
const barOpt = (labels: string[], bars: Array<{ name: string; data: number[] }>, horizontal = false) => ({
  tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
  legend: { top: 0 },
  grid: { left: horizontal ? 110 : 48, right: 16, top: 40, bottom: 28 },
  xAxis: horizontal ? { type: "value" } : { type: "category", data: labels, axisLabel: { interval: 0, overflow: "truncate", width: 90 } },
  yAxis: horizontal ? { type: "category", data: labels } : { type: "value" },
  series: bars.map((b) => ({ ...b, type: "bar", barMaxWidth: 26 }))
});

// ---------------------------------------------------------------------------- Capacity

export function CapacityTab({ data, pick }: { data: any; pick: Pick }) {
  const k = data.kpis;
  const ins = data.insights;
  const peakNeed = (data.plans as any[]).reduce((a, p) => a + (p.peak_hiring_need || 0), 0);
  const tiles = [
    { label: "Avg required FTE", value: fmt(k.required_fte) },
    { label: "Avg supply FTE", value: fmt(k.supply_fte) },
    { label: "Gap (required − supply)", value: fmt(k.gap_fte), tone: k.gap_fte > 0 ? "neg" : "pos" },
    { label: "Coverage", value: ins.coverage_pct === null ? "—" : `${fmt(ins.coverage_pct)}%`, tone: (ins.coverage_pct ?? 100) < 100 ? "neg" : "pos" },
    { label: "Peak hiring need", value: fmt(peakNeed), tone: peakNeed > 0 ? "neg" : "" },
    { label: "Calls / items", value: `${fmt(ins.total_calls, 0)} / ${fmt(ins.total_items, 0)}` }
  ];
  const trend = useMemo(() => lineOpt(data.line.x, data.line.series.map((s: any) => ({ name: s.name, data: s.points.map((p: any) => p.y) }))), [data]);
  const byBa = useMemo(() => barOpt(data.bar.labels, data.bar.series.map((s: any) => ({ name: s.name, data: s.values }))), [data]);
  const dim = (key: string) => (data.breakdowns[key] as any[]);
  const bySba = useMemo(() => barOpt(dim("sba").map((r) => r.name), [
    { name: "Required FTE", data: dim("sba").map((r) => r.required) }, { name: "Supply FTE", data: dim("sba").map((r) => r.supply) }], true), [data]);
  const byLoc = useMemo(() => barOpt(dim("location").map((r) => r.name), [
    { name: "Required FTE", data: dim("location").map((r) => r.required) }, { name: "Supply FTE", data: dim("location").map((r) => r.supply) }], true), [data]);
  const pie = (labels: string[], values: number[]) => ({
    tooltip: { trigger: "item", formatter: "{b}: {c} FTE ({d}%)" },
    legend: { bottom: 0, type: "scroll" },
    series: [{ type: "pie", radius: ["40%", "68%"], top: -16, label: { show: true, position: "inside", formatter: (p: { percent?: number }) => `${Math.round(p.percent ?? 0)}%`, fontSize: 11, color: "#fff", fontWeight: 600 },
      labelLine: { show: false }, data: labels.map((l, i) => ({ name: l, value: values[i] })) }]
  });
  const byCh = useMemo(() => pie(data.pie.labels, data.pie.values), [data]);
  const bySite = useMemo(() => pie(data.site.labels, data.site.values), [data]);
  return (
    <div className="hub-tabpanel">
      {!(data.plans as any[]).length ? (
        <p className="hub-empty" role="status">
          No current plan matches all of these filters, so the figures below are 0. Clear a filter, or set one to All.
        </p>
      ) : null}
      <div className="rollup-tiles">
        {tiles.map((t) => <div key={t.label} className={`rollup-tile ${t.tone ?? ""}`}><span>{t.label}</span><strong>{t.value}</strong></div>)}
      </div>
      <section className="section hub-card">
        <EChart title="Required vs supply" option={trend} height={300} csv={{ filename: "capacity_trend.csv", rows: data.summary }} />
      </section>
      <div className="hub-grid">
        <section className="section hub-card">
          <EChart title="By business area" option={byBa} height={280} onSelect={(n) => pick("ba", n)}
            csv={{ filename: "capacity_by_ba.csv", rows: data.bar.labels.map((l: string, i: number) => ({ business_area: l, required: data.bar.series[0].values[i], supply: data.bar.series[1].values[i] })) }} />
        </section>
        <section className="section hub-card">
          <EChart title="By sub business area" option={bySba} height={280} onSelect={(n) => pick("sba", n)} csv={{ filename: "capacity_by_sba.csv", rows: dim("sba") }} />
        </section>
        <section className="section hub-card">
          <EChart title="Required by channel" option={byCh} height={280} onSelect={(n) => pick("ch", n)}
            csv={{ filename: "capacity_by_channel.csv", rows: data.pie.labels.map((l: string, i: number) => ({ channel: l, required: data.pie.values[i] })) }} />
        </section>
        <section className="section hub-card">
          <EChart title="Required by site" option={bySite} height={280} onSelect={(n) => pick("site", n)}
            csv={{ filename: "capacity_by_site.csv", rows: data.site.labels.map((l: string, i: number) => ({ site: l, required: data.site.values[i] })) }} />
        </section>
        <section className="section hub-card">
          <EChart title="By location" option={byLoc} height={280} onSelect={(n) => pick("loc", n)} csv={{ filename: "capacity_by_location.csv", rows: dim("location") }} />
        </section>
      </div>
      <p className="forecast-muted hub-hint">Click a bar or slice to filter the whole dashboard; remove a filter with its chip above. At month and longer grains each group is averaged over the days its own plans cover, so the groups need not add up to the total.</p>
      <section className="section hub-card">
        <div className="rollup-section-head">
          <h4 className="ghanii" style={{ margin: 0 }}>Plans</h4>
          <button type="button" className="btn btn-light" onClick={() => downloadCsv("capacity_plans.csv", data.plans)}>Export CSV</button>
        </div>
        <div className="table-wrap">
          <table className="table rollup-table">
            <thead><tr><th>Plan</th><th>Type</th><th>Business Area</th><th>Sub BA</th><th>LOB</th><th>Site</th><th>Avg required</th><th>Avg supply</th><th>Over / under</th><th>Peak hiring need</th></tr></thead>
            <tbody>
              {(data.plans as any[]).map((p) => (
                <tr key={p.plan_id}>
                  <td><Link className="link-button" href={`/plan/${p.plan_id}`}>{p.plan_name}</Link></td>
                  <td><span className={`type-badge ${p.plan_type === "FTE Demand Based" ? "type-badge--demand" : ""}`}>{p.plan_type}</span></td>
                  <td>{p.business_area}</td><td>{p.sub_business_area}</td><td>{p.channel}</td><td>{p.site}</td>
                  <td>{fmt(p.avg_required)}</td><td>{fmt(p.avg_supply)}</td>
                  <td className={p.avg_over_under < 0 ? "cell-neg" : "cell-pos"}>{fmt(p.avg_over_under)}</td>
                  <td className={p.peak_hiring_need > 0 ? "cell-neg" : ""}>{fmt(p.peak_hiring_need)}</td>
                </tr>
              ))}
              {!data.plans.length ? <tr><td colSpan={10} className="forecast-muted">No current plans match these filters.</td></tr> : null}
            </tbody>
          </table>
        </div>
      </section>
      <ScenarioCompare plans={data.plans} />
    </div>
  );
}

// ---------------------------------------------------------------------------- Scenario compare

const SC_METRICS: Array<[string, string, string[]]> = [
  ["over_under", "Over / under (FTE)", ["FTE Over/Under (#)", "FTE Over/Under vs MTP"]],
  ["required", "Required FTE", ["FTE Required (#)", "FTE Required @ Forecast Volume", "Headcount Required With Shrinkage (#)"]],
  ["supply", "Projected supply", ["Projected Supply HC"]],
  ["need", "Hiring need", ["Hiring Need (#)"]]
];
const SUMMARY_COLS: Array<[string, string, boolean]> = [
  ["avg_required", "Avg required", false], ["avg_supply", "Avg supply", true], ["avg_over_under", "Avg over / under", true],
  ["peak_hiring_need", "Peak hiring need", false], ["weeks_short", "Weeks short", false]
];
const DIAL_LABEL: Record<string, string> = {
  vol_delta: "Demand / volume", aht_delta: "AHT/SUT", shrink_delta: "Shrinkage", attr_delta: "Attrition (HC)",
  cross_skill_efficiency_pct: "Cross-skill efficiency", max_lend_pct: "Max lend", backlog_carryover: "Backlog carry-over",
  enable_borrowing: "Borrowing", lock_critical_teams: "Locked teams"
};

function dials(o: Record<string, unknown> | undefined) {
  const parts = Object.entries(o ?? {}).filter(([, v]) => v !== 0 && v !== "" && v !== null && !(Array.isArray(v) && !v.length))
    .map(([k, v]) => `${DIAL_LABEL[k] ?? k}: ${Array.isArray(v) ? v.join(", ") : typeof v === "number" && k.endsWith("delta") && k !== "attr_delta" ? `${v > 0 ? "+" : ""}${v}%` : String(v)}`);
  return parts.length ? parts.join(" · ") : "No changes (current plan)";
}

function ScenarioCompare({ plans }: { plans: Array<{ plan_id: number; plan_name: string }> }) {
  const { notify } = useToast();
  const [planId, setPlanId] = useState<number | "">("");
  const [scenarios, setScenarios] = useState<Array<{ scenario_id: string; name: string }>>([]);
  const [picked, setPicked] = useState<string[]>(["baseline"]);
  const [metric, setMetric] = useState("over_under");
  const [cols, setCols] = useState<any[] | null>(null);
  // Only the latest request may fill the card: an answer for the plan chosen before is dropped.
  const seq = useRef(0);
  useEffect(() => {
    const id = ++seq.current;
    setCols(null);
    setScenarios([]);
    setPicked(["baseline"]);
    if (!planId) return;
    apiGet<{ scenarios: any[] }>(`/api/planning/plan/scenarios?plan_id=${planId}`)
      .then((r) => {
        if (id !== seq.current) return;
        setScenarios(r.scenarios ?? []);
        setPicked(["baseline", ...(r.scenarios ?? []).slice(0, 1).map((x: any) => x.scenario_id)]);
      })
      .catch((e) => { if (id === seq.current) notify("error", e?.message || "Could not load scenarios."); });
  }, [planId, notify]);
  const toggle = (id: string) => setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : p.length >= 4 ? p : [...p, id]));
  const run = async () => {
    const id = ++seq.current;
    try {
      const res = await apiPost<{ columns: any[] }>("/api/planning/plan/scenarios/compare", { plan_id: planId, scenario_ids: picked });
      if (id === seq.current) setCols(res.columns);
    } catch (e: any) {
      if (id === seq.current) notify("error", e?.message || "Could not compare scenarios.");
    }
  };
  const rowsOf = (key: string) => SC_METRICS.find(([k]) => k === key)?.[2] ?? [];
  const pickSeries = (upper: Row[]) => {
    const own = firstSeries(upper, rowsOf(metric));
    if (!own.length && metric === "need") {
      const req = new Map(firstSeries(upper, rowsOf("required")));
      return series(upper, "Projected Supply HC").map(([p, v]) => [p, Math.max(((req.get(p) as number) ?? 0) - ((v as number) ?? 0), 0)] as [string, number]);
    }
    return own;
  };
  const option = useMemo(() => {
    if (!cols?.length) return null;
    const x = pickSeries(cols[0].upper).map(([p]) => p);
    return lineOpt(x, cols.map((c) => { const m = new Map(pickSeries(c.upper)); return { name: c.name, data: x.map((p) => (m.get(p) as number | null) ?? null) }; }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cols, metric]);
  const opts = [{ scenario_id: "baseline", name: "Baseline (current plan)" }, ...scenarios];
  const label = SC_METRICS.find(([k]) => k === metric)?.[1] ?? "";
  return (
    <section className="section hub-card">
      <h4 className="ghanii" style={{ margin: "0 0 10px" }}>Compare scenarios</h4>
      <div className="hub-actions">
        <label className="hub-filter"><span>Plan</span>
          <select className="select" aria-label="Plan" value={planId} onChange={(e) => setPlanId(e.target.value ? Number(e.target.value) : "")}>
            <option value="">Choose a plan</option>
            {plans.map((p) => <option key={p.plan_id} value={p.plan_id}>{p.plan_name}</option>)}
          </select>
        </label>
        <label className="hub-filter"><span>Chart</span>
          <select className="select" aria-label="Measure to chart" value={metric} onChange={(e) => setMetric(e.target.value)}>
            {SC_METRICS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </select>
        </label>
        <button type="button" className="btn btn-primary" disabled={!planId || picked.length < 2} onClick={() => void run()}>Compare</button>
      </div>
      {planId ? (
        <fieldset className="scenario-pick">
          <legend className="forecast-muted">Pick 2 to 4 (the first ticked is the reference for differences)</legend>
          {opts.map((o) => (
            <label key={o.scenario_id}>
              <input type="checkbox" checked={picked.includes(o.scenario_id)} disabled={!picked.includes(o.scenario_id) && picked.length >= 4}
                onChange={() => toggle(o.scenario_id)} />
              {o.name}
            </label>
          ))}
        </fieldset>
      ) : null}
      {planId && !scenarios.length ? <p className="forecast-muted hub-hint">This plan has no saved scenarios yet. Save one from the plan&apos;s Options › What-If.</p> : null}
      {option && cols ? (
        <>
          <EChart title={`${label} by scenario`} option={option} height={280}
            csv={{ filename: "scenario_compare.csv", rows: cols.flatMap((c) => pickSeries(c.upper).map(([p, v]) => ({ scenario: c.name, period: p, [metric]: v }))) }} />
          <div className="table-wrap" style={{ marginTop: 12 }}>
            <table className="table rollup-table">
              <thead><tr><th>Scenario</th>{SUMMARY_COLS.map(([, l]) => <th key={l}>{l}</th>)}<th>What-if settings</th></tr></thead>
              <tbody>
                {cols.map((c, i) => (
                  <tr key={c.scenario_id}>
                    <td><strong>{c.name}</strong>{i === 0 ? <span className="forecast-muted"> (reference)</span> : null}</td>
                    {SUMMARY_COLS.map(([k, , higherIsBetter]) => {
                      const v = c.summary?.[k];
                      const d = c.delta?.[k];
                      const good = d === null || d === undefined || Math.abs(d) < 0.01 ? null : (d > 0) === higherIsBetter;
                      return (
                        <td key={k}>
                          {k === "weeks_short" ? (v ?? "—") : fmt(v)}
                          {i > 0 && good !== null ? <span className={good ? "delta-pos" : "delta-neg"}>{d > 0 ? "+" : ""}{k === "weeks_short" ? d : fmt(d)}</span> : null}
                        </td>
                      );
                    })}
                    <td className="forecast-muted">{dials(c.overrides)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : null}
    </section>
  );
}

// ---------------------------------------------------------------------------- Attrition & shrinkage

const DIMS: Array<[keyof HubFilters, string]> = [["ba", "Business area"], ["sba", "Sub business area"], ["ch", "LOB"], ["site", "Site"]];

function BreakdownCard({ by, setBy, pick, option, rows, filename }: {
  by: string; setBy: (b: string) => void; pick: Pick; option: any; rows: any[]; filename: string;
}) {
  const dim = DIMS.find(([k]) => k === by)?.[0];       // a hand-typed ?by= may be none of them
  return (
    <section className="section hub-card">
      <div className="hub-toolbar">
        <span className="echart-title">Breakdown</span>
        <label className="hub-filter hub-filter-inline"><span>By</span>
          <select className="select" aria-label="Break down by" value={by} onChange={(e) => setBy(e.target.value)}>
            {DIMS.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
          </select>
        </label>
      </div>
      <EChart option={option} height={280} onSelect={(n) => { if (dim) pick(dim, n); }} csv={{ filename, rows }} />
    </section>
  );
}

export function MixTab({ data, pick, by, setBy }: { data: any; pick: Pick; by: string; setBy: (b: string) => void }) {
  const shr = data.tables.shr as Row[];
  const attr = data.tables.attr as Row[];
  const x = series(shr, "Planned Shrinkage %").map(([p]) => p);
  const shrOpt = useMemo(() => lineOpt(x, [
    { name: "OOO hours", data: valuesAt(shr, "OOO Shrink Hours (#)", x), type: "bar", stack: "h" },
    { name: "In-office hours", data: valuesAt(shr, "In-Office Shrink Hours (#)", x), type: "bar", stack: "h" },
    { name: "Actual shrinkage %", data: valuesAt(shr, "Overall Shrinkage %", x), yAxisIndex: 1 },
    { name: "Planned shrinkage %", data: valuesAt(shr, "Planned Shrinkage %", x), yAxisIndex: 1 }
  ], { dual: true }), [data]);
  const attrOpt = useMemo(() => lineOpt(x, [
    { name: "Planned leavers", data: valuesAt(attr, "Planned Attrition HC (#)", x), type: "bar" },
    { name: "Actual leavers", data: valuesAt(attr, "Actual Attrition HC (#)", x), type: "bar" },
    { name: "Planned attrition %", data: valuesAt(attr, "Planned Attrition %", x), yAxisIndex: 1 },
    { name: "Actual attrition %", data: valuesAt(attr, "Actual Attrition %", x), yAxisIndex: 1 }
  ], { dual: true }), [data]);
  const rows = data.breakdown as any[];
  const bd = useMemo(() => barOpt(rows.map((r) => r.name), [
    { name: "Actual shrinkage %", data: rows.map((r) => r.overall_shrinkage_pct) }, { name: "Planned shrinkage %", data: rows.map((r) => r.planned_shrinkage_pct) },
    { name: "Actual attrition %", data: rows.map((r) => r.actual_attrition_pct) }]), [data]);
  return (
    <div className="hub-tabpanel">
      <div className="hub-grid">
        <section className="section hub-card"><EChart title="Shrinkage: hours and %" option={shrOpt} height={300} csv={{ filename: "shrinkage.csv", rows: shr as any }} /></section>
        <section className="section hub-card"><EChart title="Attrition: leavers and %" option={attrOpt} height={300} csv={{ filename: "attrition.csv", rows: attr as any }} /></section>
      </div>
      <BreakdownCard by={by} setBy={setBy} pick={pick} option={bd} rows={rows} filename="attrition_shrinkage_breakdown.csv" />
      <p className="forecast-muted hub-hint">Hours and leavers are summed across plans; percentages are weighted by each plan&apos;s required FTE.</p>
    </div>
  );
}

// ---------------------------------------------------------------------------- Budget vs actual

export function BudgetTab({ data, pick, by, setBy }: { data: any; pick: Pick; by: string; setBy: (b: string) => void }) {
  const bva = data.tables.bva as Row[];
  const x = series(bva, "Budgeted FTE (#)").map(([p]) => p);
  const vals = (m: string) => valuesAt(bva, m, x);
  const opt = useMemo(() => lineOpt(x, [
    { name: "Budgeted FTE", data: vals("Budgeted FTE (#)"), type: "bar" }, { name: "Actual FTE", data: vals("Actual FTE (#)"), type: "bar" },
    { name: "Variance", data: vals("Variance (#)") }]), [data]);
  const rows = data.breakdown as any[];
  const bd = useMemo(() => barOpt(rows.map((r) => r.name), [
    { name: "Budgeted FTE", data: rows.map((r) => r.budgeted_fte) }, { name: "Actual FTE", data: rows.map((r) => r.actual_fte) }]), [data]);
  const avg = (m: string) => { const v = vals(m).filter((n): n is number => typeof n === "number"); return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null; };
  return (
    <div className="hub-tabpanel">
      <div className="rollup-tiles">
        <div className="rollup-tile"><span>Avg budgeted FTE</span><strong>{fmt(avg("Budgeted FTE (#)"))}</strong></div>
        <div className="rollup-tile"><span>Avg actual FTE</span><strong>{fmt(avg("Actual FTE (#)"))}</strong></div>
        <div className={`rollup-tile ${(avg("Variance (#)") ?? 0) < 0 ? "neg" : "pos"}`}><span>Avg variance</span><strong>{fmt(avg("Variance (#)"))}</strong></div>
      </div>
      <section className="section hub-card"><EChart title="Budget vs actual FTE" option={opt} height={300} csv={{ filename: "budget_vs_actual.csv", rows: bva as any }} /></section>
      <BreakdownCard by={by} setBy={setBy} pick={pick} option={bd} rows={rows} filename="budget_breakdown.csv" />
    </div>
  );
}

// ---------------------------------------------------------------------------- Cost

/** Cost of the filtered plans (moved here from the plan page): planners and admins see the
 * business areas they hold that role in, tenant-wide admins every business area. */
export function CostTab({ data, pick }: { data: any; pick: Pick }) {
  const rows = (data.rows ?? []) as Row[];
  const cur = data.currency as string | null;
  const money = (v: number | null | undefined) => fmtMoney(v, cur);
  const x = series(rows, "Total Cost").map(([p]) => p);
  const vals = (m: string) => valuesAt(rows, m, x);
  const opt = useMemo(() => lineOpt(x, [
    { name: "Supply cost", data: vals("Supply Cost"), type: "bar", stack: "cost" },
    { name: "Overtime cost", data: vals("Overtime Cost"), type: "bar", stack: "cost" },
    { name: "Hiring cost", data: vals("Hiring Cost"), type: "bar", stack: "cost" },
    { name: "Cost of FTE gap", data: vals("Cost of FTE Gap") }]), [data]);
  const ba = (data.breakdown ?? []) as any[];
  const byBa = useMemo(() => barOpt(ba.map((r) => r.name), [
    { name: "Total cost", data: ba.map((r) => r.total_cost) }, { name: "Cost of FTE gap", data: ba.map((r) => r.gap_cost) }]), [data]);
  const hidden = (data.hidden_business_areas ?? []) as string[];
  const without = (data.plans_without_cost ?? []) as string[];
  const notes = (
    <>
      {hidden.length ? (
        <p className="forecast-muted hub-hint" role="note">
          Costs are shown to planners and admins of a business area only, so {hidden.join(", ")} {hidden.length === 1 ? "is" : "are"} left out.
        </p>
      ) : null}
      {without.length ? (
        <p className="forecast-muted hub-hint" role="note">
          No cost settings (or no conversion rate) for {without.length} plan(s): {without.slice(0, 5).join(", ")}{without.length > 5 ? " …" : ""}.
          Add them in <Link className="link-button" href="/settings#settings-cost">Settings › Cost</Link>.
        </p>
      ) : null}
    </>
  );
  if (!ba.length) {
    return (
      <div className="hub-tabpanel">
        <p className="forecast-muted">{hidden.length || without.length ? "No costs to show for these filters." : "No current plans match these filters."}</p>
        {notes}
      </div>
    );
  }
  return (
    <div className="hub-tabpanel">
      <div className="rollup-tiles">
        <div className="rollup-tile"><span>Total cost{cur ? ` (${cur})` : ""}</span><strong>{money(data.total_cost)}</strong></div>
        <div className={`rollup-tile ${(data.gap_cost ?? 0) > 0 ? "neg" : ""}`}><span>Cost of the FTE gap</span><strong>{money(data.gap_cost)}</strong></div>
        <div className="rollup-tile"><span>Plans with costs</span><strong>{(data.plans as any[]).length}</strong></div>
      </div>
      {notes}
      {(data.partial_periods ?? []).length ? (
        <p className="forecast-muted hub-hint" role="note">
          Only the days inside the date range are costed, so {(data.partial_periods as string[]).join(" and ")} {(data.partial_periods as string[]).length === 1 ? `is a part ${data.grain}` : `are part ${data.grain}s`}; totals are the same at every grain.
        </p>
      ) : null}
      <section className="section hub-card"><EChart title={`Cost by ${data.grain || "week"}`} option={opt} height={300}
        csv={{ filename: "cost_by_period.csv", rows: rows as any }} /></section>
      <section className="section hub-card">
        <EChart title="Cost by business area" option={byBa} height={280} onSelect={(n) => pick("ba", n)} csv={{ filename: "cost_by_business_area.csv", rows: ba }} />
      </section>
      <section className="section hub-card">
        <div className="rollup-section-head">
          <h4 className="ghanii" style={{ margin: 0 }}>Plans</h4>
          <button type="button" className="btn btn-light" onClick={() => downloadCsv("cost_plans.csv", data.plans)}>Export CSV</button>
        </div>
        <div className="table-wrap">
          <table className="table rollup-table">
            <thead><tr><th>Plan</th><th>Business Area</th><th>LOB</th><th>Site</th><th>Total cost</th><th>Cost of FTE gap</th></tr></thead>
            <tbody>
              {(data.plans as any[]).map((p) => (
                <tr key={p.plan_id}>
                  <td><Link className="link-button" href={`/plan/${p.plan_id}`}>{p.plan_name}</Link></td>
                  <td className="cell-text">{p.business_area}</td><td className="cell-text">{p.channel}</td><td className="cell-text">{p.site}</td>
                  <td>{money(p.total_cost)}</td><td className={p.gap_cost > 0 ? "cell-neg" : ""}>{money(p.gap_cost)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      <section className="section hub-card">
        <h4 className="ghanii" style={{ margin: "0 0 8px" }}>Cost by period{cur ? ` (${cur})` : ""}</h4>
        <DataTable data={rows as any} dateMode={data.grain === "month" ? "month" : "day"} />
      </section>
    </div>
  );
}

// ---------------------------------------------------------------------------- Data freshness & alerts

type AlertRow = { id: string; sig: string; level: string; kind: string; plan_id: number; plan_name: string; text: string; snoozed_until?: string };
const KIND_LABEL: Record<string, string> = {
  shortfall: "Shortfall", budget_variance: "Budget variance", achievement: "Hiring achievement",
  stale_demand: "FTE demand", stale_shrinkage: "Shrinkage upload", data_quality: "Data quality"
};

export function FreshnessTab({ data }: { data: any }) {
  const { notify } = useToast();
  const [active, setActive] = useState<AlertRow[]>(data.alerts);
  const [snoozed, setSnoozed] = useState<AlertRow[]>(data.snoozed ?? []);
  const [kind, setKind] = useState("");
  const [showSnoozed, setShowSnoozed] = useState(false);
  useEffect(() => { setActive(data.alerts); setSnoozed(data.snoozed ?? []); }, [data]);
  const t = data.thresholds;
  const kinds = [...new Set(active.map((a) => a.kind))];
  const picked = kinds.includes(kind) ? kind : "";      // its last alert may have been snoozed
  const shown = picked ? active.filter((a) => a.kind === picked) : active;
  const changed = () => window.dispatchEvent(new Event("cap:alerts-changed"));
  const snooze = async (a: AlertRow, days: number) => {
    try {
      const r = await apiPost<{ until: string }>("/api/alerts/snooze", { id: a.id, sig: a.sig, days });
      setActive((xs) => xs.filter((x) => x.id !== a.id));
      setSnoozed((xs) => [...xs, { ...a, snoozed_until: r.until }]);
      changed();
    } catch (e: any) {
      notify("error", e?.message || "Could not snooze the alert.");
    }
  };
  const unsnooze = async (a: AlertRow) => {
    try {
      await apiPost("/api/alerts/unsnooze", { id: a.id });
      setSnoozed((xs) => xs.filter((x) => x.id !== a.id));
      setActive((xs) => [...xs, a]);
      changed();
    } catch (e: any) {
      notify("error", e?.message || "Could not restore the alert.");
    }
  };
  return (
    <div className="hub-tabpanel">
      <section className="section hub-card">
        <div className="rollup-section-head">
          <h4 className="ghanii" style={{ margin: 0 }}>Alerts ({active.length})</h4>
          <Link className="link-button" href="/settings">Change thresholds in Settings</Link>
        </div>
        <p className="forecast-muted hub-hint">
          Organisation defaults: shortfall above {t.alert_shortfall_fte} FTE in the next 12 weeks · supply more than {t.alert_budget_variance_pct}% off budget ·
          hiring achievement below {t.alert_achievement_pct}% · shrinkage older than {t.alert_stale_days} days · FTE demand missing, or running out within 4 weeks and before the plan ends.
          A business area, LOB or site can set its own thresholds in Settings. Snoozing is just for you, and an alert comes back early if its numbers change.
        </p>
        {kinds.length > 1 ? (
          <div className="hub-alert-kinds" role="group" aria-label="Filter alerts by type">
            <button type="button" className="hub-chip" aria-pressed={!picked} onClick={() => setKind("")}>All ({active.length})</button>
            {kinds.map((k) => (
              <button key={k} type="button" className="hub-chip" aria-pressed={picked === k} onClick={() => setKind(k)}>
                {KIND_LABEL[k] ?? k} ({active.filter((a) => a.kind === k).length})
              </button>
            ))}
          </div>
        ) : null}
        {shown.length ? (
          <ul className="hub-alerts">
            {shown.map((a) => (
              <li key={a.id}>
                <span className={a.level === "red" ? "alert-red" : "alert-amber"}>{a.level === "red" ? "Action" : "Check"}</span>
                <span className="alert-text">{a.text}</span>
                <span className="alert-acts">
                  <Link className="link-button" href={alertHref(a)}>Open</Link>
                  <button type="button" className="link-button" onClick={() => void snooze(a, 7)} aria-label={`Snooze for 7 days: ${a.text}`}>Snooze 7d</button>
                  <button type="button" className="link-button" onClick={() => void snooze(a, 30)} aria-label={`Snooze for 30 days: ${a.text}`}>30d</button>
                </span>
              </li>
            ))}
          </ul>
        ) : <p className="forecast-muted">No active alerts for these filters.</p>}
        {snoozed.length ? (
          <div style={{ marginTop: 12 }}>
            <button type="button" className="link-button" aria-expanded={showSnoozed} onClick={() => setShowSnoozed((v) => !v)}>
              {showSnoozed ? "Hide" : "Show"} snoozed ({snoozed.length})
            </button>
            {showSnoozed ? (
              <ul className="hub-alerts" style={{ marginTop: 8 }}>
                {snoozed.map((a) => (
                  <li key={a.id}>
                    <span className="forecast-muted">Until {a.snoozed_until}</span>
                    <span className="alert-text">{a.text}</span>
                    <span className="alert-acts"><button type="button" className="link-button" onClick={() => void unsnooze(a)}>Unsnooze</button></span>
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}
      </section>
      <section className="section hub-card">
        <div className="rollup-section-head">
          <h4 className="ghanii" style={{ margin: 0 }}>Data quality of the latest loads</h4>
          <Link className="link-button" href="/settings#settings-uploads">Upload data</Link>
        </div>
        <p className="forecast-muted hub-hint">
          Every upload, API push and scheduled feed is checked before it reaches the plans. Rejected loads change nothing; loads with warnings are
          saved and flagged here and in the alerts above.
        </p>
        <DataQualityTable rows={data.data_quality ?? []} />
      </section>
      <section className="section hub-card">
        <div className="rollup-section-head">
          <h4 className="ghanii" style={{ margin: 0 }}>Data each plan uses</h4>
          <button type="button" className="btn btn-light" onClick={() => downloadCsv("data_freshness.csv", data.plans)}>Export CSV</button>
        </div>
        <div className="table-wrap">
          <table className="table rollup-table">
            <thead><tr><th>Plan</th><th>Status</th><th>FTE demand to</th><th>Budget to</th><th>Shrinkage to</th><th>Attrition to</th><th>Roster</th><th>Classes</th><th>Settings scopes</th></tr></thead>
            <tbody>
              {(data.plans as any[]).map((p) => (
                <tr key={p.plan_id}>
                  <td><Link className="link-button" href={`/plan/${p.plan_id}`}>{p.plan_name}</Link></td>
                  <td><span className={`rag rag--${p.status === "ok" ? "green" : p.status === "stale" ? "amber" : "red"}`}>{p.status === "ok" ? "Up to date" : p.status === "stale" ? "Stale" : "Missing"}</span></td>
                  <td>{p.demand_to ?? "—"}</td><td>{p.budget_to ?? "—"}</td><td>{p.shrinkage_to ?? "—"}</td><td>{p.attrition_to ?? "—"}</td>
                  <td>{p.roster}</td><td>{p.classes}</td><td>{p.settings}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
