"use client";

import type { ReactNode } from "react";
import { useEffect, useState } from "react";
import { ensureSignedIn } from "../../lib/auth";

/** Renders nothing until the user has a valid session (or is redirected to sign in). */
export default function AuthGate({ children }: { children: ReactNode }) {
  const [state, setState] = useState<"pending" | "ready" | "error">("pending");
  const [error, setError] = useState("");

  useEffect(() => {
    ensureSignedIn()
      .then((ok) => ok && setState("ready"))
      .catch((e) => {
        setError(e?.message || "Sign-in failed.");
        setState("error");
      });
  }, []);

  if (state === "ready") return <>{children}</>;
  return (
    <div style={{ display: "grid", placeItems: "center", minHeight: "60vh", color: state === "error" ? "#c2352b" : "#627084" }}>
      {state === "error" ? `Sign-in failed: ${error}` : "Signing in…"}
    </div>
  );
}
