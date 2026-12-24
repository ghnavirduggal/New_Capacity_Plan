"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import Icon from "./Icon";
import { useToast } from "./ToastProvider";
import { apiPost } from "../../lib/api";
import { singleFlight } from "../../lib/single-flight";

type Alert = { id: string; sig: string; kind: string; level: string; plan_id: number | null; plan_name: string; text: string };
type Summary = { count: number; red: number; amber: number; snoozed: number; top: Alert[] };

const CACHE_KEY = "cap.alerts.summary";
const TTL_MS = 5 * 60 * 1000;

export function alertHref(a: { kind: string; plan_id: number | null }) {
  if (a.kind === "data_quality") return "/settings#settings-uploads";
  return a.kind === "achievement" ? "/new-hire" : `/plan/${a.plan_id}`;
}

/** Top-bar bell: alert count across every plan you can read, with the top items. */
export default function AlertBell() {
  const [summary, setSummary] = useState<Summary | null>(null);
  const [open, setOpen] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const { notify } = useToast();
  const retries = useRef(0);

  const load = useCallback(async (force = false) => {
    try {
      const cached = JSON.parse(sessionStorage.getItem(CACHE_KEY) || "null");
      if (!force && cached && Date.now() - cached.at < TTL_MS) {
        setSummary(cached.data);
        return;
      }
    } catch {
      /* ignore bad cache */
    }
    try {
      // One request however many pages mount the bell at once (RC7-4).
      const data = await singleFlight("alerts-summary", () => apiPost<Summary>("/api/alerts/summary", {}));
      setSummary(data);
      retries.current = 0;      // a later failure gets its own tries
      try { sessionStorage.setItem(CACHE_KEY, JSON.stringify({ at: Date.now(), data })); } catch { /* storage disabled */ }
    } catch {
      // The bell is optional: never block the page. A busy server (429/503) is not "no alerts":
      // keep the last answer, even if old, and try again shortly. Nothing is cached.
      try {
        const cached = JSON.parse(sessionStorage.getItem(CACHE_KEY) || "null");
        if (cached?.data) setSummary(cached.data);
      } catch { /* ignore bad cache */ }
      if (retries.current < 2) {
        retries.current += 1;
        window.setTimeout(() => void load(true), 30_000);
      }
    }
  }, []);

  useEffect(() => {
    // Load after the page itself has settled; alerts compute across all plans.
    const t = window.setTimeout(() => void load(), 1200);
    const onChange = () => void load(true);
    window.addEventListener("cap:alerts-changed", onChange);
    return () => { window.clearTimeout(t); window.removeEventListener("cap:alerts-changed", onChange); };
  }, [load]);

  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => { if (wrap.current && !wrap.current.contains(e.target as Node)) setOpen(false); };
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      if (wrap.current?.contains(document.activeElement)) button.current?.focus();   // the panel goes; focus must not
      setOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("mousedown", onDoc); document.removeEventListener("keydown", onKey); };
  }, [open]);

  const snooze = async (a: Alert) => {
    try {
      await apiPost("/api/alerts/snooze", { id: a.id, sig: a.sig, days: 7 });
      window.dispatchEvent(new Event("cap:alerts-changed"));
    } catch (e: any) {
      notify("error", e?.message || "Could not snooze the alert.");
    }
  };

  const n = summary?.count ?? 0;
  return (
    <div className="alert-bell" ref={wrap}>
      <button ref={button} type="button" className={`alert-bell-btn${summary?.red ? " has-red" : ""}`} aria-haspopup="dialog" aria-expanded={open}
        aria-label={summary ? `Alerts: ${n} active${summary.red ? `, ${summary.red} need action` : ""}` : "Alerts"}
        onClick={() => { setOpen((o) => !o); if (!summary) void load(true); }}>
        <Icon name="alert" size={18} />
        {n ? <span className="alert-bell-count" aria-hidden="true">{n > 99 ? "99+" : n}</span> : null}
      </button>
      {open ? (
        <div className="alert-bell-panel" role="dialog" aria-label="Alerts">
          <div className="alert-bell-head">
            <strong>Alerts</strong>
            <span className="forecast-muted">{summary ? `${summary.red} action · ${summary.amber} check${summary.snoozed ? ` · ${summary.snoozed} snoozed` : ""}` : "Loading…"}</span>
          </div>
          {summary && !summary.top.length ? <p className="forecast-muted" style={{ margin: "8px 0" }}>No active alerts.</p> : null}
          <ul className="hub-alerts">
            {(summary?.top ?? []).map((a) => (
              <li key={a.id}>
                <span className={a.level === "red" ? "alert-red" : "alert-amber"}>{a.level === "red" ? "Action" : "Check"}</span>
                <span className="alert-text">{a.text}</span>
                <span className="alert-acts">
                  <Link className="link-button" href={alertHref(a)} onClick={() => setOpen(false)}>Open</Link>
                  <button type="button" className="link-button" onClick={() => void snooze(a)} aria-label={`Snooze for 7 days: ${a.text}`}>Snooze 7d</button>
                </span>
              </li>
            ))}
          </ul>
          <Link className="btn btn-light alert-bell-all" href="/ops?tab=freshness" onClick={() => setOpen(false)}>See all alerts</Link>
        </div>
      ) : null}
    </div>
  );
}
