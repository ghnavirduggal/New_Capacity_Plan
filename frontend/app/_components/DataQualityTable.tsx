"use client";

import { Fragment, useState } from "react";

/**
 * Latest data-quality result per dataset and scope (Settings › Data uploads and the
 * Operational Dashboard's Data freshness tab). Rows come from /api/dq/status, which
 * only returns datasets the reader may see.
 */

export type DqIssue = { check: string; severity: "error" | "warning"; message: string; details?: string[]; count?: number };
export type DqDataset = {
  kind: string; label: string; scope_key: string; source: string; status: "ok" | "warning" | "blocked";
  rows_in: number; latest_period: string | null; checked_at: string | null; errors: number; warnings: number; issues: DqIssue[];
};

const STATUS: Record<string, { label: string; rag: string }> = {
  ok: { label: "Passed", rag: "green" }, warning: { label: "Warnings", rag: "amber" }, blocked: { label: "Rejected", rag: "red" }
};
const SOURCE: Record<string, string> = { upload: "Upload", push: "API key", pull: "Feed" };

export function scopeLabel(key: string) {
  if (key === "global") return "Organisation";
  if (key.startsWith("location|")) return `Location ${key.slice(9)}`;
  return key.split("|").filter(Boolean).join(" › ");
}

export function DqIssues({ issues }: { issues: DqIssue[] }) {
  if (!issues.length) return <p className="forecast-muted">No problems found.</p>;
  return (
    <ul className="dq-issues">
      {issues.map((i, n) => (
        <li key={n} className={i.severity === "error" ? "dq-issue dq-issue--error" : "dq-issue"}>
          <span className={`rag rag--${i.severity === "error" ? "red" : "amber"}`}>{i.severity === "error" ? "Blocking" : "Warning"}</span>{" "}
          <span>{i.message}</span>
          {i.details && i.details.length > 1 ? (
            <details>
              <summary>{i.count ?? i.details.length} rows / periods</summary>
              <ul>{i.details.slice(0, 50).map((d, k) => <li key={k}>{d}</li>)}</ul>
            </details>
          ) : null}
        </li>
      ))}
    </ul>
  );
}

export default function DataQualityTable({ rows, empty }: { rows: DqDataset[]; empty?: string }) {
  const [open, setOpen] = useState<string>("");
  if (!rows.length) return <p className="forecast-muted">{empty ?? "No loads have been checked yet."}</p>;
  return (
    <div className="table-wrap">
      <table className="table">
        <thead>
          <tr><th>Dataset and scope</th><th>Status</th><th>Latest period</th><th>Last load</th><th>From</th><th>Rows</th><th><span className="visually-hidden">Details</span></th></tr>
        </thead>
        <tbody>
          {rows.map((d) => {
            const id = `${d.kind}|${d.scope_key}`;
            const s = STATUS[d.status] ?? STATUS.ok;
            return (
              <Fragment key={id}>
                <tr>
                  <td className="dq-name">{d.label}<div className="forecast-muted">{scopeLabel(d.scope_key)}</div></td>
                  <td><span className={`rag rag--${s.rag}`}>{s.label}{d.status === "warning" ? ` (${d.warnings})` : d.status === "blocked" ? ` (${d.errors})` : ""}</span></td>
                  <td>{d.latest_period ?? "—"}</td>
                  <td>{d.checked_at ? new Date(d.checked_at).toLocaleString() : "—"}</td>
                  <td>{SOURCE[d.source] ?? d.source}</td>
                  <td>{d.rows_in}</td>
                  <td>
                    {d.issues.length ? (
                      <button type="button" className="link-button" aria-expanded={open === id} onClick={() => setOpen(open === id ? "" : id)}>
                        {open === id ? "Hide" : "Why?"}
                      </button>
                    ) : null}
                  </td>
                </tr>
                {open === id ? (
                  <tr><td colSpan={7}><DqIssues issues={d.issues} /></td></tr>
                ) : null}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
