"use client";

import { useEffect, useState } from "react";
import { useToast } from "../_components/ToastProvider";
import { apiGet, apiPost } from "../../lib/api";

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
  const [busy, setBusy] = useState(false);
  const [tags, setTags] = useState<Array<{ scope_key: string; dims: Record<string, string> }>>([]);
  const [tagsOrig, setTagsOrig] = useState<string[]>([]);
  useEffect(() => {
    apiGet<{ scopes?: Record<string, Record<string, string>> }>("/api/planning/scope/dimensions")
      .then((r) => {
        const list = Object.entries(r.scopes ?? {}).map(([scope_key, dims]) => ({ scope_key, dims: { ...dims } }));
        setTags(list);
        setTagsOrig(list.map((t) => t.scope_key.trim().toLowerCase()));
      })
      .catch(() => setTags([]));
  }, []);
  const saveTags = async () => {
    setBusy(true);
    try {
      const keep = tags.filter((t) => t.scope_key.trim());
      const present = new Set(keep.map((t) => t.scope_key.trim().toLowerCase()));
      for (const t of keep) await apiPost("/api/planning/scope/dimensions", { scope_key: t.scope_key.trim(), dimensions: t.dims });
      for (const k of tagsOrig.filter((k) => !present.has(k))) await apiPost("/api/planning/scope/dimensions", { scope_key: k, dimensions: {} });
      setTagsOrig([...present]);
      notify("success", "Scope tags saved.");
    } catch (e: any) {
      notify("error", e?.message || "Could not save scope tags.");
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => {
    apiGet<{ dimensions?: Dim[] }>("/api/planning/dimensions")
      .then((r) => setRows((r.dimensions ?? []).filter((d) => d.key !== "segment").map((d) => ({ ...d, valuesText: (d.values ?? []).join(", ") }))))
      .catch(() => setRows([]));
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
            {!rows.length ? <tr><td colSpan={3} className="forecast-muted">No dimensions yet.</td></tr> : null}
          </tbody>
        </table>
      </div>
      <div className="hub-actions" style={{ marginTop: 10 }}>
        <button type="button" className="btn btn-light" onClick={() => setRows((rs) => [...rs, { key: "", label: "", values: [], valuesText: "" }])}>Add dimension</button>
        <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void save()}>Save dimensions</button>
      </div>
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
                {tags.map((t, i) => (
                  <tr key={i}>
                    <td><input className="input" aria-label={`Scope ${i + 1}`} placeholder="Retail|Cards|Voice" value={t.scope_key}
                      onChange={(e) => setTags((ts) => ts.map((x, j) => (j === i ? { ...x, scope_key: e.target.value } : x)))} /></td>
                    {rows.filter((r) => r.key).map((r) => (
                      <td key={r.key}>
                        <input className="input" aria-label={`${r.label} for scope ${i + 1}`} list={`dimvals-${r.key}`} value={t.dims[r.key] ?? ""}
                          onChange={(e) => setTags((ts) => ts.map((x, j) => (j === i ? { ...x, dims: { ...x.dims, [r.key]: e.target.value } } : x)))} />
                        <datalist id={`dimvals-${r.key}`}>{(r.values ?? []).map((v) => <option key={v} value={v} />)}</datalist>
                      </td>
                    ))}
                    <td><button type="button" className="btn btn-light" aria-label={`Remove scope tag ${i + 1}`} onClick={() => setTags((ts) => ts.filter((_, j) => j !== i))}>Remove</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="hub-actions" style={{ marginTop: 10 }}>
            <button type="button" className="btn btn-light" onClick={() => setTags((ts) => [...ts, { scope_key: "", dims: {} }])}>Add scope</button>
            <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void saveTags()}>Save scope tags</button>
          </div>
        </>
      ) : null}
    </div>
  );
}
