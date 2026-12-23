"use client";

import { staleFirst } from "../../lib/workspace-refresh";
import { APPROVAL_LABEL } from "../../lib/approval";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import AppShell from "../_components/AppShell";
import Icon, { channelIconName } from "../_components/Icon";
import Modal from "../_components/Modal";
import MultiSelect from "../_components/MultiSelect";
import { useGlobalLoader } from "../_components/GlobalLoader";
import { useToast } from "../_components/ToastProvider";
import { apiGet, apiPost } from "../../lib/api";
import { csvField } from "../../lib/csv";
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
function timeline(start?: string, end?: string) {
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
  order?: number;
  values?: string[];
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
  "back office": "Backoffice",
  "back-office": "Backoffice",
  backoffice: "Backoffice",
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
  org: process.env.NEXT_PUBLIC_ORG_NAME || "Barclays",
  business_entity: process.env.NEXT_PUBLIC_ORG_NAME || "Barclays",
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

const ADMIN_DELETE_ENABLED = false;

function channelLabel(plan: { channel?: string }) {
  const list = [...new Set((plan.channel || "").split(",").map((c) => c.trim()).filter(Boolean).map(displayChannel))];
  return list.length ? list.join(" + ") : "Unspecified";
}

function displayChannel(label: string) {
  const c = canonicalChannel(label);
  return c === "Backoffice" ? "Back Office" : c;
}

function canonicalChannel(label?: string) {
  if (!label) return "Backoffice";
  const key = label.trim().toLowerCase();
  return CHAN_ALIASES[key] || label.trim().replace(/\b\w/g, (m) => m.toUpperCase());
}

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
  const createTitle = canCreate ? undefined : `Creating plans needs a planner in ${selectedBa || "this business area"}.`;
  const [plans, setPlans] = useState<PlanRecord[]>([]);
  const [segmentFilter, setSegmentFilter] = useState<string>("All");
  const [typeFilter, setTypeFilter] = useState<string>("All");
  const [dimRegistry, setDimRegistry] = useState<DimensionDef[]>([]);
  const [dimFilterKey, setDimFilterKey] = useState<string>("");
  const [dimFilterVal, setDimFilterVal] = useState<string>("All");
  const [headcountSbas, setHeadcountSbas] = useState<string[]>([]);
  const [message, setMessage] = useState("");
  const [newPlanMsg, setNewPlanMsg] = useState("");

  const [summary, setSummary] = useState<WorkspaceSummary>({ plans: {}, business_areas: {} });
  const [stateFilter, setStateFilter] = useState<"all" | "short" | "pending">("all");
  const [planQuery, setPlanQuery] = useState("");
  const [view, setView] = useState<"board" | "list">("board");
  const [newPlanOpen, setNewPlanOpen] = useState(false);
  const [deletePlanId, setDeletePlanId] = useState<number | null>(null);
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

  const loadPlans = useCallback(
    async (ba: string, statusOverride?: "current" | "history") => {
      if (!ba) {
        setPlans([]);
        return;
      }
      setLoading(true);
      try {
        const statusParam = statusOverride ?? statusFilter;
        const res = await apiGet<{ plans?: PlanRecord[] }>(
          `/api/planning/plan?ba=${encodeURIComponent(ba)}&status=${apiStatus(statusParam)}`
        );
        setPlans(res.plans ?? []);
      } catch (error: any) {
        notify("error", error?.message || "Could not load plans.");
      } finally {
        setLoading(false);
      }
    },
    [notify, setLoading, statusFilter]
  );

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

  useEffect(() => {
    if (!selectedBa) return;
    void loadPlans(selectedBa);
  }, [loadPlans, selectedBa]);

  const loadHeadcountSbas = useCallback(async (ba: string) => {
    if (!ba) {
      setHeadcountSbas([]);
      return;
    }
    try {
      const res = await apiGet<HeadcountOptions>(`/api/forecast/headcount/options?ba=${encodeURIComponent(ba)}`);
      setHeadcountSbas(res.sub_business_areas ?? []);
    } catch {
      setHeadcountSbas([]);
    }
  }, []);

  useEffect(() => {
    void loadHeadcountSbas(selectedBa);
  }, [loadHeadcountSbas, selectedBa]);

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
  // has its own filter) that actually appear on the loaded plans.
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
  // when the net average is negative (RB5-11). Older summaries without "short" use the average.
  const isShort = useCallback((p: PlanRecord) => {
    const sm = sumOf(p);
    if (typeof sm.short === "boolean") return sm.short;
    return typeof sm.gap === "number" && sm.gap < 0;
  }, [sumOf]);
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
    const short: PlanRecord[] = [];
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
      if (isShort(p)) short.push(p);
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

  const exportList = () => {
    const head = ["ID", "Plan", "Sub business area", "Channel", "Site", "Location", "Type", "Start", "End", "Approval",
      "Next 4 wks FTE gap", "Owner", "Updated by", "Updated at"];
    const rows = visiblePlans.map((p) => [p.id, p.plan_name, p.sub_business_area, p.channel, p.site, p.location, p.plan_type,
      p.start_week, p.end_week, (APPROVAL_LABEL[sumOf(p).approval ?? "draft"] ?? [sumOf(p).approval])[0], sumOf(p).gap ?? "",
      p.owner, p.updated_by, p.updated_at]);
    const csv = [head, ...rows].map((r) => r.map(csvField).join(",")).join("\n");
    const url = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `${(selectedBa || "plans").replace(/[^\w-]+/g, "_")}_${statusFilter}_plans.csv`;
    a.click();
    URL.revokeObjectURL(url);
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


  // Each plan sits in exactly one channel group (a multi-channel plan is grouped as
  // "Voice + Chat"), so a plan is never listed twice.
  const groupedKanban = useMemo(() => {
    const grouped: Record<string, Record<string, PlanRecord[]>> = {};
    visiblePlans.forEach((plan) => {
      const sba = (plan.sub_business_area || "Overall").trim() || "Overall";
      const ch = channelLabel(plan);
      grouped[sba] = grouped[sba] || {};
      grouped[sba][ch] = grouped[sba][ch] || [];
      grouped[sba][ch].push(plan);
    });
    return grouped;
  }, [visiblePlans]);

  const sbaOrder = useMemo(() => {
    const order: string[] = [];
    const seen = new Set<string>();
    headcountSbas.forEach((sba) => {
      const label = (sba || "").trim() || "Overall";
      if (!seen.has(label)) {
        seen.add(label);
        order.push(label);
      }
    });
    const planSeen = new Set<string>();
    const planOrder: string[] = [];
    visiblePlans.forEach((plan) => {
      const sba = (plan.sub_business_area || "Overall").trim() || "Overall";
      if (!planSeen.has(sba)) {
        planSeen.add(sba);
        planOrder.push(sba);
      }
    });
    planOrder.forEach((sba) => {
      if (!seen.has(sba)) {
        seen.add(sba);
        order.push(sba);
      }
    });
    return order.length ? order : ["Overall"];
  }, [headcountSbas, visiblePlans]);

  const openNewPlan = (sba?: string) => {
    setMessage("");
    setNewPlanMsg("");
    setPlanForm((prev) => ({
      ...DEFAULT_NEW_PLAN,
      business_area: selectedBa || prev.business_area,
      sub_business_area: sba && sba !== "Overall" ? sba : ""
    }));
    setNewPlanOpen(true);
  };

  const closeNewPlan = () => {
    setNewPlanOpen(false);
    setNewPlanMsg("");
  };

  const refreshFormOptions = useCallback(async () => {
    if (!newPlanOpen) return;
    const params = new URLSearchParams();
    if (planForm.business_area) params.set("ba", planForm.business_area);
    if (planForm.location) params.set("location", planForm.location);
    try {
      const res = await apiGet<HeadcountOptions>(
        `/api/forecast/headcount/options${params.toString() ? `?${params.toString()}` : ""}`
      );
      const headcountBas = res.business_areas ?? [];
      const unionBas = [...new Set([...businessAreas, ...headcountBas])].sort((a, b) => a.localeCompare(b));
      const hasBa = Boolean(planForm.business_area);
      const nextSubBas = hasBa ? res.sub_business_areas ?? [] : [];
      const nextLocations =
        hasBa && (res.locations ?? []).length ? (res.locations ?? []) : DEFAULT_LOCATIONS;
      const nextSites = hasBa ? res.sites ?? [] : [];
      setFormOptions((prev) => ({
        ...prev,
        business_areas: unionBas.length ? unionBas : prev.business_areas,
        sub_business_areas: nextSubBas,
        locations: nextLocations,
        sites: nextSites,
        channels: res.channels ?? CHANNEL_OPTIONS
      }));

      setPlanForm((prev) => {
        const next = { ...prev };
        if (prev.business_area) {
          if (!next.sub_business_area || !nextSubBas.includes(next.sub_business_area)) {
            next.sub_business_area = nextSubBas[0] || "";
          }
          if (!next.location || !nextLocations.includes(next.location)) {
            next.location = nextLocations[0] || "";
          }
          if (!next.site || !nextSites.includes(next.site)) {
            next.site = nextSites[0] || "";
          }
        } else {
          next.sub_business_area = "";
          next.location = "";
          next.site = "";
        }
        return next;
      });
    } catch (error: any) {
      notify("error", error?.message || "Could not load headcount options.");
    }
  }, [businessAreas, newPlanOpen, notify, planForm.business_area, planForm.location]);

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
      const res = await apiPost<{ id?: number }>("/api/planning/plan", payload);
      notify("success", `Created plan '${planForm.plan_name}'`);
      setMessage(`Created plan '${planForm.plan_name}' (ID ${res.id ?? "—"})`);
      setNewPlanOpen(false);
      // New plans (current or draft) are Active; open the one just made (RC-4).
      setStatusFilter("current");
      setSelectedBa(planForm.business_area);
      setAlphaFilter("All");
      setSearch("");
      if (res.id) {
        router.push(`/plan/${res.id}`);
        return;
      }
      await loadBusinessAreas();
      await loadPlans(planForm.business_area, "current");
      void loadSummary();
    } catch (error: any) {
      if (error?.status === 409 && error?.detail?.code === "current_plan_exists") {
        // Ask before another person's current plan is moved to (locked) History.
        setDemoteConfirm({ conflicts: Array.isArray(error.detail.conflicts) ? error.detail.conflicts : [] });
        return;
      }
      const errMsg = String(error?.message || "");
      const friendly = errMsg.includes("(409)") ? "That plan already exists for this scope." : errMsg;
      setNewPlanMsg(friendly || "Could not create plan.");
      notify("error", friendly || "Could not create plan.");
    } finally {
      setLoading(false);
    }
  };

  const confirmDelete = async () => {
    if (!deletePlanId) return;
    setLoading(true);
    try {
      await apiPost("/api/planning/plan/delete", { plan_id: deletePlanId });
      notify("success", "Plan deleted.");
      setDeletePlanId(null);
      await loadBusinessAreas();
      if (selectedBa) {
        await loadPlans(selectedBa);
      }
    } catch (error: any) {
      notify("error", error?.message || "Could not delete plan.");
    } finally {
      setLoading(false);
    }
  };

  const renderCard = (plan: PlanRecord) => {
    const name = plan.plan_name?.trim() || "Untitled";
    const sm = sumOf(plan);
    const [apprLabel, apprTone] = APPROVAL_LABEL[sm.approval ?? "draft"] ?? [String(sm.approval), ""];
    const tl = timeline(plan.start_week, plan.end_week);
    const owner = plan.owner || plan.updated_by || "";
    const dims = filterableDims
      .map((d) => ({ d, v: String((plan.dimensions || {})[d.key] || "").trim() }))
      .filter((x) => x.v);
    return (
      <article key={plan.id} className={`wsx-plan ${isShort(plan) ? "is-short" : ""}`}>
        <div className="wsx-plan-r1">
          <Link href={`/plan/${plan.id}`} className="wsx-plan-name">{name}</Link>
          {ADMIN_DELETE_ENABLED ? (
            <button type="button" className="ws-del-btn" aria-label={`Delete ${name}`} onClick={() => setDeletePlanId(plan.id)}>
              <Icon name="trash" size={14} />
            </button>
          ) : null}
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
        <div className="wsx-tl" title={`${shortDate(plan.start_week)} – ${shortDate(plan.end_week)}`}>
          <div className="wsx-bar"><i style={{ width: `${tl.pct}%` }} /></div>
          <div className="wsx-tl-lab"><span>{shortDate(plan.start_week)}</span><span>{tl.label}</span><span>{shortDate(plan.end_week)}</span></div>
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
              onClick={() => setStatusFilter("current")} title="Current plans and drafts">Active</button>
            <button type="button" className={statusFilter === "history" ? "on" : ""} aria-pressed={statusFilter === "history"}
              onClick={() => setStatusFilter("history")}>History</button>
          </div>
          <button type="button" className="btn btn-primary" onClick={() => openNewPlan()} disabled={!canCreate} title={createTitle}>+ New capacity plan</button>
        </header>
        {message ? <div className="ws-message" role="status">{message}</div> : null}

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
                    <em className={kpis.short.length ? "neg" : ""}>
                      {statusFilter === "history" ? "History plans are not totalled"
                        : kpis.gap === null ? "No plan of record calculated yet"
                        : kpis.short.length ? `${kpis.short.length} plan${kpis.short.length === 1 ? "" : "s"} of record short`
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
                      Short of FTE {kpis.short.length}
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
                                : `Headcount is loaded for ${sba} but there is no plan yet.`}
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
                        {visiblePlans.map((p) => {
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
                              <td>{shortDate(p.start_week)} – {shortDate(p.end_week)} <small className="forecast-muted">({timeline(p.start_week, p.end_week).label})</small></td>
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
                    <label className="label">Organizations</label>
                    <input
                      className="input"
                      value={planForm.org}
                      onChange={(event) => setPlanForm((prev) => ({ ...prev, org: event.target.value }))}
                    />
                  </div>
                  <div>
                    <label className="label">Business Entity</label>
                    <input
                      className="input"
                      value={planForm.business_entity}
                      onChange={(event) => setPlanForm((prev) => ({ ...prev, business_entity: event.target.value }))}
                    />
                  </div>
                  <div>
                    <label className="label">Verticals (Business Area)</label>
                    <select
                      className="select"
                      value={planForm.business_area}
                      onChange={(event) =>
                        setPlanForm((prev) => ({
                          ...prev,
                          business_area: event.target.value,
                          sub_business_area: "",
                          site: ""
                        }))
                      }
                    >
                      <option value="">Select Business Area</option>
                      {formOptions.business_areas.map((ba) => (
                        <option key={ba} value={ba}>
                          {ba}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="label">Sub Business Area</label>
                    <select
                      className="select"
                      value={planForm.sub_business_area}
                      onChange={(event) => setPlanForm((prev) => ({ ...prev, sub_business_area: event.target.value }))}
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
                    <label className="label">Plan Name</label>
                    <input
                      className="input"
                      value={planForm.plan_name}
                      onChange={(event) => setPlanForm((prev) => ({ ...prev, plan_name: event.target.value }))}
                    />
                  </div>
                  <div>
                    <label className="label">Plan Type</label>
                    <select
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
                    <label className="label">Channels</label>
                    <MultiSelect
                      options={formOptions.channels.map((val) => ({ label: val, value: val }))}
                      values={planForm.channels}
                      onChange={(next) => setPlanForm((prev) => ({ ...prev, channels: next }))}
                      placeholder="Select channels"
                    />
                  </div>
                  <div>
                    <label className="label">Location</label>
                    <select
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
                    <label className="label">Site</label>
                    <select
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
                    <label className="label">Start Week</label>
                    <input
                      className="input"
                      type="date"
                      value={planForm.start_week}
                      onChange={(event) => setPlanForm((prev) => ({ ...prev, start_week: event.target.value }))}
                    />
                  </div>
                  <div>
                    <label className="label">End Week</label>
                    <input
                      className="input"
                      type="date"
                      value={planForm.end_week}
                      onChange={(event) => setPlanForm((prev) => ({ ...prev, end_week: event.target.value }))}
                    />
                  </div>
                  <div>
                    <label className="label">Full-time Weekly Hours</label>
                    <input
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
                    <label className="label">Part-time Weekly Hours</label>
                    <input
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
                    <label className="label">Upper Grid: Include</label>
                    <MultiSelect
                      options={[{ label: "FTE Required @ Queue", value: "req_queue" }]}
                      values={planForm.upper_options}
                      onChange={(next) => setPlanForm((prev) => ({ ...prev, upper_options: next }))}
                      placeholder="Select additional upper metrics"
                    />
                  </div>
                  <div>
                    <label className="label">Lower Grid: Include</label>
                    <MultiSelect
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

        {deletePlanId ? (
          <Modal className="ws-modal ws-modal-sm" onClose={() => setDeletePlanId(null)}>
              <div className="ws-modal-header">
                <h3>Delete capacity plan?</h3>
              </div>
              <div className="ws-modal-body">
                <div className="text-muted">This will remove the selected capacity plan.</div>
                <div className="ws-delete-label">Plan ID: {deletePlanId}</div>
              </div>
              <div className="ws-modal-footer">
                <button type="button" className="btn btn-danger" onClick={confirmDelete}>
                  Delete
                </button>
                <button type="button" className="btn" onClick={() => setDeletePlanId(null)} data-autofocus>
                  Cancel
                </button>
              </div>
          </Modal>
        ) : null}


      </div>
    </AppShell>
  );
}
