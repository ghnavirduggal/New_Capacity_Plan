"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import ConfirmDialog from "../_components/ConfirmDialog";
import DataTable from "../_components/DataTable";
import SupplyDemandChart from "../_components/SupplyDemandChart";
import { useGlobalLoader } from "../_components/GlobalLoader";
import { useToast } from "../_components/ToastProvider";
import { apiGet, apiPost } from "../../lib/api";
import { addDaysIso, localMondayIso } from "../../lib/dates";
import { downloadCsv } from "../../lib/csv";
import { TENANT_ADMIN_NOTE, useMe } from "../../lib/me";
import { parseFile } from "../../lib/parse";
import DataQualityTable, { DqIssues, type DqDataset, type DqIssue } from "../_components/DataQualityTable";

/**
 * One place to upload every kind of planning data. Pick what you are
 * updating, then the same steps for all: template -> upload -> preview -> save.
 * Shrinkage and attrition stay on their own page because they process raw WFM
 * exports.
 */

type ScopeMode = "global" | "location" | "hier";
type Scope = { location: string; businessArea: string; subBusinessArea: string; channel: string; site: string };
type ItemKey = "volume" | "fte_demand" | "billable" | "budget" | "holidays" | "headcount" | "shift";

const ITEMS: Array<{ key: ItemKey; label: string; help: string; needsHier: boolean }> = [
  { key: "volume", label: "Volume & AHT/SUT", help: "Calls, chats or items with handle time, by interval or day: forecast, actual or tactical. Feeds Volume Based plans.", needsHier: true },
  { key: "fte_demand", label: "FTE demand", help: "Productive and/or total FTE from the forecasting team at interval (voice/chat), day, week or month. Feeds FTE Demand Based plans.", needsHier: true },
  { key: "billable", label: "Billable hours / transactions", help: "Billable hours, transactions or FTE by day or week. Feeds Billable Hours and Billable Transaction plans.", needsHier: true },
  { key: "budget", label: "Budget", help: "Weekly budgeted headcount and AHT/SUT. Feeds Budget vs Actual and the budget variance alert.", needsHier: true },
  { key: "holidays", label: "Holidays", help: "Public holidays for the chosen scope (global, location or team), each closed (default: staff paid but not available, demand moves to the other working days) or open (the centre works; only leave is not placed on it).", needsHier: false },
  { key: "shift", label: "Shift schedule (optional)", help: "Who works which hours on which day (one row per agent, one column per date: 09:00-17:30, Leave). Shows scheduled vs required agents in the interval view, and maps leavers to business areas for attrition.", needsHier: false },
  { key: "headcount", label: "Headcount hierarchy", help: "Organisation file (BRID, business area, LOB, site…). Drives the business area / LOB / site pickers everywhere.", needsHier: false }
];
const CH_KIND: Record<string, string> = { Voice: "voice", "Back Office": "bo", Chat: "chat", MessageUs: "chat", Outbound: "ob" };
type DqResult = { status: string; issues: DqIssue[] };

function dayIso(offsetDays: number) {
  return addDaysIso(localMondayIso(new Date(), 1), offsetDays);
}

function mondayIso(offsetWeeks = 0) {
  return localMondayIso(new Date(), offsetWeeks);
}

// Where stored rows without a business area are put right (RC12-9).
const MISSING_BA_FIX: Record<string, string> = {
  shrinkage_weekly: "No plan uses them. To clear them, upload those weeks again on the Shrinkage page with every row's business area.",
  attrition_weekly: "No plan uses them, so they change no figures. Upload the leavers on the Shrinkage page, Attrition tab, for the business area they belong to.",
};

export default function DataUploads({ scopeMode, scope, scopePayload, onHeadcountSaved }: {
  scopeMode: ScopeMode; scope: Scope; scopePayload: Record<string, unknown>;
  /** The Scope pickers come from the headcount file. */
  onHeadcountSaved: () => void;
}) {
  const { setLoading } = useGlobalLoader();
  const { notify } = useToast();
  const [item, setItem] = useState<ItemKey>("volume");
  useEffect(() => {
    // Deep link, e.g. /settings?upload=fte_demand (the old FTE Demand page redirects here).
    const want = new URLSearchParams(window.location.search).get("upload");
    if (want && ITEMS.some((i) => i.key === want)) {
      setItem(want as ItemKey);
      window.setTimeout(() => document.getElementById("settings-uploads")?.scrollIntoView({ block: "start" }), 400);
    }
  }, []);
  const [series, setSeries] = useState<"forecast" | "actual" | "tactical">("forecast");
  const [grain, setGrain] = useState<"interval" | "day" | "week" | "month">("week");
  const [defaultShrink, setDefaultShrink] = useState(30);
  const [mode, setMode] = useState<"replace" | "append">("replace");
  const [question, setQuestion] = useState<{ title: string; body: string; lines: string[]; confirmLabel: string } | null>(null);
  const [rows, setRows] = useState<Array<Record<string, any>>>([]);
  const [preview, setPreview] = useState<Array<Record<string, any>>>([]);
  const [fileName, setFileName] = useState("");
  const [dq, setDq] = useState<{ title: string; result: DqResult } | null>(null);
  const [dqStatus, setDqStatus] = useState<DqDataset[]>([]);
  const loadDqStatus = useCallback(async () => {
    try { setDqStatus((await apiGet<{ datasets: DqDataset[] }>("/api/dq/status")).datasets ?? []); } catch { setDqStatus([]); }
  }, []);
  useEffect(() => { void loadDqStatus(); }, [loadDqStatus]);
  const [current, setCurrent] = useState<{ rows: Array<Record<string, any>>; grain?: string; piiHidden?: boolean; total?: number } | null>(null);
  const checkRun = useRef(0);                   // only the latest check of a file fills the panel
  const [currentFailed, setCurrentFailed] = useState(false);
  const [saves, setSaves] = useState(0);        // a save reloads what is shown as saved

  const meta = ITEMS.find((i) => i.key === item)!;
  const channel = scope.channel;
  const isBo = channel === "Back Office";
  const hierReady = scopeMode === "hier" && Boolean(scope.businessArea && scope.subBusinessArea && channel);
  const { me, isTenantAdmin, canPlanIn } = useMe();
  // Organisation-wide data (shift schedule, headcount, global/location holidays) is
  // tenant-admin only; business-area data needs planner rights in that business area.
  const orgWide = !meta.needsHier && !(item === "holidays" && scopeMode === "hier");
  const canWrite = orgWide ? isTenantAdmin : canPlanIn(scope.businessArea);
  // Rows saved before every row had to name its business area (tenant admins): fix or replace them.
  const [missingBa, setMissingBa] = useState<Array<{ kind: string; label: string; scope_key?: string; count: number; rows: string[] }>>([]);
  const loadMissingBa = useCallback(async () => {
    if (!isTenantAdmin) return;
    try { setMissingBa((await apiGet<{ datasets: typeof missingBa }>("/api/dq/missing-business-area")).datasets ?? []); }
    catch { setMissingBa([]); }
  }, [isTenantAdmin]);
  useEffect(() => { void loadMissingBa(); }, [loadMissingBa]);
  // Holidays can be saved for any scope, but it must be complete (B13-8: an incomplete one showed the global list).
  const scopeReady = item === "holidays"
    ? scopeMode === "global" || (scopeMode === "location" ? Boolean(scope.location) : hierReady)
    : !meta.needsHier || hierReady;
  const readOnly = Boolean(me) && !canWrite && scopeReady;
  const blocked = !scopeReady || readOnly;
  const hier = { business_area: scope.businessArea, sub_business_area: scope.subBusinessArea, channel, site: scope.site };
  const scopeKey = [scope.businessArea, scope.subBusinessArea, channel, scope.site].filter((x, i) => i < 3 || x).join("|");
  const scopeLabel = scopeMode === "hier" ? [scope.businessArea, scope.subBusinessArea, channel, scope.site].filter(Boolean).join(" › ")
    : scopeMode === "location" ? `Location ${scope.location}` : "Global";

  useEffect(() => {
    // Billable figures share dates with volume, and a budget file is often one more month: start on Append.
    setMode(item === "billable" || item === "budget" ? "append" : "replace");
  }, [item]);
  useEffect(() => {
    setRows([]); setPreview([]); setFileName(""); setDq(null);
    checkRun.current += 1;      // a check still running was of the file just dropped
  }, [item, scopeKey, scopeMode, scope.location]);
  useEffect(() => {
    if (item === "fte_demand" && grain === "interval" && isBo) setGrain("week");
  }, [item, isBo, grain]);

  useEffect(() => {
    // Only the latest item and scope may fill the panel: a late reply put one scope's holidays,
    // with a working Save, under another (B13-7).
    let active = true;
    const load = async (): Promise<typeof current> => {
      if (item === "fte_demand" && hierReady) {
        const q = new URLSearchParams({ ba: scope.businessArea, sba: scope.subBusinessArea, channel, site: scope.site });
        const r = await apiGet<{ rows: any[]; grain?: string }>(`/api/demand/rows?${q}`);
        return { rows: r.rows ?? [], grain: r.grain };
      }
      if (item === "budget" && hierReady) {
        const q = new URLSearchParams({ ba: scope.businessArea, subba: scope.subBusinessArea, channel, site: scope.site });
        return { rows: (await apiGet<{ rows: any[] }>(`/api/forecast/budget?${q}`)).rows ?? [] };
      }
      if (item === "holidays" && scopeReady) {
        const q = new URLSearchParams({ scope_type: scopeMode, location: scope.location, ba: scope.businessArea, sba: scope.subBusinessArea, channel, site: scope.site });
        return { rows: (await apiGet<{ rows: any[] }>(`/api/forecast/holidays?${q}`)).rows ?? [] };
      }
      if (item === "headcount") {
        const r = await apiGet<{ rows: any[]; total?: number; pii_hidden?: boolean }>("/api/forecast/headcount?rows=50");
        return { rows: r.rows ?? [], piiHidden: Boolean(r.pii_hidden), total: r.total };
      }
      if (item === "shift") {
        const r = await apiGet<{ wide: any[]; total?: number; pii_hidden?: boolean }>("/api/forecast/roster");
        return { rows: r.wide ?? [], piiHidden: Boolean(r.pii_hidden), total: r.total };
      }
      return null;
    };
    setCurrent(null);
    setCurrentFailed(false);
    load().then((next) => { if (active) setCurrent(next); }).catch(() => { if (active) setCurrentFailed(true); });
    return () => { active = false; };
  }, [item, hierReady, scopeReady, scope, channel, scopeMode, saves]);

  const template = async () => {
    try {
      let t: Array<Record<string, any>> = [];
      const wk = (i: number) => mondayIso(i + 1);
      if (item === "volume") {
        t = isBo ? [0, 1, 2].map((i) => ({ date: dayIso(i), items: 1200, sut_sec: 600 }))
          : ["09:00", "09:30", "10:00"].map((iv) => ({ date: wk(0), interval: iv, volume: 120, aht_sec: 300 }));
      } else if (item === "billable") {
        t = [0, 1, 2].map((i) => ({ date: wk(i), billable_hours: 1600, billable_txns: "", billable_fte: "" }));
      } else if (item === "budget") {
        t = [0, 1, 2, 3].map((i) => ({ week: wk(i), budget_headcount: 40, [isBo ? "budget_sut_sec" : "budget_aht_sec"]: isBo ? 600 : 300 }));
      } else if (item === "holidays") {
        t = [
          { date: `${new Date().getFullYear()}-12-25`, name: "Christmas Day", status: "closed" },
          { date: `${new Date().getFullYear()}-12-26`, name: "Boxing Day", status: "open" }
        ];
      } else if (item === "fte_demand") {
        t = (await apiGet<{ rows: any[] }>(`/api/demand/template?grain=${grain}&channel=${encodeURIComponent(channel || "Voice")}`)).rows;
      } else if (item === "headcount") {
        t = (await apiGet<{ rows: any[] }>("/api/forecast/headcount/template")).rows;
      } else if (item === "shift") {
        const q = new URLSearchParams({ start: mondayIso(1), end: dayIso(13), sample: "true" });
        t = (await apiGet<{ rows: any[] }>(`/api/forecast/roster/template?${q}`)).rows;
      }
      downloadCsv(`${item}_template.csv`, t);
    } catch (e: any) {
      notify("error", e?.message || "Could not build the template.");
    }
  };

  const onFile = async (file: File) => {
    setLoading(true);
    try {
      const parsed = await parseFile(file);
      setFileName(file.name);
      setRows(parsed);
      await check(parsed);
    } catch (e: any) {
      notify("error", e?.message || "Could not read the file.");
      setRows([]); setPreview([]);
    } finally {
      setLoading(false);
    }
  };
  /** The preview and data-quality check of a file's rows, as the options stand now. */
  const check = async (parsed: Array<Record<string, any>>) => {
    const run = ++checkRun.current;
    const show = (next: Array<Record<string, any>>) => { if (run === checkRun.current) setPreview(next); };
    try {
      if (item === "volume" || item === "billable") {
        const kind = `${CH_KIND[channel] ?? "voice"}_${series}`;
        show((await apiPost<{ rows: any[] }>("/api/uploads/timeseries/preview", { kind, rows: parsed })).rows);
      } else if (item === "shift") {
        show((await apiPost<{ rows: any[] }>("/api/forecast/roster/normalize", { rows: parsed })).rows.slice(0, 200));
      } else if (item === "fte_demand") {
        const r = await apiPost<{ rows: any[]; grain: string }>("/api/demand/preview", { scope: { channel }, rows: parsed, default_shrinkage_pct: defaultShrink });
        show(r.rows.map(({ _grain, _given, _shrink_source, ...rest }) => ({ ...rest, grain: _grain, supplied: _given })));
      } else {
        show(parsed.slice(0, 200));
      }
      const dqKind = item === "volume" || item === "billable" ? `volume_${series}` : item === "shift" ? "roster" : item;
      if (item !== "holidays" && scopeReady) {
        try {
          const r = await apiPost<DqResult>("/api/dq/check", { kind: dqKind, scope: hier, rows: parsed });
          if (run === checkRun.current) setDq({ title: "Data-quality check of this file (nothing saved yet)", result: r });
        } catch { if (run === checkRun.current) setDq(null); }
      }
    } catch (e: any) {
      if (run !== checkRun.current) return;
      notify("error", e?.message || "Could not read the file.");
      setRows([]); setPreview([]);
    }
  };
  // Another series or shrinkage after the file was chosen: the check on screen was of the old one.
  const latest = useRef({ check, rows });
  latest.current = { check, rows };
  const checkedFor = useRef("");
  useEffect(() => {
    const now = item === "fte_demand" ? `shrink ${defaultShrink}` : `series ${series}`;
    const before = checkedFor.current;
    checkedFor.current = now;
    if (!before || before === now || !latest.current.rows.length) return;
    const t = window.setTimeout(() => void latest.current.check(latest.current.rows), 400);
    return () => window.clearTimeout(t);
  }, [item, series, defaultShrink]);

  const supportsMode = item !== "holidays";
  /** Asks first when the save deletes stored rows or the file has volumes that look mistyped. */
  const askThenSave = () => {
    const found = (dq?.result.issues ?? []).find((i) => i.check === "huge");
    const huge = found?.details ?? [];
    const more = (found?.count ?? 0) - huge.length;
    // Saved volume is not loaded on this page, so replacing it always asks.
    // Holidays have no append: a holiday file always replaces the scope's list.
    const replaces = (!supportsMode || mode === "replace") && (current === null || current.rows.length > 0);
    if (!huge.length && !replaces) {
      void save();
      return;
    }
    const what = item === "volume" || item === "billable" ? `${series} volume, AHT and billable figures` : `${meta.label.replace(" (optional)", "").toLowerCase()} data`;
    setQuestion({
      title: huge.length ? "Check these volumes" : `Replace all ${meta.label.replace(" (optional)", "").toLowerCase()} data?`,
      body: [
        huge.length ? "These rows have a very large volume, which can be a mistyped figure. Save them anyway, or cancel and check the file." : "",
        replaces ? `You are about to replace the entire existing ${what} of ${meta.needsHier || item === "holidays" ? scopeLabel : "the whole organisation"}. Everything saved there that is not in this file is deleted.` : ""
      ].filter(Boolean).join(" "),
      lines: more > 0 ? [...huge, `and ${more} more`] : huge,
      confirmLabel: huge.length ? "Save anyway" : "Replace all"
    });
  };

  const save = async () => {
    if (!rows.length) return;
    setLoading(true);
    try {
      let res: any = null;
      if (item === "volume" || item === "billable") {
        res = await apiPost("/api/uploads/timeseries", { kind: `${CH_KIND[channel] ?? "voice"}_${series}`, scope_key: scopeKey, mode, rows });
      } else if (item === "fte_demand") {
        res = await apiPost("/api/demand", { scope: hier, rows, default_shrinkage_pct: defaultShrink, mode });
      } else if (item === "budget") {
        res = await apiPost("/api/forecast/budget", { scope: hier, rows, mode });
      } else if (item === "holidays") {
        res = await apiPost("/api/forecast/holidays", { scope: scopePayload, rows });
      } else if (item === "shift") {
        res = await apiPost("/api/forecast/roster", { wide: rows, mode });
      } else if (item === "headcount") {
        res = await apiPost("/api/forecast/headcount", { rows, mode });
        onHeadcountSaved();
      }
      if (res?.data_quality) {
        setDq({ title: "Saved. Data-quality result of this load", result: res.data_quality });
      }
      void loadDqStatus();
      void loadMissingBa();
      // The count saved, from the server (RC12-8: the file's row count was shown).
      const savedCount = Array.isArray(res?.rows) && item === "holidays" ? res.rows.length : rows.length;
      notify(res?.data_quality?.status === "warning" ? "warning" : "success", `${meta.label} saved for ${meta.needsHier || item === "holidays" ? scopeLabel : "the organisation"} (${savedCount} rows).`);
      setRows([]); setPreview([]); setFileName("");
      setSaves((n) => n + 1);
    } catch (e: any) {
      if (e?.detail?.data_quality) {
        setDq({ title: "Not saved: the file failed the data-quality check", result: e.detail.data_quality });
        void loadDqStatus();
      }
      notify("error", e?.message || `Could not save ${meta.label.toLowerCase()}.`);
    } finally {
      setLoading(false);
    }
  };

  const demandChart = useMemo(() => {
    if (item !== "fte_demand" || !current?.rows.length || current.grain === "interval") return null;
    const by = new Map<string, { t: number; p: number }>();
    current.rows.forEach((r) => {
      const k = String(r.date);
      const v = by.get(k) ?? { t: 0, p: 0 };
      v.t += Number(r.total_fte) || 0;
      v.p += Number(r.productive_fte) || 0;
      by.set(k, v);
    });
    const periods = [...by.keys()].sort();
    return { periods, total: periods.map((p) => by.get(p)!.t), prod: periods.map((p) => by.get(p)!.p) };
  }, [item, current]);

  const setHolidayClosed = (index: number, closed: boolean) => {
    setCurrent((cur) => (cur ? { ...cur, rows: cur.rows.map((r, i) => (i === index ? { ...r, closed } : r)) } : cur));
  };
  const saveHolidayFlags = async () => {
    if (!current) return;
    setLoading(true);
    try {
      await apiPost("/api/forecast/holidays", { scope: scopePayload, rows: current.rows });
      notify("success", `Holidays saved for ${scopeLabel}.`);
      setSaves((n) => n + 1);
    } catch (e: any) {
      notify("error", e?.message || "Could not save holidays.");
    } finally {
      setLoading(false);
    }
  };
  return (
    <>
      {missingBa.length ? (
        // Above the grid, not one of its cells (RC12-9: it squeezed the upload panel), and saying
        // where each item is fixed.
        <div className="uploads-warn uploads-warn--block" role="alert">
          Saved rows that name no business area (every row needs one):
          <ul>
            {missingBa.map((d) => (
              <li key={`${d.kind}|${d.scope_key ?? ""}`}>
                {d.label}: {d.count} row(s) — {d.rows.slice(0, 10).join(", ")}{d.count > 10 ? " …" : ""}.{" "}
                {MISSING_BA_FIX[d.kind] ?? "Upload a corrected file here to replace them."}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {question ? (
        <ConfirmDialog title={question.title} body={question.body} lines={question.lines} confirmLabel={question.confirmLabel}
          cancelLabel={question.lines.length ? "Cancel and check the file" : "Cancel"}
          onCancel={() => setQuestion(null)} onConfirm={() => { setQuestion(null); void save(); }} />
      ) : null}
    <div className="uploads">
      <div className="uploads-items" role="radiogroup" aria-label="What are you updating?">
        {ITEMS.map((i) => (
          <button key={i.key} type="button" role="radio" aria-checked={item === i.key} className={`uploads-item${item === i.key ? " active" : ""}`}
            onClick={() => setItem(i.key)}>
            <strong>{i.label}</strong>
            <span>{i.help}</span>
          </button>
        ))}
      </div>

      <div className="uploads-panel">
        <div className="uploads-scope">
          Saving to: <strong>{meta.needsHier || item === "holidays" ? scopeLabel : "Organisation (all scopes)"}</strong>
          {blocked && !readOnly ? <span className="uploads-warn"> — choose {item === "holidays" && scopeMode === "location" ? "a location" : "Business Area, Sub Business Area and Channel"} in <a href="#settings-scope">Scope</a> first.</span> : null}
          {readOnly ? (
            <p className="uploads-warn settings-readonly-note" role="note">
              {orgWide ? TENANT_ADMIN_NOTE : `Read only: uploading for ${scope.businessArea} needs planner rights in that business area.`}
            </p>
          ) : null}
        </div>
        <div className="uploads-options">
          {item === "volume" || item === "billable" ? (
            <label className="hub-filter"><span>Series</span>
              <select className="select" aria-label="Series" value={series} onChange={(e) => setSeries(e.target.value as typeof series)}>
                <option value="forecast">Forecast</option><option value="actual">Actual</option><option value="tactical">Tactical</option>
              </select>
            </label>
          ) : null}
          {item === "billable" || item === "volume" ? (
          <p className="forecast-muted hub-hint">
            Volume and billable figures for the same dates are kept together: “Append” changes only the columns in your file;
            “Replace” clears this scope&apos;s {series} series first.
          </p>
        ) : null}
        {item === "volume" && channel === "Blended" ? (
          <p className="uploads-warn" role="note">
            Blended is planned as Voice and Back Office, and this file is saved as the Voice volume only. Choose the Back Office
            channel to upload its items.
          </p>
        ) : null}
        {item === "shift" ? (
          <p className="forecast-muted hub-hint">
            “Append” adds the file&apos;s people and dates to the saved schedule, matched by BRID: dates in the file replace the same
            dates, every other date and person stays. “Replace” deletes the whole saved schedule of the organisation first. Not the same as a plan&apos;s Employee Roster tab (the headcount list a plan
            counts as supply). Only needed if you look at the interval view of voice/chat plans or upload attrition from raw files.
          </p>
        ) : null}
        {item === "fte_demand" ? (
            <>
              <label className="hub-filter"><span>Template grain</span>
                <select className="select" aria-label="Template grain" value={grain} onChange={(e) => setGrain(e.target.value as typeof grain)}>
                  {!isBo ? <option value="interval">Interval</option> : null}
                  <option value="day">Day</option><option value="week">Week</option><option value="month">Month</option>
                </select>
              </label>
              <label className="hub-filter"><span>Shrinkage % for preview</span>
                <input className="input" type="number" min={0} max={95} aria-label="Shrinkage % for preview" value={defaultShrink}
                  onChange={(e) => setDefaultShrink(Math.min(Math.max(Number(e.target.value) || 0, 0), 95))} />
              </label>
            </>
          ) : null}
          {supportsMode ? (
            <label className="hub-filter"><span>When saving</span>
              <select className="select" aria-label="When saving" value={mode} onChange={(e) => setMode(e.target.value as typeof mode)}>
                <option value="replace">Replace (deletes existing data)</option><option value="append">Append (add or update rows)</option>
              </select>
            </label>
          ) : null}
        </div>

        <ol className="uploads-steps">
          <li>
            <span>Download the template</span>
            <button type="button" className="btn btn-light" onClick={() => void template()} disabled={blocked && !["headcount", "holidays", "fte_demand"].includes(item)}>
              Download template
            </button>
          </li>
          <li>
            <span>Upload your file (CSV or Excel)</span>
            <label className={`btn btn-light hub-upload${blocked ? " disabled" : ""}`} aria-disabled={blocked}>
              {fileName || "Choose file"}
              <input type="file" accept=".csv,.xlsx" className="visually-hidden" disabled={blocked}
                onChange={(e) => { const f = e.currentTarget.files?.[0]; e.currentTarget.value = ""; if (f) void onFile(f); }} />
            </label>
          </li>
          <li>
            <span>Check the preview, then save</span>
            <button type="button" className="btn btn-primary" disabled={!rows.length || blocked} onClick={askThenSave}>
              Save {meta.label}
            </button>
          </li>
        </ol>
        {item === "holidays" ? (
          <p className="forecast-muted hub-hint">
            Add a <code>status</code> column with <em>closed</em> or <em>open</em> (blank = closed). Closed: staff are paid but not
            available that day, so the week needs its demand from the other working days (a week with one closed holiday has 32 of 40
            hours). Open: the centre works as normal; the holiday only stops leave being placed on it. Change a saved holiday below.
          </p>
        ) : null}
        {item === "fte_demand" ? (
          <p className="forecast-muted hub-hint">
            Give productive FTE, total FTE or both. If your file has a shrinkage % column it is used as given; otherwise each plan derives the
            missing figure from its own Settings shrinkage (the % above is only for this preview).
          </p>
        ) : null}

        {preview.length ? (
          <div style={{ marginTop: 12 }}>
            <div className="echart-title">Preview: {rows.length} rows{preview.length < rows.length ? ` (first ${preview.length} shown)` : ""}</div>
            <DataTable data={preview} maxRows={12} />
          </div>
        ) : null}

        {dq ? (
          <div className="dq-panel" role="status" style={{ marginTop: 12 }}>
            <div className="echart-title">{dq.title}</div>
            <DqIssues issues={dq.result.issues ?? []} />
          </div>
        ) : null}

        {currentFailed ? (
          <p className="forecast-muted" role="alert" style={{ marginTop: 16 }}>
            What is saved for this scope could not be loaded.{" "}
            <button type="button" className="link-button" onClick={() => setSaves((n) => n + 1)}>Try again</button>
          </p>
        ) : null}
        {current ? (
          <div style={{ marginTop: 16 }}>
            <div className="echart-title">
              Currently saved: {current.total ?? current.rows.length} rows{current.grain ? ` (${current.grain})` : ""}{current.total !== undefined && current.total > current.rows.length ? ` (first ${current.rows.length} shown)` : ""}
            </div>
            {current.piiHidden ? (
              <p className="forecast-muted settings-readonly-note" role="note">
                Only your business areas are shown. Where you have view-only access, only the columns the calculation uses (and any your system administrator made visible) are shown; names, employee IDs, managers and every other column are hidden.
              </p>
            ) : null}
            {demandChart ? (
              <SupplyDemandChart periods={demandChart.periods} series={{ required: demandChart.total, supply: demandChart.prod }}
                labels={{ required: "Total FTE", supply: "Productive FTE" }} demandOnly
                dateMode={current.grain === "month" ? "month" : current.grain === "day" ? "day" : "week"} title="Saved FTE demand" height={240} />
            ) : item === "holidays" && current.rows.length ? (
              <div className="holiday-flags">
                <table className="holiday-flags__table">
                  <caption className="visually-hidden">Saved holidays: closed or open</caption>
                  <thead>
                    <tr><th scope="col">Date</th><th scope="col">Name</th><th scope="col">Centre</th></tr>
                  </thead>
                  <tbody>
                    {current.rows.map((h, i) => (
                      <tr key={`${h.date}-${i}`}>
                        <td>{String(h.date ?? "")}</td>
                        <td>{String(h.name ?? "")}</td>
                        <td>
                          <select className="select" aria-label={`Centre on ${h.date}${h.name ? ` (${h.name})` : ""}`}
                            value={h.closed === false ? "open" : "closed"} disabled={blocked}
                            onChange={(e) => setHolidayClosed(i, e.target.value === "closed")}>
                            <option value="closed">Closed (paid, not available)</option>
                            <option value="open">Open (only blocks leave)</option>
                          </select>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <button type="button" className="btn btn-primary" disabled={blocked} onClick={() => void saveHolidayFlags()}>
                  Save closed / open
                </button>
              </div>
            ) : current.rows.length ? <DataTable data={current.rows} maxRows={8} /> : <p className="forecast-muted">Nothing saved for this scope yet.</p>}
          </div>
        ) : null}

        <details className="dq-status" style={{ marginTop: 16 }}>
          <summary>Data quality of recent loads ({dqStatus.filter((d) => d.status !== "ok").length} need attention)</summary>
          <p className="forecast-muted hub-hint">
            The latest check for each dataset and scope you can see, whether it came from an upload, an API key or a scheduled feed.
          </p>
          <DataQualityTable rows={dqStatus} />
        </details>

        <p className="forecast-muted hub-hint" style={{ marginTop: 16 }}>
          Shrinkage and attrition are uploaded on <Link className="link-button" href="/shrinkage">Upload Shrinkage</Link>, because it converts raw WFM exports.
        </p>
      </div>
    </div>
    </>
  );
}
