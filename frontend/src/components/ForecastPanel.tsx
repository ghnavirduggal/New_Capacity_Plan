import { useState } from 'react'
import { api } from '../api'
import type { IntervalInput, PlanSettings } from '../types'
import { NumberField } from './Field'

interface Props {
  settings: PlanSettings
  forecast: IntervalInput[]
  onForecast: (rows: IntervalInput[], source: string) => void
  onError: (e: unknown) => void
}

function nextMonday(): string {
  const d = new Date()
  d.setDate(d.getDate() + ((8 - d.getDay()) % 7 || 7))
  return d.toISOString().slice(0, 10)
}

export function ForecastPanel({ settings, forecast, onForecast, onError }: Props) {
  const [mode, setMode] = useState<'sample' | 'upload'>('sample')
  const [busy, setBusy] = useState(false)
  const [sample, setSample] = useState({ start_date: nextMonday(), days: 7, weekly_calls: 12000, open_hour: 8, close_hour: 20 })

  const generate = async () => {
    setBusy(true)
    try {
      const rows = await api.sampleForecast({
        ...sample,
        interval_minutes: settings.interval_minutes,
        aht_seconds: settings.aht_seconds,
      })
      onForecast(rows, `Sample: ${sample.weekly_calls.toLocaleString()} calls/week from ${sample.start_date}`)
    } catch (e) {
      onError(e)
    } finally {
      setBusy(false)
    }
  }

  const upload = async (file: File | undefined) => {
    if (!file) return
    if (file.size > 2 * 1024 * 1024) return onError(new Error('File is larger than 2 MB'))
    setBusy(true)
    try {
      onForecast(await api.uploadForecast(file), `Uploaded: ${file.name}`)
    } catch (e) {
      onError(e)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="card">
      <h2>Forecast</h2>
      <div className="tabs" role="tablist">
        <button role="tab" aria-selected={mode === 'sample'} className={mode === 'sample' ? 'active' : ''} onClick={() => setMode('sample')}>
          Generate sample
        </button>
        <button role="tab" aria-selected={mode === 'upload'} className={mode === 'upload' ? 'active' : ''} onClick={() => setMode('upload')}>
          Upload CSV
        </button>
      </div>

      {mode === 'sample' ? (
        <div className="grid">
          <label className="field">
            <span>Week starting</span>
            <input type="date" value={sample.start_date} onChange={(e) => setSample({ ...sample, start_date: e.target.value })} />
          </label>
          <NumberField label="Days" value={sample.days} min={1} max={91} onChange={(v) => setSample({ ...sample, days: v })} />
          <NumberField label="Calls per week" value={sample.weekly_calls} min={1} step={500} onChange={(v) => setSample({ ...sample, weekly_calls: v })} />
          <NumberField label="Open" suffix=":00" value={sample.open_hour} min={0} max={23} onChange={(v) => setSample({ ...sample, open_hour: v })} />
          <NumberField label="Close" suffix=":00" value={sample.close_hour} min={1} max={24} onChange={(v) => setSample({ ...sample, close_hour: v })} />
          <div className="field actions">
            <button className="primary" disabled={busy} onClick={generate}>
              {busy ? 'Generating…' : 'Generate forecast'}
            </button>
          </div>
        </div>
      ) : (
        <div className="upload">
          <input type="file" accept=".csv,text/csv" disabled={busy} onChange={(e) => upload(e.target.files?.[0])} />
          <p className="muted">
            Columns: <code>start</code> (e.g. <code>2026-01-05 08:30</code>) or <code>date</code> + <code>time</code>, then{' '}
            <code>calls</code>, and optional <code>aht</code> (seconds). Max 2 MB, UTF-8.
          </p>
        </div>
      )}
      {forecast.length > 0 && (
        <p className="muted">
          {forecast.length.toLocaleString()} intervals loaded ·{' '}
          {Math.round(forecast.reduce((a, r) => a + r.calls, 0)).toLocaleString()} calls
        </p>
      )}
    </section>
  )
}
