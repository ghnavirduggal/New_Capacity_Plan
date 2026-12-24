"use client";

import { useCallback, useEffect, useMemo, useState, type KeyboardEvent } from "react";
import { apiGet, apiPost } from "../../lib/api";
import { addDaysIso } from "../../lib/dates";
import DataTable from "../_components/DataTable";
import PersonName from "../_components/PersonName";
import { useToast } from "../_components/ToastProvider";
import Modal from "../_components/Modal";
import { DRIVER_THRESHOLD_DEFAULT, driftTicks, isFlat } from "../../lib/drift";

/* Plan governance: baselines + drift (what changed since a frozen copy of the plan)
 * and the readable change history. Both are read-only views except "Take baseline"
 * (planners) and deleting a manual baseline (business-area admins); taking a
 * baseline is not an edit of the plan. */

export type Baseline = {
  id: number;
  name: string;
  kind: "approval" | "manual";
  note: string;
  created_at: string;
  created_by: string;
  summary: { avg_required_fte?: number | null; avg_supply_fte?: number | null; avg_over_under?: number | null; weeks_short?: number };
};

type DriftRow = {
  period: string; req_base: number | null; req_now: number | null; d_req: number;
  sup_base: number | null; sup_now: number | null; d_sup: number;
  over_base: number | null; over_now: number | null; d_over: number;
};
type Driver = { key: string; label: string; side: string; d_req: Record<string, number>; d_sup: Record<string, number>;
  avg_d_req: number | null; avg_d_sup: number | null };
type HistoryEntry = { id: number; at: string; actor: string; actor_key: string; actor_renamed?: boolean; actor_idp_name?: string; type: string; type_label: string; summary: string; details: string[] };
type Drift = {
  grain: "week" | "month"; rows: DriftRow[]; drivers: Driver[];
  totals: { avg_d_req: number | null; avg_d_sup: number | null; avg_d_over: number | null; periods: number; periods_short_base: number; periods_short_now: number; threshold?: number };
  explanation: string[]; inputs: Array<{ key: string; label: string; baseline: any; now: any; change: number | null; changed: boolean }>;
  changes: HistoryEntry[]; changes_more?: boolean; baseline: Baseline; method: string;
};

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
function periodLabel(p: string, grain: "week" | "month", weekShift: number) {
  const d = new Date(`${addDaysIso(p, grain === "week" ? weekShift : 0).slice(0, 10)}T00:00:00`);
  if (Number.isNaN(d.getTime())) return p;
  return grain === "month" ? `${MONTHS[d.getMonth()]} ${String(d.getFullYear()).slice(-2)}` : `${d.getDate()} ${MONTHS[d.getMonth()]} ${String(d.getFullYear()).slice(-2)}`;
}
const fmt = (v: number | null | undefined, signed = false, digits = 1) =>
  v === null || v === undefined || !Number.isFinite(v)
    ? "—"
    : `${signed && v > 0 ? "+" : ""}${v.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
const when = (iso: string) => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
};
const tone = (v: number | null | undefined) => (v === null || v === undefined || Math.abs(v) < 0.05 ? "" : v > 0 ? "gov-pos" : "gov-neg");
/** A higher requirement is bad news, so its colour is the reverse of supply / over-under. */
const reqTone = (v: number | null | undefined) => tone(v === null || v === undefined ? v : -v);

/* ------------------------------------------------------------------ chart */

/** Per-period change in FTE Required and Projected Supply (bars) and in Over/Under (line). */
export function DriftChart({ rows, grain, weekShift }: { rows: DriftRow[]; grain: "week" | "month"; weekShift: number }) {
  const [active, setActive] = useState<number | null>(null);
  if (isFlat(rows)) {
    // Right after a baseline nothing has moved: a sentence, not an empty chart (RC-7).
    return <p className="plan-message plan-message--info gov-no-change" role="status">No change since this baseline.</p>;
  }
  const width = 1100, height = 260, pad = { top: 14, right: 12, bottom: 28, left: 46 };
  const plotW = width - pad.left - pad.right, plotH = height - pad.top - pad.bottom;
  const vals = rows.flatMap((r) => [r.d_req, r.d_sup, r.d_over]).filter((v) => Number.isFinite(v));
  const max = Math.max(1, ...vals.map((v) => Math.abs(v)));
  const lo = Math.min(0, ...vals) < 0 ? -max : 0, hi = Math.max(0, ...vals) > 0 ? max : (lo < 0 ? 0 : 1);
  const y = (v: number) => pad.top + ((hi - v) / (hi - lo || 1)) * plotH;
  const step = plotW / rows.length;
  const bw = Math.max(2, Math.min(14, step * 0.32));
  const x = (i: number) => pad.left + step * (i + 0.5);
  const line = rows.map((r, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(r.d_over).toFixed(1)}`).join(" ");
  const skip = Math.max(1, Math.ceil(rows.length / 10));
  const onKey = (e: KeyboardEvent<SVGSVGElement>) => {
    if (e.key === "ArrowRight") { setActive((a) => Math.min((a ?? -1) + 1, rows.length - 1)); e.preventDefault(); }
    if (e.key === "ArrowLeft") { setActive((a) => Math.max((a ?? rows.length) - 1, 0)); e.preventDefault(); }
    if (e.key === "Escape") setActive(null);
  };
  const a = active !== null ? rows[active] : null;
  return (
    <div className="gov-chart">
      <div className="sd-legend" aria-hidden="true">
        <span><i className="gov-swatch gov-sw-req" /> Change in FTE Required</span>
        <span><i className="gov-swatch gov-sw-sup" /> Change in Projected Supply</span>
        <span><i className="gov-swatch gov-sw-over" /> Change in Over/Under</span>
      </div>
      <svg viewBox={`0 0 ${width} ${height}`} role="img" tabIndex={0} onKeyDown={onKey} onBlur={() => setActive(null)}
        aria-label={`Change since the baseline per ${grain}: use the left and right arrow keys to read each ${grain}.`}
        onMouseLeave={() => setActive(null)}>
        {driftTicks(lo, hi).map((t) => (
          <g key={t}>
            <line className={t === 0 ? "gov-zero" : "sd-grid"} x1={pad.left} x2={width - pad.right} y1={y(t)} y2={y(t)} />
            <text className="sd-axis" x={pad.left - 6} y={y(t) + 4} textAnchor="end">{fmt(t, true, 0)}</text>
          </g>
        ))}
        {rows.map((r, i) => (
          <g key={r.period} onMouseEnter={() => setActive(i)}>
            <rect x={pad.left + step * i} y={pad.top} width={step} height={plotH} fill="transparent" />
            <rect className="gov-bar-req" x={x(i) - bw - 1} width={bw} y={Math.min(y(0), y(r.d_req))} height={Math.max(Math.abs(y(r.d_req) - y(0)), 0.5)} rx={2} />
            <rect className="gov-bar-sup" x={x(i) + 1} width={bw} y={Math.min(y(0), y(r.d_sup))} height={Math.max(Math.abs(y(r.d_sup) - y(0)), 0.5)} rx={2} />
            {i % skip === 0 ? <text className="sd-axis" x={x(i)} y={height - 8} textAnchor="middle">{periodLabel(r.period, grain, weekShift)}</text> : null}
          </g>
        ))}
        <path className="gov-line-over" d={line} />
        {a ? <line className="sd-cursor" x1={x(active!)} x2={x(active!)} y1={pad.top} y2={pad.top + plotH} /> : null}
      </svg>
      <div className="gov-chart-readout" aria-live="polite">
        {a ? (
          <>
            <strong>{periodLabel(a.period, grain, weekShift)}</strong>: FTE Required {fmt(a.req_base)} → {fmt(a.req_now)} ({fmt(a.d_req, true)}),
            supply {fmt(a.sup_base)} → {fmt(a.sup_now)} ({fmt(a.d_sup, true)}), over/under {fmt(a.over_base, true)} → {fmt(a.over_now, true)} ({fmt(a.d_over, true)})
          </>
        ) : <span className="forecast-muted">Hover or focus the chart and use the arrow keys to read a {grain}.</span>}
      </div>
    </div>
  );
}

function DriverBars({ drivers, field, title, threshold }: { drivers: Driver[]; field: "avg_d_req" | "avg_d_sup"; title: string; threshold: number }) {
  const items = drivers.filter((d) => Math.abs(d[field] ?? 0) >= threshold);
  const max = Math.max(0.01, ...items.map((d) => Math.abs(d[field] ?? 0)));
  const total = drivers.reduce((s, d) => s + (d[field] ?? 0), 0);
  const t = field === "avg_d_req" ? reqTone : tone;
  return (
    <div className="gov-drivers">
      <h5>{title} <span className={`gov-total ${t(total)}`}>{fmt(total, true, 2)} FTE</span></h5>
      {items.length ? (
        <ul>
          {items.map((d) => {
            const v = d[field] ?? 0;
            const pct = (Math.abs(v) / max) * 50;
            return (
              <li key={d.key}>
                <span className="gov-driver-label">{d.label}</span>
                <span className="gov-driver-track" aria-hidden="true">
                  <span className={`gov-driver-bar ${v >= 0 ? "up" : "down"}`} style={v >= 0 ? { left: "50%", width: `${pct}%` } : { left: `${50 - pct}%`, width: `${pct}%` }} />
                </span>
                <span className={`gov-driver-value ${t(v)}`}>{fmt(v, true, 2)}</span>
              </li>
            );
          })}
        </ul>
      ) : <p className="forecast-muted">No driver moved this by {threshold} FTE or more.</p>}
    </div>
  );
}

function HistoryList({ entries, empty, more }: { entries: HistoryEntry[]; empty: string; more?: string }) {
  if (!entries.length) return <p className="forecast-muted">{empty}</p>;
  return (
    <>
    <ol className="gov-history">
      {entries.map((e) => (
        <li key={e.id}>
          <div className="gov-history-head">
            <span className={`hub-chip gov-type gov-type-${e.type}`}>{e.type_label}</span>
            <strong><PersonName name={e.actor} renamed={e.actor_renamed} idpName={e.actor_idp_name} /></strong> <span>{e.summary}</span>
            <time dateTime={e.at} className="forecast-muted">{when(e.at)}</time>
          </div>
          {e.details.length ? (
            <ul className="gov-history-details">
              {e.details.slice(0, 25).map((d, i) => <li key={i}>{d}</li>)}
              {e.details.length > 25 ? <li className="forecast-muted">… {e.details.length - 25} more</li> : null}
            </ul>
          ) : null}
        </li>
      ))}
    </ol>
    {more ? <p className="forecast-muted" role="note">{more}</p> : null}
    </>
  );
}

/* --------------------------------------------------------------- baselines */

/** ``isHistory``: a frozen plan (no drift, no new baselines). ``canWrite``: may this user change
 * the plan (take baselines). Readers of a current plan see drift (RC12-3: one flag answered both
 * questions, so viewers were told the plan was "locked (history)"). */
export function BaselinesDriftPanel({ planId, weekShift, isHistory, canWrite }: { planId: number; weekShift: number; isHistory: boolean; canWrite: boolean }) {
  const { notify } = useToast();
  const [list, setList] = useState<Baseline[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [canTake, setCanTake] = useState(false);
  const [canDelete, setCanDelete] = useState(false);
  const [selected, setSelected] = useState<number | "">("");
  const [grain, setGrain] = useState<"week" | "month">("week");
  const [drift, setDrift] = useState<Drift | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [name, setName] = useState("");
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState<Baseline | null>(null);
  const [view, setView] = useState<"chart" | "table">("chart");

  const loadList = useCallback(async (pick?: number) => {
    try {
      const res = await apiGet<{ baselines: Baseline[]; can_take: boolean; can_delete_manual: boolean }>(`/api/planning/plan/baselines?plan_id=${planId}`);
      setList(res.baselines);
      setLoaded(true);
      setCanTake(res.can_take);
      setCanDelete(res.can_delete_manual);
      setSelected((cur) => {
        if (pick) return pick;
        if (cur && res.baselines.some((b) => b.id === cur)) return cur;
        const first = res.baselines.find((b) => b.kind === "approval") ?? res.baselines[0];
        return first ? first.id : "";
      });
    } catch (e: any) {
      setError(e?.message || "Could not load baselines.");
    }
  }, [planId]);

  useEffect(() => { void loadList(); }, [loadList]);

  useEffect(() => {
    if (!selected || isHistory) { setDrift(null); return; }
    let cancelled = false;
    setBusy(true);
    setError("");
    apiPost<Drift>("/api/planning/plan/drift", { plan_id: planId, baseline_id: selected, grain })
      .then((res) => { if (!cancelled) setDrift(res); })
      .catch((e: any) => { if (!cancelled) { setDrift(null); setError(e?.message || "Could not calculate drift."); } })
      .finally(() => { if (!cancelled) setBusy(false); });
    return () => { cancelled = true; };
  }, [planId, selected, grain, isHistory]);

  const take = async () => {
    if (!name.trim()) return;
    setSaving(true);
    try {
      const res = await apiPost<{ baseline: { id: number; name: string } }>("/api/planning/plan/baselines", { plan_id: planId, name: name.trim(), note: note.trim() });
      notify("success", `Baseline '${res.baseline.name}' taken. The plan's approval state is unchanged.`);
      setName(""); setNote("");
      await loadList(res.baseline.id);
    } catch (e: any) {
      notify("error", e?.message || "Could not take a baseline.");
    } finally {
      setSaving(false);
    }
  };

  const remove = async (b: Baseline) => {
    try {
      await apiPost("/api/planning/plan/baselines/delete", { id: b.id });
      notify("success", `Baseline '${b.name}' deleted.`);
      setConfirmDelete(null);
      if (selected === b.id) setSelected("");
      await loadList();
    } catch (e: any) {
      notify("error", e?.message || "Could not delete the baseline.");
    }
  };

  const periodRows = useMemo(() => (drift?.rows ?? []).map((r) => ({
    [grain === "month" ? "Month" : "Week"]: periodLabel(r.period, grain, weekShift),
    "Required (baseline)": r.req_base, "Required (now)": r.req_now, "Required change": r.d_req,
    "Supply (baseline)": r.sup_base, "Supply (now)": r.sup_now, "Supply change": r.d_sup,
    "Over/Under (baseline)": r.over_base, "Over/Under (now)": r.over_now, "Over/Under change": r.d_over,
  })), [drift, grain, weekShift]);
  const driverRows = useMemo(() => (drift?.drivers ?? []).map((d) => ({
    Driver: d.label, "FTE Required (avg per period)": d.avg_d_req, "Projected Supply (avg per period)": d.avg_d_sup,
    "Over/Under (avg per period)": d.avg_d_sup !== null && d.avg_d_req !== null ? Math.round((d.avg_d_sup - d.avg_d_req) * 100) / 100 : null,
  })), [drift]);
  const inputRows = useMemo(() => (drift?.inputs ?? []).map((i) => ({
    Input: i.label, Baseline: i.baseline ?? "—", Now: i.now ?? "—", Change: i.change ?? (i.changed ? "changed" : ""),
  })), [drift]);

  return (
    <div className="gov-panel">
      <section className="gov-section" aria-labelledby="gov-baselines-h">
        <div className="gov-section-head">
          <h4 id="gov-baselines-h">Baselines</h4>
          <p className="forecast-muted">
            A baseline is a frozen copy of this plan&apos;s numbers and inputs. One is taken automatically when the plan is
            approved; planners can take named ones (e.g. &quot;Budget 2027&quot;). Taking a baseline does not change the plan or its approval.
          </p>
        </div>
        {list.length ? (
          <div className="table-wrap">
            <table className="table gov-table">
              <thead>
                <tr><th scope="col">Name</th><th scope="col">Type</th><th scope="col">Taken</th><th scope="col">By</th>
                  <th scope="col" className="num">Avg required</th><th scope="col" className="num">Avg supply</th>
                  <th scope="col" className="num">Avg over/under</th><th scope="col"><span className="visually-hidden">Actions</span></th></tr>
              </thead>
              <tbody>
                {list.map((b) => (
                  <tr key={b.id} className={selected === b.id ? "gov-selected" : ""}>
                    <td><strong>{b.name}</strong>{b.note ? <div className="forecast-muted gov-note">{b.note}</div> : null}</td>
                    <td><span className={`hub-chip gov-kind gov-kind-${b.kind}`}>{b.kind === "approval" ? "Approval" : "Manual"}</span></td>
                    <td>{when(b.created_at)}</td>
                    <td>{b.created_by}</td>
                    <td className="num">{fmt(b.summary.avg_required_fte)}</td>
                    <td className="num">{fmt(b.summary.avg_supply_fte)}</td>
                    <td className="num">{fmt(b.summary.avg_over_under, true)}</td>
                    <td className="gov-actions">
                      <button type="button" className="btn btn-light btn-sm" aria-pressed={selected === b.id} onClick={() => setSelected(b.id)}
                        disabled={isHistory}>
                        {selected === b.id ? "Showing drift" : "Show drift"}
                      </button>
                      {b.kind === "manual" && canDelete ? (
                        <button type="button" className="btn btn-danger btn-sm" onClick={() => setConfirmDelete(b)} aria-label={`Delete baseline ${b.name}`}>
                          Delete
                        </button>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : loaded ? (
          <p className="plan-message plan-message--info">No baselines yet. {canTake && canWrite && !isHistory ? "Take one below, or approve the plan." : "One is taken when the plan is approved."}</p>
        ) : null}
        {canTake && canWrite && !isHistory ? (
          <form className="gov-take" onSubmit={(e) => { e.preventDefault(); void take(); }}>
            <label>
              Baseline name
              <input className="input" value={name} maxLength={120} required placeholder="e.g. Budget 2027" onChange={(e) => setName(e.target.value)} />
            </label>
            <label className="gov-take-note">
              Note (optional)
              <input className="input" value={note} maxLength={500} placeholder="Why this baseline" onChange={(e) => setNote(e.target.value)} />
            </label>
            <button type="submit" className="btn btn-primary" disabled={saving || !name.trim()}>{saving ? "Taking…" : "Take baseline"}</button>
          </form>
        ) : null}
      </section>

      <section className="gov-section" aria-labelledby="gov-drift-h">
        <div className="gov-section-head gov-row">
          <h4 id="gov-drift-h">Drift: now vs baseline</h4>
          <div className="gov-controls">
            <label>
              <span className="visually-hidden">Baseline to compare with</span>
              <select className="select" aria-label="Baseline to compare with" value={selected} onChange={(e) => setSelected(e.target.value ? Number(e.target.value) : "")}
                disabled={!list.length || isHistory}>
                {!list.length ? <option value="">No baselines</option> : null}
                {list.map((b) => <option key={b.id} value={b.id}>{b.name} ({b.kind === "approval" ? "approval" : "manual"}, {when(b.created_at)})</option>)}
              </select>
            </label>
            <div className="seg" role="group" aria-label="Drift grain">
              {(["week", "month"] as const).map((g) => (
                <button key={g} type="button" className={grain === g ? "active" : ""} aria-pressed={grain === g} onClick={() => setGrain(g)}>
                  {g === "week" ? "Week" : "Month"}
                </button>
              ))}
            </div>
            <div className="seg" role="group" aria-label="Drift view">
              {(["chart", "table"] as const).map((v) => (
                <button key={v} type="button" className={view === v ? "active" : ""} aria-pressed={view === v} onClick={() => setView(v)}>
                  {v === "chart" ? "Chart" : "Table"}
                </button>
              ))}
            </div>
          </div>
        </div>
        {isHistory ? <p className="plan-message plan-message--info">This plan is locked (history); drift is shown for current and draft plans.</p> : null}
        {error ? <p className="plan-message plan-message--error" role="alert">{error}</p> : null}
        {busy ? <p className="plan-message plan-message--info" role="status">Calculating drift…</p> : null}
        {drift && !busy ? (
          <>
            <div className="gov-kpis" role="list">
              <div role="listitem" className="gov-kpi"><span>FTE Required</span><strong className={reqTone(drift.totals.avg_d_req)}>{fmt(drift.totals.avg_d_req, true, 2)}</strong><small>avg change per {grain}</small></div>
              <div role="listitem" className="gov-kpi"><span>Projected Supply</span><strong className={tone(drift.totals.avg_d_sup)}>{fmt(drift.totals.avg_d_sup, true, 2)}</strong><small>avg change per {grain}</small></div>
              <div role="listitem" className="gov-kpi"><span>Over/Under</span><strong className={tone(drift.totals.avg_d_over)}>{fmt(drift.totals.avg_d_over, true, 2)}</strong><small>avg change per {grain}</small></div>
              <div role="listitem" className="gov-kpi"><span>{grain === "week" ? "Weeks" : "Months"} short</span><strong>{drift.totals.periods_short_base} → {drift.totals.periods_short_now}</strong><small>baseline → now</small></div>
            </div>
            <div className="gov-explain" role="note">
              {drift.explanation.map((s, i) => <p key={i}>{s}</p>)}
            </div>
            {view === "chart" ? <DriftChart rows={drift.rows} grain={grain} weekShift={weekShift} /> : (
              <DataTable data={periodRows} emptyLabel="No periods to compare." />
            )}
            <h5 className="gov-sub">What changed: change attributed to each driver</h5>
            <div className="gov-driver-grid">
              <DriverBars drivers={drift.drivers} field="avg_d_req" title="FTE Required" threshold={drift.totals?.threshold ?? DRIVER_THRESHOLD_DEFAULT} />
              <DriverBars drivers={drift.drivers} field="avg_d_sup" title="Projected Supply" threshold={drift.totals?.threshold ?? DRIVER_THRESHOLD_DEFAULT} />
            </div>
            <details className="gov-details">
              <summary>Driver table and method</summary>
              <p className="forecast-muted">{drift.method} Order: plan dates and hours, volume / FTE demand, AHT/SUT, shrinkage,
                occupancy and model settings, deflection, roster, hiring classes, attrition, overtime, other. &quot;Passage of time&quot; is the
                baseline recalculated today minus the baseline as stored (weeks that became actuals, calculation updates).</p>
              <DataTable data={driverRows} />
            </details>
            <h5 className="gov-sub">Key inputs: baseline vs now</h5>
            <DataTable data={inputRows} />
            <h5 className="gov-sub">Changes since the baseline was taken</h5>
            <HistoryList entries={drift.changes} empty="No recorded changes since the baseline (settings or uploads may still have changed via data refreshes)."
              more={drift.changes_more ? `Only the newest ${drift.changes.length} changes are shown.` : ""} />
          </>
        ) : null}
      </section>

      {confirmDelete ? (
        <Modal className="ws-modal" labelledBy="gov-del-h" onClose={() => setConfirmDelete(null)}>
            <div className="ws-modal-header"><h3 id="gov-del-h">Delete baseline</h3></div>
            <div className="ws-modal-body"><p>Delete the manual baseline <strong>{confirmDelete.name}</strong>? Approval baselines are always kept.</p></div>
            <div className="ws-modal-footer">
              <button type="button" className="btn btn-danger" onClick={() => void remove(confirmDelete)}>Delete</button>
              <button type="button" className="btn btn-light" onClick={() => setConfirmDelete(null)} autoFocus data-autofocus>Cancel</button>
            </div>
        </Modal>
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------------ history */

type HistoryResponse = { entries: HistoryEntry[]; more?: boolean; users: Array<{ key: string; name: string }>; types: Array<{ key: string; label: string }>; pii_hidden: boolean };

export function HistoryPanel({ planId }: { planId: number }) {
  const [data, setData] = useState<HistoryResponse | null>(null);
  const [types, setTypes] = useState<string[]>([]);
  const [user, setUser] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [error, setError] = useState("");
  const [allUsers, setAllUsers] = useState<Array<{ key: string; name: string }>>([]);

  useEffect(() => {
    const qs = new URLSearchParams({ plan_id: String(planId), limit: "300" });
    if (types.length) qs.set("type", types.join(","));
    if (user) qs.set("user", user);
    if (from) qs.set("date_from", from);
    if (to) qs.set("date_to", to);
    let cancelled = false;
    apiGet<HistoryResponse>(`/api/planning/plan/history?${qs.toString()}`)
      .then((res) => {
        if (cancelled) return;
        setData(res);
        setError("");
        setAllUsers((prev) => {
          const m = new Map(prev.map((u) => [u.key, u.name]));
          res.users.forEach((u) => m.set(u.key, u.name));
          return Array.from(m, ([key, name]) => ({ key, name })).sort((a, b) => a.name.localeCompare(b.name));
        });
      })
      .catch((e: any) => { if (!cancelled) setError(e?.message || "Could not load history."); });
    return () => { cancelled = true; };
  }, [planId, types, user, from, to]);

  const toggle = (k: string) => setTypes((prev) => (prev.includes(k) ? prev.filter((t) => t !== k) : [...prev, k]));

  return (
    <div className="gov-panel">
      <div className="gov-filters">
        <div className="hub-chips" role="group" aria-label="Filter by type of change">
          {(data?.types ?? []).filter((t) => t.key !== "export").map((t) => (
            <button key={t.key} type="button" className="hub-chip" aria-pressed={types.includes(t.key)} onClick={() => toggle(t.key)}>{t.label}</button>
          ))}
        </div>
        <div className="gov-filter-row">
          <label>Changed by
            <select className="select" value={user} onChange={(e) => setUser(e.target.value)}>
              <option value="">Anyone</option>
              {allUsers.map((u) => <option key={u.key} value={u.key}>{u.name}</option>)}
            </select>
          </label>
          <label>From<input className="input" type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
          <label>To<input className="input" type="date" value={to} onChange={(e) => setTo(e.target.value)} /></label>
          <button type="button" className="btn btn-light" onClick={() => { setTypes([]); setUser(""); setFrom(""); setTo(""); }}
            disabled={!types.length && !user && !from && !to}>Clear filters</button>
        </div>
      </div>
      <p className="forecast-muted gov-note">
        Who changed what and when. Grid edits show the old and new value; personal what-ifs are not recorded. Pick
        &quot;Reference data&quot; to also see settings and uploads that feed this plan.
        {data?.pii_hidden ? " You have view-only access to this business area: employees are numbered and only the roster fields the calculation uses (and any your system administrator made visible) are shown." : ""}
      </p>
      {error ? <p className="plan-message plan-message--error" role="alert">{error}</p> : null}
      {data ? <HistoryList entries={data.entries} empty="No changes match these filters."
          more={data.more ? `Only the newest ${data.entries.length} changes are shown. Choose dates or a type to see older ones.` : ""} />
        : !error ? <p className="plan-message plan-message--info" role="status">Loading history…</p> : null}
    </div>
  );
}
