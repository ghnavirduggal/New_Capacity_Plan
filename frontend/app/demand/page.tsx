"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import AppShell from "../_components/AppShell";
import DataTable from "../_components/DataTable";
import SupplyDemandChart from "../_components/SupplyDemandChart";
import { useGlobalLoader } from "../_components/GlobalLoader";
import { useToast } from "../_components/ToastProvider";
import { apiGet, apiPost } from "../../lib/api";
import { downloadCsv, parseCsv } from "../../lib/csv";
import { parseExcelFile } from "../../lib/excel";

/**
 * FTE Demand — the forecasting team shares FTE demand; planners load it here
 * per scope (Business Area / Sub Business Area / Channel / Site) and it feeds
 * every "FTE Demand Based" plan for that scope.
 *
 * Provide productive FTE, total FTE (incl. shrinkage) or both. Edit either one
 * and the other is recalculated from the row's shrinkage %:
 *   total = productive / (1 − shrinkage)      productive = total × (1 − shrinkage)
 * Demand can be interval (voice/chat only), day, week or month; plans are
 * built at the grain the demand arrives in and roll up to coarser views.
 */

type Grain = "interval" | "day" | "week" | "month";
type Row = { date: string; interval?: string; productive_fte?: number | null; total_fte?: number | null; shrinkage_pct?: number | null };
type ScopeSummary = { scope_key: string; rows: number; grain?: string; start?: string; end?: string; updated_at?: string };
type Options = { business_areas?: string[]; sub_business_areas?: string[]; channels?: string[]; sites?: string[] };

const CHANNELS = ["Voice", "Back Office", "Chat", "Outbound"];
const GRAIN_LABEL: Record<Grain, string> = { interval: "Interval", day: "Daily", week: "Weekly", month: "Monthly" };

function num(v: any): number | null {
  if (v === null || v === undefined || String(v).trim() === "") return null;
  const n = Number(String(v).replace(/,/g, "").replace(/%$/, ""));
  return Number.isFinite(n) ? n : null;
}

function round(v: number | null | undefined, d = 2) {
  if (v === null || v === undefined || !Number.isFinite(v)) return null;
  const f = 10 ** d;
  return Math.round(v * f) / f;
}

function mondayOf(iso: string) {
  const d = new Date(`${iso}T00:00:00`);
  const day = (d.getDay() + 6) % 7;
  d.setDate(d.getDate() - day);
  return d.toISOString().slice(0, 10);
}

export default function DemandPage() {
  const { setLoading } = useGlobalLoader();
  const { notify } = useToast();

  const [options, setOptions] = useState<Options>({});
  const [ba, setBa] = useState("");
  const [sba, setSba] = useState("");
  const [channel, setChannel] = useState("Voice");
  const [site, setSite] = useState("");
  const [defaultShrink, setDefaultShrink] = useState<number>(30);
  const [templateGrain, setTemplateGrain] = useState<Grain>("week");
  const [rows, setRows] = useState<Row[]>([]);
  const [grain, setGrain] = useState<Grain | "">("");
  const [mode, setMode] = useState<"replace" | "append">("replace");
  const [message, setMessage] = useState("");
  const [scopes, setScopes] = useState<ScopeSummary[]>([]);
  const [dirty, setDirty] = useState(false);
  const [linkedPlans, setLinkedPlans] = useState<Array<{ id: number; plan_name: string; status: string; start_week: string; end_week: string; site: string }>>([]);

  const scopeReady = Boolean(ba.trim() && sba.trim() && channel.trim());
  const isBackOffice = channel === "Back Office";

  const loadOptions = useCallback(async (selBa?: string) => {
    try {
      const q = selBa ? `?ba=${encodeURIComponent(selBa)}` : "";
      setOptions(await apiGet<Options>(`/api/forecast/headcount/options${q}`));
    } catch {
      /* pickers fall back to free text */
    }
  }, []);

  const loadScopes = useCallback(async () => {
    try {
      const res = await apiGet<{ scopes?: ScopeSummary[] }>("/api/demand");
      setScopes(res.scopes ?? []);
    } catch (e: any) {
      notify("error", e?.message || "Could not load demand scopes.");
    }
  }, [notify]);

  useEffect(() => {
    void loadOptions();
    void loadScopes();
  }, [loadOptions, loadScopes]);

  useEffect(() => {
    if (ba) void loadOptions(ba);
  }, [ba, loadOptions]);

  useEffect(() => {
    if (isBackOffice && templateGrain === "interval") setTemplateGrain("day");
  }, [isBackOffice, templateGrain]);

  // FTE Demand Based plans that use the demand for the selected scope.
  useEffect(() => {
    if (!ba.trim() || !sba.trim() || !channel.trim()) {
      setLinkedPlans([]);
      return;
    }
    const t = setTimeout(() => {
      const q = new URLSearchParams({ ba: ba.trim(), sba: sba.trim(), channel, status: "current" });
      if (site.trim()) q.set("site", site.trim());
      apiGet<{ plans?: Array<Record<string, any>> }>(`/api/planning/plan?${q.toString()}`)
        .then((res) =>
          setLinkedPlans(
            (res.plans ?? [])
              .filter((p) => p.plan_type === "FTE Demand Based")
              .map((p) => ({ id: p.id, plan_name: p.plan_name, status: p.status, start_week: p.start_week, end_week: p.end_week, site: p.site }))
          )
        )
        .catch(() => setLinkedPlans([]));
    }, 300);
    return () => clearTimeout(t);
  }, [ba, sba, channel, site]);

  const loadSaved = async (key?: string) => {
    const [b, s, c, st] = key ? key.split("|") : [ba, sba, channel, site];
    if (!b || !s || !c) return;
    if (key) {
      setBa(b);
      setSba(s);
      setChannel(c);
      setSite(st || "");
    }
    setLoading(true);
    try {
      const q = new URLSearchParams({ ba: b, sba: s, channel: c, site: st || "" });
      const res = await apiGet<{ rows?: Row[]; grain?: Grain }>(`/api/demand/rows?${q.toString()}`);
      setRows((res.rows ?? []).map(({ date, interval, productive_fte, total_fte, shrinkage_pct }) => ({ date, interval, productive_fte, total_fte, shrinkage_pct })));
      setGrain(res.grain ?? "");
      setDirty(false);
      setMessage(res.rows?.length ? `Loaded ${res.rows.length} saved rows.` : "No demand saved for this scope yet.");
    } catch (e: any) {
      notify("error", e?.message || "Could not load demand.");
    } finally {
      setLoading(false);
    }
  };

  const handleFile = async (file?: File | null) => {
    if (!file) return;
    if (file.size > 10 * 1024 * 1024) {
      notify("error", "File is larger than 10 MB.");
      return;
    }
    setLoading(true);
    try {
      const ext = file.name.split(".").pop()?.toLowerCase();
      const parsed = ext === "xlsx" || ext === "xls" ? await parseExcelFile(file) : parseCsv(await file.text());
      const res = await apiPost<{ rows: Row[]; grain: Grain; count: number }>("/api/demand/preview", {
        scope: { business_area: ba, sub_business_area: sba, channel, site },
        rows: parsed,
        default_shrinkage_pct: defaultShrink
      });
      setRows(res.rows.map(({ date, interval, productive_fte, total_fte, shrinkage_pct }) => ({ date, interval, productive_fte, total_fte, shrinkage_pct })));
      setGrain(res.grain);
      setDirty(true);
      setMessage(`Parsed ${res.count} ${GRAIN_LABEL[res.grain].toLowerCase()} rows from ${file.name}. Review, then save.`);
    } catch (e: any) {
      notify("error", e?.message || "Could not read the file.");
      setMessage("Upload failed.");
    } finally {
      setLoading(false);
    }
  };

  // Two-way productive <-> total recalculation on edit.
  const editCell = (idx: number, field: "productive_fte" | "total_fte" | "shrinkage_pct", raw: string) => {
    setRows((prev) => {
      const next = [...prev];
      const row = { ...next[idx] };
      const v = num(raw);
      const shrink = (field === "shrinkage_pct" ? v : num(row.shrinkage_pct)) ?? defaultShrink;
      const s = Math.min(Math.max(shrink, 0), 99) / 100;
      if (field === "productive_fte") {
        row.productive_fte = v;
        row.total_fte = v === null ? row.total_fte : round(v / (1 - s), 4);
      } else if (field === "total_fte") {
        row.total_fte = v;
        row.productive_fte = v === null ? row.productive_fte : round(v * (1 - s), 4);
      } else {
        row.shrinkage_pct = v;
        if (num(row.productive_fte) !== null) row.total_fte = round(Number(row.productive_fte) / (1 - s), 4);
      }
      next[idx] = row;
      return next;
    });
    setDirty(true);
  };

  const save = async () => {
    if (!scopeReady) {
      notify("warning", "Choose Business Area, Sub Business Area and Channel first.");
      return;
    }
    if (!rows.length) {
      notify("warning", "There are no rows to save.");
      return;
    }
    setLoading(true);
    try {
      const res = await apiPost<{ grain: Grain; count: number; rows: Row[] }>("/api/demand", {
        scope: { business_area: ba, sub_business_area: sba, channel, site },
        rows,
        mode,
        default_shrinkage_pct: defaultShrink
      });
      setGrain(res.grain);
      setDirty(false);
      setMessage(`Saved ${res.count} ${GRAIN_LABEL[res.grain].toLowerCase()} rows. FTE Demand Based plans for this scope now use it.`);
      notify("success", "FTE demand saved.");
      void loadScopes();
    } catch (e: any) {
      notify("error", e?.message || "Save failed.");
    } finally {
      setLoading(false);
    }
  };

  const downloadTemplate = async () => {
    try {
      const res = await apiGet<{ rows?: Array<Record<string, any>> }>(
        `/api/demand/template?grain=${templateGrain}&channel=${encodeURIComponent(channel)}`
      );
      downloadCsv(`fte_demand_${templateGrain}_template.csv`, res.rows ?? []);
    } catch (e: any) {
      notify("error", e?.message || "Could not download template.");
    }
  };

  // Roll-up for the chart, using the same hours-based conversion as the plan
  // engine: FTE x hours-per-FTE of the input grain -> hours; period FTE = hours /
  // paid hours per FTE in the period. Assumes 30-min intervals, 8 h days and a
  // 40 h week; plan detail uses each plan's exact settings.
  const chart = useMemo(() => {
    if (!rows.length || !grain) return null;
    const factor: Record<Grain, number> = { interval: 0.5, day: 8, week: 40, month: (40 * 52) / 12 };
    const monthly = grain === "month";
    const periodHours = monthly ? (40 * 52) / 12 : 40;
    const buckets = new Map<string, { p: number; t: number }>();
    rows.forEach((r) => {
      const key = monthly ? `${r.date.slice(0, 7)}-01` : mondayOf(r.date);
      const cur = buckets.get(key) ?? { p: 0, t: 0 };
      cur.p += Number(r.productive_fte ?? 0) * factor[grain];
      cur.t += Number(r.total_fte ?? 0) * factor[grain];
      buckets.set(key, cur);
    });
    const xs = Array.from(buckets.keys()).sort();
    return {
      x: xs,
      series: [
        { name: "Productive FTE", points: xs.map((x) => ({ x, y: round(buckets.get(x)!.p / periodHours) })) },
        { name: "Total FTE (incl. shrinkage)", points: xs.map((x) => ({ x, y: round(buckets.get(x)!.t / periodHours) })) }
      ]
    };
  }, [rows, grain]);

  const preview = rows.slice(0, 500);

  return (
    <AppShell crumbs="CAP-CONNECT / FTE Demand">
      <div className="budget-page">
        <h4 className="ghanii">FTE Demand</h4>
        <section className="section budget-card">
          <p className="muted" style={{ marginTop: 0 }}>
            Load the FTE demand shared by the forecasting team. Give productive FTE, total FTE (including shrinkage) or both —
            whichever is missing is calculated from the shrinkage %. Interval demand is accepted for Voice and Chat; Back Office
            demand can be daily, weekly or monthly. Plans of type <strong>FTE Demand Based</strong> for the same scope use this
            demand and are calculated at the grain it arrives in.
          </p>
          <div className="budget-scope-row">
            <div>
              <div className="label">Business Area</div>
              <input className="input" list="dm-ba" value={ba} onChange={(e) => setBa(e.target.value)} placeholder="Business Area" maxLength={200} />
              <datalist id="dm-ba">{(options.business_areas ?? []).map((v) => <option key={v} value={v} />)}</datalist>
            </div>
            <div>
              <div className="label">Sub Business Area</div>
              <input className="input" list="dm-sba" value={sba} onChange={(e) => setSba(e.target.value)} placeholder="Sub Business Area" maxLength={200} />
              <datalist id="dm-sba">{(options.sub_business_areas ?? []).map((v) => <option key={v} value={v} />)}</datalist>
            </div>
            <div>
              <div className="label">Channel</div>
              <select className="select" value={channel} onChange={(e) => setChannel(e.target.value)}>
                {CHANNELS.map((c) => <option key={c} value={c}>{c}</option>)}
              </select>
            </div>
            <div>
              <div className="label">Site (optional)</div>
              <input className="input" list="dm-site" value={site} onChange={(e) => setSite(e.target.value)} placeholder="Site" maxLength={200} />
              <datalist id="dm-site">{(options.sites ?? []).map((v) => <option key={v} value={v} />)}</datalist>
            </div>
          </div>

          <div className="budget-row" style={{ marginTop: 16 }}>
            <div>
              <div className="label">Default shrinkage %</div>
              <input className="input" type="number" min={0} max={95} step={0.5} value={defaultShrink}
                onChange={(e) => setDefaultShrink(Math.min(Math.max(Number(e.target.value) || 0, 0), 95))} />
            </div>
            <div>
              <div className="label">Template grain</div>
              <select className="select" value={templateGrain} onChange={(e) => setTemplateGrain(e.target.value as Grain)}>
                {(Object.keys(GRAIN_LABEL) as Grain[]).filter((g) => !(isBackOffice && g === "interval")).map((g) => (
                  <option key={g} value={g}>{GRAIN_LABEL[g]}</option>
                ))}
              </select>
            </div>
            <div>
              <button className="btn btn-outline budget-template" type="button" onClick={downloadTemplate}>Download Template</button>
            </div>
            <div>
              <label className="upload-box budget-upload">
                <input type="file" accept=".csv,.xlsx" style={{ display: "none" }} onChange={(e) => { void handleFile(e.target.files?.[0]); e.target.value = ""; }} />
                <span>⬆️ Upload CSV/Excel</span>
              </label>
            </div>
            <div>
              <button className="btn btn-light" type="button" disabled={!scopeReady} onClick={() => void loadSaved()}>Load saved</button>
            </div>
          </div>

          <div className="budget-row" style={{ marginTop: 12, alignItems: "center" }}>
            <div>
              <span className="label">Detected grain: </span>
              <strong>{grain ? GRAIN_LABEL[grain] : "—"}</strong>
              {rows.length ? <span className="muted"> · {rows.length.toLocaleString()} rows{dirty ? " · unsaved changes" : ""}</span> : null}
            </div>
            <div>
              <select className="select" aria-label="Save mode" value={mode} onChange={(e) => setMode(e.target.value as "replace" | "append")}>
                <option value="replace">Replace saved demand</option>
                <option value="append">Append / update dates</option>
              </select>
            </div>
            <div>
              <button className="btn btn-primary" type="button" onClick={save} disabled={!rows.length}>Save FTE Demand</button>
            </div>
          </div>
          {message ? <div className="budget-message">{message}</div> : null}

          {scopeReady ? (
            <div className="demand-linked">
              <div className="label" style={{ fontWeight: 600 }}>FTE Demand Based plans using this scope</div>
              {linkedPlans.length ? (
                <ul>
                  {linkedPlans.map((p) => (
                    <li key={p.id}>
                      <Link href={`/plan/${p.id}`} className="link-button">{p.plan_name}</Link>
                      <span className="forecast-muted"> · {p.site || "all sites"} · {p.start_week} to {p.end_week}</span>
                    </li>
                  ))}
                </ul>
              ) : (
                <div className="forecast-muted">
                  No current FTE Demand Based plan for this scope yet. Create one in the Planning Workspace with the same Business Area,
                  Sub Business Area, Channel{site.trim() ? " and Site" : ""}.
                </div>
              )}
              <Link className="btn btn-light" style={{ marginTop: 8 }}
                href={`/rollup?dim=business&grain=week&ba=${encodeURIComponent(ba.trim())}&sba=${encodeURIComponent(sba.trim())}`}>
                View roll-up for {sba.trim()}
              </Link>
            </div>
          ) : null}

          {chart ? (
            <div style={{ marginTop: 16 }}>
              <div className="label">{grain === "month" ? "Monthly" : "Weekly"} FTE (assumes 30-min intervals, 8 h day, 40 h week; plan detail uses each plan&apos;s settings)</div>
              <SupplyDemandChart
                periods={chart.x}
                series={{
                  required: chart.series[1].points.map((pt) => pt.y),
                  supply: chart.series[0].points.map((pt) => pt.y)
                }}
                dateMode={grain === "month" ? "month" : "week"}
                labels={{ required: "Total FTE (incl. shrinkage)", supply: "Productive FTE" }}
                title="FTE demand"
                demandOnly
                height={260}
              />
            </div>
          ) : null}

          <div className="budget-table" style={{ marginTop: 16 }}>
            {preview.length ? (
              <div className="table-wrap">
                <table className="table">
                  <thead>
                    <tr>
                      <th>Date</th>
                      {grain === "interval" ? <th>Interval</th> : null}
                      <th>Productive FTE</th>
                      <th>Total FTE (incl. shrinkage)</th>
                      <th>Shrinkage %</th>
                    </tr>
                  </thead>
                  <tbody>
                    {preview.map((r, idx) => (
                      <tr key={`${r.date}-${r.interval ?? ""}-${idx}`}>
                        <td>{r.date}</td>
                        {grain === "interval" ? <td>{r.interval}</td> : null}
                        {(["productive_fte", "total_fte", "shrinkage_pct"] as const).map((f) => (
                          <td key={f}>
                            <input className="input" type="number" step="0.01" min={0} aria-label={`${f} ${r.date}`}
                              value={r[f] ?? ""} onChange={(e) => editCell(idx, f, e.target.value)} style={{ minWidth: 90 }} />
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
                {rows.length > preview.length ? <div className="muted">Showing the first {preview.length} of {rows.length} rows; all rows are saved.</div> : null}
              </div>
            ) : (
              <DataTable data={[]} emptyLabel="Upload a file or load saved demand to see rows" />
            )}
          </div>
        </section>

        <section className="section budget-card" style={{ marginTop: 16 }}>
          <h4 className="ghanii" style={{ marginTop: 0 }}>Saved demand by scope</h4>
          {scopes.length ? (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr><th>Scope (BA | Sub BA | Channel | Site)</th><th>Grain</th><th>Rows</th><th>From</th><th>To</th><th>Updated</th><th /></tr>
                </thead>
                <tbody>
                  {scopes.map((s) => (
                    <tr key={s.scope_key}>
                      <td>{s.scope_key}</td>
                      <td>{s.grain ? GRAIN_LABEL[s.grain as Grain] ?? s.grain : "—"}</td>
                      <td>{s.rows.toLocaleString()}</td>
                      <td>{s.start ?? "—"}</td>
                      <td>{s.end ?? "—"}</td>
                      <td>{s.updated_at ? new Date(s.updated_at).toLocaleString() : "—"}</td>
                      <td><button className="btn btn-light" type="button" onClick={() => void loadSaved(s.scope_key)}>Open</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <DataTable data={[]} emptyLabel="No FTE demand loaded yet" />
          )}
        </section>
      </div>
    </AppShell>
  );
}
