"use client";

/** What a panel shows before its data is there: loading, or why not, with a way to try again. */
export default function LoadingOrRetry({ failed, onRetry }: { failed: boolean; onRetry: () => void }) {
  return failed ? (
    <p className="forecast-muted" role="alert">
      Could not load. <button type="button" className="link-button" onClick={onRetry}>Try again</button>
    </p>
  ) : <p className="forecast-muted">Loading…</p>;
}
