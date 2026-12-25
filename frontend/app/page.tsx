"use client";

import {
  ATTRITION_ROWS, SHRINKAGE_ROWS, fmtShort, gapDrivers, hasPlanData, hasWorkload, kpiStatus, mixedSeries, metricDelta, metricSeries, metricValue, plannedUsed, reasonWeeks,
  pickKpiColumns
} from "../lib/home-kpi";
import Link from "next/link";
import React, { useEffect, useMemo, useRef, useState } from "react";
import AppShell from "./_components/AppShell";
import Sparkline from "./_components/Sparkline";
import PersonName from "./_components/PersonName";
import { apiGet, apiPost } from "../lib/api";
import { initialsAvatar } from "../lib/avatar";
import { addDaysIso, localIsoDate, weekNameOf, weekShift } from "../lib/dates";
import { currentUser as loadCurrentUser } from "../lib/me";

type PlanRecord = {
  id?: number;
  plan_name?: string;
  business_area?: string;
  sub_business_area?: string;
  channel?: string;
  plan_type?: string;
  status?: string;
  site?: string;
  start_week?: string;
  end_week?: string;
  week_start?: number;
  owner?: string;
  created_by?: string;
  created_by_id?: string;
  updated_at?: string;
};

// "Draft" is the approval word only (RC5-12), as on the Workspace.
const PLAN_STATUS_LABEL: Record<string, string> = { current: "Plan of record", draft: "Alternative", history: "History" };

type KpiCard = {
  title: string;
  status: string;
  value: string;
  suffix?: string;
  delta: string;
  meta: string;
  tone: string;
  trend?: number[];
};

const kpiCards: KpiCard[] = [
  { title: "Staffing Gap", status: "Watch", value: "-", suffix: "FTE", delta: "-", meta: "Last Week - plan detail", tone: "blue" },
  { title: "Hiring", status: "Watch", value: "-", suffix: "starts", delta: "-", meta: "Last Week - plan detail", tone: "mint" },
  { title: "Shrinkage", status: "Watch", value: "-", suffix: "%", delta: "-", meta: "Last Week - plan detail", tone: "indigo" },
  { title: "Attrition", status: "Watch", value: "-", delta: "-", meta: "Last Week - plan detail", tone: "peach" },
  { title: "Service Level", status: "Watch", value: "-", delta: "-", meta: "Last Week - plan detail", tone: "teal" },
  { title: "Handling Capacity", status: "Watch", value: "-", suffix: "Calls", delta: "-", meta: "Last Week - plan detail", tone: "sun" }
];

const opsTabs = [
  { id: "critical", label: "Critical (P1)" },
  { id: "info", label: "Info" }
];

type OpsItem = {
  id: string;
  severity: "critical" | "info";
  title: string;
  meta: string;
  cta: string;
  href?: string;
  /** The button loads the figures again instead of opening a page. */
  retry?: boolean;
};

type DriverItem = {
  title: string;
  metric: string;
  value: string;
  suffix: string;
};

type ActivityItem = {
  id: string;
  user: string;
  userKey: string;
  userRenamed?: boolean;
  userIdpName?: string;
  action: string;
  time: string;
  plan: string;
};

type ActivityRow = {
  id?: number;
  actor?: string;
  /** The person's user id; "" for a feed or service. */
  actor_key?: string;
  actor_renamed?: boolean;
  actor_idp_name?: string;
  action?: string;
  created_at?: string;
  plan_name?: string;
};

/**
 * Plans the cards may show, best first: the user's own plans, then plans of record
 * ("current") before alternatives. The plan list is already only what the user may see
 * (their business areas), so any of these is fine for any role.
 */
function rankPlans(plans: PlanRecord[], user?: UserInfo | null) {
  const owned = (plan: PlanRecord) => Boolean(user?.key) && plan.created_by_id === user?.key;
  const rank = (plan: PlanRecord) => (owned(plan) ? 0 : 2) + (String(plan.status || "") === "current" ? 0 : 1);
  return plans.map((plan, i) => ({ plan, i })).sort((a, b) => rank(a.plan) - rank(b.plan) || a.i - b.i).map((x) => x.plan);
}

const HOME_PLAN_KEY = "cap.home.kpiPlan";

type UserInfo = {
  photo_url?: string;
  key?: string;
};

const chipStyle: React.CSSProperties = {
  borderRadius: "4px",
  padding: "0px 4px",
  fontSize: "0.65rem",
  fontWeight: 500,
  marginLeft: "0.5rem"
};
const statusStyles: { [key: string]: React.CSSProperties } = {
  risk: { ...chipStyle, backgroundColor: "#fee2e2", color: "#b91c1c" },
  watch: { ...chipStyle, backgroundColor: "#fef9c3", color: "#854d0e" },
  met: { ...chipStyle, backgroundColor: "#d1fae5", color: "#065f46" }
};

function timeAgo(value?: string) {
  if (!value) return "-";
  const dt = new Date(value);
  if (Number.isNaN(dt.getTime())) return value;
  const diff = Math.max(0, Date.now() - dt.getTime());
  const said = (n: number, unit: string) => `${n} ${unit}${n === 1 ? "" : "s"} ago`;
  const minutes = Math.floor(diff / 60000);
  if (minutes < 60) return said(minutes, "minute");
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return said(hours, "hour");
  const days = Math.floor(hours / 24);
  return said(days, "day");
}

function formatRange(plan: PlanRecord) {
  const [start, end] = [plan.start_week, plan.end_week].map((w) => w && addDaysIso(w, weekShift(plan.week_start)));
  if (!start && !end) return "-";
  const safeStart = start ? start.slice(0, 10) : "-";
  const safeEnd = end ? end.slice(0, 10) : "-";
  return `${safeStart} to ${safeEnd}`;
}

function extractDateColumns(rows: Array<Record<string, any>>) {
  const set = new Set<string>();
  rows.forEach((row) => {
    Object.keys(row || {}).forEach((key) => {
      const trimmed = String(key).trim();
      if (/^\d{4}-\d{2}-\d{2}$/.test(trimmed)) {
        set.add(trimmed);
      }
    });
  });
  return Array.from(set).sort();
}

const KPI_TONE_COLOR: Record<string, string> = {
  blue: "#eb2525",
  mint: "#14b8a6",
  indigo: "#6366f1",
  peach: "#f97316",
  teal: "#10b981",
  sun: "#eab308"
};

function formatDelta(value: number | null, suffix?: string) {
  if (value === null) return "-";
  const sign = value >= 0 ? "+" : "";
  const rounded = Math.abs(value) >= 1 ? value.toFixed(1) : value.toFixed(2);
  return `${sign}${rounded}${suffix || ""}`;
}

function formatValue(value: any) {
  return value === null || value === undefined || value === "" ? "-" : String(value);
}

/** The unit of Handling Capacity, from the first of the plan's channels. */
function resolveHandlingCapacitySuffix(channels?: string) {
  const raw = String(channels || "").split(",")[0].trim().toLowerCase();
  if (!raw) return "Calls";
  const callTokens = ["voice", "call", "calls", "phone", "telephony", "inbound", "outbound", "ob"];
  if (callTokens.some((token) => raw.includes(token))) return "Calls";
  return "Items";
}

export default function HomePage() {
  const [plans, setPlans] = useState<PlanRecord[]>([]);
  const [plansLoading, setPlansLoading] = useState(true);
  const [opsTab, setOpsTab] = useState("critical");
  const [kpiLoading, setKpiLoading] = useState(true);
  const [kpis, setKpis] = useState(kpiCards);
  const [opsItems, setOpsItems] = useState<OpsItem[]>([]);
  const [topDrivers, setTopDrivers] = useState<DriverItem[]>([]);
  const [insightSummary, setInsightSummary] = useState("");
  const [activities, setActivities] = useState<ActivityItem[]>([]);
  const [currentUser, setCurrentUser] = useState<UserInfo | null>(null);
  // Photos of the people in Recent Activity, by user id.
  const [userDisplay, setUserDisplay] = useState<Record<string, { photo?: string }>>({});
  const [selectedBa, setSelectedBa] = useState("");
  const [selectedSba, setSelectedSba] = useState("");
  const [selectedChannel, setSelectedChannel] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");

  // Controls visibility of the filter dropdown triggered by the three‑dots button.
  const [showFilters, setShowFilters] = useState(false);
  const toggleFilters = () => setShowFilters((v) => !v);
  const filterWrap = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!showFilters) return;
    const onDown = (e: MouseEvent) => { if (!filterWrap.current?.contains(e.target as Node)) setShowFilters(false); };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setShowFilters(false); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("mousedown", onDown); document.removeEventListener("keydown", onKey); };
  }, [showFilters]);
  // A failed load is said as such, never as "none".
  const [plansFailed, setPlansFailed] = useState(false);
  const [activitiesFailed, setActivitiesFailed] = useState(false);
  const [loadNo, setLoadNo] = useState(0);        // Retry loads the figures again

  const filteredPlans = useMemo(() => {
    const fromDate = dateFrom ? new Date(`${dateFrom}T00:00:00`) : null;
    const toDate = dateTo ? new Date(`${dateTo}T00:00:00`) : null;
    return plans.filter((plan) => {
      if (selectedBa && plan.business_area !== selectedBa) return false;
      if (selectedSba && plan.sub_business_area !== selectedSba) return false;
      if (selectedChannel) {
        const channels = String(plan.channel || "")
          .split(",")
          .map((val) => val.trim())
          .filter(Boolean);
        if (!channels.includes(selectedChannel)) return false;
      }
      if (fromDate || toDate) {
        // The first day of the plan's first week and the last day of its last one.
        const shift = weekShift(plan.week_start);
        const start = plan.start_week ? new Date(`${addDaysIso(plan.start_week, shift)}T00:00:00`) : null;
        const end = plan.end_week ? new Date(`${addDaysIso(plan.end_week, shift + 6)}T00:00:00`) : null;
        if (fromDate && end && end < fromDate) return false;
        if (toDate && start && start > toDate) return false;
      }
      return true;
    });
  }, [dateFrom, dateTo, plans, selectedBa, selectedChannel, selectedSba]);

  const rankedPlans = useMemo(() => rankPlans(filteredPlans, currentUser), [filteredPlans, currentUser]);
  // The plan the six cards show: the user's choice, else the first ranked plan that has data
  // (the newest plan is often still empty, which left every card blank: HP-1).
  const [chosenPlanId, setChosenPlanId] = useState<number | null>(null);
  const [shownPlan, setShownPlan] = useState<PlanRecord | null>(null);
  useEffect(() => {
    try {
      const saved = Number(localStorage.getItem(HOME_PLAN_KEY) || "");
      if (saved) setChosenPlanId(saved);
    } catch {
      /* storage disabled */
    }
  }, []);
  const choosePlan = (id: number | null) => {
    setChosenPlanId(id);
    try {
      if (id) localStorage.setItem(HOME_PLAN_KEY, String(id));
      else localStorage.removeItem(HOME_PLAN_KEY);
    } catch {
      /* storage disabled */
    }
  };
  const chosenPlan = useMemo(
    () => (chosenPlanId ? rankedPlans.find((plan) => Number(plan.id) === chosenPlanId) ?? null : null),
    [chosenPlanId, rankedPlans]
  );
  const primaryPlan = shownPlan ?? chosenPlan ?? rankedPlans[0] ?? null;
  useEffect(() => {
    let active = true;
    loadCurrentUser()
      .then((data) => {
        if (!active) return;
        setCurrentUser(data ?? null);
      })
      .catch(() => {
        if (!active) return;
        setCurrentUser(null);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    let active = true;
    apiGet<{ rows?: ActivityRow[] }>("/api/planning/activity?limit=8")
      .then((res) => {
        if (!active) return;
        const rows = res.rows ?? [];
        const items: ActivityItem[] = rows.map((row) => {
          const actor = row.actor || "system";
          return {
            id: String(row.id ?? `${actor}-${row.action}-${row.created_at}`),
            user: actor,
            userKey: row.actor_key || "",
            userRenamed: Boolean(row.actor_renamed),
            userIdpName: row.actor_idp_name || "",
            action: row.action || "updated",
            time: timeAgo(row.created_at),
            plan: row.plan_name || ""
          };
        });
        setActivities(items);
      })
      .catch(() => {
        if (!active) return;
        setActivities([]);
        setActivitiesFailed(true);
      });
    return () => {
      active = false;
    };
  }, []);

  // The API already gives names; photos are looked up by user id (a feed has none).
  useEffect(() => {
    const keys = [...new Set(activities.map((a) => a.userKey).filter(Boolean))];
    if (!keys.length) return;
    let active = true;
    apiPost<Record<string, { photo?: string }>>("/api/users/display", { keys })
      .then((map) => {
        if (active && map && typeof map === "object") setUserDisplay(map);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [activities]);

  useEffect(() => {
    let active = true;
    apiGet<{ plans?: PlanRecord[] }>("/api/planning/plan?status=active")
      .then((res) => {
        if (!active) return;
        setPlans(res.plans ?? []);
      })
      .catch(() => {
        if (!active) return;
        setPlans([]);
        setPlansFailed(true);
      })
      .finally(() => {
        if (!active) return;
        setPlansLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    let active = true;
    const candidates = chosenPlan ? [chosenPlan] : rankedPlans.slice(0, 6);
    let primary = candidates[0] ?? null;
    // Keep showing the previous plan until a new one is chosen (no flicker to an empty plan).
    if (!primary?.id) setShownPlan(null);
    if (!primary?.id) {
      setKpiLoading(false);
      setKpis(kpiCards);
      setOpsItems([
        {
          id: "info-noplan",
          severity: "info",
          title: "No active plan selected",
          meta: "Create or open a plan to see Inbox items.",
          cta: "View Plans",
          href: "/planning"
        }
      ]);
      setTopDrivers([]);
      setInsightSummary("");
      return () => {
        active = false;
      };
    }
    setKpiLoading(true);
    const loadKpis = async () => {
      const tableNames = ["upper", "fw", "shr", "attr", "nh", "emp"] as const;
      // null = the request failed: nothing is known, so nothing is reported as missing.
      const readRows = async (path: string): Promise<Array<Record<string, any>> | null> => {
        try {
          return (await apiGet<{ rows?: Array<Record<string, any>> }>(path)).rows ?? [];
        } catch {
          return null;
        }
      };
      const tableRows = (planId: number | string, name: string) => readRows(`/api/planning/plan/table?plan_id=${planId}&name=${name}`);
      // First candidate whose summary has numbers; the first one if none has any yet.
      let upperRows: Array<Record<string, any>> | null = null;
      // The planned figures each completed week uses, by the API's own rule.
      let plannedByWeek: Record<string, string[]> = {};
      let upperKnown = false;
      for (const cand of candidates) {
        const res = await apiGet<{ rows?: Array<Record<string, any>>; planned_used?: Record<string, string[]> }>(
          `/api/planning/plan/table?plan_id=${cand.id}&name=upper`).catch(() => null);
        const rows = res?.rows ?? [];
        if (!active) return;
        if (upperRows === null || hasPlanData(rows)) {
          primary = cand;
          upperRows = rows;
          upperKnown = res !== null;
          plannedByWeek = res?.planned_used ?? {};
        }
        if (hasPlanData(rows)) break;
      }
      if (!primary?.id) return;
      setShownPlan(primary);
      const planId = primary.id;
      const tableEntries = await Promise.all(
        tableNames.map(async (name) =>
          [name, name === "upper" && upperRows ? upperRows : await tableRows(planId, name)] as const
        )
      );
      const tables = tableEntries.reduce<Record<string, Array<Record<string, any>> | null>>((acc, [key, rows]) => {
        acc[key] = rows;
        return acc;
      }, {});

      const [shrinkageUploadRows, attritionUploadRows] = await Promise.all([
        // The uploads this plan uses, by the API's own scope rules.
        readRows(`/api/forecast/shrinkage?plan_id=${planId}`),
        readRows(`/api/forecast/attrition?plan_id=${planId}`)
      ]);
      if (!active) return;                 // another plan was chosen meanwhile

      const upper = tables.upper ?? [];
      const shr = tables.shr ?? [];
      const attr = tables.attr ?? [];
      const nh = tables.nh ?? [];
      const fw = tables.fw ?? [];

          const actualColumnsAll = extractDateColumns([...fw, ...upper, ...shr, ...attr, ...nh]);
          const shift = weekShift(primary.week_start);
          const thisWeek = weekNameOf(localIsoDate(), shift);
          const actualColumns = actualColumnsAll.filter((col) => (!dateFrom || addDaysIso(col, shift) >= dateFrom) && (!dateTo || addDaysIso(col, shift) <= dateTo));
          // One rule for the cards' columns (RC9-1): no fallback to another column, no "Actual"
          // label on a week still ahead.
          const picked = pickKpiColumns(actualColumns, new Date(), actualColumnsAll, shift);
          const lastActualCol = picked.current;
          const prevActualCol = picked.previous;
          const kpiMeta = lastActualCol ? picked.label : dateFrom || dateTo ? "No data in selected range" : "Plan detail";

          // A completed week is judged on what really happened; that row is blank for the others.
          const staffingRows = ["FTE Over/Under vs Actual", "FTE Over/Under vs MTP", "FTE Over/Under (#)", "FTE Over/Under vs Budgeted"];
          /** One card: value, change, trend from the same metric rows; ``status`` grades the value unless given. */
          const card = (title: string, tone: string, rows: Array<Record<string, any>>, names: string[], suffix: string,
            status?: string, deltaSuffix?: string): KpiCard => {
            const value = metricValue(rows, names, lastActualCol);
            return {
              title,
              value: formatValue(value),
              suffix,
              delta: formatDelta(metricDelta(rows, names, lastActualCol, prevActualCol), deltaSuffix),
              meta: kpiMeta,
              tone,
              status: status ?? kpiStatus(title, value),
              trend: metricSeries(rows, names, actualColumns)
            };
          };
          // Targets the chips are graded against (RC11-2): the SL gap, and the planned figures.
          const slGap = metricValue(upper, ["Projected SL Gap vs Target (pts)"], lastActualCol);
          const slStatus = kpiStatus("Service Level", metricValue(upper, ["Projected Service Level"], lastActualCol), slGap);
          const vsPlanned = (title: string, rows: Array<Record<string, any>>, [actual, planned]: string[]) =>
            kpiStatus(title, metricValue(rows, [actual], lastActualCol), metricValue(rows, [planned], lastActualCol));

          const staffingCard = card("Staffing Gap", "blue", upper, staffingRows, "FTE");
          const used = lastActualCol && lastActualCol < thisWeek ? plannedByWeek[lastActualCol] ?? plannedUsed({ fw, shr }, lastActualCol) : [];
          setKpis([
            { ...staffingCard, trend: mixedSeries(upper, staffingRows, actualColumns), meta: used.length ? `${kpiMeta} · planned ${used.join(", ")} used` : kpiMeta },
            card("Hiring", "mint", nh, ["Planned New Hire HC (#)", "Actual New Hire HC (#)"], "starts"),
            card("Shrinkage", "indigo", shr, SHRINKAGE_ROWS, "%", vsPlanned("Shrinkage", shr, SHRINKAGE_ROWS), "%"),
            card("Attrition", "peach", attr, ATTRITION_ROWS, "%", vsPlanned("Attrition", attr, ATTRITION_ROWS), "%"),
            // FTE Demand Based plans have no volume/service-level metrics; show
            // hiring need and productive requirement in those two tiles instead.
            ...(primary.plan_type === "FTE Demand Based"
              ? [
                  card("Hiring Need", "teal", upper, ["Hiring Need (#)"], "FTE"),
                  card("Productive FTE Required", "sun", upper, ["Productive FTE Required (#)"], "FTE")
                ]
              : [
                  card("Service Level", "teal", upper, ["Projected Service Level"], "%", slStatus, "%"),
                  card("Handling Capacity", "sun", upper, ["Projected Handling Capacity (#)"],
                    resolveHandlingCapacitySuffix(selectedChannel || primary.channel))
                ])
          ]);

          const isEmpty = (rows: Array<Record<string, any>> | null) => rows !== null && !rows.length;
          const missingShrink = isEmpty(shrinkageUploadRows);
          const missingAttr = isEmpty(attritionUploadRows);
          const missingRoster = isEmpty(tables.emp);
          const missingFw = tables.fw !== null && !hasWorkload(fw);
          // With a check that could not run, nothing may say that all is well.
          const unchecked = !upperKnown || [shrinkageUploadRows, attritionUploadRows, tables.emp, tables.fw]
            .some((rows) => rows === null);
          const ops: OpsItem[] = [];
          if (missingShrink) {
            ops.push({
              id: "critical-shrink",
              severity: "critical",
              title: "Update shrinkage data",
              meta: "Shrinkage is missing for this scope. Please upload the latest file.",
              cta: "Upload Now",
              href: "/shrinkage"
            });
          }
          if (missingAttr) {
            ops.push({
              id: "critical-attr",
              severity: "critical",
              title: "Update attrition data",
              meta: "Attrition is missing for this scope. Please upload the latest file.",
              cta: "Upload",
              href: "/shrinkage"
            });
          }
          if (missingRoster) {
            ops.push({
              id: "info-roster",
              severity: "info",
              title: "Employee roster missing",
              meta: "Roster is missing for this plan. Upload it to enable roster views.",
              cta: "Open Plan",
              href: `/plan/${primary.id}`
            });
          }
          if (missingFw) {
            ops.push({
              id: "info-fw",
              severity: "info",
              title: "Forecast & workload empty",
              meta: "Forecast/Workload is empty for this plan. Recompute or upload.",
              cta: "Open Plan",
              href: `/plan/${primary.id}`
            });
          }
          if (unchecked) {
            ops.push({
              id: "info-unchecked",
              severity: "info",
              title: "Some data could not be checked",
              meta: "Reload the page to check it again.",
              cta: "Open Plan",
              href: `/plan/${primary.id}`
            });
          }
          if (!ops.length) {
            ops.push({
              id: "info-ok",
              severity: "info",
              title: "All key datasets present",
              meta: "No blocking issues detected.",
              cta: "View",
              href: `/plan/${primary.id}`
            });
          }
          const hasCritical = ops.some((item) => item.severity === "critical");
          if (!hasCritical && !unchecked) {
            ops.push({
              id: "critical-none",
              severity: "critical",
              title: "No critical issues",
              meta: "All critical datasets look healthy for this scope.",
              cta: "OK"
            });
          }
          setOpsItems(ops);

          // Reasons are worked out on actuals: the last completed week against the one before it.
          const reason = reasonWeeks(actualColumns, thisWeek) ?? { current: lastActualCol, previous: prevActualCol };
          const reasonValue = metricValue(upper, staffingRows, reason.current);
          const reasonDelta = metricDelta(upper, staffingRows, reason.current, reason.previous);
          const ranked = gapDrivers({ upper, fw, shr, attr, nh }, reason.current, reason.previous, localIsoDate(), thisWeek, plannedByWeek);
          // The column's own date: the last completed week when there are two to compare.
          const when = reason.current ? ` in the week of ${addDaysIso(reason.current, shift)}` : "";
          const adverse = ranked.filter((d) => d.fte < 0);
          const totalAdverse = adverse.reduce((s, d) => s + d.fte, 0);

          if (adverse.length) {
            const lead = adverse
              .slice(0, 3)
              .map((d) => `${d.title} ${formatDelta(d.fte, "FTE")} (${d.detail})`)
              .join(", ");
            const dir = reasonDelta !== null && reasonDelta >= 0 ? "held despite" : "pressured by";
            setInsightSummary(`Staffing gap ${dir} ~${fmtShort(Math.abs(totalAdverse))} FTE of adverse pressure${when}. Top drivers: ${lead}.`);
          } else if (ranked.length) {
            const best = ranked[0];
            setInsightSummary(`No adverse staffing-gap drivers${when}. Largest favourable mover: ${best.title} ${formatDelta(best.fte, "FTE")} (${best.detail}).`);
          } else if (reasonDelta !== null && reasonDelta < 0) {
            setInsightSummary(`Staffing gap worsened${when}, but driver data is unavailable for this scope.`);
          } else if (reasonValue !== null && reasonValue < 0) {
            // A steady gap is still a gap (RC11-2): say it is short, not "stable".
            setInsightSummary(`Staffing gap unchanged at ${formatDelta(reasonValue, "FTE")} (short). No material drivers detected${when}.`);
          } else {
            setInsightSummary(`Staffing gap is stable. No material drivers detected${when}.`);
          }

          const insightDrivers = ranked.slice(0, 3).map((d) => ({
            title: d.title,
            metric: d.detail,
            value: `${d.fte >= 0 ? "+" : ""}${d.fte.toFixed(1)}`,
            suffix: "FTE"
          }));
          setTopDrivers(insightDrivers);

    };

    loadKpis()
      .catch(() => {
        if (!active) return;
        setShownPlan(null);
        setKpis(kpiCards);
        setOpsItems([
          {
            id: "info-error",
            severity: "info",
            title: "Unable to load Inbox data",
            meta: "We could not retrieve plan tables right now.",
            cta: "Retry",
            retry: true
          }
        ]);
      })
      .finally(() => {
        if (!active) return;
        setKpiLoading(false);
      });
    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chosenPlan, rankedPlans, dateFrom, dateTo, selectedChannel, loadNo]);

  const filteredOps = useMemo(
    () => opsItems.filter((item) => item.severity === opsTab),
    [opsItems, opsTab]
  );

  // Keep tab selection user-controlled; empty tabs should still be selectable.

  const baOptions = useMemo(() => {
    const set = new Set<string>();
    plans.forEach((plan) => {
      const ba = String(plan.business_area || "").trim();
      if (ba) set.add(ba);
    });
    return Array.from(set).sort();
  }, [plans]);

  const sbaOptions = useMemo(() => {
    const set = new Set<string>();
    plans.forEach((plan) => {
      if (selectedBa && plan.business_area !== selectedBa) return;
      const sba = String(plan.sub_business_area || "").trim();
      if (sba) set.add(sba);
    });
    return Array.from(set).sort();
  }, [plans, selectedBa]);

  const channelOptions = useMemo(() => {
    const set = new Set<string>();
    plans.forEach((plan) => {
      const channels = String(plan.channel || "")
        .split(",")
        .map((val) => val.trim())
        .filter(Boolean);
      channels.forEach((ch) => set.add(ch));
    });
    return Array.from(set).sort();
  }, [plans]);

  useEffect(() => {
    if (selectedSba && !sbaOptions.includes(selectedSba)) {
      setSelectedSba("");
    }
  }, [selectedSba, sbaOptions]);

  const heroMeta = primaryPlan
    ? `${primaryPlan.plan_name || primaryPlan.business_area || "Capacity Plan"} · ${formatRange(primaryPlan)}`
    : "No active plan selected";

  return (
    <AppShell crumbs="Home">
      <div className="home-dashboard">
        {/* Filter fields have been moved into a dropdown triggered by the three‑dots button */}

        <div className="home-grid">
          <section className="home-card home-hero">
            <div className="home-hero-header">
              <div>
                <div className="home-hero-title">Capacity Connect</div>
                <div className="home-hero-meta">{heroMeta}</div>
                {rankedPlans.length > 1 ? (
                  <label className="home-plan-picker">
                    <span>Cards show</span>
                    <select
                      className="select"
                      value={chosenPlan ? String(chosenPlan.id) : ""}
                      onChange={(event) => choosePlan(event.target.value ? Number(event.target.value) : null)}
                    >
                      <option value="">First plan with data</option>
                      {rankedPlans.map((plan) => (
                        <option key={plan.id} value={String(plan.id)}>
                          {plan.plan_name || `Plan ${plan.id}`}
                          {plan.business_area ? ` (${plan.business_area})` : ""}
                        </option>
                      ))}
                    </select>
                  </label>
                ) : null}
              </div>
                  <div ref={filterWrap} className="home-hero-actions" style={{ position: "relative" }}>
                    <button type="button" className="btn btn-light" aria-label="Filter plans" aria-expanded={showFilters}
                      onClick={toggleFilters}>
                      ...
                    </button>
                    {showFilters && (
                      <div
                        style={{
                          position: "absolute",
                          right: 0,
                          top: "calc(100% + 0.5rem)",
                          zIndex: 1000,
                          background: "var(--panel)",
                          color: "var(--text)",
                          border: "1px solid var(--border-strong)",
                          borderRadius: "8px",
                          padding: "1rem",
                          width: "320px"
                        }}
                      >
                        <div className="home-filter-fields">
                          <label className="home-filter-field">
                            <span className="label">Business Area</span>
                            <select
                              className="select"
                              value={selectedBa}
                              onChange={(event) => setSelectedBa(event.target.value)}
                            >
                              <option value="">All</option>
                              {baOptions.map((ba) => (
                                <option key={ba} value={ba}>
                                  {ba}
                                </option>
                              ))}
                            </select>
                          </label>
                          <label className="home-filter-field">
                            <span className="label">Sub Business Area</span>
                            <select
                              className="select"
                              value={selectedSba}
                              onChange={(event) => setSelectedSba(event.target.value)}
                            >
                              <option value="">All</option>
                              {sbaOptions.map((sba) => (
                                <option key={sba} value={sba}>
                                  {sba}
                                </option>
                              ))}
                            </select>
                          </label>
                          <div className="home-filter-field home-filter-range">
                            <span className="label">Date Range</span>
                            <div className="home-filter-range-inputs">
                              <input
                                className="input"
                                type="date"
                                aria-label="Date range from"
                                value={dateFrom}
                                onChange={(event) => setDateFrom(event.target.value)}
                              />
                              <input
                                className="input"
                                type="date"
                                aria-label="Date range to"
                                value={dateTo}
                                onChange={(event) => setDateTo(event.target.value)}
                              />
                            </div>
                          </div>
                          <label className="home-filter-field">
                            <span className="label">Channel</span>
                            <select
                              className="select"
                              value={selectedChannel}
                              onChange={(event) => setSelectedChannel(event.target.value)}
                            >
                              <option value="">All</option>
                              {channelOptions.map((channel) => (
                                <option key={channel} value={channel}>
                                  {channel}
                                </option>
                              ))}
                            </select>
                          </label>
                        </div>
                      </div>
                    )}
                  </div>
            </div>
            <div className="home-kpi-grid">
              {kpis.map((card) => (
                <div key={card.title} className={`kpi-card kpi-card--${card.tone}`}>
                  {/* KPI header with optional status chip */}
                  <div className="kpi-title">
                    <span className={`kpi-dot kpi-dot--${String(card.status || "watch").toLowerCase()}`} />
                    {card.title}
                    {card.status ? (
                      <span
                        className={`kpi-chip kpi-chip--${String(card.status).toLowerCase()}`}
                        style={statusStyles[String(card.status).toLowerCase()]}
                      >
                        {card.status}
                      </span>
                    ) : null}
                  </div>
                  {/* Value and delta appear on the same row to better match the reference design */}
                  <div className="kpi-value">
                    {kpiLoading ? "Loading" : card.value}
                    {card.suffix ? <span> {card.suffix}</span> : null}
                    {!kpiLoading && card.delta ? (
                      <span className="kpi-pill">{card.delta}</span>
                    ) : null}
                  </div>
                  {/* Meta text remains unchanged */}
                  <div className="kpi-meta">{card.meta}</div>
                  {/* Embedded trend line */}
                  <div className="kpi-spark">
                    {card.trend && card.trend.length >= 2 ? (
                      <Sparkline
                        points={card.trend}
                        color={KPI_TONE_COLOR[card.tone] || "#2563eb"}
                        width={150}
                        height={40}
                      />
                    ) : (
                      <div className="kpi-spark-empty">No trend yet</div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </section>

          <section className="home-card home-ops">
            <div className="home-ops-header">
              <div className="home-ops-title">Inbox</div>
            </div>
            <div className="home-ops-tabs">
                {opsTabs.map((tab) => (
                  <button
                    key={tab.id}
                    type="button"
                    className={`home-ops-tab home-ops-tab--${tab.id} ${opsTab === tab.id ? "active" : ""}`}
                    aria-pressed={opsTab === tab.id}
                    onClick={() => setOpsTab(tab.id)}
                  >
                    {tab.label}
                  </button>
              ))}
            </div>
            <div className="home-ops-list">
              {filteredOps.map((item) => (
                <div key={item.id} className={`home-ops-item home-ops-item--${item.severity}`}>
                  <div className="home-ops-item-title">{item.title}</div>
                  <div className="home-ops-item-meta">{item.meta}</div>
                  {item.retry ? (
                    <button type="button" className="btn btn-primary" onClick={() => setLoadNo((n) => n + 1)}>
                      {item.cta}
                    </button>
                  ) : item.href ? (
                    <Link className="btn btn-primary" href={item.href}>
                      {item.cta}
                    </Link>
                  ) : (
                    <button type="button" className="btn btn-primary" disabled>
                      {item.cta}
                    </button>
                  )}
                </div>
              ))}
              {!filteredOps.length ? <div className="home-empty">No items right now.</div> : null}
            </div>
          </section>
        </div>

        {/* Bottom grid with two columns: Active Plans (including insight) and Recent Activity. */}
        <div
          className="home-grid home-grid--bottom">
          <div className="left-pane"> 
            <section className="home-card home-plans">
              <div className="home-card-title-row">
                <div className="home-card-title">Active Plans{filteredPlans.length ? ` (${filteredPlans.length})` : ""}</div>
              </div>
              {plansLoading ? (
                <div>Loading plans...</div>
              ) : filteredPlans.length ? (
                <>
                  <div className="table-wrap">
                  <table className="table plans-table">
                    <thead>
                      <tr>
                        <th>Plan</th>
                        <th>Last Updated</th>
                        <th>Coverage Dates</th>
                        <th>Plan type</th>
                        <th>Owner</th>
                        <th />
                      </tr>
                    </thead>
                    <tbody>
                      {/* Every active plan; the table scrolls inside the card (HP-2: only 4 were shown). */}
                      {filteredPlans.map((plan) => (
                        <tr key={plan.id ?? plan.plan_name}>
                          <td>
                            {/* Name, scope and status, so two plans in one business area can be told apart (RC9-5). */}
                            <div className="plan-title">{plan.plan_name || plan.business_area || "Plan"}</div>
                            <div className="plan-subtitle">
                              {[[plan.business_area, plan.sub_business_area].filter(Boolean).join(" › "), plan.channel, plan.site,
                                plan.status ? (PLAN_STATUS_LABEL[plan.status] ?? plan.status) : ""].filter(Boolean).join(" · ")}
                            </div>
                          </td>
                          <td>{timeAgo(plan.updated_at)}</td>
                          <td>{formatRange(plan)}</td>
                          <td>{plan.plan_type || "Forecast"}</td>
                          <td>{plan.owner || plan.created_by || "-"}</td>
                          <td>
                            {plan.id ? (
                              <Link className="btn btn-primary" href={`/plan/${plan.id}`}>
                                Open
                              </Link>
                            ) : (
                              <span className="home-muted">-</span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  </div>
                </>
              ) : (
                <div>{plansFailed ? "The plans could not be loaded. Reload the page to try again."
                  : plans.length ? "No plans match the current filters." : "No active plans yet."}</div>
              )}
            </section>
            <section className="home-card home-insight"
              /* Use gridColumn to ensure this card spans the first column of the bottom grid */
              style={{ gridColumn: "1 / span 2" }}
            >
              <div className="home-card-title-row">
                <div className="home-card-title">Insight&nbsp;|&nbsp;Top Drivers of Staffing Gap</div>
              </div>
              <div style={{ marginTop: "0.5rem", fontSize: "0.8rem", color: "var(--muted)" }}>
                {insightSummary || "No insight available yet."}
              </div>
              <div
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  gap: "0.5rem",
                  marginTop: "0.5rem"
                }}
              >
                {topDrivers.map((driver) => (
                  <div
                    key={driver.title}
                    style={{
                      border: "1px solid #dcdcdc",
                      borderRadius: "8px",
                      padding: "0.75rem",
                      minWidth: "150px",
                      fontSize: "0.75rem"
                    }}
                  >
                    <div style={{ fontWeight: 600, marginBottom: "0.25rem" }}>{driver.title}</div>
                    <div style={{ display: "flex", justifyContent: "space-between" }}>
                      <span>{driver.metric}</span>
                      <span>
                        {driver.value}&nbsp;
                        <span style={{ fontSize: "0.7rem" }}>{driver.suffix}</span>
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            </section>
          </div>
          <div className="right-pane">
            <section className="home-card home-activity">
              <div className="home-card-title-row">
                <div className="home-card-title">Recent Activity</div>
              </div>
              <div
                className="home-activity-list"
                style={{
                  display: "flex",
                  flexDirection: "column",
                  gap: "0.75rem",
                  marginTop: "0.5rem"
                }}
              >
                {activities.map((act) => {
                  const mine = act.userKey && act.userKey === currentUser?.key ? currentUser.photo_url : "";
                  return (
                  <div
                    key={act.id}
                    style={{
                      border: "1px solid #e6e6e6",
                      borderRadius: "8px",
                      padding: "0.75rem",
                      display: "flex",
                      flexDirection: "column",
                      gap: "0.25rem"
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
                      {/* User photo */}
                      <img
                        src={mine || userDisplay[act.userKey]?.photo || initialsAvatar(act.user)}
                        alt={act.user}
                        referrerPolicy="no-referrer"
                        style={{
                          width: "32px",
                          height: "32px",
                          borderRadius: "50%",
                          objectFit: "cover"
                        }}
                      />
                      <div>
                        <div style={{ fontWeight: 600 }}>
                          <PersonName name={act.user} renamed={act.userRenamed} idpName={act.userIdpName} />{" "}
                          <span style={{ fontWeight: 400 }}>{act.action}</span>
                        </div>
                        <div style={{ fontSize: "0.75rem", color: "var(--muted)" }}>{act.time}</div>
                      </div>
                    </div>
                    {act.plan ? (
                      <div
                        style={{
                          fontSize: "0.75rem",
                          color: "var(--muted)",
                          marginLeft: "3rem"
                        }}
                      >
                        {act.plan}
                      </div>
                    ) : null}
                  </div>
                  );
                })}
                {!activities.length ? (
                  <div className="home-empty">{activitiesFailed ? "Recent activity could not be loaded." : "No recent activity yet."}</div>
                ) : null}
              </div>
            </section>
          </div>
        </div>
      </div>
    </AppShell>
  );
}
