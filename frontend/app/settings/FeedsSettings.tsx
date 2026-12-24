"use client";

import { useCallback, useEffect, useState } from "react";
import ConfirmDialog from "../_components/ConfirmDialog";
import Modal from "../_components/Modal";
import { useToast } from "../_components/ToastProvider";
import LoadingOrRetry from "./LoadingOrRetry";
import { apiGet, apiPost } from "../../lib/api";
import { useMe } from "../../lib/me";
import { feedCredentials, parseMapping } from "../../lib/feed-form";
import { keyBusinessAreas } from "../../lib/key-scope";

/**
 * Admin › Feeds & API keys (tenant administrators).
 * API keys let another system push data; feeds pull a file from an HTTPS address on a schedule.
 * Both load through the same checks as a manual upload. Secrets are shown once (keys) or never
 * (feed credentials), and are stored hashed / encrypted.
 */

type Kind = { key: string; label: string; scope: "hier" | "ba_optional" | "org" | "plans"; help: string };
type Catalogue = { kinds: Kind[]; formats: string[]; auth_types: string[]; secrets_configured: boolean };
type ApiKey = { id: string; name: string; hint: string; kinds: string[]; business_areas: string[]; created_at: string;
  expires_at: string | null; last_used_at: string | null; revoked_at: string | null; status: string; created_by: string;
  creator_inactive?: boolean };
type Feed = { id: number; name: string; url: string; format: string; kind: string; scope: Record<string, string>;
  options: Record<string, any>; mapping: Record<string, string>; auth_type: string; credentials_set: boolean;
  schedule_cron: string | null; every_hours: number | null; enabled: boolean; next_run_at: string | null;
  last_run_at: string | null; last_status: string | null; last_error: string | null };
type Run = { id: number; source: string; trigger: string; status: string; rows_in: number; rows_loaded: number;
  errors: Array<{ message: string; details?: string[] }>; warnings: Array<{ message: string }>; started_at: string };

const RAG: Record<string, string> = { ok: "green", warning: "amber", blocked: "red", failed: "red", running: "amber" };
const STATUS_LABEL: Record<string, string> = { ok: "OK", warning: "Loaded with warnings", blocked: "Rejected (data quality)", failed: "Failed", running: "Running" };

function when(v: string | null) {
  return v ? new Date(v).toLocaleString() : "—";
}

function StatusPill({ s }: { s: string | null }) {
  if (!s) return <span className="forecast-muted">Never run</span>;
  return <span className={`rag rag--${RAG[s] ?? "amber"}`}>{STATUS_LABEL[s] ?? s}</span>;
}

type Draft = {
  id?: number; name: string; url: string; format: string; kind: string; ba: string; sba: string; channel: string; site: string;
  mode: string; mappingText: string; auth_type: string; token: string; username: string; password: string; header: string; value: string;
  schedType: "hours" | "cron"; every_hours: string; schedule_cron: string; enabled: boolean; credentials_set: boolean;
  savedUrl?: string;
};

/** scheme://host:port of an address (default ports made explicit), "" when it does not parse. */
function originOf(url: string | undefined): string {
  try {
    const u = new URL(url ?? "");
    return `${u.protocol}//${u.hostname.toLowerCase()}:${u.port || (u.protocol === "https:" ? "443" : u.protocol === "http:" ? "80" : "")}`;
  } catch {
    return "";
  }
}

const EMPTY: Draft = { name: "", url: "https://", format: "csv", kind: "fte_demand", ba: "", sba: "", channel: "Voice", site: "", mode: "replace",
  mappingText: "", auth_type: "none", token: "", username: "", password: "", header: "X-API-Key", value: "", schedType: "hours",
  every_hours: "24", schedule_cron: "0 6 * * 1-5", enabled: false, credentials_set: false };

function toDraft(f: Feed): Draft {
  return { ...EMPTY, id: f.id, name: f.name, url: f.url, format: f.format, kind: f.kind, ba: f.scope.business_area ?? "", sba: f.scope.sub_business_area ?? "",
    channel: f.scope.channel ?? "", site: f.scope.site ?? "", mode: f.options.mode ?? "replace",
    mappingText: Object.entries(f.mapping || {}).map(([k, v]) => `${k} = ${v}`).join("\n"), auth_type: f.auth_type,
    // The API does not return the saved header's name: blank, not a default that would replace it (B13-19).
    header: f.auth_type === "header" && f.credentials_set ? "" : EMPTY.header,
    schedType: f.schedule_cron ? "cron" : "hours", every_hours: String(f.every_hours ?? 24), schedule_cron: f.schedule_cron ?? "0 6 * * 1-5",
    enabled: f.enabled, credentials_set: f.credentials_set, savedUrl: f.url };
}

export default function FeedsSettings() {
  const { notify } = useToast();
  const { me, isTenantAdmin } = useMe();
  const [cat, setCat] = useState<Catalogue | null>(null);
  const [keys, setKeys] = useState<ApiKey[]>([]);
  const [feeds, setFeeds] = useState<Feed[]>([]);
  const [ask, setAsk] = useState<{ title: string; body: string; label: string; run: () => Promise<void> } | null>(null);
  const [newKey, setNewKey] = useState<{ name: string; kinds: string[]; bas: string; expires: string }>({ name: "", kinds: [], bas: "", expires: "365" });
  const [shownSecret, setShownSecret] = useState<string>("");
  const [draft, setDraft] = useState<Draft | null>(null);
  const [runs, setRuns] = useState<{ title: string; rows: Run[] } | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  // RA-2: a saved feed whose address moves to another server loses its stored secrets.
  const originChanged = Boolean(draft?.id) && originOf(draft?.url) !== originOf(draft?.savedUrl);

  const load = useCallback(async () => {
    setFailed(false);
    try {
      const [c, k, f] = await Promise.all([
        apiGet<Catalogue>("/api/integrations/catalogue"),
        apiGet<{ keys: ApiKey[] }>("/api/integrations/keys"),
        apiGet<{ feeds: Feed[] }>("/api/integrations/feeds")
      ]);
      setCat(c); setKeys(k.keys); setFeeds(f.feeds);
    } catch (e: any) {
      setFailed(true);
      notify("error", e?.message || "Could not load feeds.");
    }
  }, [notify]);
  useEffect(() => { if (isTenantAdmin) void load(); }, [isTenantAdmin, load]);

  if (me && !isTenantAdmin) {
    return <p className="forecast-muted settings-readonly-note" role="note">Only a system administrator can manage API keys and data feeds.</p>;
  }
  if (!cat) return <LoadingOrRetry failed={failed} onRetry={() => void load()} />;
  const kindLabel = (k: string) => cat.kinds.find((x) => x.key === k)?.label ?? k;

  const createKey = async () => {
    setBusy(true);
    try {
      const bas = keyBusinessAreas(newKey.bas);
      const r = await apiPost<{ secret: string }>("/api/integrations/keys", { name: newKey.name, kinds: newKey.kinds, business_areas: bas,
        // Left empty: the key never expires (the API's default is a year, RA6-6).
        expires_days: newKey.expires ? Number(newKey.expires) : "never" });
      setShownSecret(r.secret);
      setNewKey({ name: "", kinds: [], bas: "", expires: "365" });
      await load();
    } catch (e: any) {
      notify("error", e?.message || "Could not create the key.");
    } finally {
      setBusy(false);
    }
  };
  // A confirmation that opens on Cancel, never the browser's confirm (Enter = OK there), RC11-9.
  const revoke = async (k: ApiKey) => setAsk({
    title: "Revoke API key?", body: `Revoke the key "${k.name}"? Systems using it stop working at once.`, label: "Revoke",
    run: async () => {
      try { await apiPost("/api/integrations/keys/revoke", { id: k.id }); await load(); notify("success", "Key revoked."); }
      catch (e: any) { notify("error", e?.message || "Could not revoke the key."); }
    }
  });
  const copySecret = async () => {
    // The key is shown once: "Copied." only when it was (no clipboard on a plain-http address, B13-18).
    try { await navigator.clipboard.writeText(shownSecret); notify("success", "Copied."); }
    catch { notify("error", "Could not copy: select the key and copy it."); }
  };
  const showRuns = async (title: string, q: string) => {
    try { setRuns({ title, rows: (await apiGet<{ runs: Run[] }>(`/api/integrations/runs?${q}`)).runs }); }
    catch (e: any) { notify("error", e?.message || "Could not load the history."); }
  };
  const saveFeed = async () => {
    if (!draft) return;
    const { mapping, errors } = parseMapping(draft.mappingText);
    if (errors.length) {
      notify("error", `Not saved: Column mapping ${errors.slice(0, 3).join(", ")} cannot be read. Write "source column = field".`);
      return;
    }
    setBusy(true);
    try {
      await apiPost("/api/integrations/feeds", {
        id: draft.id, name: draft.name, url: draft.url, format: draft.format, kind: draft.kind,
        scope: { business_area: draft.ba, sub_business_area: draft.sba, channel: draft.channel, site: draft.site },
        options: { mode: draft.mode }, mapping, auth_type: draft.auth_type,
        credentials: feedCredentials(draft),
        every_hours: draft.schedType === "hours" ? Number(draft.every_hours) : null,
        schedule_cron: draft.schedType === "cron" ? draft.schedule_cron : null, enabled: draft.enabled
      });
      notify("success", `Feed "${draft.name}" saved.`);
      setDraft(null);
      await load();
    } catch (e: any) {
      notify("error", e?.message || "Could not save the feed.");
    } finally {
      setBusy(false);
    }
  };
  const runNow = async (f: Feed) => {
    setBusy(true);
    try {
      // The worker runs it (RA12-2): the result appears in the feed's status and run history.
      const r = await apiPost<{ status: string; message?: string }>("/api/integrations/feeds/run", { id: f.id });
      notify("success", r.message ?? `${f.name}: queued. It runs within a minute; the result appears in its run history.`);
      await load();
    } catch (e: any) {
      notify("error", e?.message || "Could not run the feed.");
    } finally {
      setBusy(false);
    }
  };
  const removeFeed = async (f: Feed) => setAsk({
    title: "Delete feed?", body: `Delete the feed "${f.name}" and its run history?`, label: "Delete",
    run: async () => {
      try { await apiPost("/api/integrations/feeds/delete", { id: f.id }); await load(); }
      catch (e: any) { notify("error", e?.message || "Could not delete the feed."); }
    }
  });
  const dk = draft ? cat.kinds.find((k) => k.key === draft.kind) : null;

  return (
    <div className="feeds">
      {ask ? (
        <ConfirmDialog title={ask.title} body={ask.body} confirmLabel={ask.label}
          onCancel={() => setAsk(null)} onConfirm={() => { const run = ask.run; setAsk(null); void run(); }} />
      ) : null}
      {!cat.secrets_configured ? (
        <p className="uploads-warn" role="note">
          Stored credentials and Teams webhooks need <code>CAPACITY_SECRETS_KEY</code> on the API and worker (see README). Feeds without
          credentials and API keys work without it.
        </p>
      ) : null}

      <h3 className="forecast-section-title" id="settings-keys">API keys (push)</h3>
      <p className="forecast-muted">
        Another system (ACD, WFM, HR) sends rows to <code>POST /api/feeds/push/&lt;kind&gt;</code> with the header <code>X-API-Key</code>.
        A key only loads the kinds and business areas you tick; its loads are checked and audited like an upload.
      </p>
      <div className="table-wrap">
        <table className="table rollup-table">
          <thead><tr><th>Name</th><th>Kinds</th><th>Business areas</th><th>Last used</th><th>Expires</th><th>Status</th><th><span className="visually-hidden">Actions</span></th></tr></thead>
          <tbody>
            {keys.map((k) => (
              <tr key={k.id}>
                <td>{k.name} <span className="forecast-muted">{k.hint}</span></td>
                <td>{k.kinds.map(kindLabel).join(", ")}</td>
                <td>{k.business_areas.includes("*") ? "All" : k.business_areas.join(", ")}</td>
                <td>{when(k.last_used_at)}</td>
                <td>{k.expires_at ? new Date(k.expires_at).toLocaleDateString() : "Never"}</td>
                <td>
                  <span className={`rag rag--${k.status === "active" ? "green" : "red"}`}>{k.status}</span>
                  {k.status === "active" && k.creator_inactive ? (
                    <span className="forecast-muted" title={`${k.created_by || "Its creator"} no longer has access: review or revoke this key`}>
                      {" "}· creator inactive
                    </span>
                  ) : null}
                </td>
                <td className="hub-actions">
                  <button type="button" className="link-button" onClick={() => void showRuns(`Loads with key "${k.name}"`, `key_id=${k.id}`)}>History</button>
                  {k.status === "active" ? <button type="button" className="link-button" onClick={() => void revoke(k)}>Revoke</button> : null}
                </td>
              </tr>
            ))}
            {!keys.length ? <tr><td colSpan={7} className="forecast-muted">No API keys yet.</td></tr> : null}
          </tbody>
        </table>
      </div>
      <fieldset className="feeds-form">
        <legend>New API key</legend>
        <div className="grid grid-2">
          <label><span className="label">Name</span>
            <input className="input" value={newKey.name} onChange={(e) => setNewKey({ ...newKey, name: e.target.value })} placeholder="e.g. Genesys nightly actuals" /></label>
          <label><span className="label">Business areas (comma separated; * = every business area, needed for organisation-wide data)</span>
            <input className="input" value={newKey.bas} onChange={(e) => setNewKey({ ...newKey, bas: e.target.value })} placeholder="Retail, Cards" /></label>
          <label><span className="label">Expires after (days, blank = never)</span>
            <input className="input" type="number" min={1} max={730} value={newKey.expires} onChange={(e) => setNewKey({ ...newKey, expires: e.target.value })} /></label>
        </div>
        <div className="label" style={{ marginTop: 8 }} id="key-kinds">Data it may load</div>
        <div className="hub-alert-kinds" role="group" aria-labelledby="key-kinds">
          {cat.kinds.map((k) => (
            <button key={k.key} type="button" className="hub-chip" aria-pressed={newKey.kinds.includes(k.key)} title={k.help}
              onClick={() => setNewKey({ ...newKey, kinds: newKey.kinds.includes(k.key) ? newKey.kinds.filter((x) => x !== k.key) : [...newKey.kinds, k.key] })}>
              {k.label}{k.scope === "org" ? " (all BAs)" : ""}
            </button>
          ))}
        </div>
        <button type="button" className="btn btn-primary" disabled={busy || !newKey.name || !newKey.kinds.length || !keyBusinessAreas(newKey.bas).length} onClick={() => void createKey()}>Create key</button>
      </fieldset>

      <h3 className="forecast-section-title" id="settings-feeds" style={{ marginTop: 24 }}>Scheduled feeds (pull)</h3>
      <p className="forecast-muted">
        Fetch a CSV, JSON or Excel file from an HTTPS address on a schedule (SFTP is not supported). Times are UTC. Failed runs are e-mailed
        to system administrators who turned that on in My notifications.
      </p>
      <div className="table-wrap">
        <table className="table rollup-table">
          <thead><tr><th>Name</th><th>Loads</th><th>Schedule</th><th>Next run</th><th>Last run</th><th>Result</th><th><span className="visually-hidden">Actions</span></th></tr></thead>
          <tbody>
            {feeds.map((f) => (
              <tr key={f.id}>
                <td>{f.name}<div className="forecast-muted" style={{ fontSize: 12 }}>{f.url}</div></td>
                <td>{kindLabel(f.kind)}{f.scope.business_area ? ` · ${[f.scope.business_area, f.scope.sub_business_area, f.scope.channel].filter(Boolean).join(" › ")}` : ""}</td>
                <td>{f.enabled ? (f.schedule_cron ? <code>{f.schedule_cron}</code> : `Every ${f.every_hours} h`) : "Off"}</td>
                <td>{f.enabled ? when(f.next_run_at) : "—"}</td>
                <td>{when(f.last_run_at)}</td>
                <td><StatusPill s={f.last_status} />{f.last_error ? <div className="forecast-muted" style={{ fontSize: 12 }}>{f.last_error}</div> : null}</td>
                <td className="hub-actions">
                  <button type="button" className="link-button" disabled={busy} onClick={() => void runNow(f)}>Run now</button>
                  <button type="button" className="link-button" onClick={() => void showRuns(`Runs of "${f.name}"`, `feed_id=${f.id}`)}>History</button>
                  <button type="button" className="link-button" onClick={() => setDraft(toDraft(f))}>Edit</button>
                  <button type="button" className="link-button" onClick={() => void removeFeed(f)}>Delete</button>
                </td>
              </tr>
            ))}
            {!feeds.length ? <tr><td colSpan={7} className="forecast-muted">No feeds yet.</td></tr> : null}
          </tbody>
        </table>
      </div>
      <button type="button" className="btn btn-light" style={{ marginTop: 10 }} onClick={() => setDraft({ ...EMPTY })}>Add feed</button>

      {shownSecret ? (
        // The key cannot be shown again: Escape does not close this one; "I have stored it" does.
        <Modal onClose={() => {}} className="ws-modal ws-modal-sm" role="alertdialog" labelledBy="secret-title">
          <div className="ws-modal-header"><h3 id="secret-title">Copy your new API key</h3></div>
          <div className="ws-modal-body">
            <p>This is the only time the key is shown. Store it in the sending system&apos;s secret store.</p>
            <input className="input" readOnly value={shownSecret} aria-label="New API key" onFocus={(e) => e.currentTarget.select()} />
          </div>
          <div className="ws-modal-footer">
            <button type="button" className="btn btn-light" onClick={() => void copySecret()}>Copy</button>
            <button type="button" className="btn btn-primary" onClick={() => setShownSecret("")}>I have stored it</button>
          </div>
        </Modal>
      ) : null}

      {runs ? (
        <Modal onClose={() => setRuns(null)} className="ws-modal" labelledBy="runs-title">
          <div className="ws-modal-header"><h3 id="runs-title">{runs.title}</h3></div>
          <div className="ws-modal-body">
            <div className="table-wrap">
              <table className="table rollup-table">
                <thead><tr><th>Started</th><th>How</th><th>Result</th><th>Rows in</th><th>Loaded</th><th>Problems</th></tr></thead>
                <tbody>
                  {runs.rows.map((r) => (
                    <tr key={r.id}>
                      <td>{when(r.started_at)}</td><td>{r.trigger}</td><td><StatusPill s={r.status} /></td><td>{r.rows_in}</td><td>{r.rows_loaded}</td>
                      <td>{[...r.errors.map((e) => e.message), ...r.warnings.map((w) => `Warning: ${w.message}`)].join(" · ") || "—"}
                        {r.errors.some((e) => e.details?.length) ? (
                          <details><summary>Rows</summary><ul>{r.errors.flatMap((e) => e.details ?? []).slice(0, 30).map((d, i) => <li key={i}>{d}</li>)}</ul></details>
                        ) : null}
                      </td>
                    </tr>
                  ))}
                  {!runs.rows.length ? <tr><td colSpan={6} className="forecast-muted">No runs yet.</td></tr> : null}
                </tbody>
              </table>
            </div>
          </div>
          <div className="ws-modal-footer"><button type="button" className="btn btn-primary" onClick={() => setRuns(null)}>Close</button></div>
        </Modal>
      ) : null}

      {draft ? (
        <Modal onClose={() => setDraft(null)} className="ws-modal" labelledBy="feed-title">
          <div className="ws-modal-header"><h3 id="feed-title">{draft.id ? `Edit feed "${draft.name}"` : "New feed"}</h3></div>
          <div className="ws-modal-body">
            <div className="grid grid-2">
              <label><span className="label">Name</span>
                <input className="input" value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} /></label>
              <label><span className="label">File address (https://)</span>
                <input className="input" value={draft.url} aria-describedby="feed-url-help"
                  onChange={(e) => setDraft({ ...draft, url: e.target.value })} />
                <span id="feed-url-help" className="forecast-muted" style={{ fontSize: 12 }}>
                  Values after <code>?</code> (e.g. a SAS signature) are stored encrypted and shown as “…”. Leave a “…” as it is to keep the saved value.
                </span>
                {originChanged ? (
                  <span className="plan-message plan-message--error" role="note" style={{ fontSize: 12 }}>
                    This address points to a different server than the saved one, so saved secrets are not sent there: re-enter every
                    value after <code>?</code>{draft.auth_type !== "none" ? " and the credentials below" : ""}.
                  </span>
                ) : null}</label>
              <label><span className="label">File format</span>
                <select className="select" value={draft.format} onChange={(e) => setDraft({ ...draft, format: e.target.value })}>
                  {cat.formats.map((f) => <option key={f} value={f}>{f.toUpperCase()}</option>)}
                </select></label>
              <label><span className="label">Loads into</span>
                <select className="select" value={draft.kind} onChange={(e) => {
                  const kind = e.target.value;
                  const hier = cat.kinds.find((k) => k.key === kind)?.scope === "hier";
                  setDraft({ ...draft, kind, channel: hier ? draft.channel || "Voice" : "" });
                }}>
                  {cat.kinds.map((k) => <option key={k.key} value={k.key}>{k.label}</option>)}
                </select></label>
              {dk && (dk.scope === "hier" || dk.scope === "ba_optional" || dk.scope === "plans") ? (
                <label><span className="label">Business area{dk.scope === "ba_optional" ? " (blank = organisation)" : ""}</span>
                  <input className="input" value={draft.ba} onChange={(e) => setDraft({ ...draft, ba: e.target.value })} /></label>
              ) : null}
              {dk && (dk.scope === "hier" || dk.scope === "ba_optional") ? (
                <>
                  <label><span className="label">Sub business area</span>
                    <input className="input" value={draft.sba} onChange={(e) => setDraft({ ...draft, sba: e.target.value })} /></label>
                  <label><span className="label">Channel</span>
                    <select className="select" value={draft.channel} onChange={(e) => setDraft({ ...draft, channel: e.target.value })}>
                      {dk.scope === "ba_optional" ? <option value="">All channels</option> : null}
                      {["Voice", "Back Office", "Chat", "Outbound"].map((c) => <option key={c}>{c}</option>)}
                    </select></label>
                  <label><span className="label">Site (optional)</span>
                    <input className="input" value={draft.site} onChange={(e) => setDraft({ ...draft, site: e.target.value })} /></label>
                </>
              ) : null}
              <label><span className="label">When it loads</span>
                <select className="select" value={draft.mode} onChange={(e) => setDraft({ ...draft, mode: e.target.value })}>
                  <option value="replace">Replace (deletes existing data)</option><option value="append">Append (add or update rows)</option>
                </select></label>
            </div>
            <label style={{ display: "block", marginTop: 10 }}><span className="label">Column mapping (one per line: source column = field, e.g. Week Start = week)</span>
              <textarea className="input" rows={3} value={draft.mappingText} onChange={(e) => setDraft({ ...draft, mappingText: e.target.value })} /></label>
            <div className="grid grid-2" style={{ marginTop: 10 }}>
              <label><span className="label">Sign-in to the source</span>
                <select className="select" value={draft.auth_type} onChange={(e) => setDraft({ ...draft, auth_type: e.target.value })}>
                  <option value="none">None</option><option value="bearer">Bearer token</option><option value="basic">User name and password</option><option value="header">API key header</option>
                </select></label>
              {draft.auth_type === "bearer" ? (
                <label><span className="label">Token {draft.credentials_set && !originChanged ? "(saved; type to replace)" : ""}</span>
                  <input className="input" type="password" autoComplete="off" value={draft.token} onChange={(e) => setDraft({ ...draft, token: e.target.value })} /></label>
              ) : null}
              {draft.auth_type === "basic" ? (
                <>
                  <label><span className="label">User name {draft.credentials_set && !originChanged ? "(saved; type both to replace)" : ""}</span>
                    <input className="input" autoComplete="off" value={draft.username} onChange={(e) => setDraft({ ...draft, username: e.target.value })} /></label>
                  <label><span className="label">Password {draft.credentials_set && !originChanged ? "(saved; type both to replace)" : ""}</span>
                    <input className="input" type="password" autoComplete="off" value={draft.password} onChange={(e) => setDraft({ ...draft, password: e.target.value })} /></label>
                </>
              ) : null}
              {draft.auth_type === "header" ? (
                <>
                  <label><span className="label">Header name {draft.credentials_set && !originChanged ? "(saved; type both to replace)" : ""}</span>
                    <input className="input" value={draft.header} onChange={(e) => setDraft({ ...draft, header: e.target.value })} /></label>
                  <label><span className="label">Header value {draft.credentials_set && !originChanged ? "(saved; type both to replace)" : ""}</span>
                    <input className="input" type="password" autoComplete="off" value={draft.value} onChange={(e) => setDraft({ ...draft, value: e.target.value })} /></label>
                </>
              ) : null}
              <div>
                <span className="label" id="sched-label">Schedule (UTC)</span>
                <div className="seg-toggle" role="radiogroup" aria-labelledby="sched-label">
                  <button type="button" role="radio" aria-checked={draft.schedType === "hours"} className={draft.schedType === "hours" ? "on" : ""}
                    onClick={() => setDraft({ ...draft, schedType: "hours" })}>Every N hours</button>
                  <button type="button" role="radio" aria-checked={draft.schedType === "cron"} className={draft.schedType === "cron" ? "on" : ""}
                    onClick={() => setDraft({ ...draft, schedType: "cron" })}>Cron</button>
                </div>
              </div>
              {draft.schedType === "hours" ? (
                <label><span className="label">Hours between runs</span>
                  <input className="input" type="number" min={1} max={744} value={draft.every_hours} onChange={(e) => setDraft({ ...draft, every_hours: e.target.value })} /></label>
              ) : (
                <label><span className="label">Cron (minute hour day month weekday)</span>
                  <input className="input" value={draft.schedule_cron} onChange={(e) => setDraft({ ...draft, schedule_cron: e.target.value })} /></label>
              )}
              <label className="feeds-check"><input type="checkbox" checked={draft.enabled} onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })} /> Run on this schedule</label>
            </div>
          </div>
          <div className="ws-modal-footer">
            <button type="button" className="btn btn-primary" disabled={busy || !draft.name} onClick={() => void saveFeed()}>Save feed</button>
            <button type="button" className="btn btn-light" onClick={() => setDraft(null)}>Cancel</button>
          </div>
        </Modal>
      ) : null}
    </div>
  );
}
