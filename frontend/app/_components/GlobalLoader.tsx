"use client";

import type { ReactNode } from "react";
import { createContext, useContext, useMemo, useState } from "react";

const GlobalLoaderContext = createContext<{ setLoading: (value: boolean) => void } | null>(null);

function GlobalLoaderOverlay({ active }: { active: boolean }) {
  return (
    <div className={`global-loader ${active ? "active" : ""}`} aria-hidden="true">
      <div className="global-loader-card">
        <span className="global-loader-spinner" />
        <div>
          <div className="global-loader-title">Processing</div>
          <div className="global-loader-subtitle">Please wait...</div>
        </div>
      </div>
    </div>
  );
}

export function GlobalLoaderProvider({ children }: { children: ReactNode }) {
  const [loading, setLoading] = useState(false);
  const value = useMemo(() => ({ setLoading }), []);

  return (
    <GlobalLoaderContext.Provider value={value}>
      {children}
      <GlobalLoaderOverlay active={loading} />
      {/* The overlay is hidden by opacity only, so screen readers get this line instead. */}
      <div className="visually-hidden" role="status">{loading ? "Processing, please wait" : ""}</div>
    </GlobalLoaderContext.Provider>
  );
}

export function useGlobalLoader() {
  const ctx = useContext(GlobalLoaderContext);
  if (!ctx) {
    throw new Error("useGlobalLoader must be used within GlobalLoaderProvider.");
  }
  return ctx;
}
