/** Uploaded weekly rows -> the lines of a chart. */
export function lineFromRows(rows: Array<Record<string, any>>, xKey: string, yKey: string, label: string) {
  if (!rows.length) return null;
  // Uploads hold one row per week for each channel / program / sub-area: draw one line per
  // group over the union of weeks, so lines never zig-zag between groups or hide one another.
  const groupOf = (row: Record<string, any>) => {
    const sba = String(row?.sub_business_area ?? "").trim();
    return [row?.channel, row?.program, sba.toLowerCase() === "all" ? "" : sba]
      .map((v) => String(v ?? "").trim()).filter(Boolean).join(" · ") || label;
  };
  const x = [...new Set(rows.map((row) => String(row?.[xKey] ?? "")))].sort();
  const groups = new Map<string, Map<string, number | null>>();
  rows.forEach((row) => {
    const g = groupOf(row);
    if (!groups.has(g)) groups.set(g, new Map());
    const y = row?.[yKey];
    // No figure is a gap in the line, not 0 %.
    groups.get(g)!.set(String(row?.[xKey] ?? ""), y === null || y === undefined || y === "" ? null : Number(y));
  });
  return {
    x,
    series: [...groups.entries()].map(([name, byX]) => ({
      name: groups.size > 1 ? `${label}: ${name}` : label,
      points: x.map((val) => ({ x: val, y: byX.get(val) ?? null }))
    }))
  };
}
