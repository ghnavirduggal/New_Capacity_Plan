# 0006: Completed weeks on actuals, temporary moves that end, and whole lists

Status: Built
<!-- The product owner settled the rules on 24 December 2026, after the file-by-file check (#148). The details
     marked "chosen" were filled in while building and are for the owner to confirm. -->
Owner: product owner (CAP-CONNECT)
Pull requests: #148

## Purpose

A past week was judged on planned shrinkage even when the actual was known, so the gap and its reasons could be
wrong. A temporary move never ended. Long lists stopped without saying so, and a few screens offered controls that
did nothing.

## Users and access

| Role | Can see | Can change | Scope limits |
|---|---|---|---|
| viewer | the new figures and the old team or role of a moved agent | nothing | as before |
| planner | the same; their own business areas, also with no plans yet | rosters of their business areas | as before |
| admin | the same | the same | as before |
| API key | n/a | n/a | — |

## Inputs

| Input | Source | Unit | Allowed | When missing or out of range |
|---|---|---|---|---|
| Actual volume, AHT/SUT | uploads per channel | contacts, seconds | as before | the planned figure, marked "planned used" |
| Actual shrinkage | uploads per channel | % | 0 to 95 % used | the planned figure, marked "planned used" |
| Effective, return and stop dates | plan page dialogs, roster | date | return or stop after the effective date | a temporary move needs an effective date |
| `old_*` roster fields | filled in by a temporary move | text | — | no old team or role: the agent counts as before |

## Rules

**Completed weeks.** FTE required = actual volume × actual AHT ÷ utilisation ÷ (1 − actual shrinkage) ÷ paid hours,
for each channel on its own. The week in progress and later weeks use the plan (chosen: a week counts once its
Sunday has passed). Worked example, 80 % utilisation, 40 hours:

| | Volume | SUT | Shrinkage | FTE required |
|---|---|---|---|---|
| Planned | 2,240 | 360 s | 30 % | 7 ÷ 0.7 = 10.00 |
| Actual | 2,560 | 400 s | 20 % | 8.89 ÷ 0.8 = 11.11 |

With 10 people: FTE Over/Under vs MTP 0, **FTE Over/Under vs Actual −1.11**. If the shrinkage had not been uploaded:
8.89 ÷ 0.7 = 12.70, marked "planned used: shrinkage". An uploaded 0 is an actual. FTE Required @ Actual Volume
follows the same rule. The forecast rows of past weeks stay. A period with no completed week is blank.

**A week uploaded in part** (daily or interval files). A day the plan has work on but no actual row covers is as
planned, and the week is marked "planned used: volume on some days". It counted as no work before. Example: 5 days
of 448 planned items, actuals of 512 for Monday to Wednesday only: 3 × 512 + 2 × 448. An uploaded 0 is an actual.

**Plans without volume** use the plan's productive hours with the actual shrinkage.

**Home.** The Staffing Gap of a completed week is the actual one. Its reasons compare the actual volume, AHT,
shrinkage and attrition of the last two completed weeks (the week in progress only when there are fewer); a figure without actuals in both weeks is compared as planned and says so.

**Dataset series.** Forecast: the plan. Actual: completed weeks only. Auto: completed weeks on actuals, the rest as
planned.

**Temporary moves.** An interim transfer or temporary promotion keeps the old team or role. The new one holds from
the effective date to the day before the return or stop date; on every other day the old one does. While the agent
is in a team outside the plan, the plan does not count them. Example: away from Monday the 5th to a return on
Friday the 9th: not counted Monday to Thursday. Chosen: only the levels the move changed are compared with the plan,
and when neither or both teams are the plan's, the agent counts throughout. Permanent moves are as before. Moves
saved before this rule have no old team and change nothing.

**Another business area** needs its sub business area, channel and site (where that area has any). A level left
blank is blank, never the old team's.

**Lists.** The planner dataset and the plan list show 100 rows to a page; downloads hold every row. The sub business
area of a new plan is filled in only when there is one. Sites without a business area are not offered.

**Screens.** Uploaded shrinkage and attrition are shown as a read-only table. Home does not ask for seats or
ratios. When a sign-in cannot renew itself, a bar warns five minutes before it ends.

## Edge cases

| # | Question | Answer | Test |
|---|---|---|---|
| E1 | Weeks that straddle a month | day by day: a month in progress is its completed weeks on actuals plus the rest as planned | `test_a_month_in_progress_is_its_past_on_actuals_and_the_rest_as_planned` |
| E2 | Day grain | the same days as the plan's own requirement; days of the current week are blank | same test |
| E3 | Per-period settings | each week's own shrinkage and utilisation | `test_the_worked_example` |
| E4 | Count, level or rate | hours are added up, then divided by the period's paid hours | `test_a_month_in_progress_is_its_past_on_actuals_and_the_rest_as_planned` |
| E5 | Future plans | no actual figure | `test_a_plan_with_no_completed_week_has_no_actual_figure` |
| E5b | No actual yet | Actual Volume, actual leavers, actual new hires and shrinkage hours are blank, not 0, in a week still ahead; volume and shrinkage hours are also blank in a past week with nothing uploaded. An uploaded 0 stays 0, and a leaver whose last day is already known stays | `test_actual_rows_are_blank_until_there_is_an_actual` |
| E6 | Rounding | unrounded until shown | — |
| E7 | Comparisons | actual with actual, planned with planned | `test-ux.mjs` |
| E8 | Scope names | the old and new team are compared by `name_key` | `test_a_move_that_does_not_leave_the_plan_changes_nothing` |
| E8b | Whose data | only the plan's own shrinkage rows, per channel | `test_every_channel_uses_its_own_actuals` |
| E9 | Totals across plans | roll-ups add the new row; a period is marked when any plan used a planned figure | `test_past_on_actuals.py` |
| E10 | Inherited settings | n/a | — |
| E11 | Bad input | an unknown series is refused | `test_the_dataset_series` |
| E12, E13, E13b | Big input, expensive work, sign-in | no new calculation; three-year limit on the dataset as before | — |
| E14 | Who said it | n/a: unchanged | — |
| E15 | Personal data | viewers see the old team and role as they see the current ones | `test_viewers_see_the_old_team` |
| E16 | Exports | `downloadCsv` | `test-ux.mjs` |
| E17 | Access over time | own areas come from the current roles | `test_a_planner_is_offered_their_own_empty_area` |
| E18 | Words match behaviour | Help | `test-ux.mjs` |
| E19 | Accessibility | "planned used" is a star and a sentence, not a colour; pages are real buttons | — |
| E20 | Safe defaults | Auto is the first series | `test_the_dataset_series` |
| E21 | An agent who leaves while away | is not this plan's leaver; the last day worked (the day before the terminate date) says whose it is | `test_a_leaver_is_counted_once_and_only_in_this_plan` |
| E22 | A sign-in that renews itself | no warning unless a renewal failed | `test-ux.mjs` |

## Shared rules used

- [x] Scope matching: `app.scope`
- [x] Plan of record: `portfolio`
- [ ] Settings ranges (n/a)
- [x] CSV export: `lib/csv.ts`
- [ ] Uploads (n/a)
- [ ] Heavy calculations (n/a)

## Out of scope

Adding a moved agent to the other plan's roster (each plan keeps its own); a second move remembers only the team
before it; cost, service level and handling capacity of past weeks, which stayed as planned here (spec 0008 changed
service level and handling capacity).

## Review

| Item | Result | Evidence (test, screenshot or request) |
|---|---|---|
| Rules: worked example reproduced in the app | Pass | Running app: vs MTP 0, vs Actual −1.11; without shrinkage 12.70, marked "shrinkage"; the part-uploaded week is 3 × 512 + 2 × 448, marked; away Monday to Thursday, back on Friday |
| E1–E22: each answered row holds | Pass | Running app: an uploaded 0; current week blank; plan without volume; future plan; the three dataset series; temporary promotion; another area needs its lower levels; own empty area offered; 100 rows to a page; read-only tables; Home's reasons compare the last two completed weeks; star and sentence for "planned used". By tests only: the sign-in warning, which development sign-in cannot show; the tests named above pass |
| Behaviour not described in the spec | One, fixed | FTE Required @ Actual Volume read 0 instead of blank for weeks not yet completed. Found by the browser test after the first check; `test_the_worked_example` and `scripts/e2e.mjs` now hold it |
| Help text checked | Pass | Past weeks, planned used, temporary moves, 100 to a page, the sign-in bar |
