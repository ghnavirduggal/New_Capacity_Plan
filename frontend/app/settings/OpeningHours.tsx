"use client";

import type { ReactNode } from "react";

import { DAY_KEYS, hoursOpen, startingHours, weekHours, type OpeningTable } from "../../lib/opening-hours";

const DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

/** Opening and closing time per weekday (spec 0010). Off (null) = the same number of days and hours every week. */
export default function OpeningHours({ value, onChange, days, hours, marker }: {
  value: OpeningTable | null;
  onChange: (next: OpeningTable | null) => void;
  days: number;
  hours: number;
  marker: ReactNode;
}) {
  const setDay = (key: string, pair: [string, string] | null) => {
    const next = { ...value };
    if (pair) next[key] = pair;
    else delete next[key];
    onChange(next);
  };
  return (
    <fieldset style={{ gridColumn: "1 / -1", border: 0, padding: 0, margin: 0 }}>
      <legend className="label">Opening hours by weekday{marker}</legend>
      <label className="label">
        <input type="checkbox" checked={value !== null} onChange={(e) => onChange(e.target.checked ? startingHours(days, hours) : null)} />{" "}
        Set an opening and closing time for each weekday
      </label>
      {value ? (
        <>
          <p className="forecast-muted" style={{ margin: "4px 0 8px" }}>
            These replace the working days and open hours numbers, for every channel of this scope. Untick a day the operation is
            closed. A closing time at or before the opening time is on the next day; 00:00 to 00:00 is round the clock.
          </p>
          {DAY_KEYS.map((key, i) => {
            const pair = value[key];
            return (
              <div key={key} style={{ display: "flex", flexWrap: "wrap", gap: 12, alignItems: "center", marginBottom: 6 }}>
                <label style={{ width: 120 }}>
                  <input type="checkbox" checked={Boolean(pair)}
                    onChange={(e) => setDay(key, e.target.checked ? Object.values(value)[0] ?? ["08:00", "18:00"] : null)} />{" "}
                  {DAY_NAMES[i]}
                </label>
                {pair ? (
                  <>
                    <input type="time" className="input" style={{ width: 130 }} aria-label={`${DAY_NAMES[i]} opens`} value={pair[0]}
                      onChange={(e) => setDay(key, [e.target.value, pair[1]])} />
                    <span>to</span>
                    <input type="time" className="input" style={{ width: 130 }} aria-label={`${DAY_NAMES[i]} closes`} value={pair[1]}
                      onChange={(e) => setDay(key, [pair[0], e.target.value])} />
                    <span className="forecast-muted">{hoursOpen(pair) === null ? "enter both times" : `${hoursOpen(pair)} hours`}</span>
                  </>
                ) : <span className="forecast-muted">Closed</span>}
              </div>
            );
          })}
          <p className="forecast-muted" role="status">{Object.keys(value).length} days, {weekHours(value)} hours a week</p>
        </>
      ) : null}
    </fieldset>
  );
}
