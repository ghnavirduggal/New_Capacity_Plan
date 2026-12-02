/**
 * API client. All calls are same-origin (`/api/...`); a Next.js proxy route forwards them to
 * the FastAPI service, so the browser never talks to the backend directly and
 * no CORS is needed. Every request carries the OIDC access token as a Bearer
 * header and a request ID for tracing; cookies are never sent.
 */
import { accessToken, ensureSignedIn, forgetSession } from "./auth";
import { logChange } from "./activity";

export class ApiError extends Error {
  status: number;
  requestId: string | null;
  constructor(status: number, message: string, requestId: string | null) {
    super(message);
    this.status = status;
    this.requestId = requestId;
  }
}

function requestId(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID().replace(/-/g, "")
    : `${Date.now()}${Math.random().toString(16).slice(2)}`;
}

function assertApiPath(path: string) {
  // Only relative, same-origin API paths are allowed (no open redirects / SSRF via the client).
  if (!path.startsWith("/api/") || path.startsWith("//") || path.includes("://")) {
    throw new Error(`Refusing to call non-API path: ${path}`);
  }
}

async function errorMessage(res: Response, fallback: string): Promise<string> {
  try {
    const text = await res.text();
    try {
      const data = JSON.parse(text);
      const detail = data?.detail;
      if (typeof detail === "string") return detail;
      if (Array.isArray(detail)) {
        return detail.map((d: any) => `${(d?.loc || []).filter((p: any) => p !== "body").join(".")}: ${d?.msg}`).join("; ");
      }
    } catch {
      /* not JSON */
    }
    return text || fallback;
  } catch {
    return fallback;
  }
}

async function send(path: string, init: RequestInit): Promise<Response> {
  assertApiPath(path);
  await ensureSignedIn();
  const attempt = () => {
    const headers = new Headers(init.headers);
    const token = accessToken();
    if (token) headers.set("Authorization", `Bearer ${token}`);
    headers.set("X-Request-ID", requestId());
    return fetch(path, { ...init, headers, credentials: "omit", cache: "no-store" });
  };
  let res = await attempt();
  if (res.status === 401 && typeof window !== "undefined") {
    forgetSession();
    if (await ensureSignedIn()) res = await attempt();
  }
  return res;
}

async function handle<T>(res: Response, method: string, path: string): Promise<T> {
  if (!res.ok) {
    const msg = res.status === 403 ? "You do not have permission to do that." : await errorMessage(res, `${method} ${path} failed (${res.status})`);
    const rid = res.headers.get("X-Request-ID");
    throw new ApiError(res.status, rid ? `${msg} (ref ${rid})` : msg, rid);
  }
  if (method !== "GET" && shouldLogChange(path)) logChange(`Saved ${path.replace("/api/", "")}`, path);
  return res.json() as Promise<T>;
}

export async function apiGet<T>(path: string): Promise<T> {
  return handle<T>(await send(path, { method: "GET" }), "GET", path);
}

export async function apiPost<T>(path: string, body: any, options?: { signal?: AbortSignal }): Promise<T> {
  const res = await send(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {}),
    signal: options?.signal
  });
  return handle<T>(res, "POST", path);
}

/** POST returning the raw Response (binary downloads such as exports). */
export async function apiPostRaw(path: string, body: any): Promise<Response> {
  const res = await send(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {})
  });
  if (!res.ok) throw new ApiError(res.status, await errorMessage(res, `POST ${path} failed (${res.status})`), res.headers.get("X-Request-ID"));
  return res;
}

export async function apiPatch<T>(path: string, body: any): Promise<T> {
  const res = await send(path, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {})
  });
  return handle<T>(res, "PATCH", path);
}

export async function apiPostForm<T>(path: string, formData: FormData): Promise<T> {
  return handle<T>(await send(path, { method: "POST", body: formData }), "POST", path);
}

/** Kept for compatibility with existing callers; sessions live in memory only. */
export function clearAuthToken(): void {
  forgetSession();
}

function shouldLogChange(path: string) {
  const lower = path.toLowerCase();
  return ["/uploads", "/settings", "/shrinkage", "/attrition", "/demand"].some((k) => lower.includes(k));
}
