"use client";

import { useEffect, useState } from "react";

import { apiPost } from "../../lib/api";
import { useToast } from "../_components/ToastProvider";
import { DAY_NAMES } from "../../lib/opening-hours";

/** The day a business area's week starts on (spec 0011): one per area, saved on its own. */
export default function WeekStart({ businessArea, day, canSave, onSaved }: {
  businessArea: string;
  /** 0 (Monday) to 6; null until read. */
  day: number | null;
  canSave: boolean;
  onSaved: () => Promise<void>;
}) {
  const { notify } = useToast();
  const [picked, setPicked] = useState<number | null>(day);
  const [busy, setBusy] = useState(false);
  useEffect(() => setPicked(day), [day, businessArea]);
  if (day === null || picked === null) return null;

  const save = async () => {
    setBusy(true);
    try {
      await apiPost("/api/forecast/week-start", { business_area: businessArea, day: picked });
      await onSaved();
      notify("success", `The week of ${businessArea} starts on ${DAY_NAMES[picked]}.`);
    } catch (e: any) {
      notify("error", e?.message || "Could not save the week start.");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div style={{ marginTop: 12 }}>
      <label className="label" htmlFor="week-start">Week starts on, for all of {businessArea}</label>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
        <select id="week-start" className="select" style={{ width: 180 }} value={picked} disabled={!canSave || busy}
          onChange={(e) => setPicked(Number(e.target.value))}>
          {DAY_NAMES.map((name, i) => <option key={name} value={i}>{name}</option>)}
        </select>
        <button type="button" className="btn btn-light" disabled={!canSave || busy || picked === day} onClick={() => void save()}>
          Save week start
        </button>
      </div>
      {picked !== day ? (
        <p className="forecast-muted" role="status" style={{ margin: "4px 0 0" }}>
          Weekly figures already saved stay in their weeks; each week then holds the seven days from {DAY_NAMES[picked]}, so plans of
          this business area recalculate. You can change it back at any time.
        </p>
      ) : null}
    </div>
  );
}
