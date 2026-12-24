// Time-zone checks for lib/dates.ts (review RB-17). Run in several zones, e.g.
//   for tz in UTC Europe/London Europe/Berlin Asia/Kolkata America/New_York Australia/Sydney; do
//     TZ=$tz node --test scripts/dates.test.mjs; done
// (Node 22.18+ strips the TypeScript types itself.)
import assert from "node:assert/strict";
import test from "node:test";

import { addDaysIso, hubDefaultRange, isoDateLabel, localDayOf, localIsoDate, localMondayIso, mondayOfIso, planDays, weekNameOf, weekShift } from "../lib/dates.ts";
import { deskWorking } from "../lib/desks.ts";
import { applyCsv, inputsForCsv } from "../lib/bulk-edit.ts";

test("one option per plan day, Monday to Sunday", () => {
  const days = planDays("2030-01-07", "2030-01-07");
  assert.deepEqual(days, ["2030-01-07", "2030-01-08", "2030-01-09", "2030-01-10", "2030-01-11", "2030-01-12", "2030-01-13"]);
  assert.equal(isoDateLabel(days[0]), "Mon Jan 07 2030");
  assert.equal(isoDateLabel(days[6]), "Sun Jan 13 2030");
  // Across the BST change (last Sunday of March) and a two-week plan.
  const spring = planDays("2030-03-25", "2030-04-01");
  assert.equal(spring.length, 14);
  assert.equal(spring[0], "2030-03-25");
  assert.equal(spring[13], "2030-04-07");
});

test("calendar arithmetic stays on the calendar day", () => {
  assert.equal(addDaysIso("2030-06-03", 7), "2030-06-10");
  assert.equal(addDaysIso("2030-03-31", 7 * 4), "2030-04-28");
  assert.equal(mondayOfIso("2030-01-13"), "2030-01-07");
  assert.equal(mondayOfIso("2030-01-07"), "2030-01-07");
});

test("settings effective date is the Monday of the user's local week", () => {
  // Sunday 13 Dec 2026, 20:00 local time -> Monday 7 Dec (was stored as Tuesday 8 Dec in New York).
  assert.equal(localMondayIso(new Date(2026, 11, 13, 20, 0)), "2026-12-07");
  // Monday 14 Dec 2026, 01:00 local time -> Monday 14 Dec (was Sunday 13 Dec in Kolkata / Sydney).
  assert.equal(localMondayIso(new Date(2026, 11, 14, 1, 0)), "2026-12-14");
  assert.equal(localIsoDate(new Date(2026, 11, 14, 0, 30)), "2026-12-14");
  assert.equal(localMondayIso(new Date(2026, 11, 14, 1, 0), 1), "2026-12-21");
});

test("B15-3: the dashboard range and the calculator's next Monday follow the local calendar", () => {
  // Monday 28 Dec 2026, 02:00 local time: was 29 Nov (a Sunday) to 20 Mar in Kolkata.
  const early = new Date(2026, 11, 28, 2, 0);
  assert.deepEqual(hubDefaultRange(early), { start_date: "2026-11-30", end_date: "2027-03-21" });
  assert.equal(localMondayIso(early, 1), "2027-01-04");
  // Sunday evening belongs to the week that is ending.
  const late = new Date(2027, 0, 3, 23, 0);
  assert.deepEqual(hubDefaultRange(late), { start_date: "2026-11-30", end_date: "2027-03-21" });
  assert.equal(localMondayIso(late, 1), "2027-01-04");
});

test("a stored moment shows the reader's own day", () => {
  const at = new Date(2026, 11, 24, 0, 30);          // half past midnight here, whatever the zone
  assert.equal(localDayOf(at.toISOString()), "2026-12-24");
  assert.equal(localDayOf("2026-12-24"), "2026-12-24");       // a plain day stays as it is
  assert.equal(localDayOf(undefined), "");
});

test("a week of an area starting on another day: name, first day and plan days", () => {
  assert.deepEqual([0, 1, 2, 3, 4, 5, 6].map(weekShift), [0, 1, 2, 3, -3, -2, -1]);
  // Sunday 6 January opens the week named Monday 7 January; Saturday 12 closes it.
  assert.equal(weekNameOf("2030-01-06", -1), "2030-01-07");
  assert.equal(weekNameOf("2030-01-12", -1), "2030-01-07");
  assert.equal(weekNameOf("2030-01-08", 2), "2029-12-31");          // Tuesday, before a Wednesday start
  const days = planDays("2030-01-07", "2030-01-07", -1);
  assert.equal(days[0], "2030-01-06");
  assert.equal(days[6], "2030-01-12");
});

test("the inputs CSV heads a week with its first day and reads it back", () => {
  const rows = [{ metric: "Overtime Hours (#)", "2030-01-07": 5, "2030-01-14": 6 }];
  const out = inputsForCsv(rows, new Set(["Overtime Hours (#)"]), -1);
  assert.deepEqual(out.columns, ["Metric", "2030-01-06", "2030-01-13"]);
  for (const head of ["2030-01-06,2030-01-13", "2030-01-07,2030-01-14", "06/01/2030,13/01/2030"]) {
    const res = applyCsv(rows, `Metric,${head}\nOvertime Hours (#),50,60\n`, () => true, -1);
    assert.deepEqual([res.rows[0]["2030-01-07"], res.rows[0]["2030-01-14"]], ["50", "60"], head);
  }
});

test("the working behind a people per desk suggestion", () => {
  const site = { site: "Leeds", most_on_shift: 5, from: "2030-01-07T14:00", to: "2030-01-07T16:00", desks: 5 };
  const base = { people: 6, sites: [site], desks: 5, suggested: 1.2, unread: 0, from: "2030-01-07", to: "2030-01-07" };
  assert.deepEqual(deskWorking(base), [
    "Leeds: busiest on Mon Jan 07 2030, 14:00 to 16:00, with 5 people on shift. After home working and spare desks: 5 desks.",
    "6 people in the schedule from 2030-01-07 to 2030-01-07 ÷ 5 desks = 1.20, rounded down: 1.2 per desk. The schedule should include trainees and team leaders."]);
  assert.match(deskWorking({ ...base, people: 999, desks: 500, suggested: 1.9 })[1], /= 1.99, rounded down: 1.9 per desk/);   // not 2.00
  assert.match(deskWorking({ ...base, people: 60, suggested: 10 })[1], /= 12.00, above the most the setting takes: 10 per desk/);
  assert.match(deskWorking({ ...base, people: 1, suggested: 1, unread: 1 }).join(" "), /1 person .*= 0.20, below the least the setting takes: 1 per desk.*1 entry could not be read as a shift and is not/);
});
