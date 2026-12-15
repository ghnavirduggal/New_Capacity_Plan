/**
 * Same-origin API proxy. The browser only ever calls /api/* on this host; this
 * route forwards each request to the FastAPI service on the private network.
 *
 * BACKEND_URL is read per request at RUNTIME (Next.js rewrites are fixed at
 * build time, which would bake in the wrong address for containers).
 * Only the headers the API needs are forwarded; cookies are never sent.
 *
 * Request bodies are capped here too (MAX_BODY_BYTES, default 25 MB): a declared
 * Content-Length over the cap gets 413 at once, and a streamed (chunked) body is
 * counted as it passes and cut off at the cap. The client address sent to the API
 * is taken from X-Forwarded-For counting TRUSTED_PROXY_HOPS from the right (see
 * lib/proxy-guard.ts), never the client-controlled left-most entry.
 */
import type { NextRequest } from "next/server";
import { AUTH_DISABLED_REMOTE_MESSAGE, clientAddress, intFromEnv, isLoopbackHost, limitBody } from "../../../lib/proxy-guard";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const FORWARD_REQUEST_HEADERS = ["authorization", "content-type", "accept", "x-request-id"];
const DROP_RESPONSE_HEADERS = new Set(["connection", "keep-alive", "transfer-encoding", "content-encoding", "content-length"]);

function backendBase(): string {
  const raw = process.env.BACKEND_URL || "http://127.0.0.1:8000";
  const url = new URL(raw);
  if (url.protocol !== "http:" && url.protocol !== "https:") throw new Error("BACKEND_URL must be http(s)");
  return url.origin;
}

async function proxy(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }): Promise<Response> {
  if (process.env.NEXT_PUBLIC_AUTH_DISABLED === "true" && !isLoopbackHost(req.headers.get("host"))) {
    return new Response(AUTH_DISABLED_REMOTE_MESSAGE, { status: 403, headers: { "Content-Type": "text/plain" } });
  }
  const { path } = await ctx.params;
  // Reject traversal or encoded slashes; segments are re-encoded individually.
  if (!path?.length || path.some((p) => p === ".." || p === "." || p.includes("/") || p.includes("\\"))) {
    return Response.json({ detail: "Not found" }, { status: 404 });
  }
  const target = `${backendBase()}/api/${path.map(encodeURIComponent).join("/")}${req.nextUrl.search}`;

  const headers = new Headers();
  for (const name of FORWARD_REQUEST_HEADERS) {
    const v = req.headers.get(name);
    if (v) headers.set(name, v);
  }
  const client = clientAddress(req.headers.get("x-forwarded-for"), intFromEnv(process.env.TRUSTED_PROXY_HOPS, 1));
  if (client) headers.set("x-forwarded-for", client);

  const maxBody = intFromEnv(process.env.MAX_BODY_BYTES, 25 * 1024 * 1024);
  const tooLarge = () => Response.json({ detail: "Request body too large" }, { status: 413 });
  const declared = req.headers.get("content-length");
  if (declared !== null) {
    const n = Number(declared);
    if (!/^\d+$/.test(declared.trim()) || !Number.isSafeInteger(n)) return Response.json({ detail: "Invalid Content-Length" }, { status: 400 });
    if (n > maxBody) return tooLarge();
    headers.set("content-length", String(n));
  }

  const hasBody = !["GET", "HEAD"].includes(req.method) && req.body !== null;
  let overLimit = false;
  const body = hasBody && req.body ? limitBody(req.body, maxBody, () => { overLimit = true; }) : undefined;
  let upstream: Response;
  try {
    upstream = await fetch(target, {
      method: req.method,
      headers,
      body,
      // Required by Node's fetch when streaming a request body.
      ...(hasBody ? ({ duplex: "half" } as Record<string, unknown>) : {}),
      redirect: "manual",
      cache: "no-store"
    });
  } catch {
    if (overLimit) return tooLarge();
    return Response.json({ detail: "The API is not reachable right now." }, { status: 502 });
  }

  const out = new Headers();
  upstream.headers.forEach((value, key) => {
    if (!DROP_RESPONSE_HEADERS.has(key.toLowerCase())) out.set(key, value);
  });
  return new Response(upstream.body, { status: upstream.status, statusText: upstream.statusText, headers: out });
}

export { proxy as GET, proxy as POST, proxy as PATCH, proxy as PUT, proxy as DELETE };
