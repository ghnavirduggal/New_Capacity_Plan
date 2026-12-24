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
    if (!role || !cls) errors.push(`line ${i + 1}`);   // a name in another alphabet is refused by the save
    else mapping[role] = cls;
  });
  return { mapping, errors };
}

export function formatRoleMapping(mapping: unknown): string {
  if (!mapping || typeof mapping !== "object") return "";
  const label: Record<string, string> = { agent: "agent", sme: "SME", team_leader: "team leader", support: "support" };
  return Object.entries(mapping as Record<string, string>).map(([r, c]) => `${r} = ${label[c] ?? c}`).join("\n");
}

type RosterRow = Record<string, any>;
const TEAM_FIELDS = ["biz_area", "sub_biz_area", "lob", "site"] as const;

/** Why a transfer or promotion form cannot be applied yet; null when it can. ``choices``: what the
 * new business area offers (a level with nothing to choose from may stay blank). */
export function moveProblem(form: RosterRow, kind: "transfer" | "promotion" | "both",
  choices: { sub_business_areas: string[]; channels: string[]; sites: string[] }): string | null {
  const temporary = (kind === "promotion" ? form.promo_type : form.transfer_type) === "interim";
  if (kind !== "promotion" && form.biz_area) {
    const open = [[form.sub_biz_area, choices.sub_business_areas, "sub business area"], [form.lob, choices.channels, "channel"],
      [form.site, choices.sites, "site"]].filter(([value, list]) => !value && list.length).map(([, , name]) => name);
    if (open.length) return `Choose the ${open.join(", ")} in the new business area too.`;
  }
  if (kind !== "transfer" && !form.role) return "Choose the new role.";
  if (temporary && !form.date_from) return "Choose the effective date of a temporary move.";
  if (temporary && form.date_to && form.date_to <= form.date_from) return "The return or stop date must be after the effective date.";
  return null;
}

/** Is the temporary move saved on this row over by ``date``? */
const isBack = (end: unknown, date: string) => Boolean(end) && String(end) <= date;

/**
 * A transfer applied to a roster row. A temporary one keeps the old team in ``old_*``: the plan
 * counts the agent there again from the return date (backend calc/engine.py _roster_periods).
 * ``plan``: the plan's own scope, for a row that does not name its team.
 */
export function applyTransfer(old: RosterRow, form: RosterRow, plan: RosterRow): RosterRow {
  const row = { ...old };
  const interim = form.transfer_type === "interim";
  const scope: RosterRow = { biz_area: plan.business_area, sub_biz_area: plan.sub_business_area, lob: plan.channel, site: plan.site };
  // After an earlier temporary transfer has ended, the agent is in the old team again.
  const returned = row.old_biz_area && isBack(row.transfer_return_date, form.date_from || "");
  const now = (field: string) => (returned ? row[`old_${field}`] : row[field]) || "";
  const before = Object.fromEntries([...TEAM_FIELDS.map((f) => [f, now(f) || scope[f] || ""]),
    ["class_ref", now("class_ref")], ["training_start", now("training_start")]]);
  for (const field of [...TEAM_FIELDS, "class_ref", "training_start"]) row[`old_${field}`] = interim ? before[field] : "";
  for (const field of TEAM_FIELDS) {
    // Another business area: a level left blank is unknown there, never the old team's.
    row[field] = form[field] || (form.biz_area ? "" : returned ? before[field] : row[field]);
  }
  if (form.new_class && form.class_ref) {
    row.class_ref = form.class_ref;
    if (form.date_from) row.training_start = form.date_from;
  }
  row.transfer_date = form.date_from || "";
  row.transfer_return_date = (interim && form.date_to) || "";
  row.current_status = interim ? "Interim Transfer" : "Transferred";
  row.work_status = row.current_status;
  return row;
}

/** A promotion applied to a roster row; a temporary one keeps the old role in ``old_role``. */
export function applyPromotion(old: RosterRow, form: RosterRow): RosterRow {
  const row = { ...old };
  const interim = form.promo_type === "interim";
  const before = row.old_role && isBack(row.promotion_stop_date, form.date_from || "") ? row.old_role : row.role;
  row.old_role = interim ? before || "Agent" : "";
  row.role = form.role || row.role;
  row.promotion_date = form.date_from || "";
  row.promotion_stop_date = (interim && form.date_to) || "";
  row.current_status = interim ? "Promotion (Temp)" : "Promotion";
  row.work_status = "Production";
  return row;
}
