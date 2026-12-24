"use client";

import type { CSSProperties, ReactNode } from "react";
import { createContext, useCallback, useContext, useMemo, useRef, useState } from "react";
import { toastKey } from "../../lib/toast-key";

type ToastType = "success" | "error" | "warning";

type Toast = {
  id: string;
  type: ToastType;
  message: string;
};

type ToastContextValue = {
  notify: (type: ToastType, message: string) => void;
};

const ToastContext = createContext<ToastContextValue>({
  notify: () => {}
});

/** How long a message stays: an error has more to read and to act on, so it stays for longer. */
const showMs = (type: ToastType, message: string) =>
  type === "success" ? 4000 : Math.min(30_000, Math.max(10_000, message.length * 80));

function buildId() {
  return `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

export function useToast() {
  return useContext(ToastContext);
}

export default function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  // The list as of now: two messages in one tick must see each other before the next render.
  const toastsRef = useRef<Toast[]>([]);
  const update = useCallback((next: Toast[]) => {
    toastsRef.current = next;
    setToasts(next);
  }, []);
  const timers = useRef(new Map<string, number>());

  const removeToast = useCallback((id: string) => {
    update(toastsRef.current.filter((toast) => toast.id !== id));
  }, [update]);

  const notify = useCallback((type: ToastType, message: string) => {
    const id = buildId();
    // The same message already showing is not shown twice (RC11-4: one missing plan gave
    // several "Plan not found" toasts, one per loader).
    // A repeat of a showing toast restarts that toast's timer instead of adding a second one.
    // Compared without the request reference (RC12-1); the showing toast takes the newest text,
    // so the reference shown is the latest one support can trace.
    const same = toastsRef.current.find((t) => t.type === type && toastKey(t.message) === toastKey(message));
    const key = same ? same.id : id;
    if (!same) update([...toastsRef.current, { id, type, message }]);
    else if (same.message !== message) update(toastsRef.current.map((t) => (t.id === same.id ? { ...t, message } : t)));
    const old = timers.current.get(key);
    if (old) window.clearTimeout(old);
    timers.current.set(key, window.setTimeout(() => { timers.current.delete(key); removeToast(key); }, showMs(type, message)));
  }, [removeToast, update]);

  const value = useMemo(() => ({ notify }), [notify]);

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div className="toast-container" role="status" aria-live="polite">
        {toasts.map((toast) => (
          <div key={toast.id} className={`toast toast-${toast.type}`}
            style={{ "--toast-ms": `${showMs(toast.type, toast.message)}ms` } as CSSProperties}>
            <div className="toast-message">{toast.message}</div>
            <button
              className="toast-close"
              type="button"
              aria-label="Dismiss notification"
              onClick={() => removeToast(toast.id)}
            >
              ×
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}
