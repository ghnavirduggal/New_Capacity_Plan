type Dict = Record<string, unknown>;
const isDict = (v: unknown): v is Dict => typeof v === "object" && v !== null && !Array.isArray(v);

/** ``defaults`` with every value ``own`` sets itself put back over it, level by level. */
export function withOwn(defaults: Dict, own: unknown): Dict {
  if (!isDict(own)) return defaults;
  return Object.fromEntries(Object.entries(defaults).map(([k, v]) => {
    const mine = own[k];
    if (mine === undefined) return [k, v];
    return [k, isDict(v) && isDict(mine) ? withOwn(v, mine) : mine];
  }));
}
