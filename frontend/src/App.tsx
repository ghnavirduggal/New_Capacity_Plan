import { useCallback, useEffect, useState } from 'react'
import { ApiError, api } from './api'
import { authDisabled, ensureSignedIn, signOut } from './auth'
import { ForecastPanel } from './components/ForecastPanel'
import { QuickCalc } from './components/QuickCalc'
import { Results } from './components/Results'
import { SettingsPanel } from './components/SettingsPanel'
import type { IntervalInput, PlanResponse, PlanSettings } from './types'

const DEFAULT_SETTINGS: PlanSettings = {
  interval_minutes: 30,
  aht_seconds: 300,
  sl_target: 0.8,
  sl_seconds: 20,
  max_occupancy: 0.85,
  shrinkage: 0.3,
  hours_per_fte_week: 37.5,
  available_fte: null,
}

function settingsValid(s: PlanSettings): boolean {
  return Object.entries(s).every(([k, v]) => (k === 'available_fte' && v === null) || Number.isFinite(v))
}

export default function App() {
  const [user, setUser] = useState<string | null>(null)
  const [authError, setAuthError] = useState<string | null>(null)
  const [settings, setSettings] = useState<PlanSettings>(DEFAULT_SETTINGS)
  const [forecast, setForecast] = useState<IntervalInput[]>([])
  const [source, setSource] = useState('')
  const [plan, setPlan] = useState<PlanResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    ensureSignedIn().then(setUser).catch((e) => setAuthError(String(e?.message ?? e)))
  }, [])

  const onError = useCallback((e: unknown) => {
    if (e instanceof ApiError) {
      if (e.status === 401 && !authDisabled) {
        void ensureSignedIn()
        return
      }
      const msg = e.status === 403 ? 'You do not have permission to do that.' : e.message
      setError(e.requestId ? `${msg} (ref ${e.requestId})` : msg)
    } else {
      setError(e instanceof Error ? e.message : 'Something went wrong')
    }
  }, [])

  const runPlan = useCallback(
    async (rows: IntervalInput[], s: PlanSettings) => {
      if (!rows.length || !settingsValid(s)) return
      setBusy(true)
      setError(null)
      try {
        setPlan(await api.plan(s, rows))
      } catch (e) {
        onError(e)
      } finally {
        setBusy(false)
      }
    },
    [onError],
  )

  if (authError) return <div className="centered error">Sign-in failed: {authError}</div>
  if (!user) return <div className="centered muted">Signing in…</div>

  return (
    <div className="app">
      <header>
        <div>
          <h1>Capacity Plan</h1>
          <p className="muted">Contact-centre workforce requirement · Erlang C</p>
        </div>
        <div className="row">
          <span className="muted">{authDisabled ? 'Local dev (auth disabled)' : user}</span>
          {!authDisabled && <button onClick={() => void signOut()}>Sign out</button>}
        </div>
      </header>

      {error && (
        <div className="banner error" role="alert">
          {error}
          <button onClick={() => setError(null)} aria-label="Dismiss">×</button>
        </div>
      )}

      <main>
        <div className="columns">
          <SettingsPanel settings={settings} onChange={setSettings} />
          <ForecastPanel
            settings={settings}
            forecast={forecast}
            onForecast={(rows, src) => {
              setForecast(rows)
              setSource(src)
              void runPlan(rows, settings)
            }}
            onError={onError}
          />
        </div>

        <div className="run-bar">
          <span className="muted">{source || 'Load a forecast to build a plan.'}</span>
          <button
            className="primary"
            disabled={!forecast.length || busy || !settingsValid(settings)}
            onClick={() => void runPlan(forecast, settings)}
          >
            {busy ? 'Calculating…' : plan ? 'Recalculate plan' : 'Build plan'}
          </button>
        </div>

        {plan && <Results key={plan.daily[0]?.date} plan={plan} />}

        <QuickCalc settings={settings} onError={onError} />
      </main>
    </div>
  )
}
