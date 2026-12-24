// Unit tests of the frontend's lib helpers, and source checks of the pages (rules a review set).
// Run: node --experimental-strip-types --test scripts/test-ux.mjs   (Node 22.6+)
import assert from "node:assert/strict";
import { test } from "node:test";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { addEdits, changedCells, countEdits, saveBodies } from "../lib/grid-edits.ts";
import { driftTicks, isFlat } from "../lib/drift.ts";
import { plainErrorText } from "../lib/error-text.ts";
import { singleFlight } from "../lib/single-flight.ts";
import { retryWhenBusy } from "../lib/busy-retry.ts";
import { WINDOW_COL_WIDTH, WINDOW_THRESHOLD, colIndex, windowFor, windowStyle } from "../lib/use-column-window.ts";
import { localPoint, zoomOf } from "../lib/zoom.ts";
import {
  PERCENT_ROWS, applyCsv, applyPaste, applyValues, cleanNumber, cleanNumberIn, csvRows, decimalPointHint, detectDateOrder,
  detectNumberLocale, fillValues, headerDate, inputsForCsv, isPercentRow, looksLikeDecimalComma, misplacedPercent, parseCsv,
  parsePaste, periodsOf
} from "../lib/bulk-edit.ts";

const FRONT = new URL("..", import.meta.url).pathname;
function sources(dir) {
  const out = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) out.push(...sources(p));
    else if (/\.(ts|tsx)$/.test(name)) out.push(p);
  }
  return out;
}

const EDITABLE = new Set(["Seats Available (#)"]);

test("only changed cells of input rows are recorded (RC-5)", () => {
  const prev = [
    { metric: "Seats Available (#)", "2027-03-01": 20, "2027-04-01": 30 },
    { metric: "Seats Required (#)", "2027-03-01": 18, "2027-04-01": 19 }
  ];
  const next = [
    { metric: "Seats Available (#)", "2027-03-01": "25", "2027-04-01": 30 },
    { metric: "Seats Required (#)", "2027-03-01": 99, "2027-04-01": 19 }   // calculated row: ignored
  ];
  assert.deepEqual(changedCells(prev, next, EDITABLE), [{ metric: "Seats Available (#)", period: "2027-03-01", value: "25" }]);
  // "30" typed over 30 is not a change; a hidden/meta column is never a period.
  assert.deepEqual(changedCells(prev, [{ ...prev[0], "2027-04-01": "30", __tooltips: "x" }], EDITABLE), []);
  assert.deepEqual(changedCells(prev, next, undefined), []);
});

test("pending edits: the last value per cell wins; one body per grid with its grain", () => {
  let p = {};
  p = addEdits(p, "seat", [{ metric: "Seats Available (#)", period: "2027-03-01", value: "2" }]);
  p = addEdits(p, "seat", [{ metric: "Seats Available (#)", period: "2027-03-01", value: "25" }]);
  p = addEdits(p, "attr", [{ metric: "Planned Attrition HC (#)", period: "2027-03-01", value: "44" }]);
  assert.equal(countEdits(p), 2);
  assert.deepEqual(saveBodies(7, "month", p), [
    { plan_id: 7, name: "seat", grain: "month", cells: [{ metric: "Seats Available (#)", period: "2027-03-01", value: "25" }] },
    { plan_id: 7, name: "attr", grain: "month", cells: [{ metric: "Planned Attrition HC (#)", period: "2027-03-01", value: "44" }] }
  ]);
  assert.deepEqual(saveBodies(7, "week", {}), []);   // nothing changed: no grid is posted at all
});

test("drift ticks are unique even when nothing moved (RC-7)", () => {
  assert.deepEqual(driftTicks(0, 1), [0, 0.5, 1]);
  assert.deepEqual(driftTicks(-4, 4), [-4, -2, 0, 2, 4]);
  assert.deepEqual(driftTicks(-0, 0), [0]);
  const t = driftTicks(-3, 0);
  assert.equal(new Set(t).size, t.length);
  assert.equal(isFlat([{ d_req: 0, d_sup: 0.001, d_over: -0.004 }]), true);
  assert.equal(isFlat([{ d_req: 0.2, d_sup: 0, d_over: 0 }]), false);
  assert.equal(isFlat([]), true);
});

test("every dialog uses the shared accessible Modal (RC5-4)", () => {
  // A hand-rolled ws-modal-backdrop misses focus, the Tab trap and Escape. Only Modal.tsx
  // may render the backdrop.
  const offenders = sources(join(FRONT, "app")).filter((p) => p.endsWith(".tsx") && !p.endsWith(join("_components", "Modal.tsx"))
    && readFileSync(p, "utf8").includes("ws-modal-backdrop")).map((p) => relative(FRONT, p));
  assert.deepEqual(offenders, []);
});

test("Settings number fields refuse out-of-range values at save (RC6-5)", async () => {
  const { rangeProblem } = await import("../lib/settings-range.ts");
  assert.equal(rangeProblem(32, "Shrinkage %", 0, 95), null);
  assert.equal(rangeProblem(150, "Shrinkage %", 0, 95), "Shrinkage % must be at most 95.");
  assert.equal(rangeProblem(-15, "Interval minutes", 15), "Interval minutes must be at least 15.");
  assert.equal(rangeProblem(Number.NaN, "Workdays per week", 1, 7), "Workdays per week: enter a number.");
  assert.equal(rangeProblem("x", "TL ratio", 1), "TL ratio: enter a number.");
  assert.equal(rangeProblem(7, "Workdays per week", 1, 7), null);
});
test("Settings saves send only what changed, with its group (RC6-1)", async () => {
  const { settingsSaveBody } = await import("../lib/settings-payload.ts");
  const loaded = { shrinkage_pct: 0.32, planned_attrition_annual_pct: 10, tl_agent_ratio: 12, nesting_weeks: 2,
    nesting_productivity_pct: [50, 75], nesting_aht_uplift_pct: [0, 0], bo_capacity_model: "linear", bo_tat_days: 5 };
  assert.deepEqual(settingsSaveBody({ ...loaded, shrinkage_pct: 0.31 }, loaded), { shrinkage_pct: 0.31 });
  assert.deepEqual(settingsSaveBody({ ...loaded, nesting_productivity_pct: [60, 80] }, loaded),
    { nesting_weeks: 2, nesting_productivity_pct: [60, 80], nesting_aht_uplift_pct: [0, 0] });
  assert.deepEqual(settingsSaveBody(loaded, loaded), {});
  assert.deepEqual(settingsSaveBody(loaded, loaded, ["tl_agent_ratio"]), { tl_agent_ratio: null });
  assert.deepEqual(Object.keys(settingsSaveBody(loaded, null)).sort(), Object.keys(loaded).sort());   // nothing loaded: all
});

test("CSV exports neutralise and quote header cells too (RA6-5)", async () => {
  const { toCsv } = await import("../lib/csv.ts");
  const csv = toCsv([{ '=HYPERLINK("https://x.example","y")': "v", "Team, North": "a" }]);
  const header = csv.split("\n")[0];
  assert.ok(header.startsWith(`"'=HYPERLINK(""https://x.example"",""y"")"`), header);
  assert.ok(header.endsWith(`"Team, North"`), header);
  for (const f of ["app/plan/plan-detail-client.tsx", "app/settings/settings-client.tsx",
                   "app/shrinkage/shrinkage-client.tsx"]) {
    assert.ok(!/function toCsv\(/.test(readFileSync(f, "utf8")), `${f} defines its own toCsv`);
  }
});

test("Settings bounds come from the API rule table (one source of truth)", async () => {
  const { boundsFor, rangeProblem } = await import("../lib/settings-range.ts");
  const shr = boundsFor({ kind: "frac", min: 0, max: 0.99 }, { min: 0, max: 95 });
  assert.deepEqual([shr.min, shr.max], [0, 99]);                           // fraction shown as %
  assert.equal(rangeProblem(150, "Shrinkage %", shr.min, shr.max, shr), "Shrinkage % must be at most 99.");
  const sl = boundsFor({ kind: "frac_open", min: 0, max: 1, min_exclusive: true, max_exclusive: true });
  assert.equal(rangeProblem(0, "Service level %", sl.min, sl.max, sl), "Service level % must be more than 0.");
  assert.equal(rangeProblem(100, "Service level %", sl.min, sl.max, sl), "Service level % must be less than 100.");
  const iv = boundsFor({ kind: "choice", choices: [5, 10, 15, 30, 60] });
  assert.equal(rangeProblem(45, "Interval minutes", iv.min, iv.max, iv), "Interval minutes must be one of 5, 10, 15, 30, 60.");
  assert.equal(rangeProblem(30, "Interval minutes", iv.min, iv.max, iv), null);
  assert.deepEqual(boundsFor(undefined, { min: 1, max: 7 }), { min: 1, max: 7 });     // rules not loaded yet
});


test("an HTML error page from a proxy never reaches the toast (RC7-1)", () => {
  const nginx413 = "<html>\r\n<head><title>413 Request Entity Too Large</title></head>\r\n<body>\r\n<center><h1>413 Request Entity Too Large</h1></center>\r\n<hr><center>nginx</center>\r\n</body>\r\n</html>";
  assert.match(plainErrorText(413, nginx413, "POST failed (413)"), /too large \(the limit is 25 MB\)/);
  assert.match(plainErrorText(502, "<html><body><h1>502 Bad Gateway</h1></body></html>", "x"), /not available right now/);
  assert.match(plainErrorText(504, "<!DOCTYPE html><title>Gateway Timeout</title>", "x"), /not available right now/);
  assert.equal(plainErrorText(500, "<html>boom</html>", "POST /api/x failed (500)"), "POST /api/x failed (500)");
  assert.equal(plainErrorText(400, "Bad request: missing plan_id", "x"), "Bad request: missing plan_id");   // short plain text kept
  assert.equal(plainErrorText(500, "", "POST /api/x failed (500)"), "POST /api/x failed (500)");
});


test("three bells mounting at once send one alert request (RC7-4)", async () => {
  let calls = 0;
  let release;
  const run = () => { calls += 1; return new Promise((r) => { release = r; }); };
  const a = singleFlight("bell", run), b = singleFlight("bell", run), c = singleFlight("bell", run);
  assert.equal(calls, 1);
  release({ count: 4 });
  assert.deepEqual(await Promise.all([a, b, c]), [{ count: 4 }, { count: 4 }, { count: 4 }]);
  await singleFlight("bell", async () => { calls += 1; return {}; });   // after it settles, a new request
  assert.equal(calls, 2);
});


test("a busy server is retried, other errors are not (RC7-4)", async () => {
  const noSleep = async () => {};
  let n = 0;
  const flaky = async () => { n += 1; if (n < 3) throw Object.assign(new Error("busy"), { status: n === 1 ? 429 : 503 }); return "ok"; };
  assert.equal(await retryWhenBusy(flaky, [1, 1], noSleep), "ok");
  assert.equal(n, 3);
  let m = 0;
  await assert.rejects(retryWhenBusy(async () => { m += 1; throw Object.assign(new Error("no"), { status: 422 }); }, [1, 1], noSleep));
  assert.equal(m, 1);                                       // a real error is shown at once
  await assert.rejects(retryWhenBusy(async () => { throw Object.assign(new Error("busy"), { status: 503 }); }, [1], noSleep));
});

test("closing a dialog never leaves focus on the page body (RC7-7)", async () => {
  // A button disabled while its dialog loads drops focus to <body>; Modal must then use
  // returnFocusTo, and the plan's dialog openers must stay focusable while busy.
  const modal = readFileSync(join(FRONT, "app/_components/Modal.tsx"), "utf8");
  assert.match(modal, /opener !== document\.body/);
  assert.match(modal, /\.disabled/);
  const plan = readFileSync(join(FRONT, "app/plan/plan-detail-client.tsx"), "utf8");
  const btn = plan.slice(plan.indexOf("onClick={handleCompareScenarios}") - 200, plan.indexOf("onClick={handleCompareScenarios}") + 120);
  assert.doesNotMatch(btn, /\sdisabled=\{/);
  assert.match(btn, /aria-disabled=/);
  assert.match(plan, /returnFocusTo=\{compareScenariosRef\}/);
});

test("every saved setting shows where its value comes from (RC7-6)", async () => {
  // Help promises "set here / from Global … / Use inherited" on every field at a team or
  // location scope; only the Channel parameters had it. Every key the page saves must reach
  // sourceMarker: through numField's FIELD_SETTING, a sourceMarker("key") call, or the
  // supply panel's marker?.("key") (its hiring-limit list passes each key).
  const page = readFileSync(join(FRONT, "app/settings/settings-client.tsx"), "utf8");
  const supply = readFileSync(join(FRONT, "app/settings/SupplyModelSettings.tsx"), "utf8");
  const payload = page.slice(page.indexOf("const buildPayload = "), page.indexOf("...supplyPayload(supply)"));
  const saved = [...payload.matchAll(/^\s+([a-z_]+):/gm)].map((m) => m[1]);
  const supplyKeys = [...supply.slice(supply.indexOf("SUPPLY_KEYS = ["), supply.indexOf("] as const")).matchAll(/"([a-z_]+)"/g)].map((m) => m[1]);
  const fieldMap = page.slice(page.indexOf("const FIELD_SETTING"), page.indexOf("const SOURCE_LABEL"));
  const covered = new Set([
    ...[...fieldMap.matchAll(/:\s*"([a-z_]+)"/g)].map((m) => m[1]),
    ...[...page.matchAll(/sourceMarker\("([a-z_]+)"/g)].map((m) => m[1]),
    ...[...page.matchAll(/\? "([a-z_]+)" : "([a-z_]+)"\)/g)].flatMap((m) => [m[1], m[2]]),
    ...[...supply.matchAll(/marker\?\.\("([a-z_]+)"\)/g)].map((m) => m[1]),
  ]);
  if (/marker\?\.\(key\)/.test(supply)) {
    for (const m of supply.matchAll(/\["(hiring_[a-z_]+)", "/g)) covered.add(m[1]);
  }
  assert.ok(saved.length > 50 && supplyKeys.length > 10);
  assert.deepEqual([...saved, ...supplyKeys].filter((k) => !covered.has(k)), []);
  assert.match(page, /marker=\{sourceMarker\}/);
});


// ------------------------------------------------------------------ bulk editing of the lower grid
const BW = ["2027-01-04", "2027-01-11", "2027-01-18", "2027-01-25"];
const bulkRows = () => [
  { metric: "Seats Available (#)", [BW[0]]: 10, [BW[1]]: 10, [BW[2]]: "", [BW[3]]: "" },
  { metric: "Seats Required (#)", [BW[0]]: 8, [BW[1]]: 9, [BW[2]]: 9, [BW[3]]: 9 },
  { metric: "Planned TL/Agent Ratio", [BW[0]]: 12, [BW[1]]: "", [BW[2]]: "", [BW[3]]: "" }
];
const INPUTS = new Set(["Seats Available (#)", "Planned TL/Agent Ratio"]);
const ok = (m) => INPUTS.has(m);

test("fill rules: same value, step change, growth, copy (bulk edit)", () => {
  assert.deepEqual(fillValues(BW, { kind: "value", value: 120 }), Object.fromEntries(BW.map((p) => [p, 120])));
  assert.deepEqual(fillValues(BW, { kind: "step", value: 120, from: BW[2], then: 150 }),
    { [BW[0]]: 120, [BW[1]]: 120, [BW[2]]: 150, [BW[3]]: 150 });
  assert.deepEqual(fillValues(BW.slice(0, 3), { kind: "growth", value: 100, pct: 10 }), { [BW[0]]: 100, [BW[1]]: 110, [BW[2]]: 121 });
  // Copy from another row, scaled; shifted by one period, and blanks are left alone.
  assert.deepEqual(fillValues(BW, { kind: "copy", source: "Seats Required (#)", shift: 0, scale: 1.1 }, bulkRows()),
    { [BW[0]]: 8.8, [BW[1]]: 9.9, [BW[2]]: 9.9, [BW[3]]: 9.9 });
  assert.deepEqual(fillValues(BW.slice(1), { kind: "copy", source: "Seats Available (#)", shift: 1, scale: 1 }, bulkRows(), BW),
    { [BW[1]]: 10, [BW[2]]: 10 });
});

test("filled values only land in cells that may be typed (bulk edit)", () => {
  const locked = (m, p) => ok(m) && p !== BW[1];
  const r = applyValues(bulkRows(), "Seats Available (#)", fillValues(BW, { kind: "value", value: 12 }), locked);
  assert.equal(r.changed, 3);
  assert.equal(r.skipped, 1);
  assert.deepEqual([BW[0], BW[1], BW[2]].map((p) => r.rows[0][p]), [12, 10, 12]);
});

test("pasting an Excel block fills down and right, skipping calculated rows (bulk edit)", () => {
  const block = parsePaste("1,250\t13\t14\r\n99\t99\t99\r\n11\t11%\tabc\r\n");
  assert.deepEqual(block[0], ["1,250", "13", "14"]);
  const r = applyPaste(bulkRows(), "Seats Available (#)", BW[1], block, ok);
  assert.deepEqual([BW[1], BW[2], BW[3]].map((p) => r.rows[0][p]), ["1250", "13", "14"]);
  assert.deepEqual([BW[1], BW[2], BW[3]].map((p) => r.rows[1][p]), [9, 9, 9]);       // calculated: untouched
  // "abc" is not a number; "11%" in a row not measured in percent is refused (RB10-7).
  assert.deepEqual([BW[1], BW[2], BW[3]].map((p) => r.rows[2][p]), ["11", "", ""]);
  assert.equal(r.changed, 4);
  assert.equal(r.skipped, 4);
  assert.deepEqual(r.percentRefused, { count: 1, example: "11%" });
});

test("input rows round-trip through CSV; unknown rows and weeks are reported (bulk edit)", async () => {
  const { toCsv } = await import("../lib/csv.ts");
  const out = inputsForCsv(bulkRows(), INPUTS);
  const csv = toCsv(out.rows, out.columns);
  assert.equal(csv.split("\n")[0], `Metric,${BW.join(",")}`);
  assert.ok(!csv.includes("Seats Required"));
  assert.equal(applyCsv(bulkRows(), csv, ok).changed, 0);   // an unedited download changes nothing
  const edited = `Metric,${BW.join(",")},2030-01-07\n"Seats Available (#)",10,10,15,15,1\nPlanned TL/Agent Ratio,,13,,\nMade up row,1,2,3,4\n`;
  const r = applyCsv(bulkRows(), edited, ok);
  assert.deepEqual(periodsOf(r.rows), BW);
  assert.deepEqual([BW[2], BW[3]].map((p) => r.rows[0][p]), ["15", "15"]);
  assert.equal(r.rows[2][BW[1]], "13");
  assert.equal(r.rows[2][BW[0]], 12);                     // blank cell leaves the grid alone
  assert.equal(r.changed, 3);
  assert.deepEqual(r.unknownMetrics, ["Made up row"]);
  assert.deepEqual(r.unknownPeriods, ["2030-01-07"]);
});


test("wide grids draw only the columns in view; normal grids draw all (grid windowing)", () => {
  // Week and Month views of a 3-year plan (156 / 36 columns) are drawn in full.
  assert.deepEqual(windowFor(156, 5000, 1200), { active: false, start: 0, end: 156, padLeft: 0, padRight: 0 });
  assert.ok(WINDOW_THRESHOLD >= 156);
  // A 3-year Day view (1,092 columns): only what is in view, plus a margin, at any scroll position.
  const a = windowFor(1092, 0, 1200, 92, 6);
  assert.deepEqual([a.active, a.start, a.end, a.padLeft], [true, 0, 20, 0]);
  const b = windowFor(1092, 92 * 500, 1200, 92, 6);
  assert.deepEqual([b.start, b.end], [494, 520]);
  // Spacers keep the full scroll width at every position.
  for (const left of [0, 9200, 46000, 92 * 1092]) {
    const w = windowFor(1092, left, 1200, 92, 6);
    assert.equal(w.padLeft + (w.end - w.start) * 92 + w.padRight, 1092 * 92);
    assert.ok(w.end - w.start <= 30);
  }
  const end = windowFor(1092, 92 * 1092, 1200, 92, 6);
  assert.equal(end.end, 1092);
});

test("mouse positions are converted to the chart's own pixels when the page is zoomed (chart hover)", () => {
  // A chart drawn 1,415 CSS px wide shown at 92% (html { zoom: 0.92 }) is 1,301.8 px on screen.
  const el = { offsetWidth: 1415, getBoundingClientRect: () => ({ left: 100, top: 50, width: 1301.8, height: 276 }) };
  assert.equal(zoomOf(el).toFixed(2), "0.92");
  // The mouse at the right edge of the chart on screen is at its last CSS pixel, not 8% short of it.
  const edge = localPoint(el, 100 + 1301.8, 50);
  assert.ok(Math.abs(edge.x - 1415) < 0.01);
  assert.ok(Math.abs(localPoint(el, 100 + 650.9, 50 + 46).x - 707.5) < 0.01);
  assert.ok(Math.abs(localPoint(el, 100, 50 + 46).y - 50) < 0.01);
  // Nothing zoomed, or not laid out yet: unchanged.
  const plain = { offsetWidth: 800, getBoundingClientRect: () => ({ left: 10, top: 0, width: 800, height: 300 }) };
  assert.equal(localPoint(plain, 410, 0).x, 400);
  assert.equal(zoomOf({ offsetWidth: 0, getBoundingClientRect: () => ({ left: 0, top: 0, width: 0, height: 0 }) }), 1);
});

test("numbers that could be read two ways are refused, not guessed (RB8-8 / RC8-4)", () => {
  const cases = {
    "12.5": "12.5", "1,250": "1250", "1,250.5": "1250.5", "1,25,000": "125000", "1 250": "1250", "-5": "-5", "30%": "30",
    "12,5": null, "12,50": null, "0,125": null, "1.250,5": null, "1,2,3": null, "0x10": null, "1e3": null, "1.2.3": null, "": ""
  };
  for (const [raw, want] of Object.entries(cases)) assert.equal(cleanNumber(raw), want, raw);
});

test("a blank cell in a pasted block leaves the grid cell as it is (RB8-10)", () => {
  const rows = [{ metric: "Seats Available (#)", "2027-01-04": "20", "2027-01-11": "30", "2027-01-18": "40" }];
  const res = applyPaste(rows, "Seats Available (#)", "2027-01-04", [["25", "", "45"]], () => true);
  assert.deepEqual([res.rows[0]["2027-01-04"], res.rows[0]["2027-01-11"], res.rows[0]["2027-01-18"]], ["25", "30", "45"]);
  assert.equal(res.changed, 2);
  // "12,5" can only be a decimal comma, so it says the block is continental (RB9-7 supersedes
  // RB8-8's refusal); "1,250" beside "12.5" and "12,5" could be either, and is refused.
  const comma = applyPaste(rows, "Seats Available (#)", "2027-01-04", [["12,5"]], () => true);
  assert.equal(comma.rows[0]["2027-01-04"], "12.5");
  const mixed = applyPaste(rows, "Seats Available (#)", "2027-01-04", [["12,5", "12.5", "1,250"]], () => true);
  assert.deepEqual(mixed.notUnderstood, { count: 1, example: "1,250" });
});

test("a CSV re-saved by Excel still loads: date headers, ';' and tab separators (RC8-5)", () => {
  const rows = [{ metric: "Tactical Forecast", "2027-01-04": "", "2027-01-11": "" }];
  const load = (text) => applyCsv(rows, text, () => true);
  for (const text of [
    "Metric,2027-01-04,2027-01-11\nTactical Forecast,100,200",
    "Metric,04/01/2027,11/01/2027\nTactical Forecast,100,200",         // en-GB Excel
    "Metric,1/4/2027,1/11/2027\nTactical Forecast,100,200",            // en-US Excel
    "Metric;04.01.2027;11.01.2027\nTactical Forecast;100;200",         // continental Excel
    "Metric\t2027-01-04\t2027-01-11\nTactical Forecast\t100\t200"     // tab-delimited text
  ]) {
    const res = load(text);
    assert.equal(res.changed, 2, text);
    assert.deepEqual([res.rows[0]["2027-01-04"], res.rows[0]["2027-01-11"]], ["100", "200"], text);
  }
  const odd = load("Metric,foo,2030-01-07\nTactical Forecast,1,2");
  assert.deepEqual(odd.notDates, ["foo"]);
  assert.deepEqual(odd.unknownPeriods, ["2030-01-07"]);
  // A ';' file is continental Excel: "200,5" is 200.5 there (RB9-7), and "1,250" is 1.25.
  assert.equal(load("Metric;2027-01-04\nTactical Forecast;200,5").rows[0]["2027-01-04"], "200.5");
  assert.equal(load("Metric;2027-01-04\nTactical Forecast;1,250").rows[0]["2027-01-04"], "1.25");
  // A ',' file with both decimal kinds refuses the value that reads two ways.
  const both = load("Metric,2027-01-04,2027-01-11\nTactical Forecast,\"1,250\",12.5\nTactical Forecast,\"12,5\",");
  assert.deepEqual(both.notUnderstood, { count: 1, example: "1,250" });
  assert.equal(headerDate("13/01/2027"), "2027-01-13");
  assert.equal(headerDate("46391"), "2027-01-04");                       // Excel serial
  assert.deepEqual(parseCsv('a;"b;c"\n1;2'), [["a", "b;c"], ["1", "2"]]);
});

test("review on #95: same-period columns, hints, blank counts and refused comma values", () => {
  const rows = [{ metric: "Tactical Forecast", "2027-01-04": "", "2027-01-11": "" }];
  // Daily headers in a week grid: the first column of the week is used, the rest reported.
  const daily = applyCsv(rows, "Metric,2027-01-04,2027-01-05,2027-01-11\nTactical Forecast,100,999,200", () => true);
  assert.deepEqual([daily.rows[0]["2027-01-04"], daily.rows[0]["2027-01-11"]], ["100", "200"]);
  assert.deepEqual(daily.samePeriod, ["2027-01-05"]);
  assert.equal(decimalPointHint("1.250,5"), "1250.5");
  assert.equal(decimalPointHint("12,5"), "12.5");
  // Anchor not found: blank cells are not counted as skipped.
  assert.equal(applyPaste(rows, "Nope", "2027-01-04", [["1", "", "2"]], () => true).skipped, 2);
  // "0,125" can only be a decimal comma (a thousands group never starts with 0): 0.125 (RB9-7).
  assert.equal(applyPaste(rows, "Tactical Forecast", "2027-01-04", [["0,125"]], () => true).rows[0]["2027-01-04"], "0.125");
});

test("review on #95 (2): multi-comma values are named, hints are valid or empty, blank columns claim nothing", () => {
  const rows = [{ metric: "Tactical Forecast", "2027-01-04": "", "2027-01-11": "" }];
  const pct = [{ metric: "Shrinkage", "2027-01-04": "" }];
  assert.equal(applyPaste(pct, "Shrinkage", "2027-01-04", [["12,5%"]], () => true).rows[0]["2027-01-04"], "12.5");
  for (const v of ["1,250,5", "1,5.5"]) {
    assert.equal(applyPaste(rows, "Tactical Forecast", "2027-01-04", [[v]], () => true).notUnderstood?.count, 1, v);
  }
  assert.equal(decimalPointHint("12,5%"), "12.5");
  assert.equal(decimalPointHint("1,250,5"), "");
  // Blank Monday column, values in Tuesday's: Tuesday's values load into the week.
  const res = applyCsv(rows, "Metric,2027-01-04,2027-01-05\nTactical Forecast,,150", () => true);
  assert.equal(res.rows[0]["2027-01-04"], "150");
  assert.deepEqual(res.samePeriod, []);
});

// ---- Round 8 lows -------------------------------------------------------------------------

test("RC8-3: body cells of a windowed table carry the header's aria-colindex", () => {
  const win = windowFor(1000, 50 * WINDOW_COL_WIDTH, 10 * WINDOW_COL_WIDTH);
  assert.equal(colIndex(win, 0), 1);                    // the pinned metric column
  assert.equal(colIndex(win, 1), win.start + 2);        // first drawn period, past the spacer
  assert.equal(colIndex(windowFor(50, 0, 900), 3), undefined);   // drawn in full: no index
  for (const file of ["app/_components/DataTable.tsx", "app/_components/EditableTable.tsx"]) {
    const src = readFileSync(join(FRONT, file), "utf8");
    const tds = src.match(/<td\s+data-col=\{col\}[^>]*>/g) || [];
    assert.ok(tds.length >= 1, file);
    for (const td of tds) assert.match(td, /aria-colindex=\{colIndex\(win, drawnIdx\)\}/, `${file}: ${td}`);
  }
});

test("RC8-7: windowed columns take their width from WINDOW_COL_WIDTH, headers wrap", () => {
  assert.deepEqual(windowStyle(windowFor(1000, 0, 900)), { "--win-col": `${WINDOW_COL_WIDTH}px` });
  const css = readFileSync(join(FRONT, "app/globals.css"), "utf8");
  const rule = css.slice(css.indexOf(".table-windowed th:not(:first-child)"), css.indexOf(".table-windowed .col-spacer"));
  assert.match(rule, /width: var\(--win-col\)/);
  assert.doesNotMatch(rule, /\b\d+px\b/, "no second literal width that could drift from WINDOW_COL_WIDTH");
  assert.match(rule, /thead th[^{]*\{[^}]*white-space: normal/);
});

test("RC8-1 guard: pointer and box positions go through lib/zoom (screen vs CSS pixels)", () => {
  const bad = [];
  for (const file of [...sources(join(FRONT, "app")), ...sources(join(FRONT, "lib"))]) {
    const rel = relative(FRONT, file);
    if (rel === "lib/zoom.ts") continue;
    readFileSync(file, "utf8").split("\n").forEach((line, i) => {
      const raw = /getBoundingClientRect\(\)/.test(line) && !/zoom: /.test(line);
      const math = /\b(clientX|clientY|pageX|pageY)\s*[-+]/.test(line);
      if (raw || math) bad.push(`${rel}:${i + 1}`);
    });
  }
  assert.deepEqual(bad, [], "use localPoint from lib/zoom.ts (the page is drawn with CSS zoom)");
});

test("RC8-8: next dev does not write upgrade instructions into AGENTS.md", () => {
  assert.match(readFileSync(join(FRONT, "next.config.js"), "utf8"), /agentUpgrade:\s*false/);
});

test("RD9-3: the word-cell rule wins over the centring rule (more specific and later)", () => {
  const css = readFileSync(join(FRONT, "app/globals.css"), "utf8");
  const centre = css.indexOf(".table td:not(:first-child) {");
  const words = css.indexOf(".table td.cell-text:not(:first-child)");
  assert.ok(centre >= 0 && words > centre, "the cell-text rule must come after the centring rule");
  assert.doesNotMatch(css, /\.table td\.cell-text\s*\{/, "a bare .table td.cell-text loses to .table td:not(:first-child)");
});


// ---- Round 9: one date order and one number locale per file or block (RB9-6, RB9-7) ----

const weekGrid = (year) => {
  const out = [];
  let d = new Date(Date.UTC(year, 0, 1));
  while (d.getUTCDay() !== 1) d = new Date(d.getTime() + 86400000);
  for (; d.getUTCFullYear() === year; d = new Date(d.getTime() + 7 * 86400000)) out.push(d.toISOString().slice(0, 10));
  return out;
};
const usHeader = (iso) => `${+iso.slice(5, 7)}/${+iso.slice(8, 10)}/${iso.slice(0, 4)}`;

test("RB9-6: a US Excel round trip of a 2027 week grid maps all 52 columns", () => {
  const periods = weekGrid(2027);
  const rows = [{ metric: "Tactical Forecast", ...Object.fromEntries(periods.map((p) => [p, ""])) }];
  const csv = `Metric,${periods.map(usHeader).join(",")}\nTactical Forecast,${periods.map((_p, i) => i + 1).join(",")}`;
  const res = applyCsv(rows, csv, () => true);
  assert.equal(res.changed, periods.length);
  periods.forEach((p, i) => assert.equal(res.rows[0][p], String(i + 1), p));
});

test("RB9-6: a US Excel round trip of a full-year day grid maps all 365 columns", () => {
  const periods = [];
  for (let d = Date.UTC(2027, 0, 1); new Date(d).getUTCFullYear() === 2027; d += 86400000) periods.push(new Date(d).toISOString().slice(0, 10));
  const rows = [{ metric: "Tactical Forecast", ...Object.fromEntries(periods.map((p) => [p, ""])) }];
  const csv = `Metric,${periods.map(usHeader).join(",")}\nTactical Forecast,${periods.map((_p, i) => i + 1).join(",")}`;
  const res = applyCsv(rows, csv, () => true);
  assert.equal(res.changed, 365);
  periods.forEach((p, i) => assert.equal(res.rows[0][p], String(i + 1), p));
});

test("RB9-6: a file whose dates read both ways onto the grid is refused, not swapped", () => {
  const periods = weekGrid(2027);
  const rows = [{ metric: "Tactical Forecast", ...Object.fromEntries(periods.map((p) => [p, ""])) }];
  const res = applyCsv(rows, "Metric,01/11/2027\nTactical Forecast,5", () => true);    // 11 Jan or 1 Nov: both Mondays
  assert.equal(res.ambiguousDates, true);
  assert.equal(res.changed, 0);
});

test("RB9-7: number locale is read from the block or file itself", () => {
  assert.equal(detectNumberLocale(["980", "12,5"]), "comma");
  assert.equal(detectNumberLocale(["980", "12.5"]), "point");
  assert.equal(detectNumberLocale(["980", "1.250"]), null);
  assert.equal(detectNumberLocale(["980"], { delimiter: ";" }), "comma");
  assert.equal(detectNumberLocale(["980"], { headers: ["04.01.2027"] }), "comma");
  assert.equal(detectNumberLocale(["12,5", "12.5"]), "mixed");
  // German semicolon CSV: 1.250 is 1250 and 1,250 is 1.25.
  const rows = [{ metric: "Tactical Forecast", "2027-01-04": "", "2027-01-11": "", "2027-01-18": "", "2027-01-25": "" }];
  const de = applyCsv(rows, "Metric;04.01.2027;11.01.2027;18.01.2027;25.01.2027\nTactical Forecast;980;1.250;2.400;1,250", () => true);
  assert.deepEqual(["2027-01-04", "2027-01-11", "2027-01-18", "2027-01-25"].map((p) => de.rows[0][p]), ["980", "1250", "2400", "1.25"]);
  // A pasted block with nothing to settle it: "1.250" could be 1.25 or 1250, so it is refused.
  const paste = applyPaste(rows, "Tactical Forecast", "2027-01-04", [["980", "1.250", "2.400"]], () => true);
  assert.equal(paste.rows[0]["2027-01-04"], "980");
  assert.equal(paste.notUnderstood.count, 2);
  assert.equal(decimalPointHint("1.250"), "");
  // UK decimals keep working where the block shows the decimal point.
  const uk = applyPaste(rows, "Tactical Forecast", "2027-01-04", [["0.125", "1.125", "12.5"]], () => true);
  assert.deepEqual(["2027-01-04", "2027-01-11", "2027-01-18"].map((p) => uk.rows[0][p]), ["0.125", "1.125", "12.5"]);
  assert.deepEqual(cleanNumberIn("1,250", null), { value: "1250", ambiguous: false });   // round-8 rule kept
  assert.deepEqual(cleanNumberIn("1.250,5", "comma"), { value: "1250.5", ambiguous: false });
  assert.equal(cleanNumberIn("1,250", "mixed").ambiguous, true);
});


test("review on #107: one extra or out-of-grid column does not flip a US file to day-first", () => {
  const periods = weekGrid(2027);
  const rows = [{ metric: "Tactical Forecast", ...Object.fromEntries(periods.map((p) => [p, ""])) }];
  const heads = [...periods.map(usHeader), "1/3/2028", "Comment"];
  const csv = `Metric,${heads.join(",")}\nTactical Forecast,${periods.map((_p, i) => i + 1).join(",")},9,x`;
  const res = applyCsv(rows, csv, () => true);
  periods.forEach((p, i) => assert.equal(res.rows[0][p], String(i + 1), p));
});


test("review on #107 (2): headers an order cannot place count against it", async () => {
  // A January 2027 week grid. Month-first places 1/4 .. 1/7 (one week) and drops 4/1, 11/1;
  // day-first places 4/1, 11/1 (two weeks) and drops the four others. On distinct weeks alone
  // day-first would win (2 vs 1); counting the dropped headers, month-first does (-1 vs -2).
  const periods = new Set(["2027-01-04", "2027-01-11", "2027-01-18", "2027-01-25"]);
  assert.equal(detectDateOrder(["1/4/2027", "1/5/2027", "1/6/2027", "1/7/2027", "4/1/2027", "11/1/2027"], periods), "md");
});

test("word cells: only cells with letters left-align; numbers, money, times and dashes stay centred", async () => {
  const { isTextCell } = await import("../lib/cell-text.ts");
  for (const v of ["Active", "Agent", "On leave", "Q1 class", "n/a"]) assert.ok(isTextCell(v), v);
  for (const v of ["12", "-5", "−5", "£1,200", "12.5%", "00:45", "—", "-", "2027-01-04", "GBP 1,200", "", 5, null]) {
    assert.ok(!isTextCell(v), String(v));
  }
});

test("RA9-6: CSV fields survive ';', tab and '|' list separators (no live formula)", async () => {
  const { csvField, toCsv } = await import("../lib/csv.ts");
  for (const v of ["Retail;=1+1", "Retail\t=1+1", "Retail|=1+1", "a; +SUM(A1)"]) {
    const f = csvField(v);
    assert.ok(f.startsWith("\""), `${JSON.stringify(v)} -> ${f}`);                // quoted
    // Split on any separator, ignoring quotes: no piece starts a formula.
    for (const piece of f.replace(/^"|"$/g, "").split(/[;\t|]/)) assert.ok(!/^\s*[=+\-@]/.test(piece), `${v}: ${piece}`);
  }
  assert.equal(csvField("Retail;Cards"), "\"Retail;Cards\"");
  assert.equal(csvField("12.5"), "12.5");
  assert.equal(csvField("=1+1"), "'=1+1");
  assert.equal(csvField("5;-6"), "\"5;-6\"");                       // plain numbers stay as they are
  assert.equal(csvField("Retail;-Cards"), "\"Retail;'-Cards\"");     // text that starts a formula piece does not
  assert.equal(toCsv([{ n: "x;=1" }]).split("\n")[1], "\"x;'=1\"");
  // One rule: no page builds CSV lines itself.
  const own = sources(join(FRONT, "app")).filter((p) => /text\/csv/.test(readFileSync(p, "utf8")) && /\.join\(","\)/.test(readFileSync(p, "utf8"))
    && !/csvField/.test(readFileSync(p, "utf8")));
  assert.deepEqual(own.map((p) => relative(FRONT, p)), []);
});

test("RC9-1: Home cards never compare a future plan's first week with a later week", async () => {
  const { metricDelta, metricValue, pickKpiColumns } = await import("../lib/home-kpi.ts");
  const today = new Date("2026-12-22T12:00:00");
  const future = ["2027-01-04", "2027-01-11", "2029-12-17", "2029-12-24"];
  const f = pickKpiColumns(future, today);
  assert.deepEqual([f.current, f.previous], ["2027-01-04", null]);
  assert.ok(!/Actual/.test(f.label) && /not started/.test(f.label));
  const first = pickKpiColumns(["2026-12-21", "2026-12-28"], today);          // first live week
  assert.deepEqual([first.current, first.previous], ["2026-12-21", null]);
  const normal = pickKpiColumns(["2026-12-07", "2026-12-14", "2026-12-21", "2026-12-28"], today);
  assert.deepEqual([normal.current, normal.previous], ["2026-12-21", "2026-12-14"]);
  const page = readFileSync(join(FRONT, "app/page.tsx"), "utf8");
  // The metric helpers read exactly the column they are given: none given (or no such week), no value.
  const gap = [{ metric: "Gap", "2027-01-04": -5, "2027-01-11": -4, "2029-12-24": 40 }];
  for (const none of [null, undefined, "", "2028-01-03"]) {
    assert.equal(metricValue(gap, ["Gap"], none), null);
    assert.equal(metricDelta(gap, ["Gap"], "2027-01-04", none), null);
    assert.equal(metricDelta(gap, ["Gap"], none, "2027-01-04"), null);
  }
  assert.equal(metricValue(gap, ["Gap"], "2027-01-04"), -5);
  assert.equal(metricDelta(gap, ["Gap"], "2027-01-11", "2027-01-04"), 1);
  assert.doesNotMatch(page, /function metric(Value|Delta|Series)|columns\[columns\.length - \d\]/);   // no second copy
  assert.doesNotMatch(page, /lastActualCol \|\| undefined/);
  assert.doesNotMatch(page, /\$\{lastActualCol\} Actual/);
});

test("RC9-6: Help describes the Home cards' plan picker and the paste/CSV locale rules", () => {
  const help = readFileSync(join(FRONT, "app/help/help-content.tsx"), "utf8");
  assert.match(help, /Cards show/);
  assert.match(help, /decimal comma/);
  assert.doesNotMatch(help, /rolled up across plans\./);
});

test("RC9-8: the frontend number rule matches the backend's (shared cases)", async () => {
  const { cases } = JSON.parse(readFileSync(join(FRONT, "../backend/tests/fixtures/number_cases.json"), "utf8"));
  for (const c of cases) {
    const r = cleanNumberIn(c.raw, c.locale);
    if (c.want === null) assert.ok(r.value === null, `${c.raw}|${c.locale}: ${JSON.stringify(r)}`);
    else assert.equal(Number(r.value), c.want, `${c.raw}|${c.locale}`);
  }
});

test("RC9-8: unclear typed values are named before Save", async () => {
  const { unreadableEdits } = await import("../lib/grid-edits.ts");
  const pending = { seat: {
    a: { metric: "Seats", period: "2027-01-04", value: "1.250" },
    b: { metric: "Seats", period: "2027-01-11", value: "12,5" },
    c: { metric: "Seats", period: "2027-01-18", value: "" } } };
  const out = unreadableEdits(pending, (raw) => cleanNumberIn(raw.replace(/%$/, ""), null));
  assert.deepEqual(out, ['Seats 2027-01-04: "1.250"']);
});

test("RB10-7: one percent-row list; % pasted into other rows is refused", async () => {
  const { unreadableEdits } = await import("../lib/grid-edits.ts");
  const fx = JSON.parse(readFileSync(join(FRONT, "../backend/tests/fixtures/percent_rows.json"), "utf8"));
  assert.deepEqual([...PERCENT_ROWS].sort(), fx.percent_rows);
  assert.ok(isPercentRow("Shrinkage") && isPercentRow("Occupancy (%)") && !isPercentRow("Billable Hours"));
  const rows = [{ metric: "Shrinkage", "2027-01-04": "" }, { metric: "Billable Hours", "2027-01-04": "" }];
  const res = applyPaste(rows, "Shrinkage", "2027-01-04", [["12%"], ["400%"]], () => true);
  assert.equal(res.rows[0]["2027-01-04"], "12");
  assert.equal(res.rows[1]["2027-01-04"], "");
  assert.deepEqual(res.percentRefused, { count: 1, example: "400%" });
  // A % pasted onto a cell that is not typed in (calculated or locked) is skipped, not "refused".
  const locked = applyPaste(rows, "Billable Hours", "2027-01-04", [["12%"]], () => false);
  assert.equal(locked.percentRefused, undefined);
  assert.equal(locked.skipped, 1);
  const clean = (raw, metric) => misplacedPercent(metric, raw) ? { value: null, ambiguous: false } : cleanNumberIn(raw.replace(/%$/, ""), null);
  const pending = { fw: { a: { metric: "Shrinkage", period: "2027-01-04", value: "12%" }, b: { metric: "Billable Hours", period: "2027-01-04", value: "12%" } } };
  assert.deepEqual(unreadableEdits(pending, clean), ['Billable Hours 2027-01-04: "12%"']);
});

test("RA10-2: number checks on pasted text stay linear on long cells", async () => {
  assert.equal(looksLikeDecimalComma("12,5"), true);
  assert.equal(looksLikeDecimalComma("12,5 %"), true);
  assert.equal(looksLikeDecimalComma("abc"), false);
  for (const s of ["1".repeat(100000) + "x", ",".repeat(50000) + "1".repeat(50000) + "x", " ".repeat(50000) + "1,".repeat(25000) + "x"]) {
    const t0 = performance.now();
    looksLikeDecimalComma(s); cleanNumberIn(s, null); detectNumberLocale([s]);
    assert.ok(performance.now() - t0 < 200, `slow on ${s.slice(0, 6)}… (${s.length} chars)`);
  }
});

test("RC10-8: the Interval view opens on the first slot with demand", async () => {
  const { firstBusySlot, slotKeys } = await import("../lib/interval-scroll.ts");
  const rows = [{ metric: "FTE Required (#)", "00:00": 0, "07:30": "", "08:00": 12.5, "08:30": 13 }, { metric: "Forecast", "00:00": null, "08:00": 40 }];
  assert.deepEqual(slotKeys(rows), ["00:00", "07:30", "08:00", "08:30"]);
  assert.equal(firstBusySlot(rows), "08:00");
  assert.equal(firstBusySlot([{ metric: "x", "00:00": 0 }]), null);
});

test("RC10-3: staffing calculator limits read in the units on screen", async () => {
  const { limitMessage } = await import("../lib/staffing-limits.ts");
  assert.equal(limitMessage("sl_target", 0.8), "");
  assert.equal(limitMessage("sl_target", 1), "Service level target: must be above 0% and below 100%");
  assert.equal(limitMessage("shrinkage", 0.995), "");
  assert.match(limitMessage("hours_per_fte_week", 200), /at most 168 h\/week/);
  assert.equal(limitMessage("available_fte", null), "");
  assert.match(limitMessage("aht_seconds", NaN), /enter a number/);
});

test("RC11-11: a column is scrolled to just right of the sticky Metric column", async () => {
  const { headerScrollLeft } = await import("../lib/use-column-window.ts");
  assert.equal(headerScrollLeft(1200, 220), 972);
  assert.equal(headerScrollLeft(100, 220), 0);
  const src = readFileSync(join(FRONT, "lib/use-column-window.ts"), "utf8");
  assert.doesNotMatch(src, /header\.offsetLeft - 60/);
});

test("RC11-10: a running plan with a future date range is a forecast week, not 'not started'", async () => {
  const { pickKpiColumns } = await import("../lib/home-kpi.ts");
  const today = new Date("2026-12-22T12:00:00");
  const all = ["2026-12-14", "2026-12-21", "2026-12-28", "2027-01-04", "2027-01-11"];
  const r = pickKpiColumns(["2027-01-04", "2027-01-11"], today, all);
  assert.deepEqual([r.current, r.previous], ["2027-01-04", "2026-12-28"]);
  assert.ok(/forecast/.test(r.label) && !/not started/.test(r.label));
  const notYet = pickKpiColumns(["2027-01-04"], today, ["2027-01-04", "2027-01-11"]);
  assert.ok(/not started/.test(notYet.label));
  assert.match(readFileSync(join(FRONT, "app/page.tsx"), "utf8"), /pickKpiColumns\(actualColumns, new Date\(\), actualColumnsAll, shift\)/);
});

test("RC11-4: a missing plan shows one panel; the same toast is not shown twice", () => {
  const src = readFileSync(join(FRONT, "app/plan/plan-detail-client.tsx"), "utf8");
  assert.match(src, /error\?\.status === 404 \|\| error\?\.status === 403/);
  assert.match(src, /This plan does not exist, or you do not have access to it\./);
  assert.match(src, /isRollup \? "rollup" : ""\)/);
  const toast = readFileSync(join(FRONT, "app/_components/ToastProvider.tsx"), "utf8");
  assert.match(toast, /toastsRef\.current\.find\(\(t\) => t\.type === type && toastKey\(t\.message\) === toastKey\(message\)\)/);
  assert.match(toast, /window\.clearTimeout\(old\)/);                         // a repeat restarts the timer
  assert.match(src, /if \(!planId\) return;\n    setPlanMissing\(false\);/);
});

test("RC11-8: the area on screen refreshes first, with no round cap and a Retry", async () => {
  const src = readFileSync(join(FRONT, "app/planning/planning-client.tsx"), "utf8");
  assert.doesNotMatch(src, /round < 10/);
  assert.match(src, /while \(stale\) \{\n      if \(run !== summaryRun\.current\) break;/);
  assert.match(src, /Some cards could not be updated\./);
  const { staleFirst } = await import("../lib/workspace-refresh.ts");
  const plans = { 1: { stale: true, refreshable: true, business_area: "Mortgages" }, 2: { stale: true, refreshable: true, business_area: "Retail" }, 3: { stale: false, refreshable: true, business_area: "Retail" } };
  assert.deepEqual(staleFirst(plans, "retail"), [2, 1]);
});

test("RC11-13: loader subtitle contrast, card footer wrap, approval labels, date range names", () => {
  const css = readFileSync(join(FRONT, "app/globals.css"), "utf8");
  assert.match(css, /html\[data-theme="dark"\] \.global-loader-subtitle \{ color: var\(--muted\)/);
  assert.match(css, /\.wsx-gap \{ display: inline-flex; flex-wrap: wrap;/);
  const opt = readFileSync(join(FRONT, "app/rollup/optimise/page.tsx"), "utf8");
  assert.match(opt, /<th>Approval<\/th>/);
  assert.doesNotMatch(opt, />\{p\.approval_status\}</);
  const home = readFileSync(join(FRONT, "app/page.tsx"), "utf8");
  assert.match(home, /aria-label="Date range from"/);
  assert.match(home, /aria-label="Date range to"/);
});

test("Home KPI chips grade the value against its target, not the week-on-week change (RC11-2)", async () => {
  const { kpiStatus } = await import("../lib/home-kpi.ts");
  assert.equal(kpiStatus("Staffing Gap", -26.43), "Risk");          // a steady 26 FTE gap
  assert.equal(kpiStatus("Staffing Gap", 200), "Met");              // a shrinking surplus
  assert.equal(kpiStatus("Hiring Need", 26.43), "Risk");
  assert.equal(kpiStatus("Hiring Need", 0), "Met");
  assert.equal(kpiStatus("Service Level", 78, -2), "Risk");
  assert.equal(kpiStatus("Service Level", 82, 2), "Met");
  assert.equal(kpiStatus("Shrinkage", 34, 30), "Risk");
  assert.equal(kpiStatus("Attrition", 1, 2), "Met");
  assert.equal(kpiStatus("Shrinkage", 34, null), "Watch");
  assert.equal(kpiStatus("Staffing Gap", null), "Watch");
  const page = readFileSync(join(FRONT, "app/page.tsx"), "utf8");
  assert.ok(!/computeStatus/.test(page), "chips use kpiStatus only");
});

test("Consequential dialogs open on Cancel in dev and production alike (RC11-9)", () => {
  const confirms = sources(join(FRONT, "app")).filter((p) => /window\.confirm\(/.test(readFileSync(p, "utf8")));
  assert.deepEqual(confirms.map((p) => relative(FRONT, p)), [], "use ConfirmDialog, not window.confirm (Enter = OK)");
  const modal = readFileSync(join(FRONT, "app/_components/Modal.tsx"), "utf8");
  const pick = modal.slice(modal.indexOf("const pick"));
  assert.ok(pick.indexOf("[data-autofocus]") < pick.indexOf("document.activeElement"), "data-autofocus is checked first");
  const confirm = readFileSync(join(FRONT, "app/_components/ConfirmDialog.tsx"), "utf8");
  assert.ok(/onClick=\{onCancel\} data-autofocus/.test(confirm));
  // Replace / Delete / Remove / Make current dialogs mark their Cancel.
  for (const [file, label] of [["app/plan/plan-detail-client.tsx", "Delete plan"], ["app/plan/GovernancePanels.tsx", "Delete"],
    ["app/planning/planning-client.tsx", "Make this plan current"], ["app/shrinkage/shrinkage-client.tsx", "Replace Existing"]]) {
    const src = readFileSync(join(FRONT, file), "utf8");
    assert.ok(src.includes(label) && /data-autofocus/.test(src), `${file}: ${label} dialog opens on Cancel`);
  }
});

test("A plan the caller cannot change is read-only (RC11-3)", () => {
  const src = readFileSync(join(FRONT, "app/plan/plan-detail-client.tsx"), "utf8");
  assert.ok(/can_edit !== false/.test(src), "the page reads the server's can_edit");
  assert.ok(/const editLocked = isHistory \|\| !canWrite/.test(src));
  assert.ok(/onClick=\{\(\) => void saveAll\(\)\} disabled=\{isRollup \|\| editLocked/.test(src), "Save is off when read-only");
  assert.equal((src.match(/<fieldset className="plan-toolbar plan-fieldset" disabled=\{editLocked\}/g) ?? []).length, 2,
    "roster and roster upload toolbars are disabled as a whole");
  assert.match(src, /<fieldset className="plan-fieldset plan-fieldset--inline" disabled=\{editLocked\}/, "new-hire Add New");
  const ws = readFileSync(join(FRONT, "app/planning/planning-client.tsx"), "utf8");
  // The two column buttons need planner rights in the area shown; the header button in any area
  // (B16-26: a planner of an area with no plans yet could not create its first one), and the form
  // then offers only the areas where the person can plan.
  assert.equal((ws.match(/disabled=\{!canCreate\}/g) ?? []).length, 2, "column buttons need planner rights in this area");
  assert.equal((ws.match(/onClick=\{\(\) => openNewPlan\(\)\} disabled=\{!canCreateAny\}/g) ?? []).length, 1, "header button");
  assert.equal((ws.match(/onClick=\{\(\) => openNewPlan\(/g) ?? []).length, 3, "no other way to open the form");
  assert.match(ws, /const canCreate = Boolean\(me\) && canPlanIn\(selectedBa\);/);
  assert.match(ws, /const canCreateAny = Boolean\(me\?\.roles\.some\(\(m\) => canPlanIn\(m\.business_area\)\)\);/);
  assert.match(ws, /formOptions\.business_areas\.filter\(canPlanIn\)\.map/);
  assert.match(ws, /business_area: canPlanIn\(selectedBa\) \? selectedBa : "",/);
});

test("review on #125: baselines follow write rights; what-if stays personal; a roster question never hangs", () => {
  const src = readFileSync(join(FRONT, "app/plan/plan-detail-client.tsx"), "utf8");
  assert.match(src, /<BaselinesDriftPanel planId=\{planId\} weekShift=\{planShift\} isHistory=\{isHistory\} canWrite=\{canWrite\} \/>/);
  for (const h of ["handleApplyWhatIf = async () => {", "handleClearWhatIf = async () => {", "handleApplyScenario = async (scenario: SavedScenario) => {"]) {
    const body = src.slice(src.indexOf(h), src.indexOf(h) + 400);
    assert.match(body, /if \(!planId \|\| isRollup \|\| isHistory\)/, h);
  }
  assert.match(src, /setConflictAsk\(\(cur\) => \(cur === ask \? null : cur\)\)/);     // clears only its own question
  assert.match(src, /if \(!settled\) \{ settled = true; resolve\(yes\); \}/);
  assert.match(src, /useEffect\(\(\) => \(\) => conflictAskRef\.current\?\.answer\(false\), \[\]\)/);
});

test("FT/PT status is read by whole words, as the engine reads it (RB11-4)", async () => {
  const { ftptClass } = await import("../lib/roster-rules.ts");
  const fx = JSON.parse(readFileSync(join(FRONT, "../backend/tests/fixtures/ftpt_cases.json"), "utf8"));
  for (const v of fx.ft) assert.equal(ftptClass(v), "ft", v);
  for (const v of fx.pt) assert.equal(ftptClass(v), "pt", v);
  for (const v of fx.unknown) assert.equal(ftptClass(v), null, v);
});

test("Role mapping text round-trips and names lines it cannot read (RB11-3)", async () => {
  const { parseRoleMapping, formatRoleMapping } = await import("../lib/roster-rules.ts");
  const { mapping, errors } = parseRoleMapping("Case Manager = agent\nTeam Coach = Team Leader\n\nQA Lead = support\nbad line");
  assert.deepEqual(mapping, { "Case Manager": "agent", "Team Coach": "team_leader", "QA Lead": "support" });
  assert.deepEqual(errors, ["line 5"]);
  assert.deepEqual(parseRoleMapping(formatRoleMapping(mapping)).mapping, mapping);
});

test("Every row needs a business area: help says so; admins see older rows without one", () => {
  const help = readFileSync(join(FRONT, "app/help/help-content.tsx"), "utf8");
  assert.match(help, /is refused at upload with the rows listed/);
  const up = readFileSync(join(FRONT, "app/settings/DataUploads.tsx"), "utf8");
  assert.match(up, /\/api\/dq\/missing-business-area/);
  assert.match(up, /if \(!isTenantAdmin\) return;/);
  assert.match(up, /void loadDqStatus\(\);\n\s*void loadMissingBa\(\);/);       // refreshed after a save
});

test("RE12-1: every TypeScript file is type-checked and every test script runs", () => {
  const ts = JSON.parse(readFileSync(join(FRONT, "tsconfig.json"), "utf8"));
  assert.ok(ts.include.includes("proxy.ts"), "proxy.ts (the middleware that sets the CSP and gates /api) is type-checked");
  const pkg = JSON.parse(readFileSync(join(FRONT, "package.json"), "utf8"));
  const run = pkg.scripts.test;
  const runner = readFileSync(join(FRONT, "scripts/run-tz-tests.mjs"), "utf8");
  // Browser checks run by their own CI job are not unit tests.
  const ci = readFileSync(join(FRONT, "../.github/workflows/ci.yml"), "utf8");
  const inBrowser = ["a11y.mjs", "chart-hover.mjs", "e2e.mjs"];
  for (const f of inBrowser) assert.ok(ci.includes(`node scripts/${f}`), `${f} is not run by CI`);
  const browser = new Set([...inBrowser, "run-tz-tests.mjs"]);
  for (const f of readdirSync(join(FRONT, "scripts")).filter((f) => f.endsWith(".mjs") && !browser.has(f))) {
    assert.ok(run.includes(`scripts/${f}`) || runner.includes(f), `${f} is not run by npm test`);
  }
  assert.match(runner, /Asia\/Kolkata/);                 // a zone east of UTC
});

test("RD12-4: a blank business-areas field never makes an all-areas API key", async () => {
  const { keyBusinessAreas } = await import("../lib/key-scope.ts");
  assert.deepEqual(keyBusinessAreas(""), []);
  assert.deepEqual(keyBusinessAreas("   "), []);
  assert.deepEqual(keyBusinessAreas("*"), ["*"]);
  assert.deepEqual(keyBusinessAreas("Retail, Cards ,"), ["Retail", "Cards"]);
  const src = readFileSync(join(FRONT, "app/settings/FeedsSettings.tsx"), "utf8");
  assert.match(src, /!keyBusinessAreas\(newKey\.bas\)\.length\} onClick=\{\(\) => void createKey\(\)\}/);
  for (const f of ["app/settings/FeedsSettings.tsx", "app/settings/settings-client.tsx"]) {
    assert.doesNotMatch(readFileSync(join(FRONT, f), "utf8"), /!\w+(\.\w+)*\.trim\(\) \? \["\*"\]/, f);   // no "blank means all"
  }
});

test("RC12-1: toasts that differ only by their request reference are one toast", async () => {
  const { toastKey } = await import("../lib/toast-key.ts");
  assert.equal(toastKey("Plan not found (ref abc123)"), toastKey("Plan not found (ref def456)"));
  assert.equal(toastKey("Plan not found (ref abc123)"), "Plan not found");
  assert.notEqual(toastKey("Plan not found"), toastKey("Could not save"));
  const src = readFileSync(join(FRONT, "app/_components/ToastProvider.tsx"), "utf8");
  assert.match(src, /toastKey\(t\.message\) === toastKey\(message\)/);
});

test("RD12-6: compare cards show requirement, supply and over/under for every plan type", async () => {
  const { compareCards } = await import("../lib/metric-rows.ts");
  const kinds = {
    volume: ["FTE Required @ Forecast Volume", "Projected Supply HC", "FTE Over/Under vs MTP"],
    fte: ["FTE Required (#)", "Projected Supply HC", "FTE Over/Under (#)"],
    billable: ["Billable FTE Required (#)", "Headcount Required With Shrinkage (#)", "Projected Supply HC", "FTE Over/Under (#)"],
  };
  for (const [kind, rows] of Object.entries(kinds)) {
    const cards = compareCards((m) => rows.includes(m));
    assert.deepEqual(cards.map((c) => c.title), ["FTE Required", "Projected Supply HC", "FTE Over/Under"], kind);
  }
  assert.equal(compareCards((m) => kinds.billable.includes(m))[0].metric, "Headcount Required With Shrinkage (#)");
  const src = readFileSync(join(FRONT, "app/plan/PlanCompareView.tsx"), "utf8");
  assert.match(src, /compareCards\(/);
  assert.doesNotMatch(src, /KEY_METRICS/);
});

test("RC12-6: demand and working-day notes show on every tab, not under the Shrinkage tab's leave heading", () => {
  const src = readFileSync(join(FRONT, "app/plan/plan-detail-client.tsx"), "utf8");
  assert.match(src, /\{notesFor\(supplyMeta, \["demand", "calendar"\]\)\.length \? \(/);          // not tied to a tab
  assert.match(src, /activeConfig\.key === "shr" && notesFor\(supplyMeta, \["leave"\]\)/);
  assert.match(src, /activeConfig\.key === "attr" && notesFor\(supplyMeta, \["leavers"\]\)/);
  assert.match(src, /m\.warning_topics/);
});

test("RD12-5: Settings › Cost opens each scope on this week and asks before replacing a version", () => {
  const src = readFileSync(join(FRONT, "app/settings/CostSettings.tsx"), "utf8");
  assert.doesNotMatch(src, /if \(latest\) setEff\(latest\.effective_date\)/);
  assert.match(src, /setEff\(mondayIso\(\)\);/);
  assert.match(src, /versions\.some\(\(v\) => v\.effective_date === eff\)\) \{\s*setAskReplace\(eff\)/);
  assert.match(src, /settings, replace \}/);
});

test("RD12-5 (review on #141): a 409 from the server opens the replace question", () => {
  const src = readFileSync(join(FRONT, "app/settings/CostSettings.tsx"), "utf8");
  assert.match(src, /if \(run === scopeRun\.current && e\?\.status === 409 && !replace\) \{ setAskReplace\(eff\); return; \}/);
});

test("RA12-6: a tab keeps at most 3 requests in progress and retries only a short busy refusal", async () => {
  const { createGate, retryDelayMs } = await import("../lib/request-gate.ts");
  const gate = createGate(3);
  let active = 0, peak = 0;
  const job = () => gate(async () => { active += 1; peak = Math.max(peak, active); await new Promise((r) => setTimeout(r, 5)); active -= 1; return 1; });
  const out = await Promise.all(Array.from({ length: 9 }, job));          // a plan page opens with about nine
  assert.equal(out.length, 9);
  assert.equal(peak, 3);
  assert.ok(retryDelayMs(429, "1", 0) >= 1000);                           // too many in progress
  assert.ok(retryDelayMs(503, "2", 2) >= 2000);
  assert.equal(retryDelayMs(429, "60", 0), null);                         // a rate limit is not retried
  assert.equal(retryDelayMs(429, null, 0), null);
  assert.equal(retryDelayMs(429, "1", 3), null);                          // gives up after 3 tries
  assert.equal(retryDelayMs(500, "1", 0), null);
  const api = readFileSync(join(FRONT, "lib/api.ts"), "utf8");
  assert.match(api, /const gate = createGate\(3\);/);
});

test("RA12-6 (review on #137): a call arriving while a slot is handed over cannot push the tab past the limit", async () => {
  const { createGate } = await import("../lib/request-gate.ts");
  const gate = createGate(1);
  let active = 0, peak = 0;
  const job = (ms) => gate(async () => { active += 1; peak = Math.max(peak, active); await new Promise((r) => setTimeout(r, ms)); active -= 1; });
  const first = job(5);
  const second = job(1);                       // waits for the first
  await first;
  const late = job(1);                         // arrives in the same tick as the hand-over
  await Promise.all([second, late]);
  assert.equal(peak, 1);
});

test("RC12-4/RC12-9: raw previews say when a file cannot be saved; the missing-area list sits above the grid", async () => {
  const shr = readFileSync(join(FRONT, "app/shrinkage/shrinkage-client.tsx"), "utf8");
  const { blockingText } = await import("../lib/dq-text.ts");
  assert.equal(blockingText({ status: "ok", issues: [] }), "");
  assert.equal(blockingText({ status: "blocked", issues: [{ severity: "error", message: "2 row(s) name no business area (row 3, row 6)." },
    { severity: "warning", message: "x" }] }), "2 row(s) name no business area (row 3, row 6).");
  assert.match(shr, /blockingText\(res\.data_quality\)/);
  assert.equal((shr.match(/if \(state\.blocked\) \{/g) ?? []).length, 2, "both save paths stop on a blocked preview");
  assert.match(shr, /setAttrRawRows\(problem \? \[\] : sourceRows\)/);
  const up = readFileSync(join(FRONT, "app/settings/DataUploads.tsx"), "utf8");
  const warn = up.indexOf('className="uploads-warn uploads-warn--block"');
  const grid = up.indexOf('<div className="uploads">');
  assert.ok(warn >= 0 && grid >= 0 && warn < grid, "the warning is rendered before the grid, not inside it");
  assert.match(up, /key=\{`\$\{d\.kind\}\|\$\{d\.scope_key \?\? ""\}`\}/);
  assert.match(up, /MISSING_BA_FIX\[d\.kind\]/);
});

test("RC12-2/3/11a: 'may I edit' and 'is it History' are separate questions on the plan page", () => {
  const src = readFileSync(join(FRONT, "app/plan/plan-detail-client.tsx"), "utf8");
  const gov = readFileSync(join(FRONT, "app/plan/GovernancePanels.tsx"), "utf8");
  const cell = readFileSync(join(FRONT, "app/plan/RosterCell.tsx"), "utf8");
  assert.ok(!/\bisLocked\b/.test(src) && !/\bisLocked\b/.test(gov), "no flag answers both questions");
  // Roster cells cannot be typed into on a read-only plan, and every roster write stops first.
  assert.match(src, /onCommit=\{commitRosterCell\}\s*readOnly=\{editLocked\}/);
  assert.match(cell, /readOnly=\{readOnly\}/);
  for (const h of ["const handleRosterCellChange = ", "const saveRoster = ", "const handleRosterUndo = ", "const handleRosterUpload = ",
                   "const applyRosterAction = ", "const handleConfirmNhClasses = "]) {
    const at = src.indexOf(h);
    assert.ok(at >= 0, `${h} not found`);
    assert.match(src.slice(at, at + 220), /editLocked/, h);
  }
  // Readers see drift; History does not; taking a baseline needs write rights.
  assert.match(gov, /if \(!selected \|\| isHistory\) \{ setDrift\(null\)/);
  assert.match(gov, /\{canTake && canWrite && !isHistory \? \(/);
  // Exports and views stay outside the disabled toolbars.
  for (const label of ["Workstatus Dataset", "Download Template", "Training Details", "Download Dataset"]) {
    const at = src.indexOf(`>\n                ${label}`) >= 0 ? src.indexOf(`>\n                ${label}`) : src.indexOf(`${label}\n`);
    assert.ok(at >= 0, `${label} button not found`);     // review on #135: -1 made the check vacuous
    const before = src.slice(0, at);
    assert.ok(before.lastIndexOf("</fieldset>") > before.lastIndexOf("<fieldset"), `${label} is outside a disabled fieldset`);
  }
  // A note cannot be typed on a read-only plan; what-ifs and scenarios are personal, closed only on History.
  assert.match(src, /readOnly=\{editLocked\}\s*aria-readonly=\{editLocked\}\s*onChange=\{\(event\) => setNoteText/);
  assert.match(src, /onClick=\{\(\) => void handleApplyScenario\(scenario\)\}\s*disabled=\{scenarioBusy \|\| isHistory\}/);
  assert.match(src, /onClick=\{handleApplyWhatIf\} disabled=\{isHistory \|\| whatIfFailed\}/);
});

test("B13-28: typing in a field cancels its reset; other edits do not", async () => {
  const { settingChanged, settingsSaveBody, stillReset } = await import("../lib/settings-payload.ts");
  const loaded = { shrinkage_pct: 0.3, tl_agent_ratio: 12, nesting_weeks: 2, nesting_productivity_pct: [50, 75] };
  const typed = { ...loaded, shrinkage_pct: 0.35 };
  assert.deepEqual(stillReset(["shrinkage_pct"], typed, loaded), []);
  assert.deepEqual(settingsSaveBody(typed, loaded, stillReset(["shrinkage_pct"], typed, loaded)), { shrinkage_pct: 0.35 });
  // Reset after an edit, then another field is changed: the reset stays.
  const reset = ["shrinkage_pct"];
  assert.equal(stillReset(reset, { ...typed, tl_agent_ratio: 10 }, typed), reset);
  // A group member reset and not itself edited still goes as null.
  const weeks = { ...loaded, nesting_weeks: 3 };
  const left = stillReset(["nesting_productivity_pct"], weeks, loaded);
  assert.deepEqual(settingsSaveBody(weeks, loaded, left), { nesting_weeks: 3, nesting_productivity_pct: null });
  const src = readFileSync(join(FRONT, "app/settings/settings-client.tsx"), "utf8");
  assert.match(src, /setResetKeys\(\(prev\) => stillReset\(prev, payload, before\)\)/);
});

test("B13-V2: a scope carries only the fields of its own type", async () => {
  const { settingsScope } = await import("../lib/settings-payload.ts");
  const picked = { location: "UK", businessArea: "Retail", subBusinessArea: " Cards ", channel: "Voice", site: "" };
  const none = { location: null, business_area: null, sub_business_area: null, channel: null, site: null };
  assert.deepEqual(settingsScope("global", picked), { scope_type: "global", ...none });
  assert.deepEqual(settingsScope("location", picked), { scope_type: "location", ...none, location: "UK" });
  assert.deepEqual(settingsScope("hier", picked),
    { scope_type: "hier", ...none, business_area: "Retail", sub_business_area: "Cards", channel: "Voice" });
});

test("B13-31: percentages show without floating-point noise", async () => {
  const { toPctInput } = await import("../lib/settings-payload.ts");
  assert.deepEqual([0.55, 0.57, 85, 1, "x"].map((v) => toPctInput(v, 60)), [55, 57, 85, 100, 60]);
});

test("B13-1/B13-2: a cost version shows its agency figures, and never a guessed currency", async () => {
  const { costSummary } = await import("../lib/money.ts");
  assert.equal(costSummary({ agency_available: false }, "ba"), "no agency staff");
  assert.equal(costSummary({ agency_available: true, agency_lead_weeks: 4 }, "ba"), "agency lead 4 wk · uses agency staff");
  assert.doesNotMatch(costSummary({ annual_cost_per_fte: 300000, agency_cost_per_hour: 20 }, "ba_site"), /£/);
  assert.match(costSummary({ annual_cost_per_fte: 300000 }, "global"), /£300,000/);
  assert.match(costSummary({ annual_cost_per_fte: 300000, currency: "INR" }, "site"), /₹3,00,000/);
  assert.equal(costSummary({}, "global"), "(empty)");
});

test("B13-19/B13-20: a feed's half-typed credentials and unreadable mapping lines are never ignored", async () => {
  const { feedCredentials, parseMapping } = await import("../lib/feed-form.ts");
  const blank = { auth_type: "header", token: "", username: "", password: "", header: "", value: "" };
  assert.equal(feedCredentials(blank), null);                                       // the saved pair is kept
  assert.deepEqual(feedCredentials({ ...blank, header: "Authorization" }), { header: "Authorization", value: "" });
  assert.deepEqual(feedCredentials({ ...blank, value: "s" }), { header: "", value: "s" });
  assert.deepEqual(feedCredentials({ ...blank, auth_type: "bearer", token: "t" }), { token: "t" });
  assert.equal(feedCredentials({ ...blank, auth_type: "none", token: "t" }), null);
  assert.deepEqual(parseMapping("Week Start = week\n\nBad line: x\nA = b=c\n= y"),
    { mapping: { "Week Start": "week", A: "b=c" }, errors: ["line 3", "line 5"] });
  const src = readFileSync(join(FRONT, "app/settings/FeedsSettings.tsx"), "utf8");
  assert.match(src, /header: f\.auth_type === "header" && f\.credentials_set \? "" : EMPTY\.header/);
  assert.match(src, /await navigator\.clipboard\.writeText\(shownSecret\); notify\("success", "Copied\."\)/);   // B13-18
});

test("Settings panels drop a late reply and refuse a save before the scope on screen has loaded (B13-3/7/14/17/25/30)", () => {
  const read = (f) => readFileSync(join(FRONT, "app/settings", f), "utf8");
  const page = read("settings-client.tsx");
  const load = page.slice(page.indexOf("const loadSettings = async"), page.indexOf("const loadCriticalTeamOptions = async"));
  assert.match(load, /const run = \+\+settingsRun\.current;/);
  assert.equal((load.match(/if \(run !== settingsRun\.current\) return;/g) ?? []).length, 2, "after the reply and in the catch");
  assert.match(load, /if \(run === settingsRun\.current\) setLoading\(false\);/);
  const save = page.slice(page.indexOf("const saveSettings = async"), page.indexOf("const scopeNote"));
  assert.ok(save.indexOf('settingsLoad !== "ready"') >= 0 && save.indexOf('settingsLoad !== "ready"') < save.indexOf("apiPost("));
  assert.match(save, /await loadSettings\(\);/);                                    // B13-V3: the overlay stays for the reload
  const up = read("DataUploads.tsx");
  assert.match(up, /if \(active\) setCurrent\(next\)/);
  assert.match(up, /item === "holidays" && scopeReady/);                            // B13-8
  assert.match(up, /const blocked = !scopeReady \|\| readOnly;/);
  assert.match(read("CostSettings.tsx"), /disabled=\{!canEdit \|\| busy \|\| loading\}/);
  assert.match(read("DeflectionSettings.tsx"), /if \(active\) setPoints\(r\.points/);
  assert.match(read("SupplyModelSettings.tsx"), /if \(run !== suggestRun\.current\) return;/);
  assert.match(read("DimensionSettings.tsx"), /disabled=\{busy \|\| !loaded\}/);
});

test("Settings › Cost: a save's reply never shows under a scope chosen meanwhile (B13-3)", () => {
  const src = readFileSync(join(FRONT, "app/settings/CostSettings.tsx"), "utf8");
  assert.match(src, /useEffect\(\(\) => \{\s*scopeRun\.current \+= 1;/);
  assert.equal((src.match(/const run = scopeRun\.current;/g) ?? []).length, 2, "save and remove");
  assert.equal((src.match(/if \(run === scopeRun\.current\) (?:setVersions|\{[^}]*setVersions)\(/g) ?? []).length, 2);
});

test("Home cards use the first metric that has a value, value and change from one row (B16-7)", async () => {
  const { ATTRITION_ROWS, SHRINKAGE_ROWS, metricDelta, metricSeries, metricValue } = await import("../lib/home-kpi.ts");
  const [w1, w2, w3] = ["2030-01-07", "2030-01-14", "2030-01-21"];
  // The engine lists every row, planned first, with nulls: the card showed planned 0.23 for actual 3.45.
  const attr = [{ metric: "Planned Attrition %", [w1]: 0.23, [w2]: 0.23, [w3]: 0.23 },
    { metric: "Actual Attrition %", [w1]: 1.45, [w2]: 3.45, [w3]: null }];
  assert.equal(metricValue(attr, ATTRITION_ROWS, w2), 3.45);
  assert.equal(metricDelta(attr, ATTRITION_ROWS, w2, w1), 2);
  assert.equal(metricValue(attr, ATTRITION_ROWS, w3), 0.23);            // a week ahead has only the plan
  assert.equal(metricDelta(attr, ATTRITION_ROWS, w3, w2), 0);           // planned against planned, never actual
  assert.deepEqual(metricSeries(attr, ATTRITION_ROWS, [w1, w2, w3]), [1.45, 3.45]);
  const shr = [{ metric: "Overall Shrinkage %", [w1]: null, [w2]: null }, { metric: "Planned Shrinkage %", [w1]: 28, [w2]: 30 }];
  assert.equal(metricValue(shr, SHRINKAGE_ROWS, w2), 30);
  assert.equal(metricDelta(shr, SHRINKAGE_ROWS, w2, w1), 2);
  assert.deepEqual(metricSeries(shr, SHRINKAGE_ROWS, [w1, w2]), [28, 30]);
  assert.equal(metricValue([{ metric: "Overall Shrinkage %", [w1]: 0 }], SHRINKAGE_ROWS, w1), 0);   // 0 is a value
});

test("Home drivers compare two real weeks and use the rows the engine writes (B16-8/9/10, B16-V1)", async () => {
  const { gapDrivers } = await import("../lib/home-kpi.ts");
  const [w1, w2, last] = ["2030-01-07", "2030-01-14", "2030-06-03"];
  const row = (metric, a, b, z = b) => ({ metric, [w1]: a, [w2]: b, [last]: z });
  const none = { upper: [], fw: [], shr: [], attr: [], nh: [] };
  const upper = [row("FTE Required @ Forecast Volume", 90, 100), row("FTE Required @ Actual Volume", 0, 0), row("Projected Supply HC", 100, 100)];
  const drivers = (t, cur = w2, prev = w1, today = w2) => gapDrivers({ ...none, ...t }, cur, prev, today).map((d) => [d.title, Number(d.fte.toFixed(2)), d.detail]);

  // No actuals loaded: "@ Actual Volume" is 0 and must not be the requirement.
  assert.deepEqual(drivers({ upper, fw: [row("Forecast", 4000, 4400)] }), [["Volume", -10, "4000 → 4400 contacts"]]);
  // First live week: no previous week, so nothing moved (it was compared with the plan's last week).
  assert.deepEqual(drivers({ upper, fw: [row("Forecast", 4000, 4000, 5500)], shr: [row("Planned Shrinkage %", 30, 30, 10)],
    attr: [row("Planned Attrition %", 1, 1, 3)] }, w1, null), []);
  // A figure missing in the previous week is not 0 % (was "Shrinkage 0.0% → 30.0%").
  assert.deepEqual(drivers({ upper, shr: [row("Overall Shrinkage %", null, 30)] }), []);
  assert.deepEqual(drivers({ upper, shr: [row("Overall Shrinkage %", 30, 37)] }), [["Shrinkage", -11.11, "30.0% → 37.0%"]]);
  // Handle time under its real names, on volume and on billable-transaction plans.
  for (const name of ["Forecast AHT/SUT", "AHT/SUT"]) {
    assert.deepEqual(drivers({ upper, fw: [row(name, 300, 400)] }), [["AHT/SUT", -33.33, "300 → 400 sec"]]);
  }
  // Attrition % is already weekly: 1 % -> 3 % of 100 people is 2 people, not 2/52.
  assert.deepEqual(drivers({ upper, attr: [row("Actual Attrition %", 1, 3)] }), [["Attrition", -2, "1.0% → 3.0%"]]);
  // A class in a week still ahead has actual 0: not a shortfall until the week has come.
  const nh = [row("Planned New Hire HC (#)", 0, 8), row("Actual New Hire HC (#)", 0, 0)];
  assert.deepEqual(drivers({ upper, nh }, w2, w1, "2030-01-13"), []);
  assert.deepEqual(drivers({ upper, nh }, w2, w1, "2030-01-14"), [["Hiring", -8, "0.0 of 8.0 starts"]]);
  // Biggest first.
  assert.deepEqual(drivers({ upper, nh, fw: [row("Forecast", 4000, 4400)] }).map((d) => d[0]), ["Volume", "Hiring"]);
});

test("Home Inbox: settings defaults are not workload, and a failed request is not missing data (B16-12/13)", async () => {
  const { hasWorkload } = await import("../lib/home-kpi.ts");
  const w = "2030-01-07";
  assert.equal(hasWorkload([{ metric: "Forecast", [w]: null }, { metric: "AHT/SUT", [w]: 300 }, { metric: "Efficiency", [w]: 85 },
    { metric: "Planned Shrinkage %", [w]: 30 }]), false);
  for (const metric of ["Forecast", "Actual Volume", "Billable Hours", "Billable FTE Required", "Billable Txns", "Total FTE Demand (#)"]) {
    assert.equal(hasWorkload([{ metric, [w]: 5 }]), true, metric);
  }
  const page = readFileSync(join(FRONT, "app/page.tsx"), "utf8");
  assert.match(page, /\/api\/forecast\/shrinkage\?plan_id=\$\{planId\}/);
  assert.match(page, /\/api\/forecast\/attrition\?plan_id=\$\{planId\}/);
  assert.match(page, /const isEmpty = \(rows: [^)]*\) => rows !== null && !rows\.length;/);
  assert.match(page, /if \(!hasCritical && !unchecked\)/);
});

test("Shrinkage chart: one line per sub-area, no figure is a gap (B16-40)", async () => {
  const { lineFromRows } = await import("../lib/line-rows.ts");
  const row = (week, sub_business_area, overall_pct) => ({ week, program: "Retail", sub_business_area, channel: "Voice", overall_pct });
  const c = lineFromRows([row("2030-01-07", "Cards", 20), row("2030-01-07", "Loans", 40), row("2030-01-14", "Cards", null),
    row("2030-01-14", "Loans", 0)], "week", "overall_pct", "Shrink");
  assert.deepEqual(c.series.map((s) => [s.name, s.points.map((p) => p.y)]),
    [["Shrink: Voice · Retail · Cards", [20, null]], ["Shrink: Voice · Retail · Loans", [40, 0]]]);
  const two = lineFromRows([row("2030-01-07", "All", 20), { ...row("2030-01-07", undefined, 30), channel: "Chat" }], "week", "overall_pct", "Shrink");
  assert.deepEqual(two.series.map((s) => s.name), ["Shrink: Voice · Retail", "Shrink: Chat · Retail"]);
});

test("Pages drop a late reply for filters, an area or a scope left since (B16-2/27/37/39)", () => {
  const data = readFileSync(join(FRONT, "app/dataset/page.tsx"), "utf8");
  assert.equal((data.match(/if \(!active\) return;/g) ?? []).length, 3);
  assert.doesNotMatch(data, /toISOString/);                                          // B16-1: the user's own day
  assert.doesNotMatch(data, /channelsInitialized/);                                  // B16-3: no channel chosen = all
  const ws = readFileSync(join(FRONT, "app/planning/planning-client.tsx"), "utf8");
  assert.match(ws, /\.then\(\(res\) => active && setPlans\(res\.plans \?\? \[\]\)\)/);
  assert.match(ws, /if \(!active\) return;\n        setPlans\(\[\]\);/);                 // failed: not the last area's plans
  assert.match(ws, /active && setHeadcountSbas\(res\.sub_business_areas/);
  assert.match(ws, /const shortCount = plans\.filter\(isShort\)\.length;/);            // B16-28: counts what it lists
  assert.match(ws, /!segmentOptions\.includes\(segmentFilter\)\) setSegmentFilter\("All"\)/);   // B16-V2
  assert.match(ws, /!dimValueOptions\.includes\(dimFilterVal\)\) setDimFilterVal\("All"\)/);
  const shr = readFileSync(join(FRONT, "app/shrinkage/shrinkage-client.tsx"), "utf8");
  assert.match(shr, /scopeRun\.current \+= 1;[^]{0,160}setAttrRows\(\[\]\);\n    setAttrRawRows\(\[\]\);\n    setAttrForecast\(null\);/);
  assert.match(shr, /if \(run === scopeRun\.current\) setAttrRows\(res\.rows \?\? \[\]\);/);
  const upload = shr.slice(shr.indexOf("const handleAttritionUpload"), shr.indexOf("const saveAttrition"));
  assert.equal((upload.match(/if \(run !== scopeRun\.current\) return;/g) ?? []).length, 3);
  // A second file that fails must not leave the first one's rows to be saved.
  assert.match(upload, /setAttrRows\(\[\]\);\n    setAttrRawRows\(\[\]\);\n    setLoading\(true\);/);
  assert.match(shr, /Every other week is kept, so past weeks stay available for an audit\./);   // B16-38 (owner decision)
});

test("spec 0004: the transfer and promotion dates are saved on the roster", () => {
  const src = readFileSync(join(FRONT, "app/plan/plan-detail-client.tsx"), "utf8");
  for (const id of ["transfer_date", "transfer_return_date", "promotion_date", "promotion_stop_date"]) {
    assert.match(src, new RegExp(`\\{ id: "${id}", label: `));
    assert.match(src, new RegExp(`^  ${id.replaceAll("_", "")}: "${id}",$`, "m"));
  }
  for (const off of ["tpForm.transfer_type", "promoForm.promo_type", "twpForm.transfer_type"]) {
    assert.ok(src.includes(`disabled={${off} !== "interim"}`), off);
  }
});

test("B15-16: the Fill dialog reads numbers by the grid's rule", async () => {
  const { typedNumber } = await import("../lib/bulk-edit.ts");
  assert.deepEqual(["1,250", "1,25,000", "-1.5", "0", "2%"].map(typedNumber), [1250, 125000, -1.5, 0, 2]);
  for (const bad of ["", "  ", "%", "1e3", "0x10", "12,5", "abc"]) assert.ok(Number.isNaN(typedNumber(bad)), bad);
});

test("B15-11: a chart label that is not a filter value does not filter the dashboard", async () => {
  const { isFilterValue } = await import("../lib/hub-filters.ts");
  for (const [k, v] of [["ba", "(none)"], ["site", "(no site)"], ["loc", "(not set)"], ["ch", "Voice, Chat"]]) assert.ok(!isFilterValue(k, v), v);
  // Names other than an LOB may contain a comma, and "" clears a filter.
  for (const [k, v] of [["ba", "Cards, UK"], ["ch", "Voice"], ["site", ""]]) assert.ok(isFilterValue(k, v), v);
});

test("B15-41: the staffing calculator shows the percentage it calculates with", async () => {
  const { shownPct } = await import("../lib/staffing-limits.ts");
  assert.deepEqual([0.2735, 0.2995, 0.8, 0.57, 1 / 3].map(shownPct), [27.35, 29.95, 80, 57, 33.3333]);
});

// Runs ``fn`` with a browser-like window; ``setItem`` can be made to fail.
async function withWindow(win, fn) {
  const before = globalThis.window;
  globalThis.window = win;
  try { return await fn(); } finally { if (before === undefined) delete globalThis.window; else globalThis.window = before; }
}

test("B17-21/25: uploaded CSV files are read with comma, semicolon or tab", () => {
  assert.deepEqual(csvRows("date;volume\n04.01.2027;1250,5"), [{ date: "04.01.2027", volume: "1250,5" }]);
  assert.deepEqual(csvRows("\ufeff\r\n date , volume \r\n2027-01-04,\"1,250\"\r\n,\r\n"), [{ date: "2027-01-04", volume: "1,250" }]);
  assert.deepEqual(csvRows("\n\na;b\n1;2"), [{ a: "1", b: "2" }]);       // the header is the first line that is not blank
  assert.deepEqual(csvRows("a\tb\n1"), [{ a: "1", b: "" }]);
  assert.deepEqual(csvRows(""), []);
});

test("B17-22/26/V1: files are read by the server or refused, never read wrongly", () => {
  const parse = readFileSync(join(FRONT, "lib/parse.ts"), "utf8");
  assert.match(parse, /new TextDecoder\("utf-8", \{ fatal: true \}\)/);
  assert.doesNotMatch(parse, /await file\.text\(\)/);
  const excel = readFileSync(join(FRONT, "lib/excel.ts"), "utf8");
  assert.match(excel, /\/api\/forecast\/ingest\/original/);
  // The old .xls format is not offered and is refused (spec 0005).
  assert.doesNotMatch(excel, /tabularjs/);
  assert.match(parse, /if \(ext !== "csv"\) throw/);
  for (const page of ["app/settings/DataUploads.tsx", "app/_components/HiringCadence.tsx", "app/shrinkage/shrinkage-client.tsx", "app/plan/plan-detail-client.tsx"]) {
    assert.doesNotMatch(readFileSync(join(FRONT, page), "utf8"), /\bxls\b/, page);
  }
});

test("spec 0006: a temporary move keeps the old team and role; another area needs its lower levels", async () => {
  const { applyPromotion, applyTransfer, moveProblem } = await import("../lib/roster-rules.ts");
  const plan = { business_area: "Retail", sub_business_area: "Cards", channel: "Voice", site: "Leeds" };
  const agent = { brid: "A1", role: "Agent", biz_area: "Retail", sub_biz_area: "Cards", lob: "Voice", site: "", class_ref: "C1" };
  const to = { biz_area: "Loans", sub_biz_area: "Home", lob: "Chat", site: "York", transfer_type: "interim", date_from: "2030-02-04", date_to: "2030-03-04" };
  const away = applyTransfer(agent, to, plan);
  assert.deepEqual([away.biz_area, away.site, away.old_biz_area, away.old_sub_biz_area, away.old_lob, away.old_site, away.old_class_ref],
    ["Loans", "York", "Retail", "Cards", "Voice", "Leeds", "C1"]);       // a blank level is the plan's own
  assert.deepEqual([away.transfer_date, away.transfer_return_date, away.current_status], ["2030-02-04", "2030-03-04", "Interim Transfer"]);
  assert.equal(agent.old_biz_area, undefined, "the row given is not changed");
  // A second move after the return starts from the old team; one before it from the team the agent is in.
  assert.equal(applyTransfer(away, { ...to, date_from: "2030-04-01", date_to: "" }, plan).old_biz_area, "Retail");
  assert.equal(applyTransfer(away, { ...to, date_from: "2030-02-20", date_to: "" }, plan).old_biz_area, "Loans");
  const perm = applyTransfer(away, { ...to, transfer_type: "perm", site: "" }, plan);
  assert.deepEqual([perm.old_biz_area, perm.transfer_return_date, perm.site], ["", "", ""]);
  const lead = applyPromotion(agent, { promo_type: "interim", role: "Team Leader", date_from: "2030-02-04", date_to: "2030-03-04" });
  assert.deepEqual([lead.role, lead.old_role, lead.promotion_stop_date], ["Team Leader", "Agent", "2030-03-04"]);
  assert.equal(applyPromotion(lead, { promo_type: "perm", role: "SME", date_from: "2030-05-01" }).old_role, "");

  const lists = { sub_business_areas: ["Home"], channels: ["Chat"], sites: ["York"] };
  assert.equal(moveProblem(to, "transfer", lists), null);
  assert.match(moveProblem({ biz_area: "Loans", transfer_type: "perm" }, "transfer", lists), /sub business area, channel, site/);
  assert.equal(moveProblem({ biz_area: "Loans", lob: "Chat", sub_biz_area: "Home", transfer_type: "perm" }, "transfer", { ...lists, sites: [] }), null);
  assert.match(moveProblem({ ...to, date_from: "" }, "transfer", lists), /effective date/);
  assert.match(moveProblem({ ...to, date_to: "2030-02-04" }, "transfer", lists), /after the effective date/);
  assert.match(moveProblem({ promo_type: "perm" }, "promotion", lists), /new role/);
});

test("spec 0006: a warning a few minutes before the sign-in ends", async () => {
  const { sessionNotice } = await import("../lib/session-notice.ts");
  assert.deepEqual([null, 3600, 301].map(sessionNotice), [null, null, null]);
  assert.match(sessionNotice(300), /ends in about 5 minutes\. Save your work/);
  assert.match(sessionNotice(59), /less than a minute/);
  assert.match(sessionNotice(0), /has ended/);
  // A provider that renews by itself is not warned about, unless a renewal failed.
  assert.match(readFileSync(join(FRONT, "lib/auth.ts"), "utf8"), /currentUser\.refresh_token && !renewFailed\)\) return null;/);
  assert.match(readFileSync(join(FRONT, "app/_components/AuthGate.tsx"), "utf8"), /<SessionNotice \/>\{children\}/);
});

test("spec 0006: long lists are shown 100 at a time and exported whole", () => {
  const read = (p) => readFileSync(join(FRONT, p), "utf8");
  assert.match(read("app/_components/Pager.tsx"), /export const PAGE_ROWS = 100;/);
  const data = read("app/dataset/page.tsx");
  assert.match(data, /<DataTable data=\{pageRows\} maxRows=\{0\}/);
  assert.match(data, /downloadCsv\(`planner_dataset[^\n]*, rows\)/);
  const plans = read("app/planning/planning-client.tsx");
  assert.match(plans, /const rows = visiblePlans\.map/);
  assert.match(plans, /\{shownPlans\.map/);
  assert.match(plans, /\{planPager\}/);
});

test("spec 0006: a completed week's gap is explained by its actuals", async () => {
  const { gapDrivers, mixedSeries, plannedUsed, reasonWeeks } = await import("../lib/home-kpi.ts");
  const [w1, w2] = ["2030-01-07", "2030-01-14"];
  const row = (metric, a, b) => ({ metric, [w1]: a, [w2]: b });
  const upper = [row("FTE Required @ Forecast Volume", 100, 100), row("FTE Required @ Actual Volume", 40, 50), row("Projected Supply HC", 100, 100)];
  const fw = [row("Forecast", 4000, 4000), row("Actual Volume", 4000, 4800), row("Forecast AHT/SUT", 300, 330), row("Actual AHT/SUT", null, null)];
  const shr = [row("Overall Shrinkage %", 20, 20), row("Planned Shrinkage %", 30, 40)];
  const attr = [row("Actual Attrition %", 1, 3), row("Planned Attrition %", 1, 1)];
  const run = (thisWeek, t = {}) => gapDrivers({ upper, fw, shr, attr, nh: [], ...t }, w2, w1, "2030-01-15", thisWeek)
    .map((d) => [d.title, Number(d.fte.toFixed(2)), d.detail]);
  // Completed: actual volume and attrition, on the actual requirement; the AHT has no actuals and says so.
  assert.deepEqual(run("2030-01-21"), [["Volume", -10, "4000 → 4800 contacts"], ["AHT/SUT", -5, "300 → 330 sec, planned used"],
    ["Attrition", -2, "1.0% → 3.0%"]]);
  // In progress: the plan's figures.
  assert.deepEqual(run("2030-01-14"), [["Shrinkage", -16.67, "30.0% → 40.0%"], ["AHT/SUT", -10, "300 → 330 sec"]]);
  // Actuals in one week only: never an actual against a planned figure.
  assert.deepEqual(run("2030-01-21", { fw: [row("Forecast", 4000, 4400), row("Actual Volume", 0, 9000)], shr: [], attr: [] }),
    [["Volume", -5, "4000 → 4400 contacts, planned used"]]);
  assert.deepEqual(plannedUsed({ fw, shr }, w2), ["AHT"]);
  // Home explains the last completed week, not the one in progress; its trend is actual, then planned.
  assert.deepEqual(reasonWeeks([w1, w2, "2030-01-21"], "2030-01-21"), { current: w2, previous: w1 });
  assert.equal(reasonWeeks([w1, w2], w2), null);
  assert.deepEqual(mixedSeries([row("A", -3, null), row("B", 1, 2)], ["A", "B"], [w1, w2]), [-3, 2]);
  assert.deepEqual(plannedUsed({ fw: [row("Forecast", 4, 4), row("Actual Volume", 0, 0)], shr: [] }, w2), ["volume", "shrinkage"]);
  assert.deepEqual(plannedUsed({ fw: [], shr }, w2), []);        // no volume in this plan type
});

test("spec 0005: a replace or a mistyped volume asks before it saves", () => {
  const page = readFileSync(join(FRONT, "app/settings/DataUploads.tsx"), "utf8");
  assert.match(page, /onClick=\{askThenSave\}/);
  assert.equal(page.match(/void save\(\)/g).length, 2);          // only askThenSave and its dialog save
  assert.match(page, /Save anyway/);
  assert.match(page, /replace the entire existing/);
});

test("spec 0005: a stored value out of range blocks only its own change", async () => {
  const { settingChanged } = await import("../lib/settings-payload.ts");
  const loaded = { shrinkage_pct: 1.5, interval_minutes: 30 };
  assert.equal(settingChanged("shrinkage_pct", { shrinkage_pct: 1.5, interval_minutes: 15 }, loaded), false);
  assert.equal(settingChanged("interval_minutes", { shrinkage_pct: 1.5, interval_minutes: 15 }, loaded), true);
  assert.equal(settingChanged("shrinkage_pct", { shrinkage_pct: null }, loaded), false);      // reset to inherited
  assert.equal(settingChanged("shrinkage_pct", {}, loaded), false);
});

test("B17-17/18: a refused or failed sign-in is shown once, and a reload can try again", async () => {
  // lib/auth.ts itself with a stand-in window and identity provider; each load() is a page load.
  const idp = "https://idp.example";
  const idToken = `${btoa("{}")}.${btoa(JSON.stringify({ sub: "u1", iss: idp }))}.x`;
  const stored = new Map();
  const trips = [];                                                     // addresses the page was sent to
  let token = { status: 400, body: { error: "invalid_grant" } };
  const location = { origin: "https://app.example", assign: (url) => { trips.push(new URL(url)); } };
  const goTo = (path) => { const { href, pathname, search, hash } = new URL(path, location.origin); Object.assign(location, { href, pathname, search, hash }); };
  const win = {
    location, addEventListener() {}, removeEventListener() {}, history: { replaceState: (_s, _t, path) => goTo(path) },
    sessionStorage: {
      getItem: (k) => stored.get(k) ?? null, setItem: (k, v) => { stored.set(k, v); }, removeItem: (k) => { stored.delete(k); },
      key: (i) => [...stored.keys()][i] ?? null, get length() { return stored.size; }
    }
  };
  win.self = win;
  const env = { NEXT_PUBLIC_OIDC_AUTHORITY: idp, NEXT_PUBLIC_OIDC_CLIENT_ID: "web", NEXT_PUBLIC_AUTH_DISABLED: "false" };
  const before = { fetch: globalThis.fetch, document: globalThis.document, env: Object.fromEntries(Object.keys(env).map((k) => [k, process.env[k]])) };
  const json = (status, body) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  let loads = 0;
  const load = async (path) => { goTo(path); return import(`../lib/auth.ts?load=${loads += 1}`); };
  // A page that leaves for the provider: its promise never settles, so wait for the address.
  const leaves = async (path) => {
    const n = trips.length;
    void (await load(path)).ensureSignedIn();
    for (let i = 0; i < 400 && trips.length === n; i += 1) await new Promise((r) => setTimeout(r, 5));
    assert.equal(trips.length, n + 1);
    return trips[n].searchParams.get("state");
  };
  try {
    Object.assign(process.env, env);
    globalThis.document = { title: "" };
    globalThis.fetch = async (url) => (String(url).endsWith("/token") ? json(token.status, token.body)
      : json(200, { issuer: idp, authorization_endpoint: `${idp}/authorize`, token_endpoint: `${idp}/token`, jwks_uri: `${idp}/jwks` }));
    await withWindow(win, async () => {
      const failsOnce = async (path, message) => {
        const n = trips.length;
        const auth = await load(path);
        await assert.rejects(auth.ensureSignedIn(), message);
        assert.equal(auth.accessToken(), null);
        assert.deepEqual([trips.length, location.pathname, location.search], [n, "/", ""]);   // no loop, address clean
      };
      await failsOnce(`/?error=access_denied&state=${await leaves("/")}`, /access_denied/);
      await failsOnce(`/?code=abc&state=${await leaves("/")}`, /invalid_grant/);
      await failsOnce("/?code=abc&state=used-before", /No matching state/);
      const state = await leaves(location.pathname + location.search);   // the reload: one new attempt
      // The normal way: back on the page the user asked for, with a token.
      token = { status: 200, body: { access_token: "AT", token_type: "Bearer", id_token: idToken, scope: "openid" } };
      const wanted = await leaves("/plan/5?tab=roster#notes");
      assert.notEqual(wanted, state);
      const auth = await load(`/?code=good&state=${wanted}`);
      assert.equal(await auth.ensureSignedIn(), true);
      assert.equal(auth.sessionSecondsLeft(), null, "no end known: nothing to warn about");
      assert.deepEqual([auth.accessToken(), location.pathname + location.search + location.hash], ["AT", "/plan/5?tab=roster#notes"]);
    });
  } finally {
    globalThis.fetch = before.fetch;
    if (before.document === undefined) delete globalThis.document; else globalThis.document = before.document;
    for (const [k, v] of Object.entries(before.env)) { if (v === undefined) delete process.env[k]; else process.env[k] = v; }
  }
});

test("Stylesheet: toasts above dialogs, .num cells right-aligned, dark theme keeps tones and the open tab", () => {
  const css = readFileSync(join(FRONT, "app/globals.css"), "utf8");
  const z = (sel) => Number(css.slice(css.indexOf(`\n${sel} {`)).match(/z-index:\s*(\d+)/)[1]);
  assert.ok(z(".toast-container") > z(".ws-modal-backdrop"), "a toast must not hide behind a dialog");
  const centre = css.indexOf(".table td:not(:first-child) {");
  assert.ok(centre >= 0 && css.indexOf(".table td.num:not(:first-child)") > centre, "the .num rule must come after the centring rule");
  assert.ok(css.indexOf(".pcmp-table td:not(:first-child)") > centre);
  assert.doesNotMatch(css, /\.nav-item:focus \{/, "a filled focus colour hides the link text");
  const plainCell = css.indexOf('html[data-theme="dark"] .table :is(td) {');
  for (const sel of [".table td:is(.cell-neg, .neg)", ".table td:is(.cell-pos, .pos)"])
    assert.ok(css.indexOf(`html[data-theme="dark"] ${sel} {`) > plainCell, `${sel} must come after the plain dark cell rule`);
  for (const sel of [".home-ops-tab--critical.active", ".home-ops-tab--info.active", ".plan-subtab.active"])
    assert.match(css, new RegExp(`html\\[data-theme="dark"\\] ${sel.replaceAll(".", "\\.")} \\{ background-color`));
});

test("User menu: a press outside closes it (a fixed backdrop only covered the blurred top bar)", () => {
  const src = readFileSync(join(FRONT, "app/_components/AppShell.tsx"), "utf8");
  assert.doesNotMatch(src, /user-menu-backdrop/);
  assert.match(src, /userMenuWrap\.current\?\.contains\(e\.target as Node\)\) setMenuOpen\(false\)/);
});

test("B11-2: a period with no value is not counted as zero", async () => {
  const { numOrNull, rowNumericAvg } = await import("../lib/plan-detail.ts");
  assert.deepEqual([null, undefined, "", "x", 0, "0", "12.5"].map(numOrNull), [null, null, null, null, 0, 0, 12.5]);
  assert.equal(rowNumericAvg({ metric: "Projected Service Level", a: null, b: 100, c: null, d: 100 }), 100);   // was 50
  assert.equal(rowNumericAvg({ metric: "Projected Service Level", a: null, b: "" }), null);
  assert.equal(rowNumericAvg({ metric: "Hiring Need (#)", a: 0, b: 4 }), 2);
});

test("B11-12: 0% efficiency and 0% max lend are stored as 0", async () => {
  const { dialFraction } = await import("../lib/plan-detail.ts");
  assert.equal(dialFraction(0, 85), 0);              // was 0.85
  assert.equal(dialFraction(60, 85), 0.6);
  assert.equal(dialFraction(NaN, 85), 0.85);
});

test("B11-14: a view range needs both dates in order, or neither", async () => {
  const { viewRangeProblem } = await import("../lib/plan-detail.ts");
  assert.equal(viewRangeProblem("", ""), "");
  assert.equal(viewRangeProblem("2030-01-07", "2030-01-07"), "");
  assert.match(viewRangeProblem("2030-01-14", ""), /both dates/);
  assert.match(viewRangeProblem("", "2030-01-14"), /both dates/);
  assert.match(viewRangeProblem("2030-01-21", "2030-01-07"), /on or before/);
});

test("B11-4: a list that failed to load is not an empty list", async () => {
  const { splitLoadedLists } = await import("../lib/plan-detail.ts");
  const notes = { name: "notes", rows: [], version: "v2" };
  const { loaded, failed } = splitLoadedLists(["emp", "notes"], [null, notes]);
  assert.deepEqual(failed, ["emp"]);
  assert.deepEqual(loaded, { notes });                // no "emp" key: the rows on screen stay
  assert.deepEqual({ emp: [{ brid: "A1" }], ...Object.fromEntries(Object.values(loaded).map((l) => [l.name, l.rows])) },
    { emp: [{ brid: "A1" }], notes: [] });
});

test("B11-V1/B11-5: roster saves go through one queue, and leaving the page saves a typed change", () => {
  const src = readFileSync(join(FRONT, "app/plan/plan-detail-client.tsx"), "utf8");
  // saveRoster is only reached through the queue; two saves at once conflicted with each other.
  assert.equal((src.match(/\bsaveRoster\(/g) ?? []).length, 0);
  assert.equal((src.match(/saveRosterRef\.current\(/g) ?? []).length, 1);
  assert.match(src, /if \(epoch === rosterEpochRef\.current\) await saveRosterRef\.current\(rows\);/);
  // Every post of the roster is inside a queued job: Save (saveAll) and saveRoster.
  assert.equal((src.match(/name: "emp",/g) ?? []).length, 2);
  assert.match(src, /const rosterOk = await queueRoster\(async \(\) => \{/);
  assert.match(src, /if \(unmountedRef\.current\) saveTypedRoster\(\);/);
});

test("B14-36: a single short period still has a red band, and bands start where the lines cross", async () => {
  const { shortfallBands } = await import("../lib/shortfall-bands.ts");
  const [one] = shortfallBands([10, 20, 10], [12, 12, 12]);
  assert.deepEqual(one.map((p) => [Number(p.i.toFixed(6)), p.req, p.sup]), [[0.2, 12, 12], [1, 20, 12], [1.8, 12, 12]]);
  assert.deepEqual(shortfallBands([10, 10], [12, 12]), []);
  assert.deepEqual(shortfallBands([20, 20, 0], [10, 10, 10]).map((b) => b.map((p) => p.i)), [[0, 1, 1.5]]);
  assert.deepEqual(shortfallBands([20, null], [10, null])[0].map((p) => p.i), [0]);   // no crossing with a period without figures
});

test("Roster upload: the same file twice adds nobody twice, with or without a BRID", async () => {
  const { mergeRoster } = await import("../lib/roster-merge.ts");
  const file = [{ brid: "B1", name: "Ann" }, { brid: "", name: "Bob", role: "Agent" }, { name: "Bob", role: "Agent" }, { role: "Agent", ftpt: "FT" }];
  const once = mergeRoster([], file);
  assert.deepEqual([once.added, once.updated], [4, 0]);                        // two Bobs in one file are two people
  const twice = mergeRoster(once.rows, file);
  assert.deepEqual([twice.added, twice.updated, twice.rows.length], [0, 4, 4]);
  const changed = mergeRoster(once.rows, [{ brid: "B1 ", name: "", site: "Leeds" }, { brid: "B9", name: "Bob" }]);
  assert.deepEqual([changed.added, changed.updated], [1, 1]);                  // another BRID is another person
  assert.deepEqual(changed.rows[0], { brid: "B1 ", name: "Ann", site: "Leeds" });
});

test("Uploads: MessageUs volume is Chat, and a holiday file asks before it replaces the list", () => {
  const up = readFileSync(join(FRONT, "app/settings/DataUploads.tsx"), "utf8");
  assert.match(up, /MessageUs: "chat"/);
  assert.match(up, /const replaces = \(!supportsMode \|\| mode === "replace"\)/);
});

test("Home compares a week with volume on some days only as planned", async () => {
  const { gapDrivers, SOME_DAYS } = await import("../lib/home-kpi.ts");
  const [w1, w2] = ["2030-01-07", "2030-01-14"];
  const row = (metric, a, b) => ({ metric, [w1]: a, [w2]: b });
  const tables = { upper: [row("FTE Required @ Actual Volume", 100, 100)], fw: [row("Forecast", 4000, 4400), row("Actual Volume", 4000, 1000)], shr: [], attr: [], nh: [] };
  const run = (used) => gapDrivers(tables, w2, w1, "2030-01-21", "2030-01-21", used).map((d) => [d.title, Math.round(d.fte), d.detail]);
  assert.deepEqual(run({}), [["Volume", 75, "4000 → 1000 contacts"]]);
  const planned = [["Volume", -10, "4000 → 4400 contacts, planned used"]];
  assert.deepEqual(run({ [w2]: [SOME_DAYS] }), planned);
  assert.deepEqual(run({ [w1]: [SOME_DAYS] }), planned);
  assert.deepEqual(run({ [w2]: ["shrinkage"] }), run({}));
});

test("a date heading with a two-digit year is read", async () => {
  const { headerDates } = await import("../lib/bulk-edit.ts");
  assert.deepEqual(headerDates("4-Jan-27"), ["2027-01-04"]);
  assert.deepEqual(headerDates("4-Jan-2027"), ["2027-01-04"]);
});

test("a chart keeps the axis style it sets itself", async () => {
  const { withOwn } = await import("../lib/with-own.ts");
  const theme = { axisLabel: { show: true, color: "grey" }, splitLine: { lineStyle: { color: "grid" } } };
  assert.deepEqual(withOwn(theme, { type: "value", axisLabel: { show: false } }), { axisLabel: { show: false, color: "grey" }, splitLine: { lineStyle: { color: "grid" } } });
  assert.deepEqual(withOwn(theme, undefined), theme);
});

test("a refused sign-in is not repeated without end", async () => {
  const store = new Map();
  const had = globalThis.window;
  globalThis.window = { sessionStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k) } };
  try {
    const { tokenRefused, tokenAccepted } = await import("../lib/auth.ts?refused=1");
    assert.equal(tokenRefused(), true);
    assert.equal(tokenRefused(), true);                              // another request of the same page
    const next = await import("../lib/auth.ts?refused=2");            // the page after the sign-in
    assert.equal(next.tokenRefused(), false);
    tokenAccepted();
    assert.equal(next.tokenRefused(), true);
  } finally {
    globalThis.window = had;
  }
});

test("an emptied number box is never read as 0", () => {
  const box = readFileSync(join(FRONT, "app/_components/NumberBox.tsx"), "utf8");
  assert.match(box, /t\.trim\(\) !== ""/);
  const page = readFileSync(join(FRONT, "app/settings/settings-client.tsx"), "utf8");
  assert.doesNotMatch(page, /Number\(event\.target\.value\) \|\| \d/);
  assert.doesNotMatch(page, /type="number"/);
});

test("every heading of the roster template is a roster column the upload reads", () => {
  const src = readFileSync(join(FRONT, "app/plan/plan-detail-client.tsx"), "utf8");
  const part = (from, to) => src.slice(src.indexOf(from), src.indexOf(to, src.indexOf(from)));
  const labels = [...part("const ROSTER_COLUMNS = [", "\n];").matchAll(/label: "([^"]+)"/g)].map((m) => m[1]);
  const heads = [...part("const ROSTER_BULK_TEMPLATE_ROWS = [", "\n];").matchAll(/^    (?:"([^"]+)"|(\w+)): /gm)].map((m) => m[1] ?? m[2]);
  assert.ok(heads.includes("Hire Date") && heads.length > 40);
  for (const h of heads) assert.ok(labels.includes(h), `${h} is not a roster column`);   // labels are read as headings
});

test("What-If dials read the same wherever a saved scenario is shown", async () => {
  const { dialTexts } = await import("../lib/whatif-dials.ts");
  assert.deepEqual(dialTexts({ vol_delta: 10, aht_delta: -5, shrink_delta: 2, attr_delta: 0.5, fte_delta: 3, deflection_delta: 0,
    cross_skill_efficiency_pct: 0.8, max_lend_pct: 0, rebalance_enabled: true, backlog_carryover: false, lock_critical_teams: [] }), [
    "Demand / volume: +10%", "AHT/SUT: -5%", "Shrinkage: +2 % pts", "Attrition per week: +0.5 % pts", "Demand: +3 FTE",
    "Cross-skill efficiency: 80%", "Borrow and lend: on"]);
  assert.deepEqual(dialTexts(undefined), []);
});

test("Undo never brings back a roster from before a colleague's version was loaded", () => {
  const plan = readFileSync(join(FRONT, "app/plan/plan-detail-client.tsx"), "utf8");
  assert.match(plan, /noteSync\("emp", rows, res\.version\);\n      clearRosterUndo\(\);/);
  assert.match(plan, /loaded\.emp\.version !== tableVersionRef\.current\.emp\) \{[^]{0,200}clearRosterUndo\(\)/);
});

test("the menu shows CAP-CONNECT unless an organisation is set, and Barclays' pictures only for Barclays (spec 0007)", async () => {
  const { brandOf } = await import("../lib/brand.ts");
  const plain = { name: "CAP-CONNECT", initials: "CC", logo: "", icon: "/assets/cap-connect.svg" };
  assert.deepEqual(brandOf(), plain);
  assert.deepEqual(brandOf("  ", " "), plain);
  for (const name of ["Barclays", "Barclays UK"]) {
    const b = brandOf(name);
    assert.deepEqual([b.name, b.logo, b.icon], [name, "/assets/logo2.png", "/assets/icon.png"]);
  }
  assert.deepEqual(brandOf("Acme Services"), { name: "Acme Services", initials: "AS", logo: "", icon: "/assets/cap-connect.svg" });
  assert.deepEqual(brandOf("Acme", "/assets/acme.svg"), { name: "Acme", initials: "A", logo: "/assets/acme.svg", icon: "/assets/acme.svg" });
});

test("opening hours by weekday: hours, the starting table and what stops a save (spec 0010)", async () => {
  const { hoursOpen, openingProblem, startingHours, weekHours } = await import("../lib/opening-hours.ts");
  assert.deepEqual([hoursOpen(["08:00", "22:00"]), hoursOpen(["18:00", "02:00"]), hoursOpen(["00:00", "00:00"]), hoursOpen(["", "22:00"])], [14, 8, 24, null]);
  assert.deepEqual(startingHours(2, 9.5), { mon: ["08:00", "17:30"], tue: ["08:00", "17:30"] });
  assert.equal(weekHours(startingHours(7, 24)), 168);
  assert.equal(weekHours({ ...startingHours(5, 14), sat: ["08:00", "17:00"] }), 79);
  assert.equal(openingProblem(null), "");
  assert.match(openingProblem({}), /at least one open day/);
  assert.match(openingProblem({ mon: ["08:00", ""] }), /opening and a closing time/);
});
