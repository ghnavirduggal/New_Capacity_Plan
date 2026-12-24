"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import AppShell from "../_components/AppShell";
import DataTable from "../_components/DataTable";
import LineChart from "../_components/LineChart";
import { useGlobalLoader } from "../_components/GlobalLoader";
import { useToast } from "../_components/ToastProvider";
import { apiPost, apiPostForm } from "../../lib/api";
import { downloadCsv } from "../../lib/csv";
import { isoDateLabel, localMondayIso } from "../../lib/dates";
import { limitMessage, shownPct } from "../../lib/staffing-limits";

/** Staffing Calculator: interval-level Erlang C requirement for a call forecast. */

type Settings = {
  interval_minutes: 15 | 30 | 60;
  aht_seconds: number;
  sl_target: number;
  sl_seconds: number;
  max_occupancy: number;
  shrinkage: number;
  hours_per_fte_week: number;
  open_days_per_week: number;
  available_fte: number | null;
};

type Interval = { start: string; calls: number; aht_seconds?: number | null };
type PlanResponse = {
  summary: {
    total_calls: number; weighted_aht_seconds: number; total_agent_hours: number; total_scheduled_hours: number;
    peak_agents: number; peak_interval: string | null; service_level: number; required_fte: number;
    available_fte: number | null; gap_fte: number | null;
  };
  intervals: Array<{ start: string; calls: number; agents_required: number; agents_scheduled: number; service_level: number; asa_seconds: number; occupancy: number }>;
  daily: Array<{ date: string; calls: number; workload_hours: number; agent_hours: number; scheduled_hours: number; peak_agents: number; service_level: number }>;
  weekly: Array<{ week_start: string; days_covered: number; calls: number; scheduled_hours: number; required_fte: number; available_fte: number | null; gap_fte: number | null }>;
  settings?: { interval_minutes: 15 | 30 | 60 };
  notes?: string[];
};
type Single = { workload_erlangs: number; agents_required: number; agents_scheduled: number; service_level: number; asa_seconds: number; occupancy: number };

const DEFAULTS: Settings = {
  interval_minutes: 30, aht_seconds: 300, sl_target: 0.8, sl_seconds: 20, max_occupancy: 0.85, shrinkage: 0.3,
  hours_per_fte_week: 37.5, open_days_per_week: 7, available_fte: null
};

const pct = (v: number) => `${(v * 100).toFixed(1)}%`;
const n = (v: number, d = 0) => v.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });

function Field({ label, value, onChange, step = 1, suffix, error }: { label: string; value: number | ""; onChange: (v: number) => void; step?: number; suffix?: string; error?: string }) {
  const id = `f-${label.replace(/\W+/g, "-").toLowerCase()}`;
  return (
    <div>
      <label className="label" htmlFor={id} style={{ display: "block" }}>{label}{suffix ? ` (${suffix})` : ""}</label>
      <input id={id} className="input" type="number" step={step} value={value} aria-invalid={error ? true : undefined}
        aria-describedby={error ? `${id}-err` : undefined}
        onChange={(e) => onChange(e.target.value === "" ? NaN : Number(e.target.value))} />
      {error ? <div id={`${id}-err`} className="uploads-warn" role="alert" style={{ fontSize: 12 }}>{error}</div> : null}
    </div>
  );
}

export default function StaffingPage() {
  const { setLoading } = useGlobalLoader();
  const { notify } = useToast();
  const [s, setS] = useState<Settings>(DEFAULTS);
  const [sample, setSample] = useState({ start_date: localMondayIso(new Date(), 1), days: 7, weekly_calls: 12000, open_hour: 8, close_hour: 20 });
  const [forecast, setForecast] = useState<Interval[]>([]);
  const [plan, setPlan] = useState<PlanResponse | null>(null);
  const [planFor, setPlanFor] = useState("");       // the settings the results on screen were worked out with
  const [day, setDay] = useState("");
  const [calls, setCalls] = useState(100);
  const [aht, setAht] = useState(300);
  const [single, setSingle] = useState<Single | null>(null);

  const errors = Object.fromEntries(Object.entries(s).map(([k, v]) => [k, limitMessage(k, v as number | null)])) as Record<string, string>;
  const valid = Object.entries(s).every(([k, v]) => (k === "available_fte" && v === null) || Number.isFinite(v as number))
    && Object.values(errors).every((e) => !e);
  const outdated = Boolean(plan) && planFor !== JSON.stringify(s);
  const whole = (v: number, lo: number, hi: number) => Number.isInteger(v) && v >= lo && v <= hi;
  const sampleErrors = {
    days: whole(sample.days, 1, 91) ? "" : "Days: a whole number from 1 to 91",
    weekly_calls: sample.weekly_calls > 0 && sample.weekly_calls <= 10_000_000 ? "" : "Calls per week: more than 0, at most 10,000,000",
    open_hour: whole(sample.open_hour, 0, 23) ? "" : "Open: a whole hour from 0 to 23",
    close_hour: whole(sample.close_hour, 1, 24) && sample.close_hour > sample.open_hour ? "" : "Close: a whole hour after opening, at most 24"
  };
  const sampleOk = Boolean(sample.start_date) && Object.values(sampleErrors).every((e) => !e);
  const [quickError, setQuickError] = useState("");
  const set = <K extends keyof Settings>(k: K, v: Settings[K]) => setS((prev) => ({ ...prev, [k]: v }));

  const run = useCallback(async (rows: Interval[], settings: Settings) => {
    if (!rows.length) return;
    setLoading(true);
    try {
      const res = await apiPost<PlanResponse>("/api/staffing/plan", { settings, intervals: rows });
      setPlan(res);
      setPlanFor(JSON.stringify({ ...settings, interval_minutes: res.settings?.interval_minutes ?? settings.interval_minutes }));
      // The rows' own spacing wins over the selector (RB8-3): keep the selector in step.
      const used = res.settings?.interval_minutes;
      if (used && used !== settings.interval_minutes) setS((prev) => ({ ...prev, interval_minutes: used }));
      setDay((prev) => (res.daily.some((d) => d.date === prev) ? prev : res.daily[0]?.date ?? ""));
    } catch (e: any) {
      notify("error", e?.message || "Could not build the plan.");
    } finally {
      setLoading(false);
    }
  }, [notify, setLoading]);

  const load = async (fetchRows: () => Promise<Interval[]>, failText: string) => {
    setLoading(true);
    try {
      const rows = await fetchRows();
      setForecast(rows);
      await run(rows, s);
    } catch (e: any) {
      notify("error", e?.message || failText);
    } finally {
      setLoading(false);
    }
  };
  const generate = () => load(
    () => apiPost<Interval[]>("/api/staffing/sample", { ...sample, interval_minutes: s.interval_minutes, aht_seconds: s.aht_seconds }),
    "Could not generate a sample.");
  const upload = async (file?: File | null) => {
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    await load(() => apiPostForm<Interval[]>("/api/staffing/upload", form), "Upload failed.");
  };

  useEffect(() => {
    const bad = limitMessage("calls", calls) || limitMessage("aht_seconds", aht) || (!valid ? "Fix the settings above first." : "");
    if (bad) { setQuickError(bad); return; }
    let live = true;                 // a slow answer for older inputs must not replace the newest
    const t = setTimeout(() => {
      apiPost<Single>("/api/staffing/interval", {
        calls, aht_seconds: aht, interval_minutes: s.interval_minutes, sl_target: s.sl_target, sl_seconds: s.sl_seconds,
        max_occupancy: s.max_occupancy, shrinkage: s.shrinkage
      }).then((r) => { if (live) { setSingle(r); setQuickError(""); } })
        // Keep the last result (greyed) and say why, instead of blanking (RC10-3).
        .catch((e: any) => { if (live) setQuickError(e?.message || "Could not calculate this interval."); });
    }, 300);
    return () => { live = false; clearTimeout(t); };
  }, [calls, aht, s, valid]);

  const chart = useMemo(() => {
    if (!plan || !day) return null;
    const ivl = plan.intervals.filter((i) => i.start.startsWith(day));
    const x = ivl.map((i) => i.start.slice(11, 16));
    return {
      x,
      series: [
        { name: "Calls", points: ivl.map((i, k) => ({ x: x[k], y: i.calls })) },
        { name: "Agents required", points: ivl.map((i, k) => ({ x: x[k], y: i.agents_required })) },
        { name: "Agents incl. shrinkage", points: ivl.map((i, k) => ({ x: x[k], y: Math.round(i.agents_scheduled * 10) / 10 })) }
      ]
    };
  }, [plan, day]);

  const sm = plan?.summary;
  const kpis = sm ? [
    { title: "Required FTE / week", value: n(sm.required_fte, 1) },
    ...(sm.gap_fte !== null ? [{ title: sm.gap_fte >= 0 ? "Surplus FTE" : "Shortfall FTE", value: n(Math.abs(sm.gap_fte), 1) }] : []),
    { title: "Peak agents", value: `${sm.peak_agents}${sm.peak_interval ? ` · ${sm.peak_interval.slice(5, 16).replace("T", " ")}` : ""}` },
    { title: "Projected service level", value: pct(sm.service_level) },
    { title: "Total calls", value: n(sm.total_calls) },
    { title: "Weighted AHT", value: `${sm.weighted_aht_seconds.toFixed(0)} s` },
    { title: "Productive hours", value: n(sm.total_agent_hours, 1) },
    { title: "Paid hours (incl. shrinkage)", value: n(sm.total_scheduled_hours, 1) }
  ] : [];

  return (
    <AppShell crumbs="CAP-CONNECT / Staffing Calculator">
      <div className="budget-page">
        <h4 className="ghanii">Staffing Calculator (Erlang C)</h4>

        <section className="section budget-card">
          <div className="label" style={{ fontWeight: 600, marginBottom: 8 }}>Assumptions</div>
          <div className="budget-scope-row">
            <div>
              <label className="label" htmlFor="f-interval" style={{ display: "block" }}>Interval length</label>
              <select id="f-interval" className="select" value={s.interval_minutes} onChange={(e) => set("interval_minutes", Number(e.target.value) as 15 | 30 | 60)}>
                <option value={15}>15 minutes</option><option value={30}>30 minutes</option><option value={60}>60 minutes</option>
              </select>
            </div>
            <Field error={errors.aht_seconds} label="Default AHT" suffix="sec" value={s.aht_seconds} onChange={(v) => set("aht_seconds", v)} />
            <Field error={errors.sl_target} label="Service level target" suffix="%" step={0.5} value={shownPct(s.sl_target)} onChange={(v) => set("sl_target", v / 100)} />
            <Field error={errors.sl_seconds} label="Answered within" suffix="sec" value={s.sl_seconds} onChange={(v) => set("sl_seconds", v)} />
            <Field error={errors.max_occupancy} label="Max occupancy" suffix="%" value={shownPct(s.max_occupancy)} onChange={(v) => set("max_occupancy", v / 100)} />
            <Field error={errors.shrinkage} label="Shrinkage" suffix="%" value={shownPct(s.shrinkage)} onChange={(v) => set("shrinkage", v / 100)} />
            <Field error={errors.hours_per_fte_week} label="Hours per FTE" suffix="h/week" step={0.5} value={s.hours_per_fte_week} onChange={(v) => set("hours_per_fte_week", v)} />
            <Field error={errors.open_days_per_week} label="Open days per week" suffix="1 to 7" value={s.open_days_per_week} onChange={(v) => set("open_days_per_week", v)} />
            <Field error={errors.available_fte} label="Current headcount" suffix="FTE" step={0.5} value={s.available_fte ?? ""} onChange={(v) => set("available_fte", Number.isNaN(v) ? null : v)} />
          </div>

          <div className="label" style={{ fontWeight: 600, margin: "16px 0 8px" }}>Call forecast</div>
          <div className="budget-row">
            <div>
              <label className="label" htmlFor="f-week" style={{ display: "block" }}>Week starting</label>
              <input id="f-week" className="input" type="date" value={sample.start_date} onChange={(e) => setSample({ ...sample, start_date: e.target.value })} />
            </div>
            <Field error={sampleErrors.days} label="Days" value={sample.days} onChange={(v) => setSample({ ...sample, days: v })} />
            <Field error={sampleErrors.weekly_calls} label="Calls per week" step={500} value={sample.weekly_calls} onChange={(v) => setSample({ ...sample, weekly_calls: v })} />
            <Field error={sampleErrors.open_hour} label="Open" suffix="hour" value={sample.open_hour} onChange={(v) => setSample({ ...sample, open_hour: v })} />
            <Field error={sampleErrors.close_hour} label="Close" suffix="hour" value={sample.close_hour} onChange={(v) => setSample({ ...sample, close_hour: v })} />
            <div><button className="btn btn-primary" type="button" disabled={!valid || !sampleOk} onClick={generate}>Generate sample</button></div>
            <div>
              <label className="upload-box budget-upload hub-upload">
                <input type="file" accept=".csv" className="visually-hidden" onChange={(e) => { void upload(e.target.files?.[0]); e.target.value = ""; }} />
                <span>⬆️ Upload interval CSV</span>
              </label>
            </div>
          </div>
          <div className="budget-message">
            {forecast.length ? `${forecast.length.toLocaleString()} intervals loaded.` : "CSV columns: start (e.g. 2026-01-05 08:30) or date + time, calls, optional aht (seconds)."}
            {forecast.length ? (
              <button className="btn btn-light" style={{ marginLeft: 12 }} type="button" disabled={!valid} onClick={() => void run(forecast, s)}>Recalculate</button>
            ) : null}
          </div>
        </section>

        {plan ? (
          <>
            {outdated ? (
              <div className="uploads-warn" role="status" style={{ marginTop: 12 }}>
                The assumptions changed since these results were worked out. Choose Recalculate to update them.
              </div>
            ) : null}
            {plan.notes?.length ? (
              <div className="forecast-muted" role="note" style={{ marginTop: 12 }}>{plan.notes.join(" ")}</div>
            ) : null}
            <section className="section budget-card" style={{ marginTop: 16 }}>
              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(190px, 1fr))", gap: 12 }}>
                {kpis.map((k) => (
                  <div key={k.title} className="kpi-card" style={{ padding: 12, border: "1px solid #e5e7eb", borderRadius: 12 }}>
                    <div className="label">{k.title}</div>
                    <div style={{ fontSize: 22, fontWeight: 700 }}>{k.value}</div>
                  </div>
                ))}
              </div>
            </section>

            <section className="section budget-card" style={{ marginTop: 16 }}>
              <div className="budget-row" style={{ alignItems: "center" }}>
                <div className="label" style={{ fontWeight: 600 }}>Intraday requirement</div>
                <select className="select" value={day} onChange={(e) => setDay(e.target.value)} aria-label="Day">
                  {plan.daily.map((d) => <option key={d.date} value={d.date}>{isoDateLabel(d.date)}</option>)}
                </select>
              </div>
              <LineChart data={chart} />
            </section>

            <section className="section budget-card" style={{ marginTop: 16 }}>
              <div className="budget-row" style={{ alignItems: "center" }}>
                <div className="label" style={{ fontWeight: 600 }}>Daily summary</div>
                <button className="btn btn-light" type="button" onClick={() => downloadCsv("daily_plan.csv", plan.daily)}>Export daily CSV</button>
                <button className="btn btn-light" type="button" onClick={() => downloadCsv("interval_plan.csv", plan.intervals)}>Export interval CSV</button>
              </div>
              <DataTable data={plan.daily.map((d) => ({
                Day: d.date, Calls: Math.round(d.calls), "Workload h": d.workload_hours.toFixed(1), "Productive h": d.agent_hours.toFixed(1),
                "Paid h": d.scheduled_hours.toFixed(1), "Peak agents": d.peak_agents, "Service level": pct(d.service_level)
              }))} />
            </section>

            <section className="section budget-card" style={{ marginTop: 16 }}>
              <div className="label" style={{ fontWeight: 600 }}>Weekly FTE</div>
              <DataTable data={plan.weekly.map((w) => ({
                "Week of": w.week_start, Days: w.days_covered, Calls: Math.round(w.calls), "Paid h": w.scheduled_hours.toFixed(1),
                "Required FTE": w.required_fte.toFixed(1), "Available FTE": w.available_fte ?? "—",
                Gap: w.gap_fte === null ? "—" : `${w.gap_fte >= 0 ? "+" : ""}${w.gap_fte.toFixed(1)}`
              }))} />
            </section>
          </>
        ) : null}

        <section className="section budget-card" style={{ marginTop: 16 }}>
          <div className="label" style={{ fontWeight: 600 }}>Quick Erlang calculator — one {s.interval_minutes}-minute interval</div>
          <div className="budget-row">
            <Field label="Calls in interval" value={calls} onChange={setCalls} />
            <Field label="AHT" suffix="sec" value={aht} onChange={setAht} />
          </div>
          {quickError ? <div className="uploads-warn" role="alert">{quickError}</div> : null}
          {single ? (
            <div style={quickError ? { opacity: 0.5 } : undefined} aria-hidden={quickError ? true : undefined}>
            <DataTable data={[{
              "Agents required": single.agents_required, "Incl. shrinkage": single.agents_scheduled.toFixed(1),
              "Service level": pct(single.service_level), ASA: `${single.asa_seconds.toFixed(1)} s`, Occupancy: pct(single.occupancy),
              Workload: `${single.workload_erlangs.toFixed(2)} Erl`
            }]} />
            </div>
          ) : null}
        </section>
      </div>
    </AppShell>
  );
}
