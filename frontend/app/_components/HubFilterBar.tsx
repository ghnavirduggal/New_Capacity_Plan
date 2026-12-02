"use client";

import { useEffect, useState } from "react";
import { apiGet } from "../../lib/api";

export type HubFilters = {
  ba?: string;
  sba?: string;
  ch?: string;
  loc?: string;
  site?: string;
  plan_type?: string;
  start_date?: string;
  end_date?: string;
  grain?: string;
};

type Options = { business_areas: string[]; sub_business_areas: string[]; channels: string[]; locations: string[]; sites: string[] };

const PLAN_TYPES = ["Volume Based", "Billable Hours Based", "FTE Based", "FTE Based Billable Transaction", "FTE Demand Based"];
const GRAINS: Array<[string, string]> = [["D", "Day"], ["W", "Week"], ["M", "Month"], ["Q", "Quarter"], ["Y", "Year"]];

export const FILTER_LABELS: Record<string, string> = {
  ba: "Business Area", sba: "Sub Business Area", ch: "LOB", loc: "Location", site: "Site", plan_type: "Plan type"
};

/** One filter bar for the Operational Dashboard and Hiring Cadence (slicers). */
export default function HubFilterBar({ value, onChange, showGrain = true }: {
  value: HubFilters; onChange: (next: HubFilters) => void; showGrain?: boolean;
}) {
  const [opts, setOpts] = useState<Options>({ business_areas: [], sub_business_areas: [], channels: [], locations: [], sites: [] });

  useEffect(() => {
    const q = new URLSearchParams();
    if (value.ba) q.set("ba", value.ba);
    apiGet<Options>(`/api/forecast/ops/options${q.toString() ? `?${q}` : ""}`).then(setOpts).catch(() => undefined);
  }, [value.ba]);

  const set = (k: keyof HubFilters, v: string) => {
    const next: HubFilters = { ...value, [k]: v || undefined };
    if (k === "ba") Object.assign(next, { sba: undefined, ch: undefined, loc: undefined, site: undefined });
    onChange(next);
  };
  const select = (k: keyof HubFilters, label: string, list: string[]) => (
    <label className="hub-filter">
      <span>{label}</span>
      <select className="select" aria-label={label} value={value[k] ?? ""} onChange={(e) => set(k, e.target.value)}>
        <option value="">All</option>
        {(value[k] && !list.includes(value[k] as string) ? [value[k] as string, ...list] : list).map((o) => <option key={o} value={o}>{o}</option>)}
      </select>
    </label>
  );
  const active = (Object.keys(FILTER_LABELS) as Array<keyof HubFilters>).filter((k) => value[k]);

  return (
    <div className="hub-filterbar" role="search" aria-label="Dashboard filters">
      <div className="hub-filter-row">
        {select("ba", "Business Area", opts.business_areas)}
        {select("sba", "Sub Business Area", opts.sub_business_areas)}
        {select("ch", "LOB", opts.channels)}
        {select("loc", "Location", opts.locations)}
        {select("site", "Site", opts.sites)}
        {select("plan_type", "Plan type", PLAN_TYPES)}
        <label className="hub-filter">
          <span>From</span>
          <input className="input" type="date" aria-label="From" value={value.start_date ?? ""} onChange={(e) => set("start_date", e.target.value)} />
        </label>
        <label className="hub-filter">
          <span>To</span>
          <input className="input" type="date" aria-label="To" value={value.end_date ?? ""} onChange={(e) => set("end_date", e.target.value)} />
        </label>
        {showGrain ? (
          <label className="hub-filter">
            <span>Grain</span>
            <select className="select" aria-label="Grain" value={value.grain ?? "W"} onChange={(e) => set("grain", e.target.value)}>
              {GRAINS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
          </label>
        ) : null}
      </div>
      {active.length ? (
        <div className="hub-chips" aria-label="Active filters">
          {active.map((k) => (
            <button key={k} type="button" className="hub-chip" onClick={() => set(k, "")} aria-label={`Remove filter ${FILTER_LABELS[k]}: ${value[k]}`}>
              {FILTER_LABELS[k]}: <strong>{value[k]}</strong> <span aria-hidden="true">×</span>
            </button>
          ))}
          <button type="button" className="link-button" onClick={() => onChange({ grain: value.grain, start_date: value.start_date, end_date: value.end_date })}>
            Clear all
          </button>
        </div>
      ) : null}
    </div>
  );
}
