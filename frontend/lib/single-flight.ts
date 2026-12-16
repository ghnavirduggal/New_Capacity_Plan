/**
 * One request at a time per key, shared by every caller that asks while it runs.
 *
 * The alert bell is mounted by each page, so clicking through three pages used to start three
 * tenant-wide alert calculations at once for one person; they used up that person's
 * calculation share and opening a plan was refused (review RC7-4). Callers that arrive while a
 * request is running get the same promise; the next call after it settles starts a new one.
 */
const running = new Map<string, Promise<unknown>>();

export function singleFlight<T>(key: string, run: () => Promise<T>): Promise<T> {
  const existing = running.get(key) as Promise<T> | undefined;
  if (existing) return existing;
  const p = run().finally(() => running.delete(key));
  running.set(key, p);
  return p;
}
