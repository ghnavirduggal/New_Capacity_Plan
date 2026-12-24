"use client";

import { useCallback, useEffect, useState } from "react";
import ConfirmDialog from "../_components/ConfirmDialog";
import { useToast } from "../_components/ToastProvider";
import LoadingOrRetry from "./LoadingOrRetry";
import { apiGet, apiPost } from "../../lib/api";

/** Settings › My notifications: e-mail / Teams per event, immediate or daily digest, quiet hours. Everything starts off. */

type Prefs = {
  events: Record<string, { email: boolean; teams: boolean }>;
  mode: "immediate" | "digest"; digest_hour: number; timezone: string;
  quiet_hours: { enabled: boolean; start: string; end: string };
};
type PrefsResponse = { prefs: Prefs; teams_webhook_set: boolean; email: string; email_configured: boolean; secrets_configured: boolean; is_tenant_admin: boolean };
type Message = { id: number; event_type: string; channel: string; subject: string; status: string; last_error: string | null; created_at: string };

const EVENTS: Array<[string, string]> = [
  ["plan_submitted", "A plan is submitted for my approval"],
  ["plan_decision", "My plan is approved, rejected, or edited after approval"],
  ["alert", "Alerts on plans I can see (shortfall, budget variance, hiring, data quality)"],
  ["feed_failure", "A data feed fails (system administrators)"]
];
const TIMEZONES = ["Europe/London", "Asia/Kolkata", "UTC"];

export default function NotificationPrefs() {
  const { notify } = useToast();
  const [data, setData] = useState<PrefsResponse | null>(null);
  const [prefs, setPrefs] = useState<Prefs | null>(null);
  const [hook, setHook] = useState("");
  const [messages, setMessages] = useState<Message[]>([]);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [askRemove, setAskRemove] = useState(false);

  const loadMessages = useCallback(async () => {
    try {
      setMessages((await apiGet<{ messages: Message[] }>("/api/notifications/outbox?limit=10")).messages);
    } catch (e: any) {
      notify("error", e?.message || "Could not load your recent messages.");
    }
  }, [notify]);
  const load = useCallback(async () => {
    setFailed(false);
    try {
      const r = await apiGet<PrefsResponse>("/api/notifications/prefs");
      setData(r); setPrefs(r.prefs);
    } catch (e: any) {
      setFailed(true);
      notify("error", e?.message || "Could not load your notification settings.");
      return;
    }
    await loadMessages();
  }, [loadMessages, notify]);
  useEffect(() => { void load(); }, [load]);
  if (!data || !prefs) return <LoadingOrRetry failed={failed} onRetry={() => void load()} />;

  const toggle = (ev: string, ch: "email" | "teams") =>
    setPrefs({ ...prefs, events: { ...prefs.events, [ev]: { ...prefs.events[ev], [ch]: !prefs.events[ev][ch] } } });
  const save = async (extra: Record<string, unknown> = {}) => {
    setBusy(true);
    try {
      const r = await apiPost<PrefsResponse>("/api/notifications/prefs", { prefs, ...(hook ? { teams_webhook_url: hook } : {}), ...extra });
      setData(r); setPrefs(r.prefs); setHook("");
      notify("success", "Notification settings saved.");
    } catch (e: any) {
      notify("error", e?.message || "Could not save.");
    } finally {
      setBusy(false);
    }
  };
  // Only the address: choices not saved yet stay as they are on the page.
  const removeHook = async () => {
    setBusy(true);
    try {
      const r = await apiPost<PrefsResponse>("/api/notifications/prefs", { prefs: data.prefs, teams_webhook_url: "" });
      setData(r);
      notify("success", "Teams URL removed.");
    } catch (e: any) {
      notify("error", e?.message || "Could not remove the Teams URL.");
    } finally {
      setBusy(false);
    }
  };
  const test = async () => {
    try {
      const r = await apiPost<{ queued: number; skipped?: Array<{ channel: string; reason: string }> }>("/api/notifications/test", {});
      // Each channel that cannot deliver is named (RC11-12), not promised.
      const label = (c: string) => (c === "teams" ? "Teams" : c === "email" ? "E-mail" : c);
      const why = (r.skipped ?? []).map((x) => `${label(x.channel)}: ${x.reason}`).join("; ");
      notify(r.queued ? (why ? "warning" : "success") : "warning",
        r.queued ? `Test message queued; it arrives within a minute.${why ? ` Not sent: ${why}` : ""}`
          : why || "Save your settings first.");
      await loadMessages();      // not the settings: that dropped choices not saved yet (B13-22)
    } catch (e: any) {
      notify("error", e?.message || "Could not queue a test message.");
    }
  };

  return (
    <div className="notify-prefs">
      {askRemove ? (
        <ConfirmDialog title="Remove the Teams URL?" body="Messages are no longer sent to Teams until you paste a URL again. The saved one cannot be shown or brought back."
          confirmLabel="Remove" onCancel={() => setAskRemove(false)} onConfirm={() => { setAskRemove(false); void removeHook(); }} />
      ) : null}
      <p className="forecast-muted" style={{ marginTop: 0 }}>
        Choose what you hear about and where. Messages only mention plans and data you can see. E-mail goes to <strong>{data.email || "your sign-in address"}</strong>.
        {!data.email_configured ? " E-mail is not set up on this server yet, so e-mails are not sent." : ""}
      </p>
      <div className="table-wrap">
        <table className="table">
          <thead><tr><th>When</th><th>E-mail</th><th>Teams</th></tr></thead>
          <tbody>
            {EVENTS.filter(([k]) => k !== "feed_failure" || data.is_tenant_admin).map(([k, label]) => (
              <tr key={k}>
                <td>{label}</td>
                {(["email", "teams"] as const).map((ch) => (
                  <td key={ch}>
                    <input type="checkbox" checked={prefs.events[k]?.[ch] ?? false} onChange={() => toggle(k, ch)}
                      aria-label={`${ch === "email" ? "E-mail" : "Teams"}: ${label}`} />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="grid grid-2" style={{ marginTop: 12 }}>
        <div>
          <span className="label" id="notify-mode">Delivery</span>
          <div className="seg-toggle" role="radiogroup" aria-labelledby="notify-mode">
            {(["immediate", "digest"] as const).map((m) => (
              <button key={m} type="button" role="radio" aria-checked={prefs.mode === m} className={prefs.mode === m ? "on" : ""}
                onClick={() => setPrefs({ ...prefs, mode: m })}>{m === "immediate" ? "As it happens" : "Daily digest"}</button>
            ))}
          </div>
        </div>
        {prefs.mode === "digest" ? (
          <label><span className="label">Digest time (hour, your time zone)</span>
            <input className="input" type="number" min={0} max={23} value={prefs.digest_hour}
              onChange={(e) => setPrefs({ ...prefs, digest_hour: Math.min(23, Math.max(0, Number(e.target.value) || 0)) })} /></label>
        ) : <div />}
        <label><span className="label">Time zone</span>
          <select className="select" value={prefs.timezone} onChange={(e) => setPrefs({ ...prefs, timezone: e.target.value })}>
            {TIMEZONES.map((t) => <option key={t}>{t}</option>)}
          </select></label>
        <div>
          <label className="feeds-check"><input type="checkbox" checked={prefs.quiet_hours.enabled}
            onChange={(e) => setPrefs({ ...prefs, quiet_hours: { ...prefs.quiet_hours, enabled: e.target.checked } })} /> Quiet hours (hold messages)</label>
          <div style={{ display: "flex", gap: 8, marginTop: 4 }}>
            <input className="input" type="time" aria-label="Quiet hours start" value={prefs.quiet_hours.start} disabled={!prefs.quiet_hours.enabled}
              onChange={(e) => setPrefs({ ...prefs, quiet_hours: { ...prefs.quiet_hours, start: e.target.value } })} />
            <input className="input" type="time" aria-label="Quiet hours end" value={prefs.quiet_hours.end} disabled={!prefs.quiet_hours.enabled}
              onChange={(e) => setPrefs({ ...prefs, quiet_hours: { ...prefs.quiet_hours, end: e.target.value } })} />
          </div>
        </div>
      </div>
      <label style={{ display: "block", marginTop: 12 }}>
        <span className="label">Teams workflow / incoming webhook URL {data.teams_webhook_set ? "(saved — paste a new one to replace)" : ""}</span>
        <input className="input" type="password" autoComplete="off" placeholder="https://…webhook.office.com/… or a Teams Workflows URL" value={hook}
          onChange={(e) => setHook(e.target.value)} disabled={!data.secrets_configured} />
      </label>
      <p className="forecast-muted hub-hint">
        In Teams, create a Workflow &quot;Post to a chat when a webhook request is received&quot; (to yourself or a private channel) and paste its URL.
        It is stored encrypted and never shown again.{!data.secrets_configured ? " Not available until the administrator sets CAPACITY_SECRETS_KEY." : ""}
      </p>
      <div className="hub-actions" style={{ marginTop: 10 }}>
        <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void save()}>Save notification settings</button>
        <button type="button" className="btn btn-light" onClick={() => void test()}>Send me a test</button>
        {data.teams_webhook_set ? <button type="button" className="btn btn-light" onClick={() => setAskRemove(true)}>Remove Teams URL</button> : null}
      </div>
      {messages.length ? (
        <details style={{ marginTop: 12 }}>
          <summary>My recent messages</summary>
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>When</th><th>Channel</th><th>Subject</th><th>Status</th></tr></thead>
              <tbody>
                {messages.map((m) => (
                  <tr key={m.id}><td>{new Date(m.created_at).toLocaleString()}</td><td>{m.channel === "email" ? "E-mail" : "Teams"}</td><td>{m.subject}</td>
                    <td>{m.status}{m.last_error ? ` (${m.last_error})` : ""}</td></tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      ) : null}
    </div>
  );
}
