"use client";

import { useEffect, useState } from "react";
import AppShell from "../_components/AppShell";
import HiringCadence from "../_components/HiringCadence";
import HubFilterBar, { type HubFilters } from "../_components/HubFilterBar";

const KEY = "cap.hiring.filters";

/**
 * Hiring Cadence (replaces the New Hire Summary register).
 * What to hire comes from the capacity plans; HR records results per class.
 */
export default function HiringCadencePage() {
  const [filters, setFilters] = useState<HubFilters | null>(null);
  useEffect(() => {
    try {
      setFilters(JSON.parse(localStorage.getItem(KEY) || "{}"));
    } catch {
      setFilters({});
    }
  }, []);
  const update = (next: HubFilters) => {
    setFilters(next);
    try {
      localStorage.setItem(KEY, JSON.stringify(next));
    } catch {
      /* storage full or disabled */
    }
  };
  return (
    <AppShell crumbs="CAP-CONNECT / Hiring Cadence">
      <div className="hub-page">
        <section className="section hub-card">
          <h4 className="ghanii" style={{ margin: "0 0 8px" }}>Hiring Cadence</h4>
          {filters ? <HubFilterBar value={filters} onChange={update} showGrain={false} /> : null}
        </section>
        {filters ? <HiringCadence filters={filters} onFilter={(k, v) => update({ ...filters, [k]: v || undefined })} /> : null}
      </div>
    </AppShell>
  );
}
