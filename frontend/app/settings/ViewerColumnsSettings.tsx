"use client";

import { useCallback, useEffect, useState } from "react";
import { useToast } from "../_components/ToastProvider";
import LoadingOrRetry from "./LoadingOrRetry";
import { apiGet, apiPost } from "../../lib/api";

/**
 * Admin › People & access › Columns visible to viewers (tenant administrators edit; others read).
 * Viewers and recruiters see only an allow-list of roster / headcount columns: the fields the
 * calculation uses, plus the extra columns listed here. Every other column (employee numbers,
 * payroll or national ids, logins, ...) is hidden from them everywhere: on screen, in exports,
 * in change history and in baselines. Columns holding personal details cannot be added.
 */

type Resp = { columns: string[]; built_in: string[]; can_edit: boolean; words?: string[] };

export default function ViewerColumnsSettings() {
  const { notify } = useToast();
  const [data, setData] = useState<Resp | null>(null);
  const [cols, setCols] = useState<string[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setFailed(false);
    try {
      const r = await apiGet<Resp>("/api/settings/viewer-columns");
      setData(r);
      setCols(r.columns);
    } catch (e: any) {
      setFailed(true);
      notify("error", e?.message || "Could not load the visible columns.");
    }
  }, [notify]);
  useEffect(() => { void load(); }, [load]);

  if (!data) return <LoadingOrRetry failed={failed} onRetry={() => void load()} />;
  const canEdit = data.can_edit;
  const dirty = JSON.stringify(cols) !== JSON.stringify(data.columns);

  const add = () => {
    const names = draft.split(",").map((s) => s.trim()).filter(Boolean);
    if (!names.length) return;
    setCols((cs) => {
      const seen = new Set(cs.map((c) => c.toLowerCase().replace(/[^a-z0-9]/g, "")));
      const next = [...cs];
      for (const n of names) {
        const k = n.toLowerCase().replace(/[^a-z0-9]/g, "");
        if (k && !seen.has(k)) { seen.add(k); next.push(n); }
      }
      return next;
    });
    setDraft("");
    setError("");
  };

  const save = async () => {
    setBusy(true);
    setError("");
    try {
      const r = await apiPost<Resp>("/api/settings/viewer-columns", { columns: cols });
      setData(r);
      setCols(r.columns);
      notify("success", "Visible columns saved. Viewers and recruiters see them from their next page load.");
    } catch (e: any) {
      setError(e?.message || "Could not save the visible columns.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="viewer-columns-settings">
      <h3 style={{ margin: "22px 0 6px" }} id="viewer-columns-title">Columns visible to viewers and recruiters</h3>
      <p className="forecast-muted" style={{ marginTop: 0 }}>
        People with view-only access (viewers and recruiters) see only the roster and headcount columns the calculation uses.
        Every other column of an uploaded file is hidden from them on screen, in Excel, CSV and PDF exports and in change history.
        Built in: {data.built_in.join("; ")}.
      </p>
      {!canEdit ? (
        <p className="forecast-muted settings-readonly-note" role="note">Only a system administrator can add columns to this list.</p>
      ) : null}
      <div className="hub-actions" role="list" aria-labelledby="viewer-columns-title" style={{ flexWrap: "wrap", gap: 6 }}>
        {cols.map((c) => (
          <span key={c} role="listitem" className="hub-chip" style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            {c}
            {canEdit ? (
              <button type="button" className="link-button" aria-label={`Remove ${c}`} onClick={() => setCols((cs) => cs.filter((x) => x !== c))}>
                ×
              </button>
            ) : null}
          </span>
        ))}
        {!cols.length ? <span role="listitem" className="forecast-muted">No extra columns: viewers see the built-in columns only.</span> : null}
      </div>
      {canEdit ? (
        <>
          <p className="uploads-warn settings-readonly-note" role="note">
            A column added here is shown to every viewer and recruiter of the organisation. Add only columns that hold no
            personal details: identifiers, logins, contact details, names, pay and special-category data (health, union
            membership, criminal records and the like) are always refused.
          </p>
          <div className="hub-actions" style={{ marginTop: 10, alignItems: "flex-end" }}>
            <label style={{ display: "grid", gap: 4 }}>
              <span className="label">Add column (exact header, comma separated for several)</span>
              <input className="input" value={draft} placeholder="e.g. Team, Tenure band" onChange={(e) => setDraft(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); add(); } }} />
            </label>
            <button type="button" className="btn btn-light" onClick={add} disabled={!draft.trim()}>Add</button>
            <button type="button" className="btn btn-primary" onClick={() => void save()} disabled={busy || !dirty}>Save visible columns</button>
          </div>
          <p className="forecast-muted" style={{ fontSize: 12 }}>
            Columns with personal details (names, employee ids, managers or team leads, contact details, dates of birth) cannot be added.
            Every word of a column's header must also be a recognised work attribute (such as site, team, skill, shift, queue,
            tenure, grade, wave, code, name or start); other columns stay hidden from viewers, and planners still see them.
          </p>
          {data.words?.length ? (
            <details style={{ fontSize: 12 }}>
              <summary>Recognised work-attribute words</summary>
              <p className="forecast-muted" style={{ marginTop: 4 }}>{data.words.filter((w) => w.length > 1).join(", ")}</p>
            </details>
          ) : null}
          {error ? <p className="plan-message plan-message--error" role="alert">{error}</p> : null}
        </>
      ) : null}
    </div>
  );
}
