import { NextResponse, type NextRequest } from "next/server";
import { AUTH_DISABLED_REMOTE_MESSAGE, isLoopbackHost } from "./lib/proxy-guard";

/**
 * Per-request Content-Security-Policy with a nonce, so only scripts emitted by
 * Next.js itself can run (no inline/injected scripts). API calls are proxied
 * by the /api route handler and are excluded here; the API sets its own headers.
 */
export function proxy(request: NextRequest) {
  if (process.env.NEXT_PUBLIC_AUTH_DISABLED === "true" && !isLoopbackHost(request.headers.get("host"))) {
    return new NextResponse(AUTH_DISABLED_REMOTE_MESSAGE, { status: 403, headers: { "Content-Type": "text/plain" } });
  }
  const nonce = Buffer.from(crypto.randomUUID()).toString("base64");
  const dev = process.env.NODE_ENV !== "production";
  const idp = process.env.NEXT_PUBLIC_OIDC_AUTHORITY ? new URL(process.env.NEXT_PUBLIC_OIDC_AUTHORITY).origin : "";
  const csp = [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${dev ? " 'unsafe-eval'" : ""}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "font-src 'self' data:",
    `connect-src 'self'${idp ? ` ${idp}` : ""}${dev ? " ws:" : ""}`,
    `frame-src ${idp || "'none'"}`,
    `form-action 'self'${idp ? ` ${idp}` : ""}`,
    "frame-ancestors 'none'",
    "base-uri 'none'",
    "object-src 'none'"
  ].join("; ");

  const requestHeaders = new Headers(request.headers);
  requestHeaders.set("x-nonce", nonce);
  requestHeaders.set("Content-Security-Policy", csp);
  const response = NextResponse.next({ request: { headers: requestHeaders } });
  response.headers.set("Content-Security-Policy", csp);
  response.headers.set("Cache-Control", "no-store");
  return response;
}

export const config = {
  matcher: [{ source: "/((?!api/|_next/static|_next/image|assets/|favicon).*)" }]
};
