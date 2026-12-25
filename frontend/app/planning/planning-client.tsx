"use client";

import { BRAND } from "../../lib/brand";
import { staleFirst } from "../../lib/workspace-refresh";
import { APPROVAL_LABEL } from "../../lib/approval";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import AppShell from "../_components/AppShell";
import Icon, { channelIconName } from "../_components/Icon";
import { usePages } from "../_components/Pager";
import Modal from "../_components/Modal";
import MultiSelect from "../_components/MultiSelect";
import { useGlobalLoader } from "../_components/GlobalLoader";
import { useToast } from "../_components/ToastProvider";
import { apiGet, apiPost } from "../../lib/api";
import { downloadCsv } from "../../lib/csv";
import { addDaysIso, weekShift } from "../../lib/dates";
import { useMe } from "../../lib/me";

type HeadcountOptions = {
  business_areas?: string[];
  sub_business_areas?: string[];
  channels?: string[];
  locations?: string[];
  sites?: string[];
};

type PlanRecord = {
  id: number;
  plan_name?: string;
  status?: string;
  business_area?: string;
  sub_business_area?: string;
  channel?: string;
  location?: string;
  site?: string;
  segment?: string;
  plan_type?: string;
  dimensions?: Record<string, string>;
  start_week?: string;
  end_week?: string;
  week_start?: number;
  owner?: string;
  updated_by?: string;
  updated_at?: string;
};

type PlanSummary = {
  approval?: string; gap?: number | null; required?: number | null; weeks?: number;
  // Week by week (RB5-11): the worst week and how many of the next weeks are short.
  worst?: number | null; weeks_short?: number; short?: boolean; business_area?: string;
  // RC9-11: calculated before its inputs last changed; refreshed in the background.
  stale?: boolean; computed_at?: string | null; refreshable?: boolean;
};
type WorkspaceSummary = {
  plans: Record<string, PlanSummary>;
  business_areas: Record<string, { plans: number; short: number; pending: number }>;
};

/** Chip for the plan's lifecycle (RC-4): drafts sit with current plans under "Active";
 *  History plans are locked, so they show that instead of an approval state. */
function stateChip(status: string | undefined, approval: [string, string]): Array<[string, string]> {
  if (status === "history") return [["Locked", "gray"]];
  // "Draft" is the approval word only (RC5-12): a plan that is not current is an Alternative.
  if (status === "draft") return [["Alternative", "amber"], approval];
  return [approval];
}
const DAY_MS = 86_400_000;
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const shortDate = (iso?: string) => {
  const d = iso ? new Date(`${iso.slice(0, 10)}T00:00:00`) : null;
  return d && !Number.isNaN(d.getTime()) ? `${d.getDate()} ${MONTHS[d.getMonth()]} ${String(d.getFullYear()).slice(-2)}` : "—";
};
/** A plan week by the day it starts on in the plan's business area. */
const firstDay = (plan: { week_start?: number }, week?: string) => week && addDaysIso(week, weekShift(plan.week_start));
function timeline(plan: { week_start?: number; start_week?: string; end_week?: string }) {
  const start = firstDay(plan, plan.start_week), end = firstDay(plan, plan.end_week);
  const s = start ? new Date(`${start.slice(0, 10)}T00:00:00`).getTime() : NaN;
  const e = end ? new Date(`${end.slice(0, 10)}T00:00:00`).getTime() + 7 * DAY_MS : NaN;
  if (Number.isNaN(s)) return { pct: 0, label: "No dates" };
  const now = Date.now();
  if (now < s) {
    const days = Math.ceil((s - now) / DAY_MS);
    return { pct: 0, label: `starts in ${days} day${days === 1 ? "" : "s"}` };
  }
  if (Number.isNaN(e)) return { pct: 0, label: "open-ended" };
  const total = Math.max(1, Math.round((e - s) / (7 * DAY_MS)));
  if (now >= e) return { pct: 100, label: `ended · ${total} wks` };
  const wk = Math.min(total, Math.floor((now - s) / (7 * DAY_MS)) + 1);
  return { pct: Math.round(((now - s) / (e - s)) * 100), label: `wk ${wk} of ${total}` };
}
function ago(iso?: string) {
  const t = iso ? new Date(iso).getTime() : NaN;
  if (Number.isNaN(t)) return "";
  const m = Math.max(0, Math.round((Date.now() - t) / 60000));
  if (m < 1) return "just now";
  if (m < 60) return `${m}m ago`;
  if (m < 60 * 24) return `${Math.round(m / 60)}h ago`;
  return `${Math.round(m / 1440)}d ago`;
}
const initials = (name?: string) =>
  (name || "?").split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]!.toUpperCase()).join("") || "?";
const AVATAR_COLORS = ["#0e7490", "#7c3aed", "#b45309", "#be185d", "#15803d", "#1d4ed8"];
const avatarColor = (name?: string) =>
  AVATAR_COLORS[[...(name || "")].reduce((a, c) => a + c.charCodeAt(0), 0) % AVATAR_COLORS.length];
const fmtGap = (g: number) => `${g > 0 ? "+" : g < 0 ? "−" : ""}${Math.abs(g).toFixed(1)}`;

const TYPE_SHORT: Record<string, string> = {
  "Volume Based": "Volume",
  "Billable Hours Based": "Billable hrs",
  "FTE Based": "FTE",
  "FTE Based Billable Transaction": "FTE txn",
  "FTE Demand Based": "FTE demand"
};

type DimensionDef = {
  key: string;
  label: string;
};

const ALPHABET = ["All", ..."ABCDEFGHIJKLMNOPQRSTUVWXYZ"];
const CHANNEL_OPTIONS = ["Voice", "Back Office", "Chat", "MessageUs", "Outbound", "Blended"];
const PLAN_TYPES = [
  "Volume Based",
  "Billable Hours Based",
  "FTE Based",
  "FTE Based Billable Transaction",
  "FTE Demand Based"
];
const DEFAULT_LOCATIONS = ["India", "UK"];
const CHAN_ALIASES: Record<string, string> = {
  "back office": "Back Office",
  "back-office": "Back Office",
  backoffice: "Back Office",
  voice: "Voice",
  phone: "Voice",
  telephony: "Voice",
  call: "Voice",
  chat: "Chat",
  messageus: "MessageUs",
  "message us": "MessageUs",
  outbound: "Outbound",
  blended: "Blended",
  email: "Email",
  mail: "Email",
  omni: "Omni"
};

const DEFAULT_NEW_PLAN = {
  org: BRAND.name,
  business_entity: BRAND.name,
  business_area: "",
  sub_business_area: "",
  plan_name: "",
  plan_type: "",
  channels: [] as string[],
  location: "",
  site: "",
  start_week: "",
  end_week: "",
  ft_weekly_hours: 40,
  pt_weekly_hours: 20,
  is_current: true,
  fw_lower_options: [] as string[],
  upper_options: [] as string[]
};

function channelLabel(plan: { channel?: string }) {
  const list = [...new Set((plan.channel || "").split(",").map((c) => c.trim()).filter(Boolean).map(displayChannel))];
  return list.length ? list.join(" + ") : "Unspecified";
}

function displayChannel(label: string) {
  const key = label.trim().toLowerCase();
  return CHAN_ALIASES[key] || label.trim().replace(/\b\w/g, (m) => m.toUpperCase());
}

const sbaLabel = (sba?: string) => (sba || "").trim() || "Overall";

// The "Active" tab lists current plans AND their Save-As alternatives ("active" in the
// API); "current" in the API means the plan of record only, as roll-ups use it (RB6-10).
const apiStatus = (s: "current" | "history") => (s === "current" ? "active" : s);

export default function PlanningClient() {
  const { setLoading } = useGlobalLoader();
  const { notify } = useToast();

  const router = useRouter();
  const [statusFilter, setStatusFilter] = useState<"current" | "history">("current");
  const [alphaFilter, setAlphaFilter] = useState("All");
  const [search, setSearch] = useState("");
  const [businessAreas, setBusinessAreas] = useState<string[]>([]);
  const [selectedBa, setSelectedBa] = useState<string>("");
  // New plans only where the caller can plan (RC11-3: viewers got the full form; Create 403'd).
  const { me, canPlanIn } = useMe();
  const canCreate = Boolean(me) && canPlanIn(selectedBa);
  // The header button needs planner rights in ANY area: the list holds only areas that already
  // have plans, so a planner of a new area could never create its first plan.
  const canCreateAny = Boolean(me?.roles.some((m) => canPlanIn(m.business_area)));
  const createTitle = canCreate ? undefined : `Creating plans needs a planner in ${selectedBa || "this business area"}.`;
  const [plans, setPlans] = useState<PlanRecord[]>([]);
  const [segmentFilter, setSegmentFilter] = useState<string>("All");
  const [typeFilter, setTypeFilter] = useState<string>("All");
  const [dimRegistry, setDimRegistry] = useState<DimensionDef[]>([]);
  const [dimFilterKey, setDimFilterKey] = useState<string>("");
  const [dimFilterVal, setDimFilterVal] = useState<string>("All");
  const [headcountSbas, setHeadcountSbas] = useState<string[]>([]);
  const [newPlanMsg, setNewPlanMsg] = useState("");

  const [summary, setSummary] = useState<WorkspaceSummary>({ plans: {}, business_areas: {} });
  const [stateFilter, setStateFilter] = useState<"all" | "short" | "pending">("all");
  const [planQuery, setPlanQuery] = useState("");
  const [view, setView] = useState<"board" | "list">("board");
  const [newPlanOpen, setNewPlanOpen] = useState(false);
  /** A create that would move the scope's current plan to History waits for confirmation. */
  const [demoteConfirm, setDemoteConfirm] = useState<{ conflicts: { id: number; plan_name: string; owner: string }[] } | null>(null);
  const [planForm, setPlanForm] = useState({ ...DEFAULT_NEW_PLAN });
  const [formOptions, setFormOptions] = useState<Required<HeadcountOptions>>({
    business_areas: [],
    sub_business_areas: [],
    channels: CHANNEL_OPTIONS,
    locations: [],
    sites: []
  });

  const loadBusinessAreas = useCallback(async () => {
    setLoading(true);
    try {
      const planRes = await apiGet<{ business_areas?: string[] }>(
        `/api/planning/business-areas?status=${apiStatus(statusFilter)}`
      );
      const list = [...(planRes.business_areas ?? [])].sort((a, b) => a.localeCompare(b));
      setBusinessAreas(list);
      setSelectedBa((prev) => (prev && list.includes(prev) ? prev : list[0] || ""));
    } catch (error: any) {
      notify("error", error?.message || "Could not load business areas.");
    } finally {
      setLoading(false);
    }
  }, [notify, setLoading, statusFilter]);

  useEffect(() => {
    void loadBusinessAreas();
  }, [loadBusinessAreas]);

  // Only the latest load may update the cards: a slower one for an older filter is ignored.
  const summaryRun = useRef(0);
  // The business area on screen is refreshed first, read again each round so a new selection
  // moves to the front (RC11-8: it waited for the whole tenant).
  const selectedBaRef = useRef(selectedBa);
  selectedBaRef.current = selectedBa;
  const [refreshFailed, setRefreshFailed] = useState(false);
  const loadSummary = useCallback(async () => {
    const run = ++summaryRun.current;
    setRefreshFailed(false);
    const read = async (): Promise<number[] | null> => {
      const res = await apiGet<WorkspaceSummary>(`/api/planning/workspace-summary?status=${apiStatus(statusFilter)}`);
      if (run !== summaryRun.current) return null;
      const plansById = res.plans ?? {};
      setSummary({ plans: plansById, business_areas: res.business_areas ?? {} });
      return staleFirst(plansById, selectedBaRef.current);
    };
    let stale: number[] | null;
    try {
      stale = await read();
    } catch {
      if (run === summaryRun.current) setSummary({ plans: {}, business_areas: {} });
      return;
    }
    // Cards calculated before their data or settings last changed show "updating" and are
    // recalculated in the background (RC9-11), 20 per request; each plan is tried once, until
    // none is left (no round cap: past 200 cards some were never refreshed, RC11-8).
    const tried = new Set<number>();
    while (stale) {
      if (run !== summaryRun.current) break;                       // a newer load took over (review on #129)
      const batch = stale.filter((id) => !tried.has(id)).slice(0, 20);
      if (!batch.length) break;
      batch.forEach((id) => tried.add(id));
      try {
        await apiPost("/api/planning/workspace-refresh", { plan_ids: batch });
        stale = await read();
      } catch {
        if (run === summaryRun.current) setRefreshFailed(true);   // said, with a Retry (RC11-8)
        break;
      }
    }
  }, [statusFilter]);

  useEffect(() => {
    void loadSummary();
  }, [loadSummary]);

  // A reply for an area or tab left since is dropped, and a failed load shows no plans: another
  // area's plans must never stand under this one's name.
  useEffect(() => {
    if (!selectedBa) return;
    let active = true;
    setLoading(true);
    apiGet<{ plans?: PlanRecord[] }>(`/api/planning/plan?ba=${encodeURIComponent(selectedBa)}&status=${apiStatus(statusFilter)}`)
      .then((res) => active && setPlans(res.plans ?? []))
      .catch((error: any) => {
        if (!active) return;
        setPlans([]);
        notify("error", error?.message || "Could not load plans.");
      })
      .finally(() => active && setLoading(false));
    return () => { active = false; setLoading(false); };
  }, [notify, selectedBa, setLoading, statusFilter]);

  useEffect(() => {
    if (!selectedBa) {
      setHeadcountSbas([]);
      return;
    }
    let active = true;
    apiGet<HeadcountOptions>(`/api/forecast/headcount/options?ba=${encodeURIComponent(selectedBa)}`)
      .then((res) => active && setHeadcountSbas(res.sub_business_areas ?? []))
      .catch(() => active && setHeadcountSbas([]));
    return () => { active = false; };
  }, [selectedBa]);

  const filteredAreas = useMemo(() => {
    let list = [...businessAreas];
    if (alphaFilter !== "All") {
      list = list.filter((ba) => ba.toUpperCase().startsWith(alphaFilter));
    }
    if (search.trim()) {
      const q = search.trim().toLowerCase();
      list = list.filter((ba) => ba.toLowerCase().includes(q));
    }
    return list;
  }, [alphaFilter, businessAreas, search]);

  useEffect(() => {
    if (!filteredAreas.length) {
      if (selectedBa) setSelectedBa("");
      return;
    }
    if (!selectedBa || !filteredAreas.includes(selectedBa)) {
      setSelectedBa(filteredAreas[0]);
    }
  }, [filteredAreas, selectedBa]);

  const loadDimRegistry = useCallback(async () => {
    try {
      const res = await apiGet<{ dimensions?: DimensionDef[] }>("/api/planning/dimensions");
      setDimRegistry(res.dimensions ?? []);
    } catch {
      setDimRegistry([]);
    }
  }, []);

  useEffect(() => {
    void loadDimRegistry();
  }, [loadDimRegistry]);

  const segmentOptions = useMemo(() => {
    const set = new Set<string>();
    plans.forEach((p) => {
      const seg = String(p.segment || "").trim();
      if (seg) set.add(seg);
    });
    return Array.from(set).sort((a, b) => a.localeCompare(b));
  }, [plans]);

  // Custom dimensions available to filter by (registry minus 'segment', which
  // has its own filter).
  const filterableDims = useMemo(
    () => dimRegistry.filter((d) => d.key !== "segment"),
    [dimRegistry]
  );

  const dimValueOptions = useMemo(() => {
    if (!dimFilterKey) return [] as string[];
    const set = new Set<string>();
    plans.forEach((p) => {
      const v = String((p.dimensions || {})[dimFilterKey] || "").trim();
      if (v) set.add(v);
    });
    return Array.from(set).sort((a, b) => a.localeCompare(b));
  }, [plans, dimFilterKey]);

  const sumOf = useCallback((p: PlanRecord): PlanSummary => summary.plans[String(p.id)] ?? {}, [summary]);
  // Short when ANY of the next weeks is short (a later surplus cannot cover it), not only
  // when the net average is negative (RB5-11).
  const isShort = useCallback((p: PlanRecord) => Boolean(sumOf(p).short), [sumOf]);
  const isPending = useCallback((p: PlanRecord) => sumOf(p).approval === "submitted", [sumOf]);

  const visiblePlans = useMemo(() => {
    const q = planQuery.trim().toLowerCase();
    return plans.filter((p) => {
      if (stateFilter === "short" && !isShort(p)) return false;
      if (stateFilter === "pending" && !isPending(p)) return false;
      if (q && ![p.plan_name, p.site, p.location, p.channel, p.sub_business_area, p.segment]
        .some((v) => String(v || "").toLowerCase().includes(q))) return false;
      if (typeFilter !== "All" && String(p.plan_type || "") !== typeFilter) return false;
      if (segmentFilter !== "All" && String(p.segment || "").trim() !== segmentFilter) return false;
      if (dimFilterKey && dimFilterVal !== "All") {
        if (String((p.dimensions || {})[dimFilterKey] || "").trim() !== dimFilterVal) return false;
      }
      return true;
    });
  }, [plans, typeFilter, segmentFilter, dimFilterKey, dimFilterVal, stateFilter, planQuery, isShort, isPending]);

  const kpis = useMemo(() => {
    const byChannel = new Map<string, number>();
    const sites = new Set<string>();
    let gap = 0;
    let gapPlans = 0;
    let alternatives = 0;
    let short = 0;
    const pending: PlanRecord[] = [];
    plans.forEach((p) => {
      const ch = channelLabel(p);
      byChannel.set(ch, (byChannel.get(ch) ?? 0) + 1);
      if (p.site?.trim()) sites.add(p.site.trim());
      if (isPending(p)) pending.push(p);
      // The gap totals the plans of record only (RC10-4): a Save-As alternative is another
      // version of the same scope, so adding it in counted that scope's gap twice.
      if (p.status !== "current") { if (p.status !== "history") alternatives += 1; return; }
      const g = sumOf(p).gap;
      if (typeof g === "number") { gap += g; gapPlans += 1; }
      if (isShort(p)) short += 1;
    });
    return {
      channels: [...byChannel.entries()].sort((a, b) => b[1] - a[1]).map(([c, n]) => `${n} ${c}`).join(" · "),
      sites: [...sites].sort(),
      gap: gapPlans ? gap : null,
      gapPlans,
      alternatives,
      short,
      pending
    };
  }, [plans, sumOf, isShort, isPending]);
  // The filter lists every short plan, so its chip counts them all; the gap tile only plans of record.
  const shortCount = plans.filter(isShort).length;

  const exportList = () => {
    const rows = visiblePlans.map((p) => ({
      "ID": p.id, "Plan": p.plan_name, "Sub business area": p.sub_business_area, "Channel": p.channel, "Site": p.site,
      "Location": p.location, "Type": p.plan_type, "Start": firstDay(p, p.start_week), "End": firstDay(p, p.end_week),
      "Approval": (APPROVAL_LABEL[sumOf(p).approval ?? "draft"] ?? [sumOf(p).approval])[0],
      "Next 4 wks FTE gap": typeof sumOf(p).gap === "number" ? Number(sumOf(p).gap!.toFixed(2)) : sumOf(p).gap, "Owner": p.owner, "Updated by": p.updated_by, "Updated at": p.updated_at
    }));
    downloadCsv(`${(selectedBa || "plans").replace(/[^\w-]+/g, "_")}_${statusFilter}_plans.csv`, rows);
  };

  // Plan-type filter is automatic: chips for the types that exist (hidden when there is only one).
  const planTypesPresent = useMemo(() => {
    const counts = new Map<string, number>();
    plans.forEach((p) => { const t = String(p.plan_type || ""); if (t) counts.set(t, (counts.get(t) ?? 0) + 1); });
    return [...counts.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  }, [plans]);
  useEffect(() => {
    if (typeFilter !== "All" && !planTypesPresent.some(([t]) => t === typeFilter)) setTypeFilter("All");
  }, [planTypesPresent, typeFilter]);
  // The same for segment and dimension value: their selects are hidden where no plan has one,
  // so a value kept from another area hid every plan with no control to undo it.
  useEffect(() => {
    if (segmentFilter !== "All" && !segmentOptions.includes(segmentFilter)) setSegmentFilter("All");
  }, [segmentFilter, segmentOptions]);
  useEffect(() => {
    if (dimFilterVal !== "All" && !dimValueOptions.includes(dimFilterVal)) setDimFilterVal("All");
  }, [dimFilterVal, dimValueOptions]);

  // Pages of 100 plans; the export holds every one. The board's pages run column by column.
  const orderedPlans = useMemo(() => {
    if (view !== "board") return visiblePlans;
    const place = (p: PlanRecord) => {
      const i = headcountSbas.map(sbaLabel).indexOf(sbaLabel(p.sub_business_area));
      return i < 0 ? headcountSbas.length : i;
    };
    const names = (p: PlanRecord) => [sbaLabel(p.sub_business_area), channelLabel(p), String(p.plan_name)].join("\u0000");
    return [...visiblePlans].sort((a, b) => place(a) - place(b) || names(a).localeCompare(names(b)));
  }, [headcountSbas, view, visiblePlans]);
  const { pageRows: shownPlans, pager: planPager } = usePages(orderedPlans,
    [selectedBa, statusFilter, typeFilter, segmentFilter, dimFilterKey, dimFilterVal, stateFilter, planQuery, view].join("|"));

  // Each plan sits in exactly one channel group (a multi-channel plan is grouped as
  // "Voice + Chat"), so a plan is never listed twice.
  const groupedKanban = useMemo(() => {
    const grouped: Record<string, Record<string, PlanRecord[]>> = {};
    shownPlans.forEach((plan) => {
      const sba = sbaLabel(plan.sub_business_area);
      const ch = channelLabel(plan);
      grouped[sba] = grouped[sba] || {};
      grouped[sba][ch] = grouped[sba][ch] || [];
      grouped[sba][ch].push(plan);
    });
    return grouped;
  }, [shownPlans]);

  // Sub-areas of the headcount hierarchy first, then any others the plans name.
  const sbaOrder = useMemo(() => {
    const order = [...new Set([...headcountSbas, ...visiblePlans.map((plan) => plan.sub_business_area)].map(sbaLabel))];
    return order.length ? order : ["Overall"];
  }, [headcountSbas, visiblePlans]);

  // For an area the headcount file does not know: the places other plans name.
  const knownLocations = useMemo(() =>
    [...new Set([...DEFAULT_LOCATIONS, ...plans.map((p) => String(p.location || "").trim()).filter(Boolean)])].sort((a, b) => a.localeCompare(b)),
  [plans]);

  /** Fill in the area's only sub-area for the person? With several they choose. Not once they chose one themselves, or chose none
   * (a plan for the whole business area), nor for "+" on a column, which already says which. */
  const prefillSba = useRef(true);
  // The same for the area's only location and site; an emptied one stays empty ("no site").
  const prefillPlace = useRef(true);
  const openNewPlan = (sba?: string) => {
    setNewPlanMsg("");
    prefillSba.current = sba === undefined;
    prefillPlace.current = true;
    setPlanForm({
      ...DEFAULT_NEW_PLAN,
      business_area: canPlanIn(selectedBa) ? selectedBa : "",
      sub_business_area: sba && sba !== "Overall" ? sba : ""
    });
    setNewPlanOpen(true);
  };

  const closeNewPlan = () => {
    setNewPlanOpen(false);
    setNewPlanMsg("");
  };

  const optionsRun = useRef(0);      // only the latest answer fills the form
  const refreshFormOptions = useCallback(async () => {
    const run = ++optionsRun.current;
    if (!newPlanOpen) return;
    const params = new URLSearchParams();
    if (planForm.business_area) params.set("ba", planForm.business_area);
    if (planForm.location) params.set("location", planForm.location);
    try {
      const res = await apiGet<HeadcountOptions>(
        `/api/forecast/headcount/options${params.toString() ? `?${params.toString()}` : ""}`
      );
      if (run !== optionsRun.current) return;
      const headcountBas = res.business_areas ?? [];
      const unionBas = [...new Set([...businessAreas, ...headcountBas])].sort((a, b) => a.localeCompare(b));
      const hasBa = Boolean(planForm.business_area);
      const nextSubBas = hasBa ? res.sub_business_areas ?? [] : [];
      const nextLocations =
        hasBa && (res.locations ?? []).length ? (res.locations ?? []) : knownLocations;
      const nextSites = hasBa ? res.sites ?? [] : [];
      setFormOptions((prev) => ({
        ...prev,
        business_areas: unionBas.length ? unionBas : prev.business_areas,
        sub_business_areas: nextSubBas,
        locations: nextLocations,
        sites: nextSites,
        channels: res.channels ?? CHANNEL_OPTIONS
      }));

      const prefill = prefillSba.current;
      const place = prefillPlace.current;
      if (hasBa) prefillPlace.current = false;
      setPlanForm((prev) => {
        const next = { ...prev };
        if (prev.business_area) {
          if (!nextSubBas.includes(next.sub_business_area)) {
            next.sub_business_area = (prefill && nextSubBas.length === 1 && nextSubBas[0]) || "";
          }
          if (!nextLocations.includes(next.location)) {
            next.location = (place && nextLocations.length === 1 && nextLocations[0]) || "";
          }
          if (!nextSites.includes(next.site)) {
            next.site = (place && nextSites.length === 1 && nextSites[0]) || "";
          }
        } else {
          next.sub_business_area = "";
          next.location = "";
          next.site = "";
        }
        return next;
      });
    } catch (error: any) {
      if (run === optionsRun.current) notify("error", error?.message || "Could not load headcount options.");
    }
  }, [businessAreas, knownLocations, newPlanOpen, notify, planForm.business_area, planForm.location]);

  useEffect(() => {
    void refreshFormOptions();
  }, [refreshFormOptions]);

  const createPlan = async (confirmDemote = false) => {
    setDemoteConfirm(null);
    if (!planForm.business_area || !planForm.plan_name || !planForm.start_week) {
      setNewPlanMsg("Business Area, Plan Name and Start Week are required.");
      return;
    }
    setLoading(true);
    try {
      const payload = {
        org: planForm.org,
        business_entity: planForm.business_entity,
        business_area: planForm.business_area,
        sub_business_area: planForm.sub_business_area,
        channel: planForm.channels,
        location: planForm.location,
        site: planForm.site,
        plan_name: planForm.plan_name,
        plan_type: planForm.plan_type,
        start_week: planForm.start_week,
        end_week: planForm.end_week,
        ft_weekly_hours: planForm.ft_weekly_hours,
        pt_weekly_hours: planForm.pt_weekly_hours,
        tags: [],
        is_current: planForm.is_current,
        status: planForm.is_current ? "current" : "draft",
        hierarchy_json: {
          business_area: planForm.business_area,
          sub_business_area: planForm.sub_business_area,
          channels: planForm.channels,
          location: planForm.location,
          site: planForm.site,
          fw_lower_options: planForm.fw_lower_options,
          upper_options: planForm.upper_options
        },
        ...(confirmDemote ? { confirm_demote: true } : {})
      };
      const res = await apiPost<{ id: number }>("/api/planning/plan", payload);
      notify("success", `Created plan '${planForm.plan_name}'`);
      setNewPlanOpen(false);
      router.push(`/plan/${res.id}`);   // open the one just made (RC-4)
    } catch (error: any) {
      if (error?.status === 409 && error?.detail?.code === "current_plan_exists") {
        // Ask before another person's current plan is moved to (locked) History.
        setDemoteConfirm({ conflicts: Array.isArray(error.detail.conflicts) ? error.detail.conflicts : [] });
        return;
      }
      const text = error?.message || "Could not create plan.";
      setNewPlanMsg(text);
      notify("error", text);
    } finally {
      setLoading(false);
    }
  };

  const renderCard = (plan: PlanRecord) => {
    const name = plan.plan_name?.trim() || "Untitled";
    const sm = sumOf(plan);
    const [apprLabel, apprTone] = APPROVAL_LABEL[sm.approval ?? "draft"] ?? [String(sm.approval), ""];
    const tl = timeline(plan);
    const owner = plan.owner || plan.updated_by || "";
    const dims = filterableDims
      .map((d) => ({ d, v: String((plan.dimensions || {})[d.key] || "").trim() }))
      .filter((x) => x.v);
    return (
      <article key={plan.id} className={`wsx-plan ${isShort(plan) ? "is-short" : ""}`}>
        <div className="wsx-plan-r1">
          <Link href={`/plan/${plan.id}`} className="wsx-plan-name">{name}</Link>
        </div>
        <div className="wsx-plan-meta">
          <Icon name="pin" size={12} /> {[plan.site, plan.location].filter((v) => v && v.trim()).join(" · ") || "Site not set"}
        </div>
        <div className="wsx-tags">
          {plan.plan_type ? (
            <span className={`wsx-tag ${plan.plan_type === "FTE Demand Based" ? "violet" : ""}`} title={plan.plan_type}>
              {TYPE_SHORT[plan.plan_type] ?? plan.plan_type}
            </span>
          ) : null}
          {stateChip(plan.status, [apprLabel, apprTone]).map(([label, chipTone]) => (
            <span key={label} className={`wsx-tag ${chipTone}`}>{label}</span>
          ))}
          {String(plan.segment || "").trim() ? <span className="wsx-tag" title="Segment">{plan.segment}</span> : null}
          {dims.map(({ d, v }) => <span key={d.key} className="wsx-tag" title={d.label}>{v}</span>)}
        </div>
        <div className="wsx-tl" title={`${shortDate(firstDay(plan, plan.start_week))} – ${shortDate(firstDay(plan, plan.end_week))}`}>
          <div className="wsx-bar"><i style={{ width: `${tl.pct}%` }} /></div>
          <div className="wsx-tl-lab"><span>{shortDate(firstDay(plan, plan.start_week))}</span><span>{tl.label}</span><span>{shortDate(firstDay(plan, plan.end_week))}</span></div>
        </div>
        <div className="wsx-foot">
          <span className="wsx-av" style={{ background: avatarColor(owner) }} title={owner ? `Owner: ${owner}` : undefined} aria-hidden="true">
            {initials(owner)}
          </span>
          <span className="wsx-upd">{plan.updated_at ? `Updated ${ago(plan.updated_at)}` : owner}</span>
          <span className="wsx-sp" />
          {typeof sm.gap === "number" ? (
            <span className="wsx-gap" title={"Average FTE over/under for the next 4 weeks"
              + (sm.weeks_short ? `; ${sm.weeks_short} of them short, the worst by ${fmtGap(sm.worst ?? 0)} FTE` : "")}>
              Gap <b className={sm.gap < 0 ? "neg" : "pos"}>{fmtGap(sm.gap)} FTE</b>
              {sm.stale ? (
                <span className="wsx-worst muted" title={sm.computed_at ? `Calculated ${ago(sm.computed_at)}; inputs changed since` : undefined}>
                  {sm.refreshable ? " · updating" : ` · calculated ${sm.computed_at ? ago(sm.computed_at) : "earlier"}`}
                </span>
              ) : null}
              {sm.weeks_short && typeof sm.worst === "number" ? (
                <span className="wsx-worst"> · {sm.weeks_short} wk short, worst <b className="neg">{fmtGap(sm.worst)}</b></span>
              ) : null}
            </span>
          ) : (
            <span className="wsx-gap muted" title="Open the plan to calculate it">Not calculated</span>
          )}
        </div>
      </article>
    );
  };

  const baStats = (ba: string) => summary.business_areas[ba];
  const lettersWithBa = new Set(businessAreas.map((ba) => ba[0]?.toUpperCase()));

  return (
    <AppShell crumbs="CAP-CONNECT / Planning Workspace">
      <div className="ws-root wsx">
        <header className="wsx-hero">
          <div>
            <h1>Planning Workspace</h1>
            <p>Every capacity plan by business area, sub-area and channel.</p>
          </div>
          <span className="wsx-sp" />
          <div className="seg-toggle" role="group" aria-label="Plan status">
            <button type="button" className={statusFilter === "current" ? "on" : ""} aria-pressed={statusFilter === "current"}
              onClick={() => setStatusFilter("current")} title="Current plans and their alternatives">Active</button>
            <button type="button" className={statusFilter === "history" ? "on" : ""} aria-pressed={statusFilter === "history"}
              onClick={() => setStatusFilter("history")}>History</button>
          </div>
          <button type="button" className="btn btn-primary" onClick={() => openNewPlan()} disabled={!canCreateAny}
            title={canCreateAny ? undefined : "Creating plans needs a planner role in a business area."}>+ New capacity plan</button>
        </header>

        <div className="wsx-layout">
          <aside className="card wsx-left" aria-label="Business areas">
            <input className="input" type="search" placeholder="Search business areas" aria-label="Search business areas"
              value={search} onChange={(event) => setSearch(event.target.value)} />
            <div className="wsx-az" role="group" aria-label="Filter business areas by first letter">
              {ALPHABET.map((letter) => (
                <button key={letter} type="button" aria-pressed={alphaFilter === letter}
                  className={`${alphaFilter === letter ? "on" : ""} ${letter === "All" || lettersWithBa.has(letter) ? "has" : ""}`}
                  onClick={() => setAlphaFilter(letter)}>
                  {letter}
                </button>
              ))}
            </div>
            <div className="wsx-cap">Business areas</div>
            {filteredAreas.length ? (
              <ul className="wsx-ba-list">
                {filteredAreas.map((ba) => {
                  const st = baStats(ba);
                  const attention = st && (st.short > 0 || st.pending > 0);
                  return (
                    <li key={ba}>
                      <button type="button" className={selectedBa === ba ? "on" : ""} aria-current={selectedBa === ba ? "true" : undefined}
                        onClick={() => setSelectedBa(ba)}>
                        <Icon name="briefcase" size={15} />
                        <span className="wsx-ba-nm">{ba}</span>
                        {attention ? (
                          <span className="wsx-dot" title={`${st.short} short of FTE, ${st.pending} awaiting approval`}>
                            <span className="sr-only">needs attention</span>
                          </span>
                        ) : null}
                        {st ? <span className="wsx-ct" aria-label={`${st.plans} plans`}>{st.plans}</span> : null}
                      </button>
                    </li>
                  );
                })}
              </ul>
            ) : (
              <div className="ws-card-empty">No business areas found.</div>
            )}
          </aside>

          <section className="card wsx-right" aria-label={selectedBa ? `Plans in ${selectedBa}` : "Plans"}>
            {selectedBa ? (
              <>
                <div className="wsx-bahead">
                  <Icon name="briefcase" size={18} />
                  <h2>{selectedBa}</h2>
                  <Link href={`/plan/ba/${encodeURIComponent(selectedBa)}`}>Open business-area roll-up →</Link>
                  <span className="wsx-sp" />
                  <button type="button" className="btn" onClick={exportList} disabled={!visiblePlans.length}>Export list</button>
                </div>

                <div className="wsx-kpis">
                  <div className="wsx-kpi">
                    <small>{statusFilter === "current" ? "Active plans" : "Plans in history"}</small>
                    <div>{plans.length}</div>
                    <em>{kpis.channels || "—"}</em>
                  </div>
                  <div className="wsx-kpi">
                    <small>Sites</small>
                    <div>{kpis.sites.length}</div>
                    <em title={kpis.sites.join(", ")}>{kpis.sites.join(", ") || "—"}</em>
                  </div>
                  <div className="wsx-kpi">
                    <small>Next 4 wks FTE gap</small>
                    <div className={kpis.gap === null ? "" : kpis.gap < 0 ? "neg" : "pos"}>{kpis.gap === null ? "—" : fmtGap(kpis.gap)}</div>
                    <em className={kpis.short ? "neg" : ""}>
                      {statusFilter === "history" ? "History plans are not totalled"
                        : kpis.gap === null ? "No plan of record calculated yet"
                        : kpis.short ? `${kpis.short} plan${kpis.short === 1 ? "" : "s"} of record short`
                        : `${kpis.gapPlans} plan${kpis.gapPlans === 1 ? "" : "s"} of record, none short`}
                      {statusFilter !== "history" && kpis.alternatives ? ` · ${kpis.alternatives} alternative${kpis.alternatives === 1 ? "" : "s"} not counted` : ""}
                    </em>
                  </div>
                  <div className="wsx-kpi">
                    <small>Awaiting approval</small>
                    <div>{kpis.pending.length}</div>
                    <em className={kpis.pending.length ? "amber" : ""}>
                      {kpis.pending.length ? kpis.pending.map((p) => p.plan_name).join(", ") : "Nothing waiting"}
                    </em>
                  </div>
                </div>

                <div className="wsx-tools">
                  {planTypesPresent.length > 1 ? (
                    <div className="wsx-chips" role="group" aria-label="Filter by plan type">
                      <span className="wsx-lbl">Type</span>
                      <button type="button" className="hub-chip" aria-pressed={typeFilter === "All"} onClick={() => setTypeFilter("All")}>
                        All {plans.length}
                      </button>
                      {planTypesPresent.map(([t, n]) => (
                        <button key={t} type="button" className="hub-chip" aria-pressed={typeFilter === t} onClick={() => setTypeFilter(t)}>
                          {TYPE_SHORT[t] ?? t} {n}
                        </button>
                      ))}
                    </div>
                  ) : null}
                  <div className="wsx-chips" role="group" aria-label="Filter by status">
                    <span className="wsx-lbl">Status</span>
                    <button type="button" className="hub-chip" aria-pressed={stateFilter === "all"} onClick={() => setStateFilter("all")}>All</button>
                    <button type="button" className="hub-chip" aria-pressed={stateFilter === "short"} onClick={() => setStateFilter("short")}>
                      Short of FTE {shortCount}
                    </button>
                    <button type="button" className="hub-chip" aria-pressed={stateFilter === "pending"} onClick={() => setStateFilter("pending")}>
                      Pending approval {kpis.pending.length}
                    </button>
                  </div>
                  {segmentOptions.length ? (
                    <select className="input ws-segment-filter" value={segmentFilter} onChange={(e) => setSegmentFilter(e.target.value)}
                      aria-label="Filter by segment">
                      <option value="All">All segments</option>
                      {segmentOptions.map((seg) => <option key={seg} value={seg}>{seg}</option>)}
                    </select>
                  ) : null}
                  {filterableDims.length ? (
                    <select className="input ws-segment-filter" value={dimFilterKey}
                      onChange={(e) => { setDimFilterKey(e.target.value); setDimFilterVal("All"); }} aria-label="Filter by dimension">
                      <option value="">No dimension</option>
                      {filterableDims.map((d) => <option key={d.key} value={d.key}>{d.label}</option>)}
                    </select>
                  ) : null}
                  {dimFilterKey && dimValueOptions.length ? (
                    <select className="input ws-segment-filter" value={dimFilterVal} onChange={(e) => setDimFilterVal(e.target.value)}
                      aria-label="Filter by dimension value">
                      <option value="All">All values</option>
                      {dimValueOptions.map((v) => <option key={v} value={v}>{v}</option>)}
                    </select>
                  ) : null}
                  <span className="wsx-sp" />
                  <input className="input wsx-find" type="search" placeholder="Find a plan" aria-label="Find a plan"
                    value={planQuery} onChange={(e) => setPlanQuery(e.target.value)} />
                  <div className="seg-toggle" role="group" aria-label="Layout">
                    <button type="button" className={view === "board" ? "on" : ""} aria-pressed={view === "board"} onClick={() => setView("board")}>Board</button>
                    <button type="button" className={view === "list" ? "on" : ""} aria-pressed={view === "list"} onClick={() => setView("list")}>List</button>
                  </div>
                </div>
                {refreshFailed ? (
                  <p className="plan-hiring-warn" role="alert">
                    Some cards could not be updated.{" "}
                    <button type="button" className="btn btn-light btn-sm" onClick={() => void loadSummary()}>Retry</button>
                  </p>
                ) : null}

                {view === "board" ? (
                  <div className="wsx-board">
                    {sbaOrder.map((sba) => {
                      const channels = groupedKanban[sba] || {};
                      const channelKeys = Object.keys(channels).sort((a, b) => a.localeCompare(b));
                      const count = channelKeys.reduce((n, ch) => n + channels[ch].length, 0);
                      return (
                        <div key={sba} className="wsx-col">
                          <div className="wsx-colh">
                            <h3>{sba || "Overall"}</h3>
                            <span>{count} plan{count === 1 ? "" : "s"}</span>
                            <span className="wsx-sp" />
                            <button type="button" className="wsx-add" aria-label={`New plan in ${sba}`} title={createTitle ?? `New plan in ${sba}`}
                              onClick={() => openNewPlan(sba)} disabled={!canCreate}>+</button>
                          </div>
                          {channelKeys.length ? (
                            channelKeys.map((ch) => (
                              <div key={ch} className="wsx-ch-group">
                                <div className="wsx-ch">
                                  <span className="wsx-ci"><Icon name={channelIconName(ch.split(" + ")[0])} size={12} /></span>
                                  {ch} <em>{channels[ch].length}</em>
                                </div>
                                {channels[ch]
                                  .slice()
                                  .sort((a, b) => String(a.plan_name).localeCompare(String(b.plan_name)))
                                  .map(renderCard)}
                              </div>
                            ))
                          ) : (
                            <div className="wsx-empty">
                              {plans.length && visiblePlans.length !== plans.length
                                ? "No plans here match the filters."
                                : visiblePlans.some((p) => sbaLabel(p.sub_business_area) === sba) ? "Its plans are on another page."
                                : statusFilter === "history" ? "No history plans here." : "No plan here yet."}
                              <button type="button" className="btn btn-link" onClick={() => openNewPlan(sba)} disabled={!canCreate} title={createTitle}>+ Create a plan here</button>
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <div className="wsx-list-wrap">
                    <table className="table wsx-list">
                      <thead>
                        <tr>
                          <th scope="col">Plan</th><th scope="col">Sub-area</th><th scope="col">Channel</th><th scope="col">Site</th>
                          <th scope="col">Type</th><th scope="col">Approval</th><th scope="col">Timeline</th>
                          <th scope="col" className="num">Next 4 wks gap</th><th scope="col">Updated</th>
                        </tr>
                      </thead>
                      <tbody>
                        {shownPlans.map((p) => {
                          const sm = sumOf(p);
                          const [al, at] = APPROVAL_LABEL[sm.approval ?? "draft"] ?? [String(sm.approval), ""];
                          return (
                            <tr key={p.id}>
                              <th scope="row"><Link href={`/plan/${p.id}`}>{p.plan_name || "Untitled"}</Link></th>
                              <td>{p.sub_business_area || "Overall"}</td>
                              <td>{channelLabel(p)}</td>
                              <td>{[p.site, p.location].filter(Boolean).join(" · ")}</td>
                              <td>{TYPE_SHORT[p.plan_type || ""] ?? p.plan_type}</td>
                              <td>{stateChip(p.status, [al, at]).map(([label, chipTone]) => (
                                <span key={label} className={`wsx-tag ${chipTone}`}>{label}</span>
                              ))}</td>
                              <td>{shortDate(firstDay(p, p.start_week))} – {shortDate(firstDay(p, p.end_week))} <small className="forecast-muted">({timeline(p).label})</small></td>
                              <td className={`num ${typeof sm.gap === "number" ? (sm.gap < 0 ? "neg" : "pos") : ""}`}>
                                {typeof sm.gap === "number" ? fmtGap(sm.gap) : "—"}
                              </td>
                              <td>{ago(p.updated_at)}{p.updated_by ? ` · ${p.updated_by}` : ""}</td>
                            </tr>
                          );
                        })}
                        {!visiblePlans.length ? <tr><td colSpan={9} className="forecast-muted">No plans match the filters.</td></tr> : null}
                      </tbody>
                    </table>
                  </div>
                )}
                {planPager}
              </>
            ) : (
              <div className="ws-card-empty">Choose a business area, or create the first capacity plan.</div>
            )}
          </section>
        </div>

        {newPlanOpen ? (
          <Modal className="ws-modal" onClose={closeNewPlan}>
              <div className="ws-modal-header">
                <h3>Add New Plan</h3>
                <button type="button" className="btn-close" aria-label="Close" onClick={closeNewPlan}>
                  <Icon name="close" size={14} />
                </button>
              </div>
              <div className="ws-modal-body">
                <div className="ws-form-grid">
                  <div>
                    <label className="label" htmlFor="new-plan-organizations">Organizations</label>
                    <input id="new-plan-organizations"
                      className="input"
                      value={planForm.org}
                      onChange={(event) => setPlanForm((prev) => ({ ...prev, org: event.target.value }))}
                    />
                  </div>
                  <div>
                    <label className="label" htmlFor="new-plan-business-entity">Business Entity</label>
                    <input id="new-plan-business-entity"
                      className="input"
                      value={planForm.business_entity}
                      onChange={(event) => setPlanForm((prev) => ({ ...prev, business_entity: event.target.value }))}
                    />
                  </div>
                  <div>
                    <label className="label" htmlFor="new-plan-verticals-business-area">Verticals (Business Area)</label>
                    <select id="new-plan-verticals-business-area"
                      className="select"
                      value={planForm.business_area}
                      onChange={(event) => {
                        prefillSba.current = true;
                        prefillPlace.current = true;
                        setPlanForm((prev) => ({
                          ...prev,
                          business_area: event.target.value,
                          sub_business_area: "",
                          site: ""
                        }));
                      }}
                    >
                      <option value="">Select Business Area</option>
                      {formOptions.business_areas.filter(canPlanIn).map((ba) => (
                        <option key={ba} value={ba}>
                          {ba}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="label" htmlFor="new-plan-sub-business-area">Sub Business Area</label>
                    <select id="new-plan-sub-business-area"
                      className="select"
                      value={planForm.sub_business_area}
                      onChange={(event) => {
                        prefillSba.current = false;
                        setPlanForm((prev) => ({ ...prev, sub_business_area: event.target.value }));
                      }}
                    >
                      <option value="">Select Sub Business Area</option>
                      {formOptions.sub_business_areas.map((sba) => (
                        <option key={sba} value={sba}>
                          {sba}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="label" htmlFor="new-plan-plan-name">Plan Name</label>
                    <input id="new-plan-plan-name"
                      className="input"
                      value={planForm.plan_name}
                      onChange={(event) => setPlanForm((prev) => ({ ...prev, plan_name: event.target.value }))}
                    />
                  </div>
                  <div>
                    <label className="label" htmlFor="new-plan-plan-type">Plan Type</label>
                    <select id="new-plan-plan-type"
                      className="select"
                      value={planForm.plan_type}
                      onChange={(event) => setPlanForm((prev) => ({ ...prev, plan_type: event.target.value }))}
                    >
                      <option value="">Select Plan Type</option>
                      {PLAN_TYPES.map((planType) => (
                        <option key={planType} value={planType}>
                          {planType}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <span className="label">Channels</span>
                    <MultiSelect
                      label="Channels"
                      options={formOptions.channels.map((val) => ({ label: val, value: val }))}
                      values={planForm.channels}
                      onChange={(next) => setPlanForm((prev) => ({ ...prev, channels: next }))}
                      placeholder="Select channels"
                    />
                  </div>
                  <div>
                    <label className="label" htmlFor="new-plan-location">Location</label>
                    <select id="new-plan-location"
                      className="select"
                      value={planForm.location}
                      onChange={(event) => setPlanForm((prev) => ({ ...prev, location: event.target.value, site: "" }))}
                    >
                      <option value="">Select Location</option>
                      {formOptions.locations.map((loc) => (
                        <option key={loc} value={loc}>
                          {loc}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="label" htmlFor="new-plan-site">Site</label>
                    <select id="new-plan-site"
                      className="select"
                      value={planForm.site}
                      onChange={(event) => setPlanForm((prev) => ({ ...prev, site: event.target.value }))}
                    >
                      <option value="">Select Site</option>
                      {formOptions.sites.map((site) => (
                        <option key={site} value={site}>
                          {site}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="label" htmlFor="new-plan-start-week">Start Week</label>
                    <input id="new-plan-start-week"
                      className="input"
                      type="date"
                      value={planForm.start_week}
                      onChange={(event) => setPlanForm((prev) => ({ ...prev, start_week: event.target.value }))}
                    />
                  </div>
                  <div>
                    <label className="label" htmlFor="new-plan-end-week">End Week</label>
                    <input id="new-plan-end-week"
                      className="input"
                      type="date"
                      value={planForm.end_week}
                      onChange={(event) => setPlanForm((prev) => ({ ...prev, end_week: event.target.value }))}
                    />
                  </div>
                  <div>
                    <label className="label" htmlFor="new-plan-full-time-weekly-hours">Full-time Weekly Hours</label>
                    <input id="new-plan-full-time-weekly-hours"
                      className="input"
                      type="number"
                      min={0.5}
                      max={80}
                      step={0.5}
                      value={planForm.ft_weekly_hours}
                      onChange={(event) =>
                        setPlanForm((prev) => ({ ...prev, ft_weekly_hours: Number(event.target.value) }))
                      }
                    />
                  </div>
                  <div>
                    <label className="label" htmlFor="new-plan-part-time-weekly-hours">Part-time Weekly Hours</label>
                    <input id="new-plan-part-time-weekly-hours"
                      className="input"
                      type="number"
                      min={0.5}
                      max={80}
                      step={0.5}
                      value={planForm.pt_weekly_hours}
                      onChange={(event) =>
                        setPlanForm((prev) => ({ ...prev, pt_weekly_hours: Number(event.target.value) }))
                      }
                    />
                  </div>
                  <div>
                    <span className="label">Upper Grid: Include</span>
                    <MultiSelect
                      label="Upper Grid: Include"
                      options={[{ label: "FTE Required @ Queue", value: "req_queue" }]}
                      values={planForm.upper_options}
                      onChange={(next) => setPlanForm((prev) => ({ ...prev, upper_options: next }))}
                      placeholder="Select additional upper metrics"
                    />
                  </div>
                  <div>
                    <span className="label">Lower Grid: Include</span>
                    <MultiSelect
                      label="Lower Grid: Include"
                      options={[
                        { label: "Backlog (Items)", value: "backlog" },
                        { label: "Queue (Items)", value: "queue" }
                      ]}
                      values={planForm.fw_lower_options}
                      onChange={(next) => setPlanForm((prev) => ({ ...prev, fw_lower_options: next }))}
                      placeholder="Select FW rows to include"
                    />
                  </div>
                  <div className="ws-checkbox-row">
                    <label className="ws-checkbox">
                      <input
                        type="checkbox"
                        checked={planForm.is_current}
                        onChange={(event) => setPlanForm((prev) => ({ ...prev, is_current: event.target.checked }))}
                      />
                      <span>Is Current Plan?</span>
                    </label>
                  </div>
                </div>
                {newPlanMsg ? <div className="ws-error">{newPlanMsg}</div> : null}
              </div>
              <div className="ws-modal-footer">
                <button type="button" className="btn btn-primary" onClick={() => void createPlan()}>
                  Create Plan
                </button>
                <button type="button" className="btn" onClick={closeNewPlan}>
                  Cancel
                </button>
              </div>
          </Modal>
        ) : null}

        {demoteConfirm ? (
          <Modal className="ws-modal ws-modal-sm" labelledBy="demote-confirm-title" onClose={() => setDemoteConfirm(null)}>
              <div className="ws-modal-header">
                <h3 id="demote-confirm-title">Replace the current plan?</h3>
              </div>
              <div className="ws-modal-body">
                {demoteConfirm.conflicts.map((c) => (
                  <div key={c.id} className="ws-delete-label">
                    {`"${c.plan_name}" by ${c.owner || "another user"} will move to History.`}
                  </div>
                ))}
                <div className="text-muted">
                  A scope has one current plan. History plans are locked and can no longer be edited.
                </div>
              </div>
              <div className="ws-modal-footer">
                <button type="button" className="btn btn-primary" onClick={() => void createPlan(true)}>
                  Make this plan current
                </button>
                <button type="button" className="btn" onClick={() => setDemoteConfirm(null)} data-autofocus>
                  Cancel
                </button>
              </div>
          </Modal>
        ) : null}

      </div>
    </AppShell>
  );
}
