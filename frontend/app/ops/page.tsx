"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import AppShell from "../_components/AppShell";
import HiringCadence from "../_components/HiringCadence";
import HubFilterBar, { type HubFilters } from "../_components/HubFilterBar";
import { useGlobalLoader } from "../_components/GlobalLoader";
import ConfirmDialog from "../_components/ConfirmDialog";
import { useToast } from "../_components/ToastProvider";
import { apiPost } from "../../lib/api";
import { hubDefaultRange } from "../../lib/dates";
import { isFilterValue } from "../../lib/hub-filters";
import { BudgetTab, CapacityTab, CostTab, FreshnessTab, LeftOut, MixTab } from "./tabs";

/**
 * Operational Dashboard: the hub. One filter bar drives every tab; clicking a
 * chart element filters everything (cross-filter); plans link through to the
 * plan. Filters live in the URL (shareable); saved views live in this browser.
 */

const TABS: Array<[string, string]> = [
  ["capacity", "Capacity"], ["hiring", "Hiring"], ["attrition_shrinkage", "Attrition & Shrinkage"],
  ["budget", "Budget vs Actual"], ["cost", "Cost"], ["freshness", "Data freshness"]
];
const FILTER_KEYS: Array<keyof HubFilters> = ["ba", "sba", "ch", "loc", "site", "plan_type", "start_date", "end_date", "grain"];
const VIEWS_KEY = "cap.ops.views";
type SavedView = { name: string; tab: string; filters: HubFilters; by?: string };

function defaults(): HubFilters {
  return { ...hubDefaultRange(), grain: "W" };
}

function OpsHub() {
  const router = useRouter();
  const params = useSearchParams();
  const { setLoading } = useGlobalLoader();
  const { notify } = useToast();
  const tab = TABS.some(([k]) => k === params.get("tab")) ? (params.get("tab") as string) : "capacity";
  const by = params.get("by") || "ba";
  const filters = useMemo<HubFilters>(() => {
    const f: HubFilters = {};
    FILTER_KEYS.forEach((k) => { const v = params.get(k); if (v) f[k] = v; });
    return { ...defaults(), ...f };
  }, [params]);
  // Each response is tagged with the request it answers, so a tab never
  // renders another tab's (or older filters') data while the next one loads.
  const [result, setResult] = useState<{ key: string; data: any } | null>(null);
  const reqKey = JSON.stringify([tab, filters, by]);
  const data = result?.key === reqKey ? result.data : null;
  // The same tag for a failed request, so the panel says so instead of "Loading…" for ever.
  const [failed, setFailed] = useState<{ key: string; text: string } | null>(null);
  const [views, setViews] = useState<SavedView[]>([]);
  const [viewName, setViewName] = useState("");
  const [removing, setRemoving] = useState<SavedView[]>([]);      // asked about before they go
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);

  const go = useCallback((next: { tab?: string; filters?: HubFilters; by?: string }) => {
    const q = new URLSearchParams();
    q.set("tab", next.tab ?? tab);
    const f = next.filters ?? filters;
    FILTER_KEYS.forEach((k) => { if (f[k]) q.set(k, f[k] as string); });
    const b = next.by ?? by;
    if (b !== "ba") q.set("by", b);
    router.push(`/ops?${q.toString()}`, { scroll: false });
  }, [by, filters, router, tab]);
  const pick = (k: keyof HubFilters, v: string) => {
    if (isFilterValue(k, v)) go({ filters: { ...filters, [k]: v || undefined } });
  };

  useEffect(() => {
    try { setViews(JSON.parse(localStorage.getItem(VIEWS_KEY) || "[]")); } catch { setViews([]); }
  }, []);
  const persistViews = (next: SavedView[]) => {
    setViews(next);
    try { localStorage.setItem(VIEWS_KEY, JSON.stringify(next)); } catch { /* storage disabled */ }
  };

  useEffect(() => {
    if (tab === "hiring") return;
    let active = true;
    setFailed(null);
    setLoading(true);
    apiPost<{ data: any }>("/api/ops/hub", { tab, filters: { ...filters, by } })
      .then((r) => active && setResult({ key: reqKey, data: r.data }))
      .catch((e) => {
        if (!active) return;
        const text = e?.message || "Could not load the dashboard.";
        setFailed({ key: reqKey, text });
        notify("error", text);
      })
      .finally(() => active && setLoading(false));
    // Leaving while it loads must clear the full-page loader too; a next request sets it again.
    return () => { active = false; setLoading(false); };
  }, [reqKey, tab, filters, by, notify, setLoading]);

  const onTabKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const i = TABS.findIndex(([k]) => k === tab);
    const next = e.key === "ArrowRight" ? (i + 1) % TABS.length : e.key === "ArrowLeft" ? (i - 1 + TABS.length) % TABS.length
      : e.key === "Home" ? 0 : e.key === "End" ? TABS.length - 1 : -1;
    if (next < 0) return;
    e.preventDefault();
    go({ tab: TABS[next][0] });
    tabRefs.current[next]?.focus();
  };

  return (
    <AppShell crumbs="CAP-CONNECT / Operational Dashboard">
      {removing.length ? (
        <ConfirmDialog title={removing.length === 1 ? "Remove this saved view?" : `Remove ${removing.length} saved views?`}
          body="It is removed from this browser and cannot be brought back." lines={removing.map((v) => v.name)}
          confirmLabel="Remove" onCancel={() => setRemoving([])}
          onConfirm={() => { persistViews(views.filter((v) => !removing.includes(v))); setRemoving([]); }} />
      ) : null}
      <div className="hub-page">
        <section className="section hub-card">
          <div className="hub-toolbar">
            <h4 className="ghanii" style={{ margin: 0 }}>Operational Dashboard</h4>
            <div className="hub-actions">
              <label className="hub-filter hub-filter-inline">
                <span>Saved view</span>
                <select className="select" value="" aria-label="Saved view" onChange={(e) => {
                  const v = views.find((x) => x.name === e.target.value);
                  if (v) go({ tab: v.tab, filters: v.filters, by: v.by });
                }}>
                  <option value="">{views.length ? "Open a saved view…" : "No saved views yet"}</option>
                  {views.map((v) => <option key={v.name} value={v.name}>{v.name}</option>)}
                </select>
              </label>
              <input className="input" placeholder="Name this view" value={viewName} maxLength={60} aria-label="Name for the saved view"
                onChange={(e) => setViewName(e.target.value)} style={{ width: 160 }} />
              <button type="button" className="btn btn-light" disabled={!viewName.trim()} onClick={() => {
                const name = viewName.trim();
                persistViews([...views.filter((v) => v.name !== name), { name, tab, filters, by }].slice(-30));
                setViewName("");
                notify("success", `Saved view “${name}”.`);
              }}>Save view</button>
              {views.length ? (
                <select className="select" value="" aria-label="Remove a saved view" onChange={(e) => {
                  const i = e.target.value;
                  setRemoving(i === "all" ? views : views.filter((_v, n) => String(n) === i));
                }}>
                  <option value="">Remove a view…</option>
                  {views.map((v, i) => <option key={v.name} value={i}>{v.name}</option>)}
                  {views.length > 1 ? <option value="all">All saved views</option> : null}
                </select>
              ) : null}
              <button type="button" className="btn btn-light" onClick={() => {
                const href = window.location.href;
                Promise.resolve()
                  .then(() => navigator.clipboard.writeText(href))
                  .then(() => notify("success", "Link copied: it opens this exact view."))
                  .catch(() => notify("warning", "Copy the address from the browser bar: it opens this exact view."));
              }}>Copy link</button>
            </div>
          </div>
          <div style={{ marginTop: 12 }}>
            <HubFilterBar value={filters} onChange={(f) => go({ filters: f })} />
          </div>
        </section>

        <div className="hub-tabs" role="tablist" aria-label="Dashboard sections" onKeyDown={onTabKey}>
          {TABS.map(([k, label], i) => (
            <button key={k} ref={(el) => { tabRefs.current[i] = el; }} type="button" role="tab" id={`hub-tab-${k}`}
              aria-selected={tab === k} aria-controls="hub-panel" tabIndex={tab === k ? 0 : -1} className="hub-tab" onClick={() => go({ tab: k })}>
              {label}
            </button>
          ))}
        </div>

        <div id="hub-panel" role="tabpanel" aria-labelledby={`hub-tab-${tab}`}>
          {tab === "hiring" ? <HiringCadence filters={filters} onFilter={pick} /> : null}
          {tab !== "hiring" && !data ? <div className="forecast-muted">{failed?.key === reqKey ? failed.text : "Loading…"}</div> : null}
          {tab !== "hiring" && data ? <LeftOut plans={data.excluded} /> : null}
          {tab === "capacity" && data?.kpis ? <CapacityTab data={data} pick={pick} /> : null}
          {tab === "attrition_shrinkage" && data?.tables ? <MixTab data={data} pick={pick} by={by} setBy={(b) => go({ by: b })} /> : null}
          {tab === "budget" && data?.tables ? <BudgetTab data={data} pick={pick} by={by} setBy={(b) => go({ by: b })} /> : null}
          {tab === "cost" && data?.breakdown ? <CostTab data={data} pick={pick} /> : null}
          {tab === "freshness" && data?.alerts ? <FreshnessTab data={data} /> : null}
        </div>
      </div>
    </AppShell>
  );
}

export default function OpsPage() {
  return (
    <Suspense fallback={null}>
      <OpsHub />
    </Suspense>
  );
}
