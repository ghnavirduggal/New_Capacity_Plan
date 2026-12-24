"use client";

import { toCsv as sharedToCsv } from "../../lib/csv";
import Link from "next/link";
import { CloseGapModal } from "./CloseGap";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import AppShell from "../_components/AppShell";
import Icon from "../_components/Icon";
import DataTable from "../_components/DataTable";
import ConfirmDialog from "../_components/ConfirmDialog";
import Modal from "../_components/Modal";
import SupplyDemandChart from "../_components/SupplyDemandChart";
import PlanDeflectionCard from "./PlanDeflectionCard";
import RosterCell from "./RosterCell";
import { fmtMoney, type PlanCost, type RollupCost } from "../../lib/money";
import PlanCompareView, { type CompareGrain } from "./PlanCompareView";
import { BaselinesDriftPanel, HistoryPanel, type Baseline } from "./GovernancePanels";
import EditableTable from "../_components/EditableTable";
import BulkEditBar from "./BulkEditBar";
import { scrollToColumn } from "../../lib/use-column-window";
import { firstBusySlot, slotKeys } from "../../lib/interval-scroll";
import { applyPaste, cleanNumberIn, misplacedPercent, parsePaste } from "../../lib/bulk-edit";
import { ftptClass } from "../../lib/roster-rules";
import MultiSelect from "../_components/MultiSelect";
import { useGlobalLoader } from "../_components/GlobalLoader";
import { useToast } from "../_components/ToastProvider";
import { API_WRITE_EVENT, apiGet, apiPost, apiPostRaw } from "../../lib/api";
import { currentUser as fetchCurrentUser } from "../../lib/me";
import { addDaysIso, isoDateLabel, localIsoDate, planDays } from "../../lib/dates";
import PersonName from "../_components/PersonName";
import { parseExcelFile } from "../../lib/excel";
import { DAY_EDIT_HINT, GRAIN_EDIT_HINT, addEdits, changedCells, countEdits, saveBodies, unreadableEdits, type PendingEdits } from "../../lib/grid-edits";
import { retryWhenBusy } from "../../lib/busy-retry";
import { dialFraction, numOrNull, rowNumericAvg, splitLoadedLists, viewRangeProblem } from "../../lib/plan-detail";

type PlanRecord = {
  id: number;
  plan_name?: string;
  business_area?: string;
  sub_business_area?: string;
  channel?: string;
  location?: string;
  site?: string;
  plan_type?: string;
  start_week?: string;
  end_week?: string;
  status?: string;
  owner?: string;
  created_by?: string;
  updated_by?: string;
  created_at?: string;
  updated_at?: string;
  segment?: string;
  dimensions?: Record<string, string>;
};

type DimensionDef = {
  key: string;
  label: string;
  order?: number;
  values?: string[];
};

type DemandGroup = {
  value: string;
  scope_count: number;
  required_fte: number;
  supply_fte: number;
  gap_fte: number;
  shortfall_fte: number;
  surplus_fte: number;
};

type DemandByDimension = {
  dimension: string;
  groups: DemandGroup[];
  scope_count: number;
};

type PlanTableConfig = {
  key: string;
  label: string;
  editable?: boolean;
  description?: string;
  persist?: boolean;
};

/** The Cost tab filtered to a plan's scope and dates (RD9-2), or to a business area. */
function costLink(plan: PlanRecord | null, ba?: string | null): string {
  const q = new URLSearchParams({ tab: "cost" });
  const set = (k: string, v?: string | null) => { if (v && String(v).trim()) q.set(k, String(v).split(",")[0].trim()); };
  set("ba", plan?.business_area ?? ba);
  if (plan) {
    set("sba", plan.sub_business_area);
    set("ch", plan.channel);
    set("site", plan.site);
    set("start_date", plan.start_week);
    if (plan.end_week) {
      const end = new Date(`${plan.end_week.slice(0, 10)}T00:00:00Z`);
      set("end_date", new Date(end.getTime() + 6 * 86400000).toISOString().slice(0, 10));   // the last week's Sunday
    }
  }
  return `/ops?${q.toString()}`;
}

type PlanOption = {
  id: number;
  plan_name?: string;
  status?: string;
  is_current?: boolean;
  label?: string;
};

type CompareResult = {
  current?: Array<Record<string, any>>;
  compare?: Array<Record<string, any>>;
  delta?: Array<Record<string, any>>;
  cost?: { currency: string | null; current_total: number | null; compare_total: number | null; difference: number | null;
    gap_current: number | null; gap_compare: number | null; note: string | null };
};

type WhatIfState = {
  ahtDelta: number;
  shrinkDelta: number;
  attrDelta: number;
  volDelta: number;
  fteDelta: number;
  deflectionDelta: number;
  backlogCarryover: boolean;
  rebalanceEnabled: boolean;
  xskillEfficiencyPct: number;
  xskillMaxLendPct: number;
  lockCriticalTeams: string[];
};

type SelectOption = {
  label: string;
  value: string;
};

type WorkforcePreview = {
  org_hiring?: {
    required_fte?: number;
    supply_fte?: number;
    estimated_shortfall_fte?: number;
    peak_shortfall_fte?: number;
    estimated_surplus_fte?: number;
    potential_hiring_saved_fte?: number;
    net_hiring_fte?: number;
    post_rebalance_shortfall_fte?: number;
    cross_skill_efficiency_pct?: number;
    max_lend_pct?: number;
    locked_critical_scope_count?: number;
  };
  scope_balance?: Array<Record<string, any>>;
  rebalancing?: Array<Record<string, any>>;
  rebalancing_optimized?: Array<Record<string, any>>;
  optimizer_summary?: {
    total_lend_fte?: number;
    total_effective_fte?: number;
    post_rebalance_shortfall_fte?: number;
    within_ba_pct?: number | null;
    within_channel_pct?: number | null;
    donors?: number;
    receivers?: number;
  };
};

type OptimizedRebalance = {
  moves: Array<Record<string, any>>;
  summary: NonNullable<WorkforcePreview["optimizer_summary"]>;
};

type PlanComputeResponse = {
  status: "ready";
  data?: {
    grain?: string;
    tables?: Record<string, Array<Record<string, any>>>;
    upper?: Array<Record<string, any>>;
  };
};

/** Engine warnings about typed leavers above the headcount start with this (RC11-5). */
const LEAVER_WARNING = "Planned Attrition HC (#)";

/** The plan's notes on the given topics. A result saved before notes had topics falls back to
 * the old reading: leaver notes by their wording, the rest as leave notes. */
export function notesFor(meta: { warnings: string[]; topics: string[] }, topics: string[]): string[] {
  return meta.warnings.filter((w, i) => {
    const t = meta.topics[i] ?? (w.startsWith(LEAVER_WARNING) ? "leavers" : "leave");
    return topics.includes(t);
  });
}

const TABLES: PlanTableConfig[] = [
  { key: "fw", label: "Forecast & Workload", editable: true },
  { key: "hc", label: "Headcount", editable: true },
  { key: "attr", label: "Attrition", editable: true },
  { key: "shr", label: "Shrinkage", editable: true },
  { key: "train", label: "Training Lifecycle"},
  { key: "ratio", label: "Ratios", editable: true },
  { key: "seat", label: "Seat Utilization", editable: true },
  { key: "bva", label: "Budget vs Actual", editable: true },
  { key: "nh", label: "New Hire"},
  { key: "xskill", label: "Borrow / Lend" },
  { key: "emp", label: "Employee Roster"},
  { key: "notes", label: "Notes" },
  { key: "drift", label: "Baselines & Drift", description: "Frozen copies of this plan and what has changed since, by driver." },
  { key: "history", label: "History", description: "Who changed what and when, in plain language." },
];
/** Tabs about one plan's record (not shown on a business-area roll-up). */
const PLAN_ONLY_TABS = new Set(["drift", "history"]);

/** Rows a planner may type into: exactly the inputs the server stores
 *  (backend INPUT_METRICS). Every other row is calculated and read-only. */
const EDITABLE_METRICS: Record<string, Set<string>> = {
  fw: new Set(["Overtime Hours (#)", "Tactical Forecast", "Billable Hours", "AHT/SUT", "Shrinkage", "Training",
    "Billable FTE Required", "Billable Txns", "Efficiency", "Planned Shrinkage %"]),
  hc: new Set(["Budgeted HC (#)", "Planned/Tactical HC (#)", "SME Billable HC (#)"]),
  attr: new Set(["Planned Attrition HC (#)", "Planned Attrition %"]),
  shr: new Set(["Planned Shrinkage %"]),
  ratio: new Set(["Planned TL/Agent Ratio"]),
  seat: new Set(["Seats Available (#)"]),
  bva: new Set(["Budgeted FTE (#)"])
};

const EDITABLE_TABLES = new Set(TABLES.filter((t) => t.editable).map((t) => t.key));
const PERSIST_TABLE_KEYS = [
  "fw",
  "hc",
  "attr",
  "shr",
  "train",
  "ratio",
  "seat",
  "bva",
  "nh",
  "emp",
  "bulk_files",
  "notes"
];
const NON_GRAIN_TABLES = new Set(["emp", "bulk_files", "notes"]);
const LIST_LABEL: Record<string, string> = { emp: "roster", bulk_files: "bulk upload list", notes: "notes" };
const ROSTER_PAGE_SIZE = 100;
// Lifecycle words (RC5-12): "Draft" is used for approval only.
const LIFECYCLE_LABEL: Record<string, string> = {
  current: "Current plan", draft: "Alternative (not current)", history: "History (locked)", rollup: "Roll-up"
};

const DATE_KEY_RE = /^\d{4}-\d{2}-\d{2}$/;
const DATE_PREFIX_RE = /^\d{4}-\d{2}-\d{2}/;
const ROSTER_COLUMNS = [
  { id: "brid", label: "BRID" },
  { id: "name", label: "Name" },
  { id: "class_ref", label: "Class Reference" },
  { id: "work_status", label: "Work Status" },
  { id: "role", label: "Role" },
  { id: "ftpt_status", label: "FT/PT Status" },
  { id: "ftpt_hours", label: "FT/PT Hours" },
  { id: "current_status", label: "Current Status" },
  { id: "hire_date", label: "Hire Date" },
  { id: "training_start", label: "Training Start" },
  { id: "training_end", label: "Training End" },
  { id: "nesting_start", label: "Nesting Start" },
  { id: "nesting_end", label: "Nesting End" },
  { id: "production_start", label: "Production Start" },
  { id: "terminate_date", label: "Terminate Date" },
  { id: "team_leader", label: "Team Leader" },
  { id: "avp", label: "AVP" },
  { id: "biz_area", label: "Business Area" },
  { id: "sub_biz_area", label: "Sub Business Area" },
  { id: "lob", label: "LOB" },
  { id: "loa_date", label: "LOA Date" },
  { id: "back_from_loa_date", label: "Back From LOA Date" },
  { id: "site", label: "Site" }
];

const ROSTER_BULK_TEMPLATE_HEADERS = [
  "BRID",
  "Name",
  "Class Ref",
  "Work Stat",
  "Role",
  "FT/PT Stat",
  "FT/PT Hou",
  "Current St",
  "Training St",
  "Training E",
  "Nesting St",
  "Nesting Er",
  "Production",
  "Terminate",
  "Team Lead",
  "AVP",
  "Business A",
  "Sub Busin",
  "LOB",
  "LOA Date",
  "Back from",
  "Site"
];

const ROSTER_BULK_TEMPLATE_ROWS = [
  {
    BRID: "IN0001",
    Name: "Asha Rao",
    "Class Ref": "NH-2024-1",
    "Work Stat": "Production",
    Role: "Agent",
    "FT/PT Stat": "Full-time",
    "FT/PT Hou": 40,
    "Current St": "Production",
    "Training St": "2024-01-08",
    "Training E": "2024-01-22",
    "Nesting St": "2024-01-23",
    "Nesting Er": "2024-01-29",
    Production: "2024-01-30",
    Terminate: "",
    "Team Lead": "Priyanka",
    AVP: "Anil Sharma",
    "Business A": "Bereavement",
    "Sub Busin": "Bereavement",
    LOB: "Back Office",
    "LOA Date": "",
    "Back from": "",
    Site: "Candor Techspace, Noida"
  },
  {
    BRID: "UK0002",
    Name: "Alex Doe",
    "Class Ref": "",
    "Work Stat": "Production",
    Role: "CSA",
    "FT/PT Stat": "Part-time",
    "FT/PT Hou": 20,
    "Current St": "Production",
    "Training St": "",
    "Training E": "",
    "Nesting St": "",
    "Nesting Er": "",
    Production: "",
    Terminate: "",
    "Team Lead": "Chris Lee",
    AVP: "Samantha",
    "Business A": "Retail",
    "Sub Busin": "Cards",
    LOB: "Voice",
    "LOA Date": "",
    "Back from": "",
    Site: "Manchester"
  }
];

const ROSTER_HEADER_ALIASES: Record<string, string> = {
  brid: "brid",
  name: "name",
  classref: "class_ref",
  classrefe: "class_ref",
  workstat: "work_status",
  workstatus: "work_status",
  role: "role",
  ftptstat: "ftpt_status",
  ftptstatus: "ftpt_status",
  ftpthou: "ftpt_hours",
  ftpthours: "ftpt_hours",
  currentst: "current_status",
  currentstatus: "current_status",
  hiredate: "hire_date",
  hire: "hire_date",
  doj: "hire_date",
  dateofjoining: "hire_date",
  joiningdate: "hire_date",
  trainingst: "training_start",
  trainingstart: "training_start",
  traininge: "training_end",
  trainingend: "training_end",
  nestingst: "nesting_start",
  nestingstart: "nesting_start",
  nestinger: "nesting_end",
  nestingend: "nesting_end",
  production: "production_start",
  productionstart: "production_start",
  terminate: "terminate_date",
  terminatedate: "terminate_date",
  teamlead: "team_leader",
  teamleader: "team_leader",
  businessa: "biz_area",
  businessarea: "biz_area",
  subbusin: "sub_biz_area",
  subbusinessarea: "sub_biz_area",
  lob: "lob",
  loadate: "loa_date",
  backfrom: "back_from_loa_date",
  backfromloa: "back_from_loa_date",
  site: "site"
};

const NH_FORM_DEFAULT = {
  emp_type: "full-time",
  status: "tentative",
  class_type: "ramp-up",
  class_level: "new-agent",
  grads_needed: 0,
  billable_hc: 0,
  training_weeks: 2,
  nesting_weeks: 1,
  induction_start: "",
  training_start: "",
  training_end: "",
  nesting_start: "",
  nesting_end: "",
  production_start: ""
};

const WHATIF_DEFAULT: WhatIfState = {
  ahtDelta: 0,
  shrinkDelta: 0,
  attrDelta: 0,
  volDelta: 0,
  fteDelta: 0,
  deflectionDelta: 0,
  backlogCarryover: false,
  rebalanceEnabled: true,
  xskillEfficiencyPct: 85,
  xskillMaxLendPct: 60,
  lockCriticalTeams: []
};

type SavedScenario = {
  scenario_id: string;
  name: string;
  note?: string;
  overrides?: Record<string, any>;
  created_by?: string;
  updated_ts?: string;
};

type HiringClass = {
  start_week: string;
  production_week: string;
  grads_needed: number;
  expected_graduates?: number;
  addresses_week?: string;
  uncoverable_in_time?: boolean;
  start_date?: string;
  notes?: string[];
};

type HiringUnclosed = { constraint: string; weeks: string[]; peak_gap_fte: number; message: string };

type HiringPlan = {
  status: string;
  reason?: string;
  training_weeks?: number;
  nesting_weeks?: number;
  weeks?: string[];
  shortfall_before?: number[];
  residual_after?: number[];
  classes?: HiringClass[];
  summary?: {
    total_grads?: number;
    total_expected_graduates?: number;
    num_classes?: number;
    weeks_short_before?: number;
    weeks_short_after?: number;
    peak_shortfall_before?: number;
    peak_shortfall_after?: number;
    first_uncoverable_week?: string | null;
    weeks_too_soon?: number;
  };
  too_soon_weeks?: string[];
  lead_weeks?: number;
  earliest_production_week?: string;
  earliest_start_week?: string;
  attrition_source?: string;
  attrition_weekly_pct?: number;
  unclosed?: HiringUnclosed[];
  limits?: Record<string, any>;
};

type ScenarioColumn = {
  scenario_id: string;
  name: string;
  overrides?: Record<string, any>;
  upper: Array<Record<string, any>>;
  /** total_cost / gap_cost only for planners and admins once costs are set up. */
  summary?: Record<string, number | null>;
};

type MonteCarloResult = {
  status: string;
  reason?: string;
  draws?: number;
  cv?: number;
  cv_source?: string;
  supply?: number | null;
  required_p10?: number;
  required_p50?: number;
  required_p90?: number;
  required_p95?: number;
  required_mean?: number;
  coverage_prob?: number | null;
  shortfall_prob?: number | null;
  peak_week?: string;
  weeks_considered?: number;
  expected_short_weeks?: number;
  requirement_model?: "proportional" | "recalculated";
  coverage_by_week?: Array<{ week: string; required: number; supply: number; required_p90: number; coverage_prob: number }>;
};

type ApprovalState = {
  status: string;
  actor?: string;
  actor_renamed?: boolean;
  actor_idp_name?: string;
  ts?: string;
  note?: string;
  available_actions?: string[];
  history?: Array<Record<string, any>>;
};

type AllocationRow = {
  scope: string;
  share_pct: number;
  allocation: number;
  required_fte_est?: number;
  supply_fte_est?: number;
};

type TopDownResult = {
  status: string;
  basis: string;
  target: number;
  integer: boolean;
  allocated_total: number;
  allocations: AllocationRow[];
};

type RiskPercentile = {
  percentile: string;
  demand_multiplier: number;
  vol_delta_pct: number;
  avg: number | null;
  peak: number | null;
};

type RiskBand = {
  status?: "ok" | "no_data";
  reason?: string;
  cv: number;
  cv_source: string;
  percentiles: RiskPercentile[];
  baseline_avg: number | null;
  baseline_peak: number | null;
};

// Build the what-if overrides payload from the live dial state. Shared by
// Apply What-If and Save-as-scenario so the two never drift.
function whatIfToOverrides(w: WhatIfState): Record<string, any> {
  return {
    aht_delta: w.ahtDelta,
    shrink_delta: w.shrinkDelta,
    attr_delta: w.attrDelta,
    vol_delta: w.volDelta,
    fte_delta: w.fteDelta,
    backlog_carryover: w.backlogCarryover,
    rebalance_enabled: w.rebalanceEnabled,
    cross_skill_efficiency_pct: dialFraction(w.xskillEfficiencyPct, WHATIF_DEFAULT.xskillEfficiencyPct),
    max_lend_pct: dialFraction(w.xskillMaxLendPct, WHATIF_DEFAULT.xskillMaxLendPct),
    lock_critical_teams: (w.lockCriticalTeams || []).map((v) => String(v || "").trim()).filter(Boolean),
    // Sent only when moved, so existing what-ifs and scenarios stay exactly as they were.
    ...(Number(w.deflectionDelta) ? { deflection_delta: Number(w.deflectionDelta) } : {})
  };
}

function fmtScenarioNum(v: number | null): string {
  if (v === null || !Number.isFinite(v)) return "—";
  return v.toLocaleString(undefined, { maximumFractionDigits: 1 });
}

// Map a stored overrides object back into the dial state (mirror of whatIfToOverrides).
function overridesToWhatIf(overrides: Record<string, any>): WhatIfState {
  const o = overrides || {};
  return {
    ahtDelta: Number(o.aht_delta ?? 0),
    shrinkDelta: Number(o.shrink_delta ?? 0),
    attrDelta: Number(o.attr_delta ?? 0),
    volDelta: Number(o.vol_delta ?? 0),
    fteDelta: Number(o.fte_delta ?? 0),
    deflectionDelta: Number(o.deflection_delta ?? 0),
    backlogCarryover: Boolean(o.backlog_carryover ?? false),
    rebalanceEnabled: Boolean(o.rebalance_enabled ?? true),
    xskillEfficiencyPct: Math.round(Number(o.cross_skill_efficiency_pct ?? o.xskill_efficiency_pct ?? 0.85) * 100),
    xskillMaxLendPct: Math.round(Number(o.max_lend_pct ?? o.xskill_max_lend_pct ?? 0.6) * 100),
    lockCriticalTeams: Array.isArray(o.lock_critical_teams)
      ? o.lock_critical_teams.map((v: any) => String(v || "").trim()).filter(Boolean)
      : []
  };
}

function formatMetaRow(label: string, value?: string) {
  return (
    <div className="plan-meta-row">
      <span className="plan-meta-label">{label}</span>
      <span className="plan-meta-value">{value || "—"}</span>
    </div>
  );
}

function formatDate(value?: string) {
  if (!value) return "—";
  const dt = new Date(value);
  if (Number.isNaN(dt.getTime())) return value;
  return dt.toISOString().slice(0, 10);
}

function formatDateTime(value?: string) {
  if (!value) return "—";
  const dt = new Date(value);
  if (Number.isNaN(dt.getTime())) return value;
  // Local time, as the History tab shows it (B11-17).
  return dt.toLocaleString(undefined, { day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

function isDateKey(key: string) {
  return DATE_KEY_RE.test(key) || DATE_PREFIX_RE.test(String(key || ""));
}

function toDate(value?: string) {
  if (!value) return null;
  const raw = String(value).trim();
  if (!raw) return null;
  if (DATE_PREFIX_RE.test(raw)) {
    const dt = new Date(`${raw.slice(0, 10)}T00:00:00`);
    return Number.isNaN(dt.getTime()) ? null : dt;
  }
  // An all-number date (03/04/2030) is not guessed here: JavaScript reads it month-first while
  // the server reads a whole file in one order and saves yyyy-mm-dd (RB11-10).
  if (/^\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}$/.test(raw)) return null;
  const dt = new Date(raw);
  if (Number.isNaN(dt.getTime())) return null;
  return dt;
}

function addWeeksToDate(value: string, weeks: number) {
  // Calendar arithmetic in UTC (lib/dates): a local midnight formatted as UTC shifts the day east of UTC.
  return addDaysIso(value, Math.max(0, Number(weeks || 0)) * 7);
}


function toIsoDate(value?: Date | null) {
  // Dates here are local midnights (toDate, getYesterdayDate): read them with local getters.
  if (!value) return "";
  return localIsoDate(value);
}

function getYesterdayDate() {
  const d = new Date();
  d.setDate(d.getDate() - 1);
  d.setHours(0, 0, 0, 0);
  return d;
}

function startOfWeekMonday(value: Date) {
  const d = new Date(value);
  const day = d.getDay(); // 0=Sun..6=Sat
  const offset = (day + 6) % 7;
  d.setDate(d.getDate() - offset);
  d.setHours(0, 0, 0, 0);
  return d;
}

function targetDateForGrain(grain: string) {
  const yesterday = getYesterdayDate();
  if (grain === "week") return startOfWeekMonday(yesterday);
  if (grain === "month") return new Date(yesterday.getFullYear(), yesterday.getMonth(), 1);
  return yesterday;
}

function collectDateKeys(rows: Array<Record<string, any>>) {
  const keys = new Map<string, Date>();
  rows.forEach((row) => {
    Object.keys(row || {}).forEach((key) => {
      if (!isDateKey(key)) return;
      const dt = toDate(key);
      if (!dt) return;
      if (!keys.has(key)) keys.set(key, dt);
    });
  });
  return Array.from(keys.entries())
    .sort((a, b) => a[1].getTime() - b[1].getTime())
    .map(([key]) => key);
}

function closestDateKey(keys: string[], target: Date) {
  if (!keys.length) return null;
  let bestKey = keys[0];
  let bestDiff = Number.POSITIVE_INFINITY;
  keys.forEach((key) => {
    const dt = toDate(key);
    if (!dt) return;
    const diff = Math.abs(dt.getTime() - target.getTime());
    if (diff < bestDiff) {
      bestDiff = diff;
      bestKey = key;
    }
  });
  return bestKey;
}

function escapeAttrValue(value: string) {
  if (typeof CSS !== "undefined" && typeof CSS.escape === "function") {
    return CSS.escape(value);
  }
  return value.replace(/["\\]/g, "\\$&");
}

function scrollTableToKey(wrapper: HTMLDivElement | null, key?: string | null) {
  if (!wrapper || !key) return;
  const selector = `th[data-col="${escapeAttrValue(key)}"]`;
  // A wide grid draws only the columns in view, so the column may not be in the page yet.
  scrollToColumn(wrapper, key, wrapper.querySelector<HTMLElement>(selector));
}

function applyAutoDates(input: Record<string, any>) {
  const next = { ...input };
  const ts = toDate(next.training_start);
  const ns = toDate(next.nesting_start);
  const ps = toDate(next.production_start);
  const tw = Number(next.training_weeks || 0);
  const nw = Number(next.nesting_weeks || 0);

  let trainingEnd = toDate(next.training_end);
  let nestingStart = ns;
  let nestingEnd = toDate(next.nesting_end);
  let productionStart = ps;

  if (ts && tw > 0 && !trainingEnd) {
    const te = new Date(ts);
    te.setDate(te.getDate() + tw * 7 - 1);
    trainingEnd = te;
  }
  if (!nestingStart && trainingEnd) {
    const nsNext = new Date(trainingEnd);
    nsNext.setDate(nsNext.getDate() + 1);
    nestingStart = nsNext;
  }
  if (nestingStart && nw > 0 && !nestingEnd) {
    const ne = new Date(nestingStart);
    ne.setDate(ne.getDate() + nw * 7 - 1);
    nestingEnd = ne;
  }
  if (!productionStart && nestingEnd) {
    const psNext = new Date(nestingEnd);
    psNext.setDate(psNext.getDate() + 1);
    productionStart = psNext;
  }

  next.training_end = next.training_end || toIsoDate(trainingEnd);
  next.nesting_start = next.nesting_start || toIsoDate(nestingStart);
  next.nesting_end = next.nesting_end || toIsoDate(nestingEnd);
  next.production_start = next.production_start || toIsoDate(productionStart);
  return next;
}

function filterRowsByDateRange(
  rows: Array<Record<string, any>>,
  from?: string,
  to?: string
): Array<Record<string, any>> {
  if (!from || !to) return rows;
  const fromDate = toDate(from);
  const toDateValue = toDate(to);
  if (!fromDate || !toDateValue) return rows;
  return rows.map((row) => {
    const next: Record<string, any> = {};
    Object.keys(row || {}).forEach((key) => {
      if (!isDateKey(key)) {
        next[key] = row[key];
        return;
      }
      const keyDate = toDate(key);
      if (!keyDate) {
        next[key] = row[key];
        return;
      }
      if (keyDate >= fromDate && keyDate <= toDateValue) {
        next[key] = row[key];
      }
    });
    return next;
  });
}

function mergeFilteredRows(
  baseRows: Array<Record<string, any>>,
  updatedRows: Array<Record<string, any>>
) {
  return baseRows.map((row, idx) => {
    const updated = updatedRows[idx];
    if (!updated) return row;
    const next = { ...row };
    Object.keys(updated).forEach((key) => {
      if (key in row || key === "metric") {
        next[key] = updated[key];
      }
    });
    return next;
  });
}

function normalizeKey(value: string) {
  return value.toLowerCase().replace(/[^a-z0-9]/g, "");
}

function toRosterRows(rows: Array<Record<string, any>>) {
  return rows.map((row) => {
    const out: Record<string, any> = {};
    const normalizedKeys = new Map(
      Object.keys(row || {}).map((key) => [normalizeKey(key), key] as const)
    );
    ROSTER_COLUMNS.forEach((col) => {
      const normalized = normalizeKey(col.id);
      const normalizedLabel = normalizeKey(col.label);
      const aliasKeys = Object.keys(ROSTER_HEADER_ALIASES).filter(
        (key) => ROSTER_HEADER_ALIASES[key] === col.id
      );
      const originalKey =
        normalizedKeys.get(normalized) ||
        normalizedKeys.get(normalizedLabel) ||
        normalizedKeys.get(normalizeKey(col.label.replace(" ", ""))) ||
        aliasKeys.map((key) => normalizedKeys.get(key)).find(Boolean);
      out[col.id] = originalKey ? row[originalKey] : "";
    });
    return out;
  });
}

function hasAnyValue(value: any) {
  return String(value ?? "").trim() !== "";
}

function normalizeRosterUploadRows(rows: Array<Record<string, any>>) {
  const mapped = toRosterRows(rows);
  return mapped.filter((row) => Object.values(row || {}).some((value) => hasAnyValue(value)));
}

function buildIntervalOptions(startWeek?: string, endWeek?: string) {
  // One option per plan day, Monday of the first week to Sunday of the last, in every time zone.
  return planDays(startWeek, endWeek).map((value) => ({ value, label: isoDateLabel(value) }));
}

async function parseCsv(text: string): Promise<Record<string, any>[]> {
  const firstLine = text.split(/\r?\n/).find((line) => line.trim() !== "") || "";
  const tabCount = (firstLine.match(/\t/g) || []).length;
  const commaCount = (firstLine.match(/,/g) || []).length;
  const delimiter = tabCount > commaCount ? "\t" : ",";

  const rows: string[][] = [];
  let current = "";
  let row: string[] = [];
  let inQuotes = false;
  for (let i = 0; i < text.length; i += 1) {
    const char = text[i];
    if (char === "\"") {
      if (inQuotes && text[i + 1] === "\"") {
        current += "\"";
        i += 1;
      } else {
        inQuotes = !inQuotes;
      }
    } else if (char === delimiter && !inQuotes) {
      row.push(current);
      current = "";
    } else if ((char === "\n" || char === "\r") && !inQuotes) {
      if (char === "\r" && text[i + 1] === "\n") {
        i += 1;
      }
      row.push(current);
      if (row.some((cell) => cell.trim() !== "")) {
        rows.push(row);
      }
      row = [];
      current = "";
    } else {
      current += char;
    }
  }
  if (current.length || row.length) {
    row.push(current);
    if (row.some((cell) => cell.trim() !== "")) {
      rows.push(row);
    }
  }

  if (!rows.length) return [];
  const headers = rows[0].map((header) => header.trim());
  return rows.slice(1).map((values) => {
    const rowObj: Record<string, any> = {};
    headers.forEach((header, idx) => {
      rowObj[header] = (values[idx] ?? "").trim();
    });
    return rowObj;
  });
}

async function parseFile(file: File): Promise<Record<string, any>[]> {
  const ext = file.name.split(".").pop()?.toLowerCase();
  if (ext === "xlsx" || ext === "xls") {
    return parseExcelFile(file);
  }
  const text = await file.text();
  return parseCsv(text);
}

// Header cells are neutralised and quoted like values (review RA6-5): one shared helper.
const toCsv = sharedToCsv;

function downloadCsv(filename: string, rows: Array<Record<string, any>>) {
  const csv = toCsv(rows);
  if (!csv) return;
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

/** A number box that may go below zero. It keeps its own text, so typing "-" (no number yet) is
 * not turned into 0, which dropped the minus sign (B11-1). An empty box becomes 0 on leaving it. */
function SignedNumberInput({ value, onChange, ...rest }: { value: number; onChange: (value: number) => void }
  & Pick<React.InputHTMLAttributes<HTMLInputElement>, "step" | "min" | "max" | "aria-describedby">) {
  const [text, setText] = useState(String(value));
  // A new value from outside (Clear, Apply scenario) replaces the text; typed text such as "1." stays.
  useEffect(() => setText((prev) => (Number(prev) === value ? prev : String(value))), [value]);
  return (
    <input
      {...rest}
      className="input"
      type="number"
      value={text}
      onChange={(event) => {
        setText(event.target.value);
        if (event.target.value !== "") onChange(Number(event.target.value));
      }}
      onBlur={() => {
        if (text !== "") return;
        setText("0");
        onChange(0);
      }}
    />
  );
}

type PlanDetailClientProps = {
  planId?: number;
  rollupBa?: string;
};

type QueueModelNote = { channel: string; model: string; from_week: string; patience_sec: number; max_abandon_pct: number | null };

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

// Roll-ups add up the plan of record per scope only (RB6-10).
const alternativesNote = (n: number) =>
  `${n} alternative${n === 1 ? "" : "s"} not included (roll-ups use current plans only).`;

export default function PlanDetailClient({ planId, rollupBa }: PlanDetailClientProps) {
  const router = useRouter();
  const { setLoading } = useGlobalLoader();
  const { notify } = useToast();
  const [planMeta, setPlanMeta] = useState<PlanRecord | null>(null);
  // The plan id names no plan this person can open (RC11-4): one panel, not a plan-shaped page.
  const [planMissing, setPlanMissing] = useState(false);
  // Resolve created_by / updated_by / owner ids (BRID/email) to display names so
  // the Floating Options panel shows people, not opaque ids. Reads persisted
  // profiles server-side, so it reflects Profile name updates.
  const [userNames, setUserNames] = useState<Record<string, string>>({});
  const userName = useCallback(
    (id?: string) => {
      const k = String(id || "").trim();
      if (!k) return "—";
      return userNames[k] || k;
    },
    [userNames]
  );
  useEffect(() => {
    const list = Array.from(
      new Set(
        [planMeta?.created_by, (planMeta as any)?.updated_by, planMeta?.owner]
          .map((s) => String(s || "").trim())
          .filter(Boolean)
      )
    );
    if (!list.length) return;
    let active = true;
    apiPost<Record<string, { name?: string }>>("/api/users/display", { keys: list })
      .then((map) => {
        if (!active || !map || typeof map !== "object") return;
        const next: Record<string, string> = {};
        Object.entries(map).forEach(([k, v]) => {
          next[k] = String((v as { name?: string })?.name || k);
        });
        setUserNames((prev) => ({ ...prev, ...next }));
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [planMeta?.created_by, (planMeta as any)?.updated_by, planMeta?.owner]);
  // Current user, used to stamp new notes with the actual author.
  const [currentUser, setCurrentUser] = useState<{ key?: string; name?: string; email?: string; brid?: string } | null>(null);
  useEffect(() => {
    let active = true;
    fetchCurrentUser()
      .then((u) => {
        if (active) setCurrentUser(u ?? null);
      })
      .catch(() => {
        if (active) setCurrentUser(null);
      });
    return () => {
      active = false;
    };
  }, []);
  const currentUserKey = String(currentUser?.key || currentUser?.email || currentUser?.name || "").trim();
  const [tables, setTables] = useState<Record<string, Array<Record<string, any>>>>({});
  // Resolve note authors (stamped with an identity id) to display names.
  useEffect(() => {
    const list = Array.from(
      new Set((tables.notes ?? []).map((n) => String(n?.user || "").trim()).filter(Boolean))
    );
    if (!list.length) return;
    let active = true;
    apiPost<Record<string, { name?: string }>>("/api/users/display", { keys: list })
      .then((map) => {
        if (!active || !map || typeof map !== "object") return;
        const next: Record<string, string> = {};
        Object.entries(map).forEach(([k, v]) => {
          next[k] = String((v as { name?: string })?.name || k);
        });
        setUserNames((prev) => ({ ...prev, ...next }));
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [tables.notes]);
  const [upperRows, setUpperRows] = useState<Array<Record<string, any>>>([]);
  // "View": this plan, or this plan rolled up with its peers (same SBA / BA / location / site).
  const [viewLevel, setViewLevel] = useState<"plan" | "sba" | "ba" | "location" | "site">("plan");
  const viewLevelRef = useRef(viewLevel);
  viewLevelRef.current = viewLevel;
  const rollupRunRef = useRef(0);
  const [rollupInfo, setRollupInfo] = useState<{ label: string; value: string; plans: Array<{ id: number; plan_name: string }>; alternatives?: number; replaces?: { id: number; plan_name: string } | null } | null>(null);
  const [activeTab, setActiveTab] = useState("fw");
  const activeTabRef = useRef(activeTab);
  activeTabRef.current = activeTab;
  const [message, setMessage] = useState("");
  const computeQueueRef = useRef<Promise<void>>(Promise.resolve());
  const computeRunRef = useRef(0);
  // The last calculation that shows the loader: only its end clears it.
  const computeLoaderRef = useRef(0);
  const tablesReqRef = useRef(0);
  // Editable tables (attr/ratio/seat) the user has changed but not yet saved.
  // Protected from being silently clobbered when a background recompute merges
  // freshly-computed tables over local state.
  const dirtyEditableKeysRef = useRef<Set<string>>(new Set());
  // Cells the planner changed and has not saved (RC-5/RC-6): Save sends exactly these,
  // with the grain they were typed at; leaving with any pending asks first.
  const [pendingEdits, setPendingEdits] = useState<PendingEdits>({});
  const pendingEditsRef = useRef<PendingEdits>({});
  pendingEditsRef.current = pendingEdits;
  const pendingCount = countEdits(pendingEdits);
  const [leavePrompt, setLeavePrompt] = useState<{ proceed: () => void } | null>(null);
  const [leaveBusy, setLeaveBusy] = useState(false);
  const [grain, setGrain] = useState("week");
  const [intervalDate, setIntervalDate] = useState("");
  const [upperCollapsed, setUpperCollapsed] = useState(false);
  const [optionsOpen, setOptionsOpen] = useState(false);
  const [debugOpen, setDebugOpen] = useState(false);
  const [debugInfo, setDebugInfo] = useState<any>(null);
  const [debugError, setDebugError] = useState("");
  const [lastRecomputeCause, setLastRecomputeCause] = useState<string[]>([]);
  const [viewModalOpen, setViewModalOpen] = useState(false);
  const [viewFrom, setViewFrom] = useState("");
  const [viewTo, setViewTo] = useState("");
  const [viewDraftFrom, setViewDraftFrom] = useState("");
  const [viewDraftTo, setViewDraftTo] = useState("");
  const [viewProblem, setViewProblem] = useState("");
  const [saveAsOpen, setSaveAsOpen] = useState(false);
  const [deleteConfirmOpen, setDeleteConfirmOpen] = useState(false);
  // Interval view: where its numbers come from, and which days have interval demand.
  const [supplyMeta, setSupplyMeta] = useState<{ tenure: boolean; warnings: string[]; topics: string[] }>({ tenure: false, warnings: [], topics: [] });
  // Erlang A settings in force (meta.queue_model; absent while every channel is on Erlang C).
  const [queueModel, setQueueModel] = useState<QueueModelNote[]>([]);
  /** Day grain (RC5-11): days that are not worked and the rate rows that cannot be typed on them. */
  const [dayLocks, setDayLocks] = useState<{ days: Set<string>; rates: Record<string, Set<string>> } | null>(null);
  const [intervalMeta, setIntervalMeta] = useState<{
    has_interval_demand?: boolean;
    has_schedule?: boolean;
    requirement_source?: string | null;
    interval_days?: string[];
    demand_grain?: string | null;
  } | null>(null);
  const intervalAutoPickedRef = useRef(false);
  const [saveAsName, setSaveAsName] = useState("");
  const [saveAsMessage, setSaveAsMessage] = useState("");
  const [extendOpen, setExtendOpen] = useState(false);
  const [extendWeeks, setExtendWeeks] = useState(4);
  const [extendMessage, setExtendMessage] = useState("");
  const [switchOpen, setSwitchOpen] = useState(false);
  const [compareOpen, setCompareOpen] = useState(false);
  const [compareResultOpen, setCompareResultOpen] = useState(false);
  const [scopeOptions, setScopeOptions] = useState<PlanOption[]>([]);
  const [switchPlanId, setSwitchPlanId] = useState<number | "">("");
  const [comparePlanId, setComparePlanId] = useState<number | "">("");
  const [compareWarning, setCompareWarning] = useState("");
  const [compareResult, setCompareResult] = useState<CompareResult | null>(null);
  const [compareName, setCompareName] = useState("");
  // Baselines of this plan offered as the comparison side (select value "b:<id>").
  const [compareBaselines, setCompareBaselines] = useState<Baseline[]>([]);
  const [compareBaselineId, setCompareBaselineId] = useState<number | "">("");
  const [pdfBusy, setPdfBusy] = useState(false);
  const [compareGrain, setCompareGrain] = useState<CompareGrain>("week");
  const [compareIntervalDate, setCompareIntervalDate] = useState("");
  const [compareBusy, setCompareBusy] = useState(false);
  const [whatIf, setWhatIf] = useState<WhatIfState>(WHATIF_DEFAULT);
  const [scenarios, setScenarios] = useState<SavedScenario[]>([]);
  const [scenarioName, setScenarioName] = useState("");
  const [scenarioCompare, setScenarioCompare] = useState<ScenarioColumn[] | null>(null);
  const [scenarioCurrency, setScenarioCurrency] = useState<string | null>(null);
  // Cost view: only sent by the API to planners/admins of the plan's business area.
  const [planCost, setPlanCost] = useState<PlanCost | null>(null);
  const [gapOpen, setGapOpen] = useState(false);
  const [rollupCost, setRollupCost] = useState<RollupCost | null>(null);
  const [scenarioBusy, setScenarioBusy] = useState(false);
  const compareScenariosRef = useRef<HTMLButtonElement>(null);
  const [hiringPlan, setHiringPlan] = useState<HiringPlan | null>(null);
  const [hiringBusy, setHiringBusy] = useState(false);
  // Blank attrition = use the plan's planned attrition (the rate the plan's supply already uses).
  // Nesting null = the plan's Settings nesting weeks (0 included, RB12-8), filled in from the answer.
  const [hiringParams, setHiringParams] = useState<{ trainingWeeks: number; nestingWeeks: number | null; bufferPct: number; attritionPct: string }>(
    { trainingWeeks: 4, nestingWeeks: null, bufferPct: 0, attritionPct: "" });
  const [riskBand, setRiskBand] = useState<RiskBand | null>(null);
  const [riskBusy, setRiskBusy] = useState(false);
  const [riskCv, setRiskCv] = useState("");
  const [mcResult, setMcResult] = useState<MonteCarloResult | null>(null);
  const [mcBusy, setMcBusy] = useState(false);
  const [mcCv, setMcCv] = useState("");
  const [segmentInput, setSegmentInput] = useState("");
  const [segmentBusy, setSegmentBusy] = useState(false);
  const [dimRegistry, setDimRegistry] = useState<DimensionDef[]>([]);
  const [dimValues, setDimValues] = useState<Record<string, string>>({});
  const [dimBusy, setDimBusy] = useState(false);
  const [demandDim, setDemandDim] = useState("");
  const [demandRollup, setDemandRollup] = useState<DemandByDimension | null>(null);
  const [demandBusy, setDemandBusy] = useState(false);
  const [approval, setApproval] = useState<ApprovalState | null>(null);
  /** Viewers get the plan roster without names / employee ids (the API blanks them). */
  const [rosterPiiHidden, setRosterPiiHidden] = useState(false);
  const [approvalNote, setApprovalNote] = useState("");
  const [approvalBusy, setApprovalBusy] = useState(false);
  const [allocTarget, setAllocTarget] = useState("");
  const [allocBasis, setAllocBasis] = useState("required");
  const [allocInteger, setAllocInteger] = useState(true);
  const [allocResult, setAllocResult] = useState<TopDownResult | null>(null);
  const [allocBusy, setAllocBusy] = useState(false);
  const [xskillPreview, setXskillPreview] = useState<WorkforcePreview | null>(null);
  const [optimizedRebalance, setOptimizedRebalance] = useState<OptimizedRebalance | null>(null);
  const [optimizeBusy, setOptimizeBusy] = useState(false);
  // Lending follows the cost optimiser's rule (RB5-2): same channel and site, or a named
  // cross-skill group; this lets same-channel teams at other sites lend too.
  const [xskillCrossSite, setXskillCrossSite] = useState(false);
  const [xskillLoading, setXskillLoading] = useState(false);
  const [criticalTeamOptions, setCriticalTeamOptions] = useState<SelectOption[]>([]);
  const [noteText, setNoteText] = useState("");
  const [rosterTab, setRosterTab] = useState<"roster" | "bulk">("roster");
  const rosterSnapshotRef = useRef<Array<Record<string, any>> | null>(null);
  // Undo history for the roster: the rows before each change (last 10 changes).
  const rosterUndoRef = useRef<Array<Array<Record<string, any>>>>([]);
  const [rosterUndoCount, setRosterUndoCount] = useState(0);
  const upperTableRef = useRef<HTMLDivElement | null>(null);
  const lowerTableRef = useRef<HTMLDivElement | null>(null);
  const prevGrainRef = useRef<string>("week");
  const lastAutoIntervalRef = useRef<string>("");

  const [nhClasses, setNhClasses] = useState<Array<Record<string, any>>>([]);
  const [nhClassOptions, setNhClassOptions] = useState<{
    class_types?: Array<{ label: string; value: string }>;
    class_levels?: Array<{ label: string; value: string }>;
  }>({});
  const [nhModalOpen, setNhModalOpen] = useState(false);
  const [nhDetailsOpen, setNhDetailsOpen] = useState(false);
  const [nhDetailsSelection, setNhDetailsSelection] = useState<Set<string>>(new Set());
  const [nhMessage, setNhMessage] = useState("");
  const [nhForm, setNhForm] = useState<Record<string, any>>(NH_FORM_DEFAULT);
  const [rosterModalOpen, setRosterModalOpen] = useState(false);
  const [rosterSelected, setRosterSelected] = useState<Set<number>>(new Set());
  // The roster is shown 100 rows at a time (review RC5-6): a 5,000-row roster rendered
  // 120,000 inputs, 11 s to open and seconds per keystroke.
  const [rosterPage, setRosterPage] = useState(0);
  const [rosterAction, setRosterAction] = useState<
    "" | "class" | "ftpt" | "loa" | "back" | "term" | "remove" | "tp"
  >("");
  const [rosterActionValue, setRosterActionValue] = useState<Record<string, any>>({});
  // The roster as it is on screen, also between two renders and after the page is left (B11-5).
  const latestRosterRef = useRef<Array<Record<string, any>> | null>(null);
  latestRosterRef.current = tables.emp ?? null;
  const unmountedRef = useRef(false);
  // Cells typed and not yet handed to a save (it waits 600 ms for more typing).
  const rosterTypedRef = useRef(false);
  const rosterSaveTimeoutRef = useRef<number | null>(null);
  const lastRosterSaveAtRef = useRef<number | null>(null);
  const rosterSavingRef = useRef(false);
  // When each locally-edited table last changed on screen. A table reload that
  // started before that moment must not overwrite it with older server rows.
  const localEditAtRef = useRef<Record<string, number>>({});
  const pushRosterUndo = () => {
    rosterUndoRef.current = [...rosterUndoRef.current, (latestRosterRef.current ?? []).map((row) => ({ ...row }))].slice(-10);
    setRosterUndoCount(rosterUndoRef.current.length);
  };
  // RC5-5: the version of each list the page last read or saved, and the roster as it was
  // then. A roster save sends that version; the server refuses it (409) when a colleague
  // saved in between, instead of deleting their changes.
  const tableVersionRef = useRef<Record<string, string>>({});
  const syncedRosterRef = useRef<string>("[]");
  const noteSync = (name: string, rows: Array<Record<string, any>>, version?: string) => {
    if (version !== undefined) tableVersionRef.current[name] = version;
    if (name === "emp") syncedRosterRef.current = JSON.stringify(rows ?? []);
  };
  const markLocalEdit = (...names: string[]) => {
    const now = Date.now();
    names.forEach((n) => { localEditAtRef.current[n] = now; });
  };
  // Roster saves run one after the other, each with the version the one before it returned: two
  // at once made the page conflict with its own save and lose the second change (B11-V1).
  const rosterQueueRef = useRef<Promise<void>>(Promise.resolve());
  const rosterQueuedRef = useRef(0);
  // Goes up when a conflict is answered: saves still waiting hold the refused rows, and sending
  // them with the newly loaded version would undo the colleague's changes.
  const rosterEpochRef = useRef(0);
  const saveRosterRef = useRef<(rows: Array<Record<string, any>>) => Promise<void>>(async () => {});
  const queueRoster = <T,>(job: () => Promise<T>): Promise<T> => {
    rosterQueuedRef.current += 1;
    const run = rosterQueueRef.current.then(job).finally(() => { rosterQueuedRef.current -= 1; });
    rosterQueueRef.current = run.then(() => {}, () => {});
    return run;
  };
  const queueRosterSave = (rows: Array<Record<string, any>>) => {
    const epoch = rosterEpochRef.current;
    void queueRoster(async () => {
      if (epoch === rosterEpochRef.current) await saveRosterRef.current(rows);
    });
  };
  const clearTypedRoster = () => {
    if (rosterSaveTimeoutRef.current) window.clearTimeout(rosterSaveTimeoutRef.current);
    rosterSaveTimeoutRef.current = null;
    rosterTypedRef.current = false;
  };
  const saveTypedRoster = () => {
    if (!rosterTypedRef.current) return;
    clearTypedRoster();
    queueRosterSave(latestRosterRef.current ?? []);
  };
  /** Shows these roster rows and saves them. */
  const putRoster = (rows: Array<Record<string, any>>) => {
    clearTypedRoster();
    markLocalEdit("emp");
    latestRosterRef.current = rows;
    setTables((prev) => ({ ...prev, emp: rows }));
    queueRosterSave(rows);
  };
  // Lists (roster, uploads, notes) whose last load failed: not shown as empty (B11-4).
  const [failedLists, setFailedLists] = useState<string[]>([]);
  const lastRosterSavedRowsRef = useRef<Array<Record<string, any>>>([]);
  const lastBulkSaveAtRef = useRef<number | null>(null);
  const bulkSavingRef = useRef(false);
  const lastBulkSavedRowsRef = useRef<Array<Record<string, any>>>([]);
  const [tpTab, setTpTab] = useState<"tp-transfer" | "tp-promo" | "tp-both">("tp-transfer");
  const [tpForm, setTpForm] = useState<Record<string, any>>({
    biz_area: "",
    sub_biz_area: "",
    lob: "",
    site: "",
    transfer_type: "perm",
    new_class: false,
    class_ref: "",
    date_from: "",
    date_to: ""
  });
  const [promoForm, setPromoForm] = useState<Record<string, any>>({
    promo_type: "perm",
    role: "",
    date_from: "",
    date_to: ""
  });
  const [twpForm, setTwpForm] = useState<Record<string, any>>({
    biz_area: "",
    sub_biz_area: "",
    lob: "",
    site: "",
    transfer_type: "perm",
    new_class: false,
    class_ref: "",
    role: "",
    date_from: "",
    date_to: ""
  });
  const [tpOptions, setTpOptions] = useState<{
    business_areas: string[];
    sub_business_areas: string[];
    channels: string[];
    sites: string[];
  }>({ business_areas: [], sub_business_areas: [], channels: [], sites: [] });
  const [rosterForm, setRosterForm] = useState<Record<string, any>>({
    brid: "",
    name: "",
    ftpt_status: "Full-time",
    role: "Agent",
    production_start: "",
    team_leader: "",
    avp: "",
    ftpt_hours: "",
    work_status: "Production",
    current_status: "Production",
    hire_date: "",
    terminate_date: "",
    class_ref: "",
    training_start: "",
    training_end: "",
    nesting_start: "",
    nesting_end: "",
    site: "",
    biz_area: "",
    sub_biz_area: "",
    lob: "",
    loa_date: "",
    back_from_loa_date: ""
  });

  const isRollup = Boolean(rollupBa);
  const planChannel = String(planMeta?.channel || "").split(",")[0].trim().toLowerCase();
  const ahtApplies = String(planMeta?.plan_type || "Volume Based") === "Volume Based";
  const isFteDemandPlan = String(planMeta?.plan_type || "") === "FTE Demand Based";
  const isBackOffice = ["back office", "backoffice", "bo"].includes(planChannel);
  const isHistory = String(planMeta?.status || "").toLowerCase() === "history";
  // The server's own write check (RC11-3): a viewer or recruiter, or a planner of another area,
  // sees the plan read-only instead of edits that Save then refuses.
  const canWrite = (planMeta as (PlanRecord & { can_edit?: boolean }) | null)?.can_edit !== false;
  // Two questions, two flags (RC12-2/3): editLocked = "may this user change the plan?" (gates
  // edits only); isHistory = "is it a frozen History plan?" (also gates what-ifs, approvals and
  // drift, which the server refuses there). Exports and analysis are never gated.
  const editLocked = isHistory || !canWrite;
  const lockedReason = isHistory ? "Plan is locked (history)."
    : `You can view this plan. Changes need a planner in ${planMeta?.business_area || "its business area"}.`;
  const activeConfig = useMemo(() => TABLES.find((t) => t.key === activeTab) ?? TABLES[0], [activeTab]);
  const activeRows = tables[activeConfig.key] ?? [];
  const filteredRows = useMemo(
    () => filterRowsByDateRange(activeRows, viewFrom, viewTo),
    [activeRows, viewFrom, viewTo]
  );
  const filteredUpperRows = useMemo(
    () => filterRowsByDateRange(upperRows, viewFrom, viewTo),
    [upperRows, viewFrom, viewTo]
  );
  // Summary card view: "table" (with per-row trend lines) or "chart". Remembered per browser.
  const [summaryView, setSummaryView] = useState<"table" | "chart">("table");
  useEffect(() => {
    const saved = typeof window !== "undefined" ? window.localStorage.getItem("cap.plan.summaryView") : null;
    if (saved === "chart" || saved === "table") setSummaryView(saved);
  }, []);
  const chooseSummaryView = (view: "table" | "chart") => {
    setSummaryView(view);
    try {
      window.localStorage.setItem("cap.plan.summaryView", view);
    } catch {
      /* storage unavailable */
    }
  };
  const summaryChart = useMemo(() => {
    const rows = filteredUpperRows;
    const find = (...names: string[]) => names.map((nm) => rows.find((r) => String(r.metric) === nm)).find(Boolean);
    const reqRow = find("FTE Required (#)", "FTE Required @ Forecast Volume", "Headcount Required With Shrinkage (#)");
    const supRow = find("Projected Supply HC");
    if (!reqRow || !supRow) return null;
    const needRow = find("Hiring Need (#)");
    const prodRow = find("Productive FTE Required (#)", "Billable FTE Required (#)");
    const periods = Object.keys(reqRow).filter((k) => DATE_KEY_RE.test(k)).sort();
    const num = (row: Record<string, any> | undefined, k: string) => numOrNull(row?.[k]);
    return {
      periods,
      series: {
        required: periods.map((k) => num(reqRow, k)),
        supply: periods.map((k) => num(supRow, k)),
        hiringNeed: needRow ? periods.map((k) => num(needRow, k)) : undefined,
        productive: prodRow && prodRow !== reqRow ? periods.map((k) => num(prodRow, k)) : undefined
      },
      // The service level and ASA the projected supply gives (Voice/Chat/Outbound Erlang; Back Office: % within TAT).
      extras: [["Projected Service Level", "Projected service level", "%", 1], ["Projected ASA (s)", "Projected ASA", " s", 0],
        ["Projected Abandon %", "Projected abandon", "%", 1]]
        .map(([metric, label, suffix, digits]) => ({ row: find(String(metric)), label: String(label), suffix: String(suffix), digits: Number(digits) }))
        .filter((e) => e.row)
        .map((e) => ({ label: e.label, suffix: e.suffix, digits: e.digits, values: periods.map((k) => num(e.row, k)) }))
    };
  }, [filteredUpperRows]);
  const rebalanceRows = useMemo(() => xskillPreview?.rebalancing ?? [], [xskillPreview?.rebalancing]);
  const scopeBalanceRows = useMemo(() => xskillPreview?.scope_balance ?? [], [xskillPreview?.scope_balance]);
  const orgHiring = xskillPreview?.org_hiring ?? {};
  const lockCriticalTeamChoices = useMemo(() => {
    const merged = new Map<string, string>();
    criticalTeamOptions.forEach((option) => merged.set(option.value, option.label));
    (whatIf.lockCriticalTeams ?? []).forEach((value) => {
      const key = String(value || "").trim();
      if (key && !merged.has(key)) merged.set(key, key);
    });
    return Array.from(merged.entries()).map(([value, label]) => ({ value, label }));
  }, [criticalTeamOptions, whatIf.lockCriticalTeams]);
  const canEdit = EDITABLE_TABLES.has(activeConfig.key) && (grain === "week" || grain === "month" || grain === "day")
    && !isRollup && !editLocked && viewLevel === "plan";
  const editableColumns = useMemo(() => {
    const cols = new Set<string>();
    filteredRows.forEach((row) => {
      Object.keys(row || {}).forEach((key) => cols.add(key));
    });
    return Array.from(cols).filter(
      (key) => key.toLowerCase() !== "metric" && !key.startsWith("__")
    );
  }, [filteredRows]);

  const planName = planMeta?.plan_name || (planId ? `Plan ${planId}` : "Plan Detail");
  // Nothing until the plan is loaded: a missing plan is not an "Alternative" (RC11-4).
  const planStatus = planMeta?.status || (isRollup ? "rollup" : "");
  const breadcrumbBa = planMeta?.business_area || rollupBa || "";
  const breadcrumbText = breadcrumbBa
    ? `CAP-CONNECT / Planning Workspace / ${breadcrumbBa}`
    : "CAP-CONNECT / Planning Workspace";
  const breadcrumbLinks = breadcrumbBa
    ? { [breadcrumbBa]: `/plan/ba/${encodeURIComponent(breadcrumbBa)}` }
    : undefined;
  const intervalOptions = useMemo(
    () => buildIntervalOptions(planMeta?.start_week, planMeta?.end_week),
    [planMeta?.start_week, planMeta?.end_week]
  );
  const classRefOptions = useMemo(() => {
    const scopeLabel = [
      planMeta?.business_area,
      planMeta?.sub_business_area,
      planMeta?.channel,
      planMeta?.site
    ]
      .filter(Boolean)
      .join(" > ");
    return (nhClasses || [])
      .map((row) => {
        const cref = String(row?.class_reference ?? row?.class_ref ?? "").trim();
        if (!cref) return null;
        const labelScope = [
          row?.business_area,
          row?.sub_business_area,
          row?.channel,
          row?.site
        ]
          .filter(Boolean)
          .join(" > ");
        const label = labelScope ? `${cref} — ${labelScope}` : `${cref}${scopeLabel ? ` — ${scopeLabel}` : ""}`;
        return { label, value: cref };
      })
      .filter(Boolean) as Array<{ label: string; value: string }>;
  }, [nhClasses, planMeta?.business_area, planMeta?.channel, planMeta?.site, planMeta?.sub_business_area]);
  const classRefScopeMap = useMemo(() => {
    const map = new Map<string, string>();
    (nhClasses || []).forEach((row) => {
      const cref = String(row?.class_reference ?? row?.class_ref ?? "").trim();
      if (!cref) return;
      const scope = [
        row?.business_area,
        row?.sub_business_area,
        row?.channel,
        row?.site
      ]
        .filter(Boolean)
        .join(" > ");
      if (scope) map.set(cref, scope);
    });
    return map;
  }, [nhClasses]);

  const loadPlan = useCallback(async () => {
    if (!planId) return;
    setPlanMissing(false);
    try {
      const res = await apiGet<{ plan?: PlanRecord }>(`/api/planning/plan?plan_id=${planId}`);
      setPlanMeta(res.plan ?? null);
    } catch (error: any) {
      if (error?.status === 404 || error?.status === 403) {
        setPlanMissing(true);
        return;
      }
      notify("error", error?.message || "Could not load plan details.");
    }
  }, [planId, notify]);

  const lastGridGrainRef = useRef("");
  const loadTablesForGrain = useCallback(
    async (targetGrain: string, targetInterval?: string) => {
      if (!planId) return;
      const reqId = tablesReqRef.current + 1;
      tablesReqRef.current = reqId;
      const startedAt = Date.now();
      // Only the lists the calculation does not return (roster, uploaded files, notes): the
      // grids and the summary come from the calculation itself, which runs alongside. Loading
      // their stored copies as well sent ~10 extra requests that queued in front of it
      // (performance pass). A grain change clears the previous grain's grids at once.
      if (lastGridGrainRef.current !== `${targetGrain}|${targetInterval ?? ""}`) {
        lastGridGrainRef.current = `${targetGrain}|${targetInterval ?? ""}`;
        setTables((prev) => {
          const cleared = { ...prev };
          PERSIST_TABLE_KEYS.forEach((t) => { if (!NON_GRAIN_TABLES.has(t)) cleared[t] = []; });
          return cleared;
        });
      }
      const names = PERSIST_TABLE_KEYS.filter((t) => NON_GRAIN_TABLES.has(t));
      const answers = await Promise.all(
        names.map(async (name) => {
          try {
            const res = await apiGet<{ rows?: Array<Record<string, any>>; version?: string; pii_hidden?: boolean }>(
              `/api/planning/plan/table?plan_id=${planId}&name=${name}`
            );
            return { name, rows: res.rows ?? [], version: res.version, piiHidden: Boolean(res.pii_hidden) };
          } catch {
            return null;
          }
        })
      );
      if (tablesReqRef.current === reqId) {
        const { loaded, failed } = splitLoadedLists(names, answers);
        const next: Record<string, Array<Record<string, any>>> = Object.fromEntries(
          Object.values(loaded).map((list) => [list.name, list.rows]));
        setFailedLists(failed);
        if (failed.length && !unmountedRef.current) {
          notify("error", `Could not load the ${failed.map((n) => LIST_LABEL[n]).join(" and the ")}. Refresh to try again.`);
        }
        if (loaded.emp) {
          setRosterPiiHidden(Boolean(loaded.emp.piiHidden));
          // Ticks are row positions: a colleague's save may have moved the rows (B11-7).
          if (loaded.emp.version !== tableVersionRef.current.emp) setRosterSelected(new Set());
        }
        setTables((prev) => {
          const merged = { ...prev, ...next };
          // Locally edited after this load started (e.g. a bulk upload while the
          // reload was in flight): keep what is on screen.
          for (const name of ["emp", "bulk_files", "notes"]) {
            if ((localEditAtRef.current[name] ?? 0) >= startedAt && prev?.[name]) merged[name] = prev[name];
          }
          // Roster changes still to be saved stay, with the version they were made on.
          if (prev?.emp && (rosterTypedRef.current || rosterQueuedRef.current > 0)) merged.emp = prev.emp;
          const lastSaveAt = lastRosterSaveAtRef.current ?? 0;
          const keepRecentRoster = Date.now() - lastSaveAt < 7000 || rosterSavingRef.current;
          if (keepRecentRoster && (next.emp?.length ?? 0) === 0) {
            if ((prev?.emp?.length ?? 0) > 0) {
              merged.emp = prev.emp ?? [];
            } else if (lastRosterSavedRowsRef.current.length > 0) {
              merged.emp = lastRosterSavedRowsRef.current;
            }
          }
          const lastBulkSaveAt = lastBulkSaveAtRef.current ?? 0;
          const keepRecentBulk = Date.now() - lastBulkSaveAt < 7000 || bulkSavingRef.current;
          if (keepRecentBulk && (next.bulk_files?.length ?? 0) === 0) {
            if ((prev?.bulk_files?.length ?? 0) > 0) {
              merged.bulk_files = prev.bulk_files ?? [];
            } else if (lastBulkSavedRowsRef.current.length > 0) {
              merged.bulk_files = lastBulkSavedRowsRef.current;
            }
          }
          // Remember the version only of lists taken from the server (not ones kept from screen).
          for (const list of Object.values(loaded)) {
            if (merged[list.name] === list.rows) noteSync(list.name, list.rows, list.version);
          }
          return merged;
        });
      }
    },
    [notify, planId]
  );

  const loadTablesWithLoader = useCallback(async () => {
    if (!planId || isRollup) return;
    setLoading(true);
    try {
      await loadTablesForGrain(grain, intervalDate);
    } finally {
      setLoading(false);
    }
  }, [grain, intervalDate, isRollup, loadTablesForGrain, planId, setLoading]);

  const computePlanTables = useCallback(async (options?: { silent?: boolean }): Promise<void> => {
    if (!planId) return;
    const runId = ++computeRunRef.current;
    const silent = Boolean(options?.silent);
    if (!silent) {
      computeLoaderRef.current = runId;
      setLoading(true);
    }
    const payload: Record<string, any> = { plan_id: planId, grain, persist: true };
    if (grain === "interval" && intervalDate) {
      payload.interval_date = intervalDate;
    }

    const run = async (): Promise<void> => {
      try {
        // Busy right after a restart (other calculations running): wait and try again (RC7-4).
        const res = await retryWhenBusy(() => apiPost<PlanComputeResponse>("/api/planning/plan/detail/compute", payload));
        // This plan's numbers never go under a roll-up's name (B11-3).
        if (runId !== computeRunRef.current || viewLevelRef.current !== "plan") return;
        const resGrain = String(res.data?.grain || "").toLowerCase();
        if (resGrain && resGrain !== String(grain).toLowerCase()) return;
        if (res.data?.tables) {
          setTables((prev) => {
            const next = { ...prev, ...(res.data?.tables ?? {}) };
            if ((prev?.emp?.length ?? 0) > 0 && (next?.emp?.length ?? 0) === 0) {
              next.emp = prev.emp ?? [];
            }
            // Keep unsaved edits to editable tables (attr/ratio/seat); a
            // background recompute must not silently overwrite them.
            dirtyEditableKeysRef.current.forEach((key) => {
              if ((prev?.[key]?.length ?? 0) > 0) {
                next[key] = prev[key];
              }
            });
            return next;
          });
        }
        setUpperRows(res.data?.upper ?? []);
        setPlanCost(((res.data as any)?.cost as PlanCost | undefined) ?? null);
        if (String(res.data?.grain || "") !== "interval") {
          const m = (res.data as any)?.meta ?? {};
          setSupplyMeta({ tenure: Boolean(m.tenure_attrition), warnings: Array.isArray(m.warnings) ? m.warnings.map(String) : [],
                          topics: Array.isArray(m.warning_topics) ? m.warning_topics.map(String) : [] });
          setQueueModel(Array.isArray(m.queue_model) ? (m.queue_model as QueueModelNote[]) : []);
          if (String(res.data?.grain || "") === "day" && Array.isArray(m.non_working_days)) {
            const rates: Record<string, Set<string>> = {};
            Object.entries((m.rate_metrics ?? {}) as Record<string, unknown>).forEach(([t, list]) => {
              rates[t] = new Set(Array.isArray(list) ? list.map(String) : []);
            });
            setDayLocks({ days: new Set(m.non_working_days.map(String)), rates });
          } else {
            setDayLocks(null);
          }
        }
        if (String(res.data?.grain || "") === "interval") {
          const meta = (res.data as any)?.meta ?? null;
          setIntervalMeta(meta);
          // Open on a day the uploaded interval demand covers (today or later first).
          const days: string[] = Array.isArray(meta?.interval_days) ? meta.interval_days : [];
          if (meta && !meta.has_interval_demand && days.length && !intervalAutoPickedRef.current) {
            intervalAutoPickedRef.current = true;
            const today = toIsoDate(new Date());
            setIntervalDate(days.find((d) => d >= today) ?? days[days.length - 1]);
          }
        }
      } finally {
        if (runId === computeLoaderRef.current) setLoading(false);
      }
    };

    const task: Promise<void> = computeQueueRef.current.then(run);
    computeQueueRef.current = task.catch(() => {});
    return task;
  }, [grain, intervalDate, planId, setLoading]);

  const warmPlanCompute = useCallback(async (options?: { silent?: boolean }) => {
    if (!planId || isRollup) return;
    try {
      await computePlanTables(options);
    } catch (error: any) {
      if (error?.name === "AbortError") return;
      notify("error", error?.message || "Plan detail calculations failed.");
    }
  }, [computePlanTables, isRollup, notify, planId]);
  // For a roster save that ends after the grain was changed: the calculation of the grain on screen.
  const warmPlanComputeRef = useRef(warmPlanCompute);
  warmPlanComputeRef.current = warmPlanCompute;

  /** The numbers of the chosen roll-up view. A failure is thrown to the caller. */
  const loadRollupView = useCallback(async () => {
    if (!planId || isRollup || viewLevel === "plan") return;
    const run = ++rollupRunRef.current;
    setLoading(true);
    try {
      const res = await apiPost<{ data: { upper: Array<Record<string, any>>; tables: Record<string, Array<Record<string, any>>>; label: string; value: string;
        plans: Array<{ id: number; plan_name: string }>; cost?: RollupCost; alternatives_excluded?: number; replaces_plan?: { id: number; plan_name: string } | null } }>("/api/planning/plan/rollup-view", { plan_id: planId, level: viewLevel, grain });
      if (run !== rollupRunRef.current) return;
      setTables((prev) => ({ ...prev, ...res.data.tables }));
      setUpperRows(res.data.upper);
      setRollupCost(res.data.cost ?? null);
      setRollupInfo({ label: res.data.label, value: res.data.value, plans: res.data.plans, alternatives: res.data.alternatives_excluded ?? 0,
        replaces: res.data.replaces_plan ?? null });
    } catch (error) {
      if (run === rollupRunRef.current) throw error;
    } finally {
      if (run === rollupRunRef.current) setLoading(false);
    }
  }, [grain, isRollup, planId, setLoading, viewLevel]);

  const loadRollupTables = useCallback(async () => {
    if (!rollupBa) return;
    try {
      const res = await apiPost<{
        data?: { tables?: Record<string, Array<Record<string, any>>>; upper?: Array<Record<string, any>>; cost?: RollupCost };
      }>("/api/planning/rollup", { business_area: rollupBa, grain: "week" });
      // Merge rather than replace so rebalance-preview tables (xskill/
      // xskill_balance) written into the same map aren't clobbered.
      setTables((prev) => ({ ...prev, ...(res.data?.tables ?? {}) }));
      setUpperRows(res.data?.upper ?? []);
      setRollupCost(res.data?.cost ?? null);
    } catch (error: any) {
      notify("error", error?.message || "Could not load rollup data.");
    }
  }, [notify, rollupBa]);

  const loadNewHireClasses = useCallback(async () => {
    if (!planId || isRollup) return;
    try {
      const res = await apiGet<{
        rows?: Array<Record<string, any>>;
        class_types?: Array<{ label: string; value: string }>;
        class_levels?: Array<{ label: string; value: string }>;
      }>(`/api/planning/plan/new-hire/classes?plan_id=${planId}`);
      setNhClasses(res.rows ?? []);
      setNhClassOptions({
        class_types: res.class_types ?? [],
        class_levels: res.class_levels ?? []
      });
    } catch (error: any) {
      notify("error", error?.message || "Could not load new hire classes.");
    }
  }, [isRollup, notify, planId]);

  const loadTpOptions = useCallback(
    async (ba?: string, sba?: string) => {
      try {
        const query = new URLSearchParams();
        if (ba) query.set("ba", ba);
        if (sba) query.set("sba", sba);
        const res = await apiGet<{
          business_areas?: string[];
          sub_business_areas?: string[];
          channels?: string[];
          sites?: string[];
        }>(`/api/forecast/headcount/options?${query.toString()}`);
        setTpOptions({
          business_areas: res.business_areas ?? [],
          sub_business_areas: res.sub_business_areas ?? [],
          channels: res.channels ?? [],
          sites: res.sites ?? []
        });
      } catch {
        setTpOptions({ business_areas: [], sub_business_areas: [], channels: [], sites: [] });
      }
    },
    []
  );

  const loadCriticalTeamOptions = useCallback(async () => {
    const params = new URLSearchParams();
    if (planMeta?.business_area) params.set("ba", String(planMeta.business_area));
    if (planMeta?.sub_business_area) params.set("sba", String(planMeta.sub_business_area));
    if (planMeta?.channel) {
      const ch = String(planMeta.channel)
        .split(",")
        .map((v) => v.trim())
        .filter(Boolean)[0];
      if (ch) params.set("ch", ch);
    }
    if (planMeta?.site) params.set("site", String(planMeta.site));
    if (planMeta?.location) params.set("location", String(planMeta.location));
    try {
      const res = await apiGet<{ options?: string[] }>(
        `/api/forecast/settings/critical-team-options${params.toString() ? `?${params.toString()}` : ""}`
      );
      const next = (res.options ?? [])
        .map((value) => String(value || "").trim())
        .filter(Boolean)
        .map((value) => ({ label: value, value }));
      setCriticalTeamOptions(next);
    } catch {
      setCriticalTeamOptions([]);
    }
  }, [planMeta?.business_area, planMeta?.channel, planMeta?.location, planMeta?.site, planMeta?.sub_business_area]);

  const loadRebalancePreview = useCallback(
    async (policy?: Partial<WhatIfState>) => {
      if (!planId && !rollupBa) return;
      // Only the Borrow / Lend tab shows it: computing every plan in scope on each plan
      // open kept the server busy for seconds (RC-3). Opening the tab loads it.
      if (activeTabRef.current !== "xskill") return;
      setXskillLoading(true);
      try {
        const eff = Number(policy?.xskillEfficiencyPct ?? whatIf.xskillEfficiencyPct);
        const lend = Number(policy?.xskillMaxLendPct ?? whatIf.xskillMaxLendPct);
        const lockTeams = Array.isArray(policy?.lockCriticalTeams)
          ? policy?.lockCriticalTeams ?? []
          : whatIf.lockCriticalTeams;
        const enabled =
          policy?.rebalanceEnabled !== undefined ? Boolean(policy.rebalanceEnabled) : Boolean(whatIf.rebalanceEnabled);
        const grainMap: Record<string, string> = {
          week: "W",
          day: "D",
          month: "M",
          interval: "D"
        };
        const payload: Record<string, any> = {
          grain: grainMap[String(grain || "week")] || "D",
          start_date: planMeta?.start_week,
          end_date: planMeta?.end_week,
          policy: {
            cross_skill_efficiency_pct: (Number.isFinite(eff) ? eff : WHATIF_DEFAULT.xskillEfficiencyPct) / 100,
            max_lend_pct: enabled
              ? (Number.isFinite(lend) ? lend : WHATIF_DEFAULT.xskillMaxLendPct) / 100
              : 0,
            lock_critical_teams: (lockTeams ?? []).map((v) => String(v || "").trim()).filter(Boolean),
            cross_site: xskillCrossSite
          }
        };
        if (planId) {
          payload.plan_id = planId;
        } else if (rollupBa) {
          payload.rollup_ba = rollupBa;
        }
        const res = await apiPost<{ status?: string; workforce?: WorkforcePreview }>(
          "/api/planning/plan/rebalancing",
          payload
        );
        const workforce = res.workforce ?? {};
        setXskillPreview(workforce);
        setTables((prev) => ({
          ...prev,
          xskill: workforce.rebalancing ?? [],
          xskill_balance: workforce.scope_balance ?? []
        }));
      } catch (error: any) {
        notify("error", error?.message || "Could not load rebalancing preview.");
      } finally {
        setXskillLoading(false);
      }
    },
    [grain, notify, planId, planMeta?.end_week, planMeta?.start_week, rollupBa, whatIf.lockCriticalTeams, whatIf.rebalanceEnabled, whatIf.xskillEfficiencyPct, whatIf.xskillMaxLendPct, xskillCrossSite]
  );

  // Opt-in cross-skill optimiser: min-cost transportation that prefers in-BA/
  // in-channel lends. Does not change the default greedy preview.
  const handleOptimizeRebalance = async () => {
    if (!planId && !rollupBa) return;
    setOptimizeBusy(true);
    try {
      const grainMap: Record<string, string> = { week: "W", day: "D", month: "M", interval: "D" };
      const eff = Number(whatIf.xskillEfficiencyPct);
      const lend = Number(whatIf.xskillMaxLendPct);
      const payload: Record<string, any> = {
        grain: grainMap[String(grain || "week")] || "D",
        start_date: planMeta?.start_week,
        end_date: planMeta?.end_week,
        optimize: true,
        policy: {
          cross_skill_efficiency_pct: (Number.isFinite(eff) ? eff : WHATIF_DEFAULT.xskillEfficiencyPct) / 100,
          max_lend_pct: whatIf.rebalanceEnabled
            ? (Number.isFinite(lend) ? lend : WHATIF_DEFAULT.xskillMaxLendPct) / 100
            : 0,
          lock_critical_teams: (whatIf.lockCriticalTeams ?? []).map((v) => String(v || "").trim()).filter(Boolean),
          cross_site: xskillCrossSite
        }
      };
      if (planId) payload.plan_id = planId;
      else if (rollupBa) payload.rollup_ba = rollupBa;
      const res = await apiPost<{ workforce?: WorkforcePreview }>("/api/planning/plan/rebalancing", payload);
      const wf = res.workforce ?? {};
      setOptimizedRebalance({
        moves: wf.rebalancing_optimized ?? [],
        summary: wf.optimizer_summary ?? {}
      });
    } catch (error: any) {
      notify("error", error?.message || "Could not optimise transfers.");
    } finally {
      setOptimizeBusy(false);
    }
  };

  const loadWhatIf = useCallback(async () => {
    if (!planId || isRollup) return;
    try {
      const res = await apiGet<{ overrides?: Record<string, any> }>(
        `/api/planning/plan/whatif?plan_id=${planId}`
      );
      const overrides = res.overrides ?? {};
      const toPct = (value: any, fallback: number) => {
        const num = Number(value);
        if (!Number.isFinite(num)) return fallback;
        return num <= 1 ? num * 100 : num;
      };
      setWhatIf({
        ahtDelta: Number(overrides.aht_delta ?? 0),
        shrinkDelta: Number(overrides.shrink_delta ?? 0),
        attrDelta: Number(overrides.attr_delta ?? 0),
        volDelta: Number(overrides.vol_delta ?? 0),
        fteDelta: Number(overrides.fte_delta ?? 0),
        deflectionDelta: Number(overrides.deflection_delta ?? 0),
        backlogCarryover: Boolean(overrides.backlog_carryover ?? false),
        rebalanceEnabled: Boolean(overrides.rebalance_enabled ?? true),
        xskillEfficiencyPct: toPct(
          overrides.cross_skill_efficiency_pct ?? overrides.xskill_efficiency_pct,
          WHATIF_DEFAULT.xskillEfficiencyPct
        ),
        xskillMaxLendPct: toPct(
          overrides.max_lend_pct ?? overrides.xskill_max_lend_pct,
          WHATIF_DEFAULT.xskillMaxLendPct
        ),
        lockCriticalTeams: Array.isArray(overrides.lock_critical_teams)
          ? overrides.lock_critical_teams.map((v: any) => String(v || "").trim()).filter(Boolean)
          : []
      });
    } catch {
      setWhatIf(WHATIF_DEFAULT);
    }
  }, [isRollup, planId]);

  const refreshAll = useCallback(async () => {
    setLoading(true);
    try {
      if (rollupBa) {
        await loadRollupTables();
      } else {
        if (viewLevel !== "plan") {
          await loadRollupView();
        } else {
          if (failedLists.length) await loadTablesForGrain(grain, intervalDate);
          await computePlanTables();
        }
        await loadPlan();
      }
      setMessage("Refreshed.");
    } catch (error: any) {
      if (error?.name === "AbortError") return;
      notify("error", error?.message || "Could not refresh plan.");
    } finally {
      setLoading(false);
    }
  }, [computePlanTables, failedLists, grain, intervalDate, loadPlan, loadRollupTables, loadRollupView, loadTablesForGrain, notify, rollupBa, setLoading, viewLevel]);

  /** A colleague saved the roster after this page read it: offer to load their version. The
   * question opens on Cancel: Enter in the browser's confirm discarded the planner's changes
   * (RC11-9). */
  const [conflictAsk, setConflictAsk] = useState<{ message: string; answer: (yes: boolean) => void } | null>(null);
  // Leaving the page with the question open settles it as "keep mine", so the save never hangs.
  const conflictAskRef = useRef(conflictAsk);
  conflictAskRef.current = conflictAsk;
  useEffect(() => () => conflictAskRef.current?.answer(false), []);
  const resolveRosterConflict = useCallback(async (message: string) => {
    if (unmountedRef.current) {   // the page was left: nobody can answer
      notify("warning", "Roster not saved: it was changed by someone else. Open the plan again to see their changes.");
      return;
    }
    // A second conflict while the dialog is open settles the first as "keep mine"; each call
    // clears the dialog only if it still shows its own question (reviews on #125). The settle
    // happens outside the state updater, and an answer counts once.
    const prev = conflictAskRef.current;
    let ask: { message: string; answer: (yes: boolean) => void } | null = null;
    const reload = await new Promise<boolean>((resolve) => {
      let settled = false;
      ask = { message, answer: (yes: boolean) => { if (!settled) { settled = true; resolve(yes); } } };
      conflictAskRef.current = ask;
      prev?.answer(false);
      setConflictAsk(ask);
    });
    setConflictAsk((cur) => (cur === ask ? null : cur));
    if (conflictAskRef.current === ask) conflictAskRef.current = null;
    rosterEpochRef.current += 1;
    if (!reload || !planId) {
      notify("warning", "Roster not saved: it was changed by someone else. Reload the plan to see their changes.");
      return;
    }
    try {
      const res = await apiGet<{ rows?: Array<Record<string, any>>; version?: string }>(
        `/api/planning/plan/table?plan_id=${planId}&name=emp`
      );
      const rows = res.rows ?? [];
      clearTypedRoster();
      noteSync("emp", rows, res.version);
      setFailedLists((prev) => prev.filter((name) => name !== "emp"));
      latestRosterRef.current = rows;
      setTables((prev) => ({ ...prev, emp: rows }));
      setRosterSelected(new Set());   // ticks are row positions (B11-7)
      notify("success", "Loaded the latest roster. Make your roster changes again and save.");
    } catch (error: any) {
      notify("error", error?.message || "Could not load the roster.");
    }
  }, [notify, planId]);

  const saveAll = useCallback(async (): Promise<boolean> => {
    if (!planId || isRollup) return false;
    // A typed value that could be read two ways is named before anything is saved (RC9-8).
    // "12%" is read in its row's unit; a % in a row not measured in percent is refused (RB10-7).
    const unclear = unreadableEdits(pendingEditsRef.current, (raw, metric) =>
      misplacedPercent(metric, raw) ? { value: null, ambiguous: false } : cleanNumberIn(raw.replace(/%$/, ""), null));
    if (unclear.length) {
      notify("warning", `Not saved: ${unclear.length} value(s) are not numbers this grid can read (${unclear.slice(0, 2).join("; ")}${unclear.length > 2 ? `; and ${unclear.length - 2} more` : ""}). Type plain numbers, e.g. 1250 or 1.25; % only in percent rows such as Shrinkage.`);
      return false;
    }
    setLoading(true);
    try {
      // Grids: only the cells the planner changed, with the grain they were typed at
      // (the server spreads month/day values onto weeks). Never whole grids, so a
      // day/month view or a personal what-if can never become plan values (RC-5).
      const bodies = saveBodies(Number(planId), grain, pendingEditsRef.current);
      const skipped: string[] = [];
      // A week shared by two months is a working-day-weighted mix: the other month can move too (RB6-5).
      const alsoChanged: string[] = [];
      const rosterWarnings: string[] = [];
      for (const body of bodies) {
        const res = await apiPost<{ skipped?: { metric: string; period: string }[]; also_changed?: { metric: string; month: string }[] }>(
          "/api/planning/plan/table", body);
        (res?.skipped ?? []).forEach((c) => skipped.push(`${c.metric} ${c.period}`));
        (res?.also_changed ?? []).forEach((c) => alsoChanged.push(`${c.metric} ${c.month}`));
      }
      // The roster only when it changed on this page, with the version it was read at
      // (RC5-5). Notes and the bulk upload list are saved as they are added.
      const rosterOk = await queueRoster(async () => {
        const roster = latestRosterRef.current ?? [];
        if (JSON.stringify(roster) === syncedRosterRef.current) return true;
        try {
          const res = await apiPost<{ version?: string; warnings?: string[] }>("/api/planning/plan/table", {
            plan_id: planId,
            name: "emp",
            rows: roster,
            base_version: tableVersionRef.current.emp ?? ""
          });
          noteSync("emp", roster, res?.version);
          (res?.warnings ?? []).forEach((w) => rosterWarnings.push(w));
          return true;
        } catch (error: any) {
          if (error?.status !== 409) throw error;
          // Grid values above were saved; only the roster was refused.
          dirtyEditableKeysRef.current.clear();
          setPendingEdits({});
          pendingEditsRef.current = {};
          await resolveRosterConflict(error.message);
          return false;
        }
      });
      if (!rosterOk) return false;
      dirtyEditableKeysRef.current.clear();
      setPendingEdits({});
      pendingEditsRef.current = {};
      setMessage("Saved.");
      notify("success", bodies.length ? "Plan saved." : "Plan saved (no grid values changed).");
      if (alsoChanged.length) {
        notify("warning", `Also changed (a week is shared with the month you edited): ${[...new Set(alsoChanged)].slice(0, 4).join(", ")}.`);
      }
      if (skipped.length) {
        notify("warning", `Not saved (not a working day; rates are set for working days only): ${skipped.slice(0, 5).join(", ")}${skipped.length > 5 ? ` and ${skipped.length - 5} more` : ""}.`);
      }
      rosterWarnings.forEach((w) => notify("warning", w));
      if (bodies.length) void warmPlanCompute();
      return true;
    } catch (error: any) {
      notify("error", error?.message || "Could not save plan.");
      return false;
    } finally {
      setLoading(false);
    }
  }, [grain, isRollup, notify, planId, resolveRosterConflict, setLoading, warmPlanCompute]);

  const discardEdits = useCallback(() => {
    dirtyEditableKeysRef.current.clear();
    setPendingEdits({});
    pendingEditsRef.current = {};
  }, []);

  /** Runs ``proceed`` now, or after the planner chose Save or Discard for pending edits (RC-6). */
  const confirmLeave = useCallback((proceed: () => void) => {
    if (countEdits(pendingEditsRef.current) === 0) {
      proceed();
      return;
    }
    setLeavePrompt({ proceed });
  }, []);

  const loadScopeOptions = useCallback(async () => {
    if (!planId) return;
    try {
      const res = await apiGet<{ options?: PlanOption[] }>(`/api/planning/plan/scope-options?plan_id=${planId}`);
      setScopeOptions(res.options ?? []);
      setCompareBaselineId("");
      apiGet<{ baselines: Baseline[] }>(`/api/planning/plan/baselines?plan_id=${planId}`)
        .then((b) => {
          setCompareBaselines(b.baselines ?? []);
          // No other plans: start on the newest baseline so the dialog can compare at once.
          if (!res.options?.length && b.baselines?.length) setCompareBaselineId(b.baselines[0].id);
        })
        .catch(() => setCompareBaselines([]));
      if (res.options?.length) {
        setSwitchPlanId(res.options[0].id);
        setComparePlanId(res.options[0].id);
      } else {
        setSwitchPlanId("");
        setComparePlanId("");
      }
    } catch (error: any) {
      notify("error", error?.message || "Could not load plan options.");
    }
  }, [notify, planId]);

  const loadDebugInfo = useCallback(async () => {
    if (!planId || isRollup) return;
    setDebugError("");
    try {
      const res = await apiGet<any>(`/api/planning/plan/debug?plan_id=${planId}`);
      setDebugInfo(res);
      const depChanged = Array.isArray(res?.dep_changed) ? res.dep_changed : [];
      if (depChanged.length) {
        setLastRecomputeCause(depChanged.map((val: any) => String(val)));
      }
    } catch (error: any) {
      setDebugInfo(null);
      setDebugError(error?.message || "Could not load debug info.");
    }
  }, [isRollup, planId]);

  useEffect(() => {
    if (isRollup || !planId) return;
    void loadPlan();
  }, [isRollup, loadPlan, planId]);

  useEffect(() => {
    if (!isRollup) return;
    setPlanMeta({
      id: 0,
      plan_name: `${rollupBa} (Roll-up)`,
      business_area: rollupBa,
      status: "rollup"
    });
    void loadRollupTables();
  }, [loadRollupTables, isRollup, rollupBa]);

  useEffect(() => {
    if (isRollup) return;
    void loadNewHireClasses();
    void loadWhatIf();
  }, [isRollup, loadNewHireClasses, loadWhatIf]);

  useEffect(() => {
    if (isRollup) return;
    if (!planMeta) return;
    void loadCriticalTeamOptions();
  }, [isRollup, loadCriticalTeamOptions, planMeta]);

  useEffect(() => {
    if (!planMeta && !isRollup) return;
    if (activeTab !== "xskill") return;
    void loadRebalancePreview();
  }, [activeTab, isRollup, loadRebalancePreview, planMeta, planId, rollupBa]);

  useEffect(() => {
    if (rosterAction !== "tp") return;
    // The plan's own scope as a whole: filling single blanks put its sub area under another
    // business area (B11-15). The options are those of the form on screen.
    const own = {
      biz_area: planMeta?.business_area || "",
      sub_biz_area: planMeta?.sub_business_area || "",
      lob: planMeta?.channel || "",
      site: planMeta?.site || ""
    };
    setTpForm((prev) => (prev.biz_area ? prev : { ...prev, ...own }));
    setTwpForm((prev) => (prev.biz_area ? prev : { ...prev, ...own }));
    const form = tpTab === "tp-both" ? twpForm : tpForm;
    const shown = form.biz_area ? form : own;
    void loadTpOptions(shown.biz_area || undefined, shown.sub_biz_area || undefined);
  }, [loadTpOptions, planMeta?.business_area, planMeta?.channel, planMeta?.site, planMeta?.sub_business_area, rosterAction, tpTab]);

  useEffect(() => {
    if (!intervalOptions.length || grain !== "interval") {
      prevGrainRef.current = grain;
      return;
    }
    const yesterday = toIsoDate(getYesterdayDate());
    const hasYesterday = intervalOptions.some((option) => option.value === yesterday);
    const isValid = intervalOptions.some((option) => option.value === intervalDate);
    const enteringInterval = prevGrainRef.current !== "interval";
    const shouldAuto =
      enteringInterval || !intervalDate || !isValid || intervalDate === lastAutoIntervalRef.current;
    if (hasYesterday && shouldAuto && intervalDate !== yesterday) {
      lastAutoIntervalRef.current = yesterday;
      setIntervalDate(yesterday);
      prevGrainRef.current = grain;
      return;
    }
    if (!intervalDate || !isValid) {
      const fallback = intervalOptions[0]?.value || "";
      if (fallback) {
        lastAutoIntervalRef.current = fallback;
        setIntervalDate(fallback);
      }
    }
    prevGrainRef.current = grain;
  }, [grain, intervalDate, intervalOptions]);

  useEffect(() => {
    if (!planId || isRollup || viewLevel === "plan") return;
    // The roll-up's rows replace this plan's: coming back to the plan clears them (B11-3).
    lastGridGrainRef.current = "";
    loadRollupView().catch((error: any) => notify("error", error?.message || "Could not load the roll-up."));
    // Leaving the view or the page while it loads: its answer is dropped and the loader closed (B11-V2).
    return () => {
      rollupRunRef.current += 1;
      setLoading(false);
    };
  }, [isRollup, loadRollupView, notify, planId, setLoading, viewLevel]);

  useEffect(() => {
    if (!planId || isRollup || viewLevel !== "plan") return;
    if (grain === "interval" && !intervalDate) return;
    // A deliberate grain/interval change reloads tables from the store, so any
    // unsaved editable edits are intentionally dropped here — clear the dirty
    // set so they don't get "stuck" protecting stale values after reload.
    dirtyEditableKeysRef.current.clear();
    // Back from a roll-up: its summary must not stay under this plan's name if the calculation fails.
    if (!lastGridGrainRef.current) setUpperRows([]);
    void loadTablesWithLoader();
    void warmPlanCompute();
    setRollupInfo(null);
    setRollupCost(null);
  }, [grain, intervalDate, isRollup, loadTablesWithLoader, warmPlanCompute, planId, viewLevel]);

  useEffect(() => {
    if (grain === "day" || grain === "interval") {
      setOptionsOpen(false);
    }
  }, [grain]);

  // Scroll each grid to the current period once per plan, grain, tab, date range and set of
  // columns. Typing rebuilds the rows (same columns) and must not move the view: it used to
  // jump back to the current period on every keystroke and, in the windowed Day grid, unmount
  // the cell being edited (RC8-2).
  const autoScrolledRef = useRef<{ upper: string | null; lower: string | null }>({ upper: null, lower: null });
  useEffect(() => {
    if (grain === "interval" && !intervalDate) return;
    const base = [planId, grain, intervalDate, activeTab, viewFrom, viewTo].join("|");
    const sig = (keys: string[]) => `${base}|${keys.length}|${keys[0] ?? ""}|${keys[keys.length - 1] ?? ""}`;
    const done = autoScrolledRef.current;
    const targetDate = targetDateForGrain(grain);
    // Interval view: both grids open on the same first slot with demand (RC10-8), not on 00:00.
    const ivl = grain === "interval";
    const busy = ivl ? firstBusySlot(filteredUpperRows) ?? firstBusySlot(filteredRows) : null;
    const upperKeys = ivl ? slotKeys(filteredUpperRows) : collectDateKeys(filteredUpperRows);
    const lowerKeys = ivl ? slotKeys(filteredRows) : collectDateKeys(filteredRows);
    const upperKey = upperCollapsed || done.upper === sig(upperKeys) ? null
      : ivl ? (busy && upperKeys.includes(busy) ? busy : null) : closestDateKey(upperKeys, targetDate);
    const lowerKey = done.lower === sig(lowerKeys) ? null
      : ivl ? (busy && lowerKeys.includes(busy) ? busy : null) : closestDateKey(lowerKeys, targetDate);
    if (!upperKey && !lowerKey) return;
    const upperSig = sig(upperKeys);
    const lowerSig = sig(lowerKeys);
    let inner = 0;
    const frame = window.requestAnimationFrame(() => {
      inner = window.requestAnimationFrame(() => {
        // Marked done only once the scroll has run on a drawn grid: a frame cancelled by a
        // re-render, or a grid not drawn yet, must not leave the view unscrolled.
        if (!upperCollapsed && upperKey && upperTableRef.current) {
          scrollTableToKey(upperTableRef.current, upperKey);
          done.upper = upperSig;
        }
        if (lowerKey && lowerTableRef.current) {
          scrollTableToKey(lowerTableRef.current, lowerKey);
          done.lower = lowerSig;
        }
      });
    });
    return () => {
      window.cancelAnimationFrame(frame);
      window.cancelAnimationFrame(inner);
    };
  }, [
    planId,
    grain,
    intervalDate,
    activeTab,
    viewFrom,
    viewTo,
    filteredUpperRows,
    filteredRows,
    upperCollapsed
  ]);

  // Leaving the page saves a roster change still waiting for its 600 ms, instead of dropping it
  // (B11-5). Cells hand over their last value in their own clean-up, which runs after this one:
  // hence the short wait.
  useEffect(() => {
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
      window.setTimeout(() => {
        if (unmountedRef.current) saveTypedRoster();
      }, 0);
    };
  }, []);

  useEffect(() => {
    if (!tables.emp?.length || rosterSnapshotRef.current) return;
    rosterSnapshotRef.current = tables.emp.map((row) => ({ ...row }));
  }, [tables.emp]);

  useEffect(() => {
    rosterUndoRef.current = [];
    setRosterUndoCount(0);
    rosterSnapshotRef.current = null;
    lastBulkSavedRowsRef.current = [];
    lastBulkSaveAtRef.current = null;
  }, [planId]);

  useEffect(() => {
    setDebugInfo(null);
    setDebugError("");
    setDebugOpen(false);
  }, [planId, isRollup]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const handler = () => {
      void computePlanTables();
      void loadRebalancePreview();
    };
    window.addEventListener("settingsUpdated", handler);
    return () => {
      window.removeEventListener("settingsUpdated", handler);
    };
  }, [computePlanTables, loadRebalancePreview]);

  useEffect(() => {
    // Only schedule a timeout when there is a message to display
    if (message) {
      const timerId = window.setTimeout(() => {
        setMessage("");  // Clear the message after 5 seconds
      }, 5000);
      // Clear the timer if the message changes or the component unmounts
      return () => clearTimeout(timerId);
    }
  }, [message, setMessage]);

  useEffect(() => {
    if (saveAsMessage) {
      const id = setTimeout(() => setSaveAsMessage(""), 5000);
      return () => clearTimeout(id);
    }
  }, [saveAsMessage]);

  useEffect(() => {
    if (extendMessage) {
      const id = setTimeout(() => setExtendMessage(""), 5000);
      return () => clearTimeout(id);
    }
  }, [extendMessage]);

  useEffect(() => {
    if (nhMessage) {
      const id = setTimeout(() => setNhMessage(""), 5000);
      return () => clearTimeout(id);
    }
  }, [nhMessage]);

  useEffect(() => {
    if (!pendingCount) return;
    // Closing the tab / reloading with unsaved cells: the browser asks (RC-6).
    const onUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    // In-app links (sidebar, breadcrumbs, back): ask Save / Discard / Cancel first.
    const onClick = (event: MouseEvent) => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const a = (event.target as Element | null)?.closest?.("a[href]") as HTMLAnchorElement | null;
      if (!a || a.target === "_blank" || a.hasAttribute("download")) return;
      const url = new URL(a.href, window.location.href);
      if (url.origin !== window.location.origin) return;
      if (url.pathname === window.location.pathname && url.search === window.location.search) return;
      event.preventDefault();
      event.stopPropagation();
      // Replace the Back guard's extra history entry (below) rather than stacking on it.
      const target = url.pathname + url.search + url.hash;
      confirmLeave(() => (window.history.state?.capGuard ? router.replace(target) : router.push(target)));
    };
    window.addEventListener("beforeunload", onUnload);
    document.addEventListener("click", onClick, true);
    return () => {
      window.removeEventListener("beforeunload", onUnload);
      document.removeEventListener("click", onClick, true);
    };
  }, [confirmLeave, pendingCount, router]);

  // Browser Back inside the app (review RC5-8). The Next router handles Back without
  // unloading the page, so beforeunload never fires and the edits were lost. While cells
  // are unsaved, keep one extra history entry for this same page: Back pops it, and we ask
  // Save / Discard / Cancel first (App Router has no navigation-blocking API).
  const hasPending = pendingCount > 0;
  useEffect(() => {
    if (!hasPending) return;
    let armed = true;
    const arm = () => window.history.pushState({ ...(window.history.state || {}), capGuard: true }, "", window.location.href);
    if (!window.history.state?.capGuard) arm();
    const onPop = (event: PopStateEvent) => {
      if (!armed) return;
      // Back left the guard entry: stay on the plan (the router does not see this event),
      // put the guard back and ask. Leaving goes back past the plan's own entry too.
      event.stopImmediatePropagation();
      arm();
      confirmLeave(() => {
        armed = false;
        window.history.go(-2);
      });
    };
    window.addEventListener("popstate", onPop, true);
    return () => {
      window.removeEventListener("popstate", onPop, true);
      // Saved or discarded while still on the plan: drop the guard entry quietly.
      if (armed && window.history.state?.capGuard) {
        const swallow = (event: PopStateEvent) => {
          event.stopImmediatePropagation();
          window.removeEventListener("popstate", swallow, true);
        };
        window.addEventListener("popstate", swallow, true);
        window.history.back();
      }
    };
  }, [confirmLeave, hasPending]);

  // A lower-grid cell may be typed: an input row of this grid, and not a rate on a
  // non-working day at Day grain (the same rule as the grid's own inputs). Used by the
  // bulk tools (fill, paste, CSV upload).
  const canTypeCell = (metric: string, period: string) =>
    Boolean(EDITABLE_METRICS[activeConfig.key]?.has(metric))
    && !(grain === "day" && dayLocks && dayLocks.days.has(period) && dayLocks.rates[activeConfig.key]?.has(metric));

  const handleFilteredChange = (rows: Array<Record<string, any>>) => {
    if (EDITABLE_TABLES.has(activeConfig.key)) {
      dirtyEditableKeysRef.current.add(activeConfig.key);
      const edits = changedCells(filteredRows, rows, EDITABLE_METRICS[activeConfig.key]);
      if (edits.length) setPendingEdits((prev) => addEdits(prev, activeConfig.key, edits));
    }
    if (!viewFrom || !viewTo) {
      setTables((prev) => ({ ...prev, [activeConfig.key]: rows }));
      return;
    }
    setTables((prev) => ({
      ...prev,
      [activeConfig.key]: mergeFilteredRows(prev[activeConfig.key] ?? [], rows)
    }));
  };

  const handleApplyWhatIf = async () => {
    // A what-if is a personal view, open to read-only users too; only History is locked (review on #125).
    if (!planId || isRollup || isHistory) {
      if (isHistory) notify("warning", lockedReason);
      return;
    }
    setLoading(true);
    try {
      await apiPost("/api/planning/plan/whatif", {
        plan_id: planId,
        overrides: whatIfToOverrides(whatIf),
        action: "apply"
      });
      await refreshAll();
      await loadRebalancePreview();
      setMessage("What-if applied.");
    } catch (error: any) {
      notify("error", error?.message || "Could not apply what-if.");
    } finally {
      setLoading(false);
    }
  };

  const handleClearWhatIf = async () => {
    // A what-if is a personal view, open to read-only users too; only History is locked (review on #125).
    if (!planId || isRollup || isHistory) {
      if (isHistory) notify("warning", lockedReason);
      return;
    }
    setLoading(true);
    try {
      await apiPost("/api/planning/plan/whatif", {
        plan_id: planId,
        action: "clear"
      });
      setWhatIf(WHATIF_DEFAULT);
      await refreshAll();
      await loadRebalancePreview(WHATIF_DEFAULT);
      setMessage("What-if cleared.");
    } catch (error: any) {
      notify("error", error?.message || "Could not clear what-if.");
    } finally {
      setLoading(false);
    }
  };

  // --- Saved scenarios ----------------------------------------------------
  const loadScenarios = useCallback(async () => {
    if (!planId || isRollup) return;
    try {
      const res = await apiGet<{ scenarios?: SavedScenario[] }>(
        `/api/planning/plan/scenarios?plan_id=${planId}`
      );
      setScenarios(Array.isArray(res.scenarios) ? res.scenarios : []);
    } catch {
      /* scenarios are optional; ignore load failures */
    }
  }, [planId, isRollup]);

  // --- Approval workflow --------------------------------------------------
  const loadApproval = useCallback(async () => {
    if (!planId || isRollup) return;
    try {
      const res = await apiGet<ApprovalState>(`/api/planning/plan/approval?plan_id=${planId}`);
      setApproval(res);
    } catch {
      /* approval is optional; ignore load failures */
    }
  }, [planId, isRollup]);

  useEffect(() => {
    void loadApproval();
  }, [loadApproval]);

  // Any edit of a submitted or approved plan sends it back to Draft on the server, so
  // re-read the approval state after plan writes (not after compute / what-if / approval).
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | null = null;
    const onWrite = (event: Event) => {
      const path = String((event as CustomEvent).detail?.path || "");
      if (!path.startsWith("/api/planning/plan") || /\/(approval|whatif|detail\/compute|compare|export|scenarios|hiring-plan$|risk-band|monte-carlo|rollup-view|rebalancing|baselines|drift|pdf)/.test(path)) return;
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => void loadApproval(), 300);
    };
    window.addEventListener(API_WRITE_EVENT, onWrite);
    return () => {
      window.removeEventListener(API_WRITE_EVENT, onWrite);
      if (timer) clearTimeout(timer);
    };
  }, [loadApproval]);

  const handleApprovalAction = async (action: string) => {
    if (!planId || isRollup) return;
    setApprovalBusy(true);
    try {
      const res = await apiPost<ApprovalState>("/api/planning/plan/approval", {
        plan_id: planId,
        action,
        note: approvalNote.trim()
      });
      setApprovalNote("");
      await loadApproval();
      setMessage(`Plan ${res.status}.`);
    } catch (error: any) {
      notify("error", error?.message || `Could not ${action} the plan.`);
    } finally {
      setApprovalBusy(false);
    }
  };

  useEffect(() => {
    void loadScenarios();
  }, [loadScenarios]);

  const handleSaveScenario = async () => {
    if (!planId || isRollup || editLocked) {
      if (editLocked) notify("warning", lockedReason);
      return;
    }
    const name = scenarioName.trim();
    if (!name) {
      notify("warning", "Give the scenario a name first.");
      return;
    }
    setScenarioBusy(true);
    try {
      await apiPost("/api/planning/plan/scenarios", {
        plan_id: planId,
        name,
        overrides: whatIfToOverrides(whatIf)
      });
      setScenarioName("");
      await loadScenarios();
      setMessage(`Scenario "${name}" saved.`);
    } catch (error: any) {
      notify("error", error?.message || "Could not save scenario.");
    } finally {
      setScenarioBusy(false);
    }
  };

  const handleApplyScenario = async (scenario: SavedScenario) => {
    // A what-if is a personal view, open to read-only users too; only History is locked (review on #125).
    if (!planId || isRollup || isHistory) {
      if (isHistory) notify("warning", lockedReason);
      return;
    }
    setScenarioBusy(true);
    setLoading(true);
    try {
      await apiPost("/api/planning/plan/scenarios/apply", {
        plan_id: planId,
        scenario_id: scenario.scenario_id
      });
      setWhatIf(overridesToWhatIf(scenario.overrides || {}));
      await refreshAll();
      await loadRebalancePreview();
      setMessage(`Scenario "${scenario.name}" applied.`);
    } catch (error: any) {
      notify("error", error?.message || "Could not apply scenario.");
    } finally {
      setScenarioBusy(false);
      setLoading(false);
    }
  };

  // Deleting a saved scenario asks first, opening on Cancel (RC11-9: it was one click).
  const [askDeleteScenario, setAskDeleteScenario] = useState<SavedScenario | null>(null);
  const handleDeleteScenario = async (scenario: SavedScenario) => {
    if (!planId || isRollup) return;
    setScenarioBusy(true);
    try {
      await apiPost("/api/planning/plan/scenarios/delete", {
        plan_id: planId,
        scenario_id: scenario.scenario_id
      });
      setScenarioCompare(null);
      await loadScenarios();
    } catch (error: any) {
      notify("error", error?.message || "Could not delete scenario.");
    } finally {
      setScenarioBusy(false);
    }
  };

  const handleCompareScenarios = async () => {
    // aria-disabled rather than disabled while busy: a disabled button drops keyboard focus
    // to <body>, so closing the dialog could not return to it (review RC7-7).
    if (!planId || isRollup || scenarioBusy) return;
    if (!scenarios.length) {
      notify("warning", "Save at least one scenario to compare.");
      return;
    }
    setScenarioBusy(true);
    try {
      const res = await apiPost<{ columns?: ScenarioColumn[]; currency?: string | null }>(
        "/api/planning/plan/scenarios/compare",
        { plan_id: planId, include_baseline: true }
      );
      setScenarioCurrency(res.currency ?? null);
      setScenarioCompare(Array.isArray(res.columns) ? res.columns : []);
    } catch (error: any) {
      notify("error", error?.message || "Could not compare scenarios.");
    } finally {
      setScenarioBusy(false);
    }
  };

  // --- Risk-based staffing (demand percentiles) ---------------------------
  const handleRiskBand = async () => {
    if (!planId || isRollup) return;
    setRiskBusy(true);
    try {
      const body: Record<string, any> = { plan_id: planId, percentiles: ["p50", "p75", "p90"] };
      const cvNum = Number(riskCv);
      if (riskCv.trim() && Number.isFinite(cvNum) && cvNum > 0) body.cv = cvNum;
      const res = await apiPost<RiskBand>("/api/planning/plan/risk-band", body);
      // A plan wholly in the past has nothing left to staff (RB9-10), as Monte Carlo says.
      if (res?.status === "no_data") notify("warning", res.reason || "This plan has no current or future weeks.");
      setRiskBand(res?.status === "no_data" ? null : res);
    } catch (error: any) {
      notify("error", error?.message || "Could not compute risk band.");
    } finally {
      setRiskBusy(false);
    }
  };

  // --- Hiring-plan solver -------------------------------------------------
  const handleRecommendHiring = async () => {
    if (!planId || isRollup) return;
    setHiringBusy(true);
    try {
      const res = await apiPost<HiringPlan>("/api/planning/plan/hiring-plan", {
        plan_id: planId,
        params: {
          training_weeks: Number(hiringParams.trainingWeeks) || 0,
          ...(hiringParams.nestingWeeks === null ? {} : { nesting_weeks: Number(hiringParams.nestingWeeks) || 0 }),
          buffer_pct: Number(hiringParams.bufferPct) || 0,
          attrition_weekly_pct: hiringParams.attritionPct === "" ? null : Number(hiringParams.attritionPct) || 0
        }
      });
      setHiringPlan(res);
      if (typeof res?.nesting_weeks === "number") setHiringParams((p) => ({ ...p, nestingWeeks: res.nesting_weeks ?? p.nestingWeeks }));
      if (res?.status !== "ok") {
        notify("warning", res?.reason || "No hiring recommendation available for this plan.");
      } else if (!res.classes?.length) {
        setMessage("No shortfall — no hiring needed for this plan.");
      }
    } catch (error: any) {
      notify("error", error?.message || "Could not compute hiring plan.");
    } finally {
      setHiringBusy(false);
    }
  };

  const handleApplyHiring = async () => {
    if (!planId || isRollup || editLocked) {
      if (editLocked) notify("warning", lockedReason);
      return;
    }
    if (!hiringPlan?.classes?.length) {
      notify("warning", "Recommend a hiring plan first.");
      return;
    }
    setHiringBusy(true);
    setLoading(true);
    try {
      await apiPost("/api/planning/plan/hiring-plan/apply", {
        plan_id: planId,
        classes: hiringPlan.classes,
        // The weeks the recommendation was made with, not a field changed since (B11-10).
        training_weeks: hiringPlan.training_weeks ?? (Number(hiringParams.trainingWeeks) || 0),
        ...(typeof hiringPlan.nesting_weeks === "number" ? { nesting_weeks: hiringPlan.nesting_weeks }
          : hiringParams.nestingWeeks === null ? {} : { nesting_weeks: Number(hiringParams.nestingWeeks) || 0 })
      });
      await refreshAll();
      setMessage(`Applied ${hiringPlan.classes.length} recommended new-hire classes.`);
    } catch (error: any) {
      notify("error", error?.message || "Could not apply hiring plan.");
    } finally {
      setHiringBusy(false);
      setLoading(false);
    }
  };

  const handleMonteCarlo = async () => {
    if (!planId || isRollup) return;
    setMcBusy(true);
    try {
      const body: Record<string, any> = { plan_id: planId, draws: 2000 };
      const cvNum = Number(mcCv);
      if (mcCv.trim() && Number.isFinite(cvNum) && cvNum > 0) body.cv = cvNum;
      const res = await apiPost<MonteCarloResult>("/api/planning/plan/monte-carlo", body);
      setMcResult(res);
      if (res?.status !== "ok") notify("warning", res?.reason || "No data to simulate for this plan.");
    } catch (error: any) {
      notify("error", error?.message || "Could not run Monte Carlo.");
    } finally {
      setMcBusy(false);
    }
  };

  // --- Segment (flexible plan dimension) ----------------------------------
  useEffect(() => {
    setSegmentInput(String(planMeta?.segment || ""));
  }, [planMeta?.segment]);

  const handleSaveSegment = async () => {
    if (!planId || isRollup) return;
    setSegmentBusy(true);
    try {
      await apiPost("/api/planning/plan/segment", { plan_id: planId, segment: segmentInput.trim() });
      setPlanMeta((prev) => (prev ? { ...prev, segment: segmentInput.trim() } : prev));
      setMessage(segmentInput.trim() ? `Segment set to "${segmentInput.trim()}".` : "Segment cleared.");
    } catch (error: any) {
      notify("error", error?.message || "Could not save segment.");
    } finally {
      setSegmentBusy(false);
    }
  };

  // --- Custom dimensions (registry-driven plan tags) ----------------------
  useEffect(() => {
    let active = true;
    apiGet<{ dimensions?: DimensionDef[] }>("/api/planning/dimensions")
      .then((res) => {
        if (active) setDimRegistry(res.dimensions ?? []);
      })
      .catch(() => {
        if (active) setDimRegistry([]);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    setDimValues({ ...((planMeta?.dimensions as Record<string, string>) || {}) });
  }, [planMeta?.dimensions]);

  // Dimensions to edit here exclude 'segment' — it keeps its own panel above.
  const editableDims = useMemo(
    () => dimRegistry.filter((d) => d.key !== "segment"),
    [dimRegistry]
  );

  const handleSaveDimensions = async () => {
    if (!planId || isRollup) return;
    const payload: Record<string, string> = {};
    editableDims.forEach((d) => {
      payload[d.key] = String(dimValues[d.key] || "").trim();
    });
    setDimBusy(true);
    try {
      const res = await apiPost<{ dimensions?: Record<string, string> }>(
        "/api/planning/plan/dimensions",
        { plan_id: planId, dimensions: payload }
      );
      const saved = res.dimensions ?? {};
      setPlanMeta((prev) => (prev ? { ...prev, dimensions: saved } : prev));
      setMessage("Dimensions updated.");
    } catch (error: any) {
      notify("error", error?.message || "Could not save dimensions.");
    } finally {
      setDimBusy(false);
    }
  };

  // --- Demand grouped by a custom dimension (opt-in, Phase 2) -------------
  const handleDemandByDimension = async () => {
    if (!planId && !rollupBa) return;
    if (!demandDim) {
      notify("warning", "Pick a dimension to group by.");
      return;
    }
    setDemandBusy(true);
    try {
      const res = await apiPost<DemandByDimension>("/api/planning/plan/scope-balance-by-dimension", {
        plan_id: planId,
        rollup_ba: rollupBa,
        grain,
        dimension: demandDim
      });
      setDemandRollup(res);
    } catch (error: any) {
      notify("error", error?.message || "Could not group demand by dimension.");
    } finally {
      setDemandBusy(false);
    }
  };

  // Rendered in both the plan Options area and the BA-rollup view (org-level).
  const demandByDimensionPanel = editableDims.length ? (
    <div className="plan-options-demanddim">
      <h5>Demand by Dimension</h5>
      <p className="plan-scenarios-hint">
        Re-bucket the per-scope FTE balance by a custom dimension (tagged on scopes via ingest or the
        scope-dimensions API). This only groups already-computed numbers — it does not change any calculation.
      </p>
      <div className="plan-alloc-controls">
        <label>
          Dimension
          <select className="input" value={demandDim} onChange={(e) => setDemandDim(e.target.value)}>
            <option value="">Select…</option>
            {editableDims.map((d) => (
              <option key={d.key} value={d.key}>
                {d.label}
              </option>
            ))}
          </select>
        </label>
      </div>
      <div className="plan-whatif-actions">
        <button type="button" className="btn btn-primary" onClick={handleDemandByDimension} disabled={demandBusy}>
          {demandBusy ? "Grouping…" : "Group demand"}
        </button>
      </div>
      {demandRollup ? (
        demandRollup.groups.length ? (
          <div className="plan-demanddim-result">
            <div className="plan-scenarios-hint">
              {demandRollup.scope_count} scopes grouped by {demandRollup.dimension}
            </div>
            <div className="table-wrap">
              <table className="table plan-alloc-table">
                <thead>
                  <tr>
                    <th>{demandRollup.dimension}</th>
                    <th className="num">Scopes</th>
                    <th className="num">Required</th>
                    <th className="num">Supply</th>
                    <th className="num">Shortfall</th>
                    <th className="num">Coverage</th>
                  </tr>
                </thead>
                <tbody>
                  {demandRollup.groups.map((g) => (
                    <tr key={g.value}>
                      <td>{g.value}</td>
                      <td className="num">{g.scope_count}</td>
                      <td className="num">{g.required_fte}</td>
                      <td className="num">{g.supply_fte}</td>
                      <td className="num">{g.shortfall_fte}</td>
                      <td className="num">
                        {g.required_fte > 0 ? `${Math.round((g.supply_fte / g.required_fte) * 100)}%` : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        ) : (
          <div className="plan-scenarios-empty">No scopes to group.</div>
        )
      ) : null}
    </div>
  ) : null;

  // --- Top-down target allocation -----------------------------------------
  const handleAllocate = async () => {
    if (!planId || isRollup) return;
    const target = Number(allocTarget);
    if (!allocTarget.trim() || !Number.isFinite(target) || target <= 0) {
      notify("warning", "Enter a positive target to allocate.");
      return;
    }
    setAllocBusy(true);
    try {
      const res = await apiPost<TopDownResult>("/api/planning/plan/allocate", {
        plan_id: planId,
        target,
        basis: allocBasis,
        integer: allocInteger
      });
      setAllocResult(res);
      if (res?.status !== "ok") notify("warning", "No scopes available to allocate to.");
    } catch (error: any) {
      notify("error", error?.message || "Could not allocate target.");
    } finally {
      setAllocBusy(false);
    }
  };

  const handlePdfPack = async () => {
    if (!planId && !rollupBa) return;
    setPdfBusy(true);
    try {
      // Server-rendered leadership pack (plan of record; exporting is not an edit).
      const res = rollupBa
        ? await apiPostRaw("/api/planning/rollup/pdf", { business_area: rollupBa })
        : await apiPostRaw("/api/planning/plan/pdf", { plan_id: planId });
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      const base = (rollupBa ? `${rollupBa}_rollup` : planMeta?.plan_name || `plan_${planId}`).replace(/[^A-Za-z0-9]+/g, "_");
      link.download = `${base}_leadership_pack.pdf`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (error: any) {
      notify("error", error?.message || "Could not create the PDF pack.");
    } finally {
      setPdfBusy(false);
    }
  };

  const handleExport = async () => {
    if (!planId) return;
    setLoading(true);
    try {
      // Route through apiPostRaw so the bearer token is attached (a plain
      // fetch() would 401 whenever AUTH_ENABLED is set). Returns the raw
      // Response so we can read the binary workbook as a blob.
      const res = await apiPostRaw("/api/planning/plan/export", { plan_id: planId });
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `plan_${planId}_export.xlsx`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (error: any) {
      notify("error", error?.message || "Could not export plan.");
    } finally {
      setLoading(false);
    }
  };

  const handleSaveAs = async () => {
    if (!planId) return;
    if (!saveAsName.trim()) {
      setSaveAsMessage("Enter a name for the copy.");
      return;
    }
    setLoading(true);
    try {
      const res = await apiPost<{ id?: number }>("/api/planning/plan/save-as", {
        plan_id: planId,
        name: saveAsName.trim()
      });
      setSaveAsMessage(`Saved as "${saveAsName}" (id ${res.id ?? "new"}).`);
      await loadScopeOptions();
    } catch (error: any) {
      setSaveAsMessage(error?.message || "Save as failed.");
    } finally {
      setLoading(false);
    }
  };

  const handleExtendPlan = async () => {
    if (!planId) return;
    if (editLocked) {
      setExtendMessage(lockedReason);
      return;
    }
    setLoading(true);
    try {
      await apiPost("/api/planning/plan/extend", {
        plan_id: planId,
        weeks: extendWeeks
      });
      if (planMeta?.end_week) {
        const optimisticEnd = addWeeksToDate(planMeta.end_week, extendWeeks);
        setPlanMeta((prev) => (prev ? { ...prev, end_week: optimisticEnd } : prev));
      }
      setExtendMessage(`Extended by ${extendWeeks} week(s).`);
      if (setLoading) {
        setLoading(false);
      }
      void warmPlanCompute({ silent: true }).then(() => loadPlan());
    } catch (error: any) {
      setExtendMessage(error?.message || "Extend failed.");
    } finally {
      setLoading(false);
    }
  };

  const handleDeletePlan = async () => {
    if (!planId) return;
    setDeleteConfirmOpen(false);
    setLoading(true);
    try {
      await apiPost("/api/planning/plan/delete", { plan_id: planId });
      notify("success", "Plan deleted.");
      router.push("/planning");
    } catch (error: any) {
      notify("error", error?.message || "Could not delete plan.");
    } finally {
      setLoading(false);
    }
  };

  const handleSwitchPlan = () => {
    if (!switchPlanId) return;
    setSwitchOpen(false);
    confirmLeave(() => router.push(`/plan/${switchPlanId}`));
  };

  const runCompare = async (g: CompareGrain, ivlDate?: string) => {
    if (!planId || (!comparePlanId && !compareBaselineId)) return null;
    const res = await apiPost<CompareResult & { interval_date?: string | null }>("/api/planning/plan/compare", {
      plan_id: planId,
      ...(compareBaselineId ? { compare_baseline_id: compareBaselineId } : { compare_id: comparePlanId }),
      grain: g,
      ...(g === "interval" ? { interval_date: ivlDate || intervalDate || intervalOptions[0]?.value } : {})
    });
    return res;
  };

  const handleCompare = async () => {
    if (!planId || (!comparePlanId && !compareBaselineId)) return;
    setLoading(true);
    try {
      // Open at the grain the plan is being viewed at (interval falls back to week if unavailable;
      // a baseline is stored at week and month only).
      const g: CompareGrain = compareBaselineId
        ? (grain === "month" ? "month" : "week")
        : grain === "interval" && (isBackOffice || !intervalOptions.length) ? "week" : (grain as CompareGrain);
      const res = await runCompare(g);
      if (!res) return;
      setCompareResult(res);
      setCompareGrain(g);
      setCompareIntervalDate(res.interval_date || intervalDate || "");
      const picked = scopeOptions.find((o) => o.id === comparePlanId);
      const pickedBaseline = compareBaselines.find((b) => b.id === compareBaselineId);
      setCompareName(pickedBaseline ? `Baseline: ${pickedBaseline.name}` : picked?.plan_name || picked?.label || `Plan ${comparePlanId}`);
      setCompareWarning("");
      setCompareResultOpen(true);
      setCompareOpen(false);
    } catch (error: any) {
      setCompareWarning(error?.message || "Compare failed.");
    } finally {
      setLoading(false);
    }
  };

  const changeCompareGrain = async (g: CompareGrain, ivlDate?: string) => {
    setCompareBusy(true);
    try {
      const res = await runCompare(g, ivlDate ?? compareIntervalDate);
      if (res) {
        setCompareResult(res);
        setCompareGrain(g);
        if (g === "interval") setCompareIntervalDate(res.interval_date || ivlDate || compareIntervalDate);
      }
    } catch (error: any) {
      notify("error", error?.message || "Compare failed.");
    } finally {
      setCompareBusy(false);
    }
  };

  const handleRosterAdd = () => {
    const nextRows = [
      ...(tables.emp ?? []),
      {
        ...rosterForm,
        biz_area: rosterForm.biz_area || planMeta?.business_area || "",
        sub_biz_area: rosterForm.sub_biz_area || planMeta?.sub_business_area || "",
        lob: rosterForm.lob || planMeta?.channel || "",
        site: rosterForm.site || planMeta?.site || ""
      }
    ];
    pushRosterUndo();
    lastRosterSaveAtRef.current = Date.now();
    putRoster(nextRows);
    setRosterForm({
      brid: "",
      name: "",
      ftpt_status: "Full-time",
      role: "Agent",
      production_start: "",
      team_leader: "",
      avp: "",
      ftpt_hours: "",
      work_status: "Production",
      current_status: "Production",
      hire_date: "",
      terminate_date: "",
      class_ref: "",
      training_start: "",
      training_end: "",
      nesting_start: "",
      nesting_end: "",
      site: "",
      biz_area: "",
      sub_biz_area: "",
      lob: "",
      loa_date: "",
      back_from_loa_date: ""
    });
    setRosterModalOpen(false);
  };

  const saveRoster = async (rows: Array<Record<string, any>>) => {
    if (!planId || editLocked) return;
    // After the page is left the save still runs, without a loader over the next page (B11-5).
    const showLoader = !unmountedRef.current;
    if (showLoader) setLoading(true);
    rosterSavingRef.current = true;
    // Rows changed on screen while this save runs stay as they are: their own save follows (B11-V1).
    const unchanged = () => !unmountedRef.current && latestRosterRef.current === rows;
    try {
      const saved = await apiPost<{ version?: string; warnings?: string[] }>("/api/planning/plan/table", {
        plan_id: planId,
        name: "emp",
        rows,
        // Removing the last employee is a deliberate empty save.
        allow_empty: true,
        base_version: tableVersionRef.current.emp ?? ""
      });
      noteSync("emp", rows, saved?.version);
      lastRosterSavedRowsRef.current = rows;
      if (unchanged()) {
        try {
          const res = await apiGet<{ rows?: Array<Record<string, any>>; version?: string }>(
            `/api/planning/plan/table?plan_id=${planId}&name=emp`
          );
          if (unchanged() && Array.isArray(res.rows) && res.rows.length) {
            const savedRows = res.rows;
            noteSync("emp", savedRows, res.version ?? saved?.version);
            lastRosterSavedRowsRef.current = savedRows;
            latestRosterRef.current = savedRows;
            setTables((prev) => ({ ...prev, emp: savedRows }));
          }
        } catch {
          // Keep optimistic rows if fetch fails
        }
      }
      if (unmountedRef.current) return;
      markLocalEdit("emp");
      lastRosterSaveAtRef.current = Date.now();
      // How the plan reads roles and FT/PT that may not match what the roster means (RB11-3/4).
      setMessage(["Roster saved.", ...(saved?.warnings ?? [])].join(" "));
      void warmPlanComputeRef.current();
    } catch (error: any) {
      // Only a stale copy asks to reload; a History plan's 409 is a plain message (RC12-2).
      if (error?.status === 409 && !/locked \(history\)/i.test(String(error?.message))) await resolveRosterConflict(error.message);
      else notify("error", error?.message || "Could not save roster.");
    } finally {
      rosterSavingRef.current = false;
      if (showLoader) setLoading(false);
    }
  };
  saveRosterRef.current = saveRoster;

  const handleRosterUndo = () => {
    if (editLocked) return;
    const prevRows = rosterUndoRef.current.pop();
    setRosterUndoCount(rosterUndoRef.current.length);
    if (!prevRows) return;
    putRoster(prevRows);
    setRosterSelected(new Set());   // ticks are row positions (B11-7)
    notify("success", "Last roster change undone.");
  };

  const handleRosterUpload = async (file: File) => {
    if (!file || editLocked) return;
    setLoading(true);
    try {
      const rawRows = await parseFile(file);
      const rosterRows = normalizeRosterUploadRows(rawRows);
      const ext = (file.name.split(".").pop() || "").toLowerCase();
      const validExt = ext === "csv" || ext === "xlsx" || ext === "xls";
      const hasBrid = rosterRows.some((row) => hasAnyValue(row?.brid));
      const validUpload = validExt && rosterRows.length > 0 && hasBrid;
      const invalidStatus = !validExt
        ? "Invalid format (supported: csv/xlsx/xls)"
        : rosterRows.length === 0
          ? "Invalid format (no valid roster rows found)"
          : "Invalid format (BRID column/value missing)";
      const bulkEntry = {
        file_name: file.name,
        ext,
        size_kb: Math.round(file.size / 1024),
        is_valid: validUpload ? "Yes" : "No",
        status: validUpload ? `Uploaded (${rosterRows.length} rows)` : invalidStatus
      };
      let nextBulkRows = [...(tables.bulk_files ?? []), bulkEntry];
      lastBulkSavedRowsRef.current = nextBulkRows;
      lastBulkSaveAtRef.current = Date.now();
      let bulkSaveFailed = false;

      // Persist bulk upload audit rows immediately.
      if (planId) {
        bulkSavingRef.current = true;
        try {
          // Appended on the server, so a colleague's upload log line is never lost (RC5-5).
          const res = await apiPost<{ rows?: Array<Record<string, any>>; version?: string }>(
            "/api/planning/plan/table/append",
            { plan_id: planId, name: "bulk_files", row: bulkEntry }
          );
          if (Array.isArray(res?.rows)) nextBulkRows = res.rows;
          noteSync("bulk_files", nextBulkRows, res?.version);
          lastBulkSavedRowsRef.current = nextBulkRows;
          lastBulkSaveAtRef.current = Date.now();
        } catch {
          bulkSaveFailed = true;
        } finally {
          bulkSavingRef.current = false;
        }
      }
      if (bulkSaveFailed) {
        notify("warning", "Bulk upload audit could not be persisted. Please save the plan.");
      }

      if (!validUpload) {
        markLocalEdit("bulk_files");
        setTables((prev) => ({ ...prev, bulk_files: nextBulkRows }));
        notify("error", "Upload failed. Please upload the correct roster template format.");
        return;
      }

      // Upsert by BRID: an uploaded employee replaces the existing row with the
      // same BRID (fields left blank in the file keep their current value).
      const key = (r: Record<string, any>) => String(r?.brid ?? "").trim().toLowerCase();
      const byBrid = new Map<string, Record<string, any>>();
      const currentRows = latestRosterRef.current ?? [];
      currentRows.forEach((r) => { if (key(r)) byBrid.set(key(r), r); });
      let added = 0;
      let updated = 0;
      const nextRows = [...currentRows];
      rosterRows.forEach((r) => {
        const k = key(r);
        const existing = k ? byBrid.get(k) : undefined;
        if (existing) {
          const merged = { ...existing, ...Object.fromEntries(Object.entries(r).filter(([, v]) => hasAnyValue(v))) };
          nextRows[nextRows.indexOf(existing)] = merged;
          byBrid.set(k, merged);
          updated += 1;
        } else {
          nextRows.push(r);
          if (k) byBrid.set(k, r);
          added += 1;
        }
      });
      pushRosterUndo();
      markLocalEdit("bulk_files");
      setTables((prev) => ({ ...prev, bulk_files: nextBulkRows }));
      putRoster(nextRows);
      notify("success", `Roster updated: ${added} added, ${updated} updated (matched by BRID).`);
    } catch (error: any) {
      const detail = error?.message ? ` (${error.message})` : "";
      notify("error", `Upload failed. Please upload the correct roster template format.${detail}`);
    } finally {
      setLoading(false);
    }
  };

  const handleSaveNote = async () => {
    if (!noteText.trim()) return;
    // The server stamps the author and time (RA6-2); these are only for the optimistic row.
    const nextNote = {
      when: new Date().toISOString(),
      user: currentUserKey,
      note: noteText.trim()
    };
    const nextNotes = [...(tables.notes ?? []), nextNote];
    markLocalEdit("notes");
    setTables((prev) => ({ ...prev, notes: nextNotes }));
    setNoteText("");
    if (!planId) return;
    try {
      // Appended on the server: two people adding notes at once both keep theirs (RC5-5).
      const res = await apiPost<{ rows?: Array<Record<string, any>>; version?: string }>(
        "/api/planning/plan/table/append",
        { plan_id: planId, name: "notes", row: { note: nextNote.note } }
      );
      if (Array.isArray(res?.rows)) {
        const rows = res.rows;
        noteSync("notes", rows, res.version);
        setTables((prev) => ({ ...prev, notes: rows }));
      }
    } catch (error: any) {
      setTables((prev) => ({ ...prev, notes: (prev.notes ?? []).filter((n) => n !== nextNote) }));
      setNoteText(nextNote.note);
      notify("error", error?.message || "Could not save note.");
    }
  };

  const handleNewHireSave = async () => {
    if (!planId) return;
    if (!nhForm.training_start) {
      setNhMessage("Training Start is required.");
      return;
    }
    setLoading(true);
    try {
      const payload = applyAutoDates(nhForm);
      const res = await apiPost<{ rows?: Array<Record<string, any>> }>("/api/planning/plan/new-hire/class", {
        plan_id: planId,
        data: payload
      });
      setNhClasses(res.rows ?? []);
      setNhForm(NH_FORM_DEFAULT);
      setNhModalOpen(false);
      setNhMessage("New hire class added.");
      await computePlanTables();
    } catch (error: any) {
      setNhMessage(error?.message || "Could not add class.");
    } finally {
      setLoading(false);
    }
  };

  const handleConfirmNhClasses = async () => {
    if (!planId || editLocked || !nhDetailsSelection.size) return;
    setLoading(true);
    try {
      const class_refs = Array.from(nhDetailsSelection);
      const res = await apiPost<{ rows?: Array<Record<string, any>> }>("/api/planning/plan/new-hire/confirm", {
        plan_id: planId,
        class_refs
      });
      setNhClasses(res.rows ?? []);
      setNhDetailsSelection(new Set());
      setNhDetailsOpen(false);
      setNhMessage("Selected classes confirmed.");
      await computePlanTables();
    } catch (error: any) {
      setNhMessage(error?.message || "Could not confirm classes.");
    } finally {
      setLoading(false);
    }
  };

  const handleRosterCellChange = (rowIdx: number, colId: string, value: any) => {
    if (editLocked) return;
    // From the latest rows, so two cells handing over values in a row both count (RC5-6).
    const rows = [...(latestRosterRef.current ?? [])];
    if (!rows[rowIdx]) return;
    if (!rosterTypedRef.current) pushRosterUndo();
    markLocalEdit("emp");
    rows[rowIdx] = { ...rows[rowIdx], [colId]: value };
    latestRosterRef.current = rows;
    setTables((prev) => ({ ...prev, emp: rows }));
    rosterTypedRef.current = true;
    if (unmountedRef.current) return;   // the page's clean-up saves it
    if (rosterSaveTimeoutRef.current) window.clearTimeout(rosterSaveTimeoutRef.current);
    rosterSaveTimeoutRef.current = window.setTimeout(saveTypedRoster, 600);
  };

  // Stable for the memoised roster cells: always calls the latest handler.
  const rosterCellRef = useRef(handleRosterCellChange);
  rosterCellRef.current = handleRosterCellChange;
  const commitRosterCell = useCallback((rowIdx: number, colId: string, value: string) => {
    rosterCellRef.current(rowIdx, colId, value);
  }, []);

  const applyRosterAction = () => {
    if (editLocked || !rosterSelected.size) return;
    const rows = [...(tables.emp ?? [])];
    rosterSelected.forEach((idx) => {
      if (!rows[idx]) return;
      const row = { ...rows[idx] };
      if (rosterAction === "class") {
        row.class_ref = rosterActionValue.class_ref || row.class_ref;
      } else if (rosterAction === "ftpt") {
        row.ftpt_status = rosterActionValue.ftpt_status || "Full-time";   // what the dialog shows (B11-6)
        // Hours follow the status (the plan counts FTE from hours): use the plan's
        // standard full-time / part-time weekly hours.
        const meta = planMeta as (PlanRecord & { ft_weekly_hours?: number; pt_weekly_hours?: number }) | null;
        const std = ftptClass(row.ftpt_status) === "pt" ? meta?.pt_weekly_hours : meta?.ft_weekly_hours;
        if (std) row.ftpt_hours = String(std);
      } else if (rosterAction === "loa") {
        row.work_status = "LOA";
        row.current_status = "LOA";
        row.loa_date = rosterActionValue.loa_date || row.loa_date;
      } else if (rosterAction === "back") {
        row.work_status = "Production";
        row.current_status = "Production";
        row.back_from_loa_date = rosterActionValue.back_from_loa_date || row.back_from_loa_date;
      } else if (rosterAction === "term") {
        row.current_status = "Terminated";
        row.terminate_date = rosterActionValue.terminate_date || row.terminate_date;
      } else if (rosterAction === "tp") {
        // Mirror the backend (_callbacks_core.py _apply_transfer/_apply_promo):
        // the interim-vs-permanent distinction is carried by current_status/
        // work_status, which the UI previously dropped — so an interim transfer
        // behaved identically to a permanent one.
        const applyTransfer = (f: Record<string, any>) => {
          if (f.biz_area) row.biz_area = f.biz_area;
          if (f.sub_biz_area) row.sub_biz_area = f.sub_biz_area;
          if (f.lob) row.lob = f.lob;
          if (f.site) row.site = f.site;
          if (f.new_class && f.class_ref) {
            row.class_ref = f.class_ref;
            if (f.date_from) row.training_start = f.date_from;
          }
          row.current_status = f.transfer_type === "interim" ? "Interim Transfer" : "Transferred";
          row.work_status = row.current_status;
        };
        const applyPromo = (f: Record<string, any>) => {
          if (f.role) row.role = f.role;
          row.current_status = f.promo_type === "interim" ? "Promotion (Temp)" : "Promotion";
          row.work_status = "Production";
        };
        if (tpTab === "tp-transfer") {
          applyTransfer(tpForm);
        } else if (tpTab === "tp-promo") {
          applyPromo(promoForm);
        } else if (tpTab === "tp-both") {
          // "Both" reuses the transfer type as the promotion type (backend b_type).
          applyTransfer(twpForm);
          applyPromo({ ...twpForm, promo_type: twpForm.transfer_type });
        }
      }
      rows[idx] = row;
    });
    pushRosterUndo();
    putRoster(rows);
    setRosterActionValue({});
    setRosterAction("");
  };

  const removeSelectedRoster = () => {
    if (!rosterSelected.size) return;
    const rows = (tables.emp ?? []).filter((_row, idx) => !rosterSelected.has(idx));
    pushRosterUndo();
    putRoster(rows);
    setRosterSelected(new Set());
    setRosterAction("");
  };

  const renderRoster = () => {
    const rosterRows = tables.emp ?? [];
    const bulkRows = tables.bulk_files ?? [];
    const rosterHasSelection = rosterRows.length > 0 && rosterSelected.size > 0;
    const pageCount = Math.max(1, Math.ceil(rosterRows.length / ROSTER_PAGE_SIZE));
    const page = Math.min(rosterPage, pageCount - 1);
    const pageStart = page * ROSTER_PAGE_SIZE;
    const pageRows = rosterRows.slice(pageStart, pageStart + ROSTER_PAGE_SIZE);
    const pager = rosterRows.length > ROSTER_PAGE_SIZE ? (
      <nav className="roster-pager" aria-label="Roster pages">
        <button type="button" className="btn btn-light" disabled={page === 0} onClick={() => setRosterPage(0)}>First</button>
        <button type="button" className="btn btn-light" disabled={page === 0} onClick={() => setRosterPage(page - 1)}>Previous</button>
        <span className="plan-toolbar-meta" aria-live="polite">
          Rows {(pageStart + 1).toLocaleString()}–{(pageStart + pageRows.length).toLocaleString()} of {rosterRows.length.toLocaleString()}
          {" "}(page {page + 1} of {pageCount})
        </span>
        <button type="button" className="btn btn-light" disabled={page >= pageCount - 1} onClick={() => setRosterPage(page + 1)}>Next</button>
        <button type="button" className="btn btn-light" disabled={page >= pageCount - 1} onClick={() => setRosterPage(pageCount - 1)}>Last</button>
      </nav>
    ) : null;

    return (
      <div className="plan-roster">
        <div className="plan-subtabs">
          <button
            type="button"
            className={`plan-subtab ${rosterTab === "roster" ? "active" : ""}`}
            onClick={() => setRosterTab("roster")}
          >
            Roster
          </button>
          <button
            type="button"
            className={`plan-subtab ${rosterTab === "bulk" ? "active" : ""}`}
            onClick={() => setRosterTab("bulk")}
          >
            Bulk Upload
          </button>
        </div>

        {rosterTab === "roster" ? (
          <>
            <fieldset className="plan-toolbar plan-fieldset" disabled={editLocked} title={editLocked ? lockedReason : undefined}>
              <button type="button" className="btn btn-primary" onClick={() => setRosterModalOpen(true)}>
                Add Employee
              </button>
              <button
                type="button"
                className="btn btn-light"
                disabled={!rosterHasSelection}
                onClick={() => setRosterAction("tp")}
              >
                Transfer/Promotion
              </button>
              <button
                type="button"
                className="btn btn-light"
                disabled={!rosterHasSelection}
                onClick={() => setRosterAction("class")}
              >
                Change Class
              </button>
              <button
                type="button"
                className="btn btn-light"
                disabled={!rosterHasSelection}
                onClick={() => setRosterAction("ftpt")}
              >
                FT/PT
              </button>
              <button
                type="button"
                className="btn btn-light"
                disabled={!rosterHasSelection}
                onClick={() => setRosterAction("loa")}
              >
                LOA
              </button>
              <button
                type="button"
                className="btn btn-light"
                disabled={!rosterHasSelection}
                onClick={() => setRosterAction("back")}
              >
                Back from LOA
              </button>
              <button
                type="button"
                className="btn btn-light"
                disabled={!rosterHasSelection}
                onClick={() => setRosterAction("term")}
              >
                Terminate
              </button>
              <button
                type="button"
                className="btn btn-light"
                disabled={!rosterHasSelection}
                onClick={() => setRosterAction("remove")}
              >
                Remove
              </button>
              <button
                type="button"
                className="btn btn-light"
                disabled={!rosterUndoCount}
                onClick={handleRosterUndo}
                title={rosterUndoCount ? `Undo the last roster change (${rosterUndoCount} available)` : "Nothing to undo"}
              >
                Undo{rosterUndoCount ? ` (${rosterUndoCount})` : ""}
              </button>
            </fieldset>
            {/* Exports stay available to readers (RC12-11a). */}
            <div className="plan-toolbar">
              <div className="plan-toolbar-spacer" />
              <span className="plan-toolbar-meta">
                Total: {String(rosterRows.length).padStart(2, "0")} Records
              </span>
              <button
                type="button"
                className="btn btn-workstatus"
                onClick={() => downloadCsv(`plan_${planId}_workstatus_dataset.csv`, rosterRows)}
              >
                Workstatus Dataset
              </button>
            </div>
            {pager}
            <div className="table-wrap">
              {!rosterRows.length ? (
                <div className="forecast-muted">
                  {failedLists.includes("emp") ? "Could not load the roster. Refresh to try again." : "No roster entries yet."}
                </div>
              ) : (
                <table className="table">
                  <thead>
                    <tr>
                      <th>
                        <input
                          type="checkbox"
                          aria-label={`Select all ${rosterRows.length} employees (every page)`}
                          checked={rosterSelected.size === rosterRows.length && rosterRows.length > 0}
                          onChange={(event) => {
                            if (event.target.checked) {
                              setRosterSelected(new Set(rosterRows.map((_r, idx) => idx)));
                            } else {
                              setRosterSelected(new Set());
                            }
                          }}
                        />
                      </th>
                      {ROSTER_COLUMNS.map((col) => (
                        <th key={col.id}>{col.label}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {pageRows.map((row, i) => {
                      const idx = pageStart + i;   // position in the whole roster (selection, edits, save)
                      return (
                      <tr key={`${idx}-${row?.brid || "row"}`}>
                        <td>
                          <input
                            type="checkbox"
                            aria-label={`Select ${row?.brid || row?.name || `employee ${idx + 1}`}`}
                            checked={rosterSelected.has(idx)}
                            onChange={(event) => {
                              setRosterSelected((prev) => {
                                const next = new Set(prev);
                                if (event.target.checked) next.add(idx);
                                else next.delete(idx);
                                return next;
                              });
                            }}
                          />
                        </td>
                        {ROSTER_COLUMNS.map((col) => (
                          <td key={col.id}>
                            <RosterCell
                              rowIdx={idx}
                              colId={col.id}
                              value={row?.[col.id]}
                              label={`${col.label} for ${row?.brid || `employee ${idx + 1}`}`}
                              onCommit={commitRosterCell}
                              readOnly={editLocked}
                            />
                          </td>
                        ))}
                      </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>
            {pager}
          </>
        ) : (
          <>
            <fieldset className="plan-toolbar plan-fieldset" disabled={editLocked} title={editLocked ? lockedReason : undefined}>
              <label className="upload-box">
                <Icon name="upload" size={14} /> Upload CSV/Excel
                <input
                  type="file"
                  accept=".csv,.xlsx,.xls"
                  onChange={(event) => {
                    const file = event.target.files?.[0];
                    if (file) void handleRosterUpload(file);
                    event.currentTarget.value = "";
                  }}
                />
              </label>
            </fieldset>
            <div className="plan-toolbar">
              <button
                type="button"
                className="btn btn-light"
                onClick={() =>
                  downloadCsv(`plan_${planId}_roster_bulk_template.csv`, ROSTER_BULK_TEMPLATE_ROWS)
                }
              >
                Download Template
              </button>
            </div>
            <DataTable data={bulkRows}
              emptyLabel={failedLists.includes("bulk_files") ? "Could not load the bulk uploads. Refresh to try again." : "No bulk uploads yet."} />
          </>
        )}
      </div>
    );
  };

  const renderNewHire = () => {
    const nhRows = tables.nh ?? [];
    const recentClasses = nhClasses.slice(0, 10);
    const nhDisplayRows = filterRowsByDateRange(nhRows, viewFrom, viewTo);

    return (
      <div className="plan-nh">
        <div className="plan-toolbar">
          <fieldset className="plan-fieldset plan-fieldset--inline" disabled={editLocked} title={editLocked ? lockedReason : undefined}>
            <button type="button" className="btn btn-primary" onClick={() => setNhModalOpen(true)}>
              Add New
            </button>
          </fieldset>
          {/* Viewing the training details and downloading stay available to readers (RC12-11a). */}
          <button type="button" className="btn btn-light" onClick={() => setNhDetailsOpen(true)}>
            Training Details
          </button>
          <button type="button" className="btn btn-light" onClick={() => downloadCsv(`plan_${planId}_nh_classes.csv`, nhClasses)}>
            Download Dataset
          </button>
          {nhMessage ? <span className="plan-message">{nhMessage}</span> : null}
        </div>
        <div className="plan-nh-grid">
          <div className="plan-nh-card">
            <h4>Recent New Hire Classes</h4>
            <DataTable data={recentClasses} emptyLabel="No classes yet." />
          </div>
          <div className="plan-nh-card">
            <h4>Weekly New Hire Plan/Actual</h4>
            <DataTable data={nhDisplayRows} emptyLabel="No new hire data available." />
          </div>
        </div>
      </div>
    );
  };

  const renderNotes = () => {
    // Resolve the stored author id to a display name for each note. The server stamps the
    // author's user id; any other text (older notes, when the browser set the author) is
    // not trusted as a name (RA6-2).
    const notes = (tables.notes ?? []).map((n) => ({
      ...n,
      user: UUID_RE.test(String(n?.user ?? "")) ? userName(n?.user) : "Unverified author",
      when: String(n?.when ?? "").slice(0, 10)
    }));
    return (
      <div className="plan-notes">
        <div className="plan-notes-input">
          <textarea
            className="textarea"
            placeholder={editLocked ? lockedReason : "Write a note and click Save"}
            value={noteText}
            readOnly={editLocked}
            aria-readonly={editLocked}
            onChange={(event) => setNoteText(event.target.value)}
          />
          <button type="button" className="btn btn-primary" onClick={handleSaveNote} disabled={editLocked}
            title={editLocked ? lockedReason : undefined}>
            Save Note
          </button>
        </div>
        <DataTable data={notes} emptyLabel={failedLists.includes("notes") ? "Could not load the notes. Refresh to try again." : "No notes yet."} />
      </div>
    );
  };

  const scenarioDeleteDialog = askDeleteScenario ? (
    <ConfirmDialog title="Delete scenario?" body={`Delete the saved scenario "${askDeleteScenario.name ?? ""}"?`} confirmLabel="Delete"
      onCancel={() => setAskDeleteScenario(null)}
      onConfirm={() => { const sc = askDeleteScenario; setAskDeleteScenario(null); void handleDeleteScenario(sc); }} />
  ) : null;

  const leaveDialog = leavePrompt ? (
    <Modal className="ws-modal ws-modal-sm" role="alertdialog" onClose={() => setLeavePrompt(null)}>
      <div className="ws-modal-header">
        <h3>Unsaved changes</h3>
      </div>
      <div className="ws-modal-body">
        <p style={{ margin: 0 }}>
          You have unsaved changes ({pendingCount} cell{pendingCount === 1 ? "" : "s"}). Save them before you leave this view?
        </p>
      </div>
      <div className="ws-modal-footer">
        <button type="button" className="btn btn-primary" disabled={leaveBusy} autoFocus
          onClick={async () => {
            setLeaveBusy(true);
            const ok = await saveAll();
            setLeaveBusy(false);
            if (!ok) return;
            const next = leavePrompt.proceed;
            setLeavePrompt(null);
            next();
          }}>
          Save
        </button>
        <button type="button" className="btn btn-light" disabled={leaveBusy}
          onClick={() => {
            const next = leavePrompt.proceed;
            discardEdits();
            setLeavePrompt(null);
            void warmPlanCompute({ silent: true });
            next();
          }}>
          Discard
        </button>
        <button type="button" className="btn btn-light" disabled={leaveBusy} onClick={() => setLeavePrompt(null)}>
          Cancel
        </button>
      </div>
    </Modal>
  ) : null;

  if (planMissing && !isRollup) {
    return (
      <AppShell crumbs={breadcrumbText} crumbLinks={breadcrumbLinks}>
        <section className="card plan-missing" role="alert">
          <h1>Plan not found</h1>
          <p>This plan does not exist, or you do not have access to it.</p>
          <p><Link href="/planning">Back to the Planning Workspace</Link></p>
        </section>
      </AppShell>
    );
  }

  return (
    <AppShell crumbs={breadcrumbText} crumbLinks={breadcrumbLinks}>
      {leaveDialog}
      {scenarioDeleteDialog}
      {conflictAsk ? (
        <ConfirmDialog title="Roster changed by someone else"
          body={`${conflictAsk.message} Load the latest roster now? Your unsaved roster changes on this page will be discarded.`}
          confirmLabel="Load latest roster" onCancel={() => conflictAsk.answer(false)} onConfirm={() => conflictAsk.answer(true)} />
      ) : null}
      <div className="plan-detail">
        <div className="plan-header">
          <div className="plan-header-left">
            <Link className="btn btn-light back" href="/planning">
              <Icon name="arrow-left" size={16} title="Back to planning" />
            </Link>
            <div>
              <div className="plan-title">{planName}</div>
              <div className="plan-subtitle">{LIFECYCLE_LABEL[planStatus] ?? planStatus}</div>
            </div>
          </div>
          <div className="plan-header-actions">
            <button type="button" className="btn btn-light save" onClick={() => void saveAll()} disabled={isRollup || editLocked || viewLevel !== "plan"}
              aria-label={pendingCount ? `Save ${pendingCount} unsaved change${pendingCount === 1 ? "" : "s"}` : "Save"}>
              <Icon name="save" size={16} title="Save" />
            </button>
            {pendingCount ? (
              <span className="hub-chip plan-unsaved" role="status">
                Unsaved changes ({pendingCount})
              </span>
            ) : null}
            <button type="button" className="btn btn-light refresh" onClick={refreshAll}>
              <Icon name="refresh" size={16} title="Refresh" />
            </button>
            <button type="button" className="btn btn-light" onClick={() => void handlePdfPack()} disabled={pdfBusy}
              title={rollupBa ? "Download the business-area leadership pack (PDF)" : "Download the leadership pack (PDF)"}>
              <Icon name="download" size={16} /><span>{pdfBusy ? "Preparing…" : "PDF pack"}</span>
            </button>
            {!isRollup ? (
              <label className="plan-view-pick">
                <span className="visually-hidden">View</span>
                <select className="select" aria-label="View: this plan or a roll-up" value={viewLevel}
                  onChange={(e) => {
                    const next = e.target.value as typeof viewLevel;
                    confirmLeave(() => {
                      if (next !== "plan" && grain === "interval") setGrain("day");
                      setViewLevel(next);
                    });
                  }}>
                  <option value="plan">This plan</option>
                  {planMeta?.sub_business_area ? <option value="sba">Roll-up: {planMeta.business_area} / {planMeta.sub_business_area}</option> : null}
                  {planMeta?.business_area ? <option value="ba">Roll-up: {planMeta.business_area}</option> : null}
                  {planMeta?.location ? <option value="location">Roll-up: {planMeta.location}</option> : null}
                  {planMeta?.site ? <option value="site">Roll-up: {planMeta.location} / {planMeta.site}</option> : null}
                </select>
              </label>
            ) : null}
            <div className="seg plan-grain" role="group" aria-label="View grain">
              {(["interval", "day", "week", "month"] as const).map((g) => (
                <button
                  key={g}
                  type="button"
                  className={grain === g ? "active" : ""}
                  aria-pressed={grain === g}
                  disabled={isRollup || (g === "interval" && (isBackOffice || !intervalOptions.length || viewLevel !== "plan"))}
                  title={g === "interval" && isBackOffice ? "Back office plans have no interval view" : undefined}
                  onClick={() => {
                    if (g === grain) return;
                    confirmLeave(() => {
                      if (g === "interval" && intervalOptions.length && !intervalDate) setIntervalDate(intervalOptions[0].value);
                      setGrain(g);
                    });
                  }}
                >
                  {g[0].toUpperCase() + g.slice(1)}
                </button>
              ))}
            </div>
            {message ? <span className="plan-message">{message}</span> : null}
          </div>
          <div className="plan-header-actions">
            <button
              type="button"
              className="btn btn-light expcoll"
              title="Collapse/Expand"
              onClick={() => setUpperCollapsed((prev) => !prev)}
            >
              <Icon name="chevron-down" size={16} style={{ transform: upperCollapsed ? "rotate(-90deg)" : "none", transition: "transform 150ms" }} />
            </button>
          </div>
        </div>

        {grain === "interval" && intervalOptions.length ? (
          <div className="plan-upper-card plan-controls">
            <div className="plan-controls-row">
              <div>
                <label className="label">Interval Date</label>
                <select
                  className="select"
                  value={intervalDate}
                  onChange={(event) => {
                    intervalAutoPickedRef.current = true;
                    setIntervalDate(event.target.value);
                  }}
                >
                  {intervalOptions.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                      {intervalMeta?.interval_days?.includes(option.value) ? " · interval demand" : ""}
                    </option>
                  ))}
                </select>
              </div>
              {intervalMeta ? (
                <ul className="plan-interval-sources" aria-label="Where the interval view gets its numbers">
                  <li>
                    <strong>Requirement:</strong>{" "}
                    {intervalMeta.has_interval_demand
                      ? intervalMeta.requirement_source === "interval_volume"
                        ? "interval volume and AHT forecast (Settings › Data uploads › Volume & AHT/SUT)"
                        : "your interval FTE demand upload (Settings › Data uploads › FTE demand)"
                      : intervalMeta.interval_days?.length
                        ? `no interval demand for this day; uploaded days run ${intervalMeta.interval_days[0]} to ${intervalMeta.interval_days[intervalMeta.interval_days.length - 1]}`
                        : `no interval-level demand uploaded (the demand file is ${intervalMeta.demand_grain || "not"} level), so there is no requirement by interval`}
                  </li>
                  <li>
                    <strong>Scheduled agents:</strong>{" "}
                    {intervalMeta.has_schedule
                      ? "shift schedule (Settings › Data uploads › Shift schedule), compared against the requirement"
                      : "no shift schedule for this day, so supply by interval is not shown"}
                  </li>
                </ul>
              ) : null}
            </div>
          </div>
        ) : null}

        {editLocked ? (
          <div className="plan-message plan-message--info" role="note">
            {isHistory ? "Plan is locked (history). Editing and extensions are disabled." : lockedReason}
          </div>
        ) : null}

        {!upperCollapsed ? (
          <>
            {/* <div className="plan-upper-card">
              <div className="plan-meta">
                {formatMetaRow("Business Area", planMeta?.business_area)}
                {formatMetaRow("Sub Business Area", planMeta?.sub_business_area)}
                {formatMetaRow("Channel", planMeta?.channel)}
                {formatMetaRow("Location", planMeta?.location)}
                {formatMetaRow("Site", planMeta?.site)}
                {formatMetaRow("Plan Type", planMeta?.plan_type)}
                {formatMetaRow("Start Week", formatDate(planMeta?.start_week))}
                {formatMetaRow("End Week", formatDate(planMeta?.end_week))}
              </div>
            </div> */}

            {viewLevel !== "plan" && rollupInfo ? (
              <div className="plan-rollup-banner" role="status">
                <strong>Roll-up: {rollupInfo.label} {rollupInfo.value}</strong> — {rollupInfo.plans.length} plan{rollupInfo.plans.length === 1 ? "" : "s"} combined
                (FTE, hours and counts summed; AHT volume-weighted; percentages FTE-weighted). Read-only:{" "}
                {rollupInfo.plans.map((p, i) => (
                  <span key={p.id}>{i ? ", " : ""}<Link className="link-button" href={`/plan/${p.id}`}>{p.plan_name}</Link></span>
                ))}
                .{rollupInfo.replaces ? (
                  <> This plan is counted <strong>in place of</strong> the plan of record for its scope,{" "}
                    <Link className="link-button" href={`/plan/${rollupInfo.replaces.id}`}>{rollupInfo.replaces.plan_name}</Link>.</>
                ) : null}
                {rollupInfo.alternatives ? ` ${alternativesNote(rollupInfo.alternatives)}` : ""}{" "}
                <button type="button" className="link-button" onClick={() => setViewLevel("plan")}>Back to this plan</button>
              </div>
            ) : null}
            <div className="plan-upper-card">
              <div className="plan-tab-title plan-summary-head">
                <h3>Upper Summary</h3>
                {summaryChart && grain !== "interval" ? (
                  <div className="seg" role="group" aria-label="Summary view">
                    <button type="button" className={summaryView === "table" ? "active" : ""} aria-pressed={summaryView === "table"} onClick={() => chooseSummaryView("table")}>
                      Table
                    </button>
                    <button type="button" className={summaryView === "chart" ? "active" : ""} aria-pressed={summaryView === "chart"} onClick={() => chooseSummaryView("chart")}>
                      Chart
                    </button>
                  </div>
                ) : null}
              </div>
              {queueModel.length && viewLevel === "plan" ? (
                <p className="plan-grain-hint" role="note">
                  <strong>Erlang A is on</strong> ({queueModel.map((q, i) => (
                    <span key={`${q.channel}-${q.from_week}`}>{i ? "; " : ""}{q.channel} from {formatDate(q.from_week)}: mean patience {q.patience_sec} s
                      {q.max_abandon_pct != null ? `, max abandon ${q.max_abandon_pct}%` : ""}</span>
                  ))}). Required agents and Projected Service Level allow for customers hanging up; see Projected Abandon % and
                  Abandon % at Required. Change it under Settings › Channel parameters.
                </p>
              ) : null}
              {summaryView === "chart" && summaryChart && grain !== "interval" ? (
                <SupplyDemandChart
                  periods={summaryChart.periods}
                  series={summaryChart.series}
                  extras={summaryChart.extras}
                  dateMode={grain === "month" ? "month" : grain === "day" ? "day" : "week"}
                />
              ) : (
                <DataTable
                  data={filteredUpperRows}
                  emptyLabel="No upper summary yet."
                  dateMode={grain === "month" ? "month" : "day"}
                  wrapperRef={upperTableRef}
                  rowTrend={grain !== "interval"}
                />
              )}
            </div>
            {viewLevel === "plan" && !isRollup && planId ? (
              <PlanDeflectionCard planId={planId} refreshKey={upperRows} />
            ) : null}
            {grain !== "interval" && ((viewLevel === "plan" && !isRollup) ? planCost : rollupCost) ? (
              // The cost table lives on Operational Dashboard › Cost (per business area; admins see all).
              <p className="forecast-muted plan-cost-link" role="note">
                Cost of this {viewLevel === "plan" && !isRollup ? "plan" : "roll-up"}:{" "}
                {viewLevel === "plan" && !isRollup && planMeta?.status && planMeta.status !== "current" ? (
                  // Dashboards cover plans of record only (RD9-2): no link that cannot show this plan.
                  <>shown on Operational Dashboard › Cost once this plan is the plan of record</>
                ) : (
                  <Link className="link-button" href={costLink(viewLevel === "plan" && !isRollup ? planMeta : null, rollupBa)}>
                    Operational Dashboard › Cost
                  </Link>
                )}
                {viewLevel === "plan" && !isRollup && planCost?.configured && planId ? (
                  <>
                    {" · "}
                    <button type="button" className="link-button" onClick={() => setGapOpen(true)}>Close the gap</button>
                  </>
                ) : null}
              </p>
            ) : null}
            {gapOpen && planId ? <CloseGapModal planId={planId} onClose={() => setGapOpen(false)} /> : null}
          </>
        ) : null}

        <div className="plan-tabs">
          {TABLES.filter((table) => !(isRollup && PLAN_ONLY_TABS.has(table.key))).map((table) => (
            <button
              key={table.key}
              type="button"
              className={`plan-tab ${activeTab === table.key ? "active" : ""}`}
              onClick={() => {
                if (table.key !== activeTab) confirmLeave(() => setActiveTab(table.key));
              }}
            >
              {table.label}
            </button>
          ))}
        </div>

        <div className="plan-tab-body">
          <div className="plan-tab-title">
            <h3>{activeConfig.label}</h3>
            {activeConfig.description ? <p>{activeConfig.description}</p> : null}
            {activeConfig.key === "attr" && supplyMeta.tenure ? (
              <p className="forecast-muted">
                Attrition by tenure band is on (Settings › Attrition by tenure): each cohort leaves at its own band&apos;s rate, so
                Planned Attrition % is the effective rate for the whole team. Leavers by band and headcount before/after
                attrition are shown at the bottom.
              </p>
            ) : null}
            {/* Each note shows where it applies (RC12-6): demand and working-day notes on every tab,
                leave-calendar notes on Shrinkage, leaver notes on Attrition. */}
            {notesFor(supplyMeta, ["demand", "calendar"]).length ? (
              <ul className="plan-hiring-warn" role="note" aria-label="Calculation notes">
                {notesFor(supplyMeta, ["demand", "calendar"]).map((w) => <li key={w}>{w}</li>)}
              </ul>
            ) : null}
            {activeConfig.key === "shr" && notesFor(supplyMeta, ["leave"]).length ? (
              <ul className="plan-hiring-warn" role="note" aria-label="Leave calendar warnings">
                {notesFor(supplyMeta, ["leave"]).map((w) => <li key={w}>{w}</li>)}
              </ul>
            ) : null}
            {activeConfig.key === "attr" && notesFor(supplyMeta, ["leavers"]).length ? (
              // Leavers typed above the headcount are kept as typed and applied up to it (RC11-5).
              <ul className="plan-hiring-warn" role="note" aria-label="Leaver warnings">
                {notesFor(supplyMeta, ["leavers"]).map((w) => <li key={w}>{w}</li>)}
              </ul>
            ) : null}
          </div>
          {canEdit && grain !== "week" ? (
            <p className="plan-grain-hint" role="note">{grain === "month" ? GRAIN_EDIT_HINT : DAY_EDIT_HINT}</p>
          ) : null}
          {activeConfig.key === "xskill" ? (
            <div className="plan-rollup">
              <div className="plan-meta" style={{ marginBottom: 12 }}>
                {formatMetaRow("Required FTE", String(orgHiring.required_fte ?? 0))}
                {formatMetaRow("Supply FTE", String(orgHiring.supply_fte ?? 0))}
                {formatMetaRow("Pre-Rebalance Shortfall (weekly avg)", String(orgHiring.estimated_shortfall_fte ?? 0))}
                {formatMetaRow("Peak Weekly Shortfall", String(orgHiring.peak_shortfall_fte ?? 0))}
                {formatMetaRow("Hiring Saved", String(orgHiring.potential_hiring_saved_fte ?? 0))}
                {formatMetaRow("Net Hiring", String(orgHiring.net_hiring_fte ?? 0))}
                {formatMetaRow("Post-Rebalance Shortfall (weekly avg)", String(orgHiring.post_rebalance_shortfall_fte ?? 0))}
                {formatMetaRow("Efficiency %", String(orgHiring.cross_skill_efficiency_pct ?? 0))}
                {formatMetaRow("Max Lend %", String(orgHiring.max_lend_pct ?? 0))}
                {formatMetaRow("Locked Scopes", String(orgHiring.locked_critical_scope_count ?? 0))}
              </div>
              {xskillLoading ? <div className="plan-message plan-message--info">Loading rebalancing preview…</div> : null}
              <div style={{ marginBottom: 12 }}>
                <h4 style={{ margin: "8px 0" }}>Borrow / Lend Moves</h4>
                <DataTable data={rebalanceRows} emptyLabel="No borrowing/lending moves for this scope." />
              </div>
              <div>
                <h4 style={{ margin: "8px 0" }}>Scope Balance</h4>
                <DataTable data={scopeBalanceRows} emptyLabel="No scope balance rows available." />
              </div>
            </div>
          ) : activeConfig.key === "drift" && planId && !isRollup ? (
            <BaselinesDriftPanel planId={planId} isHistory={isHistory} canWrite={canWrite} />
          ) : activeConfig.key === "history" && planId && !isRollup ? (
            <HistoryPanel planId={planId} />
          ) : isRollup ? (
            <div className="plan-rollup">
              <DataTable
                data={filteredRows}
                emptyLabel="No roll-up data available yet."
                dateMode={grain === "month" ? "month" : "day"}
                wrapperRef={lowerTableRef}
              />
              {demandByDimensionPanel ? (
                <div className="plan-rollup-dimension">{demandByDimensionPanel}</div>
              ) : null}
            </div>
          ) : activeConfig.key === "emp" ? (
            <>
              {rosterPiiHidden ? (
                <p className="plan-scenarios-hint plan-readonly-note" role="note">
                  You have view-only access to this business area, so only the columns the calculation uses (and any your system administrator made visible) are shown; names, employee IDs, managers and other personal details are hidden.
                </p>
              ) : null}
              {renderRoster()}
            </>
          ) : activeConfig.key === "nh" ? (
            renderNewHire()
          ) : activeConfig.key === "notes" ? (
            renderNotes()
          ) : canEdit ? (
            <>
            <BulkEditBar
              rows={filteredRows}
              inputMetrics={EDITABLE_METRICS[activeConfig.key] ?? new Set<string>()}
              canEdit={canTypeCell}
              grain={grain}
              tableLabel={activeConfig.label}
              fileStem={`plan_${planId ?? ""}_${activeConfig.key}`}
              onApply={(rows, msg) => { handleFilteredChange(rows); notify("success", msg); }}
              onProblem={(msg) => notify("warning", msg)}
            />
            <EditableTable
              data={filteredRows}
              editableColumns={editableColumns}
              isRowEditable={(row) => Boolean(EDITABLE_METRICS[activeConfig.key]?.has(String(row?.metric ?? "")))}
              cellLockReason={grain === "day" && dayLocks ? (row, col) =>
                dayLocks.days.has(col) && dayLocks.rates[activeConfig.key]?.has(String(row?.metric ?? ""))
                  ? "Not a working day: rates are set for working days only" : null : undefined}
              onChange={handleFilteredChange}
              onPasteBlock={(metric, col, text) => {
                const res = applyPaste(filteredRows, metric, col, parsePaste(text), canTypeCell);
                // Values like "12,5" are refused, not guessed (RB8-8): say which and how to fix them.
                const twoWays = (res.notUnderstood
                  ? ` ${res.notUnderstood.count} value(s) could be read two ways (e.g. "${res.notUnderstood.example}"): write it with a decimal point and no thousands separators (e.g. 1250 or 1.25).` : "")
                  + (res.percentRefused ? ` ${res.percentRefused.count} value(s) with % left out (e.g. "${res.percentRefused.example}"): % is only for percent rows such as Shrinkage; type the number without %.` : "");
                if (!res.changed) { notify("warning", `Nothing pasted: the block only covers calculated or locked cells, or values that are not numbers.${twoWays}`); return; }
                handleFilteredChange(res.rows);
                notify(twoWays ? "warning" : "success", `${res.changed} cell(s) pasted${res.skipped ? `; ${res.skipped} left out (calculated, locked, past the last ${grain} or not a number)` : ""}.${twoWays} Review them and Save.`);
              }}
              wrapperRef={lowerTableRef}
            />
            </>
          ) : (
            <DataTable
              data={filteredRows}
              emptyLabel="No data available."
              dateMode={grain === "month" ? "month" : "day"}
              wrapperRef={lowerTableRef}
            />
          )}
        </div>
      </div>

      {!isRollup ? (
        <>
          <button type="button" className="plan-options-toggle" onClick={() => setOptionsOpen((prev) => !prev)}>
            <Icon name="settings" size={14} /> Options
          </button>
          <div className={`plan-options-panel ${optionsOpen ? "open" : ""}`} role="dialog" aria-label="Plan options" aria-hidden={!optionsOpen}
            inert={!optionsOpen} onKeyDown={(e) => { if (e.key === "Escape" && !e.defaultPrevented) setOptionsOpen(false); }}>
            <div className="plan-options-header">
              <h4>Options</h4>
              <button type="button" className="btn btn-light closeOptions" aria-label="Close options" onClick={() => setOptionsOpen(false)}>
                <svg width="16" height="16" viewBox="0 0 16 16">
                  <line x1="2" y1="2" x2="14" y2="14" stroke="white" strokeWidth="2"/>
                  <line x1="14" y1="2" x2="2" y2="14" stroke="white" strokeWidth="2"/>
                </svg>
              </button>
            </div>
            <div className="plan-options-meta">
              <div>
                <span>Plan Type</span>
                <strong>{planMeta?.plan_type || "Volume Based"}</strong>
              </div>
              <div>
                <span>Start Week</span>
                <strong>{formatDate(planMeta?.start_week)}</strong>
              </div>
              <div>
                <span>End Week</span>
                <strong>{formatDate(planMeta?.end_week)}</strong>
              </div>
              <div>
                <span>Created By</span>
                <strong>{userName(planMeta?.created_by)}</strong>
              </div>
              <div>
                <span>Created On</span>
                <strong>{formatDateTime(planMeta?.created_at)}</strong>
              </div>
              <div>
                <span>Last Updated By</span>
                <strong>{userName(planMeta?.updated_by)}</strong>
              </div>
              <div>
                <span>Last Updated On</span>
                <strong>{formatDateTime(planMeta?.updated_at)}</strong>
              </div>
            </div>

            <div className="plan-options-actions">
              <button
                type="button"
                className="btn btn-light"
                onClick={() => {
                  setSwitchOpen(true);
                  void loadScopeOptions();
                }}
              >
                <Icon name="shuffle" size={16} /><span>Switch</span>
              </button>
              <button
                type="button"
                className="btn btn-light"
                onClick={() => {
                  setCompareOpen(true);
                  void loadScopeOptions();
                }}
              >
                <Icon name="compare" size={16} /><span>Compare</span>
              </button>
              <button
                type="button"
                className="btn btn-light"
                onClick={() => {
                  setViewDraftFrom(viewFrom);
                  setViewDraftTo(viewTo);
                  setViewProblem("");
                  setViewModalOpen(true);
                }}
              >
                <Icon name="calendar" size={16} /><span>View range</span>
              </button>
              <button type="button" className="btn btn-light" onClick={() => setSaveAsOpen(true)} disabled={!canWrite}
                title={canWrite ? "Save as" : lockedReason}>
                <Icon name="save" size={16} /><span>Save as</span>
              </button>
              <button type="button" className="btn btn-light" onClick={handleExport}>
                <Icon name="download" size={16} /><span>Export</span>
              </button>
              <button
                type="button"
                className="btn btn-light"
                onClick={() => setExtendOpen(true)}
                disabled={editLocked}
                title={editLocked ? lockedReason : "Extend plan"}
              >
                <Icon name="plus" size={16} /><span>Extend</span>
              </button>
              <button type="button" className="btn btn-danger" onClick={() => setDeleteConfirmOpen(true)} disabled={!canWrite}
                title={canWrite ? "Delete plan" : lockedReason}>
                Delete Plan
              </button>
            </div>


            <div className="plan-options-whatif">
              <h5>Live What-If</h5>
              <p className="plan-scenarios-hint plan-whatif-personal" role="note">
                Personal view: an applied what-if is visible only to you and does not change the plan. Compare, export,
                roll-ups, the hiring solver and the workspace figures always use the plan as saved.
              </p>
              <div className="plan-whatif-grid">
                <label>
                  AHT/SUT Delta (%)
                  <SignedNumberInput
                    value={whatIf.ahtDelta}
                    step={5}
                    aria-describedby="aht-hint"
                    onChange={(next) => setWhatIf((prev) => ({ ...prev, ahtDelta: next }))}
                  />
                  <small id="aht-hint" className="forecast-muted">
                    {ahtApplies
                      ? isBackOffice ? "Changes the SUT (minutes per item)" : "Changes the handling time"
                      : "More time per item = proportionally more FTE"}
                  </small>
                </label>                <label>
                  Shrink Delta (%)
                  <SignedNumberInput
                    value={whatIf.shrinkDelta}
                    step={1}
                    onChange={(next) => setWhatIf((prev) => ({ ...prev, shrinkDelta: next }))}
                  />
                </label>
                <label>
                  Attrition Delta (% pts per week)
                  <SignedNumberInput
                    value={whatIf.attrDelta}
                    step={1}
                    onChange={(next) => setWhatIf((prev) => ({ ...prev, attrDelta: next }))}
                  />
                </label>
                <label>
                  {isFteDemandPlan ? "FTE Demand Delta (%)" : "Forecast Delta (%)"}
                  <SignedNumberInput
                    value={whatIf.volDelta}
                    step={1}
                    onChange={(next) => setWhatIf((prev) => ({ ...prev, volDelta: next }))}
                  />
                </label>
                {isFteDemandPlan ? (
                  <label>
                    FTE Demand Delta (± FTE)
                    <SignedNumberInput
                      value={whatIf.fteDelta}
                      step={1}
                      aria-describedby="fte-delta-hint"
                      onChange={(next) => setWhatIf((prev) => ({ ...prev, fteDelta: next }))}
                    />
                    <small id="fte-delta-hint" className="forecast-muted">Adds or removes this many FTE every period</small>
                  </label>
                ) : null}
                <label>
                  Deflection Delta (% pts)
                  <SignedNumberInput
                    min={-100}
                    max={100}
                    value={whatIf.deflectionDelta}
                    step={1}
                    aria-describedby="deflection-delta-hint"
                    onChange={(next) => setWhatIf((prev) => ({ ...prev, deflectionDelta: next }))}
                  />
                  <small id="deflection-delta-hint" className="forecast-muted">
                    Moves every automation initiative&apos;s target (e.g. −5 = a 15% bot reaches 10%); no effect without one
                  </small>
                </label>
                <label>
                  Cross-Skill Efficiency (%)
                  <input
                    className="input"
                    type="number"
                    min={0}
                    max={100}
                    value={whatIf.xskillEfficiencyPct}
                    step={1}
                    onChange={(event) =>
                      setWhatIf((prev) => ({ ...prev, xskillEfficiencyPct: Number(event.target.value) }))
                    }
                  />
                </label>
                <label>
                  Max Lend (%)
                  <input
                    className="input"
                    type="number"
                    min={0}
                    max={100}
                    value={whatIf.xskillMaxLendPct}
                    step={1}
                    onChange={(event) =>
                      setWhatIf((prev) => ({ ...prev, xskillMaxLendPct: Number(event.target.value) }))
                    }
                  />
                </label>
              </div>
              <label className="plan-whatif-checkbox">
                <input
                  type="checkbox"
                  checked={whatIf.backlogCarryover}
                  onChange={(event) => setWhatIf((prev) => ({ ...prev, backlogCarryover: event.target.checked }))}
                />
                Apply backlog to next week (Back Office: adds the projected backlog to the next week&apos;s requirement)
              </label>
              <label className="plan-whatif-checkbox">
                <input
                  type="checkbox"
                  checked={whatIf.rebalanceEnabled}
                  onChange={(event) => setWhatIf((prev) => ({ ...prev, rebalanceEnabled: event.target.checked }))}
                />
                Enable cross-skill borrowing/lending
              </label>
              <div style={{ marginTop: 8 }}>
                <div className="label">Lock Critical Teams</div>
                <MultiSelect
                  options={lockCriticalTeamChoices}
                  values={whatIf.lockCriticalTeams}
                  onChange={(next) => setWhatIf((prev) => ({ ...prev, lockCriticalTeams: next }))}
                  placeholder="Select protected teams"
                />
              </div>
              <div className="plan-whatif-actions">
                <button
                  type="button"
                  className="btn btn-light"
                  // The preview is on the Borrow / Lend tab, which loads it when opened (B11-9).
                  onClick={() => (activeTab === "xskill" ? void loadRebalancePreview() : confirmLeave(() => setActiveTab("xskill")))}
                >
                  Preview Rebalance
                </button>
                <button type="button" className="btn btn-primary" onClick={handleApplyWhatIf} disabled={isHistory}
                  title={isHistory ? lockedReason : undefined}>
                  Apply What-If
                </button>
                <button type="button" className="btn btn-light" onClick={handleClearWhatIf} disabled={isHistory}
                  title={isHistory ? lockedReason : undefined}>
                  Clear
                </button>
              </div>
            </div>

            {!isRollup ? (
              <div className="plan-options-scenarios">
                <h5>Saved Scenarios</h5>
                <p className="plan-scenarios-hint">
                  Save the current What-If dials as a named, reusable case — then re-apply or compare them side by side.
                </p>
                <div className="plan-scenarios-save">
                  <input
                    className="input"
                    type="text"
                    placeholder="Scenario name (e.g. Peak season, Downside)"
                    value={scenarioName}
                    onChange={(event) => setScenarioName(event.target.value)}
                    disabled={scenarioBusy || editLocked}
                  />
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={handleSaveScenario}
                    disabled={scenarioBusy || editLocked}
                  >
                    Save current dials
                  </button>
                </div>
                {scenarios.length ? (
                  <ul className="plan-scenarios-list">
                    {scenarios.map((scenario) => (
                      <li key={scenario.scenario_id} className="plan-scenario-row">
                        <div className="plan-scenario-meta">
                          <span className="plan-scenario-name">{scenario.name}</span>
                          {scenario.updated_ts ? (
                            <span className="plan-scenario-ts">{String(scenario.updated_ts).slice(0, 10)}</span>
                          ) : null}
                        </div>
                        <div className="plan-scenario-actions">
                          <button
                            type="button"
                            className="btn btn-light btn-sm"
                            onClick={() => void handleApplyScenario(scenario)}
                            disabled={scenarioBusy || isHistory}
                            title={isHistory ? lockedReason : undefined}
                          >
                            Apply
                          </button>
                          <button
                            type="button"
                            className="btn btn-light btn-sm"
                            onClick={() => setAskDeleteScenario(scenario)}
                            disabled={scenarioBusy || editLocked}
                          >
                            Delete
                          </button>
                        </div>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <div className="plan-scenarios-empty">No saved scenarios yet.</div>
                )}
                {scenarios.length ? (
                  <div className="plan-scenarios-compare-actions">
                    <button
                      type="button"
                      className="btn btn-light"
                      ref={compareScenariosRef}
                      onClick={handleCompareScenarios}
                      aria-disabled={scenarioBusy || undefined}
                    >
                      Compare scenarios
                    </button>
                  </div>
                ) : null}
              </div>
            ) : null}

            {!isRollup ? (
              <div className="plan-options-risk">
                <h5>Risk-Based Staffing</h5>
                <p className="plan-scenarios-hint">
                  Required FTE if you staffed to a higher percentile of demand. The demand band uses the Demand CV
                  you type (a fraction: 0.12 = 12%), or 10% when blank.
                </p>
                <div className="plan-risk-controls">
                  <label>
                    Demand CV (blank = 10%; fraction, e.g. 0.12)
                    <input
                      className="input"
                      type="number"
                      step="0.01"
                      min={0}
                      placeholder="e.g. 0.12"
                      value={riskCv}
                      onChange={(e) => setRiskCv(e.target.value)}
                    />
                  </label>
                  <button type="button" className="btn btn-primary" onClick={handleRiskBand} disabled={riskBusy}>
                    Compute risk band
                  </button>
                </div>
                {riskBand?.percentiles?.length ? (
                  <div className="plan-risk-result">
                    <div className="plan-scenarios-hint">
                      CV {riskBand.cv} ({riskBand.cv_source})
                    </div>
                    <div className="table-wrap">
                      <table className="table plan-risk-table">
                        <thead>
                          <tr>
                            <th>Percentile</th>
                            <th className="num">Demand ×</th>
                            <th className="num">Req FTE (avg)</th>
                            <th className="num">Req FTE (peak)</th>
                            <th className="num">vs P50 (peak)</th>
                          </tr>
                        </thead>
                        <tbody>
                          {riskBand.percentiles.map((p) => {
                            const basePeak = riskBand.baseline_peak;
                            const delta =
                              p.peak !== null && basePeak !== null ? Math.round((p.peak - basePeak) * 10) / 10 : null;
                            return (
                              <tr key={p.percentile} className={p.percentile === "p50" ? "" : "plan-risk-row--upper"}>
                                <td>{p.percentile.toUpperCase()}</td>
                                <td className="num">{p.demand_multiplier.toFixed(2)}</td>
                                <td className="num">{p.avg ?? "—"}</td>
                                <td className="num">{p.peak ?? "—"}</td>
                                <td className="num">{delta === null ? "—" : delta > 0 ? `+${delta}` : delta}</td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  </div>
                ) : null}
              </div>
            ) : null}

            {!isRollup ? (
              <div className="plan-options-hiring">
                <h5>Hiring Plan Solver</h5>
                <p className="plan-scenarios-hint">
                  Recommends new-hire class start weeks and sizes to close the projected FTE shortfall, accounting for
                  the training + nesting lead time and this site&apos;s hiring limits (Settings › Hiring limits: trainer
                  capacity, classroom seats, class sizes, gap between starts, recruiting lead time, start days, blackouts).
                </p>
                <div className="plan-hiring-params">
                  <label>
                    Training wks
                    <input
                      className="input"
                      type="number"
                      min={0}
                      value={hiringParams.trainingWeeks}
                      onChange={(e) => setHiringParams((p) => ({ ...p, trainingWeeks: Number(e.target.value) }))}
                    />
                  </label>
                  <label>
                    Nesting wks
                    <input
                      className="input"
                      type="number"
                      min={0}
                      value={hiringParams.nestingWeeks ?? ""}
                      placeholder="Settings"
                      onChange={(e) => setHiringParams((p) => ({ ...p, nestingWeeks: e.target.value === "" ? null : Number(e.target.value) }))}
                    />
                  </label>
                  <label>
                    Buffer %
                    <input
                      className="input"
                      type="number"
                      min={0}
                      value={hiringParams.bufferPct}
                      onChange={(e) => setHiringParams((p) => ({ ...p, bufferPct: Number(e.target.value) }))}
                    />
                  </label>
                  <label>
                    Weekly attrition %
                    <input
                      className="input"
                      type="number"
                      min={0}
                      value={hiringParams.attritionPct}
                      placeholder="Plan's planned attrition"
                      title="Leave blank to use the plan's planned attrition (its tenure bands when set, which also count people leaving during training and nesting)"
                      onChange={(e) => setHiringParams((p) => ({ ...p, attritionPct: e.target.value }))}
                    />
                  </label>
                </div>
                <div className="plan-whatif-actions">
                  <button type="button" className="btn btn-primary" onClick={handleRecommendHiring} disabled={hiringBusy}>
                    Recommend hiring plan
                  </button>
                  {hiringPlan?.classes?.length ? (
                    <button type="button" className="btn btn-light" onClick={handleApplyHiring} disabled={hiringBusy || editLocked}>
                      Apply as classes
                    </button>
                  ) : null}
                </div>
                {hiringPlan?.status === "ok" ? (
                  <div className="plan-hiring-result">
                    <div className="plan-hiring-summary">
                      <span>
                        Weeks short: <strong>{hiringPlan.summary?.weeks_short_before ?? 0}</strong> →{" "}
                        <strong>{hiringPlan.summary?.weeks_short_after ?? 0}</strong>
                      </span>
                      <span>
                        Starters: <strong>{hiringPlan.summary?.total_grads ?? 0}</strong>
                        {hiringPlan.summary?.total_expected_graduates != null &&
                        hiringPlan.summary.total_expected_graduates !== hiringPlan.summary.total_grads ? (
                          <> (expected graduates <strong>{hiringPlan.summary.total_expected_graduates}</strong>)</>
                        ) : null}
                      </span>
                      <span>
                        Peak gap: <strong>{hiringPlan.summary?.peak_shortfall_before ?? 0}</strong> →{" "}
                        <strong>{hiringPlan.summary?.peak_shortfall_after ?? 0}</strong>
                      </span>
                      {hiringPlan.too_soon_weeks?.length ? (
                        <span className="plan-hiring-warn" role="note">
                          ⚠ {hiringPlan.too_soon_weeks.length} short week{hiringPlan.too_soon_weeks.length === 1 ? "" : "s"} (
                          {hiringPlan.too_soon_weeks[0]}
                          {hiringPlan.too_soon_weeks.length > 1 ? ` to ${hiringPlan.too_soon_weeks[hiringPlan.too_soon_weeks.length - 1]}` : ""}) fall
                          before a class starting at the earliest allowed start ({hiringPlan.earliest_start_week}, after any
                          recruiting lead time) could reach production ({hiringPlan.lead_weeks ?? 0} weeks of training + nesting,
                          so {hiringPlan.earliest_production_week} at the earliest). Cover those with overtime, borrowing or
                          other levers.
                        </span>
                      ) : null}
                      {hiringPlan.attrition_source === "tenure" ? (
                        <span>
                          Attrition: <strong>tenure bands</strong> from production start (class sizes allow for training and
                          nesting throughput, then for leavers by tenure)
                        </span>
                      ) : null}
                    </div>
                    {hiringPlan.unclosed?.length ? (
                      <div className="plan-hiring-unclosed" role="note" aria-label="Gaps the hiring plan cannot close">
                        <strong>Not closed, and why:</strong>
                        <ul>
                          {hiringPlan.unclosed.map((u) => (
                            <li key={`${u.constraint}-${u.weeks[0]}`}>
                              <span className="plan-hiring-warn">{u.message}</span> — up to {u.peak_gap_fte} FTE short
                            </li>
                          ))}
                        </ul>
                      </div>
                    ) : null}
                    {hiringPlan.classes?.length ? (
                      <div className="table-wrap">
                        <table className="table plan-hiring-table">
                          <thead>
                            <tr>
                              <th>Start date</th>
                              <th>Production week</th>
                              <th className="num">Starters</th>
                              <th className="num">Expected graduates</th>
                              <th>Notes</th>
                            </tr>
                          </thead>
                          <tbody>
                            {hiringPlan.classes.map((c, idx) => (
                              <tr key={`${c.start_week}-${c.production_week}-${idx}`}>
                                <td>{c.start_date || c.start_week}</td>
                                <td>{c.production_week}</td>
                                <td className="num">{c.grads_needed}</td>
                                <td className="num">{c.expected_graduates ?? c.grads_needed}</td>
                                <td>{[c.uncoverable_in_time ? "late (best effort)" : "", ...(c.notes ?? [])].filter(Boolean).join("; ")}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    ) : (
                      <div className="plan-scenarios-empty">
                        {hiringPlan.too_soon_weeks?.length
                          ? "No new classes would help: every short week comes before new hires could be productive."
                          : "No shortfall — no hiring needed."}
                      </div>
                    )}
                  </div>
                ) : null}
              </div>
            ) : null}

            {!isRollup ? (
              <div className="plan-options-mc">
                <h5>Monte Carlo (Demand Risk)</h5>
                <p className="plan-scenarios-hint">
                  Simulates uncertain demand (one demand level per draw, applied to every current and future week) and
                  shows the probability that supply covers demand in every week, week by week. The spread uses the
                  Demand CV you type (a fraction), or 10% when blank.
                </p>
                <div className="plan-risk-controls">
                  <label>
                    Demand CV (blank = 10%; fraction, e.g. 0.12)
                    <input
                      className="input"
                      type="number"
                      step="0.01"
                      min={0}
                      placeholder="e.g. 0.12"
                      value={mcCv}
                      onChange={(e) => setMcCv(e.target.value)}
                    />
                  </label>
                  <button type="button" className="btn btn-primary" onClick={handleMonteCarlo} disabled={mcBusy}>
                    {mcBusy ? "Simulating…" : "Run simulation"}
                  </button>
                </div>
                {mcResult?.status === "ok" ? (
                  <div className="plan-mc-result">
                    <div className="plan-scenarios-hint">
                      {mcResult.draws} draws · CV {mcResult.cv} ({mcResult.cv_source})
                      {mcResult.requirement_model === "recalculated"
                        ? " · requirement recalculated at each demand level (queue-sized plan)"
                        : mcResult.requirement_model === "proportional"
                          ? " · requirement scaled in proportion to demand"
                          : ""}
                    </div>
                    <div className="plan-mc-grid">
                      <div
                        className={`plan-mc-stat ${
                          (mcResult.shortfall_prob ?? 0) > 0.25 ? "plan-mc-stat--risk" : ""
                        }`}
                      >
                        <span className="plan-mc-stat__label">P(every week covered)</span>
                        <span className="plan-mc-stat__value">
                          {mcResult.coverage_prob === null || mcResult.coverage_prob === undefined
                            ? "—"
                            : `${Math.round(mcResult.coverage_prob * 100)}%`}
                        </span>
                      </div>
                      <div className="plan-mc-stat">
                        <span className="plan-mc-stat__label">Expected short weeks</span>
                        <span className="plan-mc-stat__value">
                          {mcResult.expected_short_weeks ?? "—"}
                          {mcResult.weeks_considered ? ` of ${mcResult.weeks_considered}` : ""}
                        </span>
                      </div>
                      <div className="plan-mc-stat">
                        <span className="plan-mc-stat__label">Peak week required P50</span>
                        <span className="plan-mc-stat__value">{mcResult.required_p50}</span>
                      </div>
                      <div className="plan-mc-stat">
                        <span className="plan-mc-stat__label">Peak week required P90</span>
                        <span className="plan-mc-stat__value">{mcResult.required_p90}</span>
                      </div>
                      <div className="plan-mc-stat">
                        <span className="plan-mc-stat__label">Peak week required P95</span>
                        <span className="plan-mc-stat__value">{mcResult.required_p95}</span>
                      </div>
                      <div className="plan-mc-stat">
                        <span className="plan-mc-stat__label">Peak week supply</span>
                        <span className="plan-mc-stat__value">{mcResult.supply ?? "—"}</span>
                      </div>
                    </div>
                    {mcResult.coverage_by_week?.length ? (
                      <div className="plan-mc-weeks">
                        <table className="plan-mc-weeks__table">
                          <caption className="plan-scenarios-hint">
                            Chance each week is covered{mcResult.peak_week ? ` (peak week ${mcResult.peak_week})` : ""}
                          </caption>
                          <thead>
                            <tr>
                              <th scope="col">Week</th>
                              <th scope="col">Required</th>
                              <th scope="col"><abbr title="Required FTE at the 90th percentile of demand">P90</abbr></th>
                              <th scope="col">Supply</th>
                              <th scope="col">P(covered)</th>
                            </tr>
                          </thead>
                          <tbody>
                            {mcResult.coverage_by_week.map((w) => (
                              <tr key={w.week} className={w.coverage_prob < 0.75 ? "plan-mc-weeks__risk" : undefined}>
                                <td>{w.week}</td>
                                <td>{w.required}</td>
                                <td>{w.required_p90}</td>
                                <td>{w.supply}</td>
                                <td>{Math.round(w.coverage_prob * 100)}%</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    ) : null}
                  </div>
                ) : null}
              </div>
            ) : null}

            {!isRollup ? (
              <div className="plan-options-segment">
                <h5>Segment</h5>
                <p className="plan-scenarios-hint">
                  An optional tag for this plan (e.g. tenure, language, LOB, customer tier) you can filter by on the
                  Planning list. It does not affect any calculation.
                </p>
                <div className="plan-segment-controls">
                  <input
                    className="input"
                    type="text"
                    placeholder="e.g. Tenured, Spanish, Premier"
                    value={segmentInput}
                    onChange={(e) => setSegmentInput(e.target.value)}
                    disabled={segmentBusy || editLocked}
                  />
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={handleSaveSegment}
                    disabled={segmentBusy || editLocked}
                  >
                    {segmentBusy ? "Saving…" : "Save"}
                  </button>
                </div>
              </div>
            ) : null}

            {!isRollup && editableDims.length ? (
              <div className="plan-options-dimensions">
                <h5>Dimensions</h5>
                <p className="plan-scenarios-hint">
                  Optional custom tags for this plan (set up in Settings → Plan dimensions). They organise and filter
                  plans and do not affect any calculation.
                </p>
                <div className="plan-dim-controls">
                  {editableDims.map((dim) => (
                    <label key={dim.key} className="plan-dim-field">
                      <span>{dim.label}</span>
                      {dim.values && dim.values.length ? (
                        <select
                          className="input"
                          value={dimValues[dim.key] || ""}
                          onChange={(e) => setDimValues((prev) => ({ ...prev, [dim.key]: e.target.value }))}
                          disabled={dimBusy || editLocked}
                        >
                          <option value="">—</option>
                          {dim.values.map((v) => (
                            <option key={v} value={v}>
                              {v}
                            </option>
                          ))}
                        </select>
                      ) : (
                        <input
                          className="input"
                          type="text"
                          value={dimValues[dim.key] || ""}
                          onChange={(e) => setDimValues((prev) => ({ ...prev, [dim.key]: e.target.value }))}
                          disabled={dimBusy || editLocked}
                        />
                      )}
                    </label>
                  ))}
                </div>
                <div className="plan-whatif-actions">
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={handleSaveDimensions}
                    disabled={dimBusy || editLocked}
                  >
                    {dimBusy ? "Saving…" : "Save dimensions"}
                  </button>
                </div>
              </div>
            ) : null}

            {!isRollup && approval ? (
              <div className="plan-options-approval">
                <h5>Approval</h5>
                <div className="plan-approval-status">
                  <span className={`plan-approval-chip plan-approval-chip--${approval.status}`}>{approval.status}</span>
                  {approval.actor ? (
                    <span className="plan-approval-meta">
                      by <PersonName name={approval.actor} renamed={approval.actor_renamed} idpName={approval.actor_idp_name} />
                      {approval.ts ? ` · ${String(approval.ts).slice(0, 10)}` : ""}
                    </span>
                  ) : null}
                </div>
                {approval.status === "approved" || approval.status === "submitted" ? (
                  <p className="plan-scenarios-hint" role="note">
                    Editing this plan sends it back to Draft (recalculating, notes and your what-if do not).
                  </p>
                ) : null}
                {(approval.available_actions ?? []).length ? (
                  <>
                    <input
                      className="input"
                      type="text"
                      placeholder="Optional note"
                      value={approvalNote}
                      onChange={(e) => setApprovalNote(e.target.value)}
                      style={{ marginBottom: 8 }}
                    />
                    <div className="plan-whatif-actions">
                      {(approval.available_actions ?? []).map((action) => {
                        const labels: Record<string, string> = {
                          submit: "Submit for approval",
                          approve: "Approve",
                          reject: "Reject",
                          reopen: "Reopen",
                          withdraw: "Withdraw submission"
                        };
                        const primary = action === "submit" || action === "approve";
                        return (
                          <button
                            key={action}
                            type="button"
                            className={`btn ${primary ? "btn-primary" : "btn-light"}`}
                            onClick={() => void handleApprovalAction(action)}
                            disabled={approvalBusy}
                          >
                            {labels[action] ?? action}
                          </button>
                        );
                      })}
                    </div>
                  </>
                ) : null}
                {(approval.history ?? []).length ? (
                  <ul className="plan-approval-history">
                    {(approval.history ?? []).slice(-6).reverse().map((h, idx) => (
                      <li key={idx}>
                        <span>{h.action === "edited" ? String(h.note || "edited → draft") : String(h.action || "")}</span>
                        <span className="plan-approval-meta">
                          <PersonName name={String(h.actor || "")} renamed={Boolean(h.actor_renamed)} idpName={String(h.actor_idp_name || "")} />
                          {h.ts || h.created_at ? ` · ${String(h.ts || h.created_at).slice(0, 10)}` : ""}
                        </span>
                      </li>
                    ))}
                  </ul>
                ) : null}
              </div>
            ) : null}

            {!isRollup ? (
              <div className="plan-options-alloc">
                <h5>Top-Down Allocation</h5>
                <p className="plan-scenarios-hint">
                  Spread an org/BA-level target (a hiring number, an FTE cap) down to the child scopes by a chosen basis.
                </p>
                <div className="plan-alloc-controls">
                  <label>
                    Target
                    <input
                      className="input"
                      type="number"
                      min={0}
                      placeholder="e.g. 120"
                      value={allocTarget}
                      onChange={(e) => setAllocTarget(e.target.value)}
                    />
                  </label>
                  <label>
                    Basis
                    <select className="input" value={allocBasis} onChange={(e) => setAllocBasis(e.target.value)}>
                      <option value="required">Required FTE</option>
                      <option value="shortfall">Shortfall</option>
                      <option value="supply">Supply FTE</option>
                      <option value="equal">Equal split</option>
                    </select>
                  </label>
                  <label className="plan-whatif-checkbox" style={{ alignSelf: "end" }}>
                    <input type="checkbox" checked={allocInteger} onChange={(e) => setAllocInteger(e.target.checked)} />
                    Whole numbers
                  </label>
                </div>
                <div className="plan-whatif-actions">
                  <button type="button" className="btn btn-primary" onClick={handleAllocate} disabled={allocBusy}>
                    {allocBusy ? "Allocating…" : "Allocate"}
                  </button>
                </div>
                {allocResult?.status === "ok" ? (
                  <div className="plan-alloc-result">
                    <div className="plan-scenarios-hint">
                      {allocResult.target} by {allocResult.basis} → allocated {allocResult.allocated_total} across{" "}
                      {allocResult.allocations.length} scopes
                    </div>
                    <div className="table-wrap">
                      <table className="table plan-alloc-table">
                        <thead>
                          <tr>
                            <th>Scope</th>
                            <th className="num">Share</th>
                            <th className="num">Allocation</th>
                          </tr>
                        </thead>
                        <tbody>
                          {allocResult.allocations.slice(0, 40).map((a) => (
                            <tr key={a.scope}>
                              <td>{a.scope}</td>
                              <td className="num">{a.share_pct}%</td>
                              <td className="num">{a.allocation}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                    {allocResult.allocations.length > 40 ? (
                      <p className="plan-scenarios-hint">Showing the first 40 of {allocResult.allocations.length} scopes.</p>
                    ) : null}
                  </div>
                ) : null}
              </div>
            ) : null}

            {!isRollup ? (
              <div className="plan-options-optimizer">
                <h5>Cross-Skill Optimiser</h5>
                <p className="plan-scenarios-hint">
                  Week-by-week borrow/lend moves from this week on (a surplus in one week never covers another week&apos;s
                  shortfall). Teams lend only as the cost optimiser allows: the same channel at the same site, or teams
                  sharing a Cross-skill group (Settings). Uses the Cross-Skill Efficiency and Max Lend dials above. Lend FTE
                  is the average over the weeks; Peak is the largest weekly lend.
                </p>
                <label className="plan-check">
                  <input type="checkbox" checked={xskillCrossSite} onChange={(event) => setXskillCrossSite(event.target.checked)} />
                  {" "}Allow lending to the same channel at other sites
                </label>
                <div className="plan-whatif-actions">
                  <button type="button" className="btn btn-primary" onClick={handleOptimizeRebalance} disabled={optimizeBusy}>
                    {optimizeBusy ? "Optimising…" : "Optimise transfers"}
                  </button>
                </div>
                {optimizedRebalance ? (
                  <div className="plan-optimizer-result">
                    <div className="plan-scenarios-hint">
                      {optimizedRebalance.summary.within_ba_pct ?? 0}% within BA ·{" "}
                      {optimizedRebalance.summary.within_channel_pct ?? 0}% within channel · residual shortfall{" "}
                      {optimizedRebalance.summary.post_rebalance_shortfall_fte ?? 0} FTE
                    </div>
                    {optimizedRebalance.moves.length ? (
                      <div className="table-wrap">
                        <table className="table plan-optimizer-table">
                          <thead>
                            <tr>
                              <th>From</th>
                              <th>To</th>
                              <th className="num">Lend FTE (avg)</th>
                              <th className="num">Peak</th>
                              <th className="num">Weeks</th>
                              <th>Within</th>
                            </tr>
                          </thead>
                          <tbody>
                            {optimizedRebalance.moves.slice(0, 25).map((m, idx) => (
                              <tr key={`${m.from_scope}-${m.to_scope}-${idx}`}>
                                <td>{String(m.from_scope)}</td>
                                <td>{String(m.to_scope)}</td>
                                <td className="num">{m.lend_fte}</td>
                                <td className="num">{m.peak_lend_fte ?? "—"}</td>
                                <td className="num">{m.weeks ?? "—"}</td>
                                <td>{m.same_ba ? "BA" : m.same_channel ? "channel" : "cross-org"}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                        {optimizedRebalance.moves.length > 25 ? (
                          <p className="plan-scenarios-hint">Showing the first 25 of {optimizedRebalance.moves.length} moves.</p>
                        ) : null}
                      </div>
                    ) : (
                      <div className="plan-scenarios-empty">No transferable surplus to move.</div>
                    )}
                  </div>
                ) : null}
              </div>
            ) : null}

            {editableDims.length ? demandByDimensionPanel : null}

            <div className="plan-options-debug">
              <div className="plan-options-debug-head">
                <h5>Data sources</h5>
                <div className="plan-options-debug-actions">
                  <button
                    type="button"
                    className="btn btn-light"
                    onClick={() => {
                      setDebugOpen((prev) => {
                        const next = !prev;
                        if (next) {
                          void loadDebugInfo();
                        }
                        return next;
                      });
                    }}
                  >
                    {debugOpen ? "Hide" : "Show"}
                  </button>
                  <button
                    type="button"
                    className="btn btn-light"
                    onClick={() => void loadDebugInfo()}
                    disabled={!debugOpen}
                  >
                    Refresh
                  </button>
                </div>
              </div>
              {debugOpen ? (
                <>
                  {debugError ? <div className="plan-message">{debugError}</div> : null}
                  {lastRecomputeCause.length ? (
                    <div className="plan-message">
                      Last recompute cause: {lastRecomputeCause.join(", ")}
                    </div>
                  ) : null}
                  {debugInfo?.sources ? (
                    <table className="table plan-sources">
                      <thead>
                        <tr><th>Fed by</th><th>Rows</th><th>Covers</th></tr>
                      </thead>
                      <tbody>
                        {Object.entries(debugInfo.sources as Record<string, any>).map(([key, src]) => {
                          const rows = typeof src?.rows === "number"
                            ? src.rows
                            : Object.entries(src ?? {}).filter(([k, v]) => k !== "page" && typeof v === "number").reduce((a, [, v]) => a + Number(v), 0);
                          const covers = src?.scopes
                            ? (src.scopes as Array<any>).map((sc) => sc.scope).join(", ")
                            : src?.from ? `${src.from} → ${src.to}${src.grain ? ` (${src.grain})` : ""}` : "";
                          return (
                            <tr key={key} className={rows ? "" : "plan-sources-empty"}>
                              <td>{src?.page ?? key}</td>
                              <td>{src?.scopes ? "—" : rows}</td>
                              <td>{covers}</td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  ) : (
                    <pre className="plan-debug">{debugInfo ? JSON.stringify(debugInfo, null, 2) : "Loading..."}</pre>
                  )}
                </>
              ) : null}
            </div>
          </div>

          {viewModalOpen ? (
            <Modal className="ws-modal ws-modal-sm" onClose={() => setViewModalOpen(false)}>
                <div className="ws-modal-header" style={{ background: "#2f3747", color: "white" }}>
                  <h3>View Plan Between Weeks</h3>
                  <button type="button" className="btn btn-light closeOptions" aria-label="Close" onClick={() => setViewModalOpen(false)}>
                    <svg width="16" height="16" viewBox="0 0 16 16">
                      <line x1="2" y1="2" x2="14" y2="14" stroke="white" strokeWidth="2"/>
                      <line x1="14" y1="2" x2="2" y2="14" stroke="white" strokeWidth="2"/>
                    </svg>
                  </button>
                </div>
                <div className="ws-modal-body">
                  <div className="plan-modal-grid">
                    <label>
                      From
                      <input
                        className="input"
                        type="date"
                        value={viewDraftFrom}
                        onChange={(event) => setViewDraftFrom(event.target.value)}
                      />
                    </label>
                    <label>
                      To
                      <input
                        className="input"
                        type="date"
                        value={viewDraftTo}
                        onChange={(event) => setViewDraftTo(event.target.value)}
                      />
                    </label>
                  </div>
                  {viewProblem ? <div className="plan-message plan-message--error" role="alert">{viewProblem}</div> : null}
                </div>
                <div className="ws-modal-footer">
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => {
                      const problem = viewRangeProblem(viewDraftFrom, viewDraftTo);
                      setViewProblem(problem);
                      if (problem) return;
                      setViewModalOpen(false);
                      setViewFrom(viewDraftFrom);
                      setViewTo(viewDraftTo);
                      setMessage("View range applied.");
                    }}
                  >
                    Save
                  </button>
                  <button type="button" className="btn btn-light" onClick={() => setViewModalOpen(false)}>
                    Cancel
                  </button>
                </div>
            </Modal>
          ) : null}

          {scenarioCompare && scenarioCompare.length ? (
            <Modal className="ws-modal ws-modal-xl" labelledBy="scn-cmp-title" onClose={() => setScenarioCompare(null)}
              returnFocusTo={compareScenariosRef}>
                <div className="ws-modal-header">
                  <h3 id="scn-cmp-title">Compare scenarios</h3>
                  <button type="button" className="btn btn-light closeOptions" aria-label="Close" onClick={() => setScenarioCompare(null)}>
                    <svg width="16" height="16" viewBox="0 0 16 16">
                      <line x1="2" y1="2" x2="14" y2="14" stroke="white" strokeWidth="2"/>
                      <line x1="14" y1="2" x2="2" y2="14" stroke="white" strokeWidth="2"/>
                    </svg>
                  </button>
                </div>
                <div className="ws-modal-body plan-compare">
                  <p className="forecast-muted pcmp-note">
                    Weekly averages across the plan. Each scenario shows its value and, underneath, the difference from
                    the baseline (the plan with no What-If dials).
                    {scenarios.length > 4 ? ` Showing the first 4 of ${scenarios.length} saved scenarios.` : ""}
                  </p>
                  <div className="pcmp-scroll" tabIndex={0} aria-label="Scenario comparison table">
                    <table className="table pcmp-table">
                      <thead>
                        <tr>
                          <th scope="col" className="pcmp-sticky">Metric (weekly avg)</th>
                          {scenarioCompare.map((col) => (
                            <th key={col.scenario_id} scope="col">
                              {col.name}
                              {col.overrides && Object.keys(col.overrides).length ? (
                                <div className="scn-dials">
                                  {Object.entries(col.overrides)
                                    .filter(([, v]) => v !== null && v !== "" && v !== 0 && v !== false)
                                    .slice(0, 4)
                                    .map(([k, v]) => (
                                      <span key={k}>{k.replace(/_/g, " ")}: {String(v)}</span>
                                    ))}
                                </div>
                              ) : null}
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {(scenarioCompare[0]?.upper || [])
                          .map((row) => String(row.metric || ""))
                          .filter(Boolean)
                          .map((metric) => {
                            const valOf = (col: ScenarioColumn) => {
                              const match = (col.upper || []).find((r) => String(r.metric || "") === metric);
                              return match ? rowNumericAvg(match) : null;
                            };
                            const base = valOf(scenarioCompare[0]);
                            return (
                              <tr key={metric} className="pcmp-first">
                                <th scope="row" className="pcmp-sticky pcmp-metric">{metric}</th>
                                {scenarioCompare.map((col, idx) => {
                                  const v = valOf(col);
                                  const d = idx > 0 && v !== null && base !== null ? v - base : null;
                                  return (
                                    <td key={col.scenario_id}>
                                      {fmtScenarioNum(v)}
                                      {d !== null ? (
                                        <div className={`scn-delta ${Math.abs(d) < 0.05 ? "" : d > 0 ? "pos" : "neg"}`}>
                                          {d > 0 ? "+" : ""}{fmtScenarioNum(d)}
                                        </div>
                                      ) : null}
                                    </td>
                                  );
                                })}
                              </tr>
                            );
                          })}
                        {scenarioCurrency
                          ? ([["total_cost", "Total cost over the plan"], ["gap_cost", "Cost of the FTE gap"]] as const).map(([key, label]) => {
                              const base = scenarioCompare[0]?.summary?.[key] ?? null;
                              return (
                                <tr key={key} className="pcmp-first">
                                  <th scope="row" className="pcmp-sticky pcmp-metric">{label} ({scenarioCurrency})</th>
                                  {scenarioCompare.map((col, idx) => {
                                    const v = col.summary?.[key] ?? null;
                                    const d = idx > 0 && v !== null && base !== null ? v - base : null;
                                    return (
                                      <td key={col.scenario_id}>
                                        {fmtMoney(v, scenarioCurrency)}
                                        {d !== null ? (
                                          <div className={`scn-delta ${Math.abs(d) < 0.5 ? "" : d > 0 ? "neg" : "pos"}`}>
                                            {d > 0 ? "+" : ""}{fmtMoney(d, scenarioCurrency)}
                                          </div>
                                        ) : null}
                                      </td>
                                    );
                                  })}
                                </tr>
                              );
                            })
                          : null}
                      </tbody>
                    </table>
                  </div>
                </div>
                <div className="ws-modal-footer">
                  <button type="button" className="btn btn-primary" onClick={() => setScenarioCompare(null)}>
                    Close
                  </button>
                </div>
            </Modal>
          ) : null}

          {deleteConfirmOpen ? (
            <Modal className="ws-modal ws-modal-sm" role="alertdialog" labelledBy="del-plan-title" onClose={() => setDeleteConfirmOpen(false)}>
                <div className="ws-modal-header">
                  <h3 id="del-plan-title">Delete this plan?</h3>
                </div>
                <div className="ws-modal-body">
                  <p style={{ margin: 0 }}>
                    <strong>{planMeta?.plan_name || `Plan ${planId}`}</strong> and its roster, new-hire classes, notes and
                    saved scenarios will be removed from the Planning Workspace. This cannot be undone from the app.
                  </p>
                </div>
                <div className="ws-modal-footer">
                  <button type="button" className="btn btn-danger" onClick={handleDeletePlan}>
                    Delete plan
                  </button>
                  <button type="button" className="btn btn-light" autoFocus data-autofocus onClick={() => setDeleteConfirmOpen(false)}>
                    Cancel
                  </button>
                </div>
            </Modal>
          ) : null}

          {saveAsOpen ? (
            <Modal className="ws-modal ws-modal-sm" onClose={() => setSaveAsOpen(false)}>
                <div className="ws-modal-header">
                  <h3>Save Plan As</h3>
                  <button type="button" className="btn btn-light closeOptions" aria-label="Close" onClick={() => setSaveAsOpen(false)}>
                    <svg width="16" height="16" viewBox="0 0 16 16">
                      <line x1="2" y1="2" x2="14" y2="14" stroke="white" strokeWidth="2"/>
                      <line x1="14" y1="2" x2="2" y2="14" stroke="white" strokeWidth="2"/>
                    </svg>
                  </button>
                </div>
                <div className="ws-modal-body">
                  <label>
                    Plan Name
                    <input
                      className="input"
                      value={saveAsName}
                      onChange={(event) => setSaveAsName(event.target.value)}
                    />
                  </label>
                  {saveAsMessage ? <div className="plan-message">{saveAsMessage}</div> : null}
                </div>
                <div className="ws-modal-footer">
                  <button type="button" className="btn btn-primary" onClick={handleSaveAs}>
                    Save
                  </button>
                  <button type="button" className="btn btn-light" onClick={() => setSaveAsOpen(false)}>
                    Cancel
                  </button>
                </div>
            </Modal>
          ) : null}

          {extendOpen ? (
            <Modal className="ws-modal ws-modal-sm" onClose={() => setExtendOpen(false)}>
                <div className="ws-modal-header">
                  <h3>Extend Plan</h3>
                  <button type="button" className="btn btn-light closeOptions" aria-label="Close" onClick={() => setExtendOpen(false)}>
                    <svg width="16" height="16" viewBox="0 0 16 16">
                      <line x1="2" y1="2" x2="14" y2="14" stroke="white" strokeWidth="2"/>
                      <line x1="14" y1="2" x2="2" y2="14" stroke="white" strokeWidth="2"/>
                    </svg>
                  </button>
                </div>
                <div className="ws-modal-body">
                  <label>
                    Add Weeks
                    <input
                      className="input"
                      type="number"
                      min={1}
                      value={extendWeeks}
                      onChange={(event) => setExtendWeeks(Number(event.target.value))}
                    />
                  </label>
                  {extendMessage ? <div className="plan-message">{extendMessage}</div> : null}
                </div>
                <div className="ws-modal-footer">
                  <button type="button" className="btn btn-primary" onClick={handleExtendPlan}>
                    Extend
                  </button>
                  <button type="button" className="btn btn-light" onClick={() => setExtendOpen(false)}>
                    Cancel
                  </button>
                </div>
            </Modal>
          ) : null}


          {switchOpen ? (
            <Modal className="ws-modal ws-modal-sm" onClose={() => setSwitchOpen(false)}>
                <div className="ws-modal-header">
                  <h3>Switch Plan</h3>
                  <button type="button" className="btn btn-light closeOptions" aria-label="Close" onClick={() => setSwitchOpen(false)}>
                    <svg width="16" height="16" viewBox="0 0 16 16">
                      <line x1="2" y1="2" x2="14" y2="14" stroke="white" strokeWidth="2"/>
                      <line x1="14" y1="2" x2="2" y2="14" stroke="white" strokeWidth="2"/>
                    </svg>
                  </button>
                </div>
                <div className="ws-modal-body">
                  <label>
                    Select Plan
                    <select
                      className="select"
                      value={switchPlanId}
                      onChange={(event) => {
                        const value = event.target.value;
                        setSwitchPlanId(value ? Number(value) : "");
                      }}
                      disabled={!scopeOptions.length}
                    >
                      {scopeOptions.map((option) => (
                        <option key={option.id} value={option.id}>
                          {option.label || `${option.plan_name || "Plan"} (id ${option.id})`}
                        </option>
                      ))}
                    </select>
                  </label>
                  {!scopeOptions.length ? <div className="plan-message plan-message--info">No other plans in scope.</div> : null}
                </div>
                <div className="ws-modal-footer">
                  <button type="button" className="btn btn-primary" onClick={handleSwitchPlan} disabled={!switchPlanId}>
                    Switch
                  </button>
                  <button type="button" className="btn btn-light" onClick={() => setSwitchOpen(false)}>
                    Cancel
                  </button>
                </div>
            </Modal>
          ) : null}

          {compareOpen ? (
            <Modal className="ws-modal ws-modal-sm" onClose={() => setCompareOpen(false)}>
                <div className="ws-modal-header">
                  <h3>Compare Plans</h3>
                  <button type="button" className="btn btn-light closeOptions" aria-label="Close" onClick={() => setCompareOpen(false)}>
                    <svg width="16" height="16" viewBox="0 0 16 16">
                      <line x1="2" y1="2" x2="14" y2="14" stroke="white" strokeWidth="2"/>
                      <line x1="14" y1="2" x2="2" y2="14" stroke="white" strokeWidth="2"/>
                    </svg>
                  </button>
                </div>
                <div className="ws-modal-body">
                  <div className="compare-pick">
                    <div className="compare-pick-card compare-pick-card--current">
                      <span className="compare-pick-tag">Current</span>
                      <span className="compare-pick-name">
                        {planMeta?.plan_name || `Plan ${planId}`}
                      </span>
                    </div>
                    <div className="compare-pick-vs">vs</div>
                    <div className="compare-pick-card">
                      <span className="compare-pick-tag">Compare with</span>
                      <select
                        className="select"
                        aria-label="Plan or baseline to compare with"
                        value={compareBaselineId ? `b:${compareBaselineId}` : comparePlanId}
                        onChange={(event) => {
                          const value = event.target.value;
                          if (value.startsWith("b:")) {
                            setCompareBaselineId(Number(value.slice(2)));
                          } else {
                            setCompareBaselineId("");
                            setComparePlanId(value ? Number(value) : "");
                          }
                        }}
                        disabled={!scopeOptions.length && !compareBaselines.length}
                      >
                        {scopeOptions.length ? (
                          <optgroup label="Plans">
                            {scopeOptions.map((option) => (
                              <option key={option.id} value={option.id}>
                                {option.label || `${option.plan_name || "Plan"} (id ${option.id})`}
                              </option>
                            ))}
                          </optgroup>
                        ) : null}
                        {compareBaselines.length ? (
                          <optgroup label="Baselines of this plan">
                            {compareBaselines.map((b) => (
                              <option key={`b:${b.id}`} value={`b:${b.id}`}>
                                {b.name} ({b.kind === "approval" ? "approval" : "manual"} baseline, {String(b.created_at).slice(0, 10)})
                              </option>
                            ))}
                          </optgroup>
                        ) : null}
                      </select>
                    </div>
                  </div>
                  {!scopeOptions.length && !compareBaselines.length ? <div className="plan-message plan-message--info">No other plans or baselines to compare with.</div> : null}
                  {compareWarning ? <div className="plan-message plan-message--error">{compareWarning}</div> : null}
                </div>
                <div className="ws-modal-footer">
                  <button type="button" className="btn btn-primary" onClick={handleCompare} disabled={!comparePlanId && !compareBaselineId}>
                    Compare
                  </button>
                  <button type="button" className="btn btn-light" onClick={() => setCompareOpen(false)}>
                    Cancel
                  </button>
                </div>
            </Modal>
          ) : null}

          {compareResultOpen && compareResult ? (
            <Modal className="ws-modal ws-modal-xl" label="Comparison result" onClose={() => setCompareResultOpen(false)}>
                <div className="ws-modal-header">
                  <h3>Comparison Result</h3>
                  <button type="button" className="btn btn-light closeOptions" aria-label="Close" onClick={() => setCompareResultOpen(false)}>
                    <svg width="16" height="16" viewBox="0 0 16 16">
                      <line x1="2" y1="2" x2="14" y2="14" stroke="white" strokeWidth="2"/>
                      <line x1="14" y1="2" x2="2" y2="14" stroke="white" strokeWidth="2"/>
                    </svg>
                  </button>
                </div>
                <div className="ws-modal-body plan-compare">
                  <PlanCompareView
                    current={compareResult.current ?? []}
                    compare={compareResult.compare ?? []}
                    currentName={planMeta?.plan_name || `Plan ${planId}`}
                    compareName={compareName || "Selected plan"}
                    grain={compareGrain}
                    onGrainChange={(g) => void changeCompareGrain(g)}
                    intervalDate={compareIntervalDate}
                    intervalOptions={intervalOptions}
                    onIntervalDateChange={(d) => void changeCompareGrain("interval", d)}
                    busy={compareBusy}
                    cost={compareResult.cost ?? null}
                    grains={compareBaselineId ? ["week", "month"] : undefined}
                  />
                </div>
                <div className="ws-modal-footer">
                  <button type="button" className="btn btn-primary" onClick={() => setCompareResultOpen(false)}>
                    Close
                  </button>
                </div>
            </Modal>
          ) : null}

          {nhModalOpen ? (
            <Modal className="ws-modal" onClose={() => setNhModalOpen(false)}>
                <div className="ws-modal-header">
                  <h3>Add New Hire Class</h3>
                  <button type="button" className="btn btn-light closeOptions" aria-label="Close" onClick={() => setNhModalOpen(false)}>
                    <svg width="16" height="16" viewBox="0 0 16 16">
                      <line x1="2" y1="2" x2="14" y2="14" stroke="white" strokeWidth="2"/>
                      <line x1="14" y1="2" x2="2" y2="14" stroke="white" strokeWidth="2"/>
                    </svg>
                  </button>
                </div>
                <div className="ws-modal-body plan-modal-form">
                  <div className="plan-modal-grid">
                    <label>
                      Emp Type
                      <select
                        className="select"
                        value={nhForm.emp_type}
                        onChange={(event) => setNhForm((prev) => ({ ...prev, emp_type: event.target.value }))}
                      >
                        <option value="full-time">Full-time</option>
                        <option value="part-time">Part-time</option>
                      </select>
                    </label>
                    <label>
                      Status
                      <select
                        className="select"
                        value={nhForm.status}
                        onChange={(event) => setNhForm((prev) => ({ ...prev, status: event.target.value }))}
                      >
                        <option value="tentative">Tentative</option>
                        <option value="confirmed">Confirmed</option>
                      </select>
                    </label>
                    <label>
                      Class Type
                      <select
                        className="select"
                        value={nhForm.class_type}
                        onChange={(event) => setNhForm((prev) => ({ ...prev, class_type: event.target.value }))}
                      >
                        {(nhClassOptions.class_types?.length
                          ? nhClassOptions.class_types
                          : [
                              { label: "Ramp-Up", value: "ramp-up" },
                              { label: "Backfill", value: "backfill" }
                            ]
                        ).map((opt) => (
                          <option key={opt.value} value={opt.value}>
                            {opt.label}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Class Level
                      <select
                        className="select"
                        value={nhForm.class_level}
                        onChange={(event) => setNhForm((prev) => ({ ...prev, class_level: event.target.value }))}
                      >
                        {(nhClassOptions.class_levels?.length
                          ? nhClassOptions.class_levels
                          : [
                              { label: "Trainee", value: "trainee" },
                              { label: "New Agent", value: "new-agent" },
                              { label: "Tenured Agent", value: "tenured" },
                              { label: "Senior Agent", value: "senior-agent" },
                              { label: "SME", value: "sme" },
                              { label: "Cross-Skill", value: "cross-skill" }
                            ]
                        ).map((opt) => (
                          <option key={opt.value} value={opt.value}>
                            {opt.label}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Grads Needed
                      <input
                        className="input"
                        type="number"
                        value={nhForm.grads_needed}
                        onChange={(event) => setNhForm((prev) => ({ ...prev, grads_needed: Number(event.target.value) }))}
                      />
                    </label>
                    <label>
                      Billable HC
                      <input
                        className="input"
                        type="number"
                        value={nhForm.billable_hc}
                        onChange={(event) => setNhForm((prev) => ({ ...prev, billable_hc: Number(event.target.value) }))}
                      />
                    </label>
                    <label>
                      Training Weeks
                      <input
                        className="input"
                        type="number"
                        value={nhForm.training_weeks}
                        onChange={(event) => setNhForm((prev) => ({ ...prev, training_weeks: Number(event.target.value) }))}
                      />
                    </label>
                    <label>
                      Nesting Weeks
                      <input
                        className="input"
                        type="number"
                        value={nhForm.nesting_weeks}
                        onChange={(event) => setNhForm((prev) => ({ ...prev, nesting_weeks: Number(event.target.value) }))}
                      />
                    </label>
                    <label>
                      Induction Start
                      <input
                        className="input"
                        type="date"
                        value={nhForm.induction_start}
                        onChange={(event) => setNhForm((prev) => ({ ...prev, induction_start: event.target.value }))}
                      />
                    </label>
                    <label>
                      Training Start <span aria-hidden="true" className="req">*</span>
                      <input
                        className="input"
                        type="date"
                        value={nhForm.training_start}
                        onChange={(event) => setNhForm((prev) => ({ ...prev, training_start: event.target.value }))}
                      />
                    </label>
                    <label>
                      Training End
                      <input
                        className="input"
                        type="date"
                        value={nhForm.training_end}
                        onChange={(event) => setNhForm((prev) => ({ ...prev, training_end: event.target.value }))}
                      />
                    </label>
                    <label>
                      Nesting Start
                      <input
                        className="input"
                        type="date"
                        value={nhForm.nesting_start}
                        onChange={(event) => setNhForm((prev) => ({ ...prev, nesting_start: event.target.value }))}
                      />
                    </label>
                    <label>
                      Nesting End
                      <input
                        className="input"
                        type="date"
                        value={nhForm.nesting_end}
                        onChange={(event) => setNhForm((prev) => ({ ...prev, nesting_end: event.target.value }))}
                      />
                    </label>
                    <label>
                      Production Start
                      <input
                        className="input"
                        type="date"
                        value={nhForm.production_start}
                        onChange={(event) => setNhForm((prev) => ({ ...prev, production_start: event.target.value }))}
                      />
                    </label>
                  </div>
                </div>
                <div className="ws-modal-footer">
                  {nhMessage ? <span className="plan-message" role="alert">{nhMessage}</span> : null}
                  <button type="button" className="btn btn-primary" onClick={handleNewHireSave}>
                    Save
                  </button>
                  <button type="button" className="btn btn-light" onClick={() => setNhModalOpen(false)}>
                    Cancel
                  </button>
                </div>
            </Modal>
          ) : null}

          {nhDetailsOpen ? (
            <Modal className="ws-modal" onClose={() => setNhDetailsOpen(false)}>
                <div className="ws-modal-header">
                  <h3>Training Details</h3>
                  <button type="button" className="btn btn-light closeOptions" aria-label="Close" onClick={() => setNhDetailsOpen(false)}>
                    <svg width="16" height="16" viewBox="0 0 16 16">
                      <line x1="2" y1="2" x2="14" y2="14" stroke="white" strokeWidth="2"/>
                      <line x1="14" y1="2" x2="2" y2="14" stroke="white" strokeWidth="2"/>
                    </svg>
                  </button>
                </div>
                <div className="ws-modal-body">
                  {!nhClasses.length ? (
                    <div className="forecast-muted">No classes yet.</div>
                  ) : (
                    <div className="table-wrap">
                      <table className="table">
                        <thead>
                          <tr>
                            <th><span className="visually-hidden">Select</span></th>
                            {Object.keys(nhClasses[0] || {}).map((col) => (
                              <th key={col}>{col.replace(/_/g, " ")}</th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {nhClasses.map((row, idx) => {
                            const cref = String(row?.class_reference ?? idx);
                            const selected = nhDetailsSelection.has(cref);
                            return (
                              <tr key={cref}>
                                <td>
                                  <input
                                    type="checkbox"
                                    aria-label={`Select class ${cref}`}
                                    checked={selected}
                                    onChange={(event) => {
                                      setNhDetailsSelection((prev) => {
                                        const next = new Set(prev);
                                        if (event.target.checked) next.add(cref);
                                        else next.delete(cref);
                                        return next;
                                      });
                                    }}
                                  />
                                </td>
                                {Object.keys(nhClasses[0] || {}).map((col) => (
                                  <td key={col}>{String(row?.[col] ?? "")}</td>
                                ))}
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
                <div className="ws-modal-footer">
                  <button type="button" className="btn btn-primary" onClick={handleConfirmNhClasses} disabled={editLocked || !nhDetailsSelection.size}
                    title={editLocked ? lockedReason : undefined}>
                    Confirm Selected
                  </button>
                  <button type="button" className="btn btn-light" onClick={() => setNhDetailsOpen(false)}>
                    Close
                  </button>
                </div>
            </Modal>
          ) : null}

          {rosterAction === "tp" ? (
            <Modal className="ws-modal" onClose={() => setRosterAction("")}>
                <div className="ws-modal-header">
                  <h3>Transfer & Promotion</h3>
                  <button type="button" className="btn btn-light closeOptions" aria-label="Close" onClick={() => setRosterAction("")}>
                    <svg width="16" height="16" viewBox="0 0 16 16">
                      <line x1="2" y1="2" x2="14" y2="14" stroke="white" strokeWidth="2"/>
                      <line x1="14" y1="2" x2="2" y2="14" stroke="white" strokeWidth="2"/>
                    </svg>
                  </button>
                </div>
                <div className="ws-modal-body">
                  <div className="plan-subtabs">
                    <button
                      type="button"
                      className={`plan-subtab ${tpTab === "tp-transfer" ? "active" : ""}`}
                      onClick={() => setTpTab("tp-transfer")}
                    >
                      Transfer
                    </button>
                    <button
                      type="button"
                      className={`plan-subtab ${tpTab === "tp-promo" ? "active" : ""}`}
                      onClick={() => setTpTab("tp-promo")}
                    >
                      Promotion
                    </button>
                    <button
                      type="button"
                      className={`plan-subtab ${tpTab === "tp-both" ? "active" : ""}`}
                      onClick={() => setTpTab("tp-both")}
                    >
                      Transfer with Promotion
                    </button>
                  </div>

                  {tpTab === "tp-transfer" ? (
                    <div className="plan-modal-grid">
                      <label>
                        Business Area
                        <select
                          className="select"
                          value={tpForm.biz_area ?? ""}
                          onChange={(event) => {
                            const val = event.target.value;
                            setTpForm((prev) => ({ ...prev, biz_area: val, sub_biz_area: "", lob: "", site: "" }));
                            void loadTpOptions(val);
                          }}
                        >
                          <option value="">Select</option>
                          {tpOptions.business_areas.map((ba) => (
                            <option key={ba} value={ba}>{ba}</option>
                          ))}
                        </select>
                      </label>
                      <label>
                        Sub Business Area
                        <select
                          className="select"
                          value={tpForm.sub_biz_area ?? ""}
                          onChange={(event) => {
                            const val = event.target.value;
                            setTpForm((prev) => ({ ...prev, sub_biz_area: val, lob: "", site: "" }));
                            void loadTpOptions(tpForm.biz_area, val);
                          }}
                        >
                          <option value="">Select</option>
                          {tpOptions.sub_business_areas.map((sba) => (
                            <option key={sba} value={sba}>{sba}</option>
                          ))}
                        </select>
                      </label>
                      <label>
                        Channel
                        <select
                          className="select"
                          value={tpForm.lob ?? ""}
                          onChange={(event) => setTpForm((prev) => ({ ...prev, lob: event.target.value }))}
                        >
                          <option value="">Select</option>
                          {tpOptions.channels.map((ch) => (
                            <option key={ch} value={ch}>{ch}</option>
                          ))}
                        </select>
                      </label>
                      <label>
                        Site
                        <select
                          className="select"
                          value={tpForm.site ?? ""}
                          onChange={(event) => setTpForm((prev) => ({ ...prev, site: event.target.value }))}
                        >
                          <option value="">Select</option>
                          {tpOptions.sites.map((site) => (
                            <option key={site} value={site}>{site}</option>
                          ))}
                        </select>
                      </label>
                      <label>
                        Transfer Type
                        <select
                          className="select"
                          value={tpForm.transfer_type ?? "perm"}
                          onChange={(event) => setTpForm((prev) => ({ ...prev, transfer_type: event.target.value }))}
                        >
                          <option value="perm">Permanent</option>
                          <option value="interim">Interim</option>
                        </select>
                      </label>
                      <label>
                        Effective Date
                        <input
                          className="input"
                          type="date"
                          value={tpForm.date_from ?? ""}
                          onChange={(event) => setTpForm((prev) => ({ ...prev, date_from: event.target.value }))}
                        />
                      </label>
                      <label>
                        Return Date (Interim only)
                        <input
                          className="input"
                          type="date"
                          value={tpForm.date_to ?? ""}
                          onChange={(event) => setTpForm((prev) => ({ ...prev, date_to: event.target.value }))}
                        />
                      </label>
                      <label>
                        Transfer with new class
                        <select
                          className="select"
                          value={tpForm.new_class ? "yes" : "no"}
                          onChange={(event) => setTpForm((prev) => ({ ...prev, new_class: event.target.value === "yes" }))}
                        >
                          <option value="no">No</option>
                          <option value="yes">Yes</option>
                        </select>
                      </label>
                      <label>
                        Class Reference (if new class)
                        <select
                          className="select"
                          value={tpForm.class_ref ?? ""}
                          onChange={(event) => setTpForm((prev) => ({ ...prev, class_ref: event.target.value }))}
                        >
                          <option value="">Select</option>
                          {classRefOptions.map((opt) => (
                            <option key={opt.value} value={opt.value}>{opt.label}</option>
                          ))}
                        </select>
                      </label>
                    </div>
                  ) : null}

                  {tpTab === "tp-promo" ? (
                    <div className="plan-modal-grid">
                      <label>
                        Promotion Type
                        <select
                          className="select"
                          value={promoForm.promo_type ?? "perm"}
                          onChange={(event) => setPromoForm((prev) => ({ ...prev, promo_type: event.target.value }))}
                        >
                          <option value="perm">Permanent</option>
                          <option value="interim">Temporary</option>
                        </select>
                      </label>
                      <label>
                        Effective Date
                        <input
                          className="input"
                          type="date"
                          value={promoForm.date_from ?? ""}
                          onChange={(event) => setPromoForm((prev) => ({ ...prev, date_from: event.target.value }))}
                        />
                      </label>
                      <label>
                        Stop Date (Temporary only)
                        <input
                          className="input"
                          type="date"
                          value={promoForm.date_to ?? ""}
                          onChange={(event) => setPromoForm((prev) => ({ ...prev, date_to: event.target.value }))}
                        />
                      </label>
                      <label>
                        Role
                        <select
                          className="select"
                          value={promoForm.role ?? ""}
                          onChange={(event) => setPromoForm((prev) => ({ ...prev, role: event.target.value }))}
                        >
                          <option value="">Select</option>
                          {["Agent", "SME", "Trainer", "Team Leader", "QA", "HR", "WFM", "AVP", "VP"].map((role) => (
                            <option key={role} value={role}>{role}</option>
                          ))}
                        </select>
                      </label>
                    </div>
                  ) : null}

                  {tpTab === "tp-both" ? (
                    <div className="plan-modal-grid">
                      <label>
                        Business Area
                        <select
                          className="select"
                          value={twpForm.biz_area ?? ""}
                          onChange={(event) => {
                            const val = event.target.value;
                            setTwpForm((prev) => ({ ...prev, biz_area: val, sub_biz_area: "", lob: "", site: "" }));
                            void loadTpOptions(val);
                          }}
                        >
                          <option value="">Select</option>
                          {tpOptions.business_areas.map((ba) => (
                            <option key={ba} value={ba}>{ba}</option>
                          ))}
                        </select>
                      </label>
                      <label>
                        Sub Business Area
                        <select
                          className="select"
                          value={twpForm.sub_biz_area ?? ""}
                          onChange={(event) => {
                            const val = event.target.value;
                            setTwpForm((prev) => ({ ...prev, sub_biz_area: val, lob: "", site: "" }));
                            void loadTpOptions(twpForm.biz_area, val);
                          }}
                        >
                          <option value="">Select</option>
                          {tpOptions.sub_business_areas.map((sba) => (
                            <option key={sba} value={sba}>{sba}</option>
                          ))}
                        </select>
                      </label>
                      <label>
                        Channel
                        <select
                          className="select"
                          value={twpForm.lob ?? ""}
                          onChange={(event) => setTwpForm((prev) => ({ ...prev, lob: event.target.value }))}
                        >
                          <option value="">Select</option>
                          {tpOptions.channels.map((ch) => (
                            <option key={ch} value={ch}>{ch}</option>
                          ))}
                        </select>
                      </label>
                      <label>
                        Site
                        <select
                          className="select"
                          value={twpForm.site ?? ""}
                          onChange={(event) => setTwpForm((prev) => ({ ...prev, site: event.target.value }))}
                        >
                          <option value="">Select</option>
                          {tpOptions.sites.map((site) => (
                            <option key={site} value={site}>{site}</option>
                          ))}
                        </select>
                      </label>
                      <label>
                        Transfer Type
                        <select
                          className="select"
                          value={twpForm.transfer_type ?? "perm"}
                          onChange={(event) => setTwpForm((prev) => ({ ...prev, transfer_type: event.target.value }))}
                        >
                          <option value="perm">Permanent</option>
                          <option value="interim">Temporary</option>
                        </select>
                      </label>
                      <label>
                        Transfer with new class
                        <select
                          className="select"
                          value={twpForm.new_class ? "yes" : "no"}
                          onChange={(event) => setTwpForm((prev) => ({ ...prev, new_class: event.target.value === "yes" }))}
                        >
                          <option value="no">No</option>
                          <option value="yes">Yes</option>
                        </select>
                      </label>
                      <label>
                        Effective Date
                        <input
                          className="input"
                          type="date"
                          value={twpForm.date_from ?? ""}
                          onChange={(event) => setTwpForm((prev) => ({ ...prev, date_from: event.target.value }))}
                        />
                      </label>
                      <label>
                        Stop Date (Temporary only)
                        <input
                          className="input"
                          type="date"
                          value={twpForm.date_to ?? ""}
                          onChange={(event) => setTwpForm((prev) => ({ ...prev, date_to: event.target.value }))}
                        />
                      </label>
                      <label>
                        Class Reference (if new class)
                        <select
                          className="select"
                          value={twpForm.class_ref ?? ""}
                          onChange={(event) => setTwpForm((prev) => ({ ...prev, class_ref: event.target.value }))}
                        >
                          <option value="">Select</option>
                          {classRefOptions.map((opt) => (
                            <option key={opt.value} value={opt.value}>{opt.label}</option>
                          ))}
                        </select>
                      </label>
                      <label>
                        Role
                        <select
                          className="select"
                          value={twpForm.role ?? ""}
                          onChange={(event) => setTwpForm((prev) => ({ ...prev, role: event.target.value }))}
                        >
                          <option value="">Select</option>
                          {["Agent", "SME", "Trainer", "Team Leader", "QA", "HR", "WFM", "AVP", "VP"].map((role) => (
                            <option key={role} value={role}>{role}</option>
                          ))}
                        </select>
                      </label>
                    </div>
                  ) : null}
                  <div className="plan-toolbar-meta">Selected: {rosterSelected.size} employee(s)</div>
                </div>
                <div className="ws-modal-footer">
                  <button type="button" className="btn btn-primary" onClick={applyRosterAction}>
                    Save
                  </button>
                  <button type="button" className="btn btn-light" onClick={() => setRosterAction("")}>
                    Cancel
                  </button>
                </div>
            </Modal>
          ) : null}

          {rosterAction && rosterAction !== "tp" ? (
            <Modal className="ws-modal ws-modal-sm" onClose={() => setRosterAction("")}>
                <div className="ws-modal-header">
                  <h3>
                    {rosterAction === "class" && "Change Class"}
                    {rosterAction === "ftpt" && "Change FT/PT"}
                    {rosterAction === "loa" && "Set LOA"}
                    {rosterAction === "back" && "Back from LOA"}
                    {rosterAction === "term" && "Terminate"}
                    {rosterAction === "remove" && "Remove Employees"}
                  </h3>
                  <button type="button" className="btn btn-light closeOptions" aria-label="Close" onClick={() => setRosterAction("")}>
                    <svg width="16" height="16" viewBox="0 0 16 16">
                      <line x1="2" y1="2" x2="14" y2="14" stroke="white" strokeWidth="2"/>
                      <line x1="14" y1="2" x2="2" y2="14" stroke="white" strokeWidth="2"/>
                    </svg>
                  </button>
                </div>
                <div className="ws-modal-body">
                  {rosterAction === "class" ? (
                    <label>
                      Class Reference
                      <select
                        className="select"
                        value={rosterActionValue.class_ref ?? ""}
                        onChange={(event) => setRosterActionValue({ class_ref: event.target.value })}
                      >
                        <option value="">Select</option>
                        {classRefOptions.map((opt) => (
                          <option key={opt.value} value={opt.value}>{opt.label}</option>
                        ))}
                      </select>
                      <div className="plan-modal-hint">
                        {rosterActionValue.class_ref
                          ? classRefScopeMap.get(rosterActionValue.class_ref) ||
                            [planMeta?.business_area, planMeta?.sub_business_area, planMeta?.channel, planMeta?.site]
                              .filter(Boolean)
                              .join(" > ")
                          : ""}
                      </div>
                    </label>
                  ) : null}
                  {rosterAction === "ftpt" ? (
                    <label>
                      FT/PT Status
                      <select
                        className="select"
                        value={rosterActionValue.ftpt_status ?? "Full-time"}
                        onChange={(event) => setRosterActionValue({ ftpt_status: event.target.value })}
                      >
                        <option value="Full-time">Full-time</option>
                        <option value="Part-time">Part-time</option>
                      </select>
                    </label>
                  ) : null}
                  {rosterAction === "loa" ? (
                    <label>
                      LOA Date
                      <input
                        className="input"
                        type="date"
                        value={rosterActionValue.loa_date ?? ""}
                        onChange={(event) => setRosterActionValue({ loa_date: event.target.value })}
                      />
                    </label>
                  ) : null}
                  {rosterAction === "back" ? (
                    <label>
                      Back From LOA Date
                      <input
                        className="input"
                        type="date"
                        value={rosterActionValue.back_from_loa_date ?? ""}
                        onChange={(event) => setRosterActionValue({ back_from_loa_date: event.target.value })}
                      />
                    </label>
                  ) : null}
                  {rosterAction === "term" ? (
                    <label>
                      Terminate Date
                      <input
                        className="input"
                        type="date"
                        value={rosterActionValue.terminate_date ?? ""}
                        onChange={(event) => setRosterActionValue({ terminate_date: event.target.value })}
                      />
                    </label>
                  ) : null}
                  {rosterAction === "remove" ? (
                    <div>Remove the selected employees from the roster?</div>
                  ) : null}
                </div>
                <div className="ws-modal-footer">
                  {rosterAction === "remove" ? (
                    <button type="button" className="btn btn-primary" onClick={removeSelectedRoster}>
                      Remove
                    </button>
                  ) : (
                    <button type="button" className="btn btn-primary" onClick={applyRosterAction}>
                      Save
                    </button>
                  )}
                  <button type="button" className="btn btn-light" onClick={() => setRosterAction("")}
                    data-autofocus={rosterAction === "remove" ? true : undefined}>
                    Cancel
                  </button>
                </div>
            </Modal>
          ) : null}

          {rosterModalOpen ? (
            <Modal className="ws-modal" onClose={() => setRosterModalOpen(false)}>
                <div className="ws-modal-header">
                  <h3>Add Employee</h3>
                  <button type="button" className="btn btn-light closeOptions" aria-label="Close" onClick={() => setRosterModalOpen(false)}>
                    <svg width="16" height="16" viewBox="0 0 16 16">
                      <line x1="2" y1="2" x2="14" y2="14" stroke="white" strokeWidth="2"/>
                      <line x1="14" y1="2" x2="2" y2="14" stroke="white" strokeWidth="2"/>
                    </svg>
                  </button>
                </div>
                <div className="ws-modal-body plan-modal-form">
                  <div className="plan-modal-grid">
                    <label>
                      BRID
                      <input
                        className="input"
                        value={rosterForm.brid ?? ""}
                        onChange={(event) => setRosterForm((prev) => ({ ...prev, brid: event.target.value }))}
                      />
                    </label>
                    <label>
                      Employee Name
                      <input
                        className="input"
                        value={rosterForm.name ?? ""}
                        onChange={(event) => setRosterForm((prev) => ({ ...prev, name: event.target.value }))}
                      />
                    </label>
                    <label>
                      FT/PT Status
                      <select
                        className="select"
                        value={rosterForm.ftpt_status ?? "Full-time"}
                        onChange={(event) => setRosterForm((prev) => ({ ...prev, ftpt_status: event.target.value }))}
                      >
                        <option value="Full-time">Full-time</option>
                        <option value="Part-time">Part-time</option>
                      </select>
                    </label>
                    <label>
                      Role
                      <select
                        className="select"
                        value={rosterForm.role ?? "Agent"}
                        onChange={(event) => setRosterForm((prev) => ({ ...prev, role: event.target.value }))}
                      >
                        {["Agent", "SME", "Trainer", "Team Leader", "QA", "HR", "WFM", "AVP", "VP"].map((role) => (
                          <option key={role} value={role}>
                            {role}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Production Date
                      <input
                        className="input"
                        type="date"
                        value={rosterForm.production_start ?? ""}
                        onChange={(event) =>
                          setRosterForm((prev) => ({ ...prev, production_start: event.target.value }))
                        }
                      />
                    </label>
                    <label>
                      Hire Date
                      <input
                        className="input"
                        type="date"
                        value={rosterForm.hire_date ?? ""}
                        onChange={(event) =>
                          setRosterForm((prev) => ({ ...prev, hire_date: event.target.value }))
                        }
                      />
                    </label>
                    <label>
                      Team Leader
                      <input
                        className="input"
                        value={rosterForm.team_leader ?? ""}
                        onChange={(event) => setRosterForm((prev) => ({ ...prev, team_leader: event.target.value }))}
                      />
                    </label>
                    <label>
                      AVP
                      <input
                        className="input"
                        value={rosterForm.avp ?? ""}
                        onChange={(event) => setRosterForm((prev) => ({ ...prev, avp: event.target.value }))}
                      />
                    </label>
                    <label>
                      FT/PT Hours
                      <input
                        className="input"
                        type="number"
                        value={rosterForm.ftpt_hours ?? ""}
                        onChange={(event) => setRosterForm((prev) => ({ ...prev, ftpt_hours: event.target.value }))}
                      />
                    </label>
                    <label>
                      Work Status
                      <select
                        className="select"
                        value={rosterForm.work_status ?? "Production"}
                        onChange={(event) => setRosterForm((prev) => ({ ...prev, work_status: event.target.value }))}
                      >
                        {["Production", "Training", "Nesting", "LOA"].map((status) => (
                          <option key={status} value={status}>
                            {status}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Current Status
                      <select
                        className="select"
                        value={rosterForm.current_status ?? "Production"}
                        onChange={(event) => setRosterForm((prev) => ({ ...prev, current_status: event.target.value }))}
                      >
                        {["Production", "LOA", "Terminated"].map((status) => (
                          <option key={status} value={status}>
                            {status}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Terminate Date
                      <input
                        className="input"
                        type="date"
                        value={rosterForm.terminate_date ?? ""}
                        onChange={(event) =>
                          setRosterForm((prev) => ({ ...prev, terminate_date: event.target.value }))
                        }
                      />
                    </label>
                  </div>
                </div>
                <div className="ws-modal-footer">
                  <button type="button" className="btn btn-primary" onClick={handleRosterAdd}>
                    Save
                  </button>
                  <button type="button" className="btn btn-light" onClick={() => setRosterModalOpen(false)}>
                    Cancel
                  </button>
                </div>
            </Modal>
          ) : null}
        </>
      ) : null}
    </AppShell>
  );
}
