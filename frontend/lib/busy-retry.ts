/**
 * Retry a request that the server refused because it is busy (429 "you already have
 * calculations running", 503 "busy, retry"), instead of showing an error at once.
 *
 * Review RC7-4: right after a restart, opening a plan could fail with "You already have
 * calculations running" while the alert bell was still calculating. The calculation share frees
 * up within seconds, so waiting briefly and trying again is what the user would do anyway.
 */
export async function retryWhenBusy<T>(run: () => Promise<T>, delaysMs: number[] = [2000, 5000],
                                       sleep: (ms: number) => Promise<void> = (ms) => new Promise((r) => setTimeout(r, ms))): Promise<T> {
  for (let attempt = 0; ; attempt += 1) {
    try {
      return await run();
    } catch (err: any) {
      const status = Number(err?.status);
      if ((status !== 429 && status !== 503) || attempt >= delaysMs.length) throw err;
      await sleep(delaysMs[attempt]);
    }
  }
}
