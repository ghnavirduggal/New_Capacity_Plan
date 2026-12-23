/**
 * FT/PT status read by whole words, the same rule as backend app/calc/roles.py ftpt_class
 * (review RB11-4: "Permanent" started with "p" and halved the agent; the roster action used
 * /part/i). Both sides are checked against backend/tests/fixtures/ftpt_cases.json.
 */
export function ftptClass(value: unknown): "ft" | "pt" | null {
  const s = String(value ?? "").toLowerCase().replace(/\b([pf])\s*\/\s*t\b/g, "$1t");
  const toks = new Set(s.match(/[a-z]+/g) ?? []);
  const pt = ["pt", "part", "parttime"].some((t) => toks.has(t));
  const ft = ["ft", "full", "fulltime"].some((t) => toks.has(t));
  if (pt && !ft) return "pt";
  if (ft && !pt) return "ft";
  return null;
}

/** Role mapping (Settings): one "Role name = class" per line. */
export const ROLE_CLASSES = ["agent", "sme", "team_leader", "support"] as const;
const CLASS_WORDS: Record<string, (typeof ROLE_CLASSES)[number]> = {
  agent: "agent", sme: "sme", "team leader": "team_leader", team_leader: "team_leader", tl: "team_leader",
  support: "support",
};

export function parseRoleMapping(text: string): { mapping: Record<string, string>; errors: string[] } {
  const mapping: Record<string, string> = {};
  const errors: string[] = [];
  text.split(/\r?\n/).forEach((line, i) => {
    if (!line.trim()) return;
    const at = line.lastIndexOf("=");
    const role = at > 0 ? line.slice(0, at).trim() : "";
    const cls = CLASS_WORDS[(at > 0 ? line.slice(at + 1) : "").trim().toLowerCase().replace(/\s+/g, " ")];
    if (!role || !cls) errors.push(`line ${i + 1}`);
    else mapping[role] = cls;
  });
  return { mapping, errors };
}

export function formatRoleMapping(mapping: unknown): string {
  if (!mapping || typeof mapping !== "object") return "";
  const label: Record<string, string> = { agent: "agent", sme: "SME", team_leader: "team leader", support: "support" };
  return Object.entries(mapping as Record<string, string>).map(([r, c]) => `${r} = ${label[c] ?? c}`).join("\n");
}
