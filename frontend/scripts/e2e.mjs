// The main journey of a planner in a real browser, against a running app: upload, plan, compare,
// export. Every step goes through the pages, and the figures are the worked example of
// docs/specs/0006 (calculated by hand, never copied from the app). Exits 1 at the first failure, with a
// screenshot in E2E_OUT.
//   BASE_URL=http://localhost:3000 API_URL=http://localhost:8000 node scripts/e2e.mjs
// Only for a development app with sign-in disabled: it adds a business area of its own on every run.
import assert from "node:assert/strict";
import { mkdirSync, readFileSync } from "node:fs";
import { inflateRawSync } from "node:zlib";
import { chromium } from "playwright";

const BASE = (process.env.BASE_URL || "http://localhost:3000").replace(/\/$/, "");
const API = (process.env.API_URL || "http://localhost:8000").replace(/\/$/, "");
const OUT = process.env.E2E_OUT || "e2e-out";
if (!/^http:\/\/(localhost|127\.0\.0\.1)(:|$)/.test(API)) {
  console.error("e2e only talks to a local app: it adds plans and uploads data");
  process.exit(2);
}

// --- The data -------------------------------------------------------------------------------
const pad = (n) => String(n).padStart(2, "0");
const iso = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
/** The Monday k weeks from this week's. */
const week = (k) => {
  const d = new Date();
  return iso(new Date(d.getFullYear(), d.getMonth(), d.getDate() - ((d.getDay() + 6) % 7) + 7 * k));
};
const RUN = Date.now().toString(36);
const BA = `E2E ${RUN}`;
const SBA = "Claims";
const CHANNEL = "Back Office";
const PLAN = `Journey ${RUN}`;
const COPY = `Journey copy ${RUN}`;
const WEEKS = [-3, -2, -1, 0, 1, 2, 3, 4].map(week);
const csv = (name, rows) => ({ name, mimeType: "text/csv", buffer: Buffer.from(rows.map((r) => r.join(",")).join("\n")) });

// --- Small helpers --------------------------------------------------------------------------
async function until(what, check, ms = 20000) {
  const end = Date.now() + ms;
  let last;
  for (;;) {
    try { return await check(); } catch (e) { last = e; }
    if (Date.now() > end) throw new Error(`${what}: ${last.message}`);
    await new Promise((r) => setTimeout(r, 200));
  }
}

/** The text files of a zip (an .xlsx is one), by name. */
function unzip(buf) {
  const files = {};
  const end = buf.lastIndexOf(Buffer.from("PK\x05\x06", "latin1"));
  let at = buf.readUInt32LE(end + 16);
  for (let i = buf.readUInt16LE(end + 10); i > 0; i -= 1) {
    const [method, size, nameLen, extra, comment, start] = [buf.readUInt16LE(at + 10), buf.readUInt32LE(at + 20), buf.readUInt16LE(at + 28),
      buf.readUInt16LE(at + 30), buf.readUInt16LE(at + 32), buf.readUInt32LE(at + 42)];
    const from = start + 30 + buf.readUInt16LE(start + 26) + buf.readUInt16LE(start + 28);
    const data = buf.subarray(from, from + size);
    files[buf.toString("utf8", at + 46, at + 46 + nameLen)] = (method ? inflateRawSync(data) : data).toString("utf8");
    at += 46 + nameLen + extra + comment;
  }
  return files;
}

/** Every sheet of a workbook as rows of cell values. */
function sheets(buf) {
  const files = unzip(buf);
  const text = (xml) => [...xml.matchAll(/<t[^>]*>([^<]*)<\/t>/g)].map((m) => m[1]).join("");
  const shared = [...(files["xl/sharedStrings.xml"] ?? "").matchAll(/<si>(.*?)<\/si>/gs)].map((m) => text(m[1]));
  return Object.entries(files).filter(([n]) => n.startsWith("xl/worksheets/sheet")).map(([, xml]) =>
    [...xml.matchAll(/<row[^>]*>(.*?)<\/row>/gs)].map((r) => [...r[1].matchAll(/<c ([^>]*?)(?:\/>|>(.*?)<\/c>)/gs)].map(([, attrs, body = ""]) => {
      const v = body.match(/<v>([^<]*)<\/v>/)?.[1];
      return /t="s"/.test(attrs) ? shared[Number(v)] : v ?? text(body);
    })));
}

const browser = await chromium.launch();
const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true })).newPage();
page.setDefaultTimeout(20000);
const pageErrors = [];
page.on("pageerror", (e) => pageErrors.push(String(e)));

const button = (name, root = page) => root.getByRole("button", { name, exact: typeof name === "string" }).first();
const dialog = () => page.locator("[role=dialog], [role=alertdialog]").last();
const open = (path) => page.goto(BASE + path, { waitUntil: "networkidle", timeout: 60000 });
// Every message the app shows, kept after it has gone from the screen.
const messages = [];
await page.exposeFunction("e2eMessage", (text) => messages.push(text));
await page.addInitScript(() => {
  new MutationObserver((changes) => changes.forEach((c) => c.addedNodes.forEach((n) => {
    if (n.nodeType === 1 && n.matches(".toast, .toast *")) window.e2eMessage(n.closest(".toast").innerText);
    else if (n.nodeType === 1) n.querySelectorAll(".toast").forEach((t) => window.e2eMessage(t.innerText));
  }))).observe(document, { childList: true, subtree: true });
});
/** Waits for a message that came after the last one waited for. */
const toast = (text) => until(`message ${text}`, async () => {
  assert.match(messages.join("\n"), text);
  messages.length = 0;
});
/** A person cannot type while the page says "Processing": wait for it to finish, as they would. */
const ready = () => until("the page has finished loading", async () => assert.equal(await page.locator(".global-loader.active").count(), 0));
/** The select under a field's label (Settings and Shrinkage label theirs with a plain div). */
const fieldSelect = (root, label) => root.locator(`xpath=.//div[normalize-space(text())="${label}"]/following-sibling::select`).first();

/** The figures of one row of the plan's Upper Summary, by week. */
async function upperRow(metric) {
  const table = page.locator(".plan-upper-card table").first();
  const { head, cells } = await table.evaluate((t, name) => ({
    head: [...t.querySelectorAll("thead th")].map((h) => h.textContent.trim()),
    cells: [...t.querySelectorAll("tbody tr")].map((r) => [...r.children].map((c) => c.textContent.trim())).find((c) => c[0].startsWith(name)) ?? null
  }), metric);
  assert.ok(cells, `no row "${metric}"`);
  return { head, cells };
}
async function figure(metric, wk) {
  const { head, cells } = await upperRow(metric);
  assert.equal(head.length, cells.length, "a cell for each column");
  return cells[head.length - WEEKS.length + WEEKS.indexOf(wk)];     // the weeks are the last columns
}
const shows = (metric, wk, want) => until(`${metric}, week of ${wk}`, async () => assert.equal(await figure(metric, wk), want));

async function uploadData(item, file, mode) {
  await page.getByRole("radio", { name: new RegExp(`^${item}`) }).click();
  if (mode) await page.getByLabel("When saving").selectOption(mode);
  await page.locator(".uploads-panel input[type=file]").setInputFiles(file);
  const save = page.locator(".uploads-steps .btn-primary");
  await until("the file is read", async () => assert.ok(await save.isEnabled()));
  await save.click();
}
async function chooseScope() {
  await page.getByRole("radio", { name: /Business Area/ }).check();
  const box = page.locator("#settings-scope");
  for (const [label, value] of [["Business Area", BA], ["Sub Business Area", SBA], ["Channel", CHANNEL], ["Site (Building)", "Leeds"]]) {
    await until(`${label} offers ${value}`, () => fieldSelect(box, label).selectOption(value, { timeout: 500 }));
    await ready();
  }
}

let done = 0;
async function step(name, run) {
  try {
    await run();
    assert.deepEqual(pageErrors, [], "no script error on the page");
    done += 1;
    console.log(`ok   ${name}`);
  } catch (e) {
    mkdirSync(OUT, { recursive: true });
    await page.screenshot({ path: `${OUT}/failure.png`, fullPage: true }).catch(() => {});
    console.error(`FAIL ${name}\n     ${e.message}\n     at ${page.url()}, screenshot in ${OUT}/failure.png`);
    await browser.close();
    process.exit(1);
  }
}

// --- The journey ----------------------------------------------------------------------------
let planUrl = "";

await step("a headcount file with a blank business area is refused, the corrected one is saved", async () => {
  const file = (area) => csv("headcount.csv", [["BRID", "Business Area", "Level 3", "LOB", "Location", "Site"],
    [`${RUN}1`, BA, SBA, CHANNEL, "UK", "Leeds"], [`${RUN}2`, area, SBA, CHANNEL, "UK", "Leeds"]]);
  await open("/settings");
  await uploadData("Headcount", file(""), "append");
  await toast(/1 row\(s\) name no business area \(row 3\)/);
  await uploadData("Headcount", file(BA), "append");
  await page.getByRole("radio", { name: /Business Area/ }).check();
  await until("the new business area can be chosen", () => fieldSelect(page.locator("#settings-scope"), "Business Area").selectOption(BA, { timeout: 500 }));
});

await step("settings of the team (set-up through the API: they start before the plan does)", async () => {
  const r = await fetch(`${API}/api/forecast/settings`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({
    scope: { scope_type: "hier", ba: BA, sba: SBA, channel: CHANNEL }, effective_date: "2020-01-06",
    settings: { bo_capacity_model: "linear", util_bo: 0.8, bo_shrinkage_pct: 0.3 } }) });
  assert.equal(r.status, 200, await r.text());
});

await step("a plan is created and opens", async () => {
  await open("/planning");
  await button(/New capacity plan/).click();
  await page.locator("#new-plan-verticals-business-area").selectOption(BA);
  await until("the sub business area is offered", () => page.locator("#new-plan-sub-business-area").selectOption(SBA, { timeout: 500 }));
  await page.locator("#new-plan-plan-name").fill(PLAN);
  await page.locator("#new-plan-plan-type").selectOption("Volume Based");
  await dialog().getByRole("button", { name: /^Channels/ }).click();
  await page.getByRole("option", { name: CHANNEL }).or(page.getByRole("checkbox", { name: CHANNEL })).first().click();
  await page.locator("#new-plan-plan-name").click();
  await until("the location is offered", () => page.locator("#new-plan-location").selectOption("UK", { timeout: 500 }));
  await until("the site is offered", () => page.locator("#new-plan-site").selectOption("Leeds", { timeout: 500 }));
  await page.locator("#new-plan-start-week").fill(WEEKS[0]);
  await page.locator("#new-plan-end-week").fill(WEEKS.at(-1));
  await page.locator("#new-plan-full-time-weekly-hours").fill("40");
  await button("Create Plan").click();
  await page.waitForURL(/\/plan\/\d+/);
  planUrl = new URL(page.url()).pathname;
});

await step("forecast and actual volume are uploaded; Replace warns first and Cancel keeps what is saved", async () => {
  await open("/settings");
  await chooseScope();
  const volume = (rows) => csv("volume.csv", [["week", "items", "sut_sec"], ...rows]);
  await uploadData("Volume", volume(WEEKS.map((w) => [w, 2240, 360])), "append");
  await toast(/saved for .*\(8 rows\)/);
  await uploadData("Volume", volume(WEEKS.map((w) => [w, 1, 360])), "replace");
  await until("the warning", async () => assert.match(await dialog().innerText(), /everything|deleted|replace/i));
  await button("Cancel", dialog()).click();
  await page.getByLabel("Series").selectOption("actual");
  await uploadData("Volume", volume([[week(-2), 2560, 400], [week(-1), 2560, 400]]), "append");
  await toast(/saved for .*\(2 rows\)/);
});

await step("a raw shrinkage file is uploaded: 2 of 10 hours is 20 %", async () => {
  await open("/shrinkage");
  await page.getByRole("tab", { name: /back office/i }).click();
  await page.locator(".shrinkage-raw input[type=file]").setInputFiles(csv("shrinkage.csv", [
    ["BRID", "Superstate", "Date", "Hours", "Business Area", "Sub Business Area", "Channel"],
    ["S1", "SC_INCLUDED_TIME", week(-2), "10", BA, SBA, CHANNEL], ["S1", "SC_ABSENCE_TOTAL", week(-2), "2", BA, SBA, CHANNEL]]));
  await until("the file is read", async () => assert.match(await page.locator(".shrinkage-raw").innerText(), /SC_ABSENCE_TOTAL/));
  await page.locator(".shrinkage-raw .btn-primary").first().click();
  await button("Append to Existing", dialog()).click();
  await page.getByRole("tab", { name: /weekly/i }).click();
  await until("the weekly row", async () => {
    const all = page.locator(".shrinkage-weekly .table-expand-btn");      // only the first 10 rows are open
    if (await all.count() && /all/i.test(await all.innerText())) await all.click();
    assert.match(await page.locator(".shrinkage-weekly table").innerText(), new RegExp(`${week(-2)}\\s+${BA}`));
  });
});

await step("ten agents are uploaded to the plan's roster", async () => {
  await open(planUrl);
  await button("Employee Roster").click();
  await button(/Bulk/).click();
  await page.locator(".plan-toolbar input[type=file]").setInputFiles(csv("roster.csv", [["BRID", "Name", "Role", "FT/PT Status", "Production Date"],
    ...Array.from({ length: 10 }, (_, i) => [`${RUN}A${i}`, `Agent ${i}`, "Agent", "Full-time", "2024-01-08"])]));
  await shows("Projected Supply HC", week(1), "10");
});

await step("the plan shows the worked example: 10 needed as planned, 11.11 on actuals (shown to one decimal)", async () => {
  await shows("FTE Over/Under vs MTP", week(-2), "0");
  await shows("FTE Over/Under vs Actual", week(-2), "-1.1");
  await shows("FTE Over/Under vs Actual", week(-1), "-2.7*");     // no shrinkage uploaded: 12.70, marked
  await shows("FTE Over/Under vs Actual", week(1), "");           // a later week has no actual figure
  await shows("FTE Required @ Actual Volume", week(-2), "11.1");
  await shows("FTE Required @ Actual Volume", week(1), "");       // blank, not "0 needed"
});

await step("Save as makes a copy, and Compare shows both plans with the same figures", async () => {
  await button(/Options/).click();
  await button("Save as").click();
  await dialog().locator("input").first().fill(COPY);
  await dialog().locator(".btn-primary").click();
  await until("the copy is saved", async () => assert.match(await dialog().innerText(), /Saved as/));
  await page.keyboard.press("Escape");
  await button("Compare").click();
  const pick = page.getByLabel("Plan or baseline to compare with");
  await until("the copy is offered", async () => {
    const value = await pick.locator("option").evaluateAll((o, name) => o.find((x) => x.textContent.includes(name))?.value, COPY);
    await pick.selectOption(value, { timeout: 500 });
  });
  await button("Compare", dialog()).click();
  await until("the comparison", async () => {
    const text = await dialog().innerText();
    assert.match(text, /Comparison Result/);
    // Current, Comparison and Difference, one line each: three completed weeks, then no actual figure.
    const lines = (metric) => text.slice(text.lastIndexOf(`${metric}\t`)).split("\n").slice(0, 3).map((l) => l.split("\t").slice(-WEEKS.length).join(" "));
    assert.deepEqual(lines("FTE Required @ Forecast Volume"), [Array(8).fill("10.0"), Array(8).fill("10.0"), Array(8).fill("0.0")].map((r) => r.join(" ")));
    assert.deepEqual(lines("FTE Required @ Actual Volume"), ["10.0 11.1 12.7", "10.0 11.1 12.7", "0.0 0.0 0.0"].map((r) => `${r} — — — — —`));
  });
  await page.keyboard.press("Escape");
});

await step("the Excel export holds the figures the page shows, unrounded", async () => {
  const [file] = await Promise.all([page.waitForEvent("download"), button("Export").click()]);
  const rows = sheets(readFileSync(await file.path())).flat();
  const head = rows.find((r) => r[0] === "metric" && r.includes(week(-2)));
  assert.ok(head, "a sheet with the plan's weeks");
  const cell = (metric, wk) => Number(rows.find((r) => r[0] === metric)?.[head.indexOf(wk)]);
  assert.equal(cell("FTE Required @ Forecast Volume", week(1)), 10);
  assert.equal(cell("FTE Over/Under vs Actual", week(-2)), -1.11);
  assert.equal(cell("FTE Over/Under vs Actual", week(-1)), -2.7);
});

await step("the roll-up and the dashboard agree with the plan", async () => {
  await open("/rollup");
  const cells = (text) => until(`the row of ${text}`, async () => {
    const row = page.locator("tbody tr", { hasText: text }).first();
    return (await row.innerText({ timeout: 500 })).split("\t").map((c) => c.trim());
  });
  // Plans, average required, supply and over / under. The copy is not the current plan, so it is not added.
  assert.deepEqual((await cells(BA)).slice(1, 5), ["1", "10.0", "10.0", "0.0"]);
  await open("/ops");
  assert.deepEqual((await cells(PLAN)).slice(6, 9), ["10.0", "10.0", "0.0"]);
});

await step("a new shrinkage setting changes this week and later, never the weeks before", async () => {
  await open("/settings");
  await chooseScope();
  const box = page.locator("xpath=//div[@class='label'][starts-with(normalize-space(.),'Shrinkage %')]/following-sibling::input").first();
  await until("the team's value", async () => assert.equal(await box.inputValue(), "30"));
  await box.fill("50");
  await button("Save Settings").click();
  await toast(/Settings saved/);
  await open(planUrl);
  await shows("FTE Over/Under vs MTP", week(-2), "0");
  await shows("FTE Over/Under vs MTP", week(1), "-4");       // 7 / 0.5 = 14 needed, 10 there
});

await browser.close();
console.log(`e2e: ${done} steps passed`);
