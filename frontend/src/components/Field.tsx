interface Props {
  label: string
  value: number | ''
  onChange: (v: number) => void
  step?: number
  min?: number
  max?: number
  suffix?: string
  hint?: string
}

export function NumberField({ label, value, onChange, step = 1, min, max, suffix, hint }: Props) {
  return (
    <label className="field" title={hint}>
      <span>{label}</span>
      <div className="field-input">
        <input
          type="number"
          inputMode="decimal"
          value={value}
          step={step}
          min={min}
          max={max}
          onChange={(e) => onChange(e.target.value === '' ? NaN : Number(e.target.value))}
        />
        {suffix && <em>{suffix}</em>}
      </div>
    </label>
  )
}
