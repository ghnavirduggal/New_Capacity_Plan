// Accessibility check (WCAG 2.1 A/AA with axe-core) of the main pages, light and dark,
// desktop and phone widths, against a running app. Exits 1 on any
// violation, or when there is no plan page to check.
//   BASE_URL=http://localhost:3000 node scripts/a11y.mjs
// Review RC6-3: a contrast regression on the plan cards shipped because nothing in CI
// looked at the rendered pages.
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { chromium } from "playwright";

const require = createRequire(import.meta.url);
const AXE = readFileSync(require.resolve("axe-core/axe.min.js"), "utf8");
const BASE = (process.env.BASE_URL || "http://localhost:3000").replace(/\/$/, "");
const API = (process.env.API_URL || "http://localhost:8000").replace(/\/$/, "");
const PAGES = ["/", "/planning", "/rollup", "/ops", "/settings", "/admin", "/help", "/shrinkage", "/roster", "/new-hire", "/staffing"];
const THEMES = ["light", "dark"];
const WIDTHS = [1440, 390];
const problems = [];

async function planPage() {
  try {
    const r = await fetch(`${API}/api/planning/plan?status=active`);
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const plans = (await r.json()).plans || [];
    if (!plans.length) throw new Error("there are no plans");
    return [`/plan/${plans[0].id}`];
  } catch (e) {
    problems.push(`no plan page checked: ${e.message}`);   // never skip the plan page silently (B17-30)
    return [];
  }
}

const browser = await chromium.launch();
let checked = 0;
for (const path of [...PAGES, ...(await planPage())]) {
  for (const theme of THEMES) {
    for (const width of WIDTHS) {
      const ctx = await browser.newContext({ viewport: { width, height: 900 } });
      await ctx.addInitScript((t) => window.localStorage.setItem("cap.theme", t), theme);
      const page = await ctx.newPage();
      await page.goto(BASE + path, { waitUntil: "networkidle", timeout: 120000 });
      await page.waitForTimeout(800);
      await page.addScriptTag({ content: AXE });
      const violations = await page.evaluate(async () => {
        const res = await window.axe.run(document, { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"] } });
        return res.violations.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodes.slice(0, 3).map((n) => n.target.join(" ")) }));
      });
      checked += 1;
      for (const v of violations) problems.push(`${path} [${theme}, ${width}px] ${v.id} (${v.impact}): ${v.nodes.join(" | ")}`);
      await ctx.close();
    }
  }
}
await browser.close();
console.log(`axe: ${checked} page views checked, ${problems.length} problem(s)`);
for (const p of problems) console.log("  " + p);
process.exit(problems.length ? 1 : 0);
