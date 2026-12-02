export type IntervalMinutes = 15 | 30 | 60

export interface PlanSettings {
  interval_minutes: IntervalMinutes
  aht_seconds: number
  sl_target: number
  sl_seconds: number
  max_occupancy: number
  shrinkage: number
  hours_per_fte_week: number
  available_fte: number | null
}

export interface IntervalInput {
  start: string
  calls: number
  aht_seconds?: number | null
}

export interface IntervalResult {
  start: string
  calls: number
  aht_seconds: number
  workload_erlangs: number
  agents_required: number
  agents_scheduled: number
  service_level: number
  asa_seconds: number
  occupancy: number
}

export interface DailyResult {
  date: string
  calls: number
  workload_hours: number
  agent_hours: number
  scheduled_hours: number
  peak_agents: number
  service_level: number
}

export interface WeeklyResult {
  week_start: string
  days_covered: number
  calls: number
  agent_hours: number
  scheduled_hours: number
  required_fte: number
  available_fte: number | null
  gap_fte: number | null
}

export interface PlanSummary {
  total_calls: number
  weighted_aht_seconds: number
  total_agent_hours: number
  total_scheduled_hours: number
  peak_agents: number
  peak_interval: string | null
  service_level: number
  required_fte: number
  available_fte: number | null
  gap_fte: number | null
}

export interface PlanResponse {
  settings: PlanSettings
  summary: PlanSummary
  intervals: IntervalResult[]
  daily: DailyResult[]
  weekly: WeeklyResult[]
}

export interface SingleIntervalResponse {
  workload_erlangs: number
  agents_required: number
  agents_scheduled: number
  service_level: number
  asa_seconds: number
  occupancy: number
  prob_wait: number
}
