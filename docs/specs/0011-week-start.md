# 0011: The day a business area's week starts on

Status: Built
Owner: product owner
Pull requests: #152

## Purpose

Business areas do not all start their week on Monday. A voice operation can run 7 days, 18 hours a day with a shorter
weekend, and start on Sunday; a back office can work 5 or 6 days and start on Monday. The product owner asked in December
2026 for one start day per business area. The opening hours themselves are [0010](0010-opening-hours-by-weekday-and-shared-desks.md).

## Users and access

| Role | Can see | Can change | Scope limits |
|---|---|---|---|
| viewer | the start day, through the plans | nothing | their business areas |
| planner | the start day | the start day | their business areas |
| admin | everything | everything | none |
| API key | as its role | as its role | as its role |

## Inputs

| Input | Source | Unit | Allowed | When missing or out of range |
|---|---|---|---|---|
| Week start (`day`) | Settings › Scope with a business area, or `POST /api/forecast/week-start` | weekday | 0 (Monday) to 6 (Sunday) | Monday; anything else is refused |

## Rules

1. **One day per business area,** from now back to its first week. It has no effective date.
2. **A week keeps its name.** Every week is stored under a Monday, for every area. The start day decides which seven days
   the name covers: the area's own week that shares the most days with that Monday's week. Sunday, Saturday and Friday
   start 1, 2 or 3 days before the Monday; Tuesday, Wednesday and Thursday 1, 2 or 3 days after it.
3. **Nothing saved moves.** Typed cells, weekly uploads, budgets and settings stay under their week name, so the change can
   be undone. Daily and interval figures are added up again over the new seven days.
4. **Every calculation uses those seven days:** demand, supply, attrition, leave, cost, hiring, alerts, and "this week".
5. **What people see.** The plan page, its files and the PDF pack head a week with its first day. Pages that put business
   areas side by side use the Monday for all, so weeks line up.
6. **Dates in uploads and plan dates.** A Monday means the week stored under it. Any other day means the area's week holding
   that day. An organisation-wide file is read row by row, each by its own business area.

Worked example: the week named Mon 7 January 2030 in an area starting on Sunday is Sun 6 to Sat 12. Upload 100 calls a day
for Sun 6 to Sat 12 and 200 a day for Sun 13 to Sat 19. The two Sunday weeks hold 7 × 100 = 700 and 7 × 200 = 1,400. Monday
weeks would hold 6 × 100 + 200 = 800, and 6 × 200 = 1,200 for the second, whose Sunday has no upload.

## Edge cases

| # | Question | Answer | Test |
|---|---|---|---|
| E1 | Weeks that straddle a month | months count their own calendar days, whatever the start day | `test_week_start.py` (all plan types, seven start days) |
| E2 | Day grain | starts and ends on the area's first and last day | `test_plan_and_weekly_upload_dates_are_read_in_the_areas_own_week` |
| E3 | Per-period settings | a version applies from the week it is stored under | the same metamorphic test |
| E4 | Count, level or rate | each rolled up over the new seven days | the same metamorphic test |
| E5 | Typed cells, at week and day grain | land in the area's week | `test_typed_cells_and_day_edits_land_in_the_right_week` |
| E6 | Rounding | unchanged | — |
| E7 | Missing or unknown data | no start day saved is Monday | whole test suite |
| E8 | Locked or approved plans | a locked plan keeps the start day it was locked with | `test_a_locked_plan_keeps_the_week_start_it_was_locked_with` |
| E9 | Roll-ups of areas with different days | added by week name; the days differ by up to three | `test_a_roll_up_lines_areas_up_by_week_name` |
| E10 | Names in another case | the same business area | `test_plan_and_weekly_upload_dates_are_read_in_the_areas_own_week` |
| E11 | Bad input | refused with the reason | `test_week_start_is_checked_and_kept_to_the_areas_people` |
| E12, E13, E13b | Big input, expensive work, sign-in | n/a: one number per area | — |
| E14 | Who changed it | the activity log names the day | — |
| E15 | Personal data | none | — |
| E16 | Exports | the workbook and the inputs file are headed by first days; the inputs file reads back | `test_the_export_heads_each_week_with_its_first_day`, `dates.test.mjs` |
| E17 | Access | only planners of the area | `test_week_start_is_checked_and_kept_to_the_areas_people` |
| E18 | Words match behaviour | Help and Settings | — |
| E19 | Accessibility | the list has a label | — |
| E20 | Defaults | Monday: figures as before | whole test suite |
| E21 | "This week" on the days between | on Sunday a Sunday area is already in its new week | `test_this_week_is_the_areas_own` |
| E22 | Class start weekdays | the first allowed weekday within the area's week | `test_a_class_starts_on_the_first_allowed_weekday_of_the_areas_week` |
| E23 | Demand dated only on first days | read as weekly, as Monday dates always were | `test_a_demand_file_dated_on_first_days_is_weekly` |

## Shared rules used

- [x] Weeks: `week_shift`, `week_name`, `given_week` in `calc/util.py`; `weekShift`, `weekNameOf` in `lib/dates.ts`
- [x] Uploads: `dq.name_weeks`
- [x] Scope matching: business-area names compared as everywhere (`name_key`)
- [ ] Plan of record, CSV export, heavy calculations (unchanged)

## Out of scope

- A start day per team, or one that changes on a date.
- Pages that combine business areas count "this week" from the Monday. Leaver files uploaded before a change stay in the weeks
  they were counted in until uploaded again.

## Review

| Item | Result | Evidence (test, screenshot or request) |
|---|---|---|
| Rules: worked example reproduced in the app | Pass | `test_a_sunday_team_by_hand`; running app with a Sunday voice area (7,630 calls, as added by hand) beside a Monday back office (7,700 items, unchanged) |
| E1–E23: each answered row holds | Pass | The tests named above; Settings and the plan page checked in the browser. E14 by reading the code only |
| Behaviour not described in the spec | None found | Whole test suite unchanged with no start day set |
| Help text checked | Pass | Help and Settings pages |
