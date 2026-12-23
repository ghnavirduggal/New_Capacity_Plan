"use client";

import DataUploads from "./DataUploads";
import CostSettings from "./CostSettings";
import DeflectionSettings from "./DeflectionSettings";
import DimensionSettings from "./DimensionSettings";
import SupplyModelSettings, { pickSupply, supplyPayload, type SupplyValues } from "./SupplyModelSettings";
import NotificationPrefs from "./NotificationPrefs";

import { neutralizeCsv, toCsv as sharedToCsv } from "../../lib/csv";
import { useEffect, useMemo, useState, useRef } from "react";
import { boundsFor, rangeProblem, type Bounds, type SettingRule } from "../../lib/settings-range";
import { settingsSaveBody } from "../../lib/settings-payload";
import Modal from "../_components/Modal";
import DataTable from "../_components/DataTable";
import { useGlobalLoader } from "../_components/GlobalLoader";
import MultiSelect from "../_components/MultiSelect";
import { useToast } from "../_components/ToastProvider";
import { apiGet, apiPost } from "../../lib/api";
import { localMondayIso } from "../../lib/dates";
import { TENANT_ADMIN_NOTE, useMe } from "../../lib/me";
import { parseExcelFile } from "../../lib/excel";
import { formatRoleMapping, parseRoleMapping } from "../../lib/roster-rules";

type UploadState = {
  rows: Record<string, any>[];
  message: string;
};

type UploadKey =
  | "voiceForecast"
  | "voiceActual"
  | "voiceTactical"
  | "boForecast"
  | "boActual"
  | "boTactical"
  | "chatForecast"
  | "chatActual"
  | "chatTactical"
  | "obForecast"
  | "obActual"
  | "obTactical";

type PendingUpload = {
  key: UploadKey;
  kind: string;
  rows: Record<string, any>[];
  scopeKey: string;
};

type ScopeMode = "global" | "location" | "hier";

type ScopeState = {
  location: string;
  businessArea: string;
  subBusinessArea: string;
  channel: string;
  site: string;
};

type HeadcountOptions = {
  businessAreas: string[];
  subBusinessAreas: string[];
  locations: string[];
  sites: string[];
  channels: string[];
};

type SelectOption = {
  label: string;
  value: string;
};

type QueueModel = "erlang_c" | "erlang_a";

type SettingsState = {
  intervalMinutes: number;
  hoursPerFte: number;
  shrinkagePct: number;
  targetSlPct: number;
  slSeconds: number;
  occupancyCapVoicePct: number;
  utilBoPct: number;
  utilObPct: number;
  chatShrinkPct: number;
  obShrinkPct: number;
  utilChatPct: number;
  chatConcurrency: number;
  boCapacityModel: "linear" | "tat" | "erlang";
  boTatDays: number;
  boWorkdaysPerWeek: number;
  boHoursPerDay: number;
  boOpeningBacklog: number;
  obCapacityModel: "linear" | "erlang";
  // Voice / Chat queue model: Erlang C (default) or Erlang A (callers hang up after a mean patience).
  voiceQueueModel: QueueModel;
  // Voice/Chat volume given per day, week or month: Erlang per day (default) or workload ÷ occupancy (RB5-7).
  dailySizing: "erlang" | "linear";
  voicePatienceSec: number;
  voiceMaxAbandonPct: number; // 0 = no abandon target
  chatQueueModel: QueueModel;
  chatPatienceSec: number;
  chatMaxAbandonPct: number;
  obConnectRatePct: number;
  obAttemptSec: number;
  obAbandonRatePct: number;
  obHoursPerDay: number;
  boDefaultSutSec: number;
  boShrinkPct: number;
  nestingWeeks: number;
  sdaWeeks: number;
  nestingLoginPct: number[];
  nestingAhtPct: number[];
  sdaLoginPct: number[];
  sdaAhtPct: number[];
  throughputTrainPct: number;
  plannedAttritionAnnualPct: number;
  alertAchievementPct: number;
  alertShortfallFte: number;
  alertStaleDays: number;
  dqOutlierZ: number;
  dqOutlierPct: number;
  dqStaleDaysActual: number;
  dqStaleDaysForecast: number;
  dqReconcileTolerancePct: number;
  dqMaxYearsAhead: number;
  uploadDateOrder: "dmy" | "mdy";
  alertBudgetVariancePct: number;
  tlAgentRatio: number;
  workdaysPerWeek: number;
  openHoursPerDay: number;
  defaultAhtSec: number;
  throughputNestPct: number;
  crossSkillEfficiencyPct: number;
  maxLendPct: number;
  lockCriticalTeams: string[];
  crossSkillGroup: string;
  roleMapping: string;
};

const EMPTY_UPLOADS: Record<UploadKey, UploadState> = {
  voiceForecast: { rows: [], message: "" },
  voiceActual: { rows: [], message: "" },
  voiceTactical: { rows: [], message: "" },
  boForecast: { rows: [], message: "" },
  boActual: { rows: [], message: "" },
  boTactical: { rows: [], message: "" },
  chatForecast: { rows: [], message: "" },
  chatActual: { rows: [], message: "" },
  chatTactical: { rows: [], message: "" },
  obForecast: { rows: [], message: "" },
  obActual: { rows: [], message: "" },
  obTactical: { rows: [], message: "" }
};

const DEFAULT_SCOPE: ScopeState = {
  location: "",
  businessArea: "",
  subBusinessArea: "",
  channel: "Voice",
  site: ""
};

// Fractions from the API (e.g. 0.28) shown as percentages without
// floating-point noise such as 28.000000000000004.
const pct2 = (v: number) => Math.round(Number(v) * 100) / 100;

const DEFAULT_SETTINGS: SettingsState = {
  intervalMinutes: 30,
  hoursPerFte: 8,
  shrinkagePct: 30,
  targetSlPct: 80,
  slSeconds: 20,
  occupancyCapVoicePct: 85,
  utilBoPct: 85,
  utilObPct: 85,
  chatShrinkPct: 30,
  obShrinkPct: 30,
  utilChatPct: 85,
  chatConcurrency: 1.5,
  boCapacityModel: "linear",
  boTatDays: 5,
  boWorkdaysPerWeek: 5,
  boHoursPerDay: 8,
  boOpeningBacklog: 0,
  obCapacityModel: "linear",
  voiceQueueModel: "erlang_c",
  dailySizing: "erlang",
  voicePatienceSec: 120,
  voiceMaxAbandonPct: 0,
  chatQueueModel: "erlang_c",
  chatPatienceSec: 180,
  chatMaxAbandonPct: 0,
  obConnectRatePct: 100,
  obAttemptSec: 0,
  obAbandonRatePct: 3,
  obHoursPerDay: 8,
  boDefaultSutSec: 600,
  boShrinkPct: 30,
  nestingWeeks: 0,
  sdaWeeks: 0,
  nestingLoginPct: [],
  nestingAhtPct: [],
  sdaLoginPct: [],
  sdaAhtPct: [],
  throughputTrainPct: 100,
  plannedAttritionAnnualPct: 0,
  alertAchievementPct: 80,
  alertShortfallFte: 5,
  alertStaleDays: 14,
  dqOutlierZ: 3.5,
  dqOutlierPct: 50,
  dqStaleDaysActual: 14,
  dqStaleDaysForecast: 0,
  dqReconcileTolerancePct: 1,
  dqMaxYearsAhead: 3,
  uploadDateOrder: "dmy",
  alertBudgetVariancePct: 10,
  tlAgentRatio: 15,
  workdaysPerWeek: 5,
  openHoursPerDay: 10,
  defaultAhtSec: 300,
  throughputNestPct: 100,
  crossSkillEfficiencyPct: 85,
  maxLendPct: 60,
  lockCriticalTeams: [],
  crossSkillGroup: "",
  roleMapping: ""
};

const FORECAST_TABS = [
  { key: "voice", label: "Voice" },
  { key: "bo", label: "Back Office" },
  { key: "chat", label: "Chat" },
  { key: "ob", label: "Outbound" }
] as const;

const TACTICAL_TABS = [
  { key: "voice", label: "Voice" },
  { key: "bo", label: "Back Office" },
  { key: "chat", label: "Chat" },
  { key: "ob", label: "Outbound" }
] as const;

function toNumberList(value: any): number[] {
  if (value === null || value === undefined) return [];
  if (Array.isArray(value)) {
    return value
      .map((entry) => Number(String(entry).replace("%", "").trim()))
      .filter((entry) => Number.isFinite(entry));
  }
  if (typeof value === "string") {
    return value
      .split(",")
      .map((entry) => Number(entry.replace("%", "").trim()))
      .filter((entry) => Number.isFinite(entry));
  }
  const num = Number(value);
  return Number.isFinite(num) ? [num] : [];
}

function toStringList(value: any): string[] {
  if (value === null || value === undefined) return [];
  if (Array.isArray(value)) {
    return Array.from(
      new Set(
        value
          .map((entry) => String(entry ?? "").trim())
          .filter((entry) => entry.length > 0)
      )
    );
  }
  if (typeof value === "string") {
    return Array.from(
      new Set(
        value
          .split(/\r?\n|,|;/)
          .map((entry) => entry.trim())
          .filter((entry) => entry.length > 0)
      )
    );
  }
  const text = String(value).trim();
  return text ? [text] : [];
}

function toPctInput(value: any, fallback: number): number {
  const num = Number(value);
  if (!Number.isFinite(num)) return fallback;
  return num <= 1 ? num * 100 : num;
}

function ensureLength(values: number[], length: number, fallback: number) {
  const next = [...values];
  while (next.length < length) next.push(fallback);
  return next.slice(0, length);
}

// Header cells are neutralised and quoted like values (review RA6-5): one shared helper.
const toCsv = sharedToCsv;

function downloadCsv(filename: string, rows: Array<Record<string, any>>, columnsOverride?: string[]) {
  const csv = toCsv(rows, columnsOverride);
  if (!csv) return;
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

type SettingsClientProps = {
  initialScopeMode?: ScopeMode;
  initialScope?: Partial<ScopeState>;
  lockScope?: boolean;
  embedded?: boolean;
  onChanged?: () => void;
};

const CHANNELS_FOR_PARAMS = ["Voice", "Back Office", "Chat", "Outbound"];
function canonicalChannel(ch: string) {
  const c = ch.toLowerCase();
  if (c.includes("back") || c === "bo") return "Back Office";
  if (c.includes("chat") || c.includes("message")) return "Chat";
  if (c.includes("out") || c === "ob") return "Outbound";
  return "Voice";
}

const SETTINGS_NAV: Array<[string, string]> = [
  ["settings-scope", "Scope & effective date"], ["settings-parameters", "Channel parameters"], ["settings-learning", "Learning curve"],
  ["settings-supply", "Supply planning"], ["settings-tenure", "Attrition by tenure"], ["settings-hiring-limits", "Hiring limits"],
  ["settings-leave", "Leave & training calendar"], ["settings-rebalancing", "Rebalancing"], ["settings-alerts", "Dashboard alerts"],
  ["settings-cost", "Cost"], ["settings-deflection", "Automation & deflection"], ["settings-dq", "Data-quality checks"], ["settings-uploads", "Data uploads"], ["settings-dimensions", "Plan dimensions"],
  ["settings-notifications", "My notifications"]
];

// Form field -> stored setting, for the "set here / inherited" markers (RC6-1).
const FIELD_SETTING: Record<string, string> = {
  boDefaultSutSec: "bo_default_sut_sec",
  boHoursPerDay: "bo_hours_per_day",
  boOpeningBacklog: "bo_opening_backlog",
  boShrinkPct: "bo_shrinkage_pct",
  boTatDays: "bo_tat_days",
  boWorkdaysPerWeek: "bo_workdays_per_week",
  chatConcurrency: "chat_concurrency",
  chatShrinkPct: "chat_shrinkage_pct",
  intervalMinutes: "interval_minutes",
  obAbandonRatePct: "ob_abandon_rate",
  obAttemptSec: "ob_attempt_sec",
  obConnectRatePct: "ob_connect_rate",
  obHoursPerDay: "ob_hours_per_day",
  obShrinkPct: "ob_shrinkage_pct",
  occupancyCapVoicePct: "occupancy_cap_voice",
  shrinkagePct: "shrinkage_pct",
  slSeconds: "sl_seconds",
  targetSlPct: "target_sl",
  utilBoPct: "util_bo",
  utilChatPct: "util_chat",
  utilObPct: "util_ob",
  voiceMaxAbandonPct: "max_abandon_rate_voice",
  chatMaxAbandonPct: "max_abandon_rate_chat",
};
const SOURCE_LABEL: Record<string, string> = { global: "from Global", location: "from the location", team: "from the team" };

export default function SettingsClient({
  initialScopeMode,
  initialScope,
  lockScope,
  embedded,
  onChanged
}: SettingsClientProps) {
  const { setLoading } = useGlobalLoader();
  const { notify } = useToast();
  const [scopeMode, setScopeMode] = useState<ScopeMode>(initialScopeMode ?? "global");
  const { me, isTenantAdmin, canPlanIn } = useMe();
  const [paramChannelPick, setParamChannelPick] = useState<string>("Voice");
  const [scope, setScope] = useState<ScopeState>({ ...DEFAULT_SCOPE, ...(initialScope || {}) });
  const [options, setOptions] = useState<HeadcountOptions>({
    businessAreas: [],
    subBusinessAreas: [],
    locations: [],
    sites: [],
    channels: ["Voice", "Back Office", "Outbound", "Blended", "Chat", "MessageUs"]
  });
  const [uploads, setUploads] = useState(EMPTY_UPLOADS);
  const [saveUploadModalOpen, setSaveUploadModalOpen] = useState(false);
  const [saveUploadPending, setSaveUploadPending] = useState<PendingUpload | null>(null);
  const [activeTab, setActiveTab] = useState<(typeof FORECAST_TABS)[number]["key"]>("voice");
  const [activeTacticalTab, setActiveTacticalTab] = useState<(typeof TACTICAL_TABS)[number]["key"]>("voice");
  const [settings, setSettings] = useState<SettingsState>(DEFAULT_SETTINGS);
  const [supply, setSupply] = useState<SupplyValues>({});
  const [criticalTeamOptions, setCriticalTeamOptions] = useState<SelectOption[]>([]);
  const [settingsMessage, setSettingsMessage] = useState("");
  const [settingsLoadFailed, setSettingsLoadFailed] = useState(false);
  const [holidaysRows, setHolidaysRows] = useState<Record<string, any>[]>([]);
  const [holidaysMessage, setHolidaysMessage] = useState("");
  const [headcountRows, setHeadcountRows] = useState<Record<string, any>[]>([]);
  const [headcountMessage, setHeadcountMessage] = useState("");
  const scopeLocked = Boolean(lockScope);

  // People & access and Feeds & API keys moved to the Admin page: old links still arrive.
  useEffect(() => {
    if (embedded || typeof window === "undefined") return;
    const moved: Record<string, string> = {
      "#settings-people": "#admin-people", "#settings-feeds-section": "#admin-feeds",
      "#settings-feeds": "#settings-feeds", "#settings-keys": "#settings-keys"
    };
    const to = moved[window.location.hash];
    if (to) window.location.replace(`/admin${to}`);
  }, [embedded]);

  useEffect(() => {
    if (!scopeLocked) return;
    if (initialScopeMode) {
      setScopeMode(initialScopeMode);
    }
  }, [initialScopeMode, scopeLocked]);

  useEffect(() => {
    if (!scopeLocked || !initialScope) return;
    setScope((prev) => ({ ...prev, ...initialScope }));
  }, [initialScope, scopeLocked]);

  // Global and location settings are organisation-wide (tenant admins only); hierarchy
  // settings need planner rights in that business area.
  const canSaveScope = scopeMode === "hier" ? canPlanIn(scope.businessArea) : isTenantAdmin;

  const scopeKey = useMemo(() => {
    if (scopeMode === "location") {
      return `location|${scope.location.trim()}`.trim();
    }
    if (scopeMode === "hier") {
      return `${scope.businessArea.trim()}|${scope.subBusinessArea.trim()}|${scope.channel.trim()}|${
        scope.site.trim()
      }`;
    }
    return "global";
  }, [scopeMode, scope]);

  const scopePayload = useMemo(() => {
    return {
      scope_type: scopeMode,
      location: scope.location.trim() || null,
      business_area: scope.businessArea.trim() || null,
      sub_business_area: scope.subBusinessArea.trim() || null,
      channel: scope.channel.trim() || null,
      site: scope.site.trim() || null
    };
  }, [scopeMode, scope]);

  const notifySettingsUpdated = () => {
    onChanged?.();
    if (typeof window === "undefined") return;
    const event = new CustomEvent("settingsUpdated", {
      detail: { scope: scopePayload }
    });
    window.dispatchEvent(event);
  };

  useEffect(() => {
    setSettings((prev) => {
      return {
        ...prev,
        nestingLoginPct: ensureLength(prev.nestingLoginPct, prev.nestingWeeks, 100),
        nestingAhtPct: ensureLength(prev.nestingAhtPct, prev.nestingWeeks, 0),
        sdaLoginPct: ensureLength(prev.sdaLoginPct, prev.sdaWeeks, 100),
        sdaAhtPct: ensureLength(prev.sdaAhtPct, prev.sdaWeeks, 0)
      };
    });
  }, [settings.nestingWeeks, settings.sdaWeeks]);

  useEffect(() => {
    void loadHeadcountOptions();
  }, []);

  useEffect(() => {
    void loadHeadcountOptions({
      ba: scope.businessArea,
      sba: scope.subBusinessArea,
      location: scope.location
    });
  }, [scope.businessArea, scope.subBusinessArea, scope.location]);

  useEffect(() => {
    if (scopeMode === "location" && !scope.location.trim()) {
      return;
    }
    if (scopeMode === "hier" && (!scope.businessArea.trim() || !scope.subBusinessArea.trim())) {
      return;
    }
    void loadSettings();
    void loadHolidays();
    void loadCriticalTeamOptions();
  }, [scopeMode, scope.location, scope.businessArea, scope.subBusinessArea, scope.channel, scope.site]);

  useEffect(() => {
    setScope((prev) => {
      if (!options.channels.length) return prev;
      if (scopeLocked && prev.channel.trim()) return prev;
      if (options.channels.includes(prev.channel)) return prev;
      return { ...prev, channel: options.channels[0] };
    });
  }, [options.channels, scopeLocked]);

  const updateUpload = (key: UploadKey, patch: Partial<UploadState>) => {
    setUploads((prev) => ({
      ...prev,
      [key]: { ...prev[key], ...patch }
    }));
  };

  const handleFile = async (key: UploadKey, file?: File | null) => {
    if (!file) return;
    setLoading(true);
    try {
      const rows = await parseFile(file);
      updateUpload(key, {
        rows,
        message: rows.length ? `Loaded ${rows.length} rows from ${file.name}.` : "No rows detected."
      });
    } catch (error) {
      updateUpload(key, { rows: [], message: "Could not parse file." });
    } finally {
      setLoading(false);
    }
  };

  const persistTimeseries = async (
    key: UploadKey,
    kind: string,
    rows: Record<string, any>[],
    mode: "append" | "replace",
    scopeKeyOverride?: string,
    useLoader: boolean = true
  ) => {
    if (!rows.length) {
      updateUpload(key, { message: "No rows to save." });
      return;
    }
    if (!scopeKeyOverride && !validateScope()) return;
    const targetScope = (scopeKeyOverride ?? scopeKey).trim() || "global";
    if (useLoader) setLoading(true);
    try {
      await apiPost("/api/uploads/timeseries", {
        kind,
        scope_key: targetScope,
        mode,
        rows
      });
      updateUpload(key, {
        message: `Saved ${rows.length} rows for ${targetScope} (${mode}).`
      });
      notify("success", "Upload saved.");
      notifySettingsUpdated();
    } catch (error: any) {
      updateUpload(key, { message: "Save failed." });
      notify("error", error?.message || "Save failed.");
    } finally {
      if (useLoader) setLoading(false);
    }
  };

  const saveTimeseries = async (key: UploadKey, kind: string) => {
    const rows = uploads[key].rows;
    if (!rows.length) {
      updateUpload(key, { message: "No rows to save." });
      return;
    }
    if (!validateScope()) return;
    setSaveUploadPending({ key, kind, rows, scopeKey });
    setSaveUploadModalOpen(true);
  };

  const handleSaveUploadChoice = async (mode: "append" | "replace") => {
    const pending = saveUploadPending;
    if (!pending) {
      setSaveUploadModalOpen(false);
      return;
    }
    setSaveUploadModalOpen(false);
    setSaveUploadPending(null);
    await persistTimeseries(pending.key, pending.kind, pending.rows, mode, pending.scopeKey, true);
  };

  const saveUploadScopeLabel = saveUploadPending?.scopeKey?.trim() || "global";

  const validateScope = () => {
    if (scopeMode === "location" && !scope.location.trim()) {
      notify("warning", "Select a location to save in location scope.");
      return false;
    }
    if (scopeMode === "hier" && (!scope.businessArea.trim() || !scope.subBusinessArea.trim() || !scope.channel.trim())) {
      notify("warning", "Select Business Area, Sub Business Area, and Channel for hierarchical scope.");
      return false;
    }
    return true;
  };

  const loadHeadcountOptions = async (params?: { ba?: string; sba?: string; location?: string }) => {
    const query = new URLSearchParams();
    if (params?.ba) query.set("ba", params.ba);
    if (params?.sba) query.set("sba", params.sba);
    if (params?.location) query.set("location", params.location);
    try {
      const res = await apiGet<{ business_areas?: string[]; sub_business_areas?: string[]; locations?: string[]; sites?: string[]; channels?: string[] }>(
        `/api/forecast/headcount/options${query.toString() ? `?${query.toString()}` : ""}`
      );
      setOptions((prev) => ({
        businessAreas: res.business_areas ?? prev.businessAreas,
        subBusinessAreas: res.sub_business_areas ?? (params?.ba ? [] : prev.subBusinessAreas),
        locations: res.locations ?? prev.locations,
        sites: res.sites ?? (params?.ba ? [] : prev.sites),
        channels: res.channels ?? prev.channels
      }));
    } catch {
      return;
    }
  };

  const loadSettings = async () => {
    setLoading(true);
    try {
      const query = new URLSearchParams();
      query.set("scope_type", scopeMode);
      if (scopeMode === "location" && scope.location.trim()) {
        query.set("location", scope.location.trim());
      }
      if (scopeMode === "hier") {
        if (scope.businessArea.trim()) query.set("ba", scope.businessArea.trim());
        if (scope.subBusinessArea.trim()) query.set("sba", scope.subBusinessArea.trim());
        if (scope.channel.trim()) query.set("channel", scope.channel.trim());
        if (scope.site.trim()) query.set("site", scope.site.trim());
      }
      const res = await apiGet<{ settings?: Record<string, any>; own?: Record<string, unknown>; source?: Record<string, string> }>(
        `/api/forecast/settings?${query.toString()}`);
      baselinePendingRef.current = true;
      setOwnSettings(res.own || {});
      setSettingSource(res.source || {});
      setResetKeys([]);
      applySettings(res.settings || {});
      setSettingsLoadFailed(false);
    } catch (error: any) {
      // Do NOT reset the form to defaults on a failed read — a subsequent Save
      // would then overwrite the real saved settings. Flag it and block Save.
      setSettingsLoadFailed(true);
      setSettingsMessage("Could not load saved settings — saving is disabled until reload to avoid overwriting them.");
      notify("error", error?.message || "Could not load saved settings.");
    } finally {
      setLoading(false);
    }
  };

  const loadCriticalTeamOptions = async () => {
    try {
      const query = new URLSearchParams();
      if (scopeMode === "location" && scope.location.trim()) {
        query.set("location", scope.location.trim());
      }
      if (scopeMode === "hier") {
        if (scope.businessArea.trim()) query.set("ba", scope.businessArea.trim());
        if (scope.subBusinessArea.trim()) query.set("sba", scope.subBusinessArea.trim());
        if (scope.channel.trim()) query.set("ch", scope.channel.trim());
        if (scope.site.trim()) query.set("site", scope.site.trim());
      }
      const res = await apiGet<{ options?: string[] }>(
        `/api/forecast/settings/critical-team-options${query.toString() ? `?${query.toString()}` : ""}`
      );
      const next = (res.options ?? [])
        .map((value) => String(value || "").trim())
        .filter((value) => value.length > 0)
        .map((value) => ({ label: value, value }));
      setCriticalTeamOptions(next);
    } catch {
      setCriticalTeamOptions([]);
    }
  };

  const applySettings = (data: Record<string, any>) => {
    const nestingWeeks = Number(data.nesting_weeks ?? data.default_nesting_weeks ?? DEFAULT_SETTINGS.nestingWeeks) || 0;
    const sdaWeeks = Number(data.sda_weeks ?? data.default_sda_weeks ?? DEFAULT_SETTINGS.sdaWeeks) || 0;
    const nestingLogin = ensureLength(toNumberList(data.nesting_productivity_pct), nestingWeeks, 100);
    const nestingAht = ensureLength(toNumberList(data.nesting_aht_uplift_pct), nestingWeeks, 0);
    const sdaLogin = ensureLength(toNumberList(data.sda_productivity_pct), sdaWeeks, 100);
    const sdaAht = ensureLength(toNumberList(data.sda_aht_uplift_pct), sdaWeeks, 0);
    setSupply(pickSupply(data));

    setSettings({
      intervalMinutes: Number(data.interval_minutes ?? DEFAULT_SETTINGS.intervalMinutes),
      hoursPerFte: Number(data.hours_per_fte ?? DEFAULT_SETTINGS.hoursPerFte),
      shrinkagePct: pct2((data.shrinkage_pct ?? DEFAULT_SETTINGS.shrinkagePct / 100) * 100),
      targetSlPct: pct2((data.target_sl ?? DEFAULT_SETTINGS.targetSlPct / 100) * 100),
      slSeconds: Number(data.sl_seconds ?? DEFAULT_SETTINGS.slSeconds),
      occupancyCapVoicePct: pct2((data.occupancy_cap_voice ?? DEFAULT_SETTINGS.occupancyCapVoicePct / 100) * 100),
      utilBoPct: pct2((data.util_bo ?? DEFAULT_SETTINGS.utilBoPct / 100) * 100),
      utilObPct: pct2((data.util_ob ?? DEFAULT_SETTINGS.utilObPct / 100) * 100),
      chatShrinkPct: pct2((data.chat_shrinkage_pct ?? DEFAULT_SETTINGS.chatShrinkPct / 100) * 100),
      obShrinkPct: pct2((data.ob_shrinkage_pct ?? DEFAULT_SETTINGS.obShrinkPct / 100) * 100),
      utilChatPct: pct2((data.util_chat ?? DEFAULT_SETTINGS.utilChatPct / 100) * 100),
      chatConcurrency: Number(data.chat_concurrency ?? DEFAULT_SETTINGS.chatConcurrency),
      // "tat_window" is the TAT model; a bare "tat" was saved by older versions of this page and means Linear.
      boCapacityModel: (() => {
        const m = String(data.bo_capacity_model || "").toLowerCase();
        return m === "tat_window" ? "tat" : m === "erlang" ? "erlang" : "linear";
      })() as SettingsState["boCapacityModel"],
      boOpeningBacklog: Number(data.bo_opening_backlog ?? DEFAULT_SETTINGS.boOpeningBacklog) || 0,
      obCapacityModel: String(data.ob_capacity_model || "").toLowerCase() === "erlang" ? "erlang" : "linear",
      voiceQueueModel: String(data.queue_model_voice || "").toLowerCase() === "erlang_a" ? "erlang_a" : "erlang_c",
      dailySizing: String(data.daily_volume_sizing || "").toLowerCase() === "linear" ? "linear" : "erlang",
      voicePatienceSec: Number(data.patience_sec_voice ?? DEFAULT_SETTINGS.voicePatienceSec) || DEFAULT_SETTINGS.voicePatienceSec,
      voiceMaxAbandonPct: data.max_abandon_rate_voice == null ? 0 : pct2(Number(data.max_abandon_rate_voice) * 100),
      chatQueueModel: String(data.queue_model_chat || "").toLowerCase() === "erlang_a" ? "erlang_a" : "erlang_c",
      chatPatienceSec: Number(data.patience_sec_chat ?? DEFAULT_SETTINGS.chatPatienceSec) || DEFAULT_SETTINGS.chatPatienceSec,
      chatMaxAbandonPct: data.max_abandon_rate_chat == null ? 0 : pct2(Number(data.max_abandon_rate_chat) * 100),
      obConnectRatePct: pct2((data.ob_connect_rate ?? DEFAULT_SETTINGS.obConnectRatePct / 100) * 100),
      obAttemptSec: Number(data.ob_attempt_sec ?? DEFAULT_SETTINGS.obAttemptSec),
      obAbandonRatePct: pct2((data.ob_abandon_rate ?? DEFAULT_SETTINGS.obAbandonRatePct / 100) * 100),
      obHoursPerDay: Number(data.ob_hours_per_day ?? DEFAULT_SETTINGS.obHoursPerDay),
      boTatDays: Number(data.bo_tat_days ?? DEFAULT_SETTINGS.boTatDays),
      boWorkdaysPerWeek: Number(data.bo_workdays_per_week ?? DEFAULT_SETTINGS.boWorkdaysPerWeek),
      boHoursPerDay: Number(data.bo_hours_per_day ?? DEFAULT_SETTINGS.boHoursPerDay),
      boDefaultSutSec: Number(data.bo_default_sut_sec ?? data.default_aht_sec ?? DEFAULT_SETTINGS.boDefaultSutSec),
      boShrinkPct: pct2((data.bo_shrinkage_pct ?? DEFAULT_SETTINGS.boShrinkPct / 100) * 100),
      nestingWeeks,
      sdaWeeks,
      nestingLoginPct: nestingLogin,
      nestingAhtPct: nestingAht,
      sdaLoginPct: sdaLogin,
      sdaAhtPct: sdaAht,
      throughputTrainPct: Number(data.throughput_train_pct ?? DEFAULT_SETTINGS.throughputTrainPct),
      plannedAttritionAnnualPct: Number(data.planned_attrition_annual_pct ?? DEFAULT_SETTINGS.plannedAttritionAnnualPct),
      alertAchievementPct: Number(data.alert_achievement_pct ?? DEFAULT_SETTINGS.alertAchievementPct),
      alertShortfallFte: Number(data.alert_shortfall_fte ?? DEFAULT_SETTINGS.alertShortfallFte),
      alertStaleDays: Number(data.alert_stale_days ?? DEFAULT_SETTINGS.alertStaleDays),
      dqOutlierZ: Number(data.dq_outlier_z ?? DEFAULT_SETTINGS.dqOutlierZ),
      dqOutlierPct: Number(data.dq_outlier_pct ?? DEFAULT_SETTINGS.dqOutlierPct),
      dqStaleDaysActual: Number(data.dq_stale_days_actual ?? DEFAULT_SETTINGS.dqStaleDaysActual),
      dqStaleDaysForecast: Number(data.dq_stale_days_forecast ?? DEFAULT_SETTINGS.dqStaleDaysForecast),
      dqReconcileTolerancePct: Number(data.dq_reconcile_tolerance_pct ?? DEFAULT_SETTINGS.dqReconcileTolerancePct),
      dqMaxYearsAhead: Number(data.dq_max_years_ahead ?? DEFAULT_SETTINGS.dqMaxYearsAhead),
      uploadDateOrder: String(data.upload_date_order || "").toLowerCase() === "mdy" ? "mdy" : "dmy",
      alertBudgetVariancePct: Number(data.alert_budget_variance_pct ?? DEFAULT_SETTINGS.alertBudgetVariancePct),
      tlAgentRatio: Number(data.tl_agent_ratio ?? DEFAULT_SETTINGS.tlAgentRatio),
      workdaysPerWeek: Number(data.workdays_per_week ?? DEFAULT_SETTINGS.workdaysPerWeek),
      openHoursPerDay: Number(data.open_hours_per_day ?? DEFAULT_SETTINGS.openHoursPerDay),
      defaultAhtSec: Number(data.default_aht_sec ?? DEFAULT_SETTINGS.defaultAhtSec),
      throughputNestPct: Number(data.throughput_nest_pct ?? DEFAULT_SETTINGS.throughputNestPct),
      crossSkillEfficiencyPct: toPctInput(
        data.cross_skill_efficiency_pct,
        DEFAULT_SETTINGS.crossSkillEfficiencyPct
      ),
      maxLendPct: toPctInput(data.max_lend_pct, DEFAULT_SETTINGS.maxLendPct),
      lockCriticalTeams: toStringList(data.lock_critical_teams ?? DEFAULT_SETTINGS.lockCriticalTeams),
      crossSkillGroup: typeof data.cross_skill_group === "string" ? data.cross_skill_group : "",
      roleMapping: formatRoleMapping(data.role_mapping)
    });
  };

  const buildPayload = (settings: SettingsState, supply: SupplyValues): Record<string, unknown> => ({
      interval_minutes: settings.intervalMinutes,
      shrinkage_pct: settings.shrinkagePct / 100,
      target_sl: settings.targetSlPct / 100,
      sl_seconds: settings.slSeconds,
      occupancy_cap_voice: settings.occupancyCapVoicePct / 100,
      util_bo: settings.utilBoPct / 100,
      util_ob: settings.utilObPct / 100,
      chat_shrinkage_pct: settings.chatShrinkPct / 100,
      ob_shrinkage_pct: settings.obShrinkPct / 100,
      util_chat: settings.utilChatPct / 100,
      chat_concurrency: settings.chatConcurrency,
      bo_capacity_model: settings.boCapacityModel === "tat" ? "tat_window" : settings.boCapacityModel,
      bo_tat_days: settings.boTatDays,
      bo_workdays_per_week: settings.boWorkdaysPerWeek,
      bo_hours_per_day: settings.boHoursPerDay,
      // 0 means "not set": the plan assumes the flow before its start ran at the first day's rate.
      bo_opening_backlog: settings.boOpeningBacklog > 0 ? settings.boOpeningBacklog : null,
      ob_capacity_model: settings.obCapacityModel,
      queue_model_voice: settings.voiceQueueModel,
      daily_volume_sizing: settings.dailySizing,
      patience_sec_voice: settings.voicePatienceSec,
      // 0 means "no abandon target" (stored as empty).
      max_abandon_rate_voice: settings.voiceMaxAbandonPct > 0 ? settings.voiceMaxAbandonPct / 100 : null,
      queue_model_chat: settings.chatQueueModel,
      patience_sec_chat: settings.chatPatienceSec,
      max_abandon_rate_chat: settings.chatMaxAbandonPct > 0 ? settings.chatMaxAbandonPct / 100 : null,
      ob_connect_rate: settings.obConnectRatePct / 100,
      ob_attempt_sec: settings.obAttemptSec,
      ob_abandon_rate: settings.obAbandonRatePct / 100,
      ob_hours_per_day: settings.obHoursPerDay,
      bo_default_sut_sec: settings.boDefaultSutSec,
      bo_shrinkage_pct: settings.boShrinkPct / 100,
      nesting_weeks: settings.nestingWeeks,
      sda_weeks: settings.sdaWeeks,
      nesting_productivity_pct: settings.nestingLoginPct,
      nesting_aht_uplift_pct: settings.nestingAhtPct,
      sda_productivity_pct: settings.sdaLoginPct,
      sda_aht_uplift_pct: settings.sdaAhtPct,
      throughput_train_pct: settings.throughputTrainPct,
      planned_attrition_annual_pct: settings.plannedAttritionAnnualPct,
      alert_achievement_pct: settings.alertAchievementPct,
      alert_shortfall_fte: settings.alertShortfallFte,
      alert_stale_days: settings.alertStaleDays,
      dq_outlier_z: settings.dqOutlierZ,
      dq_outlier_pct: settings.dqOutlierPct,
      dq_stale_days_actual: settings.dqStaleDaysActual,
      dq_stale_days_forecast: settings.dqStaleDaysForecast,
      dq_reconcile_tolerance_pct: settings.dqReconcileTolerancePct,
      dq_max_years_ahead: settings.dqMaxYearsAhead,
      // Organisation-wide: saved with the global settings only.
      ...(scopeMode === "global" ? { upload_date_order: settings.uploadDateOrder } : {}),
      alert_budget_variance_pct: settings.alertBudgetVariancePct,
      tl_agent_ratio: settings.tlAgentRatio,
      workdays_per_week: settings.workdaysPerWeek,
      open_hours_per_day: settings.openHoursPerDay,
      default_aht_sec: settings.defaultAhtSec,
      throughput_nest_pct: settings.throughputNestPct,
      cross_skill_efficiency_pct: settings.crossSkillEfficiencyPct / 100,
      max_lend_pct: settings.maxLendPct / 100,
      lock_critical_teams: settings.lockCriticalTeams,
      cross_skill_group: settings.crossSkillGroup.trim() || null,
      role_mapping: Object.keys(parseRoleMapping(settings.roleMapping).mapping).length ? parseRoleMapping(settings.roleMapping).mapping : null,
      ...supplyPayload(supply)
  });
  // The form as loaded (to save only changes), what this scope sets itself, and where each
  // value comes from (RC6-1).
  const loadedPayloadRef = useRef<Record<string, unknown> | null>(null);
  const baselinePendingRef = useRef(false);
  const [ownSettings, setOwnSettings] = useState<Record<string, unknown>>({});
  const [settingSource, setSettingSource] = useState<Record<string, string>>({});
  const [resetKeys, setResetKeys] = useState<string[]>([]);
  useEffect(() => {
    if (!baselinePendingRef.current) return;
    baselinePendingRef.current = false;
    loadedPayloadRef.current = buildPayload(settings, supply);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settings, supply]);

  const shownBoundsRef = useRef<Record<string, { label: string } & Bounds>>({});
  const [settingRules, setSettingRules] = useState<Record<string, SettingRule>>({});
  useEffect(() => {
    apiGet<{ rules?: Record<string, SettingRule> }>("/api/forecast/settings/rules")
      .then((r) => setSettingRules(r.rules ?? {}))
      .catch(() => undefined);   // the fields' own limits apply until the rules load
  }, []);
  const saveSettings = async () => {
    if (!validateScope()) return;
    for (const [key, b] of Object.entries(shownBoundsRef.current)) {
      const problem = rangeProblem((settings as Record<string, unknown>)[key], b.label, b.min, b.max, b);
      if (problem) {
        notify("error", problem);
        return;
      }
    }
    if (settingsLoadFailed) {
      notify("error", "Settings failed to load for this scope — reload before saving to avoid overwriting saved values.");
      return;
    }
    // A role-mapping line that cannot be read is never dropped or saved as "no mapping" (review on #122).
    const roleErrors = parseRoleMapping(settings.roleMapping).errors;
    if (roleErrors.length) {
      notify("error", `Not saved: Role mapping ${roleErrors.slice(0, 3).join(", ")} cannot be read. Write "role = agent", "role = SME", "role = team leader" or "role = support".`);
      return;
    }
    for (const [label, model, patience, abandon] of [
      ["Voice", settings.voiceQueueModel, settings.voicePatienceSec, settings.voiceMaxAbandonPct],
      ["Chat", settings.chatQueueModel, settings.chatPatienceSec, settings.chatMaxAbandonPct]
    ] as const) {
      if (model === "erlang_a" && !(patience > 0)) {
        notify("error", `${label} uses Erlang A: mean customer patience must be more than 0 seconds.`);
        return;
      }
      if (abandon < 0 || abandon >= 100) {
        notify("error", `${label} max abandon % must be between 0 and 100 (0 = no target).`);
        return;
      }
    }
    // Only what changed here, with its consistency group; null for a field reset to its
    // inherited value (RC6-1: a team save used to copy every Global value into the team).
    const payload = settingsSaveBody(buildPayload(settings, supply), loadedPayloadRef.current, resetKeys);
    if (!Object.keys(payload).length) {
      notify("warning", "Nothing to save: no setting was changed.");
      return;
    }

    // Monday of the user's current week, from the local calendar (the server snaps to Monday too).
    const effectiveDate = localMondayIso();
    setLoading(true);
    try {
      await apiPost("/api/forecast/settings", {
        scope: scopePayload,
        settings: payload,
        effective_date: effectiveDate
      });
      setSettingsMessage("Settings saved.");
      notify("success", "Settings saved.");
      notifySettingsUpdated();
      void loadSettings();   // refresh what this scope sets itself (RC6-1)
    } catch (error: any) {
      setSettingsMessage("Save failed.");
      notify("error", error?.message || "Save failed.");
    } finally {
      setLoading(false);
    }
  };

  const loadHolidays = async () => {
    setLoading(true);
    try {
      const query = new URLSearchParams();
      query.set("scope_type", scopeMode);
      if (scopeMode === "location" && scope.location.trim()) {
        query.set("location", scope.location.trim());
      }
      if (scopeMode === "hier") {
        if (scope.businessArea.trim()) query.set("ba", scope.businessArea.trim());
        if (scope.subBusinessArea.trim()) query.set("sba", scope.subBusinessArea.trim());
        if (scope.channel.trim()) query.set("channel", scope.channel.trim());
        if (scope.site.trim()) query.set("site", scope.site.trim());
      }
      const res = await apiGet<{ rows?: Record<string, any>[] }>(`/api/forecast/holidays?${query.toString()}`);
      setHolidaysRows(res.rows ?? []);
      setHolidaysMessage(res.rows?.length ? "Saved holidays loaded." : "");
    } catch {
      setHolidaysRows([]);
      setHolidaysMessage("");
    } finally {
      setLoading(false);
    }
  };

  const handleHolidayUpload = async (file?: File | null) => {
    if (!file) return;
    setLoading(true);
    try {
      const rows = await parseFile(file);
      setHolidaysRows(rows);
      setHolidaysMessage(rows.length ? `Loaded ${rows.length} rows from ${file.name}.` : "No rows detected.");
    } catch {
      setHolidaysRows([]);
      setHolidaysMessage("Could not parse file.");
    } finally {
      setLoading(false);
    }
  };

  const saveHolidays = async () => {
    if (!validateScope()) return;
    setLoading(true);
    try {
      const res = await apiPost<{ rows?: Record<string, any>[] }>("/api/forecast/holidays", {
        scope: scopePayload,
        rows: holidaysRows
      });
      setHolidaysRows(res.rows ?? []);
      setHolidaysMessage("Holidays saved.");
      notify("success", "Holidays saved.");
      notifySettingsUpdated();
    } catch (error: any) {
      setHolidaysMessage("Save failed.");
      notify("error", error?.message || "Save failed.");
    } finally {
      setLoading(false);
    }
  };

  const handleHeadcountUpload = async (file?: File | null) => {
    if (!file) return;
    setLoading(true);
    try {
      const rows = await parseFile(file);
      setHeadcountRows(rows);
      setHeadcountMessage(rows.length ? `Loaded ${rows.length} rows from ${file.name}.` : "No rows detected.");
    } catch (error: any) {
      setHeadcountRows([]);
      const detail = error?.message ? ` (${error.message})` : "";
      setHeadcountMessage(`Could not parse file${detail}.`);
    } finally {
      setLoading(false);
    }
  };

  const saveHeadcount = async () => {
    setLoading(true);
    try {
      const res = await apiPost<{ rows?: Record<string, any>[] }>("/api/forecast/headcount", {
        scope: scopePayload,
        rows: headcountRows
      });
      // Keep the full uploaded list: the response only carries a 50-row
      // preview, and saving that again would truncate the headcount file.
      void res;
      setHeadcountMessage(`Headcount saved (${headcountRows.length} rows).`);
      notify("success", "Headcount updated.");
      notifySettingsUpdated();
      void loadHeadcountOptions({
        ba: scope.businessArea,
        sba: scope.subBusinessArea,
        location: scope.location
      });
    } catch (error: any) {
      setHeadcountMessage("Save failed.");
      notify("error", error?.message || "Save failed.");
    } finally {
      setLoading(false);
    }
  };

  const scopeNote = useMemo(() => {
    if (scopeMode === "location") {
      return scope.location.trim()
        ? `Editing settings for location: ${scope.location.trim()}.`
        : "Select a location to edit location-level settings.";
    }
    if (scopeMode === "hier") {
      const parts = [scope.businessArea, scope.subBusinessArea, scope.channel, scope.site].filter(Boolean);
      return parts.length
        ? `Editing settings for: ${parts.join(" > ")}.`
        : "Select Business Area, Sub BA, Channel, and Site for hierarchical settings.";
    }
    return "Editing settings for Global scope.";
  }, [scopeMode, scope]);

  const lockCriticalTeamOptions = useMemo(() => {
    const merged = new Map<string, string>();
    criticalTeamOptions.forEach((option) => merged.set(option.value, option.label));
    settings.lockCriticalTeams.forEach((value) => {
      const key = String(value || "").trim();
      if (key && !merged.has(key)) merged.set(key, key);
    });
    return Array.from(merged.entries()).map(([value, label]) => ({ value, label }));
  }, [criticalTeamOptions, settings.lockCriticalTeams]);

  const headerNote = scopeLocked
    ? "Uploads are saved to the plan scope below."
    : "Uploads are saved to the selected scope. Choose scope before uploading.";

  // Channel parameters: show only the chosen channel's fields; a team scope locks the channel.
  const scopeChannel = scopeMode === "hier" && scope.channel ? canonicalChannel(scope.channel) : "";
  const paramChannel = scopeChannel || paramChannelPick;
  // Where a setting's value comes from at a team or location scope (RC6-1, RC7-6): "set here"
  // with "Use inherited", "inherited after Save", or the scope it is inherited from. Used by
  // every field the page saves (tests/guard: test-ux "every saved setting has a source marker").
  const sourceMarker = (api: string) => {
    if (scopeMode === "global") return null;
    const reset = resetKeys.includes(api);
    if (!reset && api in ownSettings) {
      return (
        <span className="forecast-muted"> · set here{" "}
          <button type="button" className="link-button" onClick={() => setResetKeys((prev) => [...prev, api])}
            title="Stop overriding: use the value from the wider scope">Use inherited</button>
        </span>
      );
    }
    if (reset) return <span className="forecast-muted"> · inherited after Save</span>;
    return <span className="forecast-muted"> · {SOURCE_LABEL[settingSource[api]] ?? "default"}</span>;
  };
  const numField = (key: keyof typeof settings, label: string, opts: { step?: number; min?: number; max?: number; hint?: string } = {}) => {
    // Remembered so Save can refuse a value outside the field's range (RC6-5): the browser
    // only hints min/max, and 150 typed as a percentage used to save as 1.5 %.
    // Limits from the API's rule table (the same the save checks), else this field's own.
    const b = boundsFor(settingRules[FIELD_SETTING[String(key)] ?? ""], opts);
    shownBoundsRef.current[String(key)] = { label, ...b };
    const problem = rangeProblem(settings[key], label, b.min, b.max, b);
    const api = FIELD_SETTING[String(key)];
    return (
      <div key={String(key)}>
        <div className="label">
          {label}{opts.hint ? <span className="forecast-muted"> · {opts.hint}</span> : null}
          {api ? sourceMarker(api) : null}
        </div>
        <input className="input" type="number" step={opts.step ?? 1} min={b.min} max={b.max}
          value={Number.isFinite(settings[key] as number) ? (settings[key] as number) : ""}
          aria-invalid={problem ? true : undefined} title={problem ?? undefined}
          onChange={(event) => setSettings({ ...settings, [key]: event.target.value === "" ? 0 : Number(event.target.value) })} />
      </div>
    );
  };

  // Queue model (Erlang C / Erlang A) for Voice or Chat, with patience and an optional abandon ceiling.
  const queueFields = (ch: "voice" | "chat") => {
    const k = ch === "voice"
      ? { model: "voiceQueueModel", patience: "voicePatienceSec", abandon: "voiceMaxAbandonPct" } as const
      : { model: "chatQueueModel", patience: "chatPatienceSec", abandon: "chatMaxAbandonPct" } as const;
    const isA = settings[k.model] === "erlang_a";
    const label = ch === "voice" ? "Voice" : "Chat";
    const tipId = `patience-help-${ch}`;
    const tip = ch === "voice"
      ? "Average time a caller is willing to wait before hanging up. Estimate it from your ACD as average abandon time ÷ abandon rate (e.g. 30 s ÷ 25% = 120 s), or from historic data."
      : "Average time a customer waits for a chat to be picked up before leaving. Estimate it as average time to abandon ÷ abandon rate, or from historic data.";
    return (
      <>
        <div style={{ gridColumn: "1 / -1", display: "flex", flexWrap: "wrap", alignItems: "center", gap: "6px 12px" }}>
          <div className="label" style={{ margin: 0 }} id={`queue-model-label-${ch}`}>Queue model<span className="forecast-muted"> · how waiting {ch === "voice" ? "callers" : "chats"} are modelled</span>{sourceMarker(ch === "voice" ? "queue_model_voice" : "queue_model_chat")}</div>
          <div className="seg" role="group" aria-labelledby={`queue-model-label-${ch}`}>
            {([["erlang_c", "Erlang C"], ["erlang_a", "Erlang A (with abandonment)"]] as const).map(([value, text]) => (
              <button key={value} type="button" className={settings[k.model] === value ? "active" : ""}
                aria-pressed={settings[k.model] === value}
                onClick={() => setSettings({ ...settings, [k.model]: value })}>{text}</button>
            ))}
          </div>
          <div className="forecast-muted" style={{ fontSize: 12 }}>
            {isA
              ? `${label}: staffing assumes customers hang up after the patience below, so usually fewer agents meet the SL target; plans show Projected Abandon %.`
              : "Erlang C (default): customers wait as long as it takes. Choose Erlang A to include customers hanging up."}
          </div>
        </div>
        <div style={{ gridColumn: "1 / -1", display: "flex", flexWrap: "wrap", alignItems: "center", gap: "6px 12px" }}>
          <div className="label" style={{ margin: 0 }} id={`daily-sizing-label-${ch}`}>Daily, weekly or monthly volume<span className="forecast-muted"> · Voice and Chat</span>{sourceMarker("daily_volume_sizing")}</div>
          <div className="seg" role="group" aria-labelledby={`daily-sizing-label-${ch}`}>
            {([["erlang", "Queue model per day"], ["linear", "Workload ÷ occupancy"]] as const).map(([value, text]) => (
              <button key={value} type="button" className={settings.dailySizing === value ? "active" : ""}
                aria-pressed={settings.dailySizing === value}
                onClick={() => setSettings({ ...settings, dailySizing: value })}>{text}</button>
            ))}
          </div>
          <div className="forecast-muted" style={{ fontSize: 12 }}>
            {settings.dailySizing === "erlang"
              ? "Default: volume without intervals is spread evenly over the open hours and sized with the queue model above, like interval volume (a lower bound: upload interval volume for intraday peaks)."
              : "Workload ÷ occupancy: hours of work divided by the occupancy cap, for long-range capacity. Small queues will usually miss their service level at this staffing."}
          </div>
        </div>
        {isA ? (
          <>
            <div>
              <label className="label" htmlFor={`patience-${ch}`}>
                Mean customer patience (seconds)
                <button type="button" className="hub-chip" style={{ marginLeft: 6, padding: "0 7px", minHeight: 0, lineHeight: "18px" }}
                  data-tooltip={tip} aria-label={`What is patience? ${tip}`}>?</button>
                {sourceMarker(ch === "voice" ? "patience_sec_voice" : "patience_sec_chat")}
              </label>
              <input id={`patience-${ch}`} className="input" type="number" min={1} step={5} value={settings[k.patience]}
                aria-describedby={tipId} aria-invalid={!(settings[k.patience] > 0)}
                onChange={(event) => setSettings({ ...settings, [k.patience]: Number(event.target.value) || 0 })} />
              <div id={tipId} className="forecast-muted" style={{ fontSize: 12, marginTop: 4 }}>
                {settings[k.patience] > 0 ? "Average abandon time ÷ abandon rate, from your ACD." : "Must be more than 0 seconds."}
              </div>
              {settings[k.patience] > 0 && settings[k.patience] < settings.slSeconds ? (
                <div role="note" className="forecast-muted" style={{ fontSize: 12, marginTop: 4 }}>
                  Patience is shorter than the service level threshold ({settings.slSeconds} s): customers who leave before it
                  count as not answered, so Erlang A may need more agents than Erlang C.
                </div>
              ) : null}
            </div>
            {numField(k.abandon, "Max abandon %", { step: 0.5, min: 0, max: 99, hint: "optional ceiling; 0 = no abandon target" })}
          </>
        ) : null}
      </>
    );
  };

  return (
    <div className={embedded ? "settings-embedded" : "settings-layout"}>
      {!embedded ? (
        <nav className="settings-nav" aria-label="Settings sections">
          {SETTINGS_NAV.map(([id, label]) => (
            <a key={id} href={`#${id}`} className="settings-nav-link">{label}</a>
          ))}
        </nav>
      ) : null}
      <div className="settings-main">
      <section id="settings-scope" className="section gauravi settings-block">
        <h2>{scopeLocked ? "Plan Scope (Locked)" : "Scope and effective date"}</h2>
        <div className="grid grid-2">
          <label className="label">
            <input
              type="radio"
              name="scope"
              checked={scopeMode === "global"}
              onChange={() => setScopeMode("global")}
              disabled={scopeLocked}
            />{" "}
            Global
          </label>
          <label className="label">
            <input
              type="radio"
              name="scope"
              checked={scopeMode === "location"}
              onChange={() => setScopeMode("location")}
              disabled={scopeLocked}
            />{" "}
            Location (Country)
          </label>
          <label className="label">
            <input
              type="radio"
              name="scope"
              checked={scopeMode === "hier"}
              onChange={() => setScopeMode("hier")}
              disabled={scopeLocked}
            />{" "}
            Business Area ▶️ Sub Business Area ▶️ Channel ▶️ Site
          </label>
        </div>

        {scopeMode === "location" ? (
          <div className="grid grid-2" style={{ marginTop: 12 }}>
            <div>
              <div className="label">Location / Country</div>
              <select
                className="select"
                value={scope.location}
                onChange={(event) => setScope({ ...scope, location: event.target.value })}
                disabled={scopeLocked}
              >
                <option value="">Select Country (from headcount)</option>
                {options.locations.map((loc) => (
                  <option key={loc} value={loc}>
                    {loc}
                  </option>
                ))}
              </select>
            </div>
            <div className="forecast-muted">Location options load from the latest headcount file.</div>
          </div>
        ) : null}

        {scopeMode === "hier" ? (
          <div className="grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))", marginTop: 12 }}>
            <div>
              <div className="label">Business Area</div>
              <select
                className="select"
                value={scope.businessArea}
                onChange={(event) =>
                  setScope({
                    ...scope,
                    businessArea: event.target.value,
                    subBusinessArea: "",
                    site: ""
                  })
                }
                disabled={scopeLocked}
              >
                <option value="">Business Area</option>
                {options.businessAreas.map((ba) => (
                  <option key={ba} value={ba}>
                    {ba}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <div className="label">Sub Business Area</div>
              <select
                className="select"
                value={scope.subBusinessArea}
                onChange={(event) => setScope({ ...scope, subBusinessArea: event.target.value })}
                disabled={scopeLocked}
              >
                <option value="">Sub Business Area</option>
                {options.subBusinessAreas.map((sba) => (
                  <option key={sba} value={sba}>
                    {sba}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <div className="label">Channel</div>
              <select
                className="select"
                value={scope.channel}
                onChange={(event) => setScope({ ...scope, channel: event.target.value })}
                disabled={scopeLocked}
              >
                {options.channels.map((channel) => (
                  <option key={channel} value={channel}>
                    {channel}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <div className="label">Site (Building)</div>
              <select
                className="select"
                value={scope.site}
                onChange={(event) => setScope({ ...scope, site: event.target.value })}
                disabled={scopeLocked}
              >
                <option value="">Site</option>
                {options.sites.map((site) => (
                  <option key={site} value={site}>
                    {site}
                  </option>
                ))}
              </select>
            </div>
          </div>
        ) : null}

        <div className="forecast-muted" style={{ marginTop: 12 }}>
          {scopeNote}
        </div>
      </section>

      <section id="settings-parameters" className="section gauravi settings-block">
        <h2>Channel parameters</h2>
        <div className="settings-channel-head">
          <div className="seg" role="group" aria-label="Channel">
            {CHANNELS_FOR_PARAMS.map((ch) => (
              <button key={ch} type="button" className={paramChannel === ch ? "active" : ""} aria-pressed={paramChannel === ch}
                disabled={Boolean(scopeChannel) && scopeChannel !== ch} onClick={() => setParamChannelPick(ch)}>
                {ch}
              </button>
            ))}
          </div>
          <span className="forecast-muted">
            {scopeChannel
              ? `Scope is ${scope.businessArea} › ${scope.subBusinessArea} › ${scopeChannel}: showing ${scopeChannel} parameters.`
              : "Pick a channel to see its parameters. Values apply to every plan of that channel in the chosen scope."}
          </span>
        </div>
        <p className="forecast-muted">
          Paid hours per FTE per day come from each plan: its FT weekly hours ÷ working days per week.
        </p>
        <div className="grid grid-2 settings-params">
          {paramChannel === "Voice" || paramChannel === "Chat" ? (
            <>
              {numField("intervalMinutes", "Interval minutes", { step: 15, min: 15, hint: paramChannel === "Chat" ? "Shared with Voice" : undefined })}
              {numField("targetSlPct", "Service level %", { min: 0, max: 100, hint: paramChannel === "Chat" ? "Shared with Voice" : undefined })}
              {numField("slSeconds", "Service level threshold (seconds)", { min: 0, hint: paramChannel === "Chat" ? "Shared with Voice" : undefined })}
            </>
          ) : null}
          {paramChannel === "Voice" || paramChannel === "Chat" ? queueFields(paramChannel === "Voice" ? "voice" : "chat") : null}
          {paramChannel === "Voice" ? (
            <>
              {numField("occupancyCapVoicePct", "Max occupancy %", { min: 0, max: 100 })}
              {numField("shrinkagePct", "Shrinkage %", { min: 0, max: 95 })}
            </>
          ) : null}
          {paramChannel === "Chat" ? (
            <>
              {numField("chatConcurrency", "Chat concurrency", { step: 0.1, min: 1 })}
              {numField("utilChatPct", "Utilisation %", { min: 0, max: 100 })}
              {numField("chatShrinkPct", "Shrinkage %", { min: 0, max: 95 })}
            </>
          ) : null}
          {paramChannel === "Back Office" ? (
            <>
              <div>
                <div className="label">Capacity model<span className="forecast-muted"> · how Volume Based plans turn items into FTE</span>{sourceMarker("bo_capacity_model")}</div>
                <select className="input" value={settings.boCapacityModel}
                  onChange={(event) => setSettings({ ...settings, boCapacityModel: event.target.value as typeof settings.boCapacityModel })}>
                  <option value="linear">Linear (work each day&apos;s items the same day)</option>
                  <option value="tat">TAT (work items within the TAT, spread over the window)</option>
                  <option value="erlang">Erlang (queueing per interval of the operating day)</option>
                </select>
              </div>
              {numField("boTatDays", "TAT (working days)", { min: 1, hint: "items must be worked within this many working days; also the Projected Service Level target" })}
              {numField("boOpeningBacklog", "Opening backlog (items)", { min: 0, hint: "waiting at plan start; cleared within the TAT. 0 = not set" })}
              {numField("boWorkdaysPerWeek", "Workdays per week", { min: 1, max: 7 })}
              {numField("boHoursPerDay", "Operating hours per day", { step: 0.25, min: 0, hint: "Erlang model: hours items arrive and are worked each day" })}
              {settings.boCapacityModel === "erlang"
                ? numField("targetSlPct", "Service level % (items started within the TAT)", { min: 0, max: 100, hint: "Erlang model" })
                : null}
              {numField("boDefaultSutSec", "Default SUT (seconds per item)", { min: 0, hint: "used when the volume upload has no SUT; usually longer than voice AHT" })}
              {numField("utilBoPct", "Utilisation %", { min: 0, max: 100 })}
              {numField("boShrinkPct", "Shrinkage %", { min: 0, max: 95 })}
            </>
          ) : null}
          {paramChannel === "Outbound" ? (
            <>
              <div>
                <div className="label">Capacity model<span className="forecast-muted"> · Volume Based plans; volume = dial attempts</span>{sourceMarker("ob_capacity_model")}</div>
                <select className="input" value={settings.obCapacityModel}
                  onChange={(event) => setSettings({ ...settings, obCapacityModel: event.target.value as typeof settings.obCapacityModel })}>
                  <option value="linear">Linear (workload ÷ utilisation)</option>
                  <option value="erlang">Erlang (predictive dialler, abandon-rate target)</option>
                </select>
              </div>
              {numField("obConnectRatePct", "Connect rate %", { min: 0, max: 100, hint: "share of dials answered; 100 if your volume is already connected calls" })}
              {numField("obAttemptSec", "Agent seconds per unconnected dial", { min: 0, hint: "0 for a predictive dialler; ~20 for preview dialling" })}
              {numField("utilObPct", "Utilisation % (occupancy cap)", { min: 0, max: 100 })}
              {settings.obCapacityModel === "erlang" ? (
                <>
                  {numField("obAbandonRatePct", "Max abandoned (nuisance) calls %", { step: 0.1, min: 0, max: 50, hint: "connects with no agent free within 2 s" })}
                  {numField("obHoursPerDay", "Dialling hours per day", { step: 0.25, min: 0 })}
                </>
              ) : null}
              {numField("obShrinkPct", "Shrinkage %", { min: 0, max: 95 })}
            </>
          ) : null}
        </div>
        <div id="settings-learning" style={{ marginTop: 18 }} className="forecast-section-title">
          Learning Curve & SDA
        </div>
        <p className="forecast-muted" style={{ margin: "4px 0 0", maxWidth: 820 }}>
          How productive new starters are while they ramp up. Productivity % is a share of each person&apos;s own
          contracted hours, so a part-timer at 60% gives 60% of their part-time hours. AHT uplift % means they handle
          each item that much slower, which reduces output further (output = productivity ÷ (1 + uplift)). Headcount
          is not affected, only Projected Supply. If no weekly values are set, nesting staff count at 50% and SDA at
          100%. A week beyond the last value set uses the last value.
        </p>
        <div className="grid grid-2" style={{ marginTop: 8 }}>
          <div>
            <div className="label">Nesting (OJT) Weeks{sourceMarker("nesting_weeks")}</div>
            <input
              className="input"
              type="number"
              min={0}
              step={1}
              value={settings.nestingWeeks}
              onChange={(event) => setSettings({ ...settings, nestingWeeks: Number(event.target.value) || 0 })}
            />
            {settings.nestingLoginPct.map((val, idx) => (
              <div key={`nest-login-${idx}`} style={{ marginTop: 8 }}>
                <div className="label">Week {idx + 1} productivity % of contracted hours{idx === 0 ? sourceMarker("nesting_productivity_pct") : null}</div>
                <input
                  className="input"
                  type="number"
                  step={1}
                  value={val}
                  onChange={(event) => {
                    const next = [...settings.nestingLoginPct];
                    next[idx] = Number(event.target.value) || 0;
                    setSettings({ ...settings, nestingLoginPct: next });
                  }}
                />
              </div>
            ))}
            {settings.nestingAhtPct.map((val, idx) => (
              <div key={`nest-aht-${idx}`} style={{ marginTop: 8 }}>
                <div className="label">Week {idx + 1} AHT uplift %{idx === 0 ? sourceMarker("nesting_aht_uplift_pct") : null}</div>
                <input
                  className="input"
                  type="number"
                  step={1}
                  value={val}
                  onChange={(event) => {
                    const next = [...settings.nestingAhtPct];
                    next[idx] = Number(event.target.value) || 0;
                    setSettings({ ...settings, nestingAhtPct: next });
                  }}
                />
              </div>
            ))}
          </div>
          <div>
            <div className="label">SDA (Phase 2) Weeks, after nesting{sourceMarker("sda_weeks")}</div>
            <input
              className="input"
              type="number"
              min={0}
              step={1}
              value={settings.sdaWeeks}
              onChange={(event) => setSettings({ ...settings, sdaWeeks: Number(event.target.value) || 0 })}
            />
            {settings.sdaLoginPct.map((val, idx) => (
              <div key={`sda-login-${idx}`} style={{ marginTop: 8 }}>
                <div className="label">Week {idx + 1} productivity % of contracted hours{idx === 0 ? sourceMarker("sda_productivity_pct") : null}</div>
                <input
                  className="input"
                  type="number"
                  step={1}
                  value={val}
                  onChange={(event) => {
                    const next = [...settings.sdaLoginPct];
                    next[idx] = Number(event.target.value) || 0;
                    setSettings({ ...settings, sdaLoginPct: next });
                  }}
                />
              </div>
            ))}
            {settings.sdaAhtPct.map((val, idx) => (
              <div key={`sda-aht-${idx}`} style={{ marginTop: 8 }}>
                <div className="label">Week {idx + 1} AHT uplift %{idx === 0 ? sourceMarker("sda_aht_uplift_pct") : null}</div>
                <input
                  className="input"
                  type="number"
                  step={1}
                  value={val}
                  onChange={(event) => {
                    const next = [...settings.sdaAhtPct];
                    next[idx] = Number(event.target.value) || 0;
                    setSettings({ ...settings, sdaAhtPct: next });
                  }}
                />
              </div>
            ))}
          </div>
        </div>

        <div className="grid grid-2" style={{ marginTop: 12 }}>
          <div>
            <div className="label">Throughput Train %{sourceMarker("throughput_train_pct")}</div>
            <input
              className="input"
              type="number"
              step={1}
              value={settings.throughputTrainPct}
              onChange={(event) =>
                setSettings({ ...settings, throughputTrainPct: Number(event.target.value) || 0 })
              }
            />
          </div>
          <div>
            <div className="label">Throughput Nest %{sourceMarker("throughput_nest_pct")}</div>
            <input
              className="input"
              type="number"
              step={1}
              value={settings.throughputNestPct}
              onChange={(event) =>
                setSettings({ ...settings, throughputNestPct: Number(event.target.value) || 0 })
              }
            />
          </div>
        </div>

        <div id="settings-alerts" style={{ marginTop: 18 }} className="forecast-section-title">
          Dashboard alerts
        </div>
        <p className="forecast-muted" style={{ margin: "4px 0 0" }}>
          Used by the alert bell, the Operational Dashboard (Data freshness tab) and Hiring Cadence. Saved with the Global scope they are
          the organisation default; saved for a business area, LOB or site they apply to that team&apos;s plans only.
        </p>
        <div className="grid grid-2" style={{ marginTop: 12 }}>
          <div>
            <div className="label">Hiring achievement alert below (%){sourceMarker("alert_achievement_pct")}</div>
            <input className="input" type="number" step={1} min={0} max={100} value={settings.alertAchievementPct}
              onChange={(event) => setSettings({ ...settings, alertAchievementPct: Number(event.target.value) || 0 })} />
          </div>
          <div>
            <div className="label">Shortfall alert above (FTE){sourceMarker("alert_shortfall_fte")}</div>
            <input className="input" type="number" step={0.5} min={0} value={settings.alertShortfallFte}
              onChange={(event) => setSettings({ ...settings, alertShortfallFte: Number(event.target.value) || 0 })} />
          </div>
          <div>
            <div className="label">Budget variance alert above (%){sourceMarker("alert_budget_variance_pct")}</div>
            <input className="input" type="number" step={1} min={0} value={settings.alertBudgetVariancePct}
              onChange={(event) => setSettings({ ...settings, alertBudgetVariancePct: Number(event.target.value) || 0 })} />
          </div>
          <div>
            <div className="label">Upload is stale after (days){sourceMarker("alert_stale_days")}</div>
            <input className="input" type="number" step={1} min={1} value={settings.alertStaleDays}
              onChange={(event) => setSettings({ ...settings, alertStaleDays: Number(event.target.value) || 14 })} />
          </div>
        </div>
        <div id="settings-dq" style={{ marginTop: 18 }} className="forecast-section-title">
          Data-quality checks
        </div>
        <p className="forecast-muted" style={{ marginTop: 4 }}>
          Applied to every upload, API push and scheduled feed. Blocking problems (missing columns, unreadable or negative values, duplicate
          rows, dates out of range) reject the load; these thresholds decide when a load is saved with a warning instead.
        </p>
        <div className="grid grid-2" style={{ marginTop: 12 }}>
          <div>
            <div className="label">Outlier: robust z-score above{sourceMarker("dq_outlier_z")}</div>
            <input className="input" type="number" step={0.5} min={0} value={settings.dqOutlierZ}
              onChange={(event) => setSettings({ ...settings, dqOutlierZ: Number(event.target.value) || 0 })} />
          </div>
          <div>
            <div className="label">Outlier: change vs history above (%){sourceMarker("dq_outlier_pct")}</div>
            <input className="input" type="number" step={5} min={0} value={settings.dqOutlierPct}
              onChange={(event) => setSettings({ ...settings, dqOutlierPct: Number(event.target.value) || 0 })} />
          </div>
          <div>
            <div className="label">Actuals are stale after (days){sourceMarker("dq_stale_days_actual")}</div>
            <input className="input" type="number" step={1} min={0} value={settings.dqStaleDaysActual}
              onChange={(event) => setSettings({ ...settings, dqStaleDaysActual: Number(event.target.value) || 0 })} />
          </div>
          <div>
            <div className="label">Forecast is stale when it ended more than (days) ago{sourceMarker("dq_stale_days_forecast")}</div>
            <input className="input" type="number" step={1} min={0} value={settings.dqStaleDaysForecast}
              onChange={(event) => setSettings({ ...settings, dqStaleDaysForecast: Number(event.target.value) || 0 })} />
          </div>
          <div>
            <div className="label">Totals must reconcile within (%){sourceMarker("dq_reconcile_tolerance_pct")}</div>
            <input className="input" type="number" step={0.5} min={0} value={settings.dqReconcileTolerancePct}
              onChange={(event) => setSettings({ ...settings, dqReconcileTolerancePct: Number(event.target.value) || 0 })} />
          </div>
          <div>
            <div className="label">Reject dates more than (years) ahead{sourceMarker("dq_max_years_ahead")}</div>
            <input className="input" type="number" step={1} min={0} value={settings.dqMaxYearsAhead}
              onChange={(event) => setSettings({ ...settings, dqMaxYearsAhead: Number(event.target.value) || 0 })} />
          </div>
          {scopeMode === "global" ? (
            <div>
              <div className="label">Date order of uploads{sourceMarker("upload_date_order")}</div>
              <select className="input" value={settings.uploadDateOrder} aria-describedby="upload-date-order-note"
                onChange={(event) => setSettings({ ...settings, uploadDateOrder: event.target.value as typeof settings.uploadDateOrder })}>
                <option value="dmy">Day/month (03/04/2027 = 3 April)</option>
                <option value="mdy">Month/day (03/04/2027 = 4 March)</option>
              </select>
              <div id="upload-date-order-note" className="forecast-muted" style={{ fontSize: 12 }}>
                Organisation-wide. Used only for files whose dates all fit both orders; a file with a date such as 13/04 or 04/13 is read in its own order.
              </div>
            </div>
          ) : null}
        </div>
        <div id="settings-supply" style={{ marginTop: 18 }} className="forecast-section-title">
          Supply Planning Defaults
        </div>
        <div className="grid grid-2" style={{ marginTop: 12 }}>
          <div>
            <div className="label">Planned attrition (annualised %){sourceMarker("planned_attrition_annual_pct")}</div>
            <input
              className="input"
              type="number"
              step={0.5}
              min={0}
              value={settings.plannedAttritionAnnualPct}
              onChange={(event) => setSettings({ ...settings, plannedAttritionAnnualPct: Number(event.target.value) || 0 })}
            />
          </div>
          <div>
            <div className="label">Agents per team leader{sourceMarker("tl_agent_ratio")}</div>
            <input
              className="input"
              type="number"
              step={1}
              min={0}
              value={settings.tlAgentRatio}
              onChange={(event) => setSettings({ ...settings, tlAgentRatio: Number(event.target.value) || 0 })}
            />
          </div>
          <div style={{ gridColumn: "1 / -1" }}>
            <label className="label" htmlFor="role-mapping">Role mapping{sourceMarker("role_mapping")}</label>
            <textarea
              id="role-mapping"
              className="input"
              rows={4}
              placeholder={"Case Manager = agent\nTeam Coach = team leader\nQuality Analyst = support"}
              value={settings.roleMapping}
              onChange={(event) => setSettings({ ...settings, roleMapping: event.target.value })}
              aria-describedby="role-mapping-help"
            />
            <p id="role-mapping-help" className="forecast-muted">
              How roster roles are counted, one per line: role = agent, SME, team leader or support. Roles not listed are read by
              their words: team leader, team lead, TL or supervisor is a team leader; SME or subject matter expert is an SME;
              trainer, QA, quality, HR, WFM, AVP, VP or director is support (counted as Support HC, not supply); anything else,
              including a bare &quot;manager&quot;, is an agent.
              {parseRoleMapping(settings.roleMapping).errors.length
                ? ` Not read: ${parseRoleMapping(settings.roleMapping).errors.slice(0, 3).join(", ")} (write "role = class").`
                : ""}
            </p>
          </div>
          <div>
            <div className="label">Working days per week (voice/chat){sourceMarker("workdays_per_week")}</div>
            <input
              className="input"
              type="number"
              step={1}
              min={0}
              value={settings.workdaysPerWeek}
              onChange={(event) => setSettings({ ...settings, workdaysPerWeek: Number(event.target.value) || 0 })}
            />
          </div>
          <div>
            <div className="label">Open hours per day{sourceMarker("open_hours_per_day")}</div>
            <input
              className="input"
              type="number"
              step={0.5}
              min={0}
              value={settings.openHoursPerDay}
              onChange={(event) => setSettings({ ...settings, openHoursPerDay: Number(event.target.value) || 0 })}
            />
          </div>
          <div>
            <div className="label">Default AHT (sec) <span className="forecast-muted">· Voice/Chat/Outbound; Back Office uses its own SUT</span>{sourceMarker("default_aht_sec")}</div>
            <input
              className="input"
              type="number"
              step={1}
              min={0}
              value={settings.defaultAhtSec}
              onChange={(event) => setSettings({ ...settings, defaultAhtSec: Number(event.target.value) || 0 })}
            />
          </div>
        </div>

        <SupplyModelSettings
          value={supply}
          onChange={setSupply}
          scopePayload={scopePayload}
          workdaysPerWeek={paramChannel === "Back Office" ? settings.boWorkdaysPerWeek : settings.workdaysPerWeek}
          readOnly={Boolean(me) && !canSaveScope}
          marker={sourceMarker}
        />

        <div id="settings-rebalancing" style={{ marginTop: 18 }} className="forecast-section-title">
          Cross-Skill Rebalancing Policy
        </div>
        <div className="grid grid-2" style={{ marginTop: 8 }}>
          <div>
            <div className="label">Cross-skill Efficiency %{sourceMarker("cross_skill_efficiency_pct")}</div>
            <input
              className="input"
              type="number"
              min={0}
              max={100}
              step={1}
              value={settings.crossSkillEfficiencyPct}
              onChange={(event) =>
                setSettings({
                  ...settings,
                  crossSkillEfficiencyPct: Number(event.target.value) || 0
                })
              }
            />
          </div>
          <div>
            <div className="label">Max Lend % (donor cap){sourceMarker("max_lend_pct")}</div>
            <input
              className="input"
              type="number"
              min={0}
              max={100}
              step={1}
              value={settings.maxLendPct}
              onChange={(event) =>
                setSettings({
                  ...settings,
                  maxLendPct: Number(event.target.value) || 0
                })
              }
            />
          </div>
        </div>
        <div style={{ marginTop: 12 }}>
          <div className="label">Lock Critical Teams{sourceMarker("lock_critical_teams")}</div>
          <MultiSelect
            options={lockCriticalTeamOptions}
            values={settings.lockCriticalTeams}
            onChange={(next) =>
              setSettings({
                ...settings,
                lockCriticalTeams: next
              })
            }
            placeholder="Select critical teams"
          />
        </div>
        <div style={{ marginTop: 12, maxWidth: 360 }}>
          <label className="label" htmlFor="cross-skill-group">Cross-skill group{sourceMarker("cross_skill_group")}</label>
          <input
            id="cross-skill-group"
            className="input"
            type="text"
            maxLength={60}
            placeholder="Blank = same LOB / channel"
            aria-describedby="cross-skill-group-hint"
            value={settings.crossSkillGroup}
            onChange={(event) => setSettings({ ...settings, crossSkillGroup: event.target.value })}
          />
          <div id="cross-skill-group-hint" className="forecast-muted" style={{ fontSize: 12, marginTop: 4 }}>
            Teams with the same group can lend people to each other in the business-area optimiser.
          </div>
        </div>

        <div className="settings-savebar">
          <button
            type="button"
            className="btn btn-primary"
            onClick={saveSettings}
            disabled={Boolean(me) && !canSaveScope}
            title={me && !canSaveScope ? "You can view these settings but not change them." : undefined}
          >
            Save Settings
          </button>
          {me && !canSaveScope ? (
            <span className="forecast-muted settings-readonly-note" role="note">
              {scopeMode === "hier"
                ? `Read only: changing settings for ${scope.businessArea || "this business area"} needs planner rights there.`
                : TENANT_ADMIN_NOTE}
            </span>
          ) : null}
          {settingsMessage ? <span className="forecast-muted">{settingsMessage}</span> : null}
        </div>
      </section>

      {!embedded ? (
        <section id="settings-cost" className="section gauravi settings-block" aria-labelledby="settings-cost-title">
          <h2 id="settings-cost-title">Cost</h2>
          <CostSettings />
        </section>
      ) : null}

      {!embedded ? (
        <section id="settings-deflection" className="section gauravi settings-block" aria-labelledby="settings-deflection-title">
          <h2 id="settings-deflection-title">Automation &amp; deflection</h2>
          <DeflectionSettings />
        </section>
      ) : null}

      <section id="settings-uploads" className="section gauravi settings-block">
        <h2>Data uploads</h2>
        <DataUploads scopeMode={scopeMode} scope={scope} scopePayload={scopePayload} />
      </section>

      <section id="settings-dimensions" className="section gauravi settings-block">
        <h2>Plan dimensions</h2>
        <DimensionSettings />
      </section>

      {!embedded ? (<>
      <section id="settings-notifications" className="section gauravi settings-block">
        <h2>My notifications</h2>
        <NotificationPrefs />
      </section>
      </>) : null}

      {saveUploadModalOpen ? (
        <Modal onClose={() => { setSaveUploadModalOpen(false); setSaveUploadPending(null); }} className="ws-modal ws-modal-sm">
          <div className="ws-modal-header" style={{ background: "#2f3747", color: "white" }}>
            <h3>Save Upload</h3>
            <button
              type="button"
              className="btn btn-light closeOptions"
              aria-label="Close"
              onClick={() => {
                setSaveUploadModalOpen(false);
                setSaveUploadPending(null);
              }}
            >
              <svg width="16" height="16" viewBox="0 0 16 16">
                <line x1="2" y1="2" x2="14" y2="14" stroke="white" strokeWidth="2"/>
                <line x1="14" y1="2" x2="2" y2="14" stroke="white" strokeWidth="2"/>
              </svg>
            </button>
          </div>
          <div className="ws-modal-body">
            <p style={{ margin: 0 }}>
              Save upload for scope <strong>{saveUploadScopeLabel}</strong>: replace existing rows for matching
              date/interval, or append this upload on top?
            </p>
          </div>
          <div className="ws-modal-footer">
            <button type="button" className="btn btn-primary" onClick={() => void handleSaveUploadChoice("replace")}>
              Replace Existing
            </button>
            <button type="button" className="btn btn-light" onClick={() => void handleSaveUploadChoice("append")}>
              Append to Existing
            </button>
            <button
              type="button"
              className="btn btn-light"
              data-autofocus
              onClick={() => {
                setSaveUploadModalOpen(false);
                setSaveUploadPending(null);
              }}
            >
              Cancel
            </button>
          </div>
        </Modal>
      ) : null}
      </div>
    </div>
  );
}

function UploadCard({
  title,
  state,
  onFile,
  onSave,
  onTemplate
}: {
  title: string;
  state: UploadState;
  onFile: (file?: File | null) => void;
  onSave: () => void;
  onTemplate: () => void;
}) {
  return (
    <div className="section" style={{ marginTop: 16 }}>
      <h2>{title}</h2>
      <div className="upload-box">
        <input type="file" accept=".csv,.xlsx,.xls" onChange={(event) => { const file = event.currentTarget; onFile(event.target.files?.[0]); file.value = ""; }} />
        <div style={{ display: "flex", gap: 8 }}>
          <button type="button" className="btn btn-primary" onClick={onSave}>
            Save
          </button>
          <button type="button" className="btn btn-outline" onClick={onTemplate}>
            Download Template
          </button>
        </div>
      </div>
      {state.message ? <div className="forecast-muted" style={{ marginTop: 8 }}>{state.message}</div> : null}
      <DataTable data={state.rows} maxRows={10} />
    </div>
  );
}

async function parseFile(file: File): Promise<Record<string, any>[]> {
  const ext = file.name.split(".").pop()?.toLowerCase();
  if (ext === "xlsx" || ext === "xls") {
    return parseExcelFile(file);
  }
  const text = await file.text();
  return parseCsv(text);
}

function parseCsv(text: string): Record<string, any>[] {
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
  const headers = rows[0].map((h) => h.trim());
  return rows.slice(1).map((values) => {
    const rowObj: Record<string, any> = {};
    headers.forEach((header, idx) => {
      rowObj[header] = (values[idx] ?? "").trim();
    });
    return rowObj;
  });
}
