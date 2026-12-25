"use client";

import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import BarChart from "../_components/BarChart";
import LineChart from "../_components/LineChart";
import { apiGet, apiPost } from "../../lib/api";

/** Settings keys this panel owns (saved with the rest of the scope's settings). */
export const SUPPLY_KEYS = [
  "tenure_attrition_bands",
  "hiring_max_trainees",
  "hiring_max_concurrent_classes",
  "hiring_classroom_seats",
  "hiring_max_class_size",
  "hiring_min_class_size",
  "hiring_min_weeks_between_starts",
  "hiring_recruiting_lead_weeks",
  "hiring_start_weekdays",
  "hiring_blackout_weeks",
  "leave_allowance_days",
  "leave_phasing_monthly",
  "leave_blackout",
  "leave_peaks",
  "leave_max_daily_pct",
  "leave_year_start_month",
  "training_events"
] as const;

export type SupplyValues = Record<string, any>;

type Band = { from_months: number | null; to_months: number | null; rate_pct: number | null; basis: "weekly" | "annual" };
type Range = Record<string, any>;

const DEFAULT_BANDS: Band[] = [
  { from_months: 0, to_months: 3, rate_pct: null, basis: "weekly" },
  { from_months: 3, to_months: 6, rate_pct: null, basis: "weekly" },
  { from_months: 6, to_months: 12, rate_pct: null, basis: "weekly" },
  { from_months: 12, to_months: null, rate_pct: null, basis: "weekly" }
];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

type Preview = {
  errors: string[];
  warnings: string[];
  tenure: null | {
    bands: Array<{ label: string; weekly_pct: number; annual_pct: number }>;
    curve: Array<{ week: number; remaining_pct: number; band: string | null }>;
  };
  leave: null | {
    year_start: string;
    year_end: string;
    allowance_days: number;
    placed_days: number;
    unplaced_days: number;
    public_holidays: number;
    weeks: Array<{ week: string; leave_pct: number; training_pct: number }>;
  };
};

type Suggestion = {
  bands: Array<{ label: string; from_months: number; to_months: number | null; leavers: number; active: number; suggested_weekly_pct: number | null }>;
  leavers: number;
  active: number;
  weeks_of_history: number;
  note: string | null;
  left_before_production?: number;
  still_in_training_or_nesting?: number;
};

/** Blank input = not set (null), so "no limit" stays distinguishable from 0. */
const numOrNull = (raw: string): number | null => (raw.trim() === "" ? null : Number(raw));
const show = (v: any) => (v === null || v === undefined ? "" : String(v));

export function pickSupply(data: Record<string, any>): SupplyValues {
  const out: SupplyValues = {};
  SUPPLY_KEYS.forEach((k) => {
    if (data[k] !== undefined) out[k] = data[k];
  });
  return out;
}

/** Values to save. A blank number is null (not set here: the wider scope applies); an empty
 * list is saved as [] (explicitly none at this scope, e.g. "Flat rate" attrition). */
export function supplyPayload(v: SupplyValues): SupplyValues {
  const out: SupplyValues = {};
  SUPPLY_KEYS.forEach((k) => {
    const val = v[k];
    if (val === undefined) return;
    out[k] = val === "" ? null : val;
  });
  const bands = (v.tenure_attrition_bands as Band[] | undefined) ?? [];
  if (v.tenure_attrition_bands !== undefined) {
    out.tenure_attrition_bands = bands.some((b) => b.rate_pct !== null && b.rate_pct !== undefined) ? bands : [];
  }
  return out;
}

type Props = {
  value: SupplyValues;
  onChange: (next: SupplyValues) => void;
  scopePayload: Record<string, any>;
  workdaysPerWeek: number;
  openingHours: Record<string, [string, string]> | null;
  readOnly?: boolean;
  /** "set here / Use inherited / from …" marker for a settings key (RC7-6). */
  marker?: (key: string) => ReactNode;
};

function RangeTable({
  caption,
  rows,
  columns,
  onChange,
  readOnly,
  addLabel
}: {
  caption: string;
  rows: Range[];
  columns: Array<{ key: string; label: string; type: "date" | "number" | "text"; step?: number; min?: number; max?: number }>;
  onChange: (rows: Range[]) => void;
  readOnly?: boolean;
  addLabel: string;
}) {
  const set = (i: number, key: string, raw: string, type: string) =>
    onChange(rows.map((r, idx) => (idx === i ? { ...r, [key]: type === "number" ? numOrNull(raw) : raw } : r)));
  return (
    <div className="sup-table-wrap">
      <table className="sup-table">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c.key} scope="col">{c.label}</th>
            ))}
            <th scope="col"><span className="sr-only">Remove</span></th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <tr>
              <td colSpan={columns.length + 1} className="forecast-muted">None.</td>
            </tr>
          ) : null}
          {rows.map((r, i) => (
            <tr key={i}>
              {columns.map((c) => (
                <td key={c.key}>
                  <input
                    className="input sup-input"
                    type={c.type}
                    step={c.step}
                    min={c.min}
                    max={c.max}
                    aria-label={`${caption} row ${i + 1}: ${c.label}`}
                    value={show(r[c.key])}
                    disabled={readOnly}
                    onChange={(e) => set(i, c.key, e.target.value, c.type)}
                  />
                </td>
              ))}
              <td>
                <button type="button" className="btn btn-ghost sup-remove" disabled={readOnly}
                  aria-label={`Remove ${caption} row ${i + 1}`} onClick={() => onChange(rows.filter((_, idx) => idx !== i))}>
                  ×
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <button type="button" className="btn btn-outline sup-add" disabled={readOnly}
        onClick={() => onChange([...rows, Object.fromEntries(columns.map((c) => [c.key, c.key === "share_pct" ? 100 : c.key === "multiplier" ? 2 : null]))])}>
        + {addLabel}
      </button>
    </div>
  );
}

export default function SupplyModelSettings({ value, onChange, scopePayload, workdaysPerWeek, openingHours, readOnly, marker }: Props) {
  const set = (key: string, v: any) => onChange({ ...value, [key]: v });
  const bands: Band[] = (value.tenure_attrition_bands as Band[] | undefined) ?? [];
  const bandsOn = bands.length > 0;
  const months: number[] = Array.isArray(value.leave_phasing_monthly) && value.leave_phasing_monthly.length === 12
    ? value.leave_phasing_monthly.map((x: any) => Number(x))
    : Array(12).fill(1);
  const weekdays: number[] = Array.isArray(value.hiring_start_weekdays) && value.hiring_start_weekdays.length
    ? value.hiring_start_weekdays.map((x: any) => Number(x))
    : [0];
  const [preview, setPreview] = useState<Preview | null>(null);
  const [previewFailed, setPreviewFailed] = useState(false);
  const [previewYear, setPreviewYear] = useState<number>(new Date().getFullYear() + 1);
  const [suggest, setSuggest] = useState<Suggestion | null>(null);
  const [suggestMsg, setSuggestMsg] = useState("");

  const previewBody = useMemo(
    () => ({ settings: { ...supplyPayload(value), workdays_per_week: workdaysPerWeek, opening_hours: openingHours }, scope: scopePayload, date: `${previewYear}-07-01` }),
    [value, scopePayload, workdaysPerWeek, openingHours, previewYear]
  );
  useEffect(() => {
    const ctl = new AbortController();
    const t = window.setTimeout(() => {
      apiPost<Preview>("/api/forecast/settings/supply-preview", previewBody, { signal: ctl.signal })
        .then((res) => { setPreview(res); setPreviewFailed(false); })
        .catch(() => {
          if (ctl.signal.aborted) return;
          setPreview(null);           // not the chart and warnings of the figures before
          setPreviewFailed(true);
        });
    }, 350);
    return () => {
      window.clearTimeout(t);
      ctl.abort();
    };
  }, [previewBody]);

  const setBand = (i: number, patch: Partial<Band>) => set("tenure_attrition_bands", bands.map((b, idx) => (idx === i ? { ...b, ...patch } : b)));

  // Suggestions belong to one team: those of the scope just left are cleared, and a late reply is dropped (B13-25).
  const suggestRun = useRef(0);
  useEffect(() => {
    suggestRun.current += 1;
    setSuggest(null);
    setSuggestMsg("");
  }, [scopePayload]);
  const loadSuggestions = async () => {
    const run = ++suggestRun.current;
    setSuggest(null);
    if (!scopePayload.business_area) {
      setSuggestMsg("Choose a business area scope (Business Area › Sub BA › Channel) to get suggestions from its plan rosters.");
      return;
    }
    const q = new URLSearchParams();
    q.set("ba", scopePayload.business_area);
    if (scopePayload.sub_business_area) q.set("sba", scopePayload.sub_business_area);
    if (scopePayload.channel) q.set("channel", scopePayload.channel);
    if (scopePayload.site) q.set("site", scopePayload.site);
    try {
      const res = await apiGet<Suggestion>(`/api/forecast/settings/tenure-suggestions?${q.toString()}`);
      if (run !== suggestRun.current) return;
      setSuggest(res);
      setSuggestMsg(res.note || "");
    } catch (e: any) {
      if (run === suggestRun.current) setSuggestMsg(e?.message || "Could not load suggestions.");
    }
  };

  const useSuggestions = () => {
    if (!suggest) return;
    set("tenure_attrition_bands", suggest.bands.map((b) => ({
      from_months: b.from_months, to_months: b.to_months, rate_pct: b.suggested_weekly_pct, basis: "weekly" as const
    })));
  };

  const curveData = useMemo(() => {
    const pts = preview?.tenure?.curve ?? [];
    if (!pts.length) return null;
    return { x: pts.map((p) => `Wk ${p.week}`), series: [{ name: "% of a new class still employed", points: pts.map((p) => ({ x: `Wk ${p.week}`, y: p.remaining_pct })) }] };
  }, [preview]);
  const leaveData = useMemo(() => {
    const wks = preview?.leave?.weeks ?? [];
    if (!wks.length) return null;
    return {
      labels: wks.map((w) => w.week.slice(5)),
      series: [
        { name: "Planned leave %", values: wks.map((w) => w.leave_pct) },
        { name: "Training %", values: wks.map((w) => w.training_pct) }
      ]
    };
  }, [preview]);
  const curveAt = (wk: number) => preview?.tenure?.curve?.[wk]?.remaining_pct;

  return (
    <div className="supply-settings">
      {/* ---------------- Tenure attrition ---------------- */}
      <div id="settings-tenure" className="forecast-section-title" style={{ marginTop: 18 }}>Attrition by tenure</div>
      <p className="forecast-muted">
        New starters leave faster than experienced agents. With bands set, each roster agent (tenure from hire date, else training
        start) and each new-hire class (tenure from its training start) leaves at the rate of its own tenure band from its
        production start. Losses in training and nesting are the Throughput Train / Nest % (Supply planning), so they are not counted twice. Without bands
        the flat <em>Planned attrition (annualised %)</em> above is used, so existing plans do not change.
      </p>
      <div className="forecast-muted" style={{ fontSize: 12 }}>Tenure bands{marker?.("tenure_attrition_bands")}</div>
      <div className="seg" role="group" aria-label="Attrition model">
        <button type="button" className={!bandsOn ? "active" : ""} aria-pressed={!bandsOn} disabled={readOnly}
          onClick={() => set("tenure_attrition_bands", [])}>Flat rate</button>
        <button type="button" className={bandsOn ? "active" : ""} aria-pressed={bandsOn} disabled={readOnly}
          onClick={() => set("tenure_attrition_bands", bands.length ? bands : DEFAULT_BANDS)}>By tenure band</button>
      </div>
      {bandsOn ? (
        <div className="sup-two-col">
          <div>
            <div className="sup-table-wrap">
              <table className="sup-table">
                <caption className="sr-only">Tenure bands</caption>
                <thead>
                  <tr>
                    <th scope="col">From (months)</th>
                    <th scope="col">To (months)</th>
                    <th scope="col">Rate %</th>
                    <th scope="col">Per</th>
                    <th scope="col"><span className="sr-only">Remove</span></th>
                  </tr>
                </thead>
                <tbody>
                  {bands.map((b, i) => (
                    <tr key={i}>
                      <td>
                        <input className="input sup-input" type="number" min={0} step={1} aria-label={`Band ${i + 1} from months`}
                          value={show(b.from_months)} disabled={readOnly} onChange={(e) => setBand(i, { from_months: numOrNull(e.target.value) })} />
                      </td>
                      <td>
                        <input className="input sup-input" type="number" min={0} step={1} placeholder="open"
                          aria-label={`Band ${i + 1} to months (blank = open-ended)`} value={show(b.to_months)} disabled={readOnly}
                          onChange={(e) => setBand(i, { to_months: numOrNull(e.target.value) })} />
                      </td>
                      <td>
                        <input className="input sup-input" type="number" min={0} step={0.1} aria-label={`Band ${i + 1} attrition rate %`}
                          value={show(b.rate_pct)} disabled={readOnly} onChange={(e) => setBand(i, { rate_pct: numOrNull(e.target.value) })} />
                      </td>
                      <td>
                        <select className="input sup-input" aria-label={`Band ${i + 1} rate basis`} value={b.basis || "weekly"} disabled={readOnly}
                          onChange={(e) => setBand(i, { basis: e.target.value as Band["basis"] })}>
                          <option value="weekly">week</option>
                          <option value="annual">year</option>
                        </select>
                      </td>
                      <td>
                        <button type="button" className="btn btn-ghost sup-remove" aria-label={`Remove band ${i + 1}`} disabled={readOnly}
                          onClick={() => set("tenure_attrition_bands", bands.filter((_, idx) => idx !== i))}>×</button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <div className="sup-actions">
                <button type="button" className="btn btn-outline sup-add" disabled={readOnly}
                  onClick={() => {
                    const last = bands[bands.length - 1];
                    set("tenure_attrition_bands", [...bands, { from_months: last?.to_months ?? 0, to_months: null, rate_pct: null, basis: "weekly" }]);
                  }}>+ Add band</button>
                <button type="button" className="btn btn-outline sup-add" disabled={readOnly} onClick={() => set("tenure_attrition_bands", DEFAULT_BANDS)}>
                  Reset to 0–3 / 3–6 / 6–12 / 12+ months
                </button>
                <button type="button" className="btn btn-outline sup-add" onClick={loadSuggestions}>Suggest from history</button>
              </div>
              <p className="forecast-muted sup-small">
                Months convert to weeks at 52 ÷ 12 (3 months = 13 weeks). A yearly rate is divided by 52, like the flat setting.
                Blank &quot;To&quot; = open-ended. The plan&apos;s what-if attrition dial adds its points to every band.
              </p>
            </div>
            {suggest ? (
              <div className="sup-suggest" role="region" aria-label="Suggested band rates">
                <div className="label">Suggested weekly rates ({suggest.leavers} leavers over {suggest.weeks_of_history} weeks, {suggest.active} current agents with hire dates)</div>
                {suggest.left_before_production || suggest.still_in_training_or_nesting ? (
                  <p className="forecast-muted sup-small">
                    Left out: {suggest.left_before_production ?? 0} who left before production and {suggest.still_in_training_or_nesting ?? 0} still
                    in training or nesting (those losses belong in throughput %).
                  </p>
                ) : null}
                <ul>
                  {suggest.bands.map((b) => (
                    <li key={b.label}>
                      {b.label}: <strong>{b.suggested_weekly_pct === null ? "no data" : `${b.suggested_weekly_pct}%/week`}</strong>{" "}
                      <span className="forecast-muted">({b.leavers} leavers, {b.active} active)</span>
                    </li>
                  ))}
                </ul>
                <button type="button" className="btn btn-primary sup-add" disabled={readOnly} onClick={useSuggestions}>
                  Use these rates (review, then Save Settings)
                </button>
              </div>
            ) : null}
            {suggestMsg ? <p className="forecast-muted sup-small" role="status">{suggestMsg}</p> : null}
          </div>
          <figure className="sup-chart" aria-label="Tenure curve preview">
            <figcaption className="label">
              Of 100 new hires, still employed
              {curveAt(13) !== undefined ? <> — after 13 weeks: <strong>{curveAt(13)?.toFixed(1)}</strong>, after 52: <strong>{curveAt(52)?.toFixed(1)}</strong></> : null}
            </figcaption>
            {curveData ? <LineChart data={curveData} height={200} /> : <p className="forecast-muted">Enter band rates to see the curve.</p>}
          </figure>
        </div>
      ) : null}

      {/* ---------------- Hiring limits ---------------- */}
      <div id="settings-hiring-limits" className="forecast-section-title" style={{ marginTop: 22 }}>Hiring limits (used by the hiring solver)</div>
      <p className="forecast-muted">
        Set these for a site (scope with a site) or a wider scope. Blank = no limit, 0 = no hiring. Trainer capacity and classroom seats count
        people in training at the same time, including classes already in the plan.
      </p>
      <div className="grid grid-2">
        {([
          ["hiring_max_trainees", "Trainer capacity: trainees at once"],
          ["hiring_max_concurrent_classes", "Trainer capacity: classes in training at once"],
          ["hiring_classroom_seats", "Classroom seats"],
          ["hiring_max_class_size", "Maximum class size"],
          ["hiring_min_class_size", "Minimum class size"],
          ["hiring_min_weeks_between_starts", "Minimum weeks between class starts"],
          ["hiring_recruiting_lead_weeks", "Recruiting lead time (weeks from requisition to class start)"]
        ] as const).map(([key, label]) => (
          <div key={key}>
            <label className="label" htmlFor={`sup-${key}`}>{label}{marker?.(key)}</label>
            <input id={`sup-${key}`} className="input" type="number" min={0} step={1} placeholder={key.endsWith("_weeks") || key.includes("_weeks_") ? "none" : "no limit"} value={show(value[key])}
              disabled={readOnly} onChange={(e) => set(key, numOrNull(e.target.value))} />
          </div>
        ))}
        <fieldset className="sup-fieldset">
          <legend className="label">Classes may start on{marker?.("hiring_start_weekdays")}</legend>
          <div className="sup-weekdays">
            {WEEKDAYS.map((d, i) => (
              <label key={d} className="sup-check">
                <input type="checkbox" checked={weekdays.includes(i)} disabled={readOnly}
                  onChange={(e) => {
                    const next = e.target.checked ? [...weekdays, i] : weekdays.filter((x) => x !== i);
                    set("hiring_start_weekdays", next.length ? [...next].sort() : [0]);
                  }} />
                {d}
              </label>
            ))}
          </div>
          <span className="forecast-muted sup-small">The solver uses the first ticked day of the start week.</span>
        </fieldset>
      </div>
      <div className="label" style={{ marginTop: 10 }}>No class may start in these periods (blackout weeks){marker?.("hiring_blackout_weeks")}</div>
      <RangeTable caption="Hiring blackout weeks" readOnly={readOnly} addLabel="Add blackout"
        rows={(value.hiring_blackout_weeks as Range[]) ?? []} onChange={(r) => set("hiring_blackout_weeks", r)}
        columns={[{ key: "start", label: "From", type: "date" }, { key: "end", label: "To", type: "date" }, { key: "label", label: "Reason", type: "text" }]} />

      {/* ---------------- Leave and training calendar ---------------- */}
      <div id="settings-leave" className="forecast-section-title" style={{ marginTop: 22 }}>Leave and training calendar</div>
      <p className="forecast-muted">
        Turns annual leave and scheduled training into weekly shrinkage. When set, the channel shrinkage % above counts as{" "}
        <strong>other</strong> shrinkage (breaks, sickness, coaching) and the plan adds <em>Planned Leave %</em> and{" "}
        <em>Training %</em> week by week. Leave is never placed on public holidays (the Holidays list for this scope) or non-working days.
      </p>
      <div className="grid grid-2">
        <div>
          <label className="label" htmlFor="sup-leave-days">Annual leave allowance (days per FTE per year){marker?.("leave_allowance_days")}</label>
          <input id="sup-leave-days" className="input" type="number" min={0} max={100} step={0.5} placeholder="not set"
            value={show(value.leave_allowance_days)} disabled={readOnly} onChange={(e) => set("leave_allowance_days", numOrNull(e.target.value))} />
        </div>
        <div>
          <label className="label" htmlFor="sup-leave-year">Leave year starts in{marker?.("leave_year_start_month")}</label>
          <select id="sup-leave-year" className="input" value={Number(value.leave_year_start_month || 1)} disabled={readOnly}
            onChange={(e) => set("leave_year_start_month", Number(e.target.value))}>
            {MONTHS.map((m, i) => (
              <option key={m} value={i + 1}>{m}</option>
            ))}
          </select>
        </div>
        <div>
          <label className="label" htmlFor="sup-leave-cap">Most of the team on leave on any day (%){marker?.("leave_max_daily_pct")}</label>
          <input id="sup-leave-cap" className="input" type="number" min={0} max={100} step={1} placeholder="no cap"
            value={show(value.leave_max_daily_pct)} disabled={readOnly} onChange={(e) => set("leave_max_daily_pct", numOrNull(e.target.value))} />
        </div>
      </div>
      <fieldset className="sup-fieldset" style={{ marginTop: 10 }}>
        <legend className="label">Monthly phasing (relative weights: 2 = twice as much leave per working day as 1; 0 = none){marker?.("leave_phasing_monthly")}</legend>
        <div className="sup-months">
          {MONTHS.map((m, i) => (
            <label key={m} className="sup-month">
              <span>{m}</span>
              <input className="input sup-input" type="number" min={0} step={0.1} value={months[i]} disabled={readOnly}
                onChange={(e) => set("leave_phasing_monthly", months.map((x, idx) => (idx === i ? Number(e.target.value) || 0 : x)))} />
            </label>
          ))}
        </div>
      </fieldset>
      <div className="sup-two-col" style={{ marginTop: 10 }}>
        <div>
          <div className="label">Peak blackout periods (no leave allowed){marker?.("leave_blackout")}</div>
          <RangeTable caption="Leave blackout periods" readOnly={readOnly} addLabel="Add blackout"
            rows={(value.leave_blackout as Range[]) ?? []} onChange={(r) => set("leave_blackout", r)}
            columns={[{ key: "start", label: "From", type: "date" }, { key: "end", label: "To", type: "date" }, { key: "label", label: "Reason", type: "text" }]} />
        </div>
        <div>
          <div className="label">Leave peaks (e.g. school holidays){marker?.("leave_peaks")}</div>
          <RangeTable caption="Leave peaks" readOnly={readOnly} addLabel="Add peak"
            rows={(value.leave_peaks as Range[]) ?? []} onChange={(r) => set("leave_peaks", r)}
            columns={[{ key: "start", label: "From", type: "date" }, { key: "end", label: "To", type: "date" },
              { key: "multiplier", label: "× weight", type: "number", step: 0.1, min: 0, max: 20 }, { key: "label", label: "Name", type: "text" }]} />
        </div>
      </div>
      <div style={{ marginTop: 10 }}>
        <div className="label">Training and meetings{marker?.("training_events")}</div>
        <RangeTable caption="Training events" readOnly={readOnly} addLabel="Add training event"
          rows={(value.training_events as Range[]) ?? []} onChange={(r) => set("training_events", r)}
          columns={[{ key: "label", label: "Event", type: "text" }, { key: "start", label: "From", type: "date" }, { key: "end", label: "To", type: "date" },
            { key: "hours_per_week", label: "Hours / FTE / week", type: "number", step: 0.5, min: 0, max: 80 },
            { key: "share_pct", label: "% of agents", type: "number", step: 5, min: 0, max: 100 }]} />
      </div>
      {previewFailed ? <p className="forecast-muted" role="status">The preview of these figures could not be calculated.</p> : null}
      {preview?.errors?.length ? (
        <ul className="sup-warn" role="alert">
          {preview.errors.map((e) => <li key={e}>{e}</li>)}
        </ul>
      ) : null}
      {preview?.warnings?.length ? (
        <ul className="sup-warn" role="status">
          {preview.warnings.map((e) => <li key={e}>{e}</li>)}
        </ul>
      ) : null}
      {preview?.leave ? (
        <figure id="sup-leave-chart" className="sup-chart" aria-label="Weekly planned leave and training preview">
          <figcaption className="label sup-chart-head">
            <span>
              Weekly leave and training, leave year {preview.leave.year_start} to {preview.leave.year_end}: {preview.leave.placed_days} of{" "}
              {preview.leave.allowance_days} days placed{preview.leave.public_holidays ? `, ${preview.leave.public_holidays} public holidays skipped` : ""}
            </span>
            <span className="seg" role="group" aria-label="Preview year">
              {[previewYear - 1, previewYear, previewYear + 1].map((y) => (
                <button key={y} type="button" className={y === previewYear ? "active" : ""} aria-pressed={y === previewYear} onClick={() => setPreviewYear(y)}>
                  {y}
                </button>
              ))}
            </span>
          </figcaption>
          {leaveData ? <BarChart data={leaveData} height={200} stacked valueFormatter={(v) => `${v.toFixed(1)}%`} /> : null}
        </figure>
      ) : null}
    </div>
  );
}
