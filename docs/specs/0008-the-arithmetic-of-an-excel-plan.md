# 0008: Shrinkage and weekly averages as in an Excel capacity plan

Status: Built
<!-- The product owner checked three hand-worked plans on 24 December 2026, chose the four rules below and set the
     principle. The detail marked "chosen" was filled in while building and is for the owner to confirm. -->
Owner: product owner (CAP-CONNECT)
Pull requests: #151

## Purpose

A planner should be able to rebuild any figure in a spreadsheet: one shrinkage figure per week, percentages that add
up, and averages over working days. Four rules differed, so a week's own rows did not agree with each other.

## Users and access

| Role | Can see | Can change | Scope limits |
|---|---|---|---|
| viewer, planner, admin | the corrected figures | nothing new | as before |
| API key | the same | shrinkage rows as before | as before |

## Inputs

| Input | Source | Unit | Allowed | When missing or out of range |
|---|---|---|---|---|
| Out-of-office, in-office and overall shrinkage | shrinkage uploads | hours or % | 0 to 95 % used | the planned figure |

## Rules

1. **One shrinkage figure in a completed week** (rate). What the team could handle, the backlog, the service level,
   the productive FTE and the scheduled agents use the actual shrinkage, as FTE required on actuals does. Without an
   upload, the planned one. Chosen: Projected Handling Capacity also uses the actual AHT of a completed week for every
   channel, as Back Office already did.
2. **The parts say the whole** (rate). With both parts, overall is worked out from them, on the page and in the plans.
   With only an overall %, or one part, the plans use the uploaded overall.
3. **The parts add up.** Both are shares of the paid hours: 15 % + 5 % = 20 %. A Back Office file with time-to-work
   hours measures the in-office part on the hours left after absence: 15 % + 5 ÷ 85 × 85 % = 20 %.
   A Voice-style file gives the paid hours as time to work, so there the parts simply add up.
4. **A level is an average over working days.** FTE, headcount, ratios and seats of a week or month are averaged over
   its open working days, the days the requirement is worked on. A period without one uses its weekdays, else all its
   days. Someone who leaves on a Wednesday counts 2 ÷ 5 that week, not 2 ÷ 7.

Worked example, Back Office, 10 people, 40 hours, 80 % utilisation; 2,560 items at 400 s; shrinkage 15 % + 5 %:
required 284.44 ÷ (40 × 0.8 × 0.8) = 11.11; handled 10 × 40 × 0.8 × 0.8 × 3,600 ÷ 400 = 2,304; backlog 256.

**Reference plans.** `tests/test_reference_plans.py` holds the three agreed plans, worked out by hand.

## Edge cases

| # | Question | Answer | Test |
|---|---|---|---|
| E1 | Weeks that straddle a month | each month averages its own working days | `test_days_weeks_and_months_agree_on_working_days` |
| E2 | Day grain | a weekend day shows its own headcount; it no longer counts in the week | same test |
| E3 | Per-period settings | each week's own shrinkage; working days from the plan's first week, as before | `test_back_office` |
| E4 | Count, level or rate | items and hours add up, levels average, rates as above | `test_reference_plans.py` |
| E5 | Future plans, training and nesting | actual shrinkage only in completed weeks; a trainee's weekend adds nothing | `test_back_office` |
| E6 | Rounding | unrounded until shown | `test_reference_plans.py` |
| E7 | Comparisons | supply, required and handled share the same days and shrinkage | `test_back_office` |
| E8, E8b | Names and whose data | unchanged | `test_every_channel_uses_its_own_actuals` |
| E9 | Totals across plans | a month's level is weighted by the Monday to Friday days each plan covers | `test_month_level_is_averaged_over_the_days_covered` |
| E10 | Inherited settings | n/a | — |
| E11 | Bad input | unchanged; parts over 100 % together count as 100 % | `test_the_page_and_the_plan_read_the_same_overall` |
| E12, E13, E13b | Big input, expensive work, sign-in | n/a: no new upload or calculation | — |
| E14 to E17 | Author, personal data, exports, access | n/a: unchanged | — |
| E18 | Words match behaviour | Help | — |
| E19, E20 | Accessibility, defaults | n/a: no new screen or setting | — |
| E21 | Overall % saved under the earlier rule | worked out again when read | `test_the_page_and_the_plan_read_the_same_overall` |
| E22 | Hiring optimiser | counts a new class over the same working days | `test_optimiser.py` |

## Shared rules used

- [x] Shrinkage: `util.overall_shrinkage`, `Ctx.worked_shrink`
- [x] Averages: `Ctx.level_days`
- [ ] Scope matching, plan of record, settings ranges, CSV export, uploads, heavy calculations (unchanged)

## Out of scope

Pay: people are paid for every calendar day they are employed, so Supply Cost of a week in which someone leaves is
2 ÷ 7 of theirs, and the days of a month add up to its cost.

## Review

| Item | Result | Evidence (test, screenshot or request) |
|---|---|---|
| Rules: worked example reproduced in the app | Pass | Running app: the three reference plans, 112 weekly figures against the hand calculation, none differ |
| E1–E22: each answered row holds | Pass | Running app: uploads with only an overall %, with both parts, with hours, and with time-to-work hours. The rest by the tests named above |
| Behaviour not described in the spec | None found | Old and new engine compared on the 14 pinned plans: only averages of weeks and months with part-week changes moved |
| Help text checked | Pass | Shrinkage, working-day averages, capacity of completed weeks |
