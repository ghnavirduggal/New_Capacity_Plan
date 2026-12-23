/** The business areas a new API key is for, exactly as typed (RD12-4, decision: a blank field
 * silently made an all-areas key). "*" alone means every business area; blank means nothing was
 * chosen, which the form does not send and the API refuses. */
export function keyBusinessAreas(typed: string): string[] {
  const t = String(typed ?? "").trim();
  if (t === "*") return ["*"];
  return t.split(",").map((b) => b.trim()).filter(Boolean);
}
