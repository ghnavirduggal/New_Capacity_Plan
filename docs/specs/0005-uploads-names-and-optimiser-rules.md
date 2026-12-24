# 0005: What an upload does, plan names, large plans and what the optimiser covers first

Status: Built
<!-- The product owner settled the rules on 24 December 2026, after the file-by-file check (#148). The details
     marked "chosen" were filled in while building and are for the owner to confirm. -->
Owner: product owner (CAP-CONNECT)
Pull requests: #148

## Purpose

The check of every file left questions only the owner could answer: files read in a way nobody expected,
"Replace" that did not replace, saves blocked by an old value, plans refused for their size, and an optimiser
that could leave a week short for a small saving.

## Users and access

| Role | Can see | Can change | Scope limits |
|---|---|---|---|
| viewer | as before | nothing | as before |
| planner | as before | uploads, plans and hiring results of their business areas | as before |
| admin | as before | also organisation-wide uploads and feeds | as before |
| API key | n/a | the same uploads, same rules; no `mode` means add and update | as before |

## Inputs

| Input | Source | Unit | Allowed | When missing or out of range |
|---|---|---|---|---|
| Shrinkage "hours" column | raw file | hours | number, `h:mm` or `hh:mm:ss` | blank is 0 |
| Volume or demand date | upload | date | column `date`/`day`, `week`, `month` | — |
| `mode` | upload, push, feed | — | `replace`, `append` | append for budget and hiring results |
| Role mapping name | Settings | text | English letters | refused; one already stored stays |
| Salary and rates | Cost settings, versioned | money | as before | the nearest priced week |
| Plan name | New plan, rename, Save As | text | unique in its business area | refused with a free name |

## Rules

**Reading a file.** A plain number in an hours column is hours, even when every value is below 1: 0.5 is 30
minutes. A single date is what its column says: `date` or `day` is one day, `week` a week. The sub business area
is Level 3 of the headcount file.

**Replace and Append.** Replace deletes what is saved for the scope and keeps the file; the page warns first and
offers Cancel. Append adds the file's rows and updates those already there. This holds for volume, billable, FTE
demand, budget, headcount, shift schedule (by BRID and date) and hiring results (by plan and class; Replace clears
the plans named in the file). Attrition keeps every week the file does not name (spec 0004). Feeds for budget and
hiring results saved before this rule keep adding (migration 027).

**Mistyped volumes.** A row that would need more than 10,000 agents, or is at least ten times the rows around it,
is listed before saving: Save anyway, or Cancel and check the file. The plan itself always calculates. Example:
3,000,000 calls of 300 s in one interval are answered at once, not refused.

**Settings.** A stored value outside its range stops only a change to that value; it is marked with its range.

**Names.** Two plans of a business area cannot share a name (case and spaces ignored); names already used twice
stay. Save As copies the hiring results too.

**Costs.** A week with no salary uses the nearest week that has one, and the answer says which weeks. Example:
52,000 a year from week 3 on: weeks 1 and 2 also cost 1,000 per FTE. Of two cost rows for one scope the newest
is used; Cost settings lists the other.

**Optimiser.** It covers as much as possible first, then takes the cheapest way to do so. With a price typed for
an unmet FTE-week, that price decides instead. At the limit of concurrent classes, a class the run recommends may
grow (class size, trainer and seat limits still apply). New hires stop at the largest gap: see
[0013](0013-optimiser-hires-no-more-than-the-largest-gap.md).

**Alerts.** Demand that reaches the plan's last week never "runs out".

**Removed.** `.xls` files, `/calc/consolidated`, `/ops/summary/part` and the web route for new-hire ingest (the
push route stays). Also the routes no page called: `/forecast/new-hire` (read, save, template),
`/forecast/ops/summary` (the dashboard reads `/ops/hub`), `/integrations/feeds/preview`, `/planning/segments` and
`/planning/dimension-values`.

## Edge cases

| # | Question | Answer | Test |
|---|---|---|---|
| E1, E2, E4 | Month and day edges, counts and levels | n/a: unchanged (spec 0004) | — |
| E3 | Per-period settings | each week takes its own price, else the nearest one | `test_an_unpriced_week_takes_the_nearest_priced_week` |
| E5 | Future plans | a plan with no demand yet still alerts | `test_demand_that_covers_the_plan_to_its_end_never_runs_out` |
| E6 | Rounding | large teams agree with the agent-by-agent method | `test_erlang_a.py` |
| E7 | Comparisons | a week and its Monday are separate rows in drift | `test_drift_matches_a_week_and_its_monday_separately` |
| E8 | Scope names | plan names and BRIDs compared by `name_key` | `test_plan_names_are_unique_in_a_business_area`, `test_shift_schedule_is_added_to_by_brid` |
| E8b | Whose data | a hiring Replace clears only plans named in the file that the caller may change | `test_hiring_results_are_copied_added_or_replaced` |
| E9 | Totals across plans | plans of record only, as before | — |
| E10 | Inherited settings | a reset to inherited is never blocked | `test-ux.mjs` |
| E11 | Bad input | an unknown role alphabet or mode is refused; an old value is kept | `test_role_names_are_english_and_a_stored_one_never_blocks`, `test_api_fuzz.py` |
| E12, E13 | Big input, expensive work | caps unchanged; a huge volume answers as fast as a small one | `test_resource_caps.py` |
| E13b, E17 | Sign-in, access over time | n/a: unchanged | — |
| E14 | Who said it | a Replace is in the activity log | `test_hiring_results_are_copied_added_or_replaced` |
| E15, E16 | Personal data, exports | n/a: unchanged | — |
| E18 | Words match behaviour | Help, dialogs and labels say Replace and Append | `test-ux.mjs` |
| E19 | Accessibility | the warning is the shared dialog; an old value's range is text, not colour | `test-ux.mjs` |
| E20 | Safe defaults | budget and billable open on Append | `test-ux.mjs` |

## Shared rules used

- [x] Scope matching: `app.scope`
- [x] Plan of record: unchanged
- [x] Settings ranges: `GENERAL_SETTING_RULES`
- [ ] CSV export (n/a)
- [x] Uploads: `fileparse.parse_upload`
- [x] Heavy calculations: `heavy_read` for the whole shift schedule

## Out of scope

Bringing back what a Replace deleted (the file has to be uploaded again); renaming plans that already share a name.

## Review

| Item | Result | Evidence (test, screenshot or request) |
|---|---|---|
| Rules: worked examples reproduced in the app | Pass | Running app: 3,000,000 calls of 300 s calculate in under a second; 52,000 a year from week 3 also prices weeks 1 and 2; 0.5 hours = 30 minutes |
| E1–E20: each answered row holds | Pass | Running app: Append and Replace for volume, budget and the shift schedule; the Replace warning; budget and billable open on Append; a used plan name is refused with a free one; Save As copies hiring results; role names in English letters; the optimiser covers first unless a price decides; removed routes give 404. By tests only: an old setting outside its range, two cost rows for one scope, `.xls`, the limit of concurrent classes; the tests named above pass |
| Behaviour not described in the spec | One, described in Help | Raw shrinkage files follow their own Replace and Append: Replace covers only the weeks and teams in the file, Append adds its hours to the saved ones |
| Help text checked | Pass | Reading a file, Replace and Append, mistyped volumes, names |
