/** The part of a toast message that says what happened, without the request reference: two
 * loaders failing with "Plan not found (ref a1)" and "Plan not found (ref b2)" are one message
 * (RC12-1: every API error carries its own reference, so the de-dup never matched). */
export function toastKey(message: string): string {
  return String(message ?? "").replace(/\s*\(ref [^)]*\)\s*$/i, "").trim();
}
