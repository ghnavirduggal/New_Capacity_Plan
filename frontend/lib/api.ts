/**
 * API client. All calls are same-origin (`/api/...`); a Next.js proxy route forwards them to
 * the FastAPI service, so the browser never talks to the backend directly and
 * no CORS is needed. Every request carries the OIDC access token as a Bearer
 * header and a request ID for tracing; cookies are never sent.
 */
import { accessToken, ensureSignedIn, forgetSession } from "./auth";
import { logChange } from "./activity";
import { plainErrorText } from "./error-text";
import { createGate, retryDelayMs } from "./request-gate";

/** Window event fired after every successful write (detail: { path }). */
export const API_WRITE_EVENT = "cap:api-write";

export class ApiError extends Error {
  status: number;
  requestId: string | null;
  /** Structured error detail when the API sends an object (e.g. { code, message, conflicts }). */
  detail: any;
  constructor(status: number, message: string, requestId: string | null, detail: any = null) {
    super(message);
    this.status = status;
    this.requestId = requestId;
    this.detail = detail;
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

async function errorInfo(res: Response, fallback: string): Promise<{ message: string; detail: any }> {
  try {
    const text = await res.text();
    try {
      const data = JSON.parse(text);
      const detail = data?.detail;
      if (typeof detail === "string") return { message: detail, detail };
      if (Array.isArray(detail)) {
        return {
          message: detail.map((d: any) => `${(d?.loc || []).filter((p: any) => p !== "body").join(".")}: ${d?.msg}`).join("; "),
          detail
        };
      }
      if (detail && typeof detail === "object") return { message: String(detail.message || fallback), detail };
    } catch {
      /* not JSON */
    }
    return { message: plainErrorText(res.status, text, fallback), detail: null };
  } catch {
    return { message: fallback, detail: null };
  }
}

async function errorMessage(res: Response, fallback: string): Promise<string> {
  return (await errorInfo(res, fallback)).message;
}

// At most 3 requests of this tab in progress at once, under the server's 4 per user (RA12-6).
const gate = createGate(3);

async function send(path: string, init: RequestInit): Promise<Response> {
  assertApiPath(path);
  await ensureSignedIn();
  const attempt = () => gate(() => {
    const headers = new Headers(init.headers);
    const token = accessToken();
    if (token) headers.set("Authorization", `Bearer ${token}`);
    headers.set("X-Request-ID", requestId());
    return fetch(path, { ...init, headers, credentials: "omit", cache: "no-store" });
  });
  let res = await attempt();
  if (res.status === 401 && typeof window !== "undefined") {
    forgetSession();
    if (await ensureSignedIn()) res = await attempt();
  }
  // A short "busy / too many in progress" refusal (another tab, the alert bell) is tried again.
  for (let n = 0; ; n += 1) {
    const wait = retryDelayMs(res.status, res.headers.get("Retry-After"), n);
    if (wait === null || init.signal?.aborted) break;
    await new Promise((r) => setTimeout(r, wait));
    res = await attempt();
  }
  return res;
}

async function handle<T>(res: Response, method: string, path: string): Promise<T> {
  if (!res.ok) {
    const generic = res.status === 403 ? "You do not have permission to do that." : `${method} ${path} failed (${res.status})`;
    const info = await errorInfo(res, generic);
    // A 403 keeps the API's explanation when it gives one (e.g. "Only a tenant administrator can ...").
    const bare403 = typeof info.detail !== "string" || /^(insufficient permissions|forbidden|not authenticated)/i.test(info.message);
    const msg = res.status === 403 && bare403 ? generic : info.message;
    const rid = res.headers.get("X-Request-ID");
    throw new ApiError(res.status, rid ? `${msg} (ref ${rid})` : msg, rid, info.detail);
  }
  if (method !== "GET" && shouldLogChange(path)) logChange(`Saved ${path.replace("/api/", "")}`, path);
  if (method !== "GET" && typeof window !== "undefined") {
    // Lets a page refresh state the server may have changed as a side effect
    // (e.g. a plan edit sends an approved plan back to Draft).
    window.dispatchEvent(new CustomEvent(API_WRITE_EVENT, { detail: { path } }));
  }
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
