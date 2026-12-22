"use client";

import { useCallback, useEffect, useState } from "react";
import Modal from "../_components/Modal";
import { useToast } from "../_components/ToastProvider";
import { apiGet, apiPost } from "../../lib/api";
import { useMe } from "../../lib/me";

/**
 * Admin › People & access (tenant administrators).
 * Roles come from the identity provider at each sign-in. Deactivating a person removes their
 * access here at once (memberships, notification settings and queued messages) and refuses their
 * sign-in until they are reactivated. People who have not signed in for a while get no notifications.
 */

type Person = {
  id: string; name: string; email: string; active: boolean; last_seen_at: string | null;
  receives_notifications: boolean; roles: string[]; is_me: boolean;
};

function roleLabel(r: string) {
  const [role, ba] = r.split("@");
  const name = role.replace("capacity.", "");
  return `${name.charAt(0).toUpperCase()}${name.slice(1)} · ${ba ?? "all business areas"}`;
}

export default function PeopleSettings() {
  const { notify } = useToast();
  const { me, isTenantAdmin } = useMe();
  const [people, setPeople] = useState<Person[] | null>(null);
  const [idleDays, setIdleDays] = useState(30);
  const [filter, setFilter] = useState("");
  const [confirm, setConfirm] = useState<Person | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const r = await apiGet<{ users: Person[]; idle_days: number }>("/api/admin/users");
      setPeople(r.users);
      setIdleDays(r.idle_days);
    } catch (e: any) {
      notify("error", e?.message || "Could not load people.");
    }
  }, [notify]);
  useEffect(() => { if (isTenantAdmin) void load(); }, [isTenantAdmin, load]);

  if (me && !isTenantAdmin) {
    return <p className="forecast-muted settings-readonly-note" role="note">Only a system administrator can manage people&apos;s access.</p>;
  }
  if (!people) return <p className="forecast-muted">Loading…</p>;

  const setActive = async (p: Person, active: boolean) => {
    setBusy(true);
    try {
      const res = await apiPost<{ active_api_keys?: { id: string; name: string }[] }>(
        `/api/admin/users/${active ? "reactivate" : "deactivate"}`, { id: p.id });
      notify("success", active ? `${p.name} can sign in again; their roles return at their next sign-in.` : `${p.name} was deactivated.`);
      const keys = res?.active_api_keys ?? [];
      if (keys.length) {
        // API keys keep working (integrations must not stop silently): ask for a review (RA6-6).
        notify("warning", `${keys.length} API key${keys.length === 1 ? "" : "s"} created by ${p.name} still work: `
          + `${keys.map((k) => k.name).slice(0, 3).join(", ")}${keys.length > 3 ? "…" : ""}. Review them in Admin › Feeds & API keys.`);
      }
      setConfirm(null);
      await load();
    } catch (e: any) {
      notify("error", e?.message || "Could not change access.");
    } finally {
      setBusy(false);
    }
  };

  const q = filter.trim().toLowerCase();
  const shown = people.filter((p) => !q || p.name.toLowerCase().includes(q) || p.email.toLowerCase().includes(q));

  return (
    <div className="people-settings">
      <p className="forecast-muted">
        Access comes from each person's work account every time they sign in. People who have not signed in for {idleDays} days receive no
        e-mail or Teams notifications. To cut someone off at once (a leaver, or a move to another team), deactivate them: their access,
        notification settings and queued messages are removed and they cannot sign in until reactivated.
      </p>
      <label className="people-filter">
        <span className="label">Find a person</span>
        <input className="input" type="search" value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="Name or e-mail" />
      </label>
      <div className="table-wrap">
        <table className="table rollup-table">
          <caption className="visually-hidden">People who have signed in</caption>
          <thead>
            <tr><th>Name</th><th>Roles (at last sign-in)</th><th>Last signed in</th><th>Notifications</th><th>Status</th>
              <th><span className="visually-hidden">Actions</span></th></tr>
          </thead>
          <tbody>
            {shown.map((p) => (
              <tr key={p.id}>
                <td>{p.name}{p.is_me ? " (you)" : ""}<div className="forecast-muted" style={{ fontSize: 12 }}>{p.email}</div></td>
                <td>{p.roles.length ? p.roles.map(roleLabel).join("; ") : <span className="forecast-muted">None</span>}</td>
                <td>{p.last_seen_at ? new Date(p.last_seen_at).toLocaleDateString() : "Never"}</td>
                <td>{p.receives_notifications ? "On" : <span className="forecast-muted">Off (inactive or idle)</span>}</td>
                <td><span className={`rag rag--${p.active ? "green" : "red"}`}>{p.active ? "Active" : "Deactivated"}</span></td>
                <td className="hub-actions">
                  {p.is_me ? null : p.active ? (
                    <button type="button" className="link-button" disabled={busy} onClick={() => setConfirm(p)}
                      aria-label={`Deactivate ${p.name}`}>Deactivate</button>
                  ) : (
                    <button type="button" className="link-button" disabled={busy} onClick={() => void setActive(p, true)}
                      aria-label={`Reactivate ${p.name}`}>Reactivate</button>
                  )}
                </td>
              </tr>
            ))}
            {!shown.length ? <tr><td colSpan={6} className="forecast-muted">No one matches.</td></tr> : null}
          </tbody>
        </table>
      </div>

      {confirm ? (
        <Modal onClose={() => setConfirm(null)} className="ws-modal ws-modal-sm" role="alertdialog" labelledBy="deactivate-title">
          <div className="ws-modal-header"><h3 id="deactivate-title">Deactivate {confirm.name}?</h3></div>
          <div className="ws-modal-body">
            <p>
              They lose access at once: their roles, notification settings (including a personal Teams webhook) and any messages waiting
              to be sent are removed, and sign-in is refused until a system administrator reactivates them. Their past changes, plans
              and audit history are kept.
            </p>
          </div>
          <div className="ws-modal-footer">
            <button type="button" className="btn btn-light" onClick={() => setConfirm(null)} autoFocus data-autofocus>Cancel</button>
            <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void setActive(confirm, false)}>Deactivate</button>
          </div>
        </Modal>
      ) : null}
    </div>
  );
}
