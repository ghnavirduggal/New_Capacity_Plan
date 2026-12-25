"use client";

import DataUploads from "./DataUploads";
import CostSettings from "./CostSettings";
import DeflectionSettings from "./DeflectionSettings";
import DeskSuggestion from "./DeskSuggestion";
import DimensionSettings from "./DimensionSettings";
import OpeningHours from "./OpeningHours";
import WeekStart from "./WeekStart";
import SupplyModelSettings, { pickSupply, supplyPayload, type SupplyValues } from "./SupplyModelSettings";
import NotificationPrefs from "./NotificationPrefs";

import { useEffect, useMemo, useState, useRef, type ReactNode } from "react";
import { boundsFor, rangeProblem, type Bounds, type SettingRule } from "../../lib/settings-range";
import { openingProblem, type OpeningTable } from "../../lib/opening-hours";
import { pct2, settingChanged, settingsSaveBody, settingsScope, stillReset, toPctInput } from "../../lib/settings-payload";
import { useGlobalLoader } from "../_components/GlobalLoader";
import MultiSelect from "../_components/MultiSelect";
import NumberBox from "../_components/NumberBox";
import { useToast } from "../_components/ToastProvider";
import { apiGet, apiPost } from "../../lib/api";
import { addDaysIso, isoDateLabel, localIsoDate, weekNameOf, weekShift } from "../../lib/dates";
import { TENANT_ADMIN_NOTE, useMe } from "../../lib/me";
import { formatRoleMapping, parseRoleMapping } from "../../lib/roster-rules";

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
  plannedAttritionAnnualPct: number | null;     // blank: the uploaded history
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
  openingHours: OpeningTable | null;
  peoplePerDesk: number;
  defaultAhtSec: number;
  throughputNestPct: number;
  crossSkillEfficiencyPct: number;
  maxLendPct: number;
  lockCriticalTeams: string[];
  crossSkillGroup: string;
  roleMapping: string;
};

const DEFAULT_SCOPE: ScopeState = {
  location: "",
  businessArea: "",
  subBusinessArea: "",
  channel: "Voice",
  site: ""
};

const DEFAULT_SETTINGS: SettingsState = {
  intervalMinutes: 30,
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
  plannedAttritionAnnualPct: null,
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
  openingHours: null,
  peoplePerDesk: 1,
  defaultAhtSec: 300,
  throughputNestPct: 100,
  crossSkillEfficiencyPct: 85,
  maxLendPct: 60,
  lockCriticalTeams: [],
  crossSkillGroup: "",
  roleMapping: ""
};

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

const MAX_WEEKS = 52;        // nesting and SDA, as the API allows

/** One value per week, as the plans read a shorter list: its last value goes on, and ``fallback``
 * where there is none (nesting counts at 50% when nothing is set). */
function ensureLength(values: number[], length: number, fallback: number) {
  const next = [...values];
  while (next.length < length) next.push(next[next.length - 1] ?? fallback);
  return next.slice(0, length);
}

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
  peoplePerDesk: "people_per_desk",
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

export default function SettingsClient() {
  const { setLoading } = useGlobalLoader();
  const { notify } = useToast();
  const [scopeMode, setScopeMode] = useState<ScopeMode>("global");
  const { me, isTenantAdmin, canPlanIn } = useMe();
  const [paramChannelPick, setParamChannelPick] = useState<string>("Voice");
  const [scope, setScope] = useState<ScopeState>(DEFAULT_SCOPE);
  const [options, setOptions] = useState<HeadcountOptions>({
    businessAreas: [],
    subBusinessAreas: [],
    locations: [],
    sites: [],
    channels: ["Voice", "Back Office", "Outbound", "Blended", "Chat", "MessageUs"]
  });
  const [settings, setSettings] = useState<SettingsState>(DEFAULT_SETTINGS);
  const [supply, setSupply] = useState<SupplyValues>({});
  const [criticalTeamOptions, setCriticalTeamOptions] = useState<SelectOption[]>([]);
  const [settingsMessage, setSettingsMessage] = useState("");
  // Save works only on figures loaded for the scope on screen (B13-30).
  const [settingsLoad, setSettingsLoad] = useState<"loading" | "ready" | "failed">("loading");
  const settingsRun = useRef(0);        // only the latest load may fill the form
  const criticalTeamsRun = useRef(0);
  const [headcountSaves, setHeadcountSaves] = useState(0);

  // People & access and Feeds & API keys moved to the Admin page: old links still arrive.
  useEffect(() => {
    const moved: Record<string, string> = {
      "#settings-people": "#admin-people", "#settings-feeds-section": "#admin-feeds",
      "#settings-feeds": "#settings-feeds", "#settings-keys": "#settings-keys"
    };
    const to = moved[window.location.hash];
    if (to) window.location.replace(`/admin${to}`);
  }, []);

  // Global and location settings are organisation-wide (tenant admins only); hierarchy
  // settings need planner rights in that business area.
  const canSaveScope = scopeMode === "hier" ? canPlanIn(scope.businessArea) : isTenantAdmin;

  const scopePayload = useMemo(() => settingsScope(scopeMode, scope), [scopeMode, scope]);

  // The day each business area's week starts on (null until read); areas not listed start on Monday.
  const [weekStarts, setWeekStarts] = useState<Record<string, number> | null>(null);
  const loadWeekStarts = async () => {
    const res = await apiGet<{ week_starts?: Record<string, number> }>("/api/forecast/week-start");
    setWeekStarts(Object.fromEntries(Object.entries(res.week_starts ?? {}).map(([ba, day]) => [ba.trim().toLowerCase(), day])));
  };
  useEffect(() => {
    loadWeekStarts().catch(() => notify("error", "Could not load the week starts. Refresh to try again."));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const weekArea = scopeMode === "hier" ? scope.businessArea.trim() : "";
  const weekDay = weekStarts && (weekStarts[weekArea.toLowerCase()] ?? 0);
  // This week, by its stored name (a Monday), from the user's own calendar.
  const thisWeek = () => weekNameOf(localIsoDate(), weekShift(weekDay));

  useEffect(() => {
    setSettings((prev) => {
      return {
        ...prev,
        nestingLoginPct: ensureLength(prev.nestingLoginPct, prev.nestingWeeks, 50),
        nestingAhtPct: ensureLength(prev.nestingAhtPct, prev.nestingWeeks, 0),
        sdaLoginPct: ensureLength(prev.sdaLoginPct, prev.sdaWeeks, 100),
        sdaAhtPct: ensureLength(prev.sdaAhtPct, prev.sdaWeeks, 0)
      };
    });
  }, [settings.nestingWeeks, settings.sdaWeeks]);

  // The pickers: reloaded after a headcount upload too (B13-11). Only the fields of the scope on
  // screen narrow the lists: one picked under another scope hid sites or countries (B13-29).
  useEffect(() => {
    let active = true;
    const ba = scopeMode === "hier" ? scope.businessArea : "";
    const query = new URLSearchParams();
    if (ba) query.set("ba", ba);
    if (ba && scope.subBusinessArea) query.set("sba", scope.subBusinessArea);
    apiGet<{ business_areas?: string[]; sub_business_areas?: string[]; locations?: string[]; sites?: string[]; channels?: string[] }>(
      `/api/forecast/headcount/options${query.toString() ? `?${query.toString()}` : ""}`)
      .then((res) => {
        if (!active) return;
        setOptions((prev) => ({
          businessAreas: res.business_areas ?? prev.businessAreas,
          subBusinessAreas: res.sub_business_areas ?? (ba ? [] : prev.subBusinessAreas),
          locations: res.locations ?? prev.locations,
          sites: res.sites ?? (ba ? [] : prev.sites),
          channels: res.channels ?? prev.channels
        }));
      })
      .catch(() => undefined);
    return () => { active = false; };
  }, [scopeMode, scope.businessArea, scope.subBusinessArea, headcountSaves]);

  useEffect(() => {
    setSettingsMessage("");       // it was about the scope just left
    if ((scopeMode === "location" && !scope.location.trim())
        || (scopeMode === "hier" && (!scope.businessArea.trim() || !scope.subBusinessArea.trim()))) {
      settingsRun.current += 1;   // drop the reply of a load still in progress
      setSettingsLoad("loading");
      setLoading(false);
      return;
    }
    void loadSettings();
    void loadCriticalTeamOptions();
  }, [scopeMode, scope.location, scope.businessArea, scope.subBusinessArea, scope.channel, scope.site]);

  useEffect(() => {
    setScope((prev) => {
      if (!options.channels.length) return prev;
      if (options.channels.includes(prev.channel)) return prev;
      return { ...prev, channel: options.channels[0] };
    });
  }, [options.channels]);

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

  const loadSettings = async () => {
    const run = ++settingsRun.current;
    setSettingsLoad("loading");
    setSettingsMessage("");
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
      if (run !== settingsRun.current) return;
      baselinePendingRef.current = true;
      setOwnSettings(res.own || {});
      setSettingSource(res.source || {});
      setResetKeys([]);
      applySettings(res.settings || {});
      setSettingsLoad("ready");
    } catch (error: any) {
      if (run !== settingsRun.current) return;
      // Do NOT reset the form to defaults on a failed read — a subsequent Save
      // would then overwrite the real saved settings. Flag it and block Save.
      setSettingsLoad("failed");
      setSettingsMessage("Could not load saved settings — saving is off until they load, so that they are not overwritten.");
      notify("error", error?.message || "Could not load saved settings.");
    } finally {
      if (run === settingsRun.current) setLoading(false);
    }
  };

  const loadCriticalTeamOptions = async () => {
    const run = ++criticalTeamsRun.current;
    try {
      const query = new URLSearchParams();
      if (scopeMode === "hier" && scope.businessArea.trim()) query.set("ba", scope.businessArea.trim());
      const res = await apiGet<{ options?: string[] }>(
        `/api/forecast/settings/critical-team-options${query.toString() ? `?${query.toString()}` : ""}`
      );
      if (run !== criticalTeamsRun.current) return;
      const next = (res.options ?? [])
        .map((value) => String(value || "").trim())
        .filter((value) => value.length > 0)
        .map((value) => ({ label: value, value }));
      setCriticalTeamOptions(next);
    } catch {
      if (run === criticalTeamsRun.current) setCriticalTeamOptions([]);
    }
  };

  const applySettings = (data: Record<string, any>) => {
    const nestingWeeks = Number(data.nesting_weeks ?? data.default_nesting_weeks ?? DEFAULT_SETTINGS.nestingWeeks) || 0;
    const sdaWeeks = Number(data.sda_weeks ?? data.default_sda_weeks ?? DEFAULT_SETTINGS.sdaWeeks) || 0;
    const nestingLogin = ensureLength(toNumberList(data.nesting_productivity_pct), nestingWeeks, 50);
    const nestingAht = ensureLength(toNumberList(data.nesting_aht_uplift_pct), nestingWeeks, 0);
    const sdaLogin = ensureLength(toNumberList(data.sda_productivity_pct), sdaWeeks, 100);
    const sdaAht = ensureLength(toNumberList(data.sda_aht_uplift_pct), sdaWeeks, 0);
    setSupply(pickSupply(data));

    setSettings({
      intervalMinutes: Number(data.interval_minutes ?? DEFAULT_SETTINGS.intervalMinutes),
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
      plannedAttritionAnnualPct: data.planned_attrition_annual_pct == null ? null : Number(data.planned_attrition_annual_pct),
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
      openingHours: data.opening_hours && typeof data.opening_hours === "object" ? data.opening_hours : null,
      peoplePerDesk: Number(data.people_per_desk ?? DEFAULT_SETTINGS.peoplePerDesk),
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
      opening_hours: settings.openingHours,
      people_per_desk: settings.peoplePerDesk,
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
  const lastPayloadRef = useRef<Record<string, unknown> | null>(null);
  const baselinePendingRef = useRef(false);
  const [ownSettings, setOwnSettings] = useState<Record<string, unknown>>({});
  const [settingSource, setSettingSource] = useState<Record<string, string>>({});
  const [resetKeys, setResetKeys] = useState<string[]>([]);
  useEffect(() => {
    const payload = buildPayload(settings, supply);
    const before = lastPayloadRef.current;
    lastPayloadRef.current = payload;
    if (baselinePendingRef.current) {
      baselinePendingRef.current = false;
      loadedPayloadRef.current = payload;
    } else {
      // A value typed after "Use inherited" replaces the reset (B13-28).
      setResetKeys((prev) => stillReset(prev, payload, before));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settings, supply]);

  const shownBoundsRef = useRef<Record<string, { label: string } & Bounds>>({});
  const [settingRules, setSettingRules] = useState<Record<string, SettingRule>>({});
  useEffect(() => {
    apiGet<{ rules?: Record<string, SettingRule> }>("/api/forecast/settings/rules")
      .then((r) => setSettingRules(r.rules ?? {}))
      .catch(() => undefined);   // the fields' own limits apply until the rules load
  }, []);
  const roleErrors = parseRoleMapping(settings.roleMapping).errors;
  const saveSettings = async () => {
    if (!validateScope()) return;
    if (settingsLoad !== "ready") {
      notify("error", settingsLoad === "failed"
        ? "Settings failed to load for this scope — use Try again next to Save first, so that saved values are not overwritten."
        : "The settings for this scope are still loading. Try again in a moment.");
      return;
    }
    // Only what changed here, with its consistency group; null for a field reset to its
    // inherited value (RC6-1: a team save used to copy every Global value into the team).
    const payload = settingsSaveBody(buildPayload(settings, supply), loadedPayloadRef.current, resetKeys);
    // A value saved before today's ranges is shown with its range and never stops another change.
    const isNew = (api: string) => settingChanged(api, payload, loadedPayloadRef.current);
    for (const [key, b] of Object.entries(shownBoundsRef.current)) {
      if (FIELD_SETTING[key] && !isNew(FIELD_SETTING[key])) continue;
      const problem = rangeProblem((settings as Record<string, unknown>)[key], b.label, b.min, b.max, b);
      if (problem) {
        notify("error", problem);
        return;
      }
    }
    // A role-mapping line that cannot be read is never dropped or saved as "no mapping" (review on #122).
    const hoursProblem = isNew("opening_hours") ? openingProblem(settings.openingHours) : "";
    if (hoursProblem) {
      notify("error", hoursProblem);
      return;
    }
    if (roleErrors.length) {
      notify("error", `Not saved: Role mapping ${roleErrors.slice(0, 3).join(", ")} cannot be read. Write "role = agent", "role = SME", "role = team leader" or "role = support".`);
      return;
    }
    for (const [label, model, patience, abandon] of [
      ["Voice", settings.voiceQueueModel, settings.voicePatienceSec, settings.voiceMaxAbandonPct],
      ["Chat", settings.chatQueueModel, settings.chatPatienceSec, settings.chatMaxAbandonPct]
    ] as const) {
      const ch = label.toLowerCase();
      if (!["queue_model", "patience_sec", "max_abandon_rate"].some((k) => isNew(`${k}_${ch}`))) continue;
      if (model === "erlang_a" && !(patience > 0)) {
        notify("error", `${label} uses Erlang A: mean customer patience must be more than 0 seconds.`);
        return;
      }
      if (abandon < 0 || abandon >= 100) {
        notify("error", `${label} max abandon % must be between 0 and 100 (0 = no target).`);
        return;
      }
    }
    if (!Object.keys(payload).length) {
      notify("warning", "Nothing to save: no setting was changed.");
      return;
    }

    const effectiveDate = thisWeek();
    const run = settingsRun.current;   // moves on when the scope changes while saving
    setLoading(true);
    try {
      await apiPost("/api/forecast/settings", {
        scope: scopePayload,
        settings: payload,
        effective_date: effectiveDate
      });
      notify("success", "Settings saved.");
      if (run !== settingsRun.current) return;
      await loadSettings();   // refresh what this scope sets itself (RC6-1), under the loading overlay
      setSettingsMessage((m) => m || "Settings saved.");
    } catch (error: any) {
      if (run === settingsRun.current) setSettingsMessage("Save failed.");
      notify("error", error?.message || "Save failed.");
    } finally {
      if (run === settingsRun.current) setLoading(false);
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
        <NumberBox className="input" step={opts.step ?? 1} min={b.min} max={b.max}
          value={settings[key] as number}
          aria-invalid={problem ? true : undefined} title={problem ?? undefined}
          onValue={(n) => setSettings({ ...settings, [key]: n })} />
        {problem ? <div className="field-problem" role="note">{problem}</div> : null}
      </div>
    );
  };

  // One input per nesting or SDA week; the source marker shows on the first.
  const weekInputs = (field: "nestingLoginPct" | "nestingAhtPct" | "sdaLoginPct" | "sdaAhtPct", caption: string, marker: ReactNode) =>
    settings[field].map((val, idx) => (
      <div key={`${field}-${idx}`} style={{ marginTop: 8 }}>
        <div className="label">Week {idx + 1} {caption}{idx === 0 ? marker : null}</div>
        <NumberBox
          className="input"
          step={1}
          value={val}
          onValue={(n) => setSettings({ ...settings, [field]: settings[field].map((v, i) => (i === idx ? n : v)) })}
        />
      </div>
    ));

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
              <NumberBox id={`patience-${ch}`} className="input" min={1} step={5} value={settings[k.patience]}
                aria-describedby={tipId} aria-invalid={!(settings[k.patience] > 0)}
                onValue={(n) => setSettings({ ...settings, [k.patience]: n })} />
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
    <div className="settings-layout">
        <nav className="settings-nav" aria-label="Settings sections">
          {SETTINGS_NAV.map(([id, label]) => (
            <a key={id} href={`#${id}`} className="settings-nav-link">{label}</a>
          ))}
        </nav>
      <div className="settings-main">
      <section id="settings-scope" className="section gauravi settings-block">
        <h2>Scope and effective date</h2>
        <div className="grid grid-2">
          <label className="label">
            <input
              type="radio"
              name="scope"
              checked={scopeMode === "global"}
              onChange={() => setScopeMode("global")}
            />{" "}
            Global
          </label>
          <label className="label">
            <input
              type="radio"
              name="scope"
              checked={scopeMode === "location"}
              onChange={() => setScopeMode("location")}
            />{" "}
            Location (Country)
          </label>
          <label className="label">
            <input
              type="radio"
              name="scope"
              checked={scopeMode === "hier"}
              onChange={() => setScopeMode("hier")}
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
                onChange={(event) => setScope({ ...scope, subBusinessArea: event.target.value, site: "" })}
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

        {weekArea ? <WeekStart businessArea={weekArea} day={weekDay} canSave={canPlanIn(weekArea)} onSaved={loadWeekStarts} /> : null}

        <div className="forecast-muted" style={{ marginTop: 12 }}>
          {scopeNote} Settings changes apply from {isoDateLabel(addDaysIso(thisWeek(), weekShift(weekDay)))}, the start of this week.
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
              {numField("boWorkdaysPerWeek", "Working days per week", { min: 1, max: 7, hint: "counted from Monday: 6 = Monday to Saturday" })}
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
            <NumberBox
              className="input"
              min={0}
              step={1}
              value={settings.nestingWeeks}
              max={MAX_WEEKS} onLeave
              onValue={(n) => setSettings({ ...settings, nestingWeeks: Math.min(Math.max(Math.trunc(n), 0), MAX_WEEKS) })}
            />
            {weekInputs("nestingLoginPct", "productivity % of contracted hours", sourceMarker("nesting_productivity_pct"))}
            {weekInputs("nestingAhtPct", "AHT uplift %", sourceMarker("nesting_aht_uplift_pct"))}
          </div>
          <div>
            <div className="label">SDA (Phase 2) Weeks, after nesting{sourceMarker("sda_weeks")}</div>
            <NumberBox
              className="input"
              min={0}
              step={1}
              value={settings.sdaWeeks}
              max={MAX_WEEKS} onLeave
              onValue={(n) => setSettings({ ...settings, sdaWeeks: Math.min(Math.max(Math.trunc(n), 0), MAX_WEEKS) })}
            />
            {weekInputs("sdaLoginPct", "productivity % of contracted hours", sourceMarker("sda_productivity_pct"))}
            {weekInputs("sdaAhtPct", "AHT uplift %", sourceMarker("sda_aht_uplift_pct"))}
          </div>
        </div>

        <div className="grid grid-2" style={{ marginTop: 12 }}>
          <div>
            <div className="label">Throughput Train %{sourceMarker("throughput_train_pct")}</div>
            <NumberBox
              className="input"
              step={1}
              value={settings.throughputTrainPct}
              onValue={(n) => setSettings({ ...settings, throughputTrainPct: n })}
            />
          </div>
          <div>
            <div className="label">Throughput Nest %{sourceMarker("throughput_nest_pct")}</div>
            <NumberBox
              className="input"
              step={1}
              value={settings.throughputNestPct}
              onValue={(n) => setSettings({ ...settings, throughputNestPct: n })}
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
            <NumberBox className="input" step={1} min={0} max={100} value={settings.alertAchievementPct}
              onValue={(n) => setSettings({ ...settings, alertAchievementPct: n })} />
          </div>
          <div>
            <div className="label">Shortfall alert above (FTE){sourceMarker("alert_shortfall_fte")}</div>
            <NumberBox className="input" step={0.5} min={0} value={settings.alertShortfallFte}
              onValue={(n) => setSettings({ ...settings, alertShortfallFte: n })} />
          </div>
          <div>
            <div className="label">Budget variance alert above (%){sourceMarker("alert_budget_variance_pct")}</div>
            <NumberBox className="input" step={1} min={0} value={settings.alertBudgetVariancePct}
              onValue={(n) => setSettings({ ...settings, alertBudgetVariancePct: n })} />
          </div>
          <div>
            <div className="label">Upload is stale after (days){sourceMarker("alert_stale_days")}</div>
            <NumberBox className="input" step={1} min={1} value={settings.alertStaleDays}
              onValue={(n) => setSettings({ ...settings, alertStaleDays: n })} />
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
            <NumberBox className="input" step={0.5} min={0} value={settings.dqOutlierZ}
              onValue={(n) => setSettings({ ...settings, dqOutlierZ: n })} />
          </div>
          <div>
            <div className="label">Outlier: change vs history above (%){sourceMarker("dq_outlier_pct")}</div>
            <NumberBox className="input" step={5} min={0} value={settings.dqOutlierPct}
              onValue={(n) => setSettings({ ...settings, dqOutlierPct: n })} />
          </div>
          <div>
            <div className="label">Actuals are stale after (days){sourceMarker("dq_stale_days_actual")}</div>
            <NumberBox className="input" step={1} min={0} value={settings.dqStaleDaysActual}
              onValue={(n) => setSettings({ ...settings, dqStaleDaysActual: n })} />
          </div>
          <div>
            <div className="label">Forecast is stale when it ended more than (days) ago{sourceMarker("dq_stale_days_forecast")}</div>
            <NumberBox className="input" step={1} min={0} value={settings.dqStaleDaysForecast}
              onValue={(n) => setSettings({ ...settings, dqStaleDaysForecast: n })} />
          </div>
          <div>
            <div className="label">Totals must reconcile within (%){sourceMarker("dq_reconcile_tolerance_pct")}</div>
            <NumberBox className="input" step={0.5} min={0} value={settings.dqReconcileTolerancePct}
              onValue={(n) => setSettings({ ...settings, dqReconcileTolerancePct: n })} />
          </div>
          <div>
            <div className="label">Reject dates more than (years) ahead{sourceMarker("dq_max_years_ahead")}</div>
            <NumberBox className="input" step={1} min={0} value={settings.dqMaxYearsAhead}
              onValue={(n) => setSettings({ ...settings, dqMaxYearsAhead: n })} />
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
            <label className="label" htmlFor="set-attrition">
              Planned attrition (annualised %)<span className="forecast-muted"> · blank = your uploaded history, 0 = no leavers</span>
              {sourceMarker("planned_attrition_annual_pct")}
            </label>
            <input id="set-attrition" className="input" type="number" step={0.5} min={0} placeholder="history"
              value={settings.plannedAttritionAnnualPct ?? ""}
              onChange={(event) => setSettings({ ...settings,
                plannedAttritionAnnualPct: event.target.value === "" ? null : Number(event.target.value) })} />
          </div>
          <div>
            <div className="label">Agents per team leader{sourceMarker("tl_agent_ratio")}</div>
            <NumberBox
              className="input"
              step={1}
              min={0}
              value={settings.tlAgentRatio}
              onValue={(n) => setSettings({ ...settings, tlAgentRatio: n })}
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
              {roleErrors.length
                ? ` Not read: ${roleErrors.slice(0, 3).join(", ")} (write "role = class").`
                : ""}
            </p>
          </div>
          <div>
            <div className="label">Working days per week, from Monday <span className="forecast-muted">· Voice/Chat/Outbound; Back Office uses its own</span>{sourceMarker("workdays_per_week")}</div>
            <NumberBox
              className="input"
              step={1}
              min={1}
              max={7}
              value={settings.workdaysPerWeek}
              onValue={(n) => setSettings({ ...settings, workdaysPerWeek: n })}
            />
          </div>
          <div>
            <div className="label">Open hours per day <span className="forecast-muted">· Voice/Chat; Back Office and Outbound use their own</span>{sourceMarker("open_hours_per_day")}</div>
            <NumberBox
              className="input"
              step={0.5}
              min={0}
              max={24}
              value={settings.openHoursPerDay}
              onValue={(n) => setSettings({ ...settings, openHoursPerDay: n })}
            />
          </div>
          <div>
            <div className="label">Default AHT (sec) <span className="forecast-muted">· Voice/Chat/Outbound; Back Office uses its own SUT</span>{sourceMarker("default_aht_sec")}</div>
            <NumberBox
              className="input"
              step={1}
              min={0}
              value={settings.defaultAhtSec}
              onValue={(n) => setSettings({ ...settings, defaultAhtSec: n })}
            />
          </div>
          {numField("peoplePerDesk", "People per desk", { step: 0.1, min: 1, max: 10, hint: "above 1 when shifts share desks; Seats Required = people ÷ this" })}
          <DeskSuggestion scope={scopePayload} readOnly={Boolean(me) && !canSaveScope}
            onUse={(ratio) => setSettings((prev) => ({ ...prev, peoplePerDesk: ratio }))} />
          <OpeningHours
            value={settings.openingHours}
            onChange={(next) => setSettings({ ...settings, openingHours: next })}
            days={paramChannel === "Back Office" ? settings.boWorkdaysPerWeek : settings.workdaysPerWeek}
            hours={paramChannel === "Back Office" ? settings.boHoursPerDay : paramChannel === "Outbound" ? settings.obHoursPerDay : settings.openHoursPerDay}
            marker={sourceMarker("opening_hours")}
          />
        </div>

        <SupplyModelSettings
          value={supply}
          onChange={setSupply}
          scopePayload={scopePayload}
          workdaysPerWeek={paramChannel === "Back Office" ? settings.boWorkdaysPerWeek : settings.workdaysPerWeek}
          openingHours={settings.openingHours}
          readOnly={Boolean(me) && !canSaveScope}
          marker={sourceMarker}
        />

        <div id="settings-rebalancing" style={{ marginTop: 18 }} className="forecast-section-title">
          Cross-Skill Rebalancing Policy
        </div>
        <div className="grid grid-2" style={{ marginTop: 8 }}>
          <div>
            <div className="label">Cross-skill Efficiency %{sourceMarker("cross_skill_efficiency_pct")}</div>
            <NumberBox
              className="input"
              min={0}
              max={100}
              step={1}
              value={settings.crossSkillEfficiencyPct}
              onValue={(n) => setSettings({ ...settings, crossSkillEfficiencyPct: n })}
            />
          </div>
          <div>
            <div className="label">Max Lend % (donor cap){sourceMarker("max_lend_pct")}</div>
            <NumberBox
              className="input"
              min={0}
              max={100}
              step={1}
              value={settings.maxLendPct}
              onValue={(n) => setSettings({ ...settings, maxLendPct: n })}
            />
          </div>
        </div>
        <div style={{ marginTop: 12 }}>
          <div className="label">Lock Critical Teams{sourceMarker("lock_critical_teams")}</div>
          <MultiSelect
            label="Lock Critical Teams"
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
          {settingsLoad === "failed" ? <button type="button" className="btn btn-light" onClick={() => void loadSettings()}>Try again</button> : null}
        </div>
      </section>

      <section id="settings-cost" className="section gauravi settings-block" aria-labelledby="settings-cost-title">
        <h2 id="settings-cost-title">Cost</h2>
        <CostSettings />
      </section>

      <section id="settings-deflection" className="section gauravi settings-block" aria-labelledby="settings-deflection-title">
        <h2 id="settings-deflection-title">Automation &amp; deflection</h2>
        <DeflectionSettings />
      </section>

      <section id="settings-uploads" className="section gauravi settings-block">
        <h2>Data uploads</h2>
        <DataUploads scopeMode={scopeMode} scope={scope} scopePayload={scopePayload}
          onHeadcountSaved={() => setHeadcountSaves((n) => n + 1)} />
      </section>

      <section id="settings-dimensions" className="section gauravi settings-block">
        <h2>Plan dimensions</h2>
        <DimensionSettings />
      </section>

      <section id="settings-notifications" className="section gauravi settings-block">
        <h2>My notifications</h2>
        <NotificationPrefs />
      </section>

      </div>
    </div>
  );
}
