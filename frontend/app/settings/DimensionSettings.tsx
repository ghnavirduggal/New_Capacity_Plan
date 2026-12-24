"use client";

import { useCallback, useEffect, useState } from "react";
import { useToast } from "../_components/ToastProvider";
import { apiGet, apiPost } from "../../lib/api";
import { useMe } from "../../lib/me";

/**
 * Plan dimensions (set-up, moved here from the Planning Workspace): custom ways
 * to group plans, e.g. tenure band or language, with optional allowed values.
 * Plans are tagged with values inside each plan (Options › Dimensions), and the
 * workspace filters by them.
 */
type Dim = { key: string; label: string; values: string[] };

export default function DimensionSettings() {
  const { notify } = useToast();
  const [rows, setRows] = useState<Array<Dim & { valuesText: string }>>([]);
  // Saving replaces the whole list, so it waits for a successful load (null: loading, false: failed; B13-17).
  const [loaded, setLoaded] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [tags, setTags] = useState<Array<{ scope_key: string; dims: Record<string, string> }>>([]);
  const [tagsOrig, setTagsOrig] = useState<string[]>([]);
  const [tagsSaved, setTagsSaved] = useState<Record<string, string>>({});
  const { me, isTenantAdmin, canAdminIn } = useMe();
  // Scope tags: tenant admins tag any scope, a business-area admin only scopes in their own
  // business area (the first part of the key). The dimension list itself is tenant-admin only.
  const canTag = (key: string) => isTenantAdmin || canAdminIn(key.split("|")[0] || "");
  const canTagAny = isTenantAdmin || Boolean(me?.roles.some((m) => m.role === "capacity.admin"));
  const [tagsFailed, setTagsFailed] = useState(false);
  const loadTags = useCallback(() => {
    apiGet<{ scopes?: Record<string, Record<string, string>> }>("/api/planning/scope/dimensions")
      .then((r) => {
        setTagsFailed(false);
        const list = Object.entries(r.scopes ?? {}).map(([scope_key, dims]) => ({ scope_key, dims: { ...dims } }));
        setTags(list);
        setTagsOrig(list.map((t) => t.scope_key.trim().toLowerCase()));
        setTagsSaved(Object.fromEntries(list.map((t) => [t.scope_key.trim().toLowerCase(), JSON.stringify(t.dims)])));
      })
      .catch(() => { setTags([]); setTagsFailed(true); });
  }, []);
  useEffect(() => loadTags(), [loadTags]);
  const saveTags = async () => {
    setBusy(true);
    // Saved one scope at a time: what was saved before a failure is remembered and said.
    const done: string[] = [];
    let at = "";
    const post = async (scope_key: string, dimensions: Record<string, string>) => {
      at = scope_key;
      await apiPost("/api/planning/scope/dimensions", { scope_key, dimensions });
      const k = scope_key.toLowerCase();
      done.push(scope_key);
      const removed = !Object.keys(dimensions).length && !tags.some((t) => t.scope_key.trim().toLowerCase() === k);
      setTagsOrig((o) => (removed ? o.filter((x) => x !== k) : [...new Set([...o, k])]));
      setTagsSaved((m) => {
        const next = { ...m, [k]: JSON.stringify(dimensions) };
        if (removed) delete next[k];
        return next;
      });
    };
    try {
      const keep = tags.filter((t) => t.scope_key.trim());
      const present = new Set(keep.map((t) => t.scope_key.trim().toLowerCase()));
      // Only send what changed, so tags of other business areas (read only) are never re-sent.
      const changed = keep.filter((t) => tagsSaved[t.scope_key.trim().toLowerCase()] !== JSON.stringify(t.dims));
      for (const t of changed) await post(t.scope_key.trim(), t.dims);
      for (const k of tagsOrig.filter((k) => !present.has(k))) await post(k, {});
      notify("success", "Scope tags saved.");
    } catch (e: any) {
      const why = e?.message || "Could not save scope tags.";
      notify("error", at ? `Not saved: ${at}. ${why}${done.length ? ` Saved before it: ${done.join(", ")}.` : ""}` : why);
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => {
    apiGet<{ dimensions?: Dim[] }>("/api/planning/dimensions")
      .then((r) => {
        setRows((r.dimensions ?? []).filter((d) => d.key !== "segment").map((d) => ({ ...d, valuesText: (d.values ?? []).join(", ") })));
        setLoaded(true);
      })
      .catch(() => setLoaded(false));
  }, []);
  const update = (i: number, patch: Partial<Dim & { valuesText: string }>) => setRows((rs) => rs.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  const save = async () => {
    setBusy(true);
    try {
      const dimensions = rows.filter((r) => r.label.trim()).map((r) => ({
        key: (r.key || r.label).trim(), label: r.label.trim(),
        values: r.valuesText.split(",").map((v) => v.trim()).filter(Boolean)
      }));
      const res = await apiPost<{ dimensions?: Dim[] }>("/api/planning/dimensions", { dimensions });
      setRows((res.dimensions ?? []).filter((d) => d.key !== "segment").map((d) => ({ ...d, valuesText: (d.values ?? []).join(", ") })));
      notify("success", "Plan dimensions saved.");
    } catch (e: any) {
      notify("error", e?.message || "Could not save dimensions.");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div>
      <p className="forecast-muted" style={{ marginTop: 0 }}>
        Extra ways to group plans, for example tenure band or language. Tag each plan inside the plan (Options › Dimensions); the
        Planning Workspace can then filter by them. Leave the values empty to allow free text.
      </p>
      {me && !isTenantAdmin ? (
        <p className="forecast-muted settings-readonly-note" role="note">
          The dimension list applies to every business area, so only a system administrator can change it.
          {canTagAny ? " You can tag scopes in the business areas you administer below." : ""}
        </p>
      ) : null}
      <fieldset disabled={Boolean(me) && !isTenantAdmin} style={{ border: 0, padding: 0, margin: 0 }}>
      <div className="table-wrap">
        <table className="table">
          <thead><tr><th>Name</th><th>Allowed values (comma separated)</th><th /></tr></thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i}>
                <td><input className="input" aria-label={`Dimension ${i + 1} name`} value={r.label} onChange={(e) => update(i, { label: e.target.value })} /></td>
                <td><input className="input" aria-label={`Dimension ${i + 1} values`} value={r.valuesText} placeholder="e.g. 0-3 months, 3-12 months, 12+ months"
                  onChange={(e) => update(i, { valuesText: e.target.value })} /></td>
                <td><button type="button" className="btn btn-light" aria-label={`Remove dimension ${r.label || i + 1}`} onClick={() => setRows((rs) => rs.filter((_, j) => j !== i))}>Remove</button></td>
              </tr>
            ))}
            {!rows.length ? <tr><td colSpan={3} className="forecast-muted">
              {loaded ? "No dimensions yet." : loaded === null ? "Loading…" : "Could not load the dimensions. Reload the page before changing them."}
            </td></tr> : null}
          </tbody>
        </table>
      </div>
      <div className="hub-actions" style={{ marginTop: 10 }}>
        <button type="button" className="btn btn-light" disabled={!loaded} onClick={() => setRows((rs) => [...rs, { key: "", label: "", values: [], valuesText: "" }])}>Add dimension</button>
        <button type="button" className="btn btn-primary" disabled={busy || !loaded} onClick={() => void save()}>Save dimensions</button>
      </div>
      </fieldset>
      {rows.some((r) => r.key) ? (
        <>
          <h4 style={{ margin: "18px 0 6px" }}>Scope tags</h4>
          <p className="forecast-muted" style={{ marginTop: 0 }}>
            Tag a data scope (Business Area|Sub Business Area|LOB[|Site]) with dimension values so its demand can be grouped by them.
          </p>
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>Scope</th>{rows.filter((r) => r.key).map((r) => <th key={r.key}>{r.label}</th>)}<th /></tr></thead>
              <tbody>
                {tags.map((t, i) => {
                  const locked = Boolean(me) && Boolean(tagsSaved[t.scope_key.trim().toLowerCase()]) && !canTag(t.scope_key);
                  return (
                  <tr key={i} aria-disabled={locked || undefined} title={locked ? "Only an admin of this business area can change its tags." : undefined}>
                    <td><input className="input" aria-label={`Scope ${i + 1}`} placeholder="Retail|Cards|Voice" value={t.scope_key} disabled={locked}
                      onChange={(e) => setTags((ts) => ts.map((x, j) => (j === i ? { ...x, scope_key: e.target.value } : x)))} /></td>
                    {rows.filter((r) => r.key).map((r) => (
                      <td key={r.key}>
                        <input className="input" aria-label={`${r.label} for scope ${i + 1}`} list={`dimvals-${r.key}`} value={t.dims[r.key] ?? ""} disabled={locked}
                          onChange={(e) => setTags((ts) => ts.map((x, j) => (j === i ? { ...x, dims: { ...x.dims, [r.key]: e.target.value } } : x)))} />
                        <datalist id={`dimvals-${r.key}`}>{(r.values ?? []).map((v) => <option key={v} value={v} />)}</datalist>
                      </td>
                    ))}
                    <td><button type="button" className="btn btn-light" aria-label={`Remove scope tag ${i + 1}`} disabled={locked} onClick={() => setTags((ts) => ts.filter((_, j) => j !== i))}>Remove</button></td>
                  </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {tagsFailed ? (
            <p className="forecast-muted" role="alert">
              The scope tags could not be loaded, so they cannot be changed.{" "}
              <button type="button" className="link-button" onClick={loadTags}>Try again</button>
            </p>
          ) : null}
          <div className="hub-actions" style={{ marginTop: 10 }}>
            <button type="button" className="btn btn-light" disabled={tagsFailed} onClick={() => setTags((ts) => [...ts, { scope_key: "", dims: {} }])}>Add scope</button>
            <button type="button" className="btn btn-primary" disabled={busy || tagsFailed || (Boolean(me) && !canTagAny)} onClick={() => void saveTags()}>Save scope tags</button>
          </div>
        </>
      ) : null}
    </div>
  );
}
