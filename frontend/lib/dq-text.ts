export type DqResult = { status?: string; issues?: Array<{ severity?: string; message: string }> };

/** The blocking problems of a preview, as one sentence, or "" (RC12-4: the preview used to say
 * only "Loaded 7 rows." and the save was then refused). */
export function blockingText(dq?: DqResult | null): string {
  if (dq?.status !== "blocked") return "";
  return (dq.issues ?? []).filter((i) => (i.severity ?? "error") === "error").map((i) => i.message).join(" ");
}
