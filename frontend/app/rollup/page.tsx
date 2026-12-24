"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import AppShell from "../_components/AppShell";
import SupplyDemandChart from "../_components/SupplyDemandChart";
import { useGlobalLoader } from "../_components/GlobalLoader";
import { useToast } from "../_components/ToastProvider";
import { apiPost } from "../../lib/api";
import { downloadCsv } from "../../lib/csv";

/**
 * Capacity roll-up: requirement vs supply summed up the organisation.
 *   Business view: Organisation > Business Area > Sub Business Area > LOB > Site
 *   Location view: Organisation > Location > Site
 * The current position lives in the URL so a view can be bookmarked or shared.
 */

type Dimension = "business" | "location";
type Child = {
  key: string; value: string; label: string; plans: number; avg_required: number; avg_supply: number;
  avg_over_under: number; peak_hiring_need: number; weeks_short: number;
};
type Rollup = {
  dimension: Dimension;
  grain: string;
  path: Array<{ key: string; label: string; value: string }>;
  child_level: { key: string; label: string } | null;
  periods: string[];
  series: { required: number[]; supply: number[]; over_under: number[]; hiring_need: number[]; productive_required: number[] };
  summary: { plans: number; alternatives_excluded?: number; excluded?: Array<{ plan_id: number; plan_name: string; excluded: string }>; avg_required: number; avg_supply: number; avg_over_under: number; peak_hiring_need: number; periods_short: number;
    short_from?: string | null; short_whole_span?: boolean };
  children: Child[];
  plan_list: Array<{ id: number; plan_name: string; plan_type: string; business_area: string; sub_business_area: string; channel: string; location: string; site: string }>;
};

const KEYS: Record<Dimension, string[]> = { business: ["ba", "sba", "channel", "site"], location: ["location", "site"] };
const fmt = (v: number | null | undefined, d = 1) =>
  v === null || v === undefined || !Number.isFinite(v) ? "—" : v.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });

function RollupView() {
  const router = useRouter();
  const params = useSearchParams();
  const { setLoading } = useGlobalLoader();
  const { notify } = useToast();
  const dimension: Dimension = params.get("dim") === "location" ? "location" : "business";
  const grain = params.get("grain") === "month" ? "month" : "week";
  const path = useMemo(() => {
    const p: Record<string, string> = {};
    for (const k of KEYS[dimension]) {
      if (!params.has(k)) break;
      p[k] = params.get(k) ?? "";
    }
    return p;
  }, [params, dimension]);
  const [data, setData] = useState<Rollup | null>(null);

  const go = useCallback(
    (next: { dim?: Dimension; grain?: string; path?: Record<string, string> }) => {
      const q = new URLSearchParams();
      const dim = next.dim ?? dimension;
      q.set("dim", dim);
      q.set("grain", next.grain ?? grain);
      const p = next.path ?? path;
      for (const k of KEYS[dim]) {
        if (!(k in p)) break;
        q.set(k, p[k]);
      }
      router.push(`/rollup?${q.toString()}`);
    },
    [dimension, grain, path, router]
  );

  useEffect(() => {
    let active = true;
    setLoading(true);
    apiPost<Rollup>("/api/planning/rollup/hierarchy", { dimension, grain, path })
      .then((res) => active && setData(res))
      .catch((e) => {
        if (!active) return;
        setData(null);               // not the previous level's figures under this level's labels
        notify("error", e?.message || "Could not load the roll-up.");
      })
      .finally(() => active && setLoading(false));
    return () => {
      active = false;
      setLoading(false);             // leaving while it loads must clear the full-page loader too
    };
  }, [dimension, grain, path, notify, setLoading]);

  const drill = (child: Child) => go({ path: { ...path, [child.key]: child.value } });
  const crumbTo = (depth: number) => {
    const p: Record<string, string> = {};
    KEYS[dimension].slice(0, depth).forEach((k) => {
      p[k] = path[k];
    });
    go({ path: p });
  };

  const s = data?.summary;
  const tiles = s
    ? [
        { label: "Plans", value: String(s.plans) },
        { label: "Avg required FTE", value: fmt(s.avg_required) },
        { label: "Avg projected supply", value: fmt(s.avg_supply) },
        { label: "Avg net over / under", value: fmt(s.avg_over_under), tone: s.avg_over_under < 0 ? "neg" : "pos" },
        // Both count from the current period on (RB8-5); a history roll-up shows its whole span.
        { label: `Peak hiring need${sinceLabel(s)}`, value: fmt(s.peak_hiring_need), tone: s.peak_hiring_need > 0 ? "neg" : undefined },
        { label: `${grain === "month" ? "Months" : "Weeks"} short${sinceLabel(s)}`, value: String(s.periods_short) }
      ]
    : [];

  return (
    <AppShell crumbs="CAP-CONNECT / Capacity Roll-up">
      <div className="rollup-page">
        <section className="section rollup-card">
          <div className="rollup-toolbar">
            <div>
              <h4 className="ghanii" style={{ margin: 0 }}>Capacity Roll-up</h4>
              <nav className="rollup-crumbs" aria-label="Roll-up level">
                <button type="button" onClick={() => crumbTo(0)} className={data?.path.length ? "" : "current"}>Organisation</button>
                {(data?.path ?? []).map((p, i) => (
                  <span key={p.key}>
                    <span aria-hidden="true"> › </span>
                    <button type="button" onClick={() => crumbTo(i + 1)} className={i === (data?.path.length ?? 0) - 1 ? "current" : ""}
                      title={p.label}>{p.value || "(not set)"}</button>
                  </span>
                ))}
              </nav>
            </div>
            <div className="rollup-controls">
              <div className="seg" role="group" aria-label="Roll-up by">
                <button type="button" className={dimension === "business" ? "active" : ""} aria-pressed={dimension === "business"}
                  onClick={() => go({ dim: "business", path: {} })}>Business</button>
                <button type="button" className={dimension === "location" ? "active" : ""} aria-pressed={dimension === "location"}
                  onClick={() => go({ dim: "location", path: {} })}>Location</button>
              </div>
              {dimension === "business" && path.ba ? (
                <Link className="btn btn-primary" href={`/rollup/optimise?${new URLSearchParams(
                  Object.fromEntries(["ba", "sba", "channel", "site"].filter((k) => path[k]).map((k) => [k, path[k]]))
                ).toString()}`}>Optimise cost</Link>
              ) : null}
              <div className="seg" role="group" aria-label="Grain">
                <button type="button" className={grain === "week" ? "active" : ""} aria-pressed={grain === "week"} onClick={() => go({ grain: "week" })}>Week</button>
                <button type="button" className={grain === "month" ? "active" : ""} aria-pressed={grain === "month"} onClick={() => go({ grain: "month" })}>Month</button>
              </div>
            </div>
          </div>
          <p className="forecast-muted" style={{ margin: "8px 0 0" }}>
            {dimension === "business" ? "Organisation › Business Area › Sub Business Area › LOB › Site" : "Organisation › Location › Site"}.
            Net over/under nets surpluses against shortfalls; hiring need adds up each plan&apos;s own shortfall, since people can&apos;t always move between scopes.
          </p>

          {tiles.length ? (
            <div className="rollup-tiles">
              {tiles.map((t) => (
                <div key={t.label} className={`rollup-tile ${t.tone ?? ""}`}>
                  <span>{t.label}</span>
                  <strong>{t.value}</strong>
                </div>
              ))}
            </div>
          ) : null}
        </section>

        {/* Above the figures and not in the plan table: with every plan left out there is no table. */}
        {s?.alternatives_excluded || s?.excluded?.length ? (
          <section className="section rollup-card">
            {s.alternatives_excluded ? (
              <p className="forecast-muted" role="note">
                {s.alternatives_excluded} alternative{s.alternatives_excluded === 1 ? "" : "s"} not included
                (roll-ups add up current plans only).
              </p>
            ) : null}
            {s.excluded?.map((x) => (
              <p key={x.plan_id} role="note"><strong>Left out of the totals: {x.plan_name}.</strong> {x.excluded}</p>
            ))}
          </section>
        ) : null}

        {data && data.periods.length ? (
          <section className="section rollup-card">
            <SupplyDemandChart
              periods={data.periods}
              series={{
                required: data.series.required,
                supply: data.series.supply,
                hiringNeed: data.series.hiring_need,
                productive: data.series.productive_required.some((v) => v > 0) ? data.series.productive_required : undefined
              }}
              dateMode={grain === "month" ? "month" : "week"}
              title="Roll-up required vs projected supply"
            />
          </section>
        ) : data ? (
          <section className="section rollup-card"><div className="forecast-muted">{s?.excluded?.length ? "No plan at this level could be added up; the reasons are above." : "No current plans at this level yet."}</div></section>
        ) : null}

        {data?.child_level && data.children.length ? (
          <section className="section rollup-card">
            <div className="rollup-section-head">
              <h4 className="ghanii" style={{ margin: 0 }}>By {data.child_level.label}</h4>
              <button type="button" className="btn btn-light" onClick={() => downloadCsv(`rollup_by_${data.child_level?.key}.csv`, data.children)}>Export CSV</button>
            </div>
            <div className="table-wrap">
              <table className="table rollup-table">
                <thead>
                  <tr>
                    <th>{data.child_level.label}</th><th>Plans</th><th>Avg required</th><th>Avg supply</th>
                    <th>Avg over / under</th><th>Peak hiring need{sinceLabel(data.summary)}</th><th>{grain === "month" ? "Months" : "Weeks"} short{sinceLabel(data.summary)}</th>
                  </tr>
                </thead>
                <tbody>
                  {data.children.map((c) => (
                    <tr key={c.value || "(not set)"}>
                      <td><button type="button" className="link-button" onClick={() => drill(c)}>{c.label} ›</button></td>
                      <td>{c.plans}</td>
                      <td>{fmt(c.avg_required)}</td>
                      <td>{fmt(c.avg_supply)}</td>
                      <td className={c.avg_over_under < 0 ? "cell-neg" : "cell-pos"}>{fmt(c.avg_over_under)}</td>
                      <td className={c.peak_hiring_need > 0 ? "cell-neg" : ""}>{fmt(c.peak_hiring_need)}</td>
                      <td>{c.weeks_short}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        ) : null}

        {data && data.plan_list.length ? (
          <section className="section rollup-card">
            <h4 className="ghanii" style={{ marginTop: 0 }}>Plans in this view</h4>
            {data.plan_list.length > 200 ? (
              <p className="forecast-muted" role="note">Showing the first 200 of {data.plan_list.length} plans.</p>
            ) : null}
            <div className="table-wrap">
              <table className="table rollup-table">
                <thead>
                  <tr><th>Plan</th><th>Type</th><th>Business Area</th><th>Sub Business Area</th><th>LOB</th><th>Location</th><th>Site</th></tr>
                </thead>
                <tbody>
                  {data.plan_list.slice(0, 200).map((p) => (
                    <tr key={p.id}>
                      <td><Link href={`/plan/${p.id}`} className="link-button">{p.plan_name}</Link></td>
                      <td><span className={`type-badge ${p.plan_type === "FTE Demand Based" ? "type-badge--demand" : ""}`}>{p.plan_type}</span></td>
                      <td>{p.business_area}</td><td>{p.sub_business_area}</td><td>{p.channel}</td><td>{p.location}</td><td>{p.site}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        ) : null}
      </div>
    </AppShell>
  );
}

function sinceLabel(s: { short_from?: string | null; short_whole_span?: boolean }) {
  if (s.short_whole_span) return " (whole plan)";
  return s.short_from ? ` (from ${s.short_from})` : "";
}

export default function RollupPage() {
  return (
    <Suspense fallback={null}>
      <RollupView />
    </Suspense>
  );
}
