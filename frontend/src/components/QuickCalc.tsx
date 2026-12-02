import { useEffect, useState } from 'react'
import { api } from '../api'
import { num, pct, secs } from '../format'
import type { PlanSettings, SingleIntervalResponse } from '../types'
import { NumberField } from './Field'

export function QuickCalc({ settings, onError }: { settings: PlanSettings; onError: (e: unknown) => void }) {
  const [calls, setCalls] = useState(100)
  const [aht, setAht] = useState(settings.aht_seconds)
  const [result, setResult] = useState<SingleIntervalResponse | null>(null)

  useEffect(() => {
    if (!(calls >= 0) || !(aht > 0)) return
    const t = setTimeout(() => {
      api
        .singleInterval({
          calls,
          aht_seconds: aht,
          interval_minutes: settings.interval_minutes,
          sl_target: settings.sl_target,
          sl_seconds: settings.sl_seconds,
          max_occupancy: settings.max_occupancy,
          shrinkage: settings.shrinkage,
        })
        .then(setResult)
        .catch(onError)
    }, 300)
    return () => clearTimeout(t)
  }, [calls, aht, settings, onError])

  return (
    <section className="card">
      <h2>Quick Erlang calculator</h2>
      <p className="muted">Staffing for a single {settings.interval_minutes}-minute interval using the assumptions above.</p>
      <div className="grid">
        <NumberField label="Calls in interval" value={calls} min={0} onChange={setCalls} />
        <NumberField label="AHT" suffix="sec" value={aht} min={1} onChange={setAht} />
      </div>
      {result && (
        <div className="stats compact">
          <div className="stat">
            <span>Agents required</span>
            <strong>{result.agents_required}</strong>
          </div>
          <div className="stat">
            <span>Incl. shrinkage</span>
            <strong>{num(result.agents_scheduled, 1)}</strong>
          </div>
          <div className="stat">
            <span>Service level</span>
            <strong>{pct(result.service_level)}</strong>
          </div>
          <div className="stat">
            <span>ASA</span>
            <strong>{secs(result.asa_seconds)}</strong>
          </div>
          <div className="stat">
            <span>Occupancy</span>
            <strong>{pct(result.occupancy)}</strong>
          </div>
          <div className="stat">
            <span>Workload</span>
            <strong>{num(result.workload_erlangs, 2)} Erl</strong>
          </div>
        </div>
      )}
    </section>
  )
}
