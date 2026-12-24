"use client";

import { useEffect, useRef, useState } from "react";

import NumberBox from "../_components/NumberBox";
import { apiGet } from "../../lib/api";
import { deskWorking, type DeskResult } from "../../lib/desks";

type Scope = { business_area: string | null; sub_business_area: string | null; channel: string | null; site: string | null };

/** People per desk worked out from the shift schedule (spec 0012). Nothing changes until "Use" and Save. */
export default function DeskSuggestion({ scope, readOnly, onUse }: { scope: Scope; readOnly: boolean; onUse: (ratio: number) => void }) {
  const [home, setHome] = useState(0);
  const [spare, setSpare] = useState(5);
  const [res, setRes] = useState<DeskResult | null>(null);
  const [message, setMessage] = useState("");
  const run = useRef(0);            // only the answer for the scope and numbers on screen is shown
  useEffect(() => {
    run.current += 1;
    setRes(null);
    setMessage("");
  }, [scope, home, spare]);

  const load = async () => {
    if (!scope.business_area || !scope.sub_business_area || !scope.channel) {
      setMessage("Choose a business area, sub business area and channel in Scope first.");
      return;
    }
    const mine = ++run.current;
    setMessage("Counting…");
    const q = new URLSearchParams({ ba: scope.business_area, sba: scope.sub_business_area, channel: scope.channel, home_pct: String(home), spare_pct: String(spare) });
    if (scope.site) q.set("site", scope.site);
    try {
      const got = await apiGet<DeskResult>(`/api/forecast/settings/desk-suggestion?${q.toString()}`);
      if (mine !== run.current) return;
      setRes(got.suggested === null ? null : got);
      setMessage(got.suggested === null ? "No shifts found for this team. Upload its shift schedule in Data uploads first." : "");
    } catch (e: any) {
      if (mine === run.current) setMessage(e?.message || "Could not work out a suggestion.");
    }
  };
  return (
    <fieldset style={{ gridColumn: "1 / -1", border: 0, padding: 0, margin: 0 }}>
      <legend className="label">People per desk from the shift schedule</legend>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 12, alignItems: "flex-end" }}>
        <label className="label">Working from home %
          <NumberBox className="input" style={{ width: 130, display: "block" }} min={0} max={95} step={5} value={home} onValue={setHome} />
        </label>
        <label className="label">Spare desks %
          <NumberBox className="input" style={{ width: 130, display: "block" }} min={0} max={100} step={5} value={spare} onValue={setSpare} />
        </label>
        <button type="button" className="btn btn-light" onClick={() => void load()}>Suggest</button>
        {res?.suggested ? (
          <button type="button" className="btn btn-light" disabled={readOnly} onClick={() => onUse(res.suggested!)}>Use {res.suggested}</button>
        ) : null}
      </div>
      <div role="status">
        {message ? <p className="forecast-muted" style={{ margin: "6px 0 0" }}>{message}</p> : null}
        {res ? deskWorking(res).map((line) => <p key={line} className="forecast-muted" style={{ margin: "6px 0 0" }}>{line}</p>) : null}
      </div>
    </fieldset>
  );
}
