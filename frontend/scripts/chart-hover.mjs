// Chart hover under the page's CSS zoom (review RC8-1, fixed by #90): the period a chart shows
// must be the one under the pointer, up to the last period. Checks a plan's supply/demand
// chart, the roll-up chart and the first Ops chart in a running app. Exits 1 on a mismatch.
//   BASE_URL=http://localhost:3000 API_URL=http://localhost:8000 node scripts/chart-hover.mjs
import { chromium } from "playwright";

const BASE = (process.env.BASE_URL || "http://localhost:3000").replace(/\/$/, "");
const API = (process.env.API_URL || "http://localhost:8000").replace(/\/$/, "");
const PAD_LEFT = 48;     // SupplyDemandChart PAD
const PAD_RIGHT = 16;
const problems = [];
let checked = 0;

async function planPaths() {
  try {
    const res = await fetch(`${API}/api/planning/plan?status=active`, { signal: AbortSignal.timeout(15000) });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const plans = (await res.json()).plans || [];
    return plans.slice(0, 5).map((p) => `/plan/${p.id}`);
  } catch (e) {
    problems.push(`plan list unavailable: ${e.message}`);   // never skip the plan check silently
    return [];
  }
}

async function supplyDemand(page, path) {
  if (!(await page.locator(".sd-plot").count())) {
    const toggle = page.getByRole("button", { name: "Chart", exact: true }).first();   // plan page: Table | Chart
    if (await toggle.count()) {
      await toggle.click();
      await page.waitForTimeout(800);
    }
  }
  const plot = page.locator(".sd-plot").first();
  if (!(await plot.count())) return false;
  await plot.scrollIntoViewIfNeeded();
  const info = await plot.evaluate((el) => {
    const svg = el.querySelector("svg");
    const n = Number((el.getAttribute("aria-label") || "").match(/(\d+) periods/)?.[1] || 0);
    return { width: Number(svg?.getAttribute("width") || 0), n };
  });
  if (info.n < 2) return;
  const box = await plot.boundingBox();
  if (!box) { problems.push(`${path}: the chart has no size on screen`); return false; }
  const scale = box.width / info.width;                     // screen px per chart px (the zoom)
  const plotW = info.width - PAD_LEFT - PAD_RIGHT;
  const step = (plotW / (info.n - 1)) * scale;
  for (const f of [0.1, 0.5, 0.9, 1]) {
    // f = 1: one screen pixel inside the plot's right edge, where the last period is drawn.
    const px = box.x + (PAD_LEFT + plotW * f) * scale - (f === 1 ? 1 : 0);
    await page.mouse.move(px, box.y + box.height / 2);
    await page.waitForTimeout(120);
    const cur = page.locator(".sd-plot .sd-cursor").first();
    if (!(await cur.count())) { problems.push(`${path}: no cursor at ${f * 100}%`); continue; }
    const cb = await cur.boundingBox();
    if (!cb) { problems.push(`${path}: the cursor has no size at ${f * 100}%`); continue; }
    const off = Math.abs(cb.x + cb.width / 2 - px);
    checked += 1;
    if (off > step / 2 + 2) problems.push(`${path}: cursor ${off.toFixed(0)} px from the pointer at ${f * 100}% (step ${step.toFixed(0)} px)`);
    if (f === 1) {
      const x1 = Number(await cur.getAttribute("x1"));
      if (Math.abs(x1 - (info.width - PAD_RIGHT)) > 0.5) problems.push(`${path}: the pointer at the right edge does not reach the last period`);
    }
  }
  await page.mouse.move(0, 0);
  return true;
}

async function echart(page, path) {
  const c = page.locator(".echart-canvas[data-categories]").first();
  if (!(await c.count())) return;
  await c.scrollIntoViewIfNeeded();
  await page.waitForTimeout(400);
  const want = Number(await c.getAttribute("data-categories"));
  const box = await c.boundingBox();
  if (!box) { problems.push(`${path}: the first chart has no size on screen`); return; }
  const seen = [];
  for (let x = 2; x < box.width - 1; x += 3) {
    await page.mouse.move(box.x + x, box.y + box.height * 0.5);
    const tip = await c.evaluate((el) => {
      const ds = [...el.querySelectorAll("div")].filter((d) => d.style.position === "absolute" && d.style.display !== "none"
        && d.innerText.trim() && getComputedStyle(d).opacity !== "0");
      return ds.length ? ds[ds.length - 1].innerText.split("\n")[0] : null;
    });
    if (tip && seen.at(-1) !== tip) seen.push(tip);
  }
  const distinct = new Set(seen).size;
  if (!(want > 0)) { problems.push(`${path}: the first chart reports no categories (data-categories=${want})`); return; }
  checked += 1;
  if (distinct < want) problems.push(`${path}: hovering reached ${distinct} of ${want} periods of the first chart`);
}

const browser = await chromium.launch();
async function visit(path, fn) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  try {
    await page.goto(BASE + path, { waitUntil: "networkidle", timeout: 120000 });
    await page.waitForTimeout(1500);
    return await fn(page, path);
  } catch (e) {
    problems.push(`${path}: ${e.message.split("\n")[0]}`);
    return false;   // recorded; try the next plan
  } finally {
    await page.close();
  }
}
try {
  let planChecked = false;
  for (const path of await planPaths()) {
    if (await visit(path, supplyDemand)) { planChecked = true; break; }   // the first plan with data draws a chart
  }
  if (!planChecked) problems.push("no plan drew a supply/demand chart to check");
  await visit("/rollup", supplyDemand);
  await visit("/ops", echart);
} finally {
  await browser.close();
}
console.log(`chart hover: ${checked} checks, ${problems.length} problem(s)`);
for (const p of problems) console.log("  " + p);
process.exit(problems.length || !checked ? 1 : 0);
