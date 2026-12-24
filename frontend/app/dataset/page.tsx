"use client";

import { useEffect, useMemo, useState } from "react";
import AppShell from "../_components/AppShell";
import DataTable from "../_components/DataTable";
import LineChart from "../_components/LineChart";
import MultiSelect from "../_components/MultiSelect";
import { usePages } from "../_components/Pager";
import { useGlobalLoader } from "../_components/GlobalLoader";
import { useToast } from "../_components/ToastProvider";
import { apiGet, apiPost } from "../../lib/api";
import { downloadCsv } from "../../lib/csv";
import { addDaysIso, localIsoDate } from "../../lib/dates";

type HeadcountOptions = {
  business_areas?: string[];
  sub_business_areas?: string[];
  channels?: string[];
  locations?: string[];
  sites?: string[];
};

type DatasetResponse = {
  rows?: Array<Record<string, any>>;
  chart?: Array<Record<string, any>>;
};

const SERIES_OPTIONS = [
  { label: "Auto (actual for past weeks)", value: "auto" },
  { label: "Actual (past weeks only)", value: "actual" },
  { label: "Forecast", value: "forecast" }
];

function buildLineData(chartRows: Array<Record<string, any>>) {
  if (!chartRows.length) return null;
  const line = (name: string, key: string) => ({
    name,
    points: chartRows.map((row) => ({ x: String(row.date ?? row.Date ?? ""), y: Number(row[key] ?? 0) }))
  });
  const series = [line("Required FTE", "total_req_fte"), line("Supply FTE", "supply_fte")];
  return { x: series[0].points.map((point) => point.x), series };
}

export default function DatasetPage() {
  const { setLoading } = useGlobalLoader();
  const { notify } = useToast();
  const [options, setOptions] = useState<Required<HeadcountOptions>>({
    business_areas: [],
    sub_business_areas: [],
    channels: ["Voice", "Back Office", "Outbound", "Blended", "Chat", "MessageUs"],
    locations: [],
    sites: []
  });
  const [filters, setFilters] = useState({
    startDate: addDaysIso(localIsoDate(), -56),
    endDate: localIsoDate(),
    series: "auto",
    ba: [] as string[],
    sba: [] as string[],
    ch: [] as string[],   // none chosen = every channel, as for the other filters
    loc: [] as string[],
    site: [] as string[]
  });
  const [rows, setRows] = useState<Array<Record<string, any>>>([]);
  const [chartRows, setChartRows] = useState<Array<Record<string, any>>>([]);

  const [shownFor, setShownFor] = useState("");       // the series and dates of the rows on screen
  const [failed, setFailed] = useState(false);

  const filterKey = JSON.stringify(filters);

  // A reply for filters that have changed since is dropped: it could land after the newer one.
  useEffect(() => {
    let active = true;
    const params = new URLSearchParams();
    if (filters.ba.length === 1) params.set("ba", filters.ba[0]);
    if (filters.sba.length === 1) params.set("sba", filters.sba[0]);
    if (filters.loc.length === 1) params.set("location", filters.loc[0]);
    apiGet<HeadcountOptions>(`/api/forecast/headcount/options${params.toString() ? `?${params.toString()}` : ""}`)
      .then((res) => {
        if (!active) return;
        const next = {
          business_areas: res.business_areas ?? [],
          sub_business_areas: res.sub_business_areas ?? [],
          channels: res.channels ?? options.channels,
          locations: res.locations ?? [],
          sites: res.sites ?? []
        };
        setOptions(next);
        setFilters((prev) => ({
          ...prev,
          sba: prev.sba.filter((val) => next.sub_business_areas.includes(val)),
          ch: prev.ch.filter((val) => next.channels.includes(val)),
          loc: prev.loc.filter((val) => next.locations.includes(val)),
          site: prev.site.filter((val) => next.sites.includes(val))
        }));
      })
      .catch((error: any) => active && notify("error", error?.message || "Could not load dataset options."));
    return () => { active = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters.ba.join("|"), filters.sba.join("|"), filters.loc.join("|")]);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setFailed(false);
    apiPost<DatasetResponse>("/api/forecast/dataset", {
      start_date: filters.startDate,
      end_date: filters.endDate,
      series: filters.series,
      ba: filters.ba,
      sba: filters.sba,
      ch: filters.ch,
      loc: filters.loc,
      site: filters.site
    })
      .then((res) => {
        if (!active) return;
        setRows(res.rows ?? []);
        setChartRows(res.chart ?? []);
        setShownFor(`${filters.series}_${filters.startDate}_${filters.endDate}`);
      })
      .catch((error: any) => {
        if (!active) return;
        setRows([]);               // not the previous filters' figures under these filters
        setChartRows([]);
        setFailed(true);
        notify("error", error?.message || "Could not load dataset snapshot.");
      })
      .finally(() => active && setLoading(false));
    return () => { active = false; setLoading(false); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filterKey]);

  const chartData = useMemo(() => buildLineData(chartRows), [chartRows]);
  const { pageRows, pager } = usePages(rows, filterKey);
  const plannedInPast = rows.some((row) => row.planned_used);

  return (
    <AppShell crumbs="CAP-CONNECT / Planner Dataset">
      <div className="dataset-page">
        <section className="section">
          <h2>Planner Dataset — Inputs Snapshot</h2>
          <div className="dataset-filter-grid">
            <div>
              <div className="label">Business Area</div>
              <MultiSelect
                label="Business Area"
                options={options.business_areas.map((val) => ({ label: val, value: val }))}
                values={filters.ba}
                placeholder="Select Business Area"
                onChange={(values) => setFilters((prev) => ({ ...prev, ba: values, sba: [], site: [] }))}
              />
            </div>
            <div>
              <div className="label">Sub Business Area</div>
              <MultiSelect
                label="Sub Business Area"
                options={options.sub_business_areas.map((val) => ({ label: val, value: val }))}
                values={filters.sba}
                placeholder="Select Sub Business Area"
                onChange={(values) => setFilters((prev) => ({ ...prev, sba: values }))}
              />
            </div>
            <div>
              <div className="label">Channel</div>
              <MultiSelect
                label="Channel"
                options={options.channels.map((val) => ({ label: val, value: val }))}
                values={filters.ch}
                placeholder="Select Channel"
                onChange={(values) => setFilters((prev) => ({ ...prev, ch: values, site: [] }))}
              />
            </div>
            <div>
              <div className="label">Series</div>
              <select
                className="select"
                value={filters.series}
                onChange={(event) => setFilters((prev) => ({ ...prev, series: event.target.value }))}
              >
                {SERIES_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <div className="label">Location</div>
              <MultiSelect
                label="Location"
                options={options.locations.map((val) => ({ label: val, value: val }))}
                values={filters.loc}
                placeholder="Select Location"
                onChange={(values) => setFilters((prev) => ({ ...prev, loc: values, site: [] }))}
              />
            </div>
            <div>
              <div className="label">Site</div>
              <MultiSelect
                label="Site"
                options={options.sites.map((val) => ({ label: val, value: val }))}
                values={filters.site}
                placeholder="Select Site"
                onChange={(values) => setFilters((prev) => ({ ...prev, site: values }))}
              />
            </div>
            <div>
              <div className="label">Date Range</div>
              <div className="dataset-date-row">
                <input
                  className="input"
                  type="date"
                  value={filters.startDate}
                  onChange={(event) => setFilters((prev) => ({ ...prev, startDate: event.target.value }))}
                />
                <input
                  className="input"
                  type="date"
                  value={filters.endDate}
                  onChange={(event) => setFilters((prev) => ({ ...prev, endDate: event.target.value }))}
                />
              </div>
            </div>
          </div>
        </section>

        <section className="section">
          <div className="table-footer" style={{ margin: "0 0 8px" }}>
            <button type="button" className="btn" disabled={!rows.length}
              onClick={() => downloadCsv(`planner_dataset_${shownFor}.csv`, rows)}>
              Download all rows
            </button>
          </div>
          <DataTable data={pageRows} maxRows={0} emptyLabel={failed ? "The dataset could not be loaded. Change a filter or reload the page to try again." : filters.series === "actual" ? "No completed weeks in these dates." : undefined} />
          {pager}
          {plannedInPast ? (
            <p className="forecast-muted">planned_used names the figures with no actual uploaded: the planned one is used for them.</p>
          ) : null}
          <LineChart data={chartData} />
        </section>
      </div>
    </AppShell>
  );
}
