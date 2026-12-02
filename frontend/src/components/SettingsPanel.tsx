import type { IntervalMinutes, PlanSettings } from '../types'
import { NumberField } from './Field'

interface Props {
  settings: PlanSettings
  onChange: (s: PlanSettings) => void
}

// Percent fields are edited as 0–100 in the UI but stored as 0–1.
const toPct = (v: number) => Math.round(v * 1000) / 10

export function SettingsPanel({ settings: s, onChange }: Props) {
  const set = <K extends keyof PlanSettings>(k: K, v: PlanSettings[K]) => onChange({ ...s, [k]: v })

  return (
    <section className="card">
      <h2>Planning assumptions</h2>
      <div className="grid">
        <label className="field">
          <span>Interval length</span>
          <select
            value={s.interval_minutes}
            onChange={(e) => set('interval_minutes', Number(e.target.value) as IntervalMinutes)}
          >
            <option value={15}>15 minutes</option>
            <option value={30}>30 minutes</option>
            <option value={60}>60 minutes</option>
          </select>
        </label>
        <NumberField label="Default AHT" suffix="sec" value={s.aht_seconds} min={1} onChange={(v) => set('aht_seconds', v)} />
        <NumberField
          label="Service level target"
          suffix="%"
          value={toPct(s.sl_target)}
          min={1}
          max={99.9}
          step={0.5}
          onChange={(v) => set('sl_target', v / 100)}
        />
        <NumberField label="…answered within" suffix="sec" value={s.sl_seconds} min={0} onChange={(v) => set('sl_seconds', v)} />
        <NumberField
          label="Max occupancy"
          suffix="%"
          value={toPct(s.max_occupancy)}
          min={1}
          max={100}
          onChange={(v) => set('max_occupancy', v / 100)}
        />
        <NumberField
          label="Shrinkage"
          suffix="%"
          value={toPct(s.shrinkage)}
          min={0}
          max={99}
          hint="Paid time not available for contacts: leave, training, breaks, meetings…"
          onChange={(v) => set('shrinkage', v / 100)}
        />
        <NumberField
          label="Hours per FTE"
          suffix="h/week"
          value={s.hours_per_fte_week}
          min={1}
          step={0.5}
          onChange={(v) => set('hours_per_fte_week', v)}
        />
        <NumberField
          label="Current headcount"
          suffix="FTE"
          value={s.available_fte ?? ''}
          min={0}
          step={0.5}
          hint="Optional: used to show the staffing gap"
          onChange={(v) => set('available_fte', Number.isNaN(v) ? null : v)}
        />
      </div>
    </section>
  )
}
