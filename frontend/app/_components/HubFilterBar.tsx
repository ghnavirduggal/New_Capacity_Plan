"use client";

import { useEffect, useRef, useState } from "react";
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

type Options = { business_areas: string[]; sub_business_areas: string[]; channels: string[]; locations: string[]; sites: string[]; plan_types?: string[] };
const GRAINS: Array<[string, string]> = [["D", "Day"], ["W", "Week"], ["M", "Month"], ["Q", "Quarter"], ["Y", "Year"]];

export const FILTER_LABELS: Record<string, string> = {
  ba: "Business Area", sba: "Sub Business Area", ch: "LOB", loc: "Location", site: "Site", plan_type: "Plan type"
};

/** One filter bar for the Operational Dashboard and Hiring Cadence (slicers). */
export default function HubFilterBar({ value, onChange, showGrain = true }: {
  value: HubFilters; onChange: (next: HubFilters) => void; showGrain?: boolean;
}) {
  const [opts, setOpts] = useState<Options>({ business_areas: [], sub_business_areas: [], channels: [], locations: [], sites: [], plan_types: [] });

  // Each list is narrowed by every other filter already chosen, so a site of another location
  // or sub business area is never offered (choosing one matched no plan and showed 0s).
  // The options can arrive after another change (dates, grain, tab): clear against what is chosen then.
  const latest = useRef({ value, onChange });
  latest.current = { value, onChange };
  const facet = [value.ba, value.sba, value.ch, value.loc, value.site, value.plan_type];
  useEffect(() => {
    const q = new URLSearchParams();
    (["ba", "sba", "ch", "loc", "site", "plan_type"] as const).forEach((k) => { if (value[k]) q.set(k, value[k] as string); });
    let live = true;
    apiGet<Options>(`/api/forecast/ops/options${q.toString() ? `?${q}` : ""}`).then((o) => {
      if (!live) return;
      setOpts(o);
      // A choice that no longer fits the others (e.g. Site after Location changed) is cleared.
      // Plan type and business area are faceted too (RC10-5): a type no matching plan has read 0s.
      const lists: Partial<Record<keyof HubFilters, string[]>> = {
        ba: o.business_areas, sba: o.sub_business_areas, ch: o.channels, loc: o.locations, site: o.sites,
        ...(o.plan_types ? { plan_type: o.plan_types } : {})       // an older API without the list clears nothing
      };
      const { value: now, onChange: change } = latest.current;
      const stale = (Object.keys(lists) as Array<keyof HubFilters>).filter((k) => now[k] && !lists[k]!.includes(now[k] as string));
      if (stale.length) change({ ...now, ...Object.fromEntries(stale.map((k) => [k, undefined])) });
    }).catch(() => undefined);
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, facet);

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
        {select("plan_type", "Plan type", opts.plan_types ?? [])}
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
