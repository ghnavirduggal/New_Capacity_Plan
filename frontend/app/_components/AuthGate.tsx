"use client";

import type { ReactNode } from "react";
import { startTransition, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { ensureSignedIn } from "../../lib/auth";
import SessionNotice from "./SessionNotice";

/** Renders nothing until the user has a valid session (or is redirected to sign in). */
export default function AuthGate({ children }: { children: ReactNode }) {
  const [state, setState] = useState<"pending" | "ready" | "error">("pending");
  const [error, setError] = useState("");

  const router = useRouter();
  useEffect(() => {
    const loaded = window.location.pathname;
    ensureSignedIn()
      .then((ok) => {
        if (!ok) return;
        const { pathname, search, hash } = window.location;
        // Sign-in comes back to "/" and then only changes the address to the page asked for, so
        // that page is loaded here. One transition: Home is never shown (or loaded) on the way.
        startTransition(() => {
          if (pathname !== loaded) router.replace(pathname + search + hash);
          setState("ready");
        });
      })
      .catch((e) => {
        setError(e?.message || "Sign-in failed.");
        setState("error");
      });
  }, [router]);

  if (state === "ready") return <><SessionNotice />{children}</>;
  return (
    <div style={{ display: "grid", placeItems: "center", minHeight: "60vh", color: state === "error" ? "#c2352b" : "#627084" }}>
      <title>CAP-CONNECT</title>
      {state === "error" ? `Sign-in failed: ${error}` : "Signing in…"}
    </div>
  );
}
