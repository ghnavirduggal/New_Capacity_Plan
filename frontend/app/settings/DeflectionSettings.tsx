"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import ConfirmDialog from "../_components/ConfirmDialog";
import Modal from "../_components/Modal";
import { useToast } from "../_components/ToastProvider";
import { ApiError, apiGet, apiPost } from "../../lib/api";
import { localMondayIso } from "../../lib/dates";
import { useMe } from "../../lib/me";

/**
 * Settings › Automation & deflection: chatbots, IVR self-service and other initiatives that
 * remove a share of a channel's forecast demand from a start date (ramping up to a target),
 * optionally moving part of it to another channel. Business-area data: everyone in the
 * business area can read it, planners there change it. Plans use the saved initiatives
 * (plan of record); the plan's what-if "Deflection Delta (% pts)" tests other targets.
 */

const CHANNELS = ["Voice", "Chat", "Back Office", "Outbound"];

type Initiative = {
  id?: string;
  name: string;
  business_area: string;
  sub_business_area: string;
  site: string;
  channel: string;
  start_date: string;
  end_date: string | null;
  target_pct: number | string;
  ramp_weeks: number | string;
  ramp_shape: "linear" | "s_curve";
  note: string;
  shift_channel: string;
  shift_pct: number | string;
  shift_aht_sec: number | string | null;
  can_edit?: boolean;
  /** Changes on every save: sent back so a stale edit is refused (409) instead of lost. */
  version?: string;
};

type Point = { week: string; pct: number; deflected?: number; shifted?: number };

const blank = (ba = ""): Initiative => ({
  name: "", business_area: ba, sub_business_area: "", site: "", channel: "Voice", start_date: localMondayIso(new Date(), 1), end_date: null,
  target_pct: 15, ramp_weeks: 8, ramp_shape: "linear", note: "", shift_channel: "", shift_pct: "", shift_aht_sec: ""
});

function errText(e: unknown): string {
  if (e instanceof ApiError) return typeof e.detail === "string" ? e.detail : e.message;
  return e instanceof Error ? e.message : "Something went wrong.";
}

function RampPreview({ points, label }: { points: Point[]; label: string }) {
  const W = 440, H = 150, L = 34, R = 8, T = 10, B = 26;
  if (!points.length) return null;
  const max = Math.max(5, ...points.map((p) => p.pct));
  const x = (i: number) => L + (i * (W - L - R)) / Math.max(points.length - 1, 1);
  const y = (v: number) => T + (1 - v / max) * (H - T - B);
  const line = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.pct).toFixed(1)}`).join(" ");
  const area = `${line} L${x(points.length - 1).toFixed(1)},${y(0)} L${x(0).toFixed(1)},${y(0)} Z`;
  const step = Math.max(1, Math.ceil(points.length / 6));
  const last = points[points.length - 1];
  return (
    <figure style={{ margin: 0 }}>
      <svg className="defl-preview" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={label}>
        <path className="area" d={area} />
        <line className="axis" x1={L} x2={W - R} y1={y(0)} y2={y(0)} />
        <line className="axis" x1={L} x2={L} y1={T} y2={y(0)} />
        {[0, max / 2, max].map((v) => (
          <text key={v} x={L - 4} y={y(v) + 3} textAnchor="end">{`${Math.round(v * 10) / 10}%`}</text>
        ))}
        {points.map((p, i) => (i % step === 0 ? (
          <text key={p.week} x={x(i)} y={H - 8} textAnchor="middle">{p.week.slice(5)}</text>
        ) : null))}
        <path className="line" d={line} />
      </svg>
      <figcaption className="forecast-muted" style={{ fontSize: 12 }}>
        Average deflection of the week's working days. Reaches {last.pct.toLocaleString(undefined, { maximumFractionDigits: 2 })}% by w/c {last.week}
        {last.deflected !== undefined ? ` — of 10,000 contacts a week: ${Math.round(last.deflected).toLocaleString()} deflected` : ""}
        {last.shifted ? `, ${Math.round(last.shifted).toLocaleString()} moved to another channel` : ""}.
      </figcaption>
    </figure>
  );
}

export default function DeflectionSettings() {
  const { notify } = useToast();
  const { me, canPlanIn } = useMe();
  const [items, setItems] = useState<Initiative[]>([]);
  // Deleting asks first, opening on Cancel, never the browser's confirm (Enter = OK there), RC11-9.
  const [askDelete, setAskDelete] = useState<Initiative | null>(null);
  const [plansBa, setPlansBa] = useState<string[]>([]);
  const [scopes, setScopes] = useState<{ sba: string[]; site: string[] }>({ sba: [], site: [] });
  const [filter, setFilter] = useState("");
  const [edit, setEdit] = useState<Initiative | null>(null);
  const [errors, setErrors] = useState<string[]>([]);
  const [points, setPoints] = useState<Point[]>([]);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  const load = useCallback(async () => {
    try {
      const res = await apiGet<{ initiatives: Initiative[] }>("/api/deflection/initiatives");
      setItems(res.initiatives ?? []);
      setFailed(false);
    } catch (e) {
      setFailed(true);
      notify("error", errText(e));
    }
  }, [notify]);

  useEffect(() => {
    void load();
    apiGet<{ plans: Array<Record<string, any>> }>("/api/planning/plan?status=active")
      .then((r) => {
        const plans = r.plans ?? [];
        const uniq = (k: string) => Array.from(new Set(plans.map((p) => String(p[k] || "").trim()).filter(Boolean))).sort();
        setPlansBa(uniq("business_area"));
        setScopes({ sba: uniq("sub_business_area"), site: uniq("site") });
      })
      .catch(() => undefined);
  }, [load]);

  const baOptions = useMemo(() => {
    const own = (me?.roles ?? []).map((m) => m.business_area).filter((b) => b && b !== "*");
    return Array.from(new Set([...plansBa, ...own, ...items.map((i) => i.business_area)])).sort();
  }, [plansBa, items, me]);
  const writableBas = baOptions.filter((b) => canPlanIn(b));
  const shown = items.filter((i) => !filter || i.business_area.toLowerCase() === filter.toLowerCase());

  // Ramp preview (server maths, so it matches the plan), debounced while typing.
  useEffect(() => {
    if (!edit) return;
    let active = true;
    const t = setTimeout(() => {
      apiPost<{ points: Point[] }>("/api/deflection/preview", {
        initiative: { ...edit, shift_aht_sec: edit.shift_aht_sec || null }, volume: 10000
      })
        .then((r) => { if (active) setPoints(r.points ?? []); })
        .catch(() => { if (active) setPoints([]); });
    }, 300);
    return () => { active = false; clearTimeout(t); };
  }, [edit]);

  const save = async () => {
    if (!edit) return;
    setBusy(true);
    setErrors([]);
    try {
      await apiPost("/api/deflection/initiatives", {
        initiative: { ...edit, end_date: edit.end_date || null, shift_aht_sec: edit.shift_aht_sec || null,
          shift_pct: edit.shift_channel ? edit.shift_pct : "" }
      });
      notify("success", `Saved '${edit.name}'. Plans in ${edit.business_area} now use it.`);
      setEdit(null);
      await load();
    } catch (e) {
      setErrors(errText(e).split("; ").filter(Boolean));
    } finally {
      setBusy(false);
    }
  };

  const remove = async (i: Initiative) => {
    try {
      await apiPost("/api/deflection/initiatives/delete", { id: i.id, version: i.version });
      notify("success", `Deleted '${i.name}'.`);
      await load();
    } catch (e) {
      notify("error", errText(e));
    }
  };

  const set = <K extends keyof Initiative>(k: K, v: Initiative[K]) => setEdit((prev) => (prev ? { ...prev, [k]: v } : prev));

  return (
    <div>
      {askDelete ? (
        <ConfirmDialog title="Delete initiative?" body={`Delete '${askDelete.name}'? Plans in ${askDelete.business_area} will stop using it.`}
          confirmLabel="Delete" onCancel={() => setAskDelete(null)}
          onConfirm={() => { const i = askDelete; setAskDelete(null); void remove(i); }} />
      ) : null}
      <p className="forecast-muted" style={{ marginTop: 0 }}>
        A chatbot, IVR self-service or web form removes a share of a channel&apos;s forecast from its start date, ramping up to
        its target. Plans in the scope use the saved initiatives from the current week on (never actuals or past weeks) and show
        Gross, Deflected and Net forecast and the FTE saved. Several initiatives on one channel combine as 1 − (1 − a)(1 − b):
        20% and 10% remove 28%. Part of the deflected contacts can move to another channel, handled there at that channel&apos;s
        handling time. Everyone in the business area can see these; planners there can change them.
      </p>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 10, alignItems: "end", marginBottom: 10 }}>
        <label className="label" style={{ display: "grid", gap: 4 }}>
          Business area
          <select className="input" value={filter} onChange={(e) => setFilter(e.target.value)}>
            <option value="">All I can see</option>
            {baOptions.map((b) => <option key={b} value={b}>{b}</option>)}
          </select>
        </label>
        <button
          type="button"
          className="btn btn-primary"
          disabled={!writableBas.length}
          title={writableBas.length ? undefined : "You need planner rights in a business area to add an initiative."}
          onClick={() => { setErrors([]); setPoints([]); setEdit(blank(filter && canPlanIn(filter) ? filter : writableBas[0] ?? "")); }}
        >
          Add initiative
        </button>
      </div>
      <div className="table-wrap">
        <table className="table" aria-label="Automation and deflection initiatives">
          <thead>
            <tr>
              <th scope="col">Name</th><th scope="col">Scope</th><th scope="col">Channel</th><th scope="col">Effective</th>
              <th scope="col">Target</th><th scope="col">Ramp</th><th scope="col">Channel shift</th><th scope="col">Note</th>
              <th scope="col"><span className="sr-only">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            {shown.length ? shown.map((i) => (
              <tr key={i.id}>
                <td>{i.name}</td>
                <td>{[i.business_area, i.sub_business_area || "all sub business areas", i.site || "all sites"].join(" › ")}</td>
                <td>{i.channel}</td>
                <td>{i.start_date}{i.end_date ? ` to ${i.end_date}` : " onwards"}</td>
                <td>{Number(i.target_pct)}%</td>
                <td>{Number(i.ramp_weeks) ? `${i.ramp_weeks} wk ${i.ramp_shape === "s_curve" ? "S-curve" : "linear"}` : "at once"}</td>
                <td>{i.shift_channel ? `${Number(i.shift_pct)}% to ${i.shift_channel}${i.shift_aht_sec ? ` at ${i.shift_aht_sec}s` : ""}` : "—"}</td>
                <td>{i.note || "—"}</td>
                <td style={{ whiteSpace: "nowrap" }}>
                  {i.can_edit ? (
                    <>
                      <button type="button" className="btn btn-light" onClick={() => { setErrors([]); setPoints([]); setEdit({ ...i }); }}
                        aria-label={`Edit ${i.name}`}>Edit</button>{" "}
                      <button type="button" className="btn btn-light" onClick={() => setAskDelete(i)} aria-label={`Delete ${i.name}`}>
                        Delete
                      </button>
                    </>
                  ) : <span className="forecast-muted">View only</span>}
                </td>
              </tr>
            )) : (
              <tr><td colSpan={9} className="forecast-muted">{failed
                ? <>The initiatives could not be loaded. <button type="button" className="link-button" onClick={() => void load()}>Try again</button></>
                : "No initiatives yet: plans use their full forecast."}</td></tr>
            )}
          </tbody>
        </table>
      </div>

      {edit ? (
        <Modal className="ws-modal" labelledBy="defl-edit-title" onClose={() => setEdit(null)}>
          <div className="ws-modal-header">
            <h3 id="defl-edit-title">{edit.id ? `Edit '${edit.name}'` : "Add automation / deflection initiative"}</h3>
            <button type="button" className="btn btn-light closeOptions" aria-label="Close" onClick={() => setEdit(null)}>
              <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
                <line x1="2" y1="2" x2="14" y2="14" stroke="white" strokeWidth="2" />
                <line x1="14" y1="2" x2="2" y2="14" stroke="white" strokeWidth="2" />
              </svg>
            </button>
          </div>
          <div className="ws-modal-body">
          <div className="defl-form">
            <label>Name
              <input className="input" value={edit.name} maxLength={120} required placeholder="Chatbot phase 1"
                onChange={(e) => set("name", e.target.value)} />
            </label>
            <label>Business area
              <select className="input" value={edit.business_area} onChange={(e) => set("business_area", e.target.value)}>
                {(writableBas.includes(edit.business_area) ? writableBas : [edit.business_area, ...writableBas]).map((b) => (
                  <option key={b} value={b}>{b}</option>
                ))}
              </select>
            </label>
            <label>Sub business area (blank = all)
              <input className="input" list="defl-sba" value={edit.sub_business_area} onChange={(e) => set("sub_business_area", e.target.value)} />
            </label>
            <label>Site (blank = all)
              <input className="input" list="defl-site" value={edit.site} onChange={(e) => set("site", e.target.value)} />
            </label>
            <label>Channel deflected
              <select className="input" value={edit.channel} onChange={(e) => {
                const channel = e.target.value;      // contacts cannot shift to the channel they leave
                setEdit((p) => (p ? { ...p, channel, shift_channel: p.shift_channel === channel ? "" : p.shift_channel } : p));
              }}>
                {CHANNELS.map((c) => <option key={c} value={c}>{c}</option>)}
              </select>
            </label>
            <label>Start date
              <input className="input" type="date" value={edit.start_date} onChange={(e) => set("start_date", e.target.value)} />
            </label>
            <label>End date (optional)
              <input className="input" type="date" value={edit.end_date ?? ""} onChange={(e) => set("end_date", e.target.value || null)} />
            </label>
            <label>Target deflection (% of volume)
              <input className="input" type="number" min={0} max={100} step={0.5} value={edit.target_pct}
                onChange={(e) => set("target_pct", e.target.value)} />
            </label>
            <label>Ramp (weeks to full target)
              <input className="input" type="number" min={0} max={156} step={1} value={edit.ramp_weeks}
                onChange={(e) => set("ramp_weeks", e.target.value)} />
            </label>
            <label>Ramp shape
              <select className="input" value={edit.ramp_shape} onChange={(e) => set("ramp_shape", e.target.value as Initiative["ramp_shape"])}>
                <option value="linear">Linear</option>
                <option value="s_curve">S-curve (slow start and finish)</option>
              </select>
            </label>
            <label>Shift some deflected contacts to
              <select className="input" value={edit.shift_channel} onChange={(e) => set("shift_channel", e.target.value)}>
                <option value="">No channel shift</option>
                {CHANNELS.filter((c) => c !== edit.channel).map((c) => <option key={c} value={c}>{c}</option>)}
              </select>
            </label>
            {edit.shift_channel ? (
              <>
                <label>Share of deflected contacts moved (%)
                  <input className="input" type="number" min={1} max={100} step={1} value={edit.shift_pct}
                    onChange={(e) => set("shift_pct", e.target.value)} />
                </label>
                <label>Handling time in {edit.shift_channel} (seconds, optional)
                  <input className="input" type="number" min={1} step={1} value={edit.shift_aht_sec ?? ""}
                    placeholder={`${edit.shift_channel}'s own AHT`} onChange={(e) => set("shift_aht_sec", e.target.value)} />
                </label>
              </>
            ) : null}
            <label className="defl-wide">Note (contact types or segments covered)
              <input className="input" value={edit.note} maxLength={500} onChange={(e) => set("note", e.target.value)} />
            </label>
          </div>
          <datalist id="defl-sba">{scopes.sba.map((s) => <option key={s} value={s} />)}</datalist>
          <datalist id="defl-site">{scopes.site.map((s) => <option key={s} value={s} />)}</datalist>
          {errors.length ? (
            <ul className="defl-errors" role="alert">{errors.map((m) => <li key={m}>{m}</li>)}</ul>
          ) : null}
          <div style={{ marginTop: 12 }}>
            <div className="label">Ramp preview</div>
            <RampPreview points={points} label={`Deflection ramp for ${edit.name || "this initiative"}`} />
          </div>
          </div>
          <div className="ws-modal-footer">
            <button type="button" className="btn btn-primary" onClick={() => void save()} disabled={busy}>Save</button>
            <button type="button" className="btn btn-light" onClick={() => setEdit(null)}>Cancel</button>
          </div>
        </Modal>
      ) : null}
    </div>
  );
}
