/**
 * Pure helpers for the same-origin API proxy (app/api/[...path]/route.ts),
 * kept free of Next.js imports so they can be unit tested with plain Node
 * (scripts/test-proxy-guard.mjs).
 */

/**
 * The client address to pass to the API, from the X-Forwarded-For list the web
 * server received.
 *
 * Entries are appended left to right by each proxy, so only the right-most
 * entries were written by machines we trust; anything to their left was sent by
 * the client and can be forged. `trustedHops` is the number of reverse proxies in
 * front of the web server that append to X-Forwarded-For (TRUSTED_PROXY_HOPS):
 * the client is the entry that the outermost trusted proxy appended, i.e. the
 * `trustedHops`-th from the right. With 0 (nothing in front of the web server)
 * the right-most entry is used: that is the socket peer Next.js fills in when the
 * client sent no header (a client that sends one can then choose its address, so
 * production should run behind at least one proxy that appends).
 */
export function clientAddress(xff: string | null | undefined, trustedHops: number): string {
  const parts = String(xff ?? "")
    .split(",")
    .map((p) => p.trim())
    .filter(Boolean);
  if (!parts.length) return "";
  const hops = Number.isFinite(trustedHops) && trustedHops > 0 ? Math.floor(trustedHops) : 1;
  const idx = Math.max(0, parts.length - hops);
  const addr = parts[idx];
  // Only something that looks like an IP address (v4 or v6) is forwarded.
  return /^[0-9a-fA-F:.]{2,45}$/.test(addr) ? addr : "";
}

export function intFromEnv(raw: string | undefined, fallback: number): number {
  const n = Number.parseInt(String(raw ?? ""), 10);
  return Number.isFinite(n) && n >= 0 ? n : fallback;
}

export class BodyTooLargeError extends Error {
  constructor() {
    super("Request body too large");
  }
}

/**
 * Pass a request body through while counting bytes; errors the stream as soon
 * as more than `limit` bytes have arrived, so the proxy never forwards (or
 * buffers) more than the API would accept, whatever the framing.
 */
export function limitBody(body: ReadableStream<Uint8Array>, limit: number, onTooLarge: () => void): ReadableStream<Uint8Array> {
  let seen = 0;
  return body.pipeThrough(
    new TransformStream<Uint8Array, Uint8Array>({
      transform(chunk, controller) {
        seen += chunk.byteLength;
        if (seen > limit) {
          onTooLarge();
          controller.error(new BodyTooLargeError());
          return;
        }
        controller.enqueue(chunk);
      }
    })
  );
}

/**
 * True when the Host header names this machine (localhost, 127.x, ::1). A build with
 * sign-in disabled (NEXT_PUBLIC_AUTH_DISABLED=true) makes every visitor a tenant admin,
 * so it only answers requests addressed to the local machine (review RA6-8). This stops a
 * browser from being pointed at it from a web page (DNS rebinding); it does NOT stop
 * someone who can connect, because they choose the Host header (review RA7-2). The real
 * boundary is that such a build only listens on 127.0.0.1 (npm run dev, compose ports).
 */
export function isLoopbackHost(host: string | null | undefined): boolean {
  let h = String(host ?? "").trim().toLowerCase();
  if (!h) return false;
  if (h.startsWith("[")) {
    const end = h.indexOf("]");
    if (end < 0) return false;
    h = h.slice(1, end);
  } else if (h.split(":").length === 2) {
    h = h.split(":")[0];
  }
  return h === "localhost" || h === "::1" || /^127(\.\d{1,3}){3}$/.test(h);
}

export const AUTH_DISABLED_REMOTE_MESSAGE =
  "This CAP-CONNECT build has sign-in disabled and only answers on localhost. " +
  "Deploy with a production configuration (see README, \"Pilot deployment\").";


/**
 * Request headers the web proxy passes to the API. Cookies never are. X-API-Key is the
 * documented header for feed pushes (RA9-5: it was dropped, so every push through the front
 * door got 401).
 */
export const FORWARD_REQUEST_HEADERS = ["authorization", "x-api-key", "content-type", "accept", "x-request-id"] as const;
