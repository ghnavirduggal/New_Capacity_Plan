/**
 * Keeps one browser tab inside the server's in-flight limits (review RA12-6: 4 requests per
 * user in progress at once, decided after round 12). A page that opens with many parallel
 * loaders (a plan fires about nine) queues them here instead of having some refused, and a
 * request the server still refuses as "too many in progress" is tried again shortly.
 */

/** At most ``max`` calls of ``run`` at once; the rest wait their turn, first come first served. */
export function createGate(max: number) {
  let active = 0;
  const waiting: Array<() => void> = [];
  return async function run<T>(fn: () => Promise<T>): Promise<T> {
    // Re-checked after waking (review on #137): a call that arrived between the release and the
    // wake-up may have taken the slot, and the tab must never exceed ``max``.
    while (active >= max) await new Promise<void>((resolve) => waiting.push(resolve));
    active += 1;
    try {
      return await fn();
    } finally {
      active -= 1;
      waiting.shift()?.();
    }
  };
}

/** Milliseconds to wait before trying a refused request again, or null to give up. Only a short
 * busy refusal (429 or 503 with Retry-After of at most 5 s: "too many in progress", "calculations
 * running", "busy") is retried; a rate limit (Retry-After 60) is not. */
export function retryDelayMs(status: number, retryAfter: string | null, attempt: number, maxAttempts = 3): number | null {
  if ((status !== 429 && status !== 503) || attempt >= maxAttempts) return null;
  const seconds = Number(retryAfter);
  if (!Number.isFinite(seconds) || seconds <= 0 || seconds > 5) return null;
  return seconds * 1000 + Math.floor(Math.random() * 400);
}
