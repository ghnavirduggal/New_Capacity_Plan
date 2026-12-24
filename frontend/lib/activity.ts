export type ActivityType = "visit" | "change";

export type ActivityEntry = {
  id: string;
  type: ActivityType;
  label: string;
  path?: string;
  at: string;
};

const STORAGE_KEY = "cap.activity.log";
const MAX_ENTRIES = 100;

export function logPageVisit(path: string, label: string) {
  logActivity({ type: "visit", label, path });
}

export function logChange(label: string, path?: string) {
  logActivity({ type: "change", label, path });
}

/** Whether a successful write is a saved change for the Home timeline: previews save nothing, and
 *  the two raw uploads save only when asked to (B17-13). */
export function savesData(path: string, body?: any): boolean {
  const route = path.toLowerCase().split("?")[0];
  if (route.endsWith("preview")) return false;
  if (["/api/forecast/shrinkage/raw", "/api/forecast/attrition/raw"].includes(route)) return body?.save === true;
  return ["/uploads", "/settings", "/shrinkage", "/attrition", "/demand"].some((k) => route.includes(k));
}

export function getActivity(): ActivityEntry[] {
  if (typeof window === "undefined") return [];
  try {
    const data = JSON.parse(window.localStorage.getItem(STORAGE_KEY) || "[]");
    return Array.isArray(data) ? data : [];
  } catch {
    return [];   // storage blocked, or not our JSON
  }
}

function logActivity(entry: Omit<ActivityEntry, "id" | "at">) {
  if (typeof window === "undefined") return;
  const next: ActivityEntry = {
    id: `${Date.now()}-${Math.random().toString(16).slice(2)}`,
    type: entry.type,
    label: entry.label,
    path: entry.path,
    at: new Date().toISOString()
  };
  const merged = [next, ...getActivity()].slice(0, MAX_ENTRIES);
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(merged));
  } catch {
    // Storage full or blocked: this runs after a save, which must not be reported as failed (B17-11).
  }
  window.dispatchEvent(new CustomEvent("cap-activity"));
}
