"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import ConfirmDialog from "../_components/ConfirmDialog";
import { useToast } from "../_components/ToastProvider";
import { apiGet, apiPost } from "../../lib/api";
import { localMondayIso as mondayIso } from "../../lib/dates";
import { useMe } from "../../lib/me";
import { costSummary, scopeCurrency, scopeMoney } from "../../lib/money";

/**
 * Settings › Cost: what an FTE costs, so a plan can be shown in money.
 *
 * Scopes (a plan uses the most specific that applies): organisation-wide defaults,
 * a site (its currency and costs for every business area), a business area, or a
 * business area at one site. Each save is a version effective from its date, like
 * the other settings. Only planners and admins can see costs; organisation-wide and
 * site figures (and the reporting currency and conversion rates) are set by a tenant
 * administrator, business-area figures by a planner in that business area.
 */

type ScopeType = "global" | "site" | "ba" | "ba_site";
type Version = { effective_date: string; settings: Record<string, any> };
type ScopeRow = { scope_key: string; scope_type: ScopeType; ba: string; site: string; versions: number; latest: Version | null; can_edit: boolean; not_used?: boolean };

const SCOPE_LABEL: Record<ScopeType, string> = {
  global: "Organisation-wide", site: "Site", ba: "Business area", ba_site: "Business area at a site"
};
const CURRENCIES = ["GBP", "INR", "USD", "EUR"];

type Form = {
  currency: string;
  annual_cost_per_fte: string;
  overtime_hourly_rate: string;
  overtime_premium: string;
  max_overtime_pct: string;
  cost_per_hire: string;
  agency_cost_per_hour: string;
  agency_cost_per_week: string;
  agency_lead_weeks: string;
  /** "" inherits from the wider scope; "no" turns agency off here (RD9-4). */
  agency_available: "" | "yes" | "no";
  reporting_currency: string;
  fx: Array<{ code: string; rate: string }>;
};

const EMPTY: Form = {
  currency: "", annual_cost_per_fte: "", overtime_hourly_rate: "", overtime_premium: "", max_overtime_pct: "", cost_per_hire: "",
  agency_cost_per_hour: "", agency_cost_per_week: "", agency_lead_weeks: "", agency_available: "", reporting_currency: "", fx: []
};
const NUM_KEYS = ["annual_cost_per_fte", "overtime_hourly_rate", "overtime_premium", "max_overtime_pct", "cost_per_hire",
  "agency_cost_per_hour", "agency_cost_per_week", "agency_lead_weeks"] as const;

function toForm(s: Record<string, any> | undefined): Form {
  const f: Form = { ...EMPTY, fx: [] };
  if (!s) return f;
  NUM_KEYS.forEach((k) => { if (s[k] !== undefined && s[k] !== null) f[k] = String(s[k]); });
  f.currency = s.currency ?? "";
  f.agency_available = s.agency_available === false ? "no" : s.agency_available === true ? "yes" : "";
  f.reporting_currency = s.reporting_currency ?? "";
  f.fx = Object.entries(s.fx_rates ?? {}).map(([code, rate]) => ({ code, rate: String(rate) }));
  return f;
}

export default function CostSettings() {
  const { notify } = useToast();
  const { me, isTenantAdmin } = useMe();
  const canSeeAny = Boolean(me?.roles.some((m) => m.role === "capacity.planner" || m.role === "capacity.admin"));
  const [scopes, setScopes] = useState<ScopeRow[]>([]);
  const [baOptions, setBaOptions] = useState<string[]>([]);
  const [siteOptions, setSiteOptions] = useState<string[]>([]);
  const [scopeType, setScopeType] = useState<ScopeType>("global");
  const [ba, setBa] = useState("");
  const [site, setSite] = useState("");
  const [scopesFailed, setScopesFailed] = useState(false);
  const [versions, setVersions] = useState<Version[]>([]);
  const [canEdit, setCanEdit] = useState(false);
  const [eff, setEff] = useState(mondayIso());
  const [form, setForm] = useState<Form>(EMPTY);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const scopeRun = useRef(0);           // moves on when the scope changes, also while saving
  // Removing a version asks first, opening on Cancel (RC11-9: it was one click).
  const [askRemove, setAskRemove] = useState<string | null>(null);
  const [askReplace, setAskReplace] = useState<string | null>(null);

  const loadScopes = useCallback(() => {
    apiGet<{ scopes: ScopeRow[] }>("/api/cost/scopes").then((r) => { setScopes(r.scopes ?? []); setScopesFailed(false); })
      .catch(() => { setScopes([]); setScopesFailed(true); });
  }, []);
  useEffect(() => {
    if (!canSeeAny) return;
    loadScopes();
    apiGet<{ business_areas?: string[] }>("/api/forecast/headcount/options")
      .then((r) => setBaOptions(r.business_areas ?? []))
      .catch(() => setBaOptions([]));
  }, [canSeeAny, loadScopes]);
  useEffect(() => {
    // A site's costs apply in every business area, so that scope suggests every site.
    const area = scopeType === "ba_site" ? ba : "";
    if (!canSeeAny || (scopeType !== "site" && !area)) { setSiteOptions([]); return; }
    let active = true;
    apiGet<{ sites?: string[] }>(`/api/forecast/headcount/options?${area ? `ba=${encodeURIComponent(area)}` : "all_sites=true"}`)
      .then((r) => { if (active) setSiteOptions(r.sites ?? []); })
      .catch(() => { if (active) setSiteOptions([]); });
    return () => { active = false; };
  }, [ba, canSeeAny, scopeType]);

  const needsBa = scopeType === "ba" || scopeType === "ba_site";
  const needsSite = scopeType === "site" || scopeType === "ba_site";
  const scopeReady = (!needsBa || ba.trim()) && (!needsSite || site.trim());

  const payloadScope = useMemo(
    () => ({ scope_type: scopeType, ba: needsBa ? ba.trim() : "", site: needsSite ? site.trim() : "" }),
    [ba, needsBa, needsSite, scopeType, site]);
  useEffect(() => {
    scopeRun.current += 1;
    setVersions([]);
    if (!canSeeAny || !scopeReady) { setCanEdit(false); setLoading(false); return; }
    let active = true;
    // The form still holds the scope just left: nothing is saved or removed until this one loads (B13-3).
    setLoading(true);
    apiGet<{ versions: Version[]; can_edit: boolean }>(`/api/cost/settings?${new URLSearchParams(payloadScope)}`)
      .then((r) => {
        if (!active) return;
        const vs = r.versions ?? [];
        setVersions(vs);
        setCanEdit(Boolean(r.can_edit));
        const latest = vs[vs.length - 1];
        setForm(toForm(latest?.settings));
        // A save is a new version from this week (RD12-5: the form opened on the latest
        // version's date, so "change and Save" silently replaced that past version). Only the
        // Edit button on a row opens an old date.
        setEff(mondayIso());
        setLoading(false);
      })
      .catch((e: any) => {
        if (!active) return;
        setVersions([]);
        setCanEdit(false);
        setForm(EMPTY);
        setLoading(false);
        notify("error", e?.message || "Could not load cost settings.");
      });
    return () => { active = false; };
  }, [canSeeAny, notify, payloadScope, scopeReady]);

  const save = async (replace = false) => {
    if (!replace && versions.some((v) => v.effective_date === eff)) {
      setAskReplace(eff);
      return;
    }
    const settings: Record<string, any> = {};
    NUM_KEYS.forEach((k) => { if (form[k].trim() !== "") settings[k] = Number(form[k]); });
    if (form.currency) settings.currency = form.currency;
    if (form.agency_available) settings.agency_available = form.agency_available === "yes";
    if (scopeType === "global") {
      if (form.reporting_currency) settings.reporting_currency = form.reporting_currency;
      const fx = form.fx.filter((r) => r.code.trim() && r.rate.trim());
      if (fx.length) settings.fx_rates = Object.fromEntries(fx.map((r) => [r.code.trim().toUpperCase(), Number(r.rate)]));
    }
    const run = scopeRun.current;
    setBusy(true);
    try {
      const r = await apiPost<{ versions: Version[] }>("/api/cost/settings", { scope: payloadScope, effective_date: eff, settings, replace });
      if (run === scopeRun.current) setVersions(r.versions ?? []);
      loadScopes();
      notify("success", `Cost settings saved (effective ${eff}).`);
    } catch (e: any) {
      // Someone saved a version on this date since the page loaded: ask, as for a known one
      // (review on #141). Not once another scope is chosen: "Replace" would save to that one.
      if (run === scopeRun.current && e?.status === 409 && !replace) { setAskReplace(eff); return; }
      notify("error", e?.message || "Could not save cost settings.");
    } finally {
      setBusy(false);
    }
  };
  const removeVersion = async (date: string) => {
    const run = scopeRun.current;
    setBusy(true);
    try {
      const r = await apiPost<{ versions: Version[] }>("/api/cost/settings/delete", { scope: payloadScope, effective_date: date });
      if (run === scopeRun.current) {
        // The form showed the removed figures: Save would have put them back.
        const left = r.versions ?? [];
        setVersions(left);
        setForm(toForm(left[left.length - 1]?.settings));
        setEff(mondayIso());
      }
      loadScopes();
      notify("success", `Removed the version effective ${date}.`);
    } catch (e: any) {
      notify("error", e?.message || "Could not remove that version.");
    } finally {
      setBusy(false);
    }
  };

  const preview = useMemo(() => {
    const annual = Number(form.annual_cost_per_fte);
    if (!form.annual_cost_per_fte || !Number.isFinite(annual)) return null;
    return { weekly: annual / 52, daily: annual / 364 };
  }, [form.annual_cost_per_fte]);

  if (me && !canSeeAny) {
    return <p className="forecast-muted settings-readonly-note" role="note">Costs are visible to planners and admins only.</p>;
  }
  const cur = scopeCurrency(form, scopeType);
  const field = (key: (typeof NUM_KEYS)[number], label: string, hint: string, opts: { step?: number; min?: number; max?: number } = {}) => (
    <label key={key}>
      <span className="label">{label}<span className="forecast-muted"> · {hint}</span></span>
      <input className="input" type="number" inputMode="decimal" step={opts.step ?? "any"} min={opts.min ?? 0} max={opts.max}
        value={form[key]} onChange={(e) => setForm({ ...form, [key]: e.target.value })} />
    </label>
  );

  return (
    <div className="cost-settings">
      {askReplace ? (
        <ConfirmDialog title="Replace this cost version?" body={`A version effective ${askReplace} already exists. Saving replaces it, and plans are re-priced from that date with the new figures. To record a change from this week instead, set "Effective from" to this week.`}
          confirmLabel="Replace" onCancel={() => setAskReplace(null)}
          onConfirm={() => { setAskReplace(null); void save(true); }} />
      ) : null}
      {askRemove ? (
        <ConfirmDialog title="Remove cost version?" body={`Remove the cost settings effective ${askRemove}? Plans priced from that date use the version before it.`}
          confirmLabel="Remove" onCancel={() => setAskRemove(null)}
          onConfirm={() => { const d = askRemove; setAskRemove(null); void removeVersion(d); }} />
      ) : null}
      <p className="forecast-muted" style={{ marginTop: 0 }}>
        Turns FTE into money on each plan (Cost section, close-the-gap comparison, scenario and plan compare, roll-ups and the
        Excel export). Only planners and admins see these figures. A plan uses, from least to most specific: organisation-wide,
        its site, its business area, then its business area at its site. Leave a field empty to inherit it.
      </p>
      <div className="seg-toggle" role="group" aria-label="Cost scope">
        {(Object.keys(SCOPE_LABEL) as ScopeType[]).map((t) => (
          <button key={t} type="button" className={scopeType === t ? "on" : ""} aria-pressed={scopeType === t} onClick={() => setScopeType(t)}>
            {SCOPE_LABEL[t]}
          </button>
        ))}
      </div>
      <div className="grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))", marginTop: 12 }}>
        {needsBa ? (
          <label>
            <span className="label">Business area</span>
            <select className="select" value={ba} onChange={(e) => setBa(e.target.value)}>
              <option value="">Choose a business area</option>
              {baOptions.map((b) => <option key={b} value={b}>{b}</option>)}
            </select>
          </label>
        ) : null}
        {needsSite ? (
          <label>
            <span className="label">Site</span>
            <input className="input" list="cost-sites" value={site} placeholder="e.g. Pune or Glasgow" onChange={(e) => setSite(e.target.value)} />
            <datalist id="cost-sites">{siteOptions.map((s) => <option key={s} value={s} />)}</datalist>
            {site.trim() && siteOptions.length && !siteOptions.some((s) => s.toLowerCase() === site.trim().toLowerCase()) ? (
              <div className="field-problem" role="note">No plan or headcount row uses this site: check the spelling, or its costs are not used.</div>
            ) : null}
          </label>
        ) : null}
        <label>
          <span className="label">Effective from</span>
          <input className="input" type="date" value={eff} onChange={(e) => setEff(e.target.value)} />
        </label>
      </div>
      {scopeReady && !loading && !canEdit && me ? (
        <p className="forecast-muted settings-readonly-note" role="note">
          {scopeType === "global" || scopeType === "site"
            ? "Read only: organisation-wide and site costs, the reporting currency and conversion rates are set by a system administrator."
            : `Read only: changing costs for ${ba || "this business area"} needs planner rights there.`}
        </p>
      ) : null}

      {scopeReady ? (
        <fieldset disabled={!canEdit || busy || loading} style={{ border: 0, padding: 0, margin: "12px 0 0" }}>
          <legend className="sr-only">Cost figures for {SCOPE_LABEL[scopeType]}</legend>
          <div className="grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))", gap: 12 }}>
            <label>
              <span className="label">Currency<span className="forecast-muted"> · of the figures below (e.g. UK GBP, India INR)</span></span>
              <select className="select" value={form.currency} onChange={(e) => setForm({ ...form, currency: e.target.value })}>
                <option value="">Inherit</option>
                {CURRENCIES.map((c) => <option key={c} value={c}>{c}</option>)}
              </select>
            </label>
            {field("annual_cost_per_fte", "Loaded annual cost per FTE", "salary + on-costs, full-time; part-timers pro rata")}
            {field("overtime_hourly_rate", "Overtime hourly rate", "optional; else base hourly rate × premium")}
            {field("overtime_premium", "Overtime premium (×)", "default 1.5", { step: 0.05, min: 1, max: 5 })}
            {field("max_overtime_pct", "Max overtime % of supply hours", "default 10; caps the overtime option", { max: 100 })}
            {field("cost_per_hire", "Cost per hire", "recruiting + training, one-off per new hire")}
            {field("agency_cost_per_hour", "Agency cost per FTE-hour", "outsourced / temp; leave blank if you use no agency staff")}
            {field("agency_cost_per_week", "…or agency cost per FTE-week", "used when no hourly rate")}
            {field("agency_lead_weeks", "Agency lead time (weeks)", "default 0", { step: 1, max: 52 })}
            <label>
              <span className="label">Uses agency staff<span className="forecast-muted"> · in a mixed operation, set agency rates on the sites that use it</span></span>
              <select className="input" value={form.agency_available}
                onChange={(e) => setForm({ ...form, agency_available: e.target.value as Form["agency_available"] })}>
                <option value="">{scopeType === "global" ? "Yes (when a rate is set)" : "Inherit from the wider scope"}</option>
                <option value="yes">Yes</option>
                <option value="no">No: a captive operation (agency is never offered here)</option>
              </select>
            </label>
          </div>
          {preview ? (
            <p className="forecast-muted" style={{ margin: "8px 0 0" }}>
              = {scopeMoney(preview.weekly, cur, 2)} a week, {scopeMoney(preview.daily, cur, 2)} a calendar day per FTE{cur ? "" : " in the inherited currency"} (annual ÷ 52, ÷ 364).
              Trainees and nesting agents are paid this rate too (Hiring cost).
            </p>
          ) : null}
          {scopeType === "global" ? (
            <div style={{ marginTop: 14 }}>
              <h4 style={{ margin: "0 0 6px" }}>Reporting currency and conversion rates</h4>
              <p className="forecast-muted" style={{ marginTop: 0 }}>
                Roll-ups and plan compare add plans up in the reporting currency. Enter what 1 unit of each currency is worth in it
                (e.g. 1 INR = 0.0095 GBP). Today&apos;s rates are used.
              </p>
              <label style={{ maxWidth: 240, display: "block" }}>
                <span className="label">Reporting currency</span>
                <select className="select" value={form.reporting_currency} onChange={(e) => setForm({ ...form, reporting_currency: e.target.value })}>
                  <option value="">GBP (default)</option>
                  {CURRENCIES.map((c) => <option key={c} value={c}>{c}</option>)}
                </select>
              </label>
              <div className="table-wrap" style={{ marginTop: 8 }}>
                <table className="table">
                  <thead><tr><th scope="col">Currency</th><th scope="col">Value of 1 unit in {form.reporting_currency || "GBP"}</th><th /></tr></thead>
                  <tbody>
                    {form.fx.map((r, i) => (
                      <tr key={i}>
                        <td><input className="input" aria-label={`Currency ${i + 1}`} maxLength={3} value={r.code}
                          onChange={(e) => setForm({ ...form, fx: form.fx.map((x, j) => (j === i ? { ...x, code: e.target.value.toUpperCase() } : x)) })} /></td>
                        <td><input className="input" aria-label={`Rate for ${r.code || `currency ${i + 1}`}`} type="number" step="any" min={0} value={r.rate}
                          onChange={(e) => setForm({ ...form, fx: form.fx.map((x, j) => (j === i ? { ...x, rate: e.target.value } : x)) })} /></td>
                        <td><button type="button" className="btn btn-light" aria-label={`Remove rate ${r.code || i + 1}`}
                          onClick={() => setForm({ ...form, fx: form.fx.filter((_, j) => j !== i) })}>Remove</button></td>
                      </tr>
                    ))}
                    {!form.fx.length ? <tr><td colSpan={3} className="forecast-muted">No conversion rates yet.</td></tr> : null}
                  </tbody>
                </table>
              </div>
              <button type="button" className="btn btn-light" style={{ marginTop: 8 }} onClick={() => setForm({ ...form, fx: [...form.fx, { code: "", rate: "" }] })}>
                Add rate
              </button>
            </div>
          ) : null}
          <div className="hub-actions" style={{ marginTop: 12 }}>
            <button type="button" className="btn btn-primary" onClick={() => void save()}>Save cost settings</button>
          </div>
        </fieldset>
      ) : (
        <p className="forecast-muted" style={{ marginTop: 12 }}>Choose the {needsBa && needsSite ? "business area and site" : needsBa ? "business area" : "site"} first.</p>
      )}

      {versions.length ? (
        <>
          <h4 style={{ margin: "16px 0 6px" }}>Versions for this scope</h4>
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th scope="col">Effective from</th><th scope="col">Figures</th><th /></tr></thead>
              <tbody>
                {[...versions].reverse().map((v) => (
                  <tr key={v.effective_date}>
                    <td>{v.effective_date}</td>
                    <td className="forecast-muted">{costSummary(v.settings, scopeType)}</td>
                    <td>
                      <button type="button" className="btn btn-light" onClick={() => { setEff(v.effective_date); setForm(toForm(v.settings)); }}>Edit</button>{" "}
                      {canEdit ? <button type="button" className="btn btn-light" disabled={busy} aria-label={`Remove version effective ${v.effective_date}`}
                        onClick={() => setAskRemove(v.effective_date)}>Remove</button> : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : null}

      <h4 style={{ margin: "16px 0 6px" }}>All cost scopes you can see</h4>
      <div className="table-wrap">
        <table className="table">
          <thead><tr><th scope="col">Scope</th><th scope="col">Latest version</th><th scope="col">Figures</th><th scope="col">You can edit</th></tr></thead>
          <tbody>
            {scopes.map((s) => (
              <tr key={s.scope_key}>
                <td>
                  <button type="button" className="link-button" onClick={() => { setScopeType(s.scope_type); setBa(s.ba); setSite(s.site); }}>
                    {SCOPE_LABEL[s.scope_type]}{s.ba ? ` · ${s.ba}` : ""}{s.site ? ` · ${s.site}` : ""}
                  </button>
                  {s.not_used ? <div className="field-problem">Duplicate, not used: a newer row for this scope is saved as another spelling.</div> : null}
                </td>
                <td>{s.latest?.effective_date ?? "—"}</td>
                <td className="forecast-muted">{s.latest ? costSummary(s.latest.settings, s.scope_type) : "—"}</td>
                <td>{s.can_edit ? "Yes" : "No"}</td>
              </tr>
            ))}
            {!scopes.length ? <tr><td colSpan={4} className="forecast-muted">{scopesFailed
              ? <>The cost scopes could not be loaded. <button type="button" className="link-button" onClick={loadScopes}>Try again</button></>
              : <>No cost settings yet{isTenantAdmin ? "" : "; ask a system administrator to set organisation-wide defaults"}.</>}</td></tr> : null}
          </tbody>
        </table>
      </div>
    </div>
  );
}
