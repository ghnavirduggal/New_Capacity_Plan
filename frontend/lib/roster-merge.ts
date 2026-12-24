type Row = Record<string, any>;

const text = (v: unknown) => String(v ?? "").trim().toLowerCase();
const filled = (v: unknown) => text(v) !== "";

/** Uploaded people put into a plan's roster. A person already there is updated (a cell left blank in
 * the file keeps its value): matched by BRID, or, when the file gives none, by name. A row with
 * neither is the same person when all it says is already there. Each roster row is used once per
 * file without a BRID, so two people of the same name stay two. */
export function mergeRoster(current: Row[], uploaded: Row[]): { rows: Row[]; added: number; updated: number } {
  const rows = [...current];
  const byBrid = new Map<string, number>();
  const byName = new Map<string, number[]>();
  current.forEach((r, i) => {
    if (filled(r?.brid)) byBrid.set(text(r.brid), i);
    if (filled(r?.name)) byName.set(text(r.name), [...(byName.get(text(r.name)) ?? []), i]);
  });
  const used = new Set<number>();
  let added = 0;
  let updated = 0;
  for (const r of uploaded) {
    const given = Object.entries(r).filter(([, v]) => filled(v));
    let at: number | undefined;
    if (filled(r.brid)) at = byBrid.get(text(r.brid));
    else if (filled(r.name)) at = byName.get(text(r.name))?.find((i) => !used.has(i));
    else at = current.findIndex((c, i) => !used.has(i) && !filled(c?.brid) && !filled(c?.name) && given.every(([k, v]) => text(c?.[k]) === text(v)));
    if (at !== undefined && at >= 0) {
      rows[at] = { ...rows[at], ...Object.fromEntries(given) };
      used.add(at);
      updated += 1;
    } else {
      if (filled(r.brid)) byBrid.set(text(r.brid), rows.length);
      rows.push(r);
      added += 1;
    }
  }
  return { rows, added, updated };
}
