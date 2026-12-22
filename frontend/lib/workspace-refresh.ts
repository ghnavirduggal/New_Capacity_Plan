/** Ids of the stale cards that can be refreshed, those of the business area on screen first. */
export function staleFirst(plans: Record<string, { stale?: boolean; refreshable?: boolean; business_area?: string }>, ba: string): number[] {
  const ids = Object.entries(plans).filter(([, v]) => v?.stale && v?.refreshable);
  const here = (v: { business_area?: string }) => (ba && (v.business_area ?? "").toLowerCase() === ba.toLowerCase() ? 0 : 1);
  return ids.sort((a, b) => here(a[1]) - here(b[1])).map(([id]) => Number(id));
}
