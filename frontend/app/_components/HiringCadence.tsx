"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import Modal from "./Modal";
import EChart from "./EChart";
import { useGlobalLoader } from "./GlobalLoader";
import { useToast } from "./ToastProvider";
import LoadingOrRetry from "../settings/LoadingOrRetry";
import type { HubFilters } from "./HubFilterBar";
import { apiPost } from "../../lib/api";
import { downloadCsv } from "../../lib/csv";
import { parseFile } from "../../lib/parse";

type ClassRow = {
  plan_id: number; plan_name: string; business_area: string; sub_business_area: string; channel: string; location: string; site: string;
  class_reference: string; class_status: string; training_start: string; production_start: string; planned: number;
  requisitions: number | null; offers: number | null; offers_accepted: number | null; joined: number | null; early_dropouts: number | null;
  join_date: string | null; notes: string; started: boolean; achievement_pct: number | null; rag: string; updated_at: string | null;
  /** This caller may record this class's results (recruiter or higher in its business area; RD12-2). */
  can_edit?: boolean;
};
type Cadence = {
  window: { start: string; end: string };
  alerts: { alert_achievement_pct: number };
  kpis: { planned_hires: number; further_hiring_need: number; in_pipeline: number; joined: number; achievement_pct: number | null;
    classes: number; classes_at_risk: number };
  funnel: Array<{ stage: string; value: number }>;
  weekly: Array<{ week: string; planned: number; joined: number; hiring_need: number }>;
  classes: ClassRow[];
  /** Some class can be edited (shows the upload and Save controls). */
  can_edit: boolean;
};

const EDIT_FIELDS: Array<[keyof ClassRow, string]> = [
  ["requisitions", "Requisitions"], ["offers", "Offers"], ["offers_accepted", "Accepted"], ["joined", "Joined"], ["early_dropouts", "Early drop-outs (left during training)"]
];
const RAG_LABEL: Record<string, string> = { green: "On track", amber: "Watch", red: "At risk", upcoming: "Upcoming", "n/a": "—" };
const key = (r: { plan_id: number; class_reference: string }) => `${r.plan_id}|${r.class_reference}`;
const fmt = (v: number | null | undefined, d = 0) => (v === null || v === undefined ? "—" : v.toLocaleString(undefined, { maximumFractionDigits: d }));

export default function HiringCadence({ filters, onFilter }: { filters: HubFilters; onFilter?: (k: keyof HubFilters, v: string) => void }) {
  const { setLoading } = useGlobalLoader();
  const { notify } = useToast();
  const [data, setData] = useState<Cadence | null>(null);
  const [edits, setEdits] = useState<Record<string, Partial<ClassRow>>>({});
  const [failed, setFailed] = useState(false);
  const [version, setVersion] = useState(0);   // +1 loads again (after a save, or Try again)
  const [ragFilter, setRagFilter] = useState<string>("");

  useEffect(() => {
    let live = true;   // an older answer never replaces a newer one, or what was typed since
    setLoading(true);
    setFailed(false);
    apiPost<Cadence>("/api/hiring/cadence", filters)
      .then((d) => { if (live) { setData(d); } })
      .catch((e) => {
        if (!live) return;
        setData(null);   // not the previous filters' figures
        setFailed(true);
        notify("error", e?.message || "Could not load hiring cadence.");
      })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; setLoading(false); };
  }, [filters, version, notify, setLoading]);

  const [uploaded, setUploaded] = useState<Array<Record<string, unknown>> | null>(null);   // read, not saved yet
  const save = async (rows: Array<Record<string, unknown>>, mode: "append" | "replace" = "append") => {
    if (!rows.length) return;
    setLoading(true);
    try {
      const res = await apiPost<{ rows: number }>("/api/hiring/actuals", { rows, mode });
      notify("success", `Saved hiring results for ${res.rows} class${res.rows === 1 ? "" : "es"}.`);
      setVersion((v) => v + 1);
      return true;
    } catch (e: any) {
      notify("error", e?.message || "Could not save hiring results.");
    } finally {
      setLoading(false);
    }
  };
  // What was typed stays until it is saved: other filters or an uploaded file do not drop it.
  const saveEdits = async () => {
    const sent = edits;
    const ok = await save(Object.entries(sent).map(([k, v]) => {
      const [plan_id, ...ref] = k.split("|");
      return { plan_id: Number(plan_id), class_reference: ref.join("|"), ...v };
    }));
    if (ok) setEdits((now) => Object.fromEntries(Object.entries(now).filter(([k, v]) => sent[k] !== v)));
  };
  const upload = async (file: File) => {
    try {
      const rows = await parseFile(file);
      const allowed = ["plan_id", "class_reference", "requisitions", "offers", "offers_accepted", "joined", "early_dropouts", "join_date", "notes"];
      const clean = rows.filter((r) => r.plan_id && r.class_reference)
        .map((r) => Object.fromEntries(Object.entries(r).filter(([k, v]) => allowed.includes(k) && v !== undefined)));
      if (!clean.length) {
        notify("error", "No rows with plan_id and class_reference were found. Start from the template.");
        return;
      }
      setUploaded(clean);
    } catch (e: any) {
      notify("error", e?.message || "Could not read the file.");
    }
  };

  const funnelOption = useMemo(() => data ? {
    tooltip: { trigger: "item", formatter: "{b}: {c}" },
    legend: { show: false },
    series: [{ type: "funnel", sort: "none", left: "4%", width: "52%", top: 8, bottom: 8, minSize: "18%", gap: 2,
      label: { show: true, position: "right", formatter: "{b}  {c}", fontSize: 12 },
      labelLine: { length: 12 },
      data: data.funnel.map((f) => ({ name: f.stage, value: Math.round(f.value) })) }]
  } : null, [data]);
  const weeklyOption = useMemo(() => data ? {
    tooltip: { trigger: "axis" },
    legend: { top: 0 },
    grid: { left: 44, right: 16, top: 40, bottom: 28 },
    xAxis: { type: "category", data: data.weekly.map((w) => w.week) },
    yAxis: { type: "value" },
    series: [
      { name: "Planned hires", type: "bar", data: data.weekly.map((w) => w.planned), barMaxWidth: 18 },
      { name: "Joined", type: "bar", data: data.weekly.map((w) => w.joined), barMaxWidth: 18 },
      { name: "Remaining hiring need (FTE)", type: "line", data: data.weekly.map((w) => w.hiring_need), smooth: true, symbolSize: 5 }
    ]
  } : null, [data]);
  const ragOption = useMemo(() => {
    if (!data) return null;
    const bySite = new Map<string, Record<string, number>>();
    data.classes.forEach((c) => {
      const s = c.site || "(no site)";
      const m = bySite.get(s) ?? {};
      m[c.rag] = (m[c.rag] ?? 0) + 1;
      bySite.set(s, m);
    });
    const sites = [...bySite.keys()].sort();
    const colors: Record<string, string> = { green: "#16a34a", amber: "#d97706", red: "#dc2626", upcoming: "#94a3b8" };
    return {
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
      legend: { top: 0 },
      grid: { left: 90, right: 16, top: 36, bottom: 24 },
      xAxis: { type: "value", minInterval: 1 },
      yAxis: { type: "category", data: sites },
      series: ["green", "amber", "red", "upcoming"].map((r) => ({
        name: RAG_LABEL[r], type: "bar", stack: "rag", itemStyle: { color: colors[r] }, barMaxWidth: 22,
        data: sites.map((s) => bySite.get(s)?.[r] ?? 0)
      }))
    };
  }, [data]);

  if (!data) return <LoadingOrRetry failed={failed} onRetry={() => setVersion((v) => v + 1)} />;
  const k = data.kpis;
  const tiles = [
    { label: "Planned hires", value: fmt(k.planned_hires), hint: "Graduates in plan classes starting in the window" },
    { label: "Further hiring need", value: fmt(k.further_hiring_need, 1), hint: "Peak shortfall per plan still left after those classes (FTE)", tone: k.further_hiring_need > 0 ? "neg" : "" },
    { label: "In pipeline", value: fmt(k.in_pipeline), hint: "Accepted offers for classes not started yet" },
    { label: "Joined", value: fmt(k.joined) },
    { label: "Recruitment achievement", value: k.achievement_pct === null ? "—" : `${fmt(k.achievement_pct, 1)}%`,
      hint: "Joined ÷ planned, classes already started", tone: k.achievement_pct === null ? "" : k.achievement_pct < data.alerts.alert_achievement_pct ? "neg" : "pos" },
    { label: "Classes at risk", value: `${k.classes_at_risk} / ${k.classes}`, tone: k.classes_at_risk ? "neg" : "" }
  ];
  const rows = ragFilter ? data.classes.filter((c) => c.rag === ragFilter) : data.classes;
  const dirty = Object.keys(edits).length;
  const hidden = dirty - rows.filter((r) => key(r) in edits).length;
  const val = (r: ClassRow, f: keyof ClassRow) => (key(r) in edits && f in edits[key(r)] ? edits[key(r)][f] : r[f]) as any;
  const edit = (r: ClassRow, f: keyof ClassRow, v: string) =>
    setEdits((prev) => ({ ...prev, [key(r)]: { ...prev[key(r)], [f]: v === "" ? null : f === "join_date" || f === "notes" ? v : Number(v) } }));

  return (
    <div className="hiring">
      {uploaded ? (
        <Modal className="ws-modal ws-modal-sm" role="alertdialog" onClose={() => setUploaded(null)}>
          <div className="ws-modal-header"><h3>Save uploaded hiring results</h3></div>
          <div className="ws-modal-body">
            <p style={{ margin: 0 }}>
              The file has {uploaded.length} class{uploaded.length === 1 ? "" : "es"}. <strong>Append</strong> adds or updates these classes and
              keeps every other saved result. <strong>Replace</strong> first deletes the entire existing hiring results of the{" "}
              {new Set(uploaded.map((r) => String(r.plan_id))).size} plan(s) in the file, also for classes the file does not name.
            </p>
          </div>
          <div className="ws-modal-footer">
            <button type="button" className="btn btn-light" data-autofocus onClick={() => setUploaded(null)}>Cancel</button>
            <button type="button" className="btn btn-danger" onClick={() => { setUploaded(null); void save(uploaded, "replace"); }}>Replace</button>
            <button type="button" className="btn btn-primary" onClick={() => { setUploaded(null); void save(uploaded, "append"); }}>Append</button>
          </div>
        </Modal>
      ) : null}
      <div className="rollup-tiles hiring-tiles">
        {tiles.map((t) => (
          <div key={t.label} className={`rollup-tile ${t.tone ?? ""}`} title={t.hint}>
            <span>{t.label}</span>
            <strong>{t.value}</strong>
            {t.hint ? <small>{t.hint}</small> : null}
          </div>
        ))}
      </div>
      <div className="hub-grid">
        <section className="section hub-card">
          <EChart title="Hiring funnel" option={funnelOption!} height={280} csv={{ filename: "hiring_funnel.csv", rows: data.funnel }} />
        </section>
        <section className="section hub-card">
          <EChart title="Planned vs joined by week" option={weeklyOption!} height={280} csv={{ filename: "hiring_weekly.csv", rows: data.weekly }} />
        </section>
        <section className="section hub-card">
          <EChart title="Class status by site" option={ragOption!} height={280}
            onSelect={onFilter ? (name) => onFilter("site", name === "(no site)" ? "" : name) : undefined}
            csv={{ filename: "hiring_classes.csv", rows: data.classes as any }} />
          {onFilter ? <p className="forecast-muted hub-hint">Click a site to filter the dashboard.</p> : null}
        </section>
      </div>

      <section className="section hub-card">
        <div className="rollup-section-head">
          <h4 className="ghanii" style={{ margin: 0 }}>Classes</h4>
          <div className="hub-actions">
            <label className="hub-filter hub-filter-inline">
              <span>Status</span>
              <select className="select" aria-label="Status" value={ragFilter} onChange={(e) => setRagFilter(e.target.value)}>
                <option value="">All</option>
                {Object.entries(RAG_LABEL).filter(([r]) => r !== "n/a").map(([r, l]) => <option key={r} value={r}>{l}</option>)}
              </select>
            </label>
            <button type="button" className="btn btn-light" onClick={() => downloadCsv("hiring_results_template.csv", data.classes.filter((c) => !data.can_edit || c.can_edit !== false).map((c) => ({
              plan_id: c.plan_id, plan_name: c.plan_name, site: c.site, class_reference: c.class_reference, training_start: c.training_start,
              planned: c.planned, requisitions: c.requisitions ?? "", offers: c.offers ?? "", offers_accepted: c.offers_accepted ?? "",
              joined: c.joined ?? "", early_dropouts: c.early_dropouts ?? "", join_date: c.join_date ?? "", notes: c.notes
            })))}>Download template</button>
            {data.can_edit ? (
              <>
                <label className="btn btn-light hub-upload">
                  Upload results
                  <input type="file" accept=".csv,.xlsx" className="visually-hidden"
                    onChange={(e) => { const f = e.currentTarget.files?.[0]; e.currentTarget.value = ""; if (f) void upload(f); }} />
                </label>
                <button type="button" className="btn btn-primary" disabled={!dirty} onClick={() => void saveEdits()}>
                  Save {dirty ? `${dirty} change${dirty === 1 ? "" : "s"}${hidden ? ` (${hidden} not shown)` : ""}` : "changes"}
                </button>
              </>
            ) : null}
          </div>
        </div>
        <p className="forecast-muted" style={{ margin: "6px 0 10px" }}>
          Requirement comes from the capacity plans; HR records results per class. Recorded joiners (minus early drop-outs) replace
          the planned graduates in the plan&apos;s supply. Status: joined (started classes) or accepted offers or people already joined, whichever is more (upcoming), against planned —
          on track ≥ 95%, watch ≥ {data.alerts.alert_achievement_pct}%, at risk below.
          {data.can_edit ? (rows.some((r) => r.can_edit === false) ? " Classes of business areas you can only read show their results without edit boxes." : "")
            : " You have read-only access."}
        </p>
        <div className="table-wrap">
          <table className="table hiring-table">
            <thead>
              <tr>
                <th>Status</th><th>Plan</th><th>Site</th><th>Class</th><th>Training start</th><th>Planned</th>
                {EDIT_FIELDS.map(([, l]) => <th key={l}>{l}</th>)}<th>Join date</th><th>Achievement</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={key(r)} className={key(r) in edits ? "hiring-dirty" : ""}>
                  <td><span className={`rag rag--${r.rag.replace("/", "")}`}>{RAG_LABEL[r.rag] ?? r.rag}</span></td>
                  <td><Link className="link-button" href={`/plan/${r.plan_id}`}>{r.plan_name}</Link></td>
                  <td>{r.site}</td>
                  <td>{r.class_reference}</td>
                  <td>{r.training_start}</td>
                  <td>{fmt(r.planned)}</td>
                  {EDIT_FIELDS.map(([f, l]) => (
                    <td key={f}>
                      {data.can_edit && r.can_edit !== false ? (
                        <input className="input input-num" type="number" min={0} step={1} value={val(r, f) ?? ""}
                          aria-label={`${l} for ${r.class_reference}`} onChange={(e) => edit(r, f, e.target.value)} />
                      ) : fmt(r[f] as number | null)}
                    </td>
                  ))}
                  <td>
                    {data.can_edit && r.can_edit !== false ? (
                      <input className="input" type="date" value={val(r, "join_date") ?? ""} aria-label={`Join date for ${r.class_reference}`}
                        onChange={(e) => edit(r, "join_date", e.target.value)} />
                    ) : r.join_date ?? "—"}
                  </td>
                  <td>{r.achievement_pct === null ? "—" : `${fmt(r.achievement_pct, 1)}%`}</td>
                </tr>
              ))}
              {!rows.length ? <tr><td colSpan={13} className="forecast-muted">No new-hire classes in this window. Classes are added inside each capacity plan (New Hire tab).</td></tr> : null}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
