import { useMemo, useState } from 'react'
import { Bar, CartesianGrid, ComposedChart, Legend, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { day, downloadCsv, num, pct, secs, time } from '../format'
import type { PlanResponse } from '../types'

function Stat({ label, value, tone }: { label: string; value: string; tone?: 'good' | 'bad' }) {
  return (
    <div className={`stat ${tone ?? ''}`}>
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  )
}

export function Results({ plan }: { plan: PlanResponse }) {
  const { summary: s, daily, weekly, intervals } = plan
  const [selectedDay, setSelectedDay] = useState(daily[0]?.date ?? '')

  const chartData = useMemo(
    () =>
      intervals
        .filter((i) => i.start.startsWith(selectedDay))
        .map((i) => ({
          time: time(i.start),
          Calls: i.calls,
          'Agents required': i.agents_required,
          'Agents scheduled': Number(i.agents_scheduled.toFixed(1)),
        })),
    [intervals, selectedDay],
  )

  const gapTone = s.gap_fte === null ? undefined : s.gap_fte >= 0 ? 'good' : 'bad'

  return (
    <>
      <section className="stats">
        <Stat label="Required FTE (per week)" value={num(s.required_fte, 1)} />
        {s.gap_fte !== null && (
          <Stat label={s.gap_fte >= 0 ? 'Surplus FTE' : 'Shortfall FTE'} value={num(Math.abs(s.gap_fte), 1)} tone={gapTone} />
        )}
        <Stat label="Peak agents" value={`${s.peak_agents}${s.peak_interval ? ` · ${day(s.peak_interval)} ${time(s.peak_interval)}` : ''}`} />
        <Stat label="Projected service level" value={pct(s.service_level)} />
        <Stat label="Total calls" value={num(s.total_calls)} />
        <Stat label="Weighted AHT" value={secs(s.weighted_aht_seconds)} />
        <Stat label="Productive hours" value={num(s.total_agent_hours, 1)} />
        <Stat label="Paid hours (incl. shrinkage)" value={num(s.total_scheduled_hours, 1)} />
      </section>

      <section className="card">
        <div className="card-head">
          <h2>Intraday requirement</h2>
          <select value={selectedDay} onChange={(e) => setSelectedDay(e.target.value)} aria-label="Day">
            {daily.map((d) => (
              <option key={d.date} value={d.date}>
                {day(d.date)}
              </option>
            ))}
          </select>
        </div>
        <div className="chart">
          <ResponsiveContainer width="100%" height={320}>
            <ComposedChart data={chartData} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="var(--grid)" />
              <XAxis dataKey="time" tick={{ fontSize: 12 }} minTickGap={16} />
              <YAxis yAxisId="agents" tick={{ fontSize: 12 }} />
              <YAxis yAxisId="calls" orientation="right" tick={{ fontSize: 12 }} />
              <Tooltip />
              <Legend />
              <Bar yAxisId="calls" dataKey="Calls" fill="var(--bar)" radius={[3, 3, 0, 0]} />
              <Line yAxisId="agents" type="stepAfter" dataKey="Agents required" stroke="var(--accent)" strokeWidth={2} dot={false} />
              <Line yAxisId="agents" type="stepAfter" dataKey="Agents scheduled" stroke="var(--accent-2)" strokeWidth={2} strokeDasharray="5 4" dot={false} />
            </ComposedChart>
          </ResponsiveContainer>
        </div>
      </section>

      <section className="card">
        <div className="card-head">
          <h2>Daily summary</h2>
          <div className="row">
            <button onClick={() => downloadCsv('daily_plan.csv', daily as unknown as Record<string, unknown>[])}>Export daily CSV</button>
            <button onClick={() => downloadCsv('interval_plan.csv', intervals as unknown as Record<string, unknown>[])}>Export interval CSV</button>
          </div>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Day</th>
                <th>Calls</th>
                <th>Workload h</th>
                <th>Productive h</th>
                <th>Paid h</th>
                <th>Peak agents</th>
                <th>Service level</th>
              </tr>
            </thead>
            <tbody>
              {daily.map((d) => (
                <tr key={d.date}>
                  <td>{day(d.date)}</td>
                  <td>{num(d.calls)}</td>
                  <td>{num(d.workload_hours, 1)}</td>
                  <td>{num(d.agent_hours, 1)}</td>
                  <td>{num(d.scheduled_hours, 1)}</td>
                  <td>{d.peak_agents}</td>
                  <td>{pct(d.service_level)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <h2>Weekly FTE</h2>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Week of</th>
                <th>Days</th>
                <th>Calls</th>
                <th>Paid h</th>
                <th>Required FTE</th>
                <th>Available FTE</th>
                <th>Gap</th>
              </tr>
            </thead>
            <tbody>
              {weekly.map((w) => (
                <tr key={w.week_start}>
                  <td>{day(w.week_start)}</td>
                  <td>{w.days_covered}</td>
                  <td>{num(w.calls)}</td>
                  <td>{num(w.scheduled_hours, 1)}</td>
                  <td>{num(w.required_fte, 1)}</td>
                  <td>{w.available_fte === null ? '—' : num(w.available_fte, 1)}</td>
                  <td className={w.gap_fte === null ? '' : w.gap_fte >= 0 ? 'good' : 'bad'}>
                    {w.gap_fte === null ? '—' : `${w.gap_fte >= 0 ? '+' : ''}${num(w.gap_fte, 1)}`}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {weekly.some((w) => w.days_covered < 7) && (
          <p className="muted">Partial weeks show FTE for the days covered only; the headline figure is scaled to a full week.</p>
        )}
      </section>
    </>
  )
}
