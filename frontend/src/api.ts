import { accessToken } from './auth'
import type { IntervalInput, PlanResponse, PlanSettings, SingleIntervalResponse } from './types'

export class ApiError extends Error {
  status: number
  requestId: string | null
  constructor(status: number, message: string, requestId: string | null) {
    super(message)
    this.status = status
    this.requestId = requestId
  }
}

function describe(detail: unknown): string {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail
      .map((d) => `${(d.loc ?? []).filter((p: unknown) => p !== 'body').join('.')}: ${d.msg}`)
      .join('; ')
  }
  return 'Request failed'
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  const token = accessToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  headers.set('X-Request-ID', crypto.randomUUID().replaceAll('-', ''))
  if (init.body && !(init.body instanceof FormData)) headers.set('Content-Type', 'application/json')

  // Same-origin only; never send cookies — auth is the bearer token.
  const res = await fetch(path, { ...init, headers, credentials: 'omit', mode: 'same-origin' })
  if (!res.ok) {
    let detail: unknown = res.statusText
    try {
      detail = (await res.json()).detail
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(res.status, describe(detail), res.headers.get('X-Request-ID'))
  }
  return res.json() as Promise<T>
}

export const api = {
  singleInterval: (body: Record<string, number>) =>
    request<SingleIntervalResponse>('/api/erlang/interval', { method: 'POST', body: JSON.stringify(body) }),

  sampleForecast: (body: {
    start_date: string
    days: number
    weekly_calls: number
    interval_minutes: number
    open_hour: number
    close_hour: number
    aht_seconds: number
  }) => request<IntervalInput[]>('/api/forecast/sample', { method: 'POST', body: JSON.stringify(body) }),

  uploadForecast: (file: File) => {
    const form = new FormData()
    form.append('file', file)
    return request<IntervalInput[]>('/api/forecast/upload', { method: 'POST', body: form })
  },

  plan: (settings: PlanSettings, intervals: IntervalInput[]) =>
    request<PlanResponse>('/api/plan', { method: 'POST', body: JSON.stringify({ settings, intervals }) }),
}
