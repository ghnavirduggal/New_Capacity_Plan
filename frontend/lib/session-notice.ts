/** Warn this long before a sign-in ends. */
export const WARN_BEFORE_SECONDS = 300;

/** What to say about a sign-in with ``left`` seconds to go; null: nothing (or no end is known). */
export function sessionNotice(left: number | null): string | null {
  if (left === null || left > WARN_BEFORE_SECONDS) return null;
  if (left <= 0) return "Your sign-in has ended. Sign in again to go on; changes that were not saved are lost.";
  const minutes = Math.max(1, Math.round(left / 60));
  return `Your sign-in ends in ${left < 60 ? "less than a minute" : `about ${minutes} minute${minutes === 1 ? "" : "s"}`}. Save your work, then sign in again.`;
}
