/**
 * Same-origin API proxy. The browser only ever calls /api/* on this host; this
 * route forwards each request to the FastAPI service on the private network.
 *
 * BACKEND_URL is read per request at RUNTIME (Next.js rewrites are fixed at
 * build time, which would bake in the wrong address for containers).
 * Only the headers the API needs are forwarded; cookies are never sent.
 */
import type { NextRequest } from "next/server";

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
  const fwd = req.headers.get("x-forwarded-for");
  if (fwd) headers.set("x-forwarded-for", fwd.split(",")[0].trim());

  const hasBody = !["GET", "HEAD"].includes(req.method);
  let upstream: Response;
  try {
    upstream = await fetch(target, {
      method: req.method,
      headers,
      body: hasBody ? req.body : undefined,
      // Required by Node's fetch when streaming a request body.
      ...(hasBody ? ({ duplex: "half" } as Record<string, unknown>) : {}),
      redirect: "manual",
      cache: "no-store"
    });
  } catch {
    return Response.json({ detail: "The API is not reachable right now." }, { status: 502 });
  }

  const out = new Headers();
  upstream.headers.forEach((value, key) => {
    if (!DROP_RESPONSE_HEADERS.has(key.toLowerCase())) out.set(key, value);
  });
  return new Response(upstream.body, { status: upstream.status, statusText: upstream.statusText, headers: out });
}

export { proxy as GET, proxy as POST, proxy as PATCH, proxy as PUT, proxy as DELETE };
